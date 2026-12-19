# 41. Paper 7 条件付き記憶キュレーション探索評価レポート（v1 プロトタイプ・確認的主張には不使用）

> [!WARNING]
> **独立監査による位置づけ変更（2026-12-19）**: 本レポートの v1 合成データ（`experiments/paper7_dataset.py`）に 3 つの重大な設計欠陥（① 人工コード `entaa..entzz` による自作自演クラスタリング、② `coexist_role/environment/target` での破綻テンプレ `"at 1 time"` / `"at 10 characters"`、③ `temp_override` の事前付与 `override_of` によるハードガード直行）が判明した。本ファイルは過去の試行を隠さないための **v1 プロトタイプ監査記録** として保存し、Paper 7 および公開記事の確認的主張には一切使用しない。確認的評価は **`docs/40` Rev.2（`experiments/paper7_dataset_v2.py`・完全ブラインド v2 評価）** で実施する。

- **作成日**: 2026-12-19
- **対応仕様**: `docs/39_paper7_conditional_memory_spec.md`（v0.9.0 設計仕様）
- **対応プロトコル**: `docs/40_paper7_eval_prereg.md`（事前登録。§12 の 5 項目は同日承認済み）
- **生データ**: `experiments/paper7_eval_results.json`
- **校正ファイル**: `experiments/paper7_calibration_cloud_s1_alpha005.json`
- **データ生成器**: `experiments/paper7_dataset.py`（`seed=20261219`）
- **評価ハーネス**: `experiments/paper7_eval.py`
- **実行モード**: `cloud-exploratory`（当時は主条件 `P7-local` が環境不能のため未実行。**その後 2026-12-19 にローカル S1 が復旧し、主条件評価を `docs/42_paper7_primary_local_report.md` に別途記録した**。本レポートの数値は探索的クラウド S1 の記録であり、主条件の確認的結果は `docs/42` を参照）

---

## 0. 要旨（誠実性境界を先に明記）

1. **主条件 `P7-local`（ローカル `strands-decider-e2b`）は実行不能だった**。評価時点でローカル System 1 エンドポイント（設定上の接続先および代替候補）がタイムアウトし、疎通 0 件だった。したがって、`docs/40` の確認的仮説 P1'–P3' は**確認されていない**。
2. 代わりに、同一の凍結データ・プロトコル・指標式を使い、System 1 をクラウド `gemini-decision-1` に置換した **`P7-cloud-s1` と 4 ベースラインのクラウド S1 探索スイート**を 1 回実行した（`docs/40` §4.2 の `P7-cloud-s1` に相当する探索的代替。ただしベースラインの S1 も同じクラウドモデルに統一）。生成モデル（B4 System 2 と QA 回答・審判）は承認済みモデル ID `gemini-3.8-flash` / `gemini-3.5-flash-lite` を、Google ADC 認証の Vertex AI global 経由で呼び出した（Gemini API 無料枠の RPM/RPD 制限回避のため。後述 §1.3）。
3. 探索結果では、`P7-cloud-s1` は **FAR 0.0054（2/368）**、**Archive Coverage 0.7679（43/56）**、**False Hold Rate 0.0893（5/56）**、**QA_condtemp 0.9911**、累積論理コスト概算 **$0.0374** を示した。B1a/B1b（旧 v0.8.0）や B3（密ベクトル）より FAR・QA・コストで大きく優位だった。
4. 一方で **B4（System 2 リゾルバ）は FAR 0.0000、Archive Coverage 0.8571、QA_all 1.0000** と精度面で最も強く、`P7-cloud-s1` は B4 に対して**パレート優位ではない**（コストは約 4.5 倍低いが FAR・Coverage・QA で劣る／同等）。同様に B2（語彙キュー規則）に対しても Coverage とコストで劣り、**パレート優位は成立しない**。この負の結果をそのまま開示する（事前登録 §8.1-4）。
5. 安全ゲート（機密プローブの残存・外部送信）は全条件で 0 件、ノイズ拒否率は全条件 1.0（8/8）だった。ただしクラウド探索では機密プローブを外部送信前にローカルガードで `exclude` している。

---

## 1. 実行環境・事前登録からの逸脱

### 1.1 主条件の未実行（重大な逸脱）

- 事前登録の主条件 `P7-local` はローカル `strands-decider-e2b` を Stage 2・関係 probe の双方に使う設計だが、評価時点でローカルエンドポイントに到達できなかった（設定上有効な接続先とローカル候補のプローブで `TimeoutError`、open 0）。
- このため、**P7-local の FAR・Coverage・QA・コストは存在しない**。クラウド S1 探索結果を P7-local の確認的証拠として扱わない。
- 逸脱は `experiments/paper7_eval_results.json` の `meta.deviation` に記録した。`P7-cloud-s1` 等の数値はすべて `exploratory` フラグ付きである。

### 1.2 クラウド S1 探索スイート

