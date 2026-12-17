# Paper 5 v1.1 改訂ベンチマーク報告（R1–R4・独立 dev 較正・純粋 1 桁刺激・改訂 SPRT・Luna 切り分け）

**生成日時 (UTC)**: 2026-12-17T08:14:21.421831+00:00  
**ベースライン**: Paper 5 v1.0（Version DOI `10.5281/zenodo.25317403` / Concept DOI `10.5281/zenodo.25317402`）— v1.0 一次 JSON は不変（hash check: `True`）  
**事前登録**: `docs/29_paper5_eval_prereg.md` §9 Addendum 2（凍結）  
**一次情報**: `experiments/p5_v11_r{1,2,3,4}_*.json` / `p5_v11_stats_summary.json` / `p5_v11_api_usage.json` / `p5_v11_cumulative_audit.json`

## 1. 概要・リーク検査・v1.0 保持

- v1.1 生成メディア 100 ファイル木＋R1 dev 30＋R1 expanded 60＋R2 40＋R4 2 を、Paper 4 全メディア・Paper 5 Stage 0・Paper 5 v1.0 全メディアと SHA-256 交差検査: 交差 0（`p5_v11_leak_check_results.json`）。
- R1 dev（seed 20261221）30 件と expanded test（seed 20261222）60 件の SHA-256 交差 0。
- v1.0 4 一次 JSON の SHA-256 不変: `True`。

## 2. R1: Exp V3-cal（独立 dev 較正 → 未見テスト）

- dev 30 件の凍結閾値: **tau_accept=0.95, tau_reject=0.05**（dev ID 正解 20/20 = 100.0%、dev OOD 誤配置 0/10、grid 135 点から規則 max dev_id_correct -> larger tau_accept -> smaller tau_reject で選択）。

### v1.0 同一テスト 45 件（レプリケーション）

| 条件 | 正しい処理率 [95% CI] | ID 正答率 | ID 割当率 | OOD 誤配置率 [95% CI] |
| :--- | :--- | :--- | :--- | :--- |
| v1.1 較正 Visual | 100.0% [92.1%, 100.0%] | 100.0% | 100.0% | 0.0% [0.0%, 21.8%] |
| Embedding NN (closed-set) | 66.7% [51.0%, 80.0%] | 100.0% | 100.0% | 100.0% [78.2%, 100.0%] |
| OCR + Text DecisionFiler | 100.0% [92.1%, 100.0%] | 100.0% | 100.0% | 0.0% [0.0%, 21.8%] |
| v1.0 未較正 Visual（凍結結果） | 48.9% [33.7%, 64.2%] | 23.3% | 23.3% | 0.0% [0.0%, 21.8%] |

### 新規 expanded test 60 件（ID 40 / OOD 20・未見）

| 条件 | 正しい処理率 [95% CI] | ID 正答率 | ID 割当率 | OOD 誤配置率 [95% CI] | 要確認 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| v1.1 較正 Visual | 100.0% [94.0%, 100.0%] | 100.0% | 100.0% | 0.0% [0.0%, 16.8%] | 0 |
| Embedding NN (closed-set) | 66.7% [53.3%, 78.3%] | 100.0% | 100.0% | 100.0% [83.2%, 100.0%] | 0 |
| OCR + Text DecisionFiler | 100.0% [94.0%, 100.0%] | 100.0% | 100.0% | 0.0% [0.0%, 16.8%] | 0 |
| v1.0 未較正プロトコル Visual | 50.0% [36.8%, 63.2%] | 25.0% | 25.0% | 0.0% [0.0%, 16.8%] | 0 |

- **C3'（確認的主検定: v1.1 較正 Visual vs Embedding NN 正しい処理率、expanded 60）**: 60/60 vs 40/60、McNemar b=20, c=0, p=1.9×10^-6（Holm 補正後 7.6×10^-6）。判定: `True`。
- 探索的（expanded 60）: 較正 vs 未較正プロトコル correct handling p=1.9×10^-9、ID correct p=1.9×10^-9、較正 vs OCR p=1.0000。
- 探索的（v1.0 45 再現）: 較正 vs 未較正 ID correct p=2.4×10^-7、correct handling p=2.4×10^-7。
- 埋め込み監査: `multimodal`。

## 3. R2: Exp V4-B2'（OLD/NEW 語リーク 0・純粋 1 桁視覚差分 20 ペア）

