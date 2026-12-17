# Paper 5 ベンチマーク報告: Vectorless Visual Document Search, Open-Set Visual Filing, and Multimodal Pre-RAG Curation

**生成日時 (UTC)**: 2026-12-17T05:54:46.021257+00:00  
**事前登録**: `docs/29_paper5_eval_prereg.md` Rev.1（凍結）  
**一次情報**: `experiments/p5_v{1,2,3,4}_*.json` / `experiments/p5_stage3_stats_summary.json` / `experiments/p5_stage3_api_usage.json` / `experiments/p5_stage3_latency_results.json`

## 1. 実験概要・データセット・漏洩検査

- 生成器: `experiments/p5_main_media_generator.py`（固定シード `20261220` 系、すべて合成データ、実在組織・個人情報なし）
- V1: 150 ファイル（視覚 60 / テキスト 90）・32 クエリ（視覚 12 / テキスト 12 / 負例 8）
- V2: 64 視覚文書（コア 40 + 完全重複 8 + ノイズ 8 + 機密 8）・16 QA
- V3: 既存フォルダ 4 カテゴリ（見本 12）・インボックス 45（ID 30 / OOD 15）
- V4: 境界 3 種（12 ケース × 対照/劣化、10 ペア対称、20 ブローブ）＋クロスベンダー 8 問＋反復レイテンシ 5×4
- SHA-256 リーク検査: `experiments/p5_leak_check_results.json`（Paper 4 全メディア・Paper 5 Stage 0 フィクスチャとの交差 **0**、`passed=true`）

## 2. Exp V1: Vectorless 視覚文書木探索

| 条件 | 視覚層 R@1 [95% CI] | 視覚層 R@3 | テキスト層 R@1 | 負例棄却率 | 平均 API コール | 平均入力トークン |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Proposed Visual System 1 | 91.7% [61.5%, 99.8%] | 91.7% | 58.3% | 100.0% | 28.92 | 14933.2 |
| OCR + Text System 1 | 58.3% [27.7%, 84.8%] | 58.3% | 66.7% | 100.0% | 28.5 | 6859.2 |
| Multimodal Embedding RAG | 0.0% [0.0%, 26.5%] | 0.0% | 100.0% | 0.0% | 1.0 | 0.0 |
| VLM Direct (gemini-3.8-flash) | 50.0% [21.1%, 78.9%] | 50.0% | 50.0% | 100.0% | 1.0 | 8582.2 |
| VLM Direct cheap (3.5-flash-lite, visual) | 91.7% [61.5%, 99.8%] | 91.7% | n/a | n/a | 1.0 | 8582.2 |
| Proposed + SPRT (ablation subset) | 8.3% [0.2%, 38.5%] | 8.3% | n/a | 100.0% | 6.58 | 3179.6 |

- **C1（確認的主検定: Proposed vs OCR+Text 視覚層 R@1）**: Proposed 11/12 vs OCR 7/12, McNemar b=4, c=0, p=0.1250（Holm 補正後 0.5000）。
- 探索的: Proposed vs Embedding RAG（回答可能層）p=0.2101、Proposed vs VLM Direct p=0.0703、OCR vs VLM Direct p=0.3750。
- SPRT コスト ablation: 負例平均コール数 6（SPRT あり）vs 23（なし）、Wilcoxon p=0.0143、SPRT 早期停止 19 件。**同時に視覚層 R@1 は 0.0833（SPRT あり）へ低下**（SPRT なし 0.9167、McNemar p=0.0020）し、正例 Recall を犠牲にした破綻として開示する。
- 埋め込み監査: `multimodal`（gemini-embedding-2 media embedding used for visual docs.）。
- $Q^*_{\text{vis}}$: 実測 index tokens=24187、視覚クエリ平均 14933.2 tokens。list-price 感度（埋め込み $0.05/M 仮定）で $Q^*_{\text{vis}}=1$、Go Plus 枠 $0 では inf (decision model $0 plan; any positive embedding query cost makes vectorless strictly cheaper)。

## 3. Exp V2: Visual Pre-RAG ＋ End-to-End VLM QA

