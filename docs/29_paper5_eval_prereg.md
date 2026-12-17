# Paper 5 評価事前登録書 Rev.1（凍結・追記ログ制）: Visual Search, Visual Filing, and Multimodal Pre-RAG Curation

**作成日**: 2026-12-17  
**凍結タイミング**: Stage 3 本実験（Exp V1–V4）の実 API 実行前  
**関連文書**: `docs/28_paper5_visual_search_prerag_spec.md`（仕様）、`docs/27_paper5_visual_search_prerag_plan.md`（計画）

> **追記ログ制**: 本文書は凍結済みである。実行後の変更は必ず §8 追記ログに日付・理由・影響を記載する。無記載の変更を確認的主検定へ適用しない。

---

## 1. リサーチクエスチョン（RQ1–RQ4）

- **RQ1**: 未索引の混在ディレクトリ木で、視覚 Pathfinder（Modality-First 2 段階＋Beta-SPRT）は OCR+Text Pathfinder・Multimodal Embedding RAG・VLM Direct と比べて R@1/R@3・負例コスト・クエリ単価のどこで勝ち、どこで負けるか。視覚版損益分岐 $Q^*_{\text{vis}}$ は何クエリか。
- **RQ2**: 旧版グラフ・重複・ノイズ・機密画面が混在する視覚コーパスを Pre-RAG キュレーションしてから `gemini-embedding-2` + `gemini-3.8-flash` QA へ投入すると、未浄化 RAG・OCR 浄化 RAG に比べて旧版ヒット率・QA 正答率・DB 件数が改善するか。
- **RQ3**: Open-Set 視覚仕訳は Closed-Set な埋め込み最近傍・OCR+Text 仕訳に比べ、ID 正答率を維持しつつ OOD 誤配置率を抑えるか。
- **RQ4**: 上記はクロスベンダー（`gpt-6-luna-decision`）で一貫するか。3 つの破綻境界（① 低解像度・極小文字・回転、② 微小 1 桁数値差分改訂、③ 厳格プライバシー fail-closed）でどこまで耐え、どこで壊れるか。

## 2. 確認的主検定（C1–C4）と統計規約

| ID | 実験 | 比較 | 指標 | 検定 |
| :--- | :--- | :--- | :--- | :--- |
| **C1** | Exp V1 | Proposed Visual System 1 vs OCR + Text System 1（視覚依存層 12 クエリ） | R@1（正解葉が top-1） | アイテム単位 McNemar 正確検定（両側） |
| **C2** | Exp V2 | Visual Pre-RAG vs Naive RAG（QA 16 問） | End-to-End QA 正答 | アイテム単位 McNemar 正確検定（両側） |
| **C3** | Exp V3 | Proposed Visual Filing vs Embedding NN 閉集合仕訳（45 アイテム） | 正しい処理率（ID は正フォルダへ `assign`、OOD は `reject_open_set`） | アイテム単位 McNemar 正確検定（両側） |
| **C4** | Exp V4 Boundary 1 | 512 px 以上対照 vs 512 px 未満・極小文字・回転（同一 12 問） | 視覚 QA 正答（`gemini-decision-2`） | アイテム単位 McNemar 正確検定（両側） |

- **多重比較補正**: C1–C4 の 4 確認的主検定に **Holm–Bonferroni 補正**を適用し、`p_holm < 0.05` を有意とする。探索的比較は Holm 補正を併記するが確認的主検定に含めない。
- **二項指標の信頼区間**: **Clopper–Pearson 95% CI** を全正答率・R@1・棄却率に付与する。
- **連続値の比較**: API コール数・トークン数・レイテンシ・DB 件数差は **Wilcoxon 符号順位検定**（両側・正規近似・タイ補正・連続性補正）を報告する。
- **レイテンシ**: 単発値ではなく反復プローブ（後述）の中央値・Q1/Q3・IQR・1.5 IQR 外れ値を報告する。
- **負け条件の事前宣言**:
  - **N1（クリーンテキスト層）**: クリーンテキスト層 12 クエリでは OCR+Text Pathfinder が R@1・コストで Proposed と同等以上になる可能性が高く、劣後した場合もそのまま報告する。
  - **N2（微小 1 桁差分改訂）**: Boundary 2 で `gemini-decision-2` の新旧判別正答率が 0.6 未満なら、視覚改訂比較の破綻境界と認定する。
  - **N3（厳格プライバシー）**: クラウド Multimodal Decider は `strict_privacy` で 100% 遮断（外部送信 0）し、自動処理被覆率 0% の fail-closed 結果をそのまま報告する。

