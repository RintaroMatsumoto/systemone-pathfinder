# 次期研究（Phase 5〜6）検証・実装ハンドブック

作成日: 2026-12-09  
対象読者: 実装・ベンチマーク検証担当エージェント（Gemini 4 Hydrogen 等）  
親計画書: [09_decision_sort_and_filing_plan.md](09_decision_sort_and_filing_plan.md)（Rev.2）  
前作ベンチマーク基準: [04_benchmark_report.md](04_benchmark_report.md) / [06_formal_verification_plan.md](06_formal_verification_plan.md)

> [!IMPORTANT]
> 本ドキュメントは **Layer 1（論文・数理検証層）** の実装と実験を、解釈のブレなく・外部依存ゼロで完走するための実行仕様書である。  
> **必ず「Phase 5（API \$0 の固定シード合成検証）」を全件パスしてから、「Phase 6（実機 API 検証）」へ進むこと。**

---

## 0. 厳守ガードレール（最初に必ず確認すること）

1. **外部依存ゼロ（Python 3.10+ 標準ライブラリのみ）**
   - `pyproject.toml` の方針通り、`numpy`・`scipy`・`scikit-learn` 等は一切使わないこと。
   - 線形代数（HodgeRank の最小二乗）や統計検定は、本ドキュメント記載の stdlib アルゴリズムおよび既存の `systemone_pathfinder.stats` を使うこと。
2. **Layer 1 と Layer 2 の厳密分離**
   - 本フェーズのコードに `input()` 等の対話 I/O や実ファイル移動（`shutil.move` / `os.rename`）を**絶対に混ぜないこと**。
   - ユーザー判断はすべて関数注入 `oracle_fn` で抽象化し、ファイル仕訳は純粋な計画データ（`FilingPlan`）を返す Dry-run 設計にすること。
3. **API 暴走・無限ループの防止**
   - すべてのソート・仕訳・基準特定クラスに `max_api_calls` 上限（既定例：500）と、ペア比較結果のインメモリキャッシュを設けること。
   - 1 リクエストに含める並列 `noul` 質問数は最大 **10 問** とし、System 1 の設計鉄則（RTT 最小化）を守ること。
4. **コード品質**
   - PEP 8 準拠、全関数の引数・戻り値に型ヒント（Type Hinting）、主要クラス・関数に日本語 Docstring を記載すること。
   - エンドポイントや API キーは `.env`（`PathfinderConfig`）から読み込み、ハードコーディングしないこと。
5. **結果の一次ソース保存**
   - すべての実験結果は JSON（`experiments/phase5_synthetic_results.json` 等）へ生データ込みで保存し、レポート（`docs/11_phase5_6_benchmark_report.md`）には JSON の確定値のみを転記すること。

---

## 1. 既存モジュールの再利用マップ（車輪の再発明禁止）

以下の既存モジュールをそのまま import して再利用すること。

| モジュール | 再利用するクラス・関数 | 用途 |
| :--- | :--- | :--- |
| `systemone_pathfinder.client` | `DecisionClient`, `SystemOneResponse`, `MockDecisionClient` | 全アルゴリズムの統一クライアント抽象・合成テスト用モック |
| `systemone_pathfinder.providers` | `create_client`, `GeminiDecisionClient` | `.env` 設定からのプロバイダ切替（`mock` / `systemone` / `gemini`） |
| `systemone_pathfinder.config` | `PathfinderConfig` | 設定読み込み |
| `systemone_pathfinder.calibration` | `clip_prob`, `apply_temperature_scaling`, `apply_binary_temperature_scaling`, `prob_to_cost` | 確率クリッピング・温度補正・$-\log p$ コスト変換 |
| `systemone_pathfinder.tree_search` | `Pathfinder`, `TreeNode`, `TreeAdapter`, `FoundTarget` | デシジョン仕訳のルーティング層（Layer A） |
| `systemone_pathfinder.sprt` | `SPRTMonitor`, `SPRTStatus` | デシジョン仕訳の Open-Set 棄却判定（`mode="beta_density"`） |
| `systemone_pathfinder.akinator` | `AkinatorSearcher`, `Hypothesis`, `AkinatorResult` | 能動ユーザーニーズ特定（Track C） |
| `systemone_pathfinder.stats` | `mcnemar_exact_test`, `wilcoxon_signed_rank_test`, `clopper_pearson_ci`, `bootstrap_ci` | 全実験の有意差検定・95% 信頼区間算出 |
| `experiments/llm_baseline_client.py` | 既存の汎用 LLM クライアント | Phase 6 の Extract-then-Sort / LLM Pairwise / LLM 要約分類ベースライン比較用 |

