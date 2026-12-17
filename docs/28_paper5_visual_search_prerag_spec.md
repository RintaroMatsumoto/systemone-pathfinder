# Paper 5 設計・数理仕様書 Rev.1（凍結）: Vectorless Visual Document Search, Open-Set Visual Filing, and Multimodal Pre-RAG Curation

**作成日**: 2026-12-17  
**対象バージョン**: `systemone-pathfinder v0.6.0`（Layer 1 コアは Python 3.10+ 標準ライブラリのみ・外部依存ゼロ）  
**関連文書**: `docs/27_paper5_visual_search_prerag_plan.md`（マスター計画）、`docs/29_paper5_eval_prereg.md`（評価事前登録）、`docs/26_unified_ux_mcp_skills_spec.md`（v0.5.0 統合 UX）

> **凍結規約**: 本文書の命題・アルゴリズム契約・インターフェースは本実験（Stage 3）実行前に凍結する。変更が必要な場合は `docs/29` の追記ログへ理由と日付を記録する。

---

## 1. 背景と Stage 0 由来の確定定数

Paper 4 Stage 0 / 本計画 Phase 0 の実測から、Paper 5 は次の定数を前提とする。

| 定数 | 値 | 出典・意味 |
| :--- | :---: | :--- |
| 画像入力トークン $T_{\text{img}}$ | 1,064（+ テキストプロンプト） | 64〜1,536 px で固定。縮小はトークン節約にならない |
| 画像長辺下限 | **512 px** | 64 px で精度 69.2%、512 px 以上で 100%（Paper 4 Stage 0） |
| PDF 直入力トークン $T_{\text{pdf}}(p)$ | $557 + 573p$ | $p$ 頁。PNG 分割より PDF 直入力が安価 |
| OpenCode Go `gemini-decision-2` 出力トークン | 0 | 非自己回帰・一括 `noul`/`choice` 確率 |
| System 1 主要モデル | `gemini-decision-2`（主）、`gpt-6-luna-decision`（クロスベンダー） | `/inference/go/systemone/v1/systemone`、`User-Agent` 必須、`input_tokens >= 1000` アサーション |
| System 2 / Embedding | Vertex `gemini-3.8-flash`（`maxOutputTokens >= 256`, `thinkingConfig` 明示）、`gemini-3.5-flash-lite`、`gemini-embedding-2` | Pro 等の高価格モデルは使用禁止 |
| ローカル OCR | `rapidocr_onnxruntime`（導入済み） | Layer 1 コアには持ち込まず `experiments/` 側へ隔離 |

Stage 0 追加実測（視覚改訂ペア・視覚埋め込み・2 段階ミニ探索）は本ワークスペースでは独立 API 実行せず、Paper 4 Stage 0 の確定定数と Exp V0 合成検証（API $0）で代替・固定する。その旨は `docs/27b_paper5_pilot_report.md` とベンチマーク報告 §9 に明記する。

---

## 2. 形式命題（数理仕様）

### Prop. 1: 視覚 Vectorless 探索の損益分岐クエリ数 $Q^*_{\text{vis}}$

文書木に $N$ 文書（うち視覚依存 $N_v=\rho_v N$、画像固定トークン $T_{\text{img}}$、PDF 平均 $T_{\text{pdf}}$）があるとする。

- **Dense Multimodal Embedding 事前索引コスト**:
  $$C_{\text{idx}}(N) = N_v \bigl(T_{\text{img}} c_{\text{emb}} + o_{\text{idx}}\bigr) + N_t T_{\text{txt}} c_{\text{emb}},$$
  ここで $c_{\text{emb}}$ は 1 トークン当たり埋め込み単価、$o_{\text{idx}}$ は索引 1 件当たり固定処理費。
- **1 クエリ当たり埋め込み検索コスト**: $c_q = (T_q c_{\text{emb}} + o_{\text{ret}})$。
- **1 クエリ当たり視覚 Pathfinder コスト**: 期待視覚葉検査数 $E[L_{\text{vis}}(q)]$、テキスト前段パス数 $E[L_{\text{txt}}]$、Beta-SPRT 早期打ち切り削減率 $\gamma_{\text{SPRT}}\in[0,1)$ を用いて
  $$c_{\text{MF}}(q) = E[L_{\text{txt}}] T_{\text{txt}} c_{\text{dec}} + (1-\gamma_{\text{SPRT}}) E[L_{\text{vis}}(q)] (T_{\text{img}} c_{\text{dec}} + T_{\text{q}} c_{\text{dec}}).$$
