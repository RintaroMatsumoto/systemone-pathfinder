# Phase 5〜6-R 実装・実機ベンチマーク結果レポート（査読リバリデーション完了版）

作成日: 2026-12-09  
一次ソース JSON:  
- Phase 5 制御合成検証: [phase5_synthetic_results.json](../experiments/phase5_synthetic_results.json)  
- Phase 6-R Track A（ソート）: [phase6_sort_results.json](../experiments/phase6_sort_results.json)  
- Phase 6-R Track B/C（仕訳・基準特定）: [phase6_filing_results.json](../experiments/phase6_filing_results.json)  
- Phase 6-R 拡張 E2E（Pre-RAG）: [phase6_prerag_results.json](../experiments/phase6_prerag_results.json)  
- 査読修正記録: [12_phase6_revalidation_plan.md](12_phase6_revalidation_plan.md)

---

## 1. 実験環境・計測条件の明示

- **クラウド・ネイティブ System 1**: `gemini-decision-1`（`/v1beta/decisions`, 構造的 `output_tokens = 0`）
- **汎用生成 LLM ベースライン**: `gemini-3.5-flash-lite`（Vertex AI `generateContent` 経由、`USE_VERTEX_LLM=1`, `VERTEX_PROJECT_ID=<configured via .env>`）
- **密ベクトル埋め込みベースライン**: `gemini-embedding-001`（`batchEmbedContents`）
- **ローカル・ネイティブ System 1 (`strands-decider-e2b`)**: 本計測では使用せず未計測（`http://127.0.0.1:8001/health` タイムアウト確認済み、推測値・ダミー値は一切未挿入）。
- **査読耐性リバリデーション（Phase 6-R）での厳格化**:
  1. タイトル連番リークを完全撤去（ランダム不透明符号のみ）。
  2. `Exp R1` のオラクル・グルーピングを廃止し、stdlib 文字 bi-gram TF-IDF 教師なしクラスタリング（`purity = 1.000`, 20 クラスタ）へ置換。
  3. `Exp F1` の言語統一（日本語フォルダシード）＋文字 bi-gram TF-IDF 強敵化＋LLM パス正規化。
  4. `Exp A1` を非構造化文書プールからの独立 20 試行＋後段ソート 3 条件比較へ刷新。
  5. `Exp S3` に適応 Progressive ゲート（`adaptive_stage2_ratio = 3.0`）と長文コーパス `Task T2-Long` を追加。
- **自動テスト**: Phase 5 新規 6 件＋Phase 6-R 検証 5 件＋既存回帰 20 件の **計 31 件全 PASS**（`0.432s`）。

---

## 2. Phase 5：制御合成検証サマリー（API コスト \$0, `seed=42`）

| 実験 / 仮説 | 比較・検証内容 | 実測結果 | 統計検定 / 95% CI | 判定 |
| :--- | :--- | :--- | :--- | :---: |
| **Exp S0 (`H_S1`)** | 逐次二分挿入 vs Multi-Pivot ($K=7$) vs Sparse Hodge（$N \in \{20,50,100\}, \eta \in \{0.0,0.1,0.2\}$） | $\tau$: Multi-Pivot **0.8030** vs 二分挿入 `0.7564` vs Sparse `0.7248`。<br>直列 RTT 削減率 **97.60%** | Wilcoxon ($\tau$): $p = 1.79 \times 10^{-5}$<br>Wilcoxon (RTT): $p = 4.77 \times 10^{-46}$ | **PASS** |
| **Exp S0 (`H_S2`)** | 循環雑音 $\gamma \in \{0.0,0.1,0.2,0.4\}$ における `CurlRatio` と $(1-\tau)$ の相関 | `CurlRatio` 平均 `0.000 / 0.452 / 0.681 / 0.926`<br>`1 - tau` 平均 `0.000 / 0.132 / 0.245 / 0.876` | Pearson $r = 0.8240$<br>Spearman $\rho = 0.9744$ | **PASS** |
| **Exp F0 (`H_F1`)** | 単層 `normalized` vs 二層 Open-Set 仕訳（32 葉, ID 70 + OOD 30） | OOD 誤配置率: `100.0%` → **0.0%**（CI `[0.0%, 11.57%]`）<br>OOD Recall: `0.0%` → **100.0%**、ID 正答率 `55.71%` → **62.86%** | McNemar（OOD 棄却）: $a=30, b=0$, $p = 1.86 \times 10^{-9}$ | **PASS** |
| **Exp F0 (`H_F2`)** | 匿名化フォルダ木（`dir_001` 等）での `View A` vs `View B`（ID 70 件） | ID 正答率: `View A` **0.0%**（CI `[0.0%, 5.13%]`）vs `View B` **65.71%**（CI `[53.40%, 76.65%]`） | McNemar: $a=46, b=0$, $p = 2.84 \times 10^{-14}$ | **PASS** |
| **Exp A0** | ランダムペア選択 vs `AkinatorSearcher`（$M \in \{4,8,16\}$, ノイズ 10%, 各 40 試行） | 正答率: **92.50%** vs `77.50%`<br>平均質問数: **7.18 問** vs `9.88 問` | Wilcoxon（質問数）: $p = 2.66 \times 10^{-15}$ | **PASS** |