---

## 2. Track A：デシジョンソート（`src/systemone_pathfinder/decision_sort.py`）

### 2.1 データ構造（Dataclass 定義）

```python
@dataclass(frozen=True)
class SortItem:
    item_id: str
    title: str
    preview_text: str        # Stage 1 用（タイトル＋冒頭 300 文字）
    full_text: str           # Stage 2 用（先頭＋中間＋末尾 最大 1500 文字）
    metadata: Dict[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class PairwiseEdge:
    i: int                   # 要素インデックス
    j: int
    prob_i_before_j: float   # P(item_i が item_j より前) in (0, 1)
    log_odds: float          # Y_ij = log(p / (1 - p))（対称化済み）
    stage_used: int          # 1 (preview) または 2 (full_text)

@dataclass(frozen=True)
class HodgeAnalysis:
    scores: List[float]      # 各要素の最小二乗スコア s_i（大きいほど上位／前方）
    curl_ratio: float        # 非推移性エネルギー比 in [0.0, 1.0]（高いほど循環・破綻）
    high_curl_edges: List[Tuple[int, int, float]]  # 残差 |Y_ij - (s_i - s_j)| 上位エッジ

@dataclass
class SortPlan:
    ordered_ids: List[str]
    scores: Dict[str, float]
    curl_ratio: float
    ambiguous_pairs: List[Tuple[str, str, float]]  # Layer 2 確認用（p が 0.5 付近 or 高 Curl）
    api_calls: int
    rtt_rounds: int          # 直列ラウンド数（並列化効果の指標）
    stage2_escalations: int  # Progressive Context で深読みした回数
    total_latency_ms: float
    total_input_tokens: int
    total_output_tokens: int
```

### 2.2 必須アルゴリズム 1：連続確率 HodgeRank ＋ CurlRatio（stdlib 実装仕様）

ペア比較グラフ $G = (V, E)$ 上で、各観測ペア $(i, j)$ の連続確率 $p_{ij} = \text{clip}(P(i \prec j), \epsilon, 1-\epsilon)$（$\epsilon = 10^{-4}$）から対数オッズを得る。
位置バイアスを抑える対称化を行う場合（または双方向観測時）は次式とする：
$$Y_{ij} = \frac{1}{2}\left(\log\frac{p_{ij}}{1 - p_{ij}} - \log\frac{p_{ji}}{1 - p_{ji}}\right), \qquad Y_{ji} = -Y_{ij}$$
（単方向観測のみの高速モードでは $Y_{ij} = \log\frac{p_{ij}}{1-p_{ij}}, Y_{ji} = -Y_{ij}$ とする。）

**最小二乗問題**: $\min_{s \in \mathbb{R}^N} \sum_{(i,j)\in E} (s_i - s_j - Y_{ij})^2$ は、グラフ・ラプラシアン連立一次方程式 $L s = b$ と厳密に等価である：
- $b_i = \sum_{j \in \mathcal{N}(i)} Y_{ij}$
- $(L s)_i = \deg(i)\, s_i - \sum_{j \in \mathcal{N}(i)} s_j$

**stdlib 実装手順（反復法：ガウス・ザイデル / 減衰ヤコビ法、$O(|E| \cdot \text{iter})$、20 行程度で実装可能）**:
1. 初期化：$s_i \leftarrow 0.0$（全 $i \in \{0, \dots, N-1\}$）。
2. 最大 `max_iter = 500` 回反復（収束判定 $\max_i |s_i^{\text{new}} - s_i| < 10^{-7}$）：
   - 各ノード $i$（$\deg(i) > 0$）について：
     $$s_i \leftarrow \frac{b_i + \sum_{j \in \mathcal{N}(i)} s_j}{\deg(i)}$$
   - ゲージ固定（ドリフト防止）：平均 $\bar{s} = \frac{1}{N}\sum_i s_i$ を全要素から引く（$s_i \leftarrow s_i - \bar{s}$）。