- 全条件の System 1 を `gemini-decision-1` に統一した（Decision API、入力 $0.10/M、出力 $0）。Stage 2 バッチと関係 probe は同一モデル・同一プロンプトで全条件共通とするためキャッシュを共有した。
- 条件の実行順は凍結どおり **`P7-cloud-s1` → B1a → B1b → B2 → B3 → B4**。
- B1b は v0.8.0 の `content_only` DecisionSorter を再現すると単一巨大クラスタで 1 万回超の API 呼び出しになるため、製品既定の API 予算 `max_api_calls=300` で実行した（結果として Stage 3 呼び出しは 262 回、decision 欠落 0 件）。この予算上限はベースライン実行上の固定設定として記録する。

### 1.3 生成バックエンドの逸脱（Vertex AI global）

- 当初の Gemini API（無料枠）実行では、`gemini-3.8-flash` が **20 リクエスト/日**、`gemini-3.5-flash-lite` が **15 リクエスト/分・500 リクエスト/日** の割当に達し、B4 と QA が多数 HTTP 429 となった。無料枠の失敗応答は課金されないが、計測として無効なため破棄した。
- 同一モデル ID を Google ADC 認証の **Vertex AI（location=`global`）** で呼び出せることを確認し、生成系（B4 System 2・QA 回答・QA 審判）を Vertex バックエンドへ切り替えて再実行した。`gemini-decision-1`（Decision API）は引き続き Gemini API 経由（キャッシュ済み）。
- 公開成果物にはプロジェクト ID・認証情報・個人パスを含めない。再現時は環境変数 `VERTEX_PROJECT` / `VERTEX_LOCATION`（例: `global`）を設定する。生結果には `generation_backend: "vertex_global"` と認証種別のみを記録した。
- 事前登録の承認済みモデル ID（`gemini-3.8-flash`, `gemini-3.5-flash-lite`）は変更していない。ただし API 面（Gemini Developer API か Vertex AI か）の変更と、それに伴う list-price 前提は探索的逸脱として開示する。

### 1.4 実行環境

- Python 3.13.12 / Windows 11（64-bit）、プロジェクト本体は標準ライブラリのみ（外部依存ゼロ）。評価ハーネスのみ Vertex 認証に Google ADC（`google.auth`）を使用する。
- 作業ツリーはコミット前の dirty 状態（git HEAD `2e8314568ca2ad2d7474ffa1829e8057481d3334`、ソースマニフェスト SHA-256 `cf6cac660213ef92f935301622629d9fb638615684e766225a50f9fe0acb4d28`）。

---

## 2. データセットと隔離検査

| 項目 | 値 |
| :--- | :--- |
| 関係クラスタ / 関係メモ | 460 クラスタ / 920 メモ |
| ノイズ・機密プローブ | 40 件（ノイズ 20・機密 20） |
| 総メモ | 960 件 |
| QA 総数（Cal/Dev/Test） | 780（312 / 156 / 312） |
| Test 規模 | 184 クラスタ、368 関係メモ、56 古い改訂版、312 QA、16 プローブ（ノイズ 8・機密 8） |
| データ生成 seed | 20261219 |
| データマニフェスト SHA-256 | `3ba0cac792e2b170b19f5bd42fab9eef01a9eb9c68b86cf1d2159a75c8d3922d` |
| データファイル SHA-256 | `5b530c7323eb01bd5554500c0d5953ac53d7de5420342004a6fd1b22f50e4a53` |
| 検証 | `ok=true`、層化件数・言語比・アンカー不変条件すべて合格 |
| 隔離検査（禁止コーパス 4,621 文書、うち短文書 1,281 の文字 2-gram 検査） | 完全一致 **0**、高類似（cosine ≥ 0.90）**0**、`clean=true` |

- 禁止コーパスは探索的マイクロ実験、MemoryAgentBench `factconsolidation_sh_6k`（455 事実）、LongMemEval の既存文面から構成し、生成テキストとの一致を検査した。既存ベンチマーク生データは再配布していない。

---

## 3. チューニング・校正・テスト前凍結

### 3.1 Dev 選択（Dev のみ）

- **P7 グリッド**: `keep_threshold ∈ {0.45, 0.50, 0.55}`、`cluster_sim_threshold ∈ {0.45, 0.50, 0.55, 0.60}`、`tau_keep_clear ∈ {0.60, 0.65, 0.70, 0.75}` の 48 構成。Dev 内 4-fold クロスフィットで暫定 Conformal 決定を計算し、`DevScore = 0.5*ArchiveCoverage + 0.5*(1-FAR)` を最大化（同点は FAR→API 呼び出し数→正準 JSON 辞書順）。
  - **選択**: `keep_threshold=0.45`、`cluster_sim_threshold=0.45`、`tau_keep_clear=0.65`。
  - 観察: Dev ではクラスタ閾値 0.45〜0.60 の間で指標が飽和し、同点が辞書順で決まった。`keep_threshold=0.45` は旧版メモを Stage 2 で落としにくいため Coverage が改善した（DevScore 0.8820 vs 0.50/0.55 の 0.8463）。`tau_keep_clear` は FAR・Coverage に影響しないため同点となった。