## 3. 本実験データセット設計（すべて合成・独立固定シード）

**マスターシード**: `20261220` 系。全メディアは Pillow / PyMuPDF で合成し、実在の組織データ・個人情報を含まない。

### 3.1 Exp V1（Vectorless 視覚文書木探索）

- **固定シード**: media `20261220`、queries `20261221`。
- **木**: 150 ファイル・3 階層・8 トピックフォルダ（Sales / Finance / Engineering / HR / Legal / Operations / Product / Research）。各フォルダ配下にサブフォルダ 2〜3、葉にテキスト（`.md`/`.txt`）と視覚文書（PNG チャート/フロー図/UI スクショ/スキャン風、PDF 1〜2 頁）を混在。**視覚依存 60 件（PNG 40 + PDF 20）＋クリーンテキスト 90 件**。ファイル名は原則中立（`img_xxx.png` / `doc_xxx.pdf` / `note_xxx.md`）とし、フォルダ名のみトピック手掛かりを持つ。
- **クエリ**: 32 問 = **視覚依存ターゲット 12 問**（グラフの最大値・フロー図の追加要素・UI の警告件数・スキャンの日付等、画像を読まないと答えられない）＋ **クリーンテキストターゲット 12 問**＋ **負例 8 問**（どの文書にも答えが無い）。
- **条件**:
  1. OCR + Text Pathfinder（RapidOCR / PDF 抽出テキスト＋`gemini-decision-2` テキストのみ）
  2. Multimodal Embedding RAG（`gemini-embedding-2` で全 150 文書を事前埋め込み、クエリ埋め込みの Cosine Top-1/Top-3。画像の直接埋め込みが API 仕様上不成立の場合は OCR テキスト埋め込みへ決定的にフォールバックし、監査へ明記）
  3. VLM Direct（`gemini-3.8-flash` に全視覚葉のコンタクトシート画像とテキスト一覧を渡し、1 回で選ばせる。探索なし）
  4. Proposed Visual System 1（Modality-First ツリー探索＋`gemini-decision-2` 視覚葉 `noul`＋負例への Beta-SPRT 早期打ち切り）
- **副指標**: 負例クエリ API コール数・入力トークン（SPRT あり/なし）、R@3、総コスト、$Q^*_{\text{vis}}$（実測 list-price と Go Plus $0 の両方）。

### 3.2 Exp V2（視覚 Pre-RAG キュレーション＋End-to-End VLM QA）

- **固定シード**: media `20261222`、QA `20261223`。
- **コーパス**: 64 視覚文書 = **10 トピック × 4 版（旧→新、各版でグラフ数値・版数マーカー・本文が変化する PNG/PDF）＝40 件** ＋ **完全重複 8 件**（同一バイトのコピー）＋ **ノイズ 8 件**（ミーム風・個人メモ風・白紙スクショ）＋ **機密 8 件**（`機密` / `CONFIDENTIAL` の可視マーカー付き画面）。
- **QA**: 16 問。各問はトピックの**最新版にのみ正しい事実**（例: 「2026 Q3 の APAC 売上目標は？」）を問い、旧版には意図的に異なる数値・版を記載する。
- **条件**:
  1. **Naive RAG**: 全 64 件を `gemini-embedding-2` で索引 → Top-3 根拠を `gemini-3.8-flash` に渡して作答。
  2. **OCR-Cleaned RAG**: ローカル OCR テキストに対し v0.6.0 `PreRAGCurator`（テキストモード、`gemini-decision-2` テキスト）で浄化 → 残存を埋め込み → Top-3 → VLM 作答。
  3. **Visual Pre-RAG**: v0.6.0 視覚 `PreRAGCurator`（Stage 0 重複 → Stage 2 視覚ノイズ/機密ゲート → Stage 3 視覚改訂クラスタ＋最新版特定）→ `keep_latest` のみ埋め込み → Top-3 → VLM 作答。
- **指標**: QA 正答率、旧版ヒット率（Top-3 に `archive_stale` が含まれる割合）、ノイズ・機密残存件数、索引件数・埋め込み呼び出し数・正味コスト。

### 3.3 Exp V3（Open-Set 視覚仕訳）