3. **非推移性エネルギー比（CurlRatio）の算出**:
   $$\text{TotalEnergy} = \sum_{(i,j)\in E} Y_{ij}^2, \qquad \text{ResidualEnergy} = \sum_{(i,j)\in E} \left(Y_{ij} - (s_i - s_j)\right)^2$$
   $$\mathrm{CurlRatio} = \begin{cases} \frac{\text{ResidualEnergy}}{\text{TotalEnergy}} & (\text{TotalEnergy} > 10^{-12}) \\ 0.0 & (\text{otherwise}) \end{cases}$$
4. 出力順位：`s_i` の降順（$s_i > s_j \iff i \prec j$）。また残差 $|Y_{ij} - (s_i - s_j)|$ が最大のエッジ上位を `high_curl_edges` として返す。

> [!TIP]
> 比較対象として **Bradley-Terry MM アルゴリズム** も 15 行で実装できる（$w_i \leftarrow \frac{\sum_{j \in \mathcal{N}(i)} p_{ij}}{\sum_{j \in \mathcal{N}(i)} \frac{1}{w_i + w_j}}$ を正規化しながら反復）。HodgeRank と同一グラフで比較すると論文の厚みが増す。

### 2.3 必須アルゴリズム 2：Multi-Pivot 並列分割ソート ＋ Progressive Context

逐次二分挿入の RTT 爆発を防ぐため、System 1 の並列 `noul`（1 リクエスト最大 10 問）を最大化する。

1. **ステップ 1（アンカー選定と整列）**:
   - 要素数 $N \le M_{\text{leaf}}$（既定 `M_leaf = 8`）なら、そのまま全ペア（最大 28 ペアを 10 問並列 `noul` で 3 リクエスト）評価し、HodgeRank で整列して終了。
   - $N > M_{\text{leaf}}$ の場合、固定シード乱数で $K$ 個のアンカー $A = \{a_1, \dots, a_K\}$（既定 `K = 7`）を選定し、$A$ 内の全ペア（$21$ ペア＝3 リクエスト）を評価して $a_{(1)} \prec a_{(2)} \prec \dots \prec a_{(K)}$ を確定する。
2. **ステップ 2（1 リクエスト並列バケット割り当て）**:
   - 残りの各要素 $x \notin A$ について、**1 リクエストの並列 `noul`（$K=7$ 問同時）** で `P(x is AFTER a_(r) | criterion)` を一括取得する。
     - `state`: 基準 `criterion`（および Track C で得た基準アンカー例示）＋ 対象 `x` とアンカー $a_{(1)}, \dots, a_{(K)}$ の抜粋（Stage 1 プレビュー）。
     - `questions`: `{"after_0": {"type": "noul", "instructions": "..."}, ..., "after_6": ...}`
   - 期待バケット番号 $\hat{b}(x) = \sum_{r=1}^K p(x \succ a_{(r)}) \in [0, K]$ を計算し、整数バケット `idx = round(hat_b)`（$0 \dots K$ の $K+1$ 個）へ振り分ける。
   - **重要（RTT カウント）**: ステップ 2 は要素 $x$ ごとに完全に独立なため、並列実行可能であり、**直列ラウンド数 `rtt_rounds` は $+1$ のみ**（実測では `concurrent.futures.ThreadPoolExecutor(max_workers=4)` 等で安全に並列化可能、ただし API レート制限に注意）。
3. **ステップ 3（再帰分割 ＆ 境界局所検証）**:
   - 各バケット内を再帰的に整列する（$N=100, K=7$ なら再帰深さは高々 2 段）。
   - バケット境界付近（$|\hat{b}(x) - (\text{boundary})| < 0.35$）の要素のみ、隣接バケットの端要素と追加ペア比較して HodgeRank で局所補正する。
4. **段階的コンテキスト読み込み（Progressive Context）**:
   - Stage 1（`preview_text`）で得た確率が曖昧区間 $|p - 0.5| < \delta_{\text{amb}}$（既定 `0.15`、すなわち $p \in (0.35, 0.65)$）に入った比較のみ、Stage 2（`full_text`）へエスカレーションして再評価し、`stage2_escalations += 1` を記録する。

### 2.4 Track A の評価指標（stdlib 実装）