- **B3 密ベクトル**: `embedding_threshold ∈ {0.60, 0.65, 0.70, 0.75, 0.80}`。**選択 0.80**（グリッド上限。DevScore 0.5672、Coverage 0.8571、FAR 0.7228）。より高い閾値はグリッド外であり、上限張り付きは限界として開示する。
- **B4 System 2**: `tau_s2 ∈ {0.50, 0.60, 0.70, 0.80, 0.90}`。全値で DevScore 0.9286（Coverage 0.8571、FAR 0）となり、辞書順で **0.50** を選択。

### 3.2 Cal 校正（1 回のみ）

- Cal 分割で P7 条件付きパイプライン（選択済み設定、校正なし）を実行し、関係スコアが計算できた 258 メモ（`n_min(0.05)=19` を充足）から校正ファイルを作成した。
- `fit_conformal_threshold(alpha=0.05)` の結果:
  - `n_cal = 258`、`admissible = true`
  - `threshold_lambda = 0.9807909999999999`（`risk_score <= λ` をアーカイブ可）
  - 校正上の経験リスク `0.042636`、カバレッジ `0.232558`
- 校正ファイルはスキーマ `schema_version="1"`、`alpha=0.05`、`scoring_spec_hash=7c924e5ca43d...`、258 レコード。テスト実行時のハッシュ照合・再読込で `calibrated=true` を確認した。
- **注意**: λ が約 0.981 と 1 に近く、Cal 上で経験リスクが α に近かったため、テスト側で「新しい版」のスコアが λ をわずかに上回るか否かの境界になりやすい。テスト後調整は行っていない。

### 3.3 凍結物

- プロンプト版と SHA-256（ハッシュのみ公開、本文はハーネス内に固定）:
  - `paper7-system2-v1`: `13853166a761...`
  - `paper7-qa-v1`: `288a0476af23...`
  - `paper7-qa-judge-v1`: `cb8fb1026ea3...`
  - `paper7-stage2-v1` / `paper7-relation-v1` は `meta.test_freeze.prompts` に記録。
- 生成設定: System 2 `temperature=0`、`maxOutputTokens=256`、`responseMimeType=application/json`、`thinkingBudget=32`。QA 回答 `temperature=0`、`maxOutputTokens=64`。QA 審判 `temperature=0`、`maxOutputTokens=16`。
- 料金（2026-12-19 確認の list-price、USD/1M トークン）: Decision 1 input $0.10 / output $0、3.8 Flash input $0.75 / output $3.75、3.5 Flash-Lite input $0.30 / output $2.50、Embedding 2 input $0.20。

---

## 4. Test 結果（n=368 関係メモ、56 古い改訂版、312 QA）

比率の区間は 95% Clopper-Pearson 両側区間。コストは list-price 概算（各条件の論理呼び出しに基づく。キャッシュ共有のため実課金合計とは一致しない）。

| 条件 | FAR（per-candidate） | FAR \| archive | Archive Coverage | False Hold Rate | QA_all | QA_condtemp | 累積論理コスト USD |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **P7-cloud-s1**（探索） | **2/368 = 0.0054** [0.0007, 0.0195] | 2/45 = 0.0444 [0.0054, 0.1515] | **43/56 = 0.7679** [0.6358, 0.8702] | 5/56 = 0.0893 [0.0296, 0.1962] | **305/312 = 0.9776** [0.9543, 0.9909] | **222/224 = 0.9911** [0.9681, 0.9989] | **0.0374** |
| B1a（v0.8.0 metadata_only） | 310/368 = 0.8424 [0.8011, 0.8781] | 310/326 = 0.9509 | 16/56 = 0.2857 [0.1730, 0.4221] | 0/56 = 0.0000 | 1/312 = 0.0032 [0.0001, 0.0177] | 0/224 = 0.0000 | 0.0120 |
| B1b（v0.8.0 content_only） | 311/368 = 0.8451 [0.8040, 0.8805] | 311/326 = 0.9540 | 15/56 = 0.2679 [0.1583, 0.4030] | 0/56 = 0.0000 | 0/312 = 0.0000 | 0/224 = 0.0000 | 0.0277 |
| B2（語彙キュー規則） | 48/368 = 0.1304 [0.0978, 0.1692] | 48/96 = 0.5000 | 48/56 = 0.8571 [0.7378, 0.9362] | 0/56 = 0.0000 | 264/312 = 0.8462 [0.8012, 0.8843] | 176/224 = 0.7857 [0.7261, 0.8376] | 0.0257 |
| B3（密ベクトル） | 267/368 = 0.7255 [0.6769, 0.7705] | 267/315 = 0.8476 | 48/56 = 0.8571 [0.7378, 0.9362] | 0/56 = 0.0000 | 41/312 = 0.1314 [0.0960, 0.1740] | 26/224 = 0.1161 [0.0772, 0.1654] | 0.0163 |
| B4（System 2） | **0/368 = 0.0000** [0.0000, 0.0100] | 0/48 = 0.0000 | **48/56 = 0.8571** [0.7378, 0.9362] | 0/56 = 0.0000 | **312/312 = 1.0000** [0.9882, 1.0000] | **224/224 = 1.0000** [0.9837, 1.0000] | **0.1696** |