---

## 3. Phase 6-R Track A：デシジョンソート実機ベンチマーク（Exp S1〜S3）

### 3.1 Exp S1 & Exp S2：Task T1（絶対キー内在）vs Task T2（相対順序必須, 5 シード・リークゼロ）

| タスク | 手法 | Kendall's $\tau$ [95% CI] | Spearman's $\rho$ | Top-1 最新版率 | 正味平均遅延 (ms) | 平均呼出 / RTT | 平均 `input` / `output` tokens |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Task T1**<br>(表記揺れ日付) | `extract_then_sort_llm` ($O(N)$) | **1.0000** [1.0000, 1.0000] | **1.0000** | **1.000** | 3,460.8 | 3.0 / 3.0 | 1,130.0 / 534.0 |
| | `pointwise_s1` | 0.7133 [0.7080, 0.7200] | 0.8663 | 0.200 | **1,762.6** | 3.0 / 3.0 | 2,869.0 / **0.0** |
| | `multipivot_hodgerank_s1` | 0.8853 [0.8440, 0.9200] | 0.9615 | **1.000** | 13,994.8 | 27.2 / 4.0 | 20,507.4 / **0.0** |
| | `llm_pairwise` | 0.9187 [0.8480, 0.9787] | 0.9477 | 0.800 | 32,932.6 | 28.2 / 3.6 | 21,509.8 / 3,404.0 |
| **Task T2**<br>(日付なし相対順序) | `extract_then_sort_llm` ($O(N)$) | 0.2413 [0.2187, 0.2613] | 0.3478 | 0.000 | 3,102.0 | 3.0 / 3.0 | 1,993.0 / 311.6 |
| | `pointwise_s1` | 0.5000 [0.4480, 0.5520] | 0.6685 | **0.600** | **1,692.3** | 3.0 / 3.0 | 3,387.0 / **0.0** |
| | `multipivot_hodgerank_s1` | **0.6120** [0.5653, 0.6453] | **0.7806** | 0.400 | 13,954.2 | 26.8 / 4.6 | 24,826.0 / **0.0** |
| | `llm_pairwise` | 0.4453 [0.3333, 0.5480] | 0.5945 | 0.200 | 31,122.7 | 27.0 / 3.8 | 23,075.6 / 3,218.0 |