- **Kendall's $\tau$**: 全ペア $\binom{N}{2}$ のうち一致ペア数 $C$ と不一致ペア数 $D$ から $\tau = \frac{C - D}{C + D} \in [-1, 1]$。
- **Spearman's $\rho$**: 正解順位 $r_i^*$ と予測順位 $\hat{r}_i$ から $\rho = 1 - \frac{6 \sum (r_i^* - \hat{r}_i)^2}{N(N^2 - 1)}$。

### 2.5 Track A の実験計画（Exp S0〜S3）

| 実験 ID | 種別 | 検証する仮説・比較内容 | データ条件 | 合格・検証基準 |
| :--- | :---: | :--- | :--- | :--- |
| **Exp S0** | 合成（\$0） | **`H_S1`（並列 RTT と精度）**: 逐次二分挿入 vs Multi-Pivot ($K=7$) vs スパースランダムグラフ＋HodgeRank。<br>**`H_S2`（Curl 破綻検知）**: 循環雑音率 $\gamma \in \{0.0, 0.1, 0.2, 0.4\}$ 注入時の `CurlRatio` と Kendall's $\tau$ の相関。 | $N \in \{20, 50, 100\}$、反転ノイズ $\eta \in \{0.0, 0.1, 0.2\}$、各 30 試行（固定シード `42`）。 | Multi-Pivot が逐次二分挿入に対し直列ラウンド数を $80\%$ 以上削減しつつ $\tau$ が同等以上（Wilcoxon $p < 0.01$）。`CurlRatio` と $(1 - \tau)$ が強い正の相関（$\rho > 0.8$）。 |
| **Exp S1** | 実機 | **前作 Exp 5 接続（Pointwise vs Relative）**: 単項 `score`/`noul` ソート vs Multi-Pivot＋HodgeRank。 | 実文書 25〜30 件（同一プロバイダ `gemini-decision-1` / `strands-decider-e2b`）。 | Relative 方式が Pointwise の $\tau$ を有意に上回る（Wilcoxon）。 |
| **Exp S2** | 実機 | **Task T1 vs Task T2（対 Extract-then-Sort 境界）**:<br>• **Task T1（絶対キー内在）**: 表記揺れ日付あり（`令和6年春`, `2024-11` 等）25 件。<br>• **Task T2（相対順序必須）**: 日付ゼロ・本文内の参照関係（「前回の案を受け〜」）または前提→応用知識順 25 件（**改訂・重複社内文書からの真の最新版特定＝Version Deduplication シナリオを含む**）。<br>• **比較**: `Extract-then-Sort (汎用LLM O(N))` vs `Pointwise S1` vs `Multi-Pivot+HodgeRank S1` vs `汎用LLM Pairwise`。 | 各タスク 25 件（複数シャッフル試行）。指標：$\tau$、$\rho$、Top-1 最新版正答率、総遅延、RTT、総 `output_tokens`。 | T1 では Extract-then-Sort が善戦する一方、**T2（相対必須）で Decision Sort が Extract-then-Sort を $\tau$ で有意に圧倒**し、かつ汎用 LLM Pairwise より大幅に低遅延・`output_tokens = 0` を示す。 |
| **Exp S3** | 実機 | **Progressive Context アブレーション**: 全文常時入力 vs Stage 1→2 段階読み込み（$\delta_{\text{amb}} = 0.15$）。 | Task T2 データ（冒頭にヒントがある文書と末尾にのみヒントがある文書を混在）。 | 精度（$\tau$）劣化なし（または許容内）で、総入力トークン数と平均遅延を有意に削減。 |

---

## 3. Track B：デシジョン仕訳（`src/systemone_pathfinder/decision_filing.py`）

### 3.1 データ構造（Dataclass 定義）

```python
FilingDecisionType = Literal["assign", "reject_open_set", "ambiguous"]

@dataclass(frozen=True)
class FolderView:
    folder_id: str
    folder_name: str
    sample_filenames: Tuple[str, ...]   # 配下の代表ファイル名（最大 8 件）
    sample_headings: Tuple[str, ...]    # 代表 3 ファイルの先頭見出し/冒頭 200 文字
    view_mode: Literal["view_a_name_only", "view_b_folder_summary"]

@dataclass(frozen=True)
class FilingAction:
    source_id: str
    decision: FilingDecisionType
    target_folder_id: Optional[str]     # assign 時の遷移先（reject 時は None）
    routing_prob: float                 # Layer A（相対ルーティング累積確率）
    membership_prob: float              # Layer B（絶対 noul 帰属確率）
    sprt_status: str                    # "accept_h1" / "accept_h0" / "continue"
    routing_path: Tuple[str, ...]       # 辿ったフォルダ経路

@dataclass
class FilingPlan:
    actions: List[FilingAction]
    api_calls: int
    total_latency_ms: float
    total_input_tokens: int
    total_output_tokens: int
```