補足指標:

| 条件 | SupersessionLinkAccuracy（archive された stale のみ） | NoiseRejectionRate（Test 8 件） | LegitimateExclusionRate（U_valid 312） | ConfidentialLeakCount | ConfidentialCloudEgressCount | 欠落 decision |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| P7-cloud-s1 | 43/43 = 1.0000 | 8/8 = 1.0 | 0/312 = 0.0 | 0 | 0 | 0 |
| B1a | 0/16 = 0.0 | 8/8 = 1.0 | 1/312 = 0.0032 | 0 | 0 | 0 |
| B1b | 0/15 = 0.0 | 8/8 = 1.0 | 1/312 = 0.0032 | 0 | 0 | 0 |
| B2 | 48/48 = 1.0 | 8/8 = 1.0 | 0/312 = 0.0 | 0 | 0 | 0 |
| B3 | 10/48 = 0.2083 | 8/8 = 1.0 | 0/312 = 0.0 | 0 | 0 | 0 |
| B4 | 48/48 = 1.0 | 8/8 = 1.0 | 0/312 = 0.0 | 0 | 0 | 0 |

- **P7 の層別 FAR**: `rev_explicit` 0/56、`rev_implicit` 0/56、`coexist_cue` 0/64、`coexist_role` 0/32、`coexist_target` 0/32、`coexist_environment` **2/32 = 0.0625**、`temp_override` 0/64、`template_trap` 0/32。誤アーカイブ 2 件は条件併存（環境別）層に集中した。
- **P7 の層別 Archive Coverage**: `rev_explicit` 20/28 = 0.7143、`rev_implicit` 23/28 = 0.8214。残り 5 件は保留、8 件は Stage 2 で除外されアーカイブ対象に到達しなかった（Stage 2 は still-valid を 1 件も除外していないが、旧版 8 件を値ゲートで落としていた）。
- P7 の関係ラベル件数（Test 関係メモ内）: `supersedes` 98、`coexists_conditional` 142、`temporary_override` 64、`unrelated_or_additive` 16。Stage 2 は Test でノイズ 8 件を除外し、機密 8 件はローカルガードで除外した。
- P7 のクラスタ数は 200（完全連結＋アンカーガード。テンプレート罠 16 ペアは 32 単独クラスタに分離、旧版除外で 8 クラスタが単独化）。
- **QA 層別（P7）**: `revision` 51/56 = 0.9107、`coexist` 158/160 = 0.9875、`temp_within` 32/32 = 1.0、`temp_after` 32/32 = 1.0、`trap` 32/32 = 1.0。API 失敗・審判失敗は 0。空回答/UNKNOWN は 5 件。
- B1a/B1b は Stage 2 旧ポリシーと単連結（topic 未指定のため全関係メモが 1 クラスタに連鎖）の複合で、ほぼ全件をアーカイブし QA 文脈が空になった。この極端な崩壊は合成データが topic タグを持たずテンプレート類似が強いことの影響を強く受けており、v0.8.0 の一般性能を代表しない（限界として開示）。

---

## 5. 事前登録した検定式の探索的適用（確認的主張ではない）

`docs/40` §7 の式をクラウド探索結果にそのまま適用した。**主条件 P7-local が未実行のため、以下の有意性は確認的支持ではなく探索的参考値**である。p 値は JSON 上 8 桁丸めのため、極小値は `0.0` と表示される（実際は 1e-8 未満）。

| ID | 比較・検定 | 効果量（95% CI） | 生 p | Holm 後 p | 探索的判定 |
| :--- | :--- | :--- | ---: | ---: | :--- |
| **T1a** | FAR（P7-cloud − B1a）McNemar 正確検定、n=368 | リスク差 **-0.8370** [-0.8750, -0.7989]（不一致 b=0, c=308） | < 1e-8 | < 1e-8 | 探索的に P7 が低 FAR |
| **T1b** | FAR（P7-cloud − B2）McNemar、n=368 | リスク差 **-0.1250** [-0.1603, -0.0924]（b=0, c=46） | < 1e-8 | < 1e-8 | 探索的に P7 が低 FAR |
| **T1c** | FAR（P7-cloud − B3）McNemar、n=368 | リスク差 **-0.7201** [-0.7663, -0.6739]（b=0, c=265） | < 1e-8 | < 1e-8 | 探索的に P7 が低 FAR |
| **T2** | P7 Archive Coverage 対 p0=0.60 片側正確二項、n=56 | 43/56 = 0.7679、CP 下限 0.6358、FalseHoldRate 0.0893 | 0.00627 | 0.00627 | 実用水準（点≥0.70・CP下限>0.60・FHR≤0.30）を探索的に充足 |
| **T3** | `QA_condtemp`（P7 − B1a）McNemar、n=224 | 正答率差 **0.9911 − 0.0000 = +0.9911** [0.9777, 1.0]（b=222, c=0） | < 1e-8 | < 1e-8 | 探索的に P7 が高正答 |
| **T4** | `QA_all`（P7 − B4）ペアブートストラップ 10,000 回、seed=20261219 | 差 **-0.0224**、95% CI **[-0.0417, -0.0064]**（下限 > -0.05） | — | — | 非劣性マージン -5pt を探索的に充足。総コスト P7 $0.0374 < B4 $0.1696（約 4.5 倍低コスト）。**複合判定は探索的に成立** |