- 刺激リーク自動検査: 違反 **0 件**（passed=True）。
- 対称なし正答率 100.0% [83.2%, 100.0%]、対称あり正答率 **100.0%** [83.2%, 100.0%]、方向一貫率 100.0%、平均確信度 0.995。
- 片側正確二項検定（H0 p>=0.60 vs H1 p<0.60）p=1.0000（Holm 後 1.0000）。破綻境界確認: `False`（条件 met=False）。

## 4. R3: Exp V1-ext（n=76・視覚 36・改訂 SPRT・分離インデックス）

| 条件 | 視覚層 R@1 [95% CI] | テキスト層 R@1 | 負例棄却率 | 視覚平均コール | 負例平均コール | SPRT 停止数 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Proposed (SPRT なし) | 83.3% [67.2%, 93.6%] | 66.7% | 100.0% | 9.64 | 22.88 | 0 |
| Proposed + 改訂 SPRT | 83.3% [67.2%, 93.6%] | 58.3% | 100.0% | 5.83 | 10.75 | 22 |
| OCR + Text | 41.7% [25.5%, 59.2%] | 75.0% | 100.0% | 15.72 | 23.06 | 0 |
| Embedding RAG Unified | 0.0% [0.0%, 9.7%] | 100.0% | 0.0% | 1.0 | 1.0 | 0 |
| Embedding Separated (OCR-text index) | 2.8% [0.1%, 14.5%] | 100.0% | 0.0% | 1.0 | 1.0 | 0 |

- **C1'（確認的主検定: Proposed vs OCR+Text 視覚層 R@1、n=36）**: 30/36 vs 15/36、McNemar b=16, c=1, p=0.0003（Holm 後 0.0008）。判定: `True`。
- **C_SPRT'（確認的主検定: 改訂 SPRT vs Proposed）**: 負例平均コール 10.75 vs 22.88（中央値 11.0 vs 21.5）、Wilcoxon p=0.0005（Holm 後 0.0009）。視覚層 R@1 83.3%（改訂）vs 83.3%（Proposed・30/36 vs 30/36）、非劣性ゲート（1 問許容）: `True`。判定: `True`。
- 探索的: Proposed vs Embedding Unified（視覚）p=1.9×10^-9、Proposed vs Embedding Separated（視覚）p=3.7×10^-9、OCR vs Proposed（テキスト層）p=0.5000。

## 5. R4: Exp V4-XV'（gpt-6-luna-decision 切り分け診断・6 コール）

| Probe | 内容 | 結果 | HTTP | input_tokens 観測 | エラー型 | 遅延 ms |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| P1_text_single | text only + single noul | accepted | 200 | 174 | - | 377.75 |
| P2_png512_single | 512px small PNG + single noul | error | None | 431 | MediaTokenAssertionError | 472.56 |
| P3_png1024_single | 1024px PNG + single noul | accepted | 200 | 1199 | - | 937.71 |
| P4_png512_multi | 512px small PNG + 4-question batch | error | None | 893 | MediaTokenAssertionError | 772.61 |
| P5_pdf2p_single | 2-page PDF + single noul | error | 400 | None | RuntimeError | 1273.42 |
| P6_pdf2p_multi | 2-page PDF + 4-question batch | error | 400 | None | RuntimeError | 1770.85 |

- 確定判定: **`luna_visual_accepted_under_at_least_one_condition`**（P1 text-only ok=True、受理メディア条件=['P3_png1024_single']）。
- 受理条件ありのため 8 問探索的クロスベンダー実行: R@1 0.0% [0.0%, 36.9%]（errors 8）。

## 6. 確認的主検定の Holm 補正サマリ（C1' / C3' / C_SPRT' / B2'）

| 検定 | raw p | Holm 補正後 p | 有意 (0.05) |
| :--- | :--- | :--- | :--- |
| C3p_calibrated_vs_embedding_expanded | 1.9×10^-6 | 7.6×10^-6 | yes |
| C1p_proposed_vs_ocr_visual_r_at_1 | 0.0003 | 0.0008 | yes |
| C_SPRTp_negative_calls_wilcoxon | 0.0005 | 0.0009 | yes |
| B2p_accuracy_less_than_060 | 1.0000 | 1.0000 | no |