- 損益分岐は $C_{\text{idx}}(N) + Q c_q \le Q c_{\text{MF}}$ より
  $$Q^*_{\text{vis}} = \begin{cases}
  \left\lceil \dfrac{C_{\text{idx}}(N)}{\mathbb{E}[c_{\text{MF}}(q)] - c_q} \right\rceil & \text{if } \mathbb{E}[c_{\text{MF}}] > c_q,\\[2mm]
  \infty & \text{otherwise.}
  \end{cases}$$

実測では OpenCode Go 枠が $c_{\text{dec}}\approx 0$（Go Plus 定額）であり、$Q^*_{\text{vis}}$ は list-price 換算と $0$ 単価の両方を報告する。埋め込み単価が未確定の場合は $c_{\text{emb}}$ を記号のまま感度分析し、未取得を明記する。

### Prop. 2: Modality-First 階層ルーティング優位条件

ディレクトリ名・ファイル名・埋め込みテキスト層をテキスト判定（`choice` / テキスト葉 `noul`）で先に枝刈りし、視覚専用ノード（図表・UI スクショ・スキャン PDF）のみを視覚葉評価へ昇格させる。全件視覚探索コストを $C_{\text{all}}$、テキスト前段コストを $C_{\text{txt}}$、視覚依存ターゲットへ到達する確率を $q_{\text{esc}}$ とするとき、
$$C_{\text{MF}} = C_{\text{txt}} + q_{\text{esc}} C_{\text{vis}} < C_{\text{all}}
\quad\Longleftrightarrow\quad
q_{\text{esc}} < 1 - \frac{C_{\text{txt}} C_{\text{all,unit}}{}^{-1}}{\text{(per-query normalised)}}$$
すなわち正規化単位コストで $q_{\text{esc}} < 1 - C_{\text{txt}}/C_{\text{all}}$。Recall 維持条件は、ルータの視覚依存集合 $V$ に対する再現率 $r = \Pr(\text{esc}\mid V)\ge 1-\varepsilon$ かつ視覚葉検査の十分性閾値が真陽性を保持することである。$r<1$ のとき Recall 損失は最大 $(1-r)\cdot \mathrm{Recall}_{\text{all}}(V)$ で上界される。

### Prop. 3: 視覚 Pre-RAG 汚染低減と正味索引コスト削減

視覚コーパス $N_v$ に対し、旧版比率 $\pi_{\text{stale}}$、ノイズ比率 $\pi_{\text{noise}}$、機密比率 $\pi_{\text{conf}}$、完全重複比率 $\pi_{\text{dup}}$、改訂依存汚染感度 $\delta_{\text{vis}}$ を定義する。Pre-RAG キュレーションの除去率をそれぞれ $\rho_{\text{stale}},\rho_{\text{noise}},\rho_{\text{conf}},\rho_{\text{dup}}$ とする。

1. **旧版誤ヒット / QA リスク差**:
   $$R_{\text{naive}} - R_{\text{curated}} = \pi_{\text{stale}}\,\delta_{\text{vis}}\,\rho_{\text{stale}} \ge \pi_{\text{stale,min}}\delta_{\text{vis,min}}\rho_{\text{stale,min}}.$$
2. **インデックス削減率**:
   $$\Delta N / N_v = \pi_{\text{dup}}\rho_{\text{dup}} + \pi_{\text{noise}}\rho_{\text{noise}} + \pi_{\text{conf}}\rho_{\text{conf}} + \pi_{\text{stale}}\rho_{\text{stale}}.$$
3. **正味コスト優位**: 事前キュレーション費用 $C_{\text{cur}}$ を差し引いても
   $$C_{\text{RAG}}^{\text{curated}} = (N_v-\Delta N)\,\tilde c_{\text{emb}} + Q_{\text{qa}}\tilde c_{\text{qa}} < C_{\text{RAG}}^{\text{naive}}$$
   となる条件を、実測の DB 件数・埋め込み呼び出し数・QA 呼び出し数から評価する。

### Prop. 4: Open-Set 視覚仕訳の OOD 棄却保証

