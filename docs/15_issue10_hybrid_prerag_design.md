# Issue #10 設計書: Hybrid Pre-RAG Curation（ローカル 2B Stage 2 除外 ＋ 上位モデル Stage 3 最新版判定）

- **作成日**: 2026-12-11
- **対象 Issue**: GitHub Issue #10 (`[P2][Feature/Research] Hybrid Pre-RAG Curation`)
- **関連文書**: [13_v031_issues_and_roadmap.md](13_v031_issues_and_roadmap.md), [14_local_e2b_benchmark_report.md](14_local_e2b_benchmark_report.md)
- **設計原則**: 外部依存ゼロ（Python 3.10+ stdlib のみ）、疎結合、設定の外部化（`.env`）、非破壊処理、既存 API・一次実験 JSON の完全後方互換。

---

## 1. 背景と課題（一次実測から判明した事実）

Issue #7（ローカル `strands-decider-e2b` 追試）および Phase 6-R（クラウド `gemini-decision-1` 検証）の対比により、Pre-RAG キュレーションにおける小型モデルと上位モデルの得意・不得意が明確に分離された。

| 構成 | Stage 2（ノイズ・機密除外） | Stage 3（改訂クラスタ内 最新版特定） | DB 削減率 | 最新版回収率 / R@1 | 外部 API 課金・データ送信 |
|---|---|---|---|---|---|
| **クラウド単独** (`gemini-decision-1`) | 良好（70→50 件, 7 calls） | 優秀（20 クラスタ, 20 calls） | **71.4%** | **0.9500**（Stale 0.05） | 全 70 件（**機密文書含む**）を外部送信、27 calls |
| **ローカル 2B 単独** (`strands-decider-e2b`) | **優秀**（70→約50 件, 21 クラスタ, 約7s） | **能力境界**（日付なし改訂因果推論 T2 $\tau=0.353$ と同根） | **70.0%** | **0.5500**（9/20 が旧版） | **\$0・完全オンプレミス** |

### 解決すべき 3 つの価値命題
1. **精度の回復**: ローカル 2B の弱点である Stage 3（少数クラスタ内の最新版判定）のみ上位モデルへ委譲し、クラウド単独並みの最新版回収率（目標 $\ge 0.90$）を回復する。
2. **機密保護（Data Residency）**: Stage 2 をオンプレミス（ローカル 2B）で完結させることで、**機密文書（人事・M&A・医療情報等）や個人メモを外部クラウド API へ一切送信せずに除外（漏洩件数 = 0）** できる。
3. **コスト削減（スケーラビリティ）**: Stage 2 の $O(N/B)$ 呼出をローカル \$0 へ逃がし、単一文書クラスタ（`len(group) == 1`）も Stage 3 呼出ゼロで通過させることで、ノイズ比率の高い実社内共有フォルダほどクラウド API 呼出数・トークンを大幅に圧縮できる。

---

## 2. アーキテクチャ設計（Dual-Client / Hybrid パイプライン）

```
入力文書群 N 件（社内共有フォルダ）
   │
   ▼ [Stage 0: 決定論フィルタ（コスト 0・ローカル）]
   │  空ファイル (<10文字)・SHA-256 完全重複を除外
   │
   ▼ [Stage 2: 価値・機密ゲート（`client` = ローカル 2B 推奨, バッチ noul）]
   │  個人メモ・白紙・機密文書をオンプレミスで除外（外部送信 0 件）
   │
   ▼ [教師なしクラスタリング（文字 bi-gram TF-IDF コサイン類似度, ローカル）]
   │  ├─ 単独文書クラスタ (len == 1) ──▶ API 0 回でそのまま `keep_latest`
   │  └─ 改訂候補クラスタ (len >= 2)
   │        │
   ▼        ▼ [Stage 3: 最新版特定（`DecisionSorter`）]
            ├─ モード 1 (`single`): `stage3_client=None`。`client` 単独で実行（`stage3_symmetric_eval=True` で位置バイアス緩和を検証可能）
            ├─ モード 2 (`always`, ハイブリッド既定): 複数文書クラスタを無条件で `stage3_client` へ委譲
            └─ モード 3 (`uncertain_only`, 検証用): まずローカル `client` で並べ替え、不確実時のみ `stage3_client` へエスカレーション
                  判定条件: `len(plan.ambiguous_pairs) > 0` OR `plan.curl_ratio > escalation_curl_threshold`
                           OR `abs(scores[ordered_ids[-2]] - scores[ordered_ids[-1]]) < escalation_score_margin`
```

