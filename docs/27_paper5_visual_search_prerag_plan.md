# Paper 5 研究・実験計画書：Vectorless Visual Document Search, Open-Set Visual Filing, and Multimodal Pre-RAG Curation

**作成日**: 2026-12-17  
**シリーズ位置づけ**: Paper 1（[DOI: 10.5281/zenodo.24972909](https://doi.org/10.5281/zenodo.24972909)）・Paper 2（[Concept DOI: 10.5281/zenodo.25001970](https://doi.org/10.5281/zenodo.25001970)）・Paper 3（[Concept DOI: 10.5281/zenodo.25267409](https://doi.org/10.5281/zenodo.25267409)）・Paper 4（[Concept DOI: 10.5281/zenodo.25314795](https://doi.org/10.5281/zenodo.25314795)）に続く第 5 論文  
**基盤コード**: `systemone-pathfinder v0.5.0`（マルチモーダル `ContentPart` クライアント・4 象限 `ModelCapabilities`・統合 `sys1 mcp` を基盤とし、Paper 5 で `v0.6.0` のネイティブ視覚探索・視覚仕訳・視覚 Pre-RAG へ昇格）

---

## 1. 研究の核心と Paper 4 からの重要な引き継ぎ

Paper 1–2 は「テキスト文書」に対する Vectorless 探索・Open-Set 仕訳・Pre-RAG お掃除を確立し、Paper 4 はマルチモーダル判定モデル（`gemini-decision-2` / `gpt-6-luna-decision`）と VLM（Vertex `gemini-3.8-flash`）のハイブリッド承認ゲートを検証した。Paper 4 の実測と正直な負けから、Paper 5 で踏まえるべき 5 つの事実が確定している：

1. **画像トークン固定と 512 px 下限（Paper 4 Stage 0）**: 画像は 64〜1,536 px の全域で **1,064 トークン固定** であり、縮小はトークン節約にならず精度だけ落とす（64 px で 69.2%）。Paper 5 でも長辺 **512 px 以上** を前提にし、複数ページ資料は PNG 分割ではなく **PDF 直入力（約 573 tok/頁）** を既定にする。
2. **高 $M$ 共有メディアバッチと Modality Escalation の優位**: 同一メディアへ多数質問を投げる高 $M$ バッチ（出力 0 トークン）および「テキスト/メタデータ前段→必要時のみ視覚（$q < 0.585$）」がコスト優位の源泉。
3. **テキスト層が綺麗な文書では OCR+Text に勝てない（Paper 4 Exp G1 の教訓）**: 綺麗な埋め込みテキストを持つ文書ではテキスト処理の方が安くて強い。Paper 5 では **視覚構造依存文書（グラフ・フロー図・表・押印/赤入れ・UI スクショ・スキャン歪み）** と **クリーンテキスト層文書（対照群）** を明示的に層別し、両者の勝ち負け境界を正面から測る。
4. **Pre-RAG クレンジングの効果は「下流 QA が根拠に依存する課題」で測る（Paper 4 Exp G2 の教訓）**: Paper 4 のチェックリストは旧版スニペットに鈍感だった（$\delta = 0$）。Paper 5 では **旧版スライド・改訂前グラフ・ノイズスクショ・機密画面が混在する視覚コーパスに対する End-to-End VLM RAG QA** を組み込み、旧版視覚汚染（Stale Visual Poisoning）が実際にどれだけ VLM 回答を壊し、視覚 Pre-RAG でどれだけ回復するかを検証する。
5. **製品面の未完了を閉じる（`docs/26` §7）**: v0.5.0 時点で `sys1-find` / `sys1-triage` / `sys1-curate` は画像・PDF を `skipped_media` として安全にスキップしている。Paper 5 の Stage 2–4 で `ContentPart` をこれら本体へ直結し、マルチモーダル Decider 利用時はネイティブ視覚対応、テキスト専用 Decider 利用時は自動フォールバック／明示スキップとなる `v0.6.0` を完成させる。

---

## 2. リサーチクエスチョン（RQ1–RQ4）と 4 つの形式命題

### 2.1 リサーチクエスチョン

- **RQ1（Vectorless 視覚文書木探索と損益分岐点 $Q^*_{\text{vis}}$）**:
  画像・図表・スキャン PDF・UI スクショが混在する未索引ディレクトリ木（150〜200 ファイル・3〜4 階層）において、視覚 Pathfinder（$-\log p$ 最良優先探索＋Beta-SPRT 早期打ち切り、インデックス構築 0 ms）は Dense Multimodal Embedding（`gemini-embedding-2`）や OCR+Text Pathfinder と比べて R@1 / R@3・負例コスト・クエリ単価でどこが勝ちどこが負けるか？ 視覚版損益分岐クエリ数 $Q^*_{\text{vis}}$ は何クエリか？
- **RQ2（視覚 Pre-RAG キュレーションと旧版視覚汚染の低減）**:
  旧版グラフ・改訂前設計図・重複スクショ・ノイズ画像・機密画面が混在する視覚コーパスを `gemini-embedding-2` + VLM RAG へ投入する前に視覚 Pre-RAG（Stage 0 重複/サイズ除外 → Stage 2 ノイズ/機密ゲート → Stage 3 視覚改訂クラスタリング＆最新版特定）で浄化すると、未浄化 RAG や OCR 浄化 RAG に比べて旧版誤ヒット率・End-to-End VLM QA 正答率・DB サイズ／Embedding コストは有意に改善するか？
- **RQ3（Open-Set 視覚仕訳の OOD 誤配置抑止）**:
  散らかったダウンロードフォルダ（領収書・UI スクショ・構成図・請求書 PDF に、個人写真・ミーム・機密スクショ等の OOD 画像が混在）を既存フォルダ木へ仕分けるとき、視覚 Open-Set 仕訳は `gemini-embedding-2` 最近傍分類および OCR+Text 仕訳に比べて、ID 正答率を維持したまま OOD 誤配置率を大幅に抑えられるか？
- **RQ4（クロスベンダー汎化・プライバシー境界・3 つの破綻境界）**:
  上記ワークフローは `gemini-decision-2` と `gpt-6-luna-decision` の複数ベンダー間で一貫して機能するか？ また 3 つの破綻境界（① 極小文字・512 px 未満・回転スキャン、② 1 桁数値だけ変わった酷似スライドの視覚改訂比較、③ ローカル視覚判定器なしの厳格プライバシー境界）でどこまで耐え、どこで壊れるか？

### 2.2 形式命題（Stage 1 で数理凍結）

1. **Prop. 1（視覚 Vectorless 探索の損益分岐点 $Q^*_{\text{vis}}$）**: コーパスサイズ $N$、画像固定トークン $T_{\text{img}} \approx 1{,}064$、PDF 頁単価 $T_{\text{pdf}}(p) \approx 557 + 573p$、負例割合 $\eta$、Beta-SPRT 早期打ち切り削減率 $\gamma_{\text{SPRT}}$ を用いた `gemini-embedding-2` 事前索引コストと視覚 Pathfinder オンライン探索コストの閉形式損益分岐点。
2. **Prop. 2（Modality-First 階層ルーティング優位条件）**: ディレクトリ名・ファイル名・埋め込みテキスト層をテキスト判定で枝刈りし、候補葉ノードまたは視覚専用ノード（図表・スキャン・UI）のみ視覚評価へ昇格させる 2 段階探索が、全件視覚探索より厳密に安価かつ視覚専用ターゲットの Recall を維持する条件。
3. **Prop. 3（視覚 Pre-RAG 汚染低減と正味索引コスト削減）**: 旧版・重複・ノイズの事前除外率 $\rho$ と下流 `gemini-embedding-2` インデックス削減・VLM QA 改善の関係式（Paper 2 Prop. 3 のマルチモーダル拡張）。
4. **Prop. 4（Open-Set 視覚仕訳の OOD 棄却保証）**: フォルダ候補選択＋較正済み絶対 `noul`/SPRT ゲートが、Closed-Set な Cosine 類似度トップ 1 割当に対して OOD 誤配置を抑える条件。

---

## 3. 比較条件と評価モデル構成

| アーム | 役割 | モデル構成 |
| :--- | :--- | :--- |
| **Baseline 1: OCR + Text System 1** | Paper 1–2 既存方式（ローカル OCR 抽出→テキスト判定） | RapidOCR / PDF テキスト抽出 ＋ `gemini-decision-2`（テキストのみ）または `e2b` |
| **Baseline 2: Multimodal Embedding RAG** | 現行デファクト対抗馬 | Vertex `gemini-embedding-2`（画像/PDF 埋め込み）＋ Cosine Top-k ＋ `gemini-3.8-flash`（QA） |
| **Baseline 3: VLM Direct** | ゲート・探索なしの直接視覚 LLM 比較 | Vertex `gemini-3.8-flash`（および安価対照 `gemini-3.5-flash-lite`） |
| **Proposed: Visual System 1** | 提案手法（Vectorless 視覚探索・視覚 Open-Set 仕訳・視覚 Pre-RAG） | OpenCode Go `gemini-decision-2`（＋必要時のみ VLM 根拠抽出） |
| **Cross-Vendor Arm** | 外部妥当性（画像サブセット探索的比較） | OpenCode Go `gpt-6-luna-decision`（同一 `/v1/systemone` エンドポイント） |

### 統計規約（Paper 2–4 と完全統一）
- 全主比較はアイテム単位の **McNemar 正確検定**（二値正誤）または **Wilcoxon 符号順位検定**（連続値）、二項指標は **Clopper–Pearson 95% 信頼区間**、複数確認的主検定は **Holm–Bonferroni 補正**。
- レイテンシは単発ではなく **反復プローブ（中央値・IQR・1.5 IQR 外れ値）** で計測。
- 実験データセットは **Paper 4（seed `20261216` / `20261218`）および Paper 5 Stage 0 パイロットと SHA-256 交差 0** をコードで強制検証する。
- 負けた条件（例：クリーンテキスト層文書でのコスト/速度劣後、微小差分改訂での失敗、極小文字での精度低下）を事前登録どおりそのまま報告する。

---

## 4. 5 段階の実行ロードマップ（論文のお作法準拠）

### Stage 0: 探索的パイロット（小規模実測・Go/No-Go 判定）
- **目的**: 本実験設計の前提定数とリスク箇所を最小コスト（概算 \$0.05〜\$0.15 以内）で実測確定する。
- **検証 4 項目**:
  1. **視覚改訂ペア比較の解像度・感度**: グラフ棒の数値変更・アーキテクチャ図の要素追加・スライド版数フッター変更・微小 1 桁数値差分（各 5 ペア）で、`gemini-decision-2` と `gpt-6-luna-decision` が「どちらが新しい／改訂版か」を対称評価付きで判別できるか実測。
  2. **`gemini-embedding-2` 視覚埋め込み計測**: PNG（512/1024 px）と PDF（1–4 頁）の埋め込みトークン・レイテンシ・OOD 画像とのコサイン類似度分布を実測。
  3. **Modality-First 枝刈りの精度確認**: フォルダ要約（テキスト）→ 視覚葉ノード（PNG/PDF）の 2 段階探索で、視覚専用ターゲット（図表・UI・スキャン）を正しく到達できるか 10 クエリで疎通。
  4. **ペイロード＆安全性アサーション**: `SystemOneHttpClient` の `User-Agent`・`input_tokens >= 1000` アサーション・Vertex プロジェクト解決・エラーサニタイズの正常動作を確認。
- **成果物**: `experiments/p5_pilot_media_generator.py`, `experiments/exp_p5_stage0_pilot.py`, `experiments/p5_stage0_pilot_results.json`, `docs/27b_paper5_pilot_report.md`。

### Stage 1: 仕様書＆評価事前登録書の凍結
- Stage 0 実測を反映し、以下 2 文書を凍結する（実コード・本実験の前）：
  1. `docs/28_paper5_visual_search_prerag_spec.md`（Prop 1–4 の数理凍結、Modality-First 探索・視覚 Pre-RAG・視覚 Open-Set 仕訳のアルゴリズム契約、`v0.6.0` Layer 1/2 拡張仕様）
  2. `docs/29_paper5_eval_prereg.md`（RQ1–RQ4、確認的主検定 C1–C4、データ規模・クラス構成・固定シード `20261220` 系、3 つの破綻境界、SHA-256 リークゼロ規約、追記ログ制）
- 重要な設計分岐（本実験ファイル数、QA 問数、コスト上限）はユーザー確認を取って凍結する。

### Stage 2: 本体実装（`v0.6.0` マルチモーダル拡張）＋ 合成検証 Exp V0（\$0）
- **外部依存ゼロ（stdlib のみ）** で `src/systemone_pathfinder/` を後方互換拡張：
  - `FileSystemTreeAdapter` / `Pathfinder`: テキスト＋視覚葉ノード（PNG/PDF、長辺 512 px チェック＋`ModelCapabilities` 自動分岐）に対応する `VisualFileSystemTreeAdapter`（または `include_media=True` オプション）を追加。
  - `DecisionFiler` (`sys1-triage`) & `PreRAGCurator` (`sys1-curate`): `SortItem` へ任意の `content_parts: Tuple[ContentPart, ...]` を後方互換追加し、マルチモーダル Decider 利用時は視覚ファイルをネイティブ評価、テキスト専用 Decider 利用時は `skipped_media` へ安全フォールバック。
  - `ux_ops.py` / `mcp_server.py` / `unified_mcp.py`: `include_media`（`auto` / `true` / `false`）で 4 象限と連動させ、既存 222 `unittest` ＋ 6 `pytest` が 1 件も壊れないことを保証。
- **Exp V0（\$0 合成証明）**: `experiments/exp_p5_v0_synthetic.py` で Prop 1–4 と破綻境界を API コスト \$0 で事前証明。

### Stage 3: 本実験（Exp V1–V4・見積提示＆ユーザー承認ゲート必須）
- 新規独立コーパス生成器 `experiments/p5_main_media_generator.py`（Stage 0・Paper 4 と SHA-256 交差 0）とハーネス `experiments/exp_p5_stage3_main.py`（`--dry-run` / `--execute`・キャッシュ・`max_api_calls` 上限・429 バックオフ・コスト集計）を構築。
- **実 API 実行前に必ず見積もり（コール数・トークン・金額・所要時間）を提示し、ユーザー明示承認を得てから実行する**。
  - **Exp V1**: Vectorless 視覚文書木探索（150–200 ファイル木、正例＋負例、視覚依存層 vs クリーンテキスト層、Beta-SPRT 効果、$Q^*_{\text{vis}}$ 実測）
  - **Exp V2**: 視覚 Pre-RAG キュレーション ＋ End-to-End VLM QA（未浄化 vs OCR 浄化 vs 視覚 Pre-RAG、`gemini-embedding-2` + `gemini-3.8-flash`）
  - **Exp V3**: Open-Set 視覚仕訳（ID フォルダ vs OOD ミーム/個人写真/機密スクショ）
  - **Exp V4**: 3 つの破綻境界（低解像度/極小文字/回転、微小 1 桁差分改訂、厳格プライバシー fail-closed）＋ クロスベンダー（`gpt-6-luna-decision`）＋ 反復レイテンシプローブ
- **成果物**: `experiments/p5_v{1,2,3,4}_*.json`, `experiments/p5_stage3_stats_summary.json`, `docs/30_paper5_benchmark_report.md`。

### Stage 4: 製品仕上げ（`v0.6.0`）・Paper 5 執筆・PDF ビルド・公開準備
- `ragless-tree-search` / `decision-organizer` スキルと `sys1 doctor` へネイティブ視覚探索・視覚整理モードを反映。
- `scripts/gen_paper5_numbers.py` で一次 JSON から `paper/paper5_results.tex` を自動生成し、`paper/paper5_visual_search_prerag.tex` を執筆（Paper 1–4 の確定 DOI をすべて引用）。
- TinyTeX で PDF ビルドし、**Error 0・Warning 0・Overfull hbox 0 に加え、`pypdf` による全ページ抽出テキストの組版検査（`\\$` 抜け等のチェック）** を必須化する。
- `scripts/publish_paper5_to_zenodo.py --dry-run` まで完了し、**`git push`・Zenodo `--publish`・PyPI `v0.6.0`・記事公開は必ずユーザー明示承認待ちで止める**。

---

## 5. 必須ガードレール（Paper 4 監査の教訓を反映）

1. **秘密・個人情報・内部メモ保護**: API キー・Vertex プロジェクト ID・実 IP・個人パス・`docs/internal_*` を公開ファイル・JSON・コミットへ一切出さない。
2. **全パッケージ静的検査**: 品質ゲートでは `mypy` を `src/systemone_pathfinder` だけでなく `src/systemone_gate`・`src/systemone_memory` へも、`ruff` を `src` と `scripts` の新規ファイルへも必ず回す。
3. **PDF 実テキスト組版チェック**: `pdflatex` が Error 0 でも `\\$` のような偶数 `$` 崩れは通過する。ビルド後に必ず `pypdf` で金額・数式・表の抽出テキストを確認する。
4. **誠実注記の本文同期**: ベンチマークレポートの限界・診断アーム前提は、必ず論文 `.tex` 本文へも同期する。
5. **承認ゲート厳守**: 大規模実 API 実行、`git push`、Zenodo `--publish`、PyPI 公開、記事公開はいずれも無断実行禁止。