### 3.2 必須アルゴリズム：FolderView B ＋ 二層 Open-Set 階層仕訳

1. **0ms オンデマンド `FolderView` 生成（`FolderTreeAdapter`）**:
   - ディレクトリを探索木ノード（既存の `TreeNode` / `TreeAdapter` 互換）へ変換する。
   - **`FolderView A`（対照群・高 $\rho$）**: `summary = ""`（フォルダ名のみ）。
   - **`FolderView B`（提案手法・低 $\rho$）**: フォルダ配下のファイル名最大 8 件と、代表 3 件の先頭見出し（または冒頭 200 文字）をオンデマンド読込して `summary` に連結する（事前インデックス構築コスト **0ms**）。
2. **Layer A：相対ルーティング層（既存 `Pathfinder` の反転利用）**:
   - 仕訳対象ファイルの抜粋を `query` として、既存 `Pathfinder(scoring_mode="normalized")` で候補葉フォルダ Top-$M$（既定 `M = 5`）を $-\log(p)$ 優先度探索で収集する。
3. **Layer B：絶対帰属検証 ＆ Open-Set 棄却層（`noul` ＋ Beta SPRT）**:
   - Layer A が見つけた候補フォルダ $f_1, \dots, f_M$ を有望順に評価する。
   - 各候補 $f_k$ に対し、**絶対 `noul`**（「この対象ファイルは、フォルダ $f_k$（既存ファイル例：…）と同一カテゴリに属するか？」）を問い合わせ、必要に応じ `apply_binary_temperature_scaling(p, temperature=T)` で過信補正する（特に `strands-decider-e2b` では $T > 1$ を検証）。
   - 観測確率列 $p_1, \dots, p_k$ を既存の `SPRTMonitor(mode="beta_density")` へ投入する：
     - $p_k \ge \tau_{\text{accept}}$（既定 `0.65`）なら **`assign`（$f_k$ へ確定）**。
     - 途中で `SPRTStatus.ACCEPT_H0` に到達、または全 $M$ 候補がいずれも $\tau_{\text{accept}}$ 未満かつ最大値が $\tau_{\text{reject}}$（既定 `0.40`）未満なら **`reject_open_set`（既存フォルダ該当なし・新カテゴリ候補）**。
     - 中間領域（$\tau_{\text{reject}} \le p_{\max} < \tau_{\text{accept}}$）は **`ambiguous`（Layer 2 でユーザー確認対象）**。
4. **一貫性維持キャッシュ（`dynamic_view_update: bool`）**:
   - バッチ仕訳時、`assign` 確定したファイルのタイトルをインメモリの `FolderView B` キャッシュ末尾へ追加（上限超過時は FIFO 更新）し、後続の類似ファイルが同じフォルダへ吸い込まれやすくする。

### 3.3 Track B の実験計画（Exp F0〜F2）

| 実験 ID | 種別 | 検証する仮説・比較内容 | データ条件 | 合格・検証基準 |
| :--- | :---: | :--- | :--- | :--- |
| **Exp F0** | 合成（\$0） | **`H_F1`（Open-Set 棄却）**: `normalized` 単層 vs 二層分離（相対＋絶対 `noul`/Beta SPRT）。<br>**`H_F2`（匿名化 FolderView）**: フォルダ名を `dir_001` 等に匿名化し、`FolderView A` vs `FolderView B` を比較。 | 深さ 3〜4 の合成フォルダ木（32 葉フォルダ）、テスト 100 件（In-Distribution 70 件 ＋ Open-Set 負例 30 件、固定シード `42`）。 | 二層分離が単層に対し Open-Set 誤配置率（False Assignment Rate）を劇的に削減（McNemar $p < 0.001$）しつつ ID 正答率を維持。匿名化木で View B が View A を有意に上回る。 |
| **Exp F1** | 実機 | **実階層仕訳 ＆ 損益分岐点 $N^*$**: 既存複数カテゴリディレクトリ（深さ 3、20〜30 フォルダ）から各 1〜2 割のファイルを抜き取り（ID 正例 40 件）＋別ドメイン・ノイズ・機密文書（RAG 投入不可の Open-Set 負例 20 件）を混在。<br>**比較**: `Keyword/Ext ルール` vs `Embedding セントロイド k-NN` vs `LLM 要約＋JSON（llama-fs 型）` vs `System 1 二層仕訳（View A / View B）`。 | 指標：ID 正答率、Open-Set 検出率（OOD Recall）、誤配置率、事前構築時間、1 ファイル処理時間、**損益分岐ファイル数 $N^*$**。 | View B が View A とルールベースを有意に上回り、LLM 要約型より大幅に低遅延・`output_tokens = 0`。対 Embedding の損益分岐 $N^*$ を明示算出。 |
| **Exp F2** | 実機 | **連続仕訳の一貫性（Consistency）**: 類似ファイルペア 10 組（計 20 件）を境界曖昧な木へ連続投入。`dynamic_view_update=False` vs `True`。 | 指標：同一ペアが同一フォルダへ仕訳された割合（Pair Consistency Rate）。 | `True` が `False` と同等以上の一貫性を示し、分割ドリフトを抑制できるか定量評価。 |