### 2.1 `uncertain_only` モードを設ける学術的理由
前作 Exp 1 で小型 2B モデルは確率過信（ECE `0.1638`）を示した。したがって、`uncertain_only`（ローカル 2B が自ら「迷い」を検知してエスカレーションする方式）が `always`（無条件エスカレーション）より安いコストで同等精度を出せるのか、それとも過信により誤答を見逃して精度低下するのかは、**実測で白黒つけるべき重要な研究問い**である。本設計では両モードを同一コードパスで切り替え可能にし、Exp R1 ハイブリッド実験で厳密比較する。

---

## 3. モジュール別詳細仕様

### 3.1 `src/systemone_pathfinder/prerag_curator.py`

#### `PreRAGCurator.__init__`（完全後方互換）
```python
class PreRAGCurator:
    def __init__(
        self,
        client: DecisionClient,
        keep_threshold: float = 0.55,
        cluster_sim_threshold: float = 0.28,
        batch_size: int = 10,
        max_api_calls: int = 300,
        seed: int = 42,
        stage3_client: Optional[DecisionClient] = None,
        stage3_escalation_mode: Literal["always", "uncertain_only"] = "always",
        stage3_symmetric_eval: bool = False,
        stage3_max_workers: int = 1,
        stage3_max_api_calls: Optional[int] = None,
        stage3_criterion: Optional[str] = None,
        escalation_curl_threshold: float = 0.15,
        escalation_score_margin: float = 0.5,
    ) -> None:
```
- **バリデーション**:
  - `stage3_escalation_mode` が `"always"` / `"uncertain_only"` 以外なら `ValueError`。
  - `stage3_max_api_calls` 未指定時は `max_api_calls` を使用（`stage3_client` が別インスタンスの場合、Stage 2 のローカル呼出回数で Stage 3 予算を食いつぶさないよう独立カウントする）。
- **Stage 3 実行ロジック**:
  - `stage3_client is None`: 従来通り `self._client` のみ使用（`effective_mode = "single"`）。ただし `stage3_symmetric_eval` と `stage3_max_workers` は `DecisionSorter` へそのまま渡す。
  - `stage3_client is not None` かつ `stage3_escalation_mode == "always"`: 複数文書クラスタ（`len(group) >= 2`）を直接 `stage3_client` へ渡す。`stage3_escalated_clusters += 1`。
  - `stage3_client is not None` かつ `stage3_escalation_mode == "uncertain_only"`:
    1. まずローカル `self._client` で `DecisionSorter.sort()` を実行。
    2. `ordered_ids` は「古い順→最新順」で並び、Hodge スコアは降順（`ordered_ids[-1]`＝最新版側が最小スコア）であるため、最新版候補と次点候補のスコア差 `margin = abs(local_plan.scores[local_plan.ordered_ids[-2]] - local_plan.scores[local_plan.ordered_ids[-1]])` を算出する。
    3. `bool(local_plan.ambiguous_pairs) or local_plan.curl_ratio > escalation_curl_threshold or margin < escalation_score_margin` なら `stage3_client` で再ソートし、`stage3_escalated_clusters += 1`。
    4. 判定理由（`CurationDecision.reason`）には、ローカル判定か上位モデル判定かが分かる簡潔な注記を添える（任意・既存テスト互換維持）。
- **エラーハンドリング・ログ**:
  - Stage 2 開始/完了、クラスタ数、Stage 3 のエスカレーション有無を `logging.getLogger(__name__)` で適切に出力する。
  - 予算上限（`stage3_max_api_calls`）到達時はクラッシュせず警告ログを出して安全にローカル結果または先頭候補へフォールバックする。

#### `CurationPlan` のテレメトリ拡張（後方互換）
既存フィールドを一切変更せず、既定値付きで以下を追加する:
- `stage2_api_calls: int = 0`
- `stage3_local_api_calls: int = 0`
- `stage3_escalated_api_calls: int = 0`
- `stage3_escalated_clusters: int = 0`
- `stage2_latency_ms: float = 0.0`
- `stage3_latency_ms: float = 0.0`
- `stage2_input_tokens: int = 0`
- `stage3_input_tokens: int = 0`
- `hybrid_mode: bool = False`
- `stage3_escalation_mode: str = "single"`

`CurationPlan.to_dict()["stats"]` には既存キーを維持したまま上記テレメトリを追加し、`hybrid_mode=True` 時は `ux_summary` と `format_curation_plan_friendly()` に「Stage 2 ローカル除外（機密・ノイズの外部送信ゼロ）＋ Stage 3 上位モデル最新版判定」の内訳を分かりやすく表示する。

---

### 3.2 `src/systemone_pathfinder/config.py`・`providers.py`・`.env.example`

`PathfinderConfig` は「単一デシジョナ接続」の責務を保ったまま（疎結合）、Stage 3 用の補助ローダを追加する。