- **固定シード**: media `20261224`。
- **既存フォルダ木**: 4 カテゴリ（Receipts / Invoices / UI_Screens / Diagrams）各フォルダに代表見本 3 件（計 12 件）。
- **インボックス**: **45 件 = ID 30 件**（領収書 8・請求書 8・UI スクショ 7・構成図 7）＋ **OOD 15 件**（個人メモ風画像 5・ミーム風 5・機密スクショ 5）。
- **条件**:
  1. Embedding NN（`gemini-embedding-2` でフォルダ重心を計算し Cosine Top-1 へ常時割当＝Closed-Set）。
  2. OCR + Text DecisionFiler（OCR テキスト＋`gemini-decision-2` テキスト、Open-Set 2 層）。
  3. Proposed Visual DecisionFiler（`gemini-decision-2` 視覚添付、Open-Set 2 層＋Beta SPRT）。
- **指標**: ID 正答率、OOD 誤配置率（OOD を既存フォルダへ `assign` した率）、要確認率、正しい処理率。

### 3.4 Exp V4（3 破綻境界 ＋ クロスベンダー ＋ 反復レイテンシ）

- **固定シード**: boundary media `20261225`、latency `20261226`。
- **Boundary 1（低解像度・極小文字・回転）**: 12 ケース = 低解像度 4（長辺 256 px）＋極小文字 4（6〜8 px フォント）＋回転スキャン 4（90/180/270 度・傾き）。各ケースに対照の 512 px 以上正常版を用意し、同一質問で正答を比較（C4）。低解像度画像は製品ガードでは送信されないため、**境界実験としてのみ** API へ送る（製品挙動は除外）。
- **Boundary 2（微小 1 桁数値差分改訂）**: 10 ペア。2 枚のスライドは版数フッターとグラフ内の 1 桁数値のみが異なる。対称評価（A→B と B→A の両順）で「どちらが新しいか」を `gemini-decision-2` に判定させ、正答率・一貫性を測る（対称なし/あり）。
- **Boundary 3（厳格プライバシー fail-closed）**: 機密 10 件＋非機密 10 件のプローブ。`strict_privacy` かつクラウド Decider 設定で、外部送信 0 件・全件 `DEFER` を確認。ローカル OCR の可視マーカー検出率も記録。
- **クロスベンダー**: V1 視覚クエリのうち 8 問を `gpt-6-luna-decision` で同一条件実行（探索的一致率・R@1）。
- **反復レイテンシプローブ**: 代表 5 入力 × 4 反復 = 各層 $n=20$（`gemini-decision-2` 画像、Vertex `gemini-3.8-flash`、`gemini-embedding-2`）。キャッシュ無効・新規呼び出し。

## 4. その他の探索的主比較

- V1: Proposed vs Embedding RAG R@1（視覚層・全層）、Proposed vs VLM Direct R@1、Proposed vs OCR+Text（テキスト層）、R@3、API コール数・入力トークン（Wilcoxon）。
- V1: SPRT あり vs なしの負例コール数・正例 Recall（探索的）。
- V2: Visual Pre-RAG vs OCR-Cleaned RAG QA 正答、旧版ヒット率、DB 削減率。
- V3: Proposed vs OCR+Text 正しい処理率、ID 正答率、OOD 誤配置率の Clopper–Pearson CI。
- V4: Boundary 1/2 の正答率 CI、クロスベンダー一致率 CI。

## 5. データ漏洩・汚染防止規約（SHA-256 交差ゼロ）

- `experiments/p5_main_media_generator.py` は生成した全メディア（PNG/PDF）の SHA-256 を収集し、次との交差件数を自動検査する:
  - Paper 4 全データ: `experiments/data/p4_main/**`, `experiments/data/pilot_p4/**`（存在する全ファイル）
  - Paper 5 Stage 0 フィクスチャ: `experiments/data/pilot_p5/**`
- 交差件数 > 0 の場合は生成を失敗させ、`experiments/p5_leak_check_results.json` に `passed: false` を記録する。交差 0 の場合のみ `passed: true`。
- ID プレフィックスは `p5v1_` / `p5v2_` / `p5v3_` / `p5v4_` とし、Paper 4 の `p4g_` / `jp_` 等と衝突させない。
- 生成メディアは `experiments/data/p5_main/`（`.gitignore` 済みのローカルデータ）へ置き、公開 JSON には相対 ID・SHA-256 のみを記録する。

## 6. 実行監査・コスト規約

