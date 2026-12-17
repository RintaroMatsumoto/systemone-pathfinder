# 22b. Paper 4 Stage 0 探索的パイロットレポート（Multimodal Calibration Pilot）

- 生成日時 (UTC): 2026-12-16T22:12:08.905390+00:00
- 位置づけ: Paper 4 本実験前の探索的パイロット（本実験データとは完全分離）
- データ: seed=20261216 / {'images': 20, 'pdfs': 5, 'audio': 4, 'variants': 20, 'total': 29} / `experiments/data/pilot_p4/`（gitignore）
- 結果 JSON: `experiments/p4_stage0_pilot_results.json`（本レポートは JSON から自動生成）
- API 呼び出し: 70 論理呼び出し / HTTP 試行 70 / 上限 120

## 1. Measurement 1: 解像度 vs 画像トークン曲線 + PDF 直入力

| 解像度 (px) | n | 平均 input tokens | 平均レイテンシ (ms) | 平均正答率 | 画像トークン検証 |
| ---: | ---: | ---: | ---: | ---: | :---: |
| 64 | 4 | 1573.0 | 1340.49 | 69.2% | PASS |
| 256 | 4 | 1573.0 | 1333.22 | 95.0% | PASS |
| 512 | 4 | 1573.0 | 1354.4 | 100.0% | PASS |
| 1024 | 4 | 1573.0 | 1721.89 | 100.0% | PASS |
| 1536 | 4 | 1573.0 | 1437.31 | 100.0% | PASS |

PDF 直入力: n=5 / 平均 input tokens=1932.2 / 平均レイテンシ=1775.34 ms / 平均正答率=100.0% / トークン検証=True

**所見（Measurement 1）**:
- 解像度 64〜1536 px の平均 input tokens は [1573.0] で、**画素サイズを変えてもトークン数は一定**だった。Google Direct のモダリティ内訳（text 509 + image 1064 = 1573.0）から、画像は固定トークンとして課金されている。
- 正答率は解像度に依存し、64px=69.2% / 256px=95.0% / 512px=100.0% / 1024px=100.0% / 1536px=100.0%。512px 以上で安定しており、解像度は『トークン削減ノブ』ではなく『認識精度ノブ』である。
- PDF 直入力の内訳（input tokens）: jp_estimate_normal_v2(2p): 1703, jp_estimate_mismatch_v2(2p): 1703, jp_regulation_old_v1(3p): 2276, en_design_change_v2(4p): 2849, jp_confidential_contract(1p): 1130。ページ数にほぼ比例（約 573 トークン/ページ）し、全 5 件で正答率 100%。

## 2. Measurement 2: 共有メディア M 問一括バッチ効率（M* ブレイクイーブン）

| M | Decision 2 tokens / latency / cost / acc | Vertex 3.5-flash-lite tokens / latency / cost / acc | Vertex 3.8-flash tokens / latency / cost / acc |
| ---: | :--- | :--- | :--- |
| 1 | 1160+0 tok / 1299.94 ms / $0.000116 / 100.0% | 1138+11 tok / 1485.97 ms / $0.000118 / 100.0% | 1138+111 tok / 2159.94 ms / $0.001270 / 100.0% |
| 10 | 1598+0 tok / 3684.57 ms / $0.000160 / 100.0% | 1315+92 tok / 1359.65 ms / $0.000168 / 100.0% | 1315+520 tok / 13616.8 ms / $0.002936 / 100.0% |
| 30 | 2555+0 tok / 634.06 ms / $0.000255 / 100.0% | 1690+272 tok / 1433.18 ms / $0.000278 / 96.7% | 1690+272 tok / 3747.54 ms / $0.002288 / 100.0% |
| 50 | 3529+0 tok / 2441.35 ms / $0.000353 / 100.0% | 2082+452 tok / 2177.43 ms / $0.000389 / 94.0% | 2082+452 tok / 4003.64 ms / $0.003256 / 100.0% |

観測ブレイクイーブン M*: {"vs_gemini-3.5-flash-lite": 1, "vs_gemini-3.8-flash": 1}