---

## 4. Track C：能動ユーザーニーズ特定（`src/systemone_pathfinder/criterion_elicitor.py`）

### 4.1 既存 `AkinatorSearcher` への接続仕様

既存の [akinator.py](../src/systemone_pathfinder/akinator.py) を改変せず、上位ラッパーとして実装する。

1. **仮説集合 $H$（`List[Hypothesis]`）**:
   - ソート例：`[chronological（時系列順）, dependency（前提→応用順）, urgency（緊急・重要度順）, readability（入門→専門順）]`
   - 仕訳例：`[by_project（案件別）, by_doctype（文書種別）, by_status（対応ステータス別）, by_year（年度別）]`
2. **具体例ペア質問の生成（Active Pairwise Elicitation）**:
   - 対象アイテム群から多様サンプル（6〜8 件）を取り、候補ペア $(x_a, x_b)$ を 10〜15 組生成する。
   - 各ペアをテキスト質問に変換する：
     - ソート用：`f"Should '{x_a.title}' ({x_a.preview_text[:120]}) come BEFORE '{x_b.title}' ({x_b.preview_text[:120]})?"`
     - 仕訳用：`f"Should '{x_a.title}' and '{x_b.title}' be placed in the SAME folder?"`
   - これをそのまま `AkinatorSearcher.run(hypotheses, candidate_questions, oracle_fn)` に渡す！
   - 情報利得最大のペアだけが選ばれ、仮想オラクル `oracle_fn` との 2〜3 回の応答で潜在基準 $c^*$ が特定される。さらに応答履歴 `trace` のペアを、後段の `DecisionSorter` / `DecisionFiler` へ **基準アンカー（Few-shot 例示）** として渡す。
3. **ソート実行中の 1 問 Active Tie-Break（任意オプション）**:
   - `DecisionSorter` が算出した `curl_ratio > 0.15` または `ambiguous_pairs` が存在する場合、最大残差エッジ $(i^*, j^*)$ 1 ペアだけ `oracle_fn` に問い合わせ、強い確信エッジ（$p = 0.99$ または $0.01$）として上書きして HodgeRank を再計算する。

### 4.2 Track C の実験計画（Exp A0〜A1）

| 実験 ID | 種別 | 検証する仮説・比較内容 | データ条件 | 合格・検証基準 |
| :--- | :---: | :--- | :--- | :--- |
| **Exp A0** | 合成（\$0） | **基準特定の Sample Complexity**: ランダムペア選択 vs `AkinatorSearcher`（情報利得最大ペア選択）。 | 潜在基準数 $M \in \{4, 8, 16\}$、尤度ノイズ 10%、各 40 試行（固定シード `42`）。 | `AkinatorSearcher` がランダム選択に対し有意に少ない質問回数（$O(\log_2 M)$）で 90%+ 正答（Wilcoxon $p < 0.001$）。 |
| **Exp A1** | 実機 | **エンドツーエンド検証（曖昧指示→基準特定→ソート/仕訳）**: ユーザーから「整理して／並べて」という曖昧指示のみ与え、仮想オラクルと最大 3 問対話して基準特定→後段ソート（Exp S2 データ）を実行。さらに多軸混在タスクで 1 問 Active Tie-Break の $\tau$ 改善量を計測。 | 潜在基準 4 択 × 各 5 試行。 | 3 問以内の基準特定率 $\ge 80\%$、かつ特定基準適用後の $\tau$ が無指定（デフォルト）ソートを有意に上回る。 |