- ハーネス `experiments/exp_p5_stage3_main.py` は `--dry-run` / `--execute` / `--resume`、ファイルキャッシュ、`max_api_calls` 上限、HTTP 429 指数バックオフ、モデル別トークン・概算金額集計、エラーサニタイズ（API キー・プロジェクト ID・トークン非出力）、`--opencode-key-file` 実行時読み込みを備える。
- 実 API 実行前に推定コール数・トークン数・所要時間・概算金額を提示し、**ユーザーの明示承認を得てから実行する**。
- 無効試行（失敗・再試行・中止）が発生した場合は `p5_stage3_cumulative_audit.json` とベンチマーク報告へ全開示する。
- 使用許可モデル: OpenCode Go `gemini-decision-2` / `gpt-6-luna-decision`、Vertex `gemini-embedding-2` / `gemini-3.8-flash` / `gemini-3.5-flash-lite` のみ。Pro 等は使用しない。
- OpenCode Go は Go Plus 枠（$0 課金）として扱い、list-price 換算を併記する。`gemini-embedding-2` の単価が未確定の場合は 0 計上とし「未取得」を明記する。

## 7. 出力成果物

- `experiments/p5_main_media_generator.py`、`experiments/p5_leak_check_results.json`
- `experiments/exp_p5_stage3_main.py`、`experiments/p5_stage3_estimate.json`
- `experiments/p5_v1_search_results.json`、`experiments/p5_v2_prerag_results.json`、`experiments/p5_v3_filing_results.json`、`experiments/p5_v4_boundary_results.json`、`experiments/p5_stage3_stats_summary.json`、`experiments/p5_stage3_api_usage.json`、`experiments/p5_stage3_latency_results.json`、`experiments/p5_stage3_cumulative_audit.json`
- `docs/30_paper5_benchmark_report.md`（§9 誠実な注記・負け結果・破綻境界を含む）

## 8. 追記ログ

| 日付 | 変更 | 理由 | 確認的主検定への影響 |
| :--- | :--- | :--- | :--- |
| 2026-12-17 | 初版凍結（Rev.1） | Stage 3 実行前の事前登録 | なし（初版） |
| 2026-12-17 | 実行後追記: V1 視覚 PDF を 1 頁から 2 頁構成へ再生成（ファイル数・ID・クエリは不変） | 1 頁画像 PDF の OpenCode Go `input_tokens` が 716–729 と仕様の 1,000 未満アサーションに抵触したため（2 頁で 1,281 tokens を診断確認）。失敗試行は監査 JSON に全開示 | なし（C1–C4 の仮説・検定は不変、失敗試行は有効実行から除外） |
| 2026-12-17 | 実行後追記: 埋め込み呼び出しを直列化（0.8 秒間隔）＋ Retry-After バックオフへ変更 | HTTP 429 レート制限で V1 埋め込みが中断（41 errors）。単価・モデル・タスクは不変 | なし（埋め込み取得方法のみ。結果は同一 `gemini-embedding-2`） |
| 2026-12-17 | 実行後追記: Boundary 2 の方向一貫率の集計式を修正（forward の A 判定と reverse の B 判定が同内容を指す場合を一貫とする）、Boundary 3 のローカル OCR マーカー判定から「Non-confidential」を除外、V4 クロスベンダー失敗 8/8 を「測定不能」と明記 | 実行後の実装バグ・誤検出・API 失敗の是正。一次応答は変更せず再集計のみで、Boundary 2 は対称正答率 1.0 のまま、Boundary 3 は誤検出 10→0（機密検出 10/10 不変）、クロスベンダーは有効な性能推定なし | 確認的 C4 は p=1.0 のまま（N2 は未確認のまま）。N3 の fail-closed 判定は不変（外部送信 0） |
| 2026-12-17 | 実行後追記: Boundary 2 刺激に OLD/NEW 明示語が含まれ課題が易しすぎたこと、Stage 0 独立 API パイロット未実施を限界として明記 | 誠実な限界開示。生成刺激は実行済みのまま保存し、厳密な微小差分テストは将来課題 | なし（N2 未確認を頑健性の証拠として解釈しない） |
| 2026-12-17 | 実行後追記: 有効実行 API 使用量を「一意キャッシュ応答 + 非キャッシュ latency probe」から再構成し、失敗試行は累積監査へ分離 | 再実行時にキャッシュを再利用したため、単一セッションの予算集計だけでは有効実行総量を過小計上するため。全試行は監査 JSON に開示 | なし（統計検定・一次結果 JSON の数値には影響なし） |