- **新規環境変数（すべて任意・未設定時はハイブリッド無効）**:
  - `DECIDER_STAGE3_PROVIDER`: `""`（未設定=無効）/ `"gemini"` / `"systemone"` / `"mock"`
  - `DECIDER_STAGE3_ENDPOINT`: 未設定時はプロバイダ既定値
  - `DECIDER_STAGE3_MODEL`: 未設定時はプロバイダ既定値（`gemini-decision-1` 等）
  - `DECIDER_STAGE3_API_KEY`: 未設定かつ `gemini` 時は `GEMINI_API_KEY` にフォールバック
  - `DECIDER_STAGE3_TIMEOUT_SEC`: 未設定時は `DECIDER_TIMEOUT_SEC`（既定 `20.0`）
  - `DECIDER_STAGE3_BYPASS_PROXY`: 未設定時は `DECIDER_BYPASS_PROXY` を参照（それも未設定なら `None`＝自動）
  - `DECIDER_STAGE3_MIN_INTERVAL_SEC`: 未設定時は `gemini` なら `0.45`、他は `0.0`
  - `DECIDER_STAGE3_ESCALATION`: `"always"`（既定）または `"uncertain_only"`
  - `DECIDER_STAGE3_SYMMETRIC`: `"false"`（既定）または `"true"`
- **新規関数**:
  - `config.py`: `load_stage3_config(project_root: Path | None = None) -> Optional[PathfinderConfig]`
  - `config.py`: `load_stage3_options(project_root: Path | None = None) -> Tuple[Literal["always", "uncertain_only"], bool]`（`escalation_mode`, `symmetric_eval` を返す）
  - `providers.py`: `create_stage3_client(stage3_cfg: Optional[PathfinderConfig]) -> Optional[DecisionClient]`

---

### 3.3 CLI・MCP・Skill への組み込み

- **CLI (`sys1-find curate` / `sys1-curate`)**:
  - 追加オプション:
    - `--stage3-provider {systemone,gemini,mock}`
    - `--stage3-endpoint <url>`
    - `--stage3-model <name>`
    - `--stage3-escalation {always,uncertain_only}`（既定: `.env` または `always`）
    - `--stage3-symmetric`（Stage 3 の対称評価を有効化）
  - オプション未指定でも `.env` に `DECIDER_STAGE3_PROVIDER` が設定されていれば自動でハイブリッド起動する。
- **MCP (`curate_for_rag` / `health_check`)**:
  - `curate_for_rag` は `.env` の `load_stage3_config()` を自動検出し、API キーをツール引数へ露出させずにハイブリッド動作させる。
  - 非機密オプションとして `stage3_escalation_mode`（`always` / `uncertain_only`）と `stage3_symmetric`（`boolean`）をスキーマへ追加。
  - `health_check` に `stage3_hybrid` サマリ（`enabled`, `provider`, `model`, `healthy`）を追加（API キーや機密 URL パラメータは出さない）。
- **Skill (`.agents/skills/decision-organizer/SKILL.md`)**:
  - Pre-RAG キュレーション節にハイブリッド運用ガイド（ローカル Stage 2 で機密をオンプレ除外＋クラウド Stage 3 で最新版判定、`DECIDER_STAGE3_PROVIDER` で有効化）を簡潔に追記。

---

## 4. 検証計画（単体テスト ＆ 実機ベンチマーク）

### 4.1 自動単体テスト（`experiments/test_v032_hybrid_prerag.py`, `unittest.TestCase`）
外部ネットワーク不要・モック完結で以下 7 項目を検証する:
1. **完全後方互換**: `stage3_client=None` で従来どおり動作し、`hybrid_mode=False`, `stage3_escalation_mode="single"` になること。
2. **機密隔離（Privacy Isolation）**: スパイ付き `local_client` / `cloud_client` を用い、Stage 2 で除外されたノイズ・機密文書および単独文書クラスタ（`len==1`）が **`stage3_client.decide()` に一度も渡されないこと（0 件）** をアサートする。
3. **ルーティング精度（`always`）**: ローカルモックが Stage 3 で意図的に逆順を返す設定でも、`stage3_client` が正しい最新版を特定し、`stage2_api_calls` と `stage3_escalated_api_calls` が分離集計されること。
4. **条件付きエスカレーション（`uncertain_only`）**:
   - ローカル判定が確信・低 Curl のクラスタは `stage3_client` を呼ばない（`stage3_escalated_clusters == 0`）。
   - 曖昧ペアあり・高 Curl・低マージンのクラスタは `stage3_client` へエスカレーションし、上位モデルの順序が採用されること。