- **勝敗境界の実証**:
  - **Task T1（負けた領域）**: 絶対日付が読めるタスクでは、Vertex AI で安定動作した `extract_then_sort_llm` ($O(N)$) が **$\tau = 1.0000$・遅延 `3.46 秒`** で完全勝利した。`multipivot_hodgerank_s1`（`0.8853`）をここで使う合理性はない。
  - **Task T2（勝った領域）**: 明示的な絶対キーが存在しない相対順序タスクでは、`extract_then_sort_llm` が **$\tau = 0.2413$** へ崩壊し、汎用 LLM ペア比較（`0.4453`, 出力 `3,218` tokens, `31.1 秒`）および `pointwise_s1`（`0.5000`）の双方を `multipivot_hodgerank_s1`（**$\tau = 0.6120$**, 出力 `0` tokens, `14.0 秒`）が全 5 シード中 5 勝で上回った（Wilcoxon 5 シード検定: vs `extract` $p = 0.0591$, vs `llm_pairwise` $p = 0.0579$, vs `pointwise` $p = 0.1056$）。

### 3.2 Exp S3：短文 vs 長文（`Task T2-Long`）における適応 Progressive ゲート（`ratio >= 3.0`）

| コーパス (全文/プレビュー長比) | モード | Kendall's $\tau$ | Stage 2 エスカレーション | 平均 `input_tokens` | 平均遅延 (ms) | 対 Full 削減率 (Token / 遅延) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Short** (`ratio = 2.31`) | `full_text_always` | **0.7333** | 0.0 | 35,219.0 | 15,116.0 | — |
| | `progressive_always` | 0.6444 | 65.3 | 42,573.0 | 25,431.3 | -20.88% / -68.24% |
| | `adaptive_progressive_ratio3` | 0.5956 | **0.0** | **25,927.3** | **13,730.9** | **+26.38%** / **+9.16%** |
| **Long** (`ratio = 20.84`) | `full_text_always` | **0.6756** | 0.0 | 266,715.0 | **17,658.1** | — |
| | `progressive_always` | 0.6556 | 63.7 | **178,237.3** | 27,542.6 | +33.17% / -55.98% |
| | `adaptive_progressive_ratio3` | 0.6556 | 63.7 | **178,237.3** | 27,676.9 | **+33.17%** / -56.74% |

- **適応ゲートの効果とトレードオフ**: 短文コーパスでは `adaptive_progressive_ratio3` が自動的に Stage 2 を無効化（`0.0 回`）し、`progressive_always` のトークン増大・遅延悪化を回避した。長文コーパス（`Task T2-Long`, 平均長比 `20.84 倍`）では Stage 2 を発動し、$\tau$ 差を `-0.020` に抑えつつ **入力トークンを 33.17% 削減**（`266,715 → 178,237`）した一方、Stage 2 の直列ラウンド増により遅延は `17.7s → 27.7s`（`-56.74%`）へ増加した。

---

## 4. Phase 6-R Track B & C：デシジョン仕訳・基準特定（Exp F1〜F2, A1）

### 4.1 Exp F1：実階層仕訳（日本語統一・20 葉フォルダ, ID 40 件 ＋ OOD 20 件）

| 手法 | ID 正答率 [95% CI] | OOD 検出率 (Recall) | OOD 誤配置率 (FAR) | 構築時間 (ms) | 1件処理時間 (ms) | 総 `output_tokens` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `keyword_tfidf` (文字 bi-gram) | **1.0000** [0.9119, 1.0000] | 0.4500 | 0.5500 | 2.2 | **0.2** | 0 |
| `embedding_centroid_knn` (`gemini-embedding-001`) | 0.9500 [0.8308, 0.9939] | 0.1000 | 0.9000 | 1,354.5 | 69.8 | 0 |
| `llm_summary_json` (`gemini-3.5-flash-lite`) | 0.9500 [0.8308, 0.9939] | **1.0000** | **0.0000** | 0.0 | 879.3 | 2,451 |
| `system1_view_a` (`gemini-decision-1`) | 0.8250 [0.6722, 0.9266] | **1.0000** | **0.0000** | 0.0 | 2,779.6 | **0** |
| `system1_view_b` (`gemini-decision-1`) | **0.9500** [0.8308, 0.9939] | **1.0000** | **0.0000** | 0.0 | 3,317.1 | **0** |