---

## 9. Addendum 2（Rev.1.1 改訂プロトコル・2026-12-17 凍結）

> 本文書 §1–§7 の凍結済み v1.0 プロトコルおよび `experiments/p5_v{1,2,3,4}_*.json` は **1 バイトも書き換えない**。本 Addendum は v1.1（`v0.6.1`）の独立追補実験 R1–R4 を **実 API 実行前に** 凍結するものである。v1.0 JSON の基準 SHA-256 は次の 4 値: `p5_v1_search_results.json=78ead9d5902aa6084c7400593a98583146c347a4825e099edf23d5cabb2ec3cb`、`p5_v2_prerag_results.json=48810da08566089cf227193f3d119d821305afa9ee401de7390697807e2ae4ca`、`p5_v3_filing_results.json=a5d73b50829660809a93c830932dd3ed2c582273b5c46baec9f55bed12937d98`、`p5_v4_boundary_results.json=300a43ff5ea549ab081af168ffd1d42dc94e167d3bb6e9bd94eb04ed5ff00786`。

### 9.1 共通規約・新シード・リークゼロ

- **目的**: v1.0 で露呈した R1（V3 閾値未校正）・R2（Boundary 2 の OLD/NEW 語リーク）・R3（V1 検出力不足と SPRT 正例崩壊）・R4（Luna 視覚入力エラー未切り分け）を、独立データ・独立シードで再検証する。R5（`systemone_memory/curate.py` mypy 4 件）は製品パッチとして解消する。
- **新シード（すべて `20261221` 系）**:
  - R1 dev: `20261221` / R1 expanded test: `20261222` / R2 B2': `20261223`
  - R3 V1-ext tree: `20261224` / R3 query assignment: `20261225` / R4 probe PNG: `20261226`
- **リークゼロ規約**: `experiments/p5_v11_media_generator.py` は v1.1 生成メディア全件の SHA-256 を収集し、Paper 4 全データ・Paper 5 Stage 0・Paper 5 v1.0 全メディア（`p5_main` 配下すべて、v1.0 V3 テスト 45 件を含む）との交差 0、および R1 dev 30 件と R1 expanded test 60 件の交差 0 を自動検査して `experiments/p5_v11_leak_check_results.json` に記録する。交差 > 0 なら生成を失敗させる。
- **v1.0 一次データ保持**: v1.1 ハーネスは `experiments/p5_v11_*.json` のみを書き、v1.0 の `p5_v{1,2,3,4}_*.json` を一切開かない（読み取りのみ）。実行前後で上記 4 ハッシュの不変を検証する。
- **統計規約**: 二値比較はアイテム単位 McNemar 正確検定（両側）、連続値は Wilcoxon 符号順位検定（両側）、二項率は Clopper–Pearson 95% CI。確認的主検定は **C1' / C3' / C_SPRT' / B2' の 4 本**に Holm–Bonferroni 補正（α=0.05）。探索的比較は別枠の Holm 補正を併記し、確認的結論に混ぜない。負け・非有意・API 失敗はそのまま報告する。
- **モデル規約**: OpenCode Go `gemini-decision-2` / `gpt-6-luna-decision`（Go Plus 枠 $0、`User-Agent` 必須、画像/PDF は `input_tokens >= 1000` アサーション必須）、Vertex `gemini-embedding-2` / `gemini-3.8-flash` / `gemini-3.5-flash-lite` のみ（Pro 禁止）。埋め込みは直列化＋Retry-After バックオフ、エラーは API キー・プロジェクト ID をサニタイズする。
- **コスト上限**: 実 API 実行前に `--dry-run` 見積（`experiments/p5_v11_estimate.json`）を提示しユーザー明示承認を得る。目安は Vertex 課金対象 **$1.00 以内**（本改訂の主要判定は OpenCode Go のため実際の Vertex 課金はほぼ $0、埋め込みは単価未確定で 0 計上）。

### 9.2 R1: Exp V3-cal（独立 dev 校正 → 未見テスト 2 集合）