**所見（Measurement 2）**:
- Decision 2 は M=1/10/30/50 すべてで正答率 100%。input tokens は 1160 → 3529 と質問数に応じて増えるが、出力トークンは常に 0。
- M=50 の 1 回あたりコストは Decision 2=$0.000353 / 3.5-flash-lite=$0.000389 / 3.8-flash=$0.003256。仮定単価の下では Decision 2 が全 M で最安（観測 M* ≤ 1）だが、3.5-flash-lite との差は小さく（約 2〜9%）、3.8-flash とは約 9〜11 倍の差。
- 正答率は 3.5-flash-lite が M=30/50 で 96.7% / 94.0% へ低下した一方、Decision 2 と 3.8-flash は 100% を維持。
- レイテンシは単発計測でばらつきが大きい（例: M=10 で Decision 2=3684.57 ms vs 3.5-flash-lite=1359.65 ms、M=30 では Decision 2 が約 0.63 秒）。本実験では反復計測が必要。

## 3. Measurement 3: 視覚・PDF・音声の校正（ECE / Brier）と認識限界

- 画像 20 件: overall accuracy=100.0%, noul ECE=0.005745, Brier=7.2e-05, choice accuracy=100.0%, choice multiclass Brier=0.005573
- カテゴリ別:
  - confidential_ood: acc=100.0%, n=20
  - defect: acc=100.0%, n=36
  - normal: acc=100.0%, n=36
  - old_version: acc=100.0%, n=12
  - small_detail: acc=100.0%, n=10
- 質問別:
  - amount_consistent: acc=100.0% (n=18, ECE=0.006881, Brier=0.000153)
  - document_type: acc=100.0% (n=20)
  - has_approval_stamp: acc=100.0% (n=16, ECE=0.007511, Brier=0.000105)
  - is_confidential: acc=100.0% (n=20, ECE=0.00244, Brier=6e-06)
  - is_old_version: acc=100.0% (n=20, ECE=0.00378, Brier=1.6e-05)
  - is_review_document: acc=100.0% (n=20, ECE=0.008582, Brier=9.4e-05)
- small_detail 誤答数: 0
- amount_consistent の不一致見逃し: 0 件
- PDF 5 件: overall accuracy=100.0%, noul ECE=0.005076, Brier=5.6e-05, choice acc=100.0%
- 音声 4 件: overall accuracy=100.0%, noul ECE=0.046323, Brier=0.006014
- テキスト抽出→テキスト Decision（10 件・合成テキスト層）: acc=94.6%, vision 同一 10 件 acc=100.0%
  - 平均 input tokens: text=652.1 vs vision=1573.0（vision は画像トークン込みで約 2.4 倍）

**所見（Measurement 3）**:
- 合成クリーン文書では画像・PDF・音声とも正答率 100%、ECE/Brier も低い。ただし本パイロットは小標本かつ正例が少ない（例: is_confidential は 20 件中 2 件が正例、old_version は 2 件）ため、ECE/Brier の信頼区間は広く、実スキャン・回転・低画質・日本語小文字・動画では別途検証が必要。
- small_detail カテゴリ（小フォント・1 桁違い）は 1024px 基礎画像で全問正答だったが、解像度曲線では 64px で 69.2% まで低下しており、細部は解像度依存であることを確認した。
- テキスト抽出（合成テキスト層）は vision より少ないトークンで 94.6% を達成したが、vision は同一 10 件で 100%。実 OCR の誤り・レイアウト欠落は別途の交絡になるため、本比較は参考値として扱う。

## 4. Measurement 4: ペイロード形式確定（OpenCode Go / Google Direct）

