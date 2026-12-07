# 応用パターンとアルゴリズム体系（Phase 2 / 査読改訂版）

作成日: 2026-12-07（数理・実装整合改訂版）  
対象プロジェクト: デシジョンモデル応用研究  
関連ドキュメント: [01_research_plan.md](01_research_plan.md) / [02_market_and_gap_survey.md](02_market_and_gap_survey.md) / [06_formal_verification_plan.md](06_formal_verification_plan.md)

---

## 1. 設計方針と共通基盤

### 1.1 実機仕様に基づく前提条件
手元の検証環境（M1 マシン `strands-decider-e2b`、`--max-length 8192`）の実測から、以下の前提でアルゴリズムを設計する。

- **API プロトコル**: `POST {DECIDER_URL}/v1/systemone`
  - リクエスト: `{"model": "...", "state": "...", "questions": { ... }}`
  - レスポンス: `choice` では `probabilities`、`noul` では `"noul"` キー（フォールバック `"probability"` / `"confidence"`）に確率値が返却される。
- **レイテンシ前提**: M1 GPU (RTX 3060 12GB, bf16, ~9.8GB VRAM) で **0.17〜0.47秒 / リクエスト**（10問並列 `noul` バッチで約 0.47〜0.61秒）。
  - **設計上の鉄則**: 1つの `state` に対して複数 `questions` を 1リクエストにバッチ化し、API ラウンドトリップ回数を最小化する。
- **疎結合アーキテクチャ**: 探索アルゴリズム本体は `DecisionClient` 抽象プロトコルのみに依存し、接続先（`SystemOneHttpClient` / `MockDecisionClient`）を `.env` で切り替え可能とする。

### 1.2 確率からコストへの安全変換と較正補正（`calibration.py`）
1. **クリッピング**:
   $$p_{\text{safe}} = \text{clip}(p, \epsilon, 1 - \epsilon) \quad (\text{例: } \epsilon = 10^{-6})$$
2. **温度スケーリング（尺度ごとに厳密に分離）**:
   - **離散排他分布（`normalized` モード）**:
     $$p_i^{(T)} = \frac{p_i^{1/T}}{Z_T(u)}, \qquad Z_T(u) = \sum_{j \in C(u)} p_j^{1/T}$$
     このとき対数コストは $-\log p_i^{(T)} = \frac{1}{T}(-\log p_i) + \log Z_T(u)$ となり、分配関数項 $\log Z_T(u)$ が親ノードごとに加算される。
   - **独立ベルヌーイ確率（`noul_independent` モード）**:
     $$p^{(T)} = \sigma\!\left(\frac{\text{logit}(p_{\text{safe}})}{T}\right)$$
3. **対数コスト変換**:
   $$w(u \to v) = -\log\!\left(p_{\text{safe}}^{(T)}(v \mid u, Q)\right) \ge 0$$
4. **較正評価指標**: `compute_ece`（Expected Calibration Error）および `compute_brier_score` を同モジュールへ実装。

---

## 2. アルゴリズム 1：RAG レス階層木・グラフ経路探索（`tree_search.py` / `heuristics.py`）

### 2.1 狙いと適用対象
Vector DB や事前チャンク分割・Embedding 構築を行わず、**既存のディレクトリ階層・Markdown 見出し木・有向グラフ（DAG 含む）** を直接探索する。

### 2.2 探索アルゴリズム定式化（Dijkstra / Heuristic Best-First Search）
- **累積コスト $g(n)$**: ルート $n_0$ からノード $n$ までの対数確率コスト和。
  $$g(n) = \sum_{(u, v) \in \text{path}(n_0 \to n)} w(u \to v)$$
- **グラフ緩和（Relaxation）**: `best_g[node_id]` を保持し、より低コストな経路が後から発見された場合に優先度付きキュー（Min-Heap）へ再投入する（経路内循環 `child in path` は除外）。また `beam_width` によるヒープ保持上限と `max_expansions` / `max_depth` をサポートする。
- **軽量ヒューリスティック $h(n)$（オプション）**:
  - $h(n) = 0$ のときは純粋な対数確率ダイクストラ法（`normalized` モードでは経路結合確率最大化と厳密に同値）。
  - `keyword_overlap_heuristic` を組み合わせる場合、ゴール候補となる葉ノードでは整合性のため必ず **$h(\text{leaf}) = 0.0$** を返す。ただし内部ノードでのトークン一致度 $h(n) = -\lambda \log(0.15 + 0.85 \cdot \text{overlap})$ は一般に許容性（$h(n) \le h^*(n)$）を満たさないため、数学的には厳密な $A^*$ ではなく **Heuristic Best-First Search** として扱う。