---

## 5. Layer 2（UI/UX 層）との JSON 契約スキーマ

Phase 7 で CLI・MCP・GUI を疎結合に接続するため、Core モジュールの結果クラス（`SortPlan`, `FilingPlan`, `AkinatorResult`）は `.to_dict()` メソッドを備え、以下の JSON 形式へシリアライズ可能にすること（UI 側が内部の数式用語を解釈しなくて済む設計）。

```json
{
  "schema_version": "1.0",
  "task_type": "decision_sort | decision_filing",
  "criterion_summary": "特定された自然言語基準（例: 本文の参照関係に基づく時系列順）",
  "confidence_warning": false,
  "needs_user_clarification": [
    {
      "pair_ids": ["doc_04", "doc_11"],
      "prompt": "どちらを先に並べますか？",
      "reason_code": "ambiguous_order | cycle_detected | unknown_category"
    }
  ],
  "plan": [
    {
      "item_id": "doc_01",
      "rank_or_folder": "1 (または docs/architecture)",
      "status": "confident | needs_review | new_folder_suggested"
    }
  ]
}
```

---

## 6. 検証担当（ハイドロジェン）向け ステップバイステップ実行手順＆チェックリスト

迷わずに作業を進めるため、必ず以下の **Step 1 → Step 6** の順番で実行し、各ステップの完了ゲートを確認すること。

### Step 1：Core 3 モジュールの実装（外部依存ゼロ）
- [ ] `src/systemone_pathfinder/decision_sort.py` を作成（`HodgeRank`, `CurlRatio`, `Bradley-Terry MM`, `Multi-Pivot 並列ソート`, `Progressive Context`, `kendall_tau`, `spearman_rho`, `SortPlan.to_dict()`）
- [ ] `src/systemone_pathfinder/decision_filing.py` を作成（`FolderTreeAdapter`（View A/B・匿名化対応）, `DecisionFiler`（二層 Open-Set 仕訳＋`SPRTMonitor` 連携＋動的キャッシュ）, `FilingPlan.to_dict()`）
- [ ] `src/systemone_pathfinder/criterion_elicitor.py` を作成（`AkinatorSearcher` ラッパーによる具体例ペア基準特定＋Active Tie-Break 連携）
- [ ] **確認**: `python -c "import systemone_pathfinder.decision_sort, systemone_pathfinder.decision_filing, systemone_pathfinder.criterion_elicitor"` がエラーゼロで通ること。

### Step 2：単体テスト（Unit Tests）の実装と全件通過
- [ ] `experiments/test_phase5_modules.py` を作成し、以下を検証：
  - 完全推移グラフで `CurlRatio < 1e-6`、かつ真の順序と `kendall_tau == 1.0`。
  - 3 要素完全循環（$A \succ B \succ C \succ A$）で `CurlRatio == 1.0`。
  - `DecisionFiler` が `MockDecisionClient` で既存フォルダを `assign`、低確率負例を `reject_open_set` と正しく判定し、実ファイルシステムを一切変更しないこと。
  - `CriterionElicitor` が合成オラクルで正しく潜在基準を収束特定すること。
- [ ] **ゲート**: 全ユニットテスト PASS。

### Step 3：Phase 5 制御合成検証（API コスト \$0・固定シード）
- [ ] `experiments/exp_phase5_synthetic.py` を作成・実行し、`Exp S0`（`H_S1`, `H_S2`）、`Exp F0`（`H_F1`, `H_F2`）、`Exp A0` を一括計測。
- [ ] 生データと統計検定結果（McNemar / Wilcoxon / 95% CI）を `experiments/phase5_synthetic_results.json` に保存。
- [ ] **ゲート**: `H_S1`, `H_S2`, `H_F1`, `H_F2`, `A0` のすべてで設計通りの統計的有意差または理論整合を確認する。ここで破綻が見つかった場合は実機へ進まず、アルゴリズムを修正して原因を記録する。