既存フォルダ候補集合 $\mathcal{F}$ に対し、Layer A（相対ルーティング）で上位 $M$ 候補を選び、Layer B（較正済み絶対 `noul` 確率 $p_{\text{member}}$ ＋ 閾値 $\tau_{\text{accept}},\tau_{\text{reject}}$ ＋ Beta-Density SPRT）で帰属検証する。OOD 画像の混入率 $\pi_{\text{ood}}$、OOD 棄却率 $R_{\text{rej}}$ に対し、閉集合 Top-1 割当（常に最も近いフォルダへ配置）の OOD 誤配置率は $\pi_{\text{ood}}$ であるのに対し、Open-Set 視覚仕訳は
$$P_{\text{mis,ood}}^{\text{open}} = \pi_{\text{ood}}(1 - R_{\text{rej}}) \le \alpha_{\text{file}},$$
を満たすよう較正する。ID 正答率は $\mathrm{Acc}_{\text{ID}} = \Pr(\text{assign}\wedge\text{target}=f^*\mid x\in\text{ID})$ で測り、`ambiguous`（要確認）は自動配置せず人間確認へ回す。

---

## 3. アルゴリズム契約（v0.6.0）

### 3.1 Modality-First 視覚探索（`tree_search.py`）

1. ルート→フォルダ階層は**テキストのみ**（フォルダ名・ファイル名・README 先頭行・`[visual image Wpx]` のメタ要約）で `choice` 評価する。
2. 葉ノード評価時、アダプタが `leaf_content_parts(node_id)` を実装し、視覚葉（PNG/JPEG/PDF）なら `[ContentPart.text_part(state), ContentPart.image/pdf(...)]` を添付して `noul` 十分性を判定する。テキスト葉は従来どおり文字列 state。
3. `FileSystemTreeAdapter(include_media=True)` は:
   - PNG/JPEG/WebP の長辺を **stdlib のみ**（PNG IHDR / JPEG SOF）で検査し、512 px 未満は `skipped_low_res` に記録して除外する（送信しない）。
   - 512 px 未満や非対応は警告として可視化し、黙って高解像度扱いしない。
   - 返す `ContentPart` は `image` / `pdf` のみ。音声・動画は本実験の対象外。
4. `Pathfinder` の `search()` は `SearchResult` の既存フィールドを維持し、SPRT 早期打ち切り（`sprt_monitor`）を負例クエリへ適用できる。
5. **テキスト専用モデル境界**: `ModelCapabilities.is_multimodal == False` のとき、`include_media="auto"` はメディアを読み込まず、`skipped_media`（拡張子別件数）と `skipped_media_note` を返す。`include_media="true"` を明示しても、テキスト専用モデルへ画像を送ることはなく、事前モダリティガード／バックエンド側で fail-closed とする。

### 3.2 視覚 Pre-RAG キュレーション（`prerag_curator.py`）

- **Stage 0（決定論・$0）**: 空本文（視覚添付なし）と SHA-256 完全一致（本文＋`content_parts` バイト列のハッシュ）を除外。
- **Stage 2（価値・機密ゲート）**: テキスト文書は従来の最大 10 件並列 `noul`。**視覚添付アイテムは 1 件ずつ `ContentPart` を添付**してネイティブ評価し、ノイズ・個人メモ・機密画面を `exclude_noise` へ。
- **Stage 3（視覚改訂クラスタリング＋最新版特定）**: 視覚アイテムは `metadata["visual_group"]`（無ければ版表記 `_v1` / `rev2` / `old` / `draft` 等を除いた題名）で教師なしクラスタを形成し、`DecisionSorter`（同一リクエストへ両アイテムの画像を添付）で旧版→最新版を順序付ける。最新版のみ `keep_latest`、旧版は `archive_stale` + `superseded_by`。

### 3.3 Open-Set 視覚仕訳（`decision_filing.py`）

- Layer A は既存 `FolderTreeAdapter` + `Pathfinder`（`normalized`）。
- Layer B の `_verify_membership` / `_verify_memberships_batched` は `SortItem.content_parts` を state へ添付し、較正済み帰属確率＋Beta-Density SPRT で `assign` / `ambiguous` / `reject_open_set` を決める。
- `apply_filing_plan` は従来どおり `assign` のみ移動し、`ambiguous` / `reject_open_set` は絶対に自動移動しない。

### 3.4 比較条件アーム