### 2.3 確率尺度の統一と大規模分岐処理
同一木内で `choice`（排他分布）と生の `noul`（周辺分布）を混在加算すると分岐数境界（$B=12$ vs $B=13$）で尺度が不連続に破綻するため、探索器は 2つの統一モードを明示選択する：

1. **`scoring_mode="normalized"`（既定・結合確率モデル）**:
   - $B_u = 1$: 唯一の遷移先なので遷移確率 $1.0$（コスト $0.0$、API 呼出 0）。
   - $2 \le B_u \le m$（既定 $m=12$）: `choice` 1リクエスト → `apply_temperature_scaling`。
   - $B_u > m$: 10問並列 `noul` バッチで全 $B_u$ 件の絶対スコア $s(v)$ を取得後、**親ノード全体でグローバル温度正規化** $\hat{p}^{(T)}(v) = \frac{s(v)^{1/T}}{\sum_{w \in C(u)} s(w)^{1/T}}$ を適用。ローカル分割バイアスと尺度混在を同時に解消する。
2. **`scoring_mode="noul_independent"`（独立周辺関連度モデル）**:
   - すべての分岐数 $B_u \ge 1$ に対して一貫して並列 `noul` とロジット温度スケーリングを適用。マルチターゲット探索に適する。

### 2.4 到達判定および SPRT 早期打ち切り統合
葉ノード到達時に `noul` 十分性判定 $P(\text{sufficient}) \ge \tau_{\text{stop}}$（既定 `0.75`）を行う。さらに `Pathfinder(..., sprt_monitor=...)` を接続することで、未発見状態での葉十分性確率列を逐次 SPRT へ流し、`SPRTStatus.ACCEPT_H0` 到達時点で探索を統計的に早期打ち切りできる。

---

## 3. アルゴリズム 2：確率的ベイズ二分探索（`binary_bayes.py` — Burnashev-Zigangirov 型）

### 3.1 適用対象
リリース履歴や性能推移ログ、`git bisect` など、**単一要素の観測から前後関係（単調変化の手がかり）が判定可能な全順序データ** に対する $O(\log N)$ 探索。

### 3.2 定式化（重複評価禁止＋直接一致と二値方向比較の分離）
旧設計にあった「同一ピボットの重複問い合わせによる証拠二重計上」および「1点 `here` と $N-1$ 点区間の測度次元不一致」を解消するため、以下の Burnashev-Zigangirov / Horstein 型更新を採用する：

1. **初期化**: 事前分布 $P_0(i) = 1/N$、既評価集合 $\mathcal{Q} = \emptyset$。
2. **未評価ピボット選択**: 未評価要素 $i \notin \mathcal{Q}$ 上の条件付き分布において累積確率 $0.5$ となる加重中央値 $m \notin \mathcal{Q}$ を選び、$\mathcal{Q} \leftarrow \mathcal{Q} \cup \{m\}$ と記録（同一ピボットは二度と評価しない）。
3. **1リクエスト並列評価**: 位置 $m$ に対して以下の 2問を 1リクエストで並列評価する：
   - `is_here` (`noul`): 位置 $m$ 自体がターゲットか（$p_{\text{here}}$）
   - `direction` (`choice`: `before` vs `after`): ターゲットは $m$ より前か後か（$p_L, p_R$）