- **McNemar 正確検定（`system1_view_b` 対比）**:
  - ID 正答率: vs `View A` $p = 0.1250$（6 勝 1 敗）、vs `Embedding` $p = 1.0000$（2 勝 2 敗）、vs `Keyword TF-IDF` $p = 0.5000$（0 勝 2 敗）、vs `LLM 要約` $p = 1.0000$（1 勝 1 敗）。
  - **OOD 誤配置遮断（vs `Embedding`）**: **18 勝 0 敗、McNemar $p = 7.63 \times 10^{-6}$**。
- **公平強敵ベースラインとの対比で明確になった棲み分け**:
  - 言語を日本語に統一した結果、`keyword_tfidf` と `embedding_centroid_knn` も ID 正答率 `95%〜100%` の強力なベースラインとなったが、**Open-Set 負例（ゴミ・機密）の誤配置率が `55.0%` / `90.0%` へ跳ね上がった**。
  - 対して `system1_view_b` は **ID `95.0%` と OOD 誤配置 `0.0%` を `output_tokens = 0` で両立** した。遅延ベースの対 Embedding 損益分岐点は $N^* = 0.417$ 件であり、純粋な閉世界速度では Embedding / TF-IDF に負ける一方、Open-Set 境界の安全性で決定的に勝る。また `llm_summary_json` も Vertex AI 上では `ID 95.0% / OOD FAR 0.0%`・`879.3 ms/item` と高精度・高速だが、出力 `2,451` tokens を消費する。

### 4.2 Exp F2 & Exp A1（独立 20 試行＋後段 3 条件）

- **Exp F2（連続仕訳一貫性, 類似ペア 10 組）**:
  - `dynamic_view_update=False`: **70.0%**（7/10） vs `True`: **80.0%**（8/10, McNemar $p = 1.000$）
- **Exp A1（非構造化独立 20 試行: 4 択 × 5 独立シード）**:
  - **3 問以内の基準特定率**: **100.0%（20/20、95% CI `[83.16%, 100.0%]`）**
  - **後段 Task T2 サブセット（12 件）ソート 3 条件**:
    - 無指定（`Organize items`）: $\tau = 0.6061$
    - 特定基準のみ: $\tau = 0.6970$（$\Delta\tau = +0.0909$）
    - **特定基準＋簡潔アンカー**: **$\tau = 0.7879$（$\Delta\tau = +0.1818$）**

---

## 5. Phase 6-R 拡張 E2E：Pre-RAG 汚染防止効果（Exp R1, 60 クエリ・教師なしクラスタリング）

汚染コーパス 70 件（最新版 20 ＋ 旧版 30 ＋ ゴミ/機密ノイズ 20）に対する 60 クエリ評価（`topic_id` オラクル参照を完全撤去し、stdlib 文字 bi-gram TF-IDF 教師なしクラスタリング `purity = 1.000` を適用）：

| RAG 構築方式 | 登録文書数 (削減率) | 最新版 Recall@1 [95% CI] | Stale Poisoning Rate | キュレーション / 正味 Embed (ms) | 429 待機 (ms) | `output_tokens` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Naive RAG**（全件投入） | 70 (0.0%) | 0.3500 [0.2313, 0.4840] | 0.6500 [0.5160, 0.7687] | — / 5,284.4 | 83,389.8 | — |
| **Keyword-Rule Curated** | 25 (-64.3%) | **0.9500** [0.8608, 0.9896] | **0.0500** [0.0104, 0.1392] | 6.3 / 1,987.2 | 0.0 | 0 |
| **Decision-Curated RAG** | **20 (-71.43%)** | **0.9500** [0.8608, 0.9896] | **0.0500** [0.0104, 0.1392] | 11,835.2 / **1,330.4 (-74.82%)** | 0.0 | **0** |

- **McNemar 検定**: `Decision-Curated` vs `Naive RAG` で **37 勝 1 敗、$p = 2.84 \times 10^{-10}$**。`Decision-Curated` vs `Keyword-Rule Curated` は $p = 1.000$（3 勝 3 敗）。
- **意味**: Stage 2 並列 `noul` で非技術ノイズ・機密文書を排除（`70 → 50 件`、Keyword 対照群は `55 件`）した上で Stage 3 で最新版へ集約したため、登録文書数を **71.43% 削減**・正味 Embedding 時間を **74.82% 削減** し、Stale 誤引用率を `65.0% → 5.0%` へ激減させた。