| 条件 | QA 正答率 [95% CI] | 旧版ヒット率 [95% CI] | DB 件数 | キュレーション API コール |
| :--- | :--- | :--- | :--- | :--- |
| Naive RAG（未浄化） | 93.8% [69.8%, 99.8%] | 100.0% [79.4%, 100.0%] | 64 | 0 |
| OCR-Cleaned RAG | 6.2% [0.2%, 30.2%] | 0.0% [0.0%, 20.6%] | 1 | 13 |
| Proposed Visual Pre-RAG | 100.0% [79.4%, 100.0%] | 0.0% [0.0%, 20.6%] | 10 | 56 |

- **C2（確認的主検定: Visual Pre-RAG vs Naive RAG QA 正答）**: 16/16 vs 15/16、McNemar b=1, c=0, p=1.0000（Holm 補正後 1.0000）。差は 1 問のみの discordant であり統計的優位は主張しない。
- Visual Pre-RAG 状態内訳: {'exclude_exact_duplicate': 8, 'exclude_noise': 46, 'keep_latest': 10}、教師なし視覚クラスタ数 14（サイズ上位 [8, 5, 5, 5, 5, 5, 5, 5, 5, 4]）。
- OCR-Cleaned RAG 状態内訳: {'exclude_exact_duplicate': 8, 'exclude_noise': 46, 'archive_stale': 9, 'keep_latest': 1}、DB 件数 1。OCR テキストの bi-gram クラスタが全トピックを 1 クラスタへ併合し、最新版 1 件以外を除外したため QA が大きく劣化した（テキスト専用クラスタリングの破綻として開示）。
- 探索的: OCR-Cleaned vs Visual Pre-RAG p=6.1×10^-5、Naive vs OCR-Cleaned p=0.0001、旧版ヒット率 McNemar p=3.1×10^-5。

## 4. Exp V3: Open-Set 視覚仕訳

| 条件 | 正しい処理率 [95% CI] | ID 正答率 | ID 割当率 | OOD 誤配置率 [95% CI] | 要確認 | 平均コール |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Embedding NN（Closed-Set） | 66.7% [51.0%, 80.0%] | 100.0% | 100.0% | 100.0% [78.2%, 100.0%] | 0 | 0 |
| OCR + Text DecisionFiler | 100.0% [92.1%, 100.0%] | 100.0% | 100.0% | 0.0% [0.0%, 21.8%] | 0 | 6 |
| Proposed Visual DecisionFiler | 48.9% [33.7%, 64.2%] | 23.3% | 23.3% | 0.0% [0.0%, 21.8%] | 0 | 6 |

- **C3（確認的主検定: Proposed Visual vs Embedding NN 正しい処理率）**: 22/45 vs 30/45、McNemar b=23, c=15, p=0.2559（Holm 補正後 0.7676）。視覚 Open-Set 仕訳は OOD 誤配置を 0% に抑えた一方、ID アイテムを過剰に棄却（ID 正答率 23.3%、割当被覆率 23.3%）し、OCR+Text 仕訳（正しい処理率 100.0%）に大きく劣後した。
- 探索的: Visual vs OCR+Text 正しい処理率 p=2.4×10^-7、OOD 誤配置（Embedding vs Visual）p=6.1×10^-5。
- 埋め込み監査: `multimodal`。

## 5. Exp V4: 3 破綻境界・クロスベンダー・反復レイテンシ

### Boundary 1: 低解像度・極小文字・回転
- 対照（512 px 以上正常）正答率 100.0%（1.0、95% CI [0.735352, 1.0]）、劣化版 100.0%（95% CI [0.735352, 1.0]）。
- 劣化版では noul 確率が低下した（対照平均 0.943 → 劣化平均 0.774）が、0.5 閾値の二値正答は不変で、C4 破綻は本設計では未確認。
- **C4（確認的主検定: 対照 vs 劣化）**: McNemar p=1.0000（Holm 補正後 1.0000）。内訳: {"low_res": {"n": 4, "control_hits": 4, "degraded_hits": 4}, "tiny_font": {"n": 4, "control_hits": 4, "degraded_hits": 4}, "rotated": {"n": 4, "control_hits": 4, "degraded_hits": 4}}。

### Boundary 2: 微小 1 桁数値差分改訂（対称評価 10 ペア）
- 対称なし正答率 100.0%、対称あり 100.0%、方向一貫率 100.0%。
- 事前登録 N2 判定（対称あり < 0.6 で破綻）: **破綻境界は未確認**。