- **dev セット（seed `20261221`・30 件）**: 既存 4 フォルダ（receipts / invoices / ui_screens / diagrams）に属する ID **20 件**（各 5 件）＋ OOD **10 件**（個人メモ風 3・ミーム風 3・機密スクショ 4）。
- **生確率取得**: 各 dev アイテムについて `gemini-decision-2` へ 1 回のバッチ `noul` 質問（4 フォルダ分 `belongs_0..3`、フォルダ要約 4 件＋対象画像を添付）を行い、`p_member[item, folder]` を取得。`best_p = max_f p_member`、`best_folder = argmax_f p_member`（同値時は `receipts < invoices < ui_screens < diagrams` の順）。
- **閾値決定規則（dev で凍結）**: 候補格子 `tau_accept ∈ {0.50, 0.55, ..., 0.95}`、`tau_reject ∈ {0.05, 0.10, ..., tau_accept - 0.05}`。判定規則は `assign`（`best_p >= tau_accept`、割当先は `best_folder`）、`reject_open_set`（`best_p < tau_reject`）、それ以外 `ambiguous`。dev 上の **OOD 誤配置率 0%** を制約とし、dev ID 正解数（`best_folder == target` かつ `assign`）を最大化する。同点は `tau_accept` が大きい方 → `tau_reject` が小さい方 → フォルダ順の辞書順で決定する。結果の `(tau_accept*, tau_reject*)` を結果 JSON に凍結記載し、テスト評価前に変更しない。
- **未見テスト集合①（v1.0 同一 45 件）**: 既存 `p5_main/v3_inbox` の 45 件（ID 30 / OOD 15）。v1.0 の Embedding NN・OCR+Text・未校正 Visual の数値は凍結済み `p5_v3_filing_results.json` から再利用し、v1.1 校正 Visual は新規に 45 コールで生確率を取得して凍結閾値を適用する（レプリケーション評価）。
- **未見テスト集合②（新規 expanded 60 件・seed `20261222`）**: ID **40 件**（receipts 10 / invoices 10 / ui_screens 10 / diagrams 10）＋ OOD **20 件**（個人メモ 7・ミーム 7・機密スクショ 6）。新規フォルダ見本 12 件（各 3）を用い、4 アームを新規評価する:
  1. **Embedding NN（Closed-Set）**: `gemini-embedding-2` で見本 12＋アイテム 60 を埋め込み、フォルダ重心 Cosine Top-1 へ常時割当。
  2. **OCR+Text DecisionFiler**: ローカル OCR テキスト＋`gemini-decision-2` テキスト、v0.6.0 と同じ `DecisionFiler(top_m=4, tau_accept=0.60, tau_reject=0.40)`。
  3. **v1.0 未校正 Visual**: 画像添付の実 `DecisionFiler` を同既定閾値で実行。
  4. **v1.1 校正 Visual**: 1 アイテム 1 バッチ（4 フォルダ `noul`）で `best_p` を取得し、凍結 `(tau_accept*, tau_reject*)` と上記決定規則を適用。
- **指標**: 正しい処理率 = (ID が正解フォルダへ `assign` または OOD が `reject_open_set`) / 全件。ID 正答率（ID 件数分母）・ID 割当被覆率・OOD 誤配置率（OOD 件数分母）・要確認件数を併記。
- **確認的主検定 C3'**: expanded 60 件における **v1.1 校正 Visual vs Embedding NN の正しい処理率**（McNemar 両側）。v1.0 45 件での再現、v1.1 校正 vs v1.0 未校正の ID 正答率改善、校正 vs OCR+Text は探索的。

### 9.3 R2: Exp V4-B2'（語彙リークゼロ純粋 1 桁視覚差分・20 ペア）

- **刺激（seed `20261223`・20 ペア・PNG）**: 各ペアは同一タイトル・同一レイアウト・同一色構成の 840×600 スライド 2 枚。棒グラフ 1 本の高さと数値ラベル（3 桁のうち 1 桁のみ）が変化し、右下の極小日付（例 `2026-10-18` vs `2026-11-18`）のみが異なる。A/B のうち日付が後の方を「later」とする（位置は 10 ペアずつ交互）。質問は「Which slide is the later revision? Answer A or B.」とし、対称評価（A→B と B→A の両順）で判定させる。
- **刺激リーク自動アサーション**: 生成画像に描画した全テキスト行・ペアメタデータ・ファイル名を対象に、正規表現 `\b(OLD|NEW|v1|v2|REVISED|UPDATED)\b`（大文字小文字無視）および `旧`・`新` が **0 件**であることをユニットテストで強制検証する。違反時は生成・テストを失敗させる。
- **評価**: 対称なし正答率（先提示順のみ）、対称あり正答率（`p_a_sym = 0.5*(p_forward(A newer) + 1 - p_reverse(first=B newer))`）、方向一貫率（forward の A 判定と reverse の B 判定が同じ答えを指す割合）、平均確信度を報告。破綻境界判定は **対称あり正答率 < 0.60**。
- **確認的主検定 B2'**: 対称あり正答率が 0.60 未満であることを支持する片側二項正確検定（$H_0: p \ge 0.60$ vs $H_1: p < 0.60$、n=20）の p 値を Holm 族へ含める（境界確認は p_holm<0.05 かつ対称あり正答率<0.60）。0.60 以上なら「境界未確認」と正直に報告する。