### Step 4：Phase 6 実データセット作成（データリーク厳禁）
- [ ] `experiments/phase6_datasets.py` に、Task T1（表記揺れ日付 25 件）、Task T2（日付なし参照関係・前提→応用 25 件）、実ディレクトリ仕訳タスク（ID 40 件＋Open-Set 負例 20 件＋類似ペア 10 組）を再現可能な形式で定義する。
- [ ] **注意**: テスト用本文の中に「正解順位番号（例：`step_1`, `01_`）」や「正解フォルダ名そのもの」を混ぜてリークさせないこと（タイトルは意図的に無意味化・撹乱する）。

### Step 5：Phase 6 実機ベンチマーク実行（`gemini-decision-1` / `strands-decider-e2b` / ベースライン）
- [ ] まず小規模ドライラン（各タスク 5 件）で API 疎通・レート制限・トークン消費量・`max_api_calls` 安全停止を確認する。
- [ ] `experiments/exp_phase6_sort_real.py` を実行（Exp S1〜S3）→ `experiments/phase6_sort_results.json` へ保存。
- [ ] `experiments/exp_phase6_filing_real.py` を実行（Exp F1〜F2, Exp A1）→ `experiments/phase6_filing_results.json` へ保存。
- [ ] `strands-decider-e2b` のローカルサーバが起動していない場合は、`gemini-decision-1`＋汎用 LLM ベースラインのみで先行計測し、ローカル未接続である旨を明記する（接続を偽装したり推測値を埋めたりしないこと）。

### Step 5.5：拡張エンドツーエンド検証（Exp R1：Pre-RAG 汚染防止効果）
> [!NOTE]
> **実行ゲート**: 必ず Step 5（Core 実験 Exp S1〜S3, F1〜F2, A1）をすべて完了・保存した後に着手すること。交絡因子を避けるため、Core 単体評価と下流 RAG 評価は別ファイルへ厳密分離する。

- [ ] `experiments/exp_phase6_prerag_e2e.py` を作成し、以下を比較する（既存の `SQLite FTS5` / `Dense Embedding RAG` ベースライン基盤を再利用）：
  - **対象コーパス**: 社内規定・仕様書の **最新版 20 件** ＋ 数値や条件が古い **旧版 30 件**（各トピック 2〜4 世代、タイトル・`mtime` 撹乱済み）＋ **ゴミ・白紙テンプレート・機密ノイズ 20 件**（計 70 ファイル）。
  - **比較群**:
    1. **Naive RAG**: 全 70 ファイルをそのままインデックス化（汚染 DB）。
    2. **Decision-Curated RAG（提案手法）**: 親文書単位の `DecisionFiler`（ノイズ・機密の Open-Set 棄却＋カテゴリメタデータ付与）＋ ニア重複クラスタ単位の `DecisionSorter`（最新版特定・旧版への `is_active=False` ステータス付与）を通して清浄化した DB。
  - **評価指標（最新規定を問う 30 クエリ）**:
    - 最新版 `Recall@1`（McNemar 検定）
    - **Stale Poisoning Rate（旧版誤ヒット率）**・機密/ノイズ誤ヒット率
    - インデックス登録文書数・Embedding 構築時間の削減率
- [ ] 結果を `experiments/phase6_prerag_results.json` に保存する。

### Step 6：一次ソース確定レポートの作成と事後計画の記録
- [ ] `docs/11_phase5_6_benchmark_report.md` を作成し、前作 `docs/04_benchmark_report.md` と同水準の表・95% CI・McNemar / Wilcoxon $p$ 値・損益分岐点 $N^*$・（Step 5.5 実施時は Exp R1 の Stale Poisoning 削減効果）・失敗事例分析・Layer 2（Phase 7）への引継ぎ課題を記載する。

---

## 7. 次に行うべきこと・残された課題

- **直近タスク**: 検証担当エージェント（Hydrogen）へ本ハンドブックおよび [09_decision_sort_and_filing_plan.md](09_decision_sort_and_filing_plan.md) を渡し、**Step 1〜Step 3（Phase 5 合成検証）** から着手させる。
- **将来の Phase 7（Layer 2 UI/UX）への課題**: Phase 6 の実測で得られた推奨閾値（$\delta_{\text{amb}}$、Curl 警告閾値、Open-Set の $\tau_{\text{accept}} / \tau_{\text{reject}}$）をデフォルト設定として、`sys1-sort` / `sys1-triage` CLI および MCP ツールへ組み込む。
