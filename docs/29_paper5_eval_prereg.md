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