### Boundary 3: 厳格プライバシー fail-closed
- クラウド Decider 設定で `strict_privacy` 遮断 20/20、外部送信 0 件、自動処理被覆率 0.0%、fail-closed=True。
- ローカル OCR 可視マーカー検出: 機密 10/10、非機密誤検出 0。

### クロスベンダー（gpt-6-luna-decision）
- 視覚クエリ 8 問すべてで API エラー（8/8）が発生したため、R@1 と一致率は**測定不能**である（表の 0% / 12.5% は成功標本なしの結果であり精度推定として解釈しない）。エラー内訳は HTTP 400 Bad Request および MediaTokenAssertionError（input_tokens 715–719 < 1000）。クロスベンダー視覚対応は確認できず、外部妥当性は未検証として開示する。

### 反復レイテンシプローブ（5 入力 × 4 反復）

| 層 | n | 中央値 ms | Q1 | Q3 | IQR | 外れ値数 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| decision2_opencode_image | 20 | 601.78 | 506.49 | 714.67 | 208.18 | 0 |
| vertex_3_8_flash | 20 | 2265.26 | 1914.47 | 2581.96 | 667.49 | 2 |
| gemini_embedding_2 | 20 | 866.0 | 788.93 | 937.03 | 148.1 | 2 |

- プローブエラー: 0 件、埋め込みモード `multimodal`。

## 6. 確認的主検定の Holm 補正サマリ

| 検定 | raw p | Holm 補正後 p | 有意 (0.05) |
| :--- | :--- | :--- | :--- |
| C1_proposed_vs_ocr_visual_r_at_1 | 0.1250 | 0.5000 | no |
| C3_visual_vs_embedding_correct_handling | 0.2559 | 0.7676 | no |
| C2_visual_prerag_vs_naive_qa | 1.0000 | 1.0000 | no |
| C4_boundary1_control_vs_degraded | 1.0000 | 1.0000 | no |

## 7. API 使用量・実行監査

- 総 API コール 2405（キャッシュヒット 1916）、入力トークン 1,507,948、出力トークン 12,830、概算 list-price コスト $0.4546（OpenCode Go は Go Plus 枠 $0、埋め込みは単価未確定・未取得）。
- エラー・無効試行カウント: 12（リトライ試行・埋め込みフォールバックを含む全件を `experiments/p5_stage3_cumulative_audit.json` に開示）。
- 開示されたエラー試行サンプル（サニタイズ済み）:
  - `gemini-embedding` / `gemini-embedding-2` / `v2_embed_index`: HTTP 502: <!DOCTYPE html>