5. **対称評価（`stage3_symmetric_eval=True`）**: 同一 2 文書クラスタで `symmetric_eval=False` より比較方向が増え（双方向比較が実行され）、結果が正しく返ること。
6. **設定外部化（`load_stage3_config` / `load_stage3_options`）**: 未設定=`None`、`DECIDER_STAGE3_PROVIDER=gemini` での `GEMINI_API_KEY` フォールバック、不正値での `ValueError` を検証。
7. **CLI / MCP スモーク**: `curate`（`--stage3-provider mock`）および MCP `curate_for_rag` がエラーなく完了し、`stats` に Stage 2/3 内訳が含まれ、元ファイルが無傷であること。

### 4.2 実機ベンチマーク（`experiments/exp_v032_hybrid_prerag.py` → `experiments/v032_hybrid_prerag_results.json`）
- **厳守**: `v0.3.0` の `phase6_prerag_results.json` および `v032_gemini_decision_prerag_results.json` は一切変更しない。
- **対象データセット**: `build_prerag_corpus(seed=42)`（公式 Exp R1 と完全同一の 70 文書・60 クエリ）。
- **比較する 5 条件**（到達不可のエンドポイントがある条件はダミー値を使わず明示スキップ）:
  1. `local_2b_default`: ローカル e2b 単独（`symmetric_eval=False`）
  2. `local_2b_symmetric`: ローカル e2b 単独（`symmetric_eval=True`）
  3. `hybrid_always`: Stage 2 ローカル e2b ＋ Stage 3 クラウド `gemini-decision-1`（`always`）
  4. `hybrid_uncertain_only`: Stage 2 ローカル e2b ＋ Stage 3 条件付きエスカレーション（`uncertain_only`）
  5. `cloud_only`: クラウド `gemini-decision-1` 単独（参照上限）
- **計測・記録項目**:
  - **キュレーション単体指標**: `latest_recall`, `stale_kept`, `noise_kept`, **`confidential_or_noise_sent_to_cloud`**（外部送信されたノイズ・機密文書数）, `indexed_docs_reduction`, `stage2_api_calls`, `stage3_local_api_calls`, `stage3_escalated_api_calls`, `cloud_api_calls_total`, `cloud_call_reduction_vs_cloud_only`, `wall_s`
  - **RAG 検索 E2E 指標（60 クエリ、`gemini-embedding-001` 使用）**: `latest_recall_at_1`（95% Clopper-Pearson CI）, `stale_poisoning_rate`（95% CI）, `noise_hit_rate`
  - **統計検定（McNemar 正確検定）**:
    - `hybrid_always` vs `local_2b_default`（ハイブリッドによる有意な精度回復の検証）
    - `hybrid_always` vs `cloud_only`（クラウド単独に対する非劣性の検証）
    - `local_2b_symmetric` vs `local_2b_default`（完全オフライン時の対称評価効果）
    - `hybrid_uncertain_only` vs `hybrid_always`（2B モデルの自己不確実性検知能力の検証）

---

## 5. 受け入れ基準（DoD）

- [ ] `PreRAGCurator`・`config.py`・`providers.py`・`cli.py`・`mcp_server.py`・`.env.example`・`SKILL.md` の実装完了（外部依存ゼロ、既存 74 テスト無修正で全 PASS）。
- [ ] `experiments/test_v032_hybrid_prerag.py` の全 7 観点テストが `unittest discover` で PASS。
- [ ] 実機（M1 ローカル `strands-decider-e2b` ＋ クラウド `gemini-decision-1`）で `exp_v032_hybrid_prerag.py` を完走させ、`experiments/v032_hybrid_prerag_results.json` と分析レポート（`docs/15` への追記または `docs/16_hybrid_prerag_benchmark_report.md`）を保存。
- [ ] `hybrid_always` において以下を確認（または実測に基づく正直な境界記録）:
  - 機密・ノイズ文書のクラウド外部送信数 = **0 件**
  - `latest_recall_at_1` が `local_2b_default` を有意に上回り（目標 `>= 0.90`）、`cloud_only` に対し非劣性
  - クラウド API 呼出数が `cloud_only` より明確に削減されること
- [ ] 一次 JSON（`phase5_*`, `phase6_*`）の無変更・生 IP / API キー / 個人パス混入ゼロを確認。

---

## 6. 事後計画（Issue #10 完了後の展開）

- 有意なハイブリッド効果が実証できたら、**Paper 2 Rev.2（Zenodo v2）** へ「Hybrid On-Prem/Cloud Pre-RAG（機密ゼロ送信＋コスト削減＋クラウド同等精度）」の新節として統合する。
- 次期（`v0.4.0`）では、実社内コーパスの表記揺れに対応するハイブリッドクラスタリング（文字 bi-gram ＋ローカル Embedding / System 1）と、Open-Set 棄却文書群からの新規フォルダ自動提案（Mode B）へ展開する。