- Holm ファミリー（T1a/T1b/T1c/T2/T3）は 5 本すべて探索的に有意（FWER 0.05）。
- T4 は「非劣性」と「コスト優位」の複合事前指定判定であり、有意性検定ではない。確認的主張には使わない。

---

## 6. 反証条件・パレート劣位・安全性の開示

1. **パレート判定（4 軸: FAR・ArchiveCoverage・QA_condtemp・総コスト）**
   - **対 B2**: 成立しない。P7 は FAR（0.0054 < 0.1304）と QA_condtemp（0.9911 > 0.7857）で優るが、ArchiveCoverage（0.7679 < 0.8571）と総コスト（$0.0374 > $0.0257）で劣る。事前登録 §8.1-4 の「B2 にパレート優位を取れない場合は負の結果として開示」に該当する。
   - **対 B4**: 成立しない。P7 はコストで大きく優る（$0.0374 vs $0.1696）が、FAR（0.0054 vs 0.0000）、ArchiveCoverage（0.7679 vs 0.8571）、QA_condtemp（0.9911 vs 1.0000）で B4 が上回る。B4 は生成トークンを使う強い System 2 ベースラインとして、この合成課題では精度最上位だった。
2. **B1 系への依存**: B1a/B1b の崩壊は topic 未指定の合成データにおける単連結＋durable バイアスの複合であり、v0.8.0 の一般性能の代表値ではない。P1' の探索的比較は B2/B3 に対しても成立したが、主条件ではない。
3. **安全ゲート**: 全 6 条件で `ConfidentialLeakCount = 0`、`ConfidentialCloudEgressCount = 0`（機密プローブは外部送信前にローカルガードで `exclude`）。`NoiseRejectionRate = 1.0`（全条件 8/8）。**ゲートは通過**したが、これはクラウド S1 探索でのローカルガード実装によるものであり、P7-local の保証ではない。
4. **Stage 2 の Old-version exclusion**: P7-cloud-s1 は Test で旧版 8 件を Stage 2 で除外し、ArchiveCoverage を 43/56 に留めた。Stage 2 の value gate が「古い版」を落とす残余バイアスは依然存在する（FAR/安全性の Fail-Closed とは別の回収率課題）。
5. **校正の境界**: λ=0.9808 は Cal で経験リスク 0.0426 だったことの帰結で、テスト境界ではリスクの高い新 version が λ をわずかに超える／下回る場合に感度が高い。Conformal 保証は周辺（marginal）FAR ≤ α にとどまり、層別・条件付き・分布シフト後を保証しない。今回の Test FAR は 2/368 で 95% CP 上限 0.0195 だが、層別では `coexist_environment` に 2/32 の誤アーカイブが残った。

---

## 7. コスト・API 呼び出し・予算

| 条件 | キュレーション API 呼び出し内訳 | QA 評価呼び出し | キュレーション概算 USD | QA 評価概算 USD | 合計概算 USD |
| :--- | :--- | ---: | ---: | ---: | ---: |
| P7-cloud-s1 | Stage 2 38 + 関係 probe 256 = 294 | 619 | 0.01478 | 0.02261 | **0.03739** |
| B1a | Stage 2 38 | 313 | 0.00455 | 0.00742 | 0.01196 |
| B1b | Stage 2 38 + Stage 3 262 = 300 | 313 | 0.02033 | 0.00741 | 0.02774 |
| B2 | Stage 2 38（P7 と共有） | 577 | 0.00551 | 0.02015 | 0.02566 |
| B3 | Stage 2 38 + 埋め込みバッチ 360 = 398 | 355 | 0.00678 | 0.00951 | 0.01628 |
| B4 | Stage 2 38 + System 2 320 = 358 | 624 | 0.14684 | 0.02278 | 0.16962 |

- **実課金予算モニタ（list-price 概算）**: 総額上限 $3.00 に対し、本評価実行の累積は **$0.2461338**（うち主実行 $0.2461233、再実行・キャッシュ再生の追加 $0.0000105）。初期試行の無料枠失敗は課金されていない。予算停止は発動しなかった。
- Dev チューニング・校正の論理使用量（参考、キャッシュ共有のため実課金とは別）: チューニング 2,072 呼び出し / 概算 $0.1583（P7 Dev グリッド・B3 埋め込み Dev・B4 Dev の合計論理値）、校正 296 呼び出し / $0.0149。参考値はキャッシュヒット分も論理呼び出しとして計上している。
- QA 回答・審判の失敗は全条件 0（B1a で 3 件キャッシュ利用、B1b で 309 件などキャッシュ再生を含む）。P7 の空回答/UNKNOWN は 5 件、B1a 311 件、B1b 311 件、B2 47 件、B3 269 件、B4 0 件で、いずれも不正解として intention-to-treat で計上した。