### 9.4 R3: Exp V1-ext（視覚 n=36 拡張・改訂 SPRT・分離インデックス探索）

- **木とクエリ（tree seed `20261224` / query seed `20261225`）**: 100 ファイル = テキスト 64（8 README ＋ 56 ノート、うち 24 がテキスト標的）＋ 視覚ターゲット 36（chart / flow / ui / scan 各 9、PNG と 2 頁 PDF の混在）。8 トピック × 2 サブトピックの 16 葉ディレクトリ、ID プレフィックス `p5v11_`。クエリは 76 問 = **視覚層 36 問**（9×4 種）＋ **クリーンテキスト層 24 問**＋ **負例 16 問**。探索設定は `top_k=1`、`max_leaf_checks=12`、`max_expansions=25`、`max_depth=5`、`stop_threshold=0.60` を全条件共通とする（R@1 を主指標とする）。
- **改訂 SPRT（後方互換パラメータ）**: `Pathfinder` へ `sprt_leaf_only: bool = False`（既存互換既定、視覚探索では `True` 明示）と `sprt_min_observations: int = 4` を追加。v1.1 実験の改訂 SPRT は `SPRTMonitor(theta0=0.05, theta1=0.55, alpha=0.01, beta=0.05, mode="beta_density")` と `sprt_leaf_only=True, sprt_min_observations=4` を用いる（v1.0 の正例崩壊原因である 1 観測即 `ACCEPT_H0` を最小観測数 4 と低尾部校正で抑える設計）。
- **比較アーム**:
  1. **Proposed Visual System 1（SPRT なし）**: Modality-First 2 段階＋`gemini-decision-2` 視覚葉（SPRT 不使用）。
  2. **Proposed + 改訂 SPRT**: 上記 SPRT を全 76 問に適用（正例 Recall 維持と負例コール削減の両立案）。
  3. **OCR+Text System 1**: RapidOCR / PDF テキスト抽出＋`gemini-decision-2` テキストのみ。
  4. **Multimodal Embedding RAG（Unified）**: 視覚文書は `gemini-embedding-2` メディア埋め込み、テキスト文書はテキスト埋め込みを単一コサイン空間で比較（v1.0 方式）。
  5. **Embedding Separated（探索的）**: テキスト層はテキスト文書テキスト埋め込み、視覚層は視覚文書のローカル OCR テキスト埋め込みで、クエリテキストと同一モダリティ内のみ比較（混合コサイン空間を避ける）。モダリティギャップ仮説の直接検証用。
- **確認的主検定**:
  - **C1'**: 視覚層 36 問で **Proposed（SPRT なし） vs OCR+Text の R@1**（McNemar 両側）。
  - **C_SPRT'**: 負例 16 問の API コール数で **改訂 SPRT vs Proposed（SPRT なし）** の Wilcoxon 符号順位検定 p 値を Holm 族に採用。支持条件は Holm 後 p<0.05 かつ負例中央値コール減少かつ**非劣性ゲート** `revised_visual_R@1 >= proposed_visual_R@1 - 1/36`（1 問許容）を満たすこと。正例 R@1 の McNemar p と両者ヒット数も併記する。
- **探索的比較**: Proposed vs Embedding（Unified / Separated）、OCR vs Proposed（テキスト層）、SPRT の視覚層劣化、R@3 等。

### 9.5 R4: Exp V4-XV'（`gpt-6-luna-decision` 視覚入力切り分け・最大 6 コール）