4. **直接一致による即時確定**: $p_{\text{here}} \ge \tau_{\text{hit}}$（例: $0.80$）であれば、要素数 $N$ に依らず直接観測により位置 $m$ を確定して即座に終了する。
5. **二値 Burnashev-Zigangirov ベイズ更新**: 直接一致しない場合、左右の正規化確信度を誤り率フロア $\eta \in (0, 0.5)$ でクリップした $q_L = \text{clip}\!\left(\frac{p_L}{p_L + p_R}, \eta, 1-\eta\right)$, $q_R = 1 - q_L$ と減衰係数 $q_C = \min(p_{\text{here}}, \eta)$ を用いて更新・正規化する：
   $$P_{t+1}(i) \propto P_t(i) \cdot \begin{cases} q_L & (i < m) \\ q_C & (i = m) \\ q_R & (i > m) \end{cases}$$
   これにより左半分質量と右半分質量の比が $N$ に依らず $q_L : q_R$ へ更新され、反転ノイズ $\eta < 0.5$ のもとで厳密に $O(\log N)$ ステップで収束する。

---

## 4. アルゴリズム 3：Beta 密度比 SPRT による早期打ち切り（`sprt.py`）

- 帰無仮説 $H_0$: 負例・停滞（$p_t \sim \text{Beta}(a_0, b_0)$, 平均 $\theta_0$）
- 対立仮説 $H_1$: 正例・有望（$p_t \sim \text{Beta}(a_1, b_1)$, 平均 $\theta_1 > \theta_0$）
- 連続確率 $p_t \in (0, 1)$ に対する真の対数尤度比増分（尤度比恒等式 $\mathbb{E}_{H_0}[e^{\Delta\Lambda_t}] = 1$ を厳密満足）：
  $$\Delta\Lambda_t = \log\frac{\mathrm{B}(a_0, b_0)}{\mathrm{B}(a_1, b_1)} + (a_1 - a_0)\log p_t + (b_1 - b_0)\log(1 - p_t)$$
  （離散二値観測 $x_t \in \{0, 1\}$ 用に `mode="bernoulli"` も提供。）
- **判定ルール**（$A = \log\frac{1-\beta}{\alpha} > 0$, $B = \log\frac{\beta}{1-\alpha} < 0$）:
  - $\Lambda_t \ge A$: **`ACCEPT_H1`**（$H_1$ 採択：有望・継続確定）
  - $\Lambda_t \le B$: **`ACCEPT_H0`**（$H_0$ 採択：無関係・早期打ち切り確定）
  - $B < \Lambda_t < A$: **`CONTINUE`**（判定保留）

---

## 5. アルゴリズム 4：情報利得最大化の対話型意図特定（`akinator.py`）

1. 仮説集合 $H$ と質問候補 $Q$ に対し、System 1 の並列 `noul` で尤度行列 $P(q_j = \text{yes} \mid h_i)$ を構築する。
2. 現在の事後分布 $P(H)$ 上で、各質問の条件付き事後分布 $P(H \mid q_j=\text{yes}), P(H \mid q_j=\text{no})$ を厳密に和=1 へ正規化したうえで、シャノン情報利得 $IG(q_j) = H(P) - H(P \mid q_j)$（bits）が最大の質問を選択する。
3. 回答を得てベイズ更新し、$\max_i P(h_i) \ge \tau_{\text{stop}}$ で `converged=True` として終了する。

> **前提条件**: 逐次ベイズ更新は質問間の条件付き独立性（Naive Bayes 仮定）に依存するため、強く相関・重複する質問候補を混在させない設計が必要である。

---

## 6. 実装モジュール構成（`experiments/systemone_pathfinder/`）

- `client.py`: `/v1/systemone` 抽象クライアント（`SystemOneHttpClient`, `MockDecisionClient`）
- `calibration.py`: クリッピング、離散/二値温度スケーリング、$-\log p$ 変換、ECE・Brier Score
- `tree_search.py`: 統一尺度階層木・グラフ経路探索（`Pathfinder`, `FileSystemTreeAdapter`）
- `heuristics.py`: 葉 $h=0$ 保証付き Heuristic Best-First 関数
- `binary_bayes.py`: Burnashev-Zigangirov 型ベイズ二分探索（`ProbabilisticBinarySearch`）
- `sprt.py`: Beta 密度比 / Bernoulli SPRT 制御器（`SPRTMonitor`）
- `akinator.py`: 情報利得最大化探索器（`AkinatorSearcher`）
- `stats.py`: McNemar 正確検定、Wilcoxon 符号順位検定、Clopper-Pearson / Bootstrap 95% CI
- `memory_adapter.py`: OpenCode 会話記憶 DB アダプタ（切り捨てなし `max_sessions_per_dir=None` 既定）