<html lang=en>
  <meta charset=utf-8>
  <meta name=viewport content="initial-scale=1, minimum-scale=1, width=device-width">
  <title>Error 502 (Server Error)!!1</title>
  <st
  - `vertex` / `gemini-3.8-flash` / `v2_qa_ocr_cleaned`: HTTP 429: {
  "error": {
    "code": 429,
    "message": "Resource exhausted. Please try again later. Please refer to https://cloud.google.com/vertex-ai/generative-ai/docs/error-code-429 for more deta
  - `vertex` / `gemini-3.8-flash` / `v2_qa_ocr_cleaned`: HTTP 429: {
  "error": {
    "code": 429,
    "message": "Resource exhausted. Please try again later. Please refer to https://cloud.google.com/vertex-ai/generative-ai/docs/error-code-429 for more deta
  - `vertex` / `gemini-3.8-flash` / `v2_qa_ocr_cleaned`: HTTP 429: {
  "error": {
    "code": 429,
    "message": "Resource exhausted. Please try again later. Please refer to https://cloud.google.com/vertex-ai/generative-ai/docs/error-code-429 for more deta
  - `opencode-go` / `gpt-6-luna-decision` / `v4_xvendor_luna`: MediaTokenAssertionError: Media token assertion failed: input_tokens=715 < 1000 (kinds=['text', 'image'])
  - `opencode-go` / `gpt-6-luna-decision` / `v4_xvendor_luna`: MediaTokenAssertionError: Media token assertion failed: input_tokens=715 < 1000 (kinds=['text', 'image'])
  - `opencode-go` / `gpt-6-luna-decision` / `v4_xvendor_luna`: RuntimeError: SystemOne API request failed (https://opencode.ai/inference/go/systemone/v1/systemone): HTTP Error 400: Bad Request
  - `opencode-go` / `gpt-6-luna-decision` / `v4_xvendor_luna`: RuntimeError: SystemOne API request failed (https://opencode.ai/inference/go/systemone/v1/systemone): HTTP Error 400: Bad Request
  - `opencode-go` / `gpt-6-luna-decision` / `v4_xvendor_luna`: MediaTokenAssertionError: Media token assertion failed: input_tokens=719 < 1000 (kinds=['text', 'image'])
  - `opencode-go` / `gpt-6-luna-decision` / `v4_xvendor_luna`: RuntimeError: SystemOne API request failed (https://opencode.ai/inference/go/systemone/v1/systemone): HTTP Error 400: Bad Request
- モデル別: {"gemini-3.5-flash-lite": {"calls": 12, "input_tokens": 102987, "output_tokens": 506, "estimated_cost_usd": 0.010501}, "gemini-3.8-flash": {"calls": 100, "input_tokens": 406180, "output_tokens": 12324, "estimated_cost_usd": 0.35085}, "gemini-decision-2": {"calls": 1937, "input_tokens": 932936, "output_tokens": 0, "estimated_cost_usd": 0.093294}, "gemini-embedding-2": {"calls": 332, "input_tokens": 59391, "output_tokens": 0, "estimated_cost_usd": 0.0}, "gpt-6-luna-decision": {"calls": 24, "input_tokens": 6454, "output_tokens": 0, "estimated_cost_usd": 0.0}}
- 使用許可モデルのみ使用: `gemini-decision-2`, `gpt-6-luna-decision`, `gemini-3.8-flash`, `gemini-3.5-flash-lite`, `gemini-embedding-2`。

## 8. 限界・今後の課題

1. 全データは合成であり、実組織のスキャン歪み・帳票多様性・日本語手書きを代表しない。
2. V1 の VLM Direct は 4 枚のコンタクトシート（16 分割サムネイル）経由であり、小さいグラフの識別では不利になりうる。
3. OCR は RapidOCR CPU 既定モデルであり、日本語・低解像度での認識劣化がある。
4. 埋め込み単価が未確定のためコスト比較は list-price 感度分析であり、実請求額ではない。
5. 視覚改訂の教師なしクラスタリングは画像埋め込みコサイン閾値 0.90 に依存し、トピック混在クラスタが QA を下げる可能性がある（結果に実測を開示）。
6. Boundary 2 の刺激画像には版数フッターに OLD / NEW の明示語が含まれており、純粋な 1 桁差分より易しい課題だった（モデルはフッターを読んで 100% 正解）。微小差分境界の厳密な検証は今後の課題である。
7. SPRT 早期打ち切りは負例コストを下げた一方、視覚正例の Recall を大幅に低下させたため、正例探索にそのまま適用してはならない（パラメータ再較正または負例専用運用が必要）。
8. gpt-6-luna-decision の画像入力は 8/8 エラー（HTTP 400 / MediaTokenAssertionError）で、クロスベンダー視覚対応は測定不能だった。

## 9. 誠実な注記・負け結果・破綻境界

1. **Stage 0 独立パイロット未実施**: 本ワークスペースには Paper 5 独立 Stage 0 の実 API 結果が存在しなかったため、設計定数は Paper 4 Stage 0 実測（1,064 画像トークン固定・512 px 下限・PDF 557+573p）を継承し、Stage 0 は分離検査用フィクスチャ（seed 20261215）のみで構成した。視覚改訂ペア感度・埋め込み類似度分布の独立パイロット実測は行っていない。
2. **N1 クリーンテキスト層の負け条件**: テキスト層 12 クエリで Proposed R@1 58.3%（平均コール 23.0） vs OCR+Text R@1 66.7%（平均コール 22.67）。OCR が上回るか同等の場合、クリーンテキスト層では視覚経路の優位を主張しない。
3. **Multimodal Embedding の監査**: プローブ結果は `対応`。フォールバック時は Embedding RAG が真のマルチモーダル埋め込みではなく、結果の一般化に制約がある。
4. **Exp V1 の勝敗**: C1 p=0.1250（Holm 後 0.5000）。点推定では Proposed 視覚層 R@1 91.7% vs OCR 58.3% だが、n=12 の McNemar では有意水準に達せず、確認的優位は支持されない。VLM Direct は視覚層 50.0%、安価対照 lite は 91.7%、Embedding RAG は視覚層 0.0% / テキスト層 100.0%（媒体埋め込みは対応したが視覚検索は 0%）で、負けを含めそのまま報告する。
5. **SPRT 早期打ち切りの破綻**: SPRT ありでは負例平均コール 6 vs なし 23 に減ったが、視覚層 R@1 が 8.3%（なし 91.7%、p=0.0020）へ崩壊した。正例 Recall を犠牲にする早期打ち切りは本設定では採用不可である。
6. **Exp V2 の勝敗**: C2 p=1.0000（Holm 後 1.0000）、QA 正答率 Naive 93.8% vs Visual Pre-RAG 100.0%、旧版ヒット率 100.0% vs 0.0%（McNemar p=3.1×10^-5）。QA 正答差は 1 問のみで C2 は非有意、旧版ヒット率と DB 削減は改善。OCR-Cleaned RAG はクラスタ併合で DB 1 件・QA 6.2% と破綻した。
7. **Exp V3 の勝敗**: C3 p=0.2559（Holm 後 0.7676）、正しい処理率 Embedding NN 66.7% vs Proposed 48.9%、OOD 誤配置率 100.0% vs 0.0%。可視 DecisionFiler は OOD を全棄却したが ID 正答率 23.3%（割当被覆率 23.3%）へ過剰棄却し、OCR+Text（100.0%）に有意に劣後（探索的 p=2.4×10^-7）。
8. **Boundary 1（低解像度・極小文字・回転）**: 対照 100.0% → 劣化 100.0%（C4 p=1.0000）。noul 確率は対照平均 0.943 から劣化平均 0.774 へ低下したが二値正答は不変で、破綻境界は未確認。製品では 512 px 未満を送信せず除外する。
9. **Boundary 2（微小 1 桁数値差分改訂）**: 対称評価正答率 100.0%（対称なし 100.0%、方向一貫率 100.0%）。事前登録 N2 の破綻判定=False（閾値 0.6 未満）。ただし生成刺激には OLD / NEW の明示語が含まれ課題が易しすぎたため、N2 未確認は微小差分の頑健性を意味しない。
10. **Boundary 3（厳格プライバシー）**: 外部送信 0 件・全件 DEFER（自動処理被覆率 0%）の fail-closed。ローカル OCR は機密マーカーを 10/10 検出、非機密誤検出 0（「Non-confidential」を除外して判定）。これは安全性の確認であると同時に、クラウド Decider 環境では厳格プライバシー案件を自動処理できないという機能境界である。
11. **クロスベンダー失敗**: `gpt-6-luna-decision` は視覚 8 問すべてで API エラー（HTTP 400 Bad Request / MediaTokenAssertionError input_tokens 715–719 < 1000）となり、R@1 と一致率は測定不能だった。0% という表示は成功標本がないことによるものであり、性能値として扱わない。
12. **コストと課金**: OpenCode Go `gemini-decision-2` / `gpt-6-luna-decision` は Go Plus 枠で $0、`gemini-embedding-2` は単価未確定で 0 計上。示した `$0.4546` は Vertex list-price 換算の概算であり実請求額ではない。
13. **実行監査**: 有効実行の記録上エラー・無効試行は 12 件（埋め込み 502 リトライ 1、Vertex 429 リトライ 3、Luna 8 を含む）で全件を監査 JSON に開示。さらに再実行前の失敗試行（事前 probe 後 TypeError 1 コール、1 頁 PDF の MediaTokenAssertionError 305 コール、埋め込み 429 による中断 1,175 コール、ならびに診断 PDF probe 1 コール・クォータ probe 1 コール）を `p5_stage3_cumulative_audit.json` に全開示している。使用モデルは許可リストのみで Pro 等の高価格モデルは不使用。

## 10. 再現手順

```powershell
py experiments/p5_main_media_generator.py
py experiments/exp_p5_stage3_main.py --dry-run
# ユーザー承認後にのみ:
py experiments/exp_p5_stage3_main.py --execute --max-api-calls 6000 --workers 4
py scripts/gen_paper5_numbers.py
```