- **6 プローブ（各 1 HTTP コール、リトライなし、`allow_cache=False`、順序固定）**:
  1. `P1_text_single`: テキストのみ＋単一 `noul` 質問（接続疎通確認）。
  2. `P2_png512_single`: 512×512 小容量 PNG（< 20 KB）＋正規 `image_url` エンコード＋単一 `noul` 質問（SystemOneHttpClient の `input_tokens >= 1000` アサーション有効）。
  3. `P3_png1024_single`: 1024×1024 PNG（より大きい base64）＋単一 `noul` 質問。
  4. `P4_png512_multi`: 512 PNG＋4 質問バッチ。
  5. `P5_pdf2p_single`: 2 頁 PDF（`file` 形式）＋単一 `noul` 質問。
  6. `P6_pdf2p_multi`: 2 頁 PDF＋4 質問バッチ。
- **記録**: 各プローブの成否・HTTP ステータス・例外型・サニタイズ済みエラー・返却 `input_tokens`（`MediaTokenAssertionError` メッセージ含む）・レイテンシ・モデル/エンドポイント（秘密情報なし）。判定規則: P1 が成功し、かつ画像/PDF プローブのいずれかがエラーなし（`input_tokens >= 1000` を満たす応答）ならその条件を受理条件として記録する。受理条件が見つかった場合のみ、R3 視覚クエリ先頭 8 問で探索的クロスベンダー再計測（成功プローブと同一形式）を行う。いずれの画像/PDF プローブも受理されなければ「OpenCode Go `/v1/systemone` の `gpt-6-luna-decision` は必須アサーション下で視覚入力未対応」と確定記録し、`capabilities.py` の既定能力を実測に合わせて誠実に更新する（`/v1/systemone` の別エンドポイント偽装は行わない）。

### 9.6 R5・成果物・追記

- **R5**: `src/systemone_memory/curate.py` の mypy 4 件（`cmp_to_key` lambda 型推論・`questions` dict 型注釈）を修正し、`src/systemone_memory` の mypy 0 件を達成する。
- **出力**: `experiments/p5_v11_media_generator.py`・`p5_v11_leak_check_results.json`・`exp_p5_v11_revision.py`・`p5_v11_estimate.json`・`p5_v11_r1_filing_results.json`・`p5_v11_r2_boundary2_results.json`・`p5_v11_r3_search_results.json`・`p5_v11_r4_xvendor_results.json`・`p5_v11_stats_summary.json`・`p5_v11_api_usage.json`・`p5_v11_cumulative_audit.json`・`docs/30b_paper5_v11_benchmark_report.md`。
- **追記ログ**: 本 Addendum 2 実行後の是正・限界は §8 追記ログへ追記する（凍結時点では変更なし）。

### 9.7 Addendum 2 実行後の追記（§8 追記ログへ反映済み）

| 日付 | 変更 | 理由 | 確認的主検定への影響 |
| :--- | :--- | :--- | :--- |
| 2026-12-17 | R3 の初回試行（2,980 コール・106 エラー）を中断扱いとし、OpenCode Go 呼び出しへ直列化 0.35 秒＋試行 5 回、画像のみ PDF の空 OCR テキストに中立プレースホルダを使用してキャッシュから再開 | 6 workers での HTTP 429 連発と、視覚 PDF の空テキスト埋め込み HTTP 400 により R3 完了前に中断したため。R1/R2 は行エラー 0 を確認して保持 | R1–R4 の仮説・閾値・検定は不変。再開後の有効実行は全行エラー 0 |
| 2026-12-17 | R3 に `top_k=1`・視覚 36/テキスト 24/負例 16 の 100 ファイル木・改訂 SPRT パラメータ（theta0=0.05, theta1=0.55, alpha=0.01, beta=0.05, leaf_only=True, min_obs=4）を凍結適用 | Addendum 2 §9.4 で実行前に固定した設計の実装確認。文書化漏れを追記 | なし（凍結済み設計どおり） |
| 2026-12-17 | R4 の確定結果を受け `capabilities.py` の `gpt-6-luna-decision` を `text+image`・1024px 下限・PDF 既定なしへ更新（512px は 431/893 tokens で <1000、PDF は HTTP 400、1024px 単一画像は 1199 tokens で受理） | R4 の実測に合わせた誠実な能力宣言の更新。画像未対応ではなく「1024px 単一画像のみ受理」という条件付き対応が確定 | 確認的検定には含まれない診断結果。C1'–C3'/B2' への影響なし |
| 2026-12-17 | 有効実行 API 使用量を「一意キャッシュ応答 + 非キャッシュ Luna 成功コール」から再構成し、初回中断試行と再開試行を累積監査へ両方開示 | 再開時にキャッシュを再利用したため単一セッション集計が有効総量を過小計上するため | 統計検定・一次結果 JSON の数値には影響なし |