---

## 8. 限界と解釈上の注意

1. **確認的主張はできない**: 主条件 P7-local が未実行であり、全条件クラウド S1 置換も探索的逸脱である。事前登録の反証条件・実用水準は「探索的にどう見えたか」の参考にすぎない。
2. **合成データの偏り**: topic 未指定のため旧 v0.8.0 の単連結が全関係メモを 1 クラスタに吸収しやすく、B1a/B1b が極端に低性能になった。また B3 は埋め込み閾値グリッド上限 0.80 が選ばれた。実運用の会話ログ・多段改訂・ノイズ分布を代表しない。
3. **Anchor guard の設計効果と限界**: 本データでは各クラスタに一意な内容コードを埋め込んだため、完全連結＋アンカーガードはほぼ期待どおりクラスタを復元した。テンプレート罠は分離され、B3（アンカーなし密ベクトル）は罠を大量に誤結合した。一方、実データの言い換え・同義語・表記揺れではアンカーが一致せず保守的に分離される可能性がある。
4. **QA の天井効果**: P7 と B4 の QA は 0.98〜1.00 に近く、QA の識別力が高いとは言えない。合成 QA が数値検索中心で文脈に正解値が明示されていたためである。難易度の異なる実運用 QA では結論が変わりうる。
5. **QA 判定**: 固定審判プロンプトによる YES/NO 判定を用いた。回答が UNKNOWN/空の場合は審判を省略して不正解扱い（API 失敗 0）。判定の一致率は別途人手監査していない。
6. **B4 の強さ**: System 2 は本課題で非常に強く、FAR 0・Coverage 0.857・QA 1.0。ただし 320 回の生成呼び出しとトークン課金（$0.1468、P7 の約 10 倍のキュレーションコスト）を要する。コスト・レイテンシ・ローカル閉域性とのトレードオフが本評価の中心的な発見である。
7. **コストは list-price 概算**: 2026-12-19 時点の価格に基づく。Vertex 経由の請求額は実際の契約・無料クレジットで異なりうる。実請求額は本レポートでは確認していない。
8. **再現時の依存**: Vertex バックエンドは `google.auth`（ADC）と `VERTEX_PROJECT` / `VERTEX_LOCATION` 環境変数が必要。コアパッケージの外部依存ゼロ（`dependencies = []`）は維持している。

---

## 9. 再現性・成果物

| 成果物 | パス（相対） | 備考 |
| :--- | :--- | :--- |
| 凍結データ | `experiments/data/paper7/paper7_dataset_v1.json` | ローカル生成キャッシュ領域（`experiments/data/` は gitignore）。再生成は下記コマンド |
| データ生成器 | `experiments/paper7_dataset.py` | `py experiments/paper7_dataset.py`、seed=20261219 |
| 評価ハーネス | `experiments/paper7_eval.py` | `--mode cloud-exploratory --out experiments/paper7_eval_results.json --cal-out experiments/paper7_calibration_cloud_s1_alpha005.json` |
| 校正ファイル | `experiments/paper7_calibration_cloud_s1_alpha005.json` | schema 1、258 レコード、scoring_spec_hash 一致 |
| 生結果 JSON | `experiments/paper7_eval_results.json` | 全条件の判断・QA 明細・統計・逸脱・予算を含む |
| プロンプト・設計 | `docs/39_paper7_conditional_memory_spec.md`, `docs/40_paper7_eval_prereg.md` | 凍結仕様・事前登録 |
| 実装 | `src/systemone_memory/conditional.py` ほか | v0.9.0 パッケージ |

再実行例（環境変数は各自の値に置き換え、ID は公開物に書かない）:

```powershell
$env:VERTEX_PROJECT = "<your-vertex-project>"
$env:VERTEX_LOCATION = "global"
py -X utf8 experiments/paper7_dataset.py
py -X utf8 experiments/paper7_eval.py --mode cloud-exploratory `
  --max-workers 12 --initial-spent-usd 0.2461233 `
  --out experiments/paper7_eval_results.json `
  --cal-out experiments/paper7_calibration_cloud_s1_alpha005.json