| アーム | 構成 |
| :--- | :--- |
| OCR + Text System 1 | ローカル OCR（RapidOCR）／PDF テキスト抽出 → `gemini-decision-2`（テキストのみ） |
| Multimodal Embedding RAG | Vertex `gemini-embedding-2` 事前埋め込み＋Cosine Top-k（＋`gemini-3.8-flash` QA） |
| VLM Direct | Vertex `gemini-3.8-flash`（直接視覚回答・探索なし）、安価対照 `gemini-3.5-flash-lite` |
| Proposed Visual System 1 | OpenCode Go `gemini-decision-2`（Modality-First 探索／視覚 Open-Set 仕訳／視覚 Pre-RAG） |
| Cross-Vendor | OpenCode Go `gpt-6-luna-decision`（画像サブセット探索） |

---

## 4. `v0.6.0` 後方互換インターフェース仕様

### 4.1 Layer 1（`src/systemone_pathfinder/`・stdlib のみ）

| 対象 | 追加・変更（既定値付き・後方互換） |
| :--- | :--- |
| `SortItem` | `content_parts: Tuple[ContentPart, ...] = ()`、`has_media` プロパティ |
| `ux_ops.load_directory_items` | キーワード引数 `include_media="auto"|"true"|"false"`（既定 `"false"`）、`capabilities`、`min_image_long_edge_px=512` |
| `ux_ops.load_directory_items_report` | 新規。`SortItem` 列＋`media_report`（`media_loaded`, `loaded_media_count`, `skipped_media`, `skipped_low_resolution`, `decider_multimodal`） |
| `FileSystemTreeAdapter` | `include_media=False`、`leaf_content_parts()`、`skipped_low_res`、`media_leaf_count` |
| `Pathfinder` | 葉評価で `leaf_content_parts` があれば `StateInput` へ添付 |
| `DecisionSorter` / `DecisionFiler` / `PreRAGCurator` | `content_parts` 自動添付（空なら従来と完全同一の文字列 state） |
| `capabilities.build_capability_report` | `visual_search` ブロック（`version`, `decider_native_vision`, `image_min_long_edge_px`, `tools`, `text_only_boundary`） |
| `mcp_server` / `unified_mcp` | `search_tree` / `sort_documents` / `triage_files` / `curate_for_rag` に `include_media` 追加。レスポンスに `media_report`（`search_tree` は `media_loaded`/`skipped_low_resolution`） |
| `sys1 doctor` | `Native Vision v0.6.0` 行と `Visual Tools` 行、テキスト専用時は明示フォールバック表示 |

> `include_media` の既定は既存 MCP 呼び出し 100% 互換のため `"false"`。ネイティブ視覚を使う呼び出し側は `"auto"`（マルチモーダル Decider のときだけ読み込み）または `"true"` を明示する。

### 4.2 スキル・ドキュメント（Layer 2）

- `.agents/skills/ragless-tree-search/SKILL.md` と `decision-organizer/SKILL.md` に、ネイティブ視覚対応（`include_media="auto"`、長辺 512 px 下限、PDF 直入力優先）とテキスト専用 Decider 時の安全な境界（`skipped_media` 報告、ローカル OCR または親 VLM へ委譲、fail-closed）を明記する。
- `sys1 doctor` の JSON / テキスト双方でネイティブ視覚可否とツール別モードを確認できる。

---

## 5. Stage 2 受入基準

1. 既存 222 `unittest` ＋ 6 `pytest` が 1 件も壊れない。
2. 新規テスト `experiments/test_p5_stage2_visual.py` が次を網羅:
   - `SortItem.content_parts` の後方互換既定値、`load_directory_items_report` の `auto/true/false` と 512 px 未満除外。
   - `FileSystemTreeAdapter(include_media=True)` の視覚葉 `ContentPart` 添付、テキスト葉との混在、モック `<512px` 除外。
   - `DecisionFiler` の Open-Set 仕訳で視覚添付がクライアントへ渡ること、`reject_open_set` が自動移動されないこと。
   - `PreRAGCurator` の視覚重複除外・視覚改訂グループクラスタリング・最新版特定。
   - テキスト専用 `ModelCapabilities` で `include_media="auto"` がメディアを読まず `skipped_media` を報告すること。
   - MCP `search_tree` / `sort_documents` / `triage_files` / `curate_for_rag` の `include_media` と `media_report`、`sys1 doctor` の視覚ブロック。
3. Exp V0 合成証明（`experiments/exp_p5_v0_synthetic.py`、API $0）で Prop 1–4 と 3 破綻境界が固定シードで PASS し、`experiments/p5_v0_synthetic_results.json` を出力する。
4. `ruff check src scripts --select E9,F` 0 件、`mypy` 両パッケージ 0 件、外部依存ゼロ。
