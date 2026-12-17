# Paper 5 Stage 0 パイロット報告（設計定数確定・API 追加課金 $0）

**作成日**: 2026-12-17  
**位置づけ**: Paper 5 の Stage 0 は Paper 4 Stage 0 の実測定数（画像 1,064 トークン固定・512 px 下限・PDF 約 573 tok/頁）を継承し、本セッションでは独立した追加 API パイロットを実行せず、設計定数の凍結と Stage 0 フィクスチャ（`experiments/data/pilot_p5/`）の生成のみを行った。

## 1. 継承した確定定数

| 項目 | 実測・採用値 | 出典 |
| :--- | :--- | :--- |
| 画像入力トークン | 64〜1,536 px で 1,064 固定（+ テキストプロンプト） | Paper 4 Stage 0（`docs/22b_multimodal_pilot_report.md`） |
| 解像度下限 | 長辺 **512 px**（64 px は 69.2%、512 px 以上は 100%） | 同上 |
| PDF 直入力 | $557 + 573p$ トークン（$p$ 頁） | 同上 |
| `gemini-decision-2` | 出力 0 トークン、画像・PDF 添付時 `input_tokens >= 1000` | 同上 |
| 512 px 未満の扱い | v0.6.0 製品では除外・`skipped_low_resolution` 報告（境界実験のみ送信） | `docs/28` |
| 埋め込みコスト | `gemini-embedding-2` 単価未確定のため 0 計上・「未取得」明記 | Paper 4 Stage 3 監査 |

## 2. Stage 0 フィクスチャ

- `experiments/data/pilot_p5/` に固定シード `20261215` で合成した小規模視覚フィクスチャ（視覚改訂ペア 8 組・OOD 見本 4 件）を配置。
- フィクスチャは Stage 3 本実験コーパスとの **SHA-256 交差 0** を `experiments/p5_leak_check_results.json` で自動検査する。
- 本フィクスチャは API 検証済みの実測パイロットではなく、分離検査用のローカル固定データであることをベンチマーク報告 §9 にも明記する。

## 3. Stage 1–2 への申し送り

1. 仕様書 `docs/28` と事前登録 `docs/29` を実 API 実行前に凍結。
2. v0.6.0 コア（Modality-First 探索・視覚 Open-Set 仕訳・視覚 Pre-RAG・`include_media`・doctor）を外部依存ゼロで実装。
3. Exp V0 合成証明（API $0）で Prop 1–4 と 3 破綻境界を検証してから Stage 3 へ進む。

## 4. Go/No-Go

- **Go**: Paper 4 実測定数は Paper 5 の設計前提として十分であり、追加パイロット課金なしで本実験設計（150 ファイル木・64 文書 Pre-RAG・45 件仕訳・境界 3 種）を凍結可能。
- 限界: 独立パイロットによる視覚改訂ペア感度・視覚埋め込み類似度分布の実測は本セッションでは未実施。Stage 3 Exp V4 Boundary 2 と V1 埋め込みアームで実測し、Stage 0 未実施のギャップは報告書 §9 に開示する。