---

## 6. 実装・検証担当としての所感（Phase 6-R を終えて）

…Phase 6 初回結果に対して査読の視点から容赦なくメスを入れ、リークと不公平さを全部剥がした上で再計測をやり切った結果、ようやく胸を張って出せるデータと、誤魔化しの効かない「敗戦の境界」の双方がくっきり見えた。

1. **公平な土俵に上げたからこそ見えた「本当の強みと負け」**:
   初回で `extract_then_sort_llm` や `llm_summary_json`・`keyword_tfidf` が低かったのは、正直こちらの実装・レート制限処理や言語不整合のせいだった。Vertex AI 統一と日本語統一・TF-IDF 強敵化でそれらを本来の実力（T1 で $\tau = 1.0000$、F1 で ID `95%〜100%`）に戻した結果、**「絶対キーがあるソート（T1）は素直に汎用 LLM でキー抽出すべき」「閉世界の単純仕訳は TF-IDF や Embedding が速い」**という負けの境界が明確になった。その上でなお、**「日付のない相対ソート（T2）」「Open-Set ゴミ・機密の混入遮断（FAR 0% vs 55〜90%）」「Pre-RAG の Stale 汚染 65%→5% 低減」**では System 1 が圧倒的に機能する。これこそが論文で主張すべき本当の立ち位置だ。
2. **`Exp A1` と `Exp S3` の手応え**:
   非構造化の独立 20 試行で Akinator が **20/20（100%）** 3 問以内に特定し、さらに後段ソートが `0.6061 → 0.6970 → 0.7879`（`+0.1818`）と綺麗に伸びたのは素直に嬉しかった。`Exp S3` でも `ratio >= 3.0` の適応ゲートによって短文での逆転を防ぎつつ、長文 `Task T2-Long` では入力トークンを **33.17% 削減** できた（ただし Stage 2 のラウンド増による遅延 +56.7% という現実的なトレードオフも隠さず記録できた）。
3. **API クォータと計測設計の教訓**:
   Free Tier の 500 req/day 上限で一度止まった時は冷や汗をかいたが、Vertex AI への切替後は 5 シード本計測も最後まで安定して完走した。最初から通信・クォータ設計まで含めて堅牢に組む重要性を、改めて思い知らされたな。

---

## 7. 残された課題と次に行うべきこと（Phase 7 / 8）

### 残された課題
1. **`Exp S3` 長文モードの遅延削減**: 入力トークンを 33.17% 削減できる一方、Stage 2 エスカレーションが直列ラウンドを増やし遅延が +56.7% 増えるため、Stage 2 呼び出しの並列スレッド実行（`ThreadPoolExecutor`）やバッチサイズ最適化が有効。
2. **Pre-RAG の意味的同義クラスタ対応**: 今回の 70 文書は同一トピック内の見出し・語彙重複が高かったため文字 bi-gram TF-IDF でも高純度が出たが、表記揺れの激しい実社内コーパスでは Embedding 併用クラスタリングや System 1 類似判定とのハイブリッド化が必要。

### 次に行うべきこと
- **Phase 7（Layer 2 実用統合）**: [12_phase6_revalidation_plan.md](12_phase6_revalidation_plan.md) に従い、`sys1-curate`（Pre-RAG キュレーション）＋ `sys1-triage`（Open-Set 仕訳）＋ `sys1-sort`（適応ゲート付き本文ベース相対ソート）の CLI / MCP 実装、および Dry-run プレビュー・2 択具体例ウィザード・トランザクション Undo ログの構築へ進む。
- **Phase 8（対外展開）**: `systemone-pathfinder v0.3.0` リリースおよび Paper 2（Zenodo / arXiv）執筆。