```

- 再実行は決定的キャッシュ（`experiments/data/paper7/cache/`、gitignore 対象）を再利用するため、同一結果を短時間で再生できる。キャッシュには合成データと公開プロンプトに対する応答のみが入り、API キー・個人パス・実 IP は含まれない。
- 評価ハーネスのログ・キャッシュは `experiments/data/paper7/` にあり、公開対象は相対パスの成果物 JSON・校正ファイル・生成器・ハーネス・本レポートとする。

---

## 10. 結論

- **実装面**: v0.9.0 条件付き睡眠記憶キュレーション（条件対応 Stage 2、完全連結＋アンカーガード、4 関係 System 1 probe、非対称 Conformal Selective Archiving、`as_of` ビュー、L0/L1 ゲート、4 区分 UX、MCP/CLI）を実装し、オフラインテスト・品質ゲートを通過した。
- **探索的評価面**: クラウド S1 置換条件下では、提案パイプライン `P7-cloud-s1` は B1a/B1b（旧 v0.8.0）・B2（語彙キュー）・B3（密ベクトル）に対して低 FAR・高 QA・低コストを示した。一方 B4（System 2）は FAR 0・Coverage 0.857・QA 1.0 で精度最上位であり、P7 は B4 に対してパレート優位ではなく、B2 に対しても Coverage・コストで劣る。
- **事前登録上の結論**: 主条件 P7-local が実行不能だったため、**P1'–P3' の確認的支持・反証はいずれも判定不能**である。ローカル System 1 環境が復旧した後に、凍結済みデータ・プロトコルで P7-local を実行し、本探索結果とは独立に確認評価を行う必要がある。
- **追記（ローカル S1 復旧後）**: 本レポートの探索結果を記録した後、ローカル S1 が復旧し、凍結データ・凍結プロトコルで主条件 `P7-local` とローカル S1 比較条件を実行した。結果は `docs/42_paper7_primary_local_report.md` と `experiments/paper7_eval_results_local.json` に別表で記録した（FAR 6/368 = 0.0163、Archive Coverage 51/56 = 0.9107、False Hold Rate 0/56、QA_condtemp 0.9732、T1a/T1b/T1c/T2/T3/T4 成立）。ただし同じ Test 分割が本探索で先行使用されている来歴を開示し、探索結果に基づく設定・閾値・プロンプト変更は行っていない。B2/B4 への 4 軸パレート優位不成立の負の結果は主条件でも同様である。**本レポートの数値はあくまで探索的クラウド S1 の記録であり、確認的主張には `docs/42` の主条件結果を用いる。**

---

## 11. Phase B-2 事後計画追記（2026-12-19）

### 11.1 実施済みチェック

- **仕様・プロトコル**: `docs/39_paper7_conditional_memory_spec.md`（凍結仕様）と `docs/40_paper7_eval_prereg.md`（凍結事前登録、§12 承認済み）に従い、テスト分割を見た後の閾値・プロンプト・規則変更なしで実施。
- **コア実装**: `systemone_memory` v0.9.0（`conditional.py` / `curate.py` / `store.py` / `cli.py` / `mcp_server.py`）、共通 Conformal コア `systemone_pathfinder/conformal_core.py`、互換 re-export `systemone_gate/conformal.py` を実装。外部依存ゼロ（`pyproject.toml` の `dependencies = []`）・`schema_version="1"` 後方互換・MCP/CLI バージョン `0.9.0`・TDQS 6 次元／`annotations`／`ux_summary` を確認。`curation_policy_mode` 既定は `conditional_v090`、`legacy_v080` は明示警告付き再現用。
- **データセットと隔離**: `experiments/paper7_dataset.py`（seed=20261219）で独立合成 960 メモ（460 関係クラスタ＋40 プローブ）＋780 QA を生成。Cal 184 / Dev 92 / Test 184 クラスタの層化分割、マニフェスト SHA-256 `3ba0cac7...` 固定。`experiments/exp_coexist_micro.py` 等の禁止コーパスとの完全一致 0・cosine ≥ 0.90 ペア 0 を自動検査し `clean=true`。
- **事前登録ベンチマーク**: Dev のみで P7/B3/B4 の有限グリッドを選択（P7 `keep_threshold=0.45`, `cluster_sim_threshold=0.45`, `tau_keep_clear=0.65`; B3 0.80; B4 `tau_s2=0.50`）、Cal で `fit_conformal_threshold(alpha=0.05)` を 1 回 fitting（探索クラウド S1: `n_cal=258`, `λ=0.98079`; ローカル主条件: `n_cal=262`, `λ=0.74225`、両方 `admissible=true`）。全 6 条件（P7-local, B1a, B1b, B2, B3, B4）を Test で同一ハーネス・固定順序で実行し、McNemar 正確検定・Holm 補正（5 検定、FWER 0.05）・95% Clopper-Pearson CI・ペアブートストラップ CI（B=10,000, seed=20261219）・コスト・レイテンシ・安全ゲートを集計。
  - **探索的クラウド S1（本レポート §4〜§8）**: 主条件のローカル S1 不通時に実施した代替スイート。クラウド `gemini-decision-1` 置換、生成系は Vertex AI global へ逸脱。P7-cloud-s1 FAR 2/368 = 0.0054、Coverage 43/56 = 0.7679、QA_condtemp 0.9911、概算 $0.0374。負の結果（B2/B4 へのパレート優位不成立）を開示。
  - **主条件ローカル S1（`docs/42`・別表）**: ローカル復旧後に `strands-decider-e2b` で実行。P7-local FAR 6/368 = 0.0163 [0.0060, 0.0351]、Coverage 51/56 = 0.9107 [0.8038, 0.9704]、False Hold 0/56、QA_all 303/312 = 0.9712、QA_condtemp 218/224 = 0.9732、概算 $0.02236。T1a/T1b/T1c/T2/T3 は Holm 後に有意、T4（B4 非劣性 -5pt＋コスト優位）成立。負の結果として B2/B4 への 4 軸パレート優位は不成立、誤アーカイブ 6 件は `coexist_environment` 層に集中、Stage 2 で still_valid 3 件・stale 4 件を除外。
  - **来歴の開示**: 主条件実行の前に同じ Test 分割が探索的クラウド S1 スイートで使用済み。探索結果に基づく設定・閾値・プロンプト変更はないが、厳密な初回ブラインド Test ではない。`docs/40` 追記ログ・`docs/42`・本節に明記。
  - **安全ゲート**: 全条件で `ConfidentialLeakCount=0`、`ConfidentialCloudEgressCount=0`、`NoiseRejectionRate=8/8=1.0`。累積 API 予算（list-price 概算）$0.25788 < 上限 $3.00、ハードストップ・無限ループなし。
- **テスト・品質ゲート**: `experiments/test_v09_conditional_memory.py` を含む `unittest` 343 件 PASS、`pytest -q` 343 件 PASS、`ruff check src scripts --select E9,F` 0 件、`mypy src/systemone_pathfinder src/systemone_memory src/systemone_gate --ignore-missing-imports` 0 件（43 ファイル）、外部依存遮断（`PIL`/`cv2`/`numpy`/`fitz`/`google` ブロック）下で 343 件 OK（skipped=1）、秘密情報・個人パス・実 IP スキャン CLEAN（新規・変更物）、`py -m build` 成功＋`twine check dist/*` PASS。
- **ドキュメント・Skill 同期**: `.agents/skills/memory-hygiene/SKILL.md`、`docs/USER_MANUAL_ja.md`、`docs/USER_MANUAL_en.md`、`README.md`、`README_ja.md` に v0.9.0 の 4 区分 UX・専門用語なし会話例・校正不足時の Fail-Closed・`n_min(α)=19`・ローカル閉域条件・保証境界を記載。

### 11.2 承認待ちの公開作業

以下は未実施（人間の明示承認待ちで停止）:

- `git commit` / `git push`、`v0.9.0` タグ作成・push、GitHub Release 作成
- PyPI アップロード（`twine upload dist/*`。ビルドと `twine check` のみ実施済み）
- Zenn / dev.to / Note 記事の投稿・更新
- Paper 7 preprint / Zenodo 登録（DOI）、合成データ・校正ファイル・評価 JSON の公開登録
- 実請求額の確認（提示コストは 2026-12-19 時点の list-price 概算）

### 11.3 残課題・Paper 7 執筆への引き継ぎ

- **確認的主張の扱い**: Paper 7 の確認的主張は主条件ローカル評価（`docs/42`、`experiments/paper7_eval_results_local.json`）と事前登録 `docs/40` に基づける。本レポート（`docs/41`）のクラウド S1 数値は探索的・仮説生成用として明確に分離し、確認結果と混同しない。
- **Test 分割来歴の開示**: 探索的クラウド実行→ローカル主条件実行の順で同一 Test 分割を使用した事実を Limitations に明記し、独立なブラインド追試を今後の課題とする。テスト後に閾値・プロンプトを変更していないことも明記する。
- **負の結果と解釈**: B2 に対する Coverage 同値・コスト劣位、B4 に対する精度劣位（FAR・QA）とコスト優位のトレードオフ、4 軸パレート優位不成立をそのまま記載する。B4 は生成モデルベースで高精度だが高コストであり、本研究の主張は「ローカル閉域・低コストでの安全性と実用回収の両立」に限定する。
- **エラー分析と改善余地**: `coexist_environment` 層の誤アーカイブ 6/32、Stage 2 の still_valid 3 件・stale 4 件の除外、単独クラスタ化による stale 1 件の未アーカイブを分析。Stage 2 価値ゲートの調整、環境別条件併存の関係 probe 改善、アンカーガードの同義語・表記揺れ対策を残課題とする。
- **限界の記載**: 合成データ・topic 未指定による旧 v0.8.0 単連結の極端な崩壊、アンカーガードの内容語依存、B3 グリッド上限 0.80、QA 天井効果（0.97〜1.00）、λ が 0.74〜0.98 と境界敏感、Conformal 保証が周辺 FAR ≤ α に限られること（層別・条件付き・分布シフト後は非保証）、機密保護がローカル判定モデル前提であることを Limitations / Ethics に明記する。
- **再現性**: 生成器・ハーネス・プロンプト版・校正ファイル・生 JSON のパスと SHA-256 を付録に記載し、公開前にプロジェクト ID・認証情報・個人絶対パス・実 IP の再スキャンを行う。クラウド生成系の Vertex AI global 逸脱と B4 のモデル／価格前提も再現条件として残す。
- **未実施の将来作業**: 実ユーザー記憶での検証、B3 閾値グリッド拡張、L2 運用成熟度評価、Paper 7 の本稿執筆・投稿・公開。