| 経路 | メディア | 形式 | input tokens | モダリティ内訳 | 検証 | 正答率 |
| :--- | :--- | :--- | ---: | :--- | :---: | ---: |
| OpenCode Go | image | `state=[text, {type:'image_url', image_url:{url:'data:image/png;base64,...'}}]` | 1573 | - | PASS | 100.0% |
| OpenCode Go | pdf | `state=[text, {type:'file', file:{file_data:'data:application/pdf;base64,...', filename:'...'}}]` | 1703 | - | PASS | 100.0% |
| OpenCode Go | audio | `state=[text, {type:'input_audio', input_audio:{data:'<base64>', format:'wav'}}]` | 374 | - | PASS | 100.0% |
| Google Direct | image | `input=[{type:'text',...},{type:'image', data:'<base64>', mime_type:'image/png'}]` | 1573 | {'text': 509, 'image': 1064} | PASS | 100.0% |
| Google Direct | pdf | `input=[{type:'text',...},{type:'document', data:'<base64>', mime_type:'application/pdf'}]` | 1700 | {'text': 620, 'image': 1080} | PASS | 100.0% |
| Google Direct | audio | `input=[{type:'text',...},{type:'audio', data:'<base64>', mime_type:'audio/wav'}]` | 374 | {'text': 231, 'audio': 143} | PASS | 100.0% |

**所見（Measurement 4）**:
- 確定スキーマ: OpenCode Go は `state` に OpenAI 互換 chat-style parts（`image_url` / `file` / `input_audio`）を直接並べる。Google Direct は `input` にフラットな content blocks（`image` / `document` / `audio`）を並べる。
- 同一プローブでの合計 input tokens はほぼ一致（image: Go 1573 / Direct 1573、PDF: Go 1703 / Direct 1700、audio: Go 374 / Direct 374）。Go の音声はモダリティ内訳を返さないため、Direct の内訳（text 231 + audio 143 = 374）との一致で有効性を確認した。
- クライアント実装では画像・PDF 呼び出しのたびに `input_tokens >= 1000` のアサーションを入れ、スキーマ退行を検知する。

## 5. Go / Pivot 判定と Stage 1 への反映

- 判定: **Go（条件付き：合成パイロットでは高正答率・低コスト。ただし下記の Stage 1 修正を前提）**
- 画像 overall accuracy=100.0% / PDF overall accuracy=100.0% / 音声 overall accuracy=100.0%
- Stage 1 仕様への反映事項:
  1. **Progressive Resolution 命題の再定義**: 画素縮小（64〜1536px）では input tokens が 1573 で固定され、トークン削減は起こらなかった。解像度は精度の閾値（512px 以上で安定）として扱い、トークン削減仮説（α_px）は撤回または API の `resolution` パラメータ検証へ差し替える。
  2. **M* ブレイクイーブン**: 仮定単価では Decision 2 が全 M で最安（M* ≤ 1）だが、3.5-flash-lite とのコスト差は小さく、レイテンシは単発では優劣が安定しない。本実験では反復計測と分布（中央値・外れ値）で評価する。
  3. **コスト・トークン見積もり**: 画像は固定約 1,064 画像トークン + テキスト、PDF は約 573 トークン/ページ、音声は約 4〜5 秒で約 143 音声トークン（Direct 内訳）を基礎式とする。
  4. **マルチモーダル実装仕様**: `SystemOneHttpClient` は Go の `state` 配列（`image_url`/`file`/`input_audio`）、`GeminiDecisionClient` は Direct の `input` 配列（`image`/`document`/`audio`）を後方互換で扱う。
  5. **校正評価の注意**: クリーン合成データの ECE/Brier は楽観的。Stage 3 本実験ではノイズ・スキャン歪み・低解像度・クラス不均衡を含むデータで再測定し、Conformal のキャリブレーション集合を別途確保する。
  6. **限界**: パイロットは合成メディア小標本（画像 20・PDF 5・音声 4）。動画は未検証。テキスト抽出比較は manifest の合成テキスト層（OCR 相当）であり実 OCR ではない。Google Direct は形式確認用の 3 プローブのみ。価格は概算前提。Vertex 3.8 の思考トークンは出力トークンとして計上。

## 6. API 呼び出し・トークン集計

- logical calls=70, http_attempts=70, input_tokens=99318, output_tokens=2182, estimated_cost_usd=0.01939, total_latency_ms=145627.6