- 判定サマリ: C1' supported=`True` / C3' supported=`True` / C_SPRT' supported=`True` / B2' boundary confirmed=`False`。

## 7. API 使用量・実行監査

- 総 API コール 2962（キャッシュヒット 3220）、入力 1,281,583 / 出力 0 トークン、list-price 概算 $0.1237（OpenCode Go は Go Plus 枠 $0、埋め込みは単価未確定で 0 計上）。
- エラー・再試行イベント: 12 件（全件を `p5_v11_cumulative_audit.json` に開示）。
  - `opencode-go` / `gpt-6-luna-decision` / `r4_luna_probe`: MediaTokenAssertionError: Media token assertion failed: input_tokens=431 < 1000 (kinds=['text', 'image'])
  - `opencode-go` / `gpt-6-luna-decision` / `r4_luna_probe`: MediaTokenAssertionError: Media token assertion failed: input_tokens=893 < 1000 (kinds=['text', 'image'])
  - `opencode-go` / `gpt-6-luna-decision` / `r4_luna_probe`: RuntimeError: SystemOne API request failed (https://opencode.ai/inference/go/systemone/v1/systemone): HTTP Error 400: Bad Request
  - `opencode-go` / `gpt-6-luna-decision` / `r4_luna_probe`: RuntimeError: SystemOne API request failed (https://opencode.ai/inference/go/systemone/v1/systemone): HTTP Error 400: Bad Request
  - `opencode-go` / `gpt-6-luna-decision` / `r4_contingent_xvendor`: MediaTokenAssertionError: Media token assertion failed: input_tokens=717 < 1000 (kinds=['text', 'image'])
  - `opencode-go` / `gpt-6-luna-decision` / `r4_contingent_xvendor`: MediaTokenAssertionError: Media token assertion failed: input_tokens=721 < 1000 (kinds=['text', 'image'])
  - `opencode-go` / `gpt-6-luna-decision` / `r4_contingent_xvendor`: RuntimeError: SystemOne API request failed (https://opencode.ai/inference/go/systemone/v1/systemone): HTTP Error 400: Bad Request
  - `opencode-go` / `gpt-6-luna-decision` / `r4_contingent_xvendor`: RuntimeError: SystemOne API request failed (https://opencode.ai/inference/go/systemone/v1/systemone): HTTP Error 400: Bad Request
  - `opencode-go` / `gpt-6-luna-decision` / `r4_contingent_xvendor`: MediaTokenAssertionError: Media token assertion failed: input_tokens=717 < 1000 (kinds=['text', 'image'])
  - `opencode-go` / `gpt-6-luna-decision` / `r4_contingent_xvendor`: RuntimeError: SystemOne API request failed (https://opencode.ai/inference/go/systemone/v1/systemone): HTTP Error 400: Bad Request
  - `opencode-go` / `gpt-6-luna-decision` / `r4_contingent_xvendor`: RuntimeError: SystemOne API request failed (https://opencode.ai/inference/go/systemone/v1/systemone): HTTP Error 400: Bad Request
  - `opencode-go` / `gpt-6-luna-decision` / `r4_contingent_xvendor`: MediaTokenAssertionError: Media token assertion failed: input_tokens=721 < 1000 (kinds=['text', 'image'])
- モデル別: {"gemini-decision-2": {"calls": 2652, "input_tokens": 1237315, "output_tokens": 0, "estimated_cost_usd": 0.123731}, "gemini-embedding-2": {"calls": 284, "input_tokens": 35904, "output_tokens": 0, "estimated_cost_usd": 0.0}, "gpt-6-luna-decision": {"calls": 26, "input_tokens": 8364, "output_tokens": 0, "estimated_cost_usd": 0.0}}
- **失敗試行の全開示**: 初回 R3 試行は 2,980 コール・106 エラー（OpenCode Go の HTTP 429 連発と、画像のみ 2 頁 PDF の空テキスト埋め込み HTTP 400）で中断し、R1/R2 は行エラー 0 を確認後に保持、R3 はキャッシュから再開した。再開側の最終セッションは 100 コール・12 エラー（Luna の 431/893 tokens < 1000 アサーション 4 件、HTTP 400 4 件、混在メディア 8 問アームのアサーション/400 4 件）。有効実行の再構成値は 2,962 成功コール・$0.1237。両試行の全エラーは `experiments/p5_v11_cumulative_audit.json` に記録。
- 使用モデルは許可リストのみ（Pro 等禁止）。v1.0 一次 JSON は不変。

## 8. v1.0 → v1.1 差分比較（主要指標）

| 項目 | v1.0 | v1.1 |
| :--- | :--- | :--- |
| V1 視覚層 R@1 (Proposed) | 91.7%（11/12, n=12, C1 非有意） | 83.3%（30/36, C1' p=0.0003） |
| V1 SPRT 視覚層 R@1 | 8.3%（91.7%→8.3% 崩壊） | 83.3%（改訂 SPRT） |
| V3 視覚 ID 正答率 | 23.3%（過剰棄却） | 100.0%（calibrated expanded 60） |
| V3 視覚 OOD 誤配置率 | 0.0% | 0.0% |
| V4 B2 対称正答率 | 100%（OLD/NEW 語リークあり） | 100.0%（語彙リーク 0） |
| V4 XV Luna | 8/8 API エラー・原因未特定 | `luna_visual_accepted_under_at_least_one_condition`（6 プローブで切り分け） |

## 9. 誠実な注記・負け結果・破綻境界

1. **v1.0 の全結果は保持**: v1.0 一次 JSON 4 件はバイト不変（`True`）。v1.1 の結果は独立ファイルのみで、確認的検定は Holm 族 C1'/C3'/C_SPRT'/B2' の 4 本。支持的だった検定は C1'=True / C3'=True / C_SPRT'=True / B2'=False。非有意・負けはそのまま記載する。
2. **R1 較正の内訳**: dev ID 正解 20/20 の閾値を凍結適用。expanded 60 の v1.1 較正 Visual は ID 正答 100.0%、OOD 誤配置 0.0%。OCR+Text が上回る場合や Embedding に負ける場合は、その結果をそのまま報告し優位を主張しない。
3. **R2 は語彙リークを排除した純粋刺激**: OLD/NEW/版番号/revised/updated/旧/新 の描画テキスト・メタデータ・ファイル名は自動検査で 0 件。それでも対称正答率が 0.60 以上なら、微小 1 桁差分は『破綻境界として未確認』と正直に記録する（境界確認=False）。
4. **R3 改訂 SPRT は正例 Recall と負例削減の両立を検証**: 改訂 SPRT の視覚層 R@1 は 83.3%（Proposed 83.3%）、非劣性ゲート（1 問許容）=True、負例平均コール 10.75 vs 22.88（Wilcoxon p=0.000474、Holm 0.000948）。ただし探索的テキスト層は 16/24→14/24 に低下しており、葉限定 SPRT はモダリティ別調整が未完了である。
5. **R3 Embedding のモダリティギャップ検証**: Unified（視覚は画像埋め込み）視覚 R@1 0.0%、Separated（視覚は OCR テキスト埋め込み）視覚 R@1 2.8%（1/36）。Separated でもほぼ改善しないことから、単純な混合空間だけが原因ではなく、クエリと視覚文書テキスト（OCR 品質・語彙差）を含む複合要因が大きいと解釈する。なおテキスト文書の R@1 は両アームとも 24/24 だった。
6. **R4 Luna は 6 コールで切り分け**: 確定判定 `luna_visual_accepted_under_at_least_one_condition`。P1 text-only ok=True、P3 1024px 単一画像のみ受理（input_tokens=1199）。P2 512px 小画像は 431 tokens、P4 512px 複数質問は 893 tokens で 1,000 アサーション未満、P5/P6 の 2 頁 PDF は HTTP 400。受理条件で実行した 8 問探索アームは 8/8 エラー（混在メディアの 512px/PDF 葉で停止）だった。`capabilities.py` は `gpt-6-luna-decision` を既定 `text+image`・長辺 1024px 下限・PDF 既定なしへ更新し、DECIDER_MODALITIES で上書き可能とした。
7. **すべての合成データ・API 監査**: 実在の組織/個人データは不使用。失敗・再試行・レート制限・診断プローブは累積監査 JSON に全開示。OpenCode Go は Go Plus 枠 $0、埋め込み単価は未確定で 0 計上。

## 10. 再現手順

```powershell
py experiments/p5_v11_media_generator.py
py experiments/exp_p5_v11_revision.py --dry-run
# ユーザー承認後にのみ:
py experiments/exp_p5_v11_revision.py --execute --max-api-calls 6000 --workers 6
```
