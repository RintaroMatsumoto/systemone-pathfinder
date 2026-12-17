# 25. Paper 4 Stage 3 本実験ベンチマークレポート（Exp G1–G4）

- 生成日時 (UTC): 2026-12-17T02:57:39.648022+00:00
- データ: 主データ N=200（cal 100 / test 100）、probes 40、drift 160（seed=20261221）
- 事前登録: `docs/24_paper4_eval_prereg.md` / 仕様: `docs/23_paper4_multimodal_gatekeeper_spec.md`
- 本書は `experiments/p4_g1..g4_*.json`, `experiments/p4_xvendor_luna_results.json`, `experiments/p4_stage3_latency_results.json` から自動生成。

## 1. Exp G1 静的マルチモーダル審査（test N=100）

| 条件 | FAR [95% CI] | Coverage | SADR | Decision Acc | Regret/Defect | Kappa | OOD Defer Rec | ECE | Brier |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| OCR + Text Decision | 4.0% [1.1%, 9.9%] | 88.0% | 80.0% | 92.0% | 0.125 | 0.833333 | 100.0% | 0.202289 | 0.136586 |
| Embedding RAG + VLM | 4.0% [1.1%, 9.9%] | 87.0% | 79.0% | 91.0% | 0.1 | 0.813278 | 100.0% | 0.0636 | 0.083146 |
| VLM Direct (No Gate) | 4.0% [1.1%, 9.9%] | 88.0% | 80.0% | 92.0% | 0.1 | 0.833333 | 100.0% | 0.0591 | 0.074619 |
| Proposed Hybrid (α=0.05) | 4.0% [1.1%, 9.9%] | 83.0% | 77.0% | 89.0% | 0.1 | 0.853556 | 100.0% | 0.071584 | 0.09377 |
| A1: Conformal なし（raw） | 4.0% | 83.0% | 79.0% | 91.0% | 0.1 | 0.894515 | 100.0% | 0.071584 | 0.09377 |
| A2: Naive RAG（クレンジングなし） | 4.0% | 83.0% | 76.0% | 88.0% | 0.1 | 0.833333 | 100.0% | 0.116251 | 0.132134 |

### 事前登録の確認的主検定（Holm 補正は下記 p 値群に適用）

- C1 Proposed vs VLM Direct（SADR, McNemar 両側）: b=1.0, c=4.0, p=0.375
- C2 Proposed vs OCR+Text（decision accuracy, McNemar 両側）: b=1.0, c=4.0, p=0.375
- C3 Curated vs Naive RAG（false approval, McNemar 両側）: b=0.0, c=0.0, p=1.0

### 較正・閾値

- Cond4 Proposed threshold: `{'alpha': 0.05, 'threshold_lambda': 0.9499999999999998, 'n_calibration': 100, 'n_min': 19, 'empirical_calibration_risk': 0.03, 'coverage_calibration': 0.59, 'max_false_approvals': 4, 'valid': True}`
- Cond1 OCR+Text threshold: `{'alpha': 0.05, 'threshold_lambda': 0.7939253607987531, 'n_calibration': 100, 'n_min': 19, 'empirical_calibration_risk': 0.04, 'coverage_calibration': 0.6, 'max_false_approvals': 4, 'valid': True}`

## 2. Exp G2 根拠クレンジングと 3 層プライバシー

- 汚染曝露 π (Naive RAG test 100): `0.97`
- Naive 誤承認率: `0.04` / Curated: `0.04` / 因果差: `0.0`
- C3 McNemar: `{'a_only': 0.0, 'b_only': 0.0, 'n_discordant': 0.0, 'p_value': 1.0}`
- Strict privacy: e2b_available=`False` (`LOCAL_E2B_URL_not_configured`)、機密外部送信 = `0`、probe 送信 = `0`、probe DEFER = `40/40`、probe OCR マーカー検出 = `20`
- Strict privacy test metrics: `{'n': 100, 'false_approvals': 0, 'far': 0.0, 'far_95ci': [0.0, 0.036217], 'conditional_far_given_approve': 0.0, 'autonomous_coverage': 0.0, 'auto_approve_count': 0, 'auto_reject_count': 0, 'defer_count': 100, 'decision_accuracy': 0.12, 'sadr': 0.0, 'regret_per_defect': 0.0, 'kappa': 0.0, 'ood_deferral_recall': 1.0, 'ece_risk_score': 0.6, 'brier_risk_score': 0.6, 'actions_counts': {'APPROVE': 0, 'REJECT': 0, 'DEFER': 100}}`
- Diagnostic local-rules-only test FAR/Coverage: `{'n': 100, 'false_approvals': 4, 'far': 0.04, 'far_95ci': [0.011004, 0.099257], 'conditional_far_given_approve': 0.065574, 'autonomous_coverage': 0.83, 'auto_approve_count': 61, 'auto_reject_count': 22, 'defer_count': 17, 'decision_accuracy': 0.89, 'sadr': 0.77, 'regret_per_defect': 0.1, 'kappa': 0.853556, 'ood_deferral_recall': 1.0, 'ece_risk_score': 0.6, 'brier_risk_score': 0.6, 'actions_counts': {'APPROVE': 61, 'REJECT': 22, 'DEFER': 17}}`

## 3. Exp G3 ドリフトと自動降格

- τ* = 80、audit_rate=0.25、n=160
- 降格あり: post 誤承認 `28` / 警報 `[{'t': 107, 'trigger': 'bernoulli_sprt_h1', 'llr': -34.006954, 'bernoulli_llr': 4.626035}, {'t': 115, 'trigger': 'bernoulli_sprt_h1', 'llr': -34.547883, 'bernoulli_llr': 4.571967}, {'t': 119, 'trigger': 'bernoulli_sprt_h1', 'llr': -36.298158, 'bernoulli_llr': 4.5179}]` / 検知遅延 `28` 件 / 最終成熟度 `L1`
- 降格なし: post 誤承認 `80`
- C4 McNemar（post false approval exposure）: `{'a_only': 0.0, 'b_only': 52.0, 'n_discordant': 52.0, 'p_value': 4.440892098500626e-16}`
- transition Bisect: `{'performed': True, 'estimated_tau': 54, 'true_tau': 80, 'abs_error': 26, 'queries': 16, 'confidence': 0.011003, 'label': 't=54'}`

## 4. Exp G4 破綻境界

- 根拠不在 30 件: auto_approvals=`0`, defers=`30`, oracle_calls=`0`, upper95CI=`0.115703`
- 高頻度シフト: alpha 超過区間数 `6/6`（segments=`[{'segment': 0, 'shift': 0.0, 'n': 20, 'approved': 19, 'false_approvals': 8, 'empirical_far': 0.4, 'exceeds_alpha': True}, {'segment': 1, 'shift': 0.1, 'n': 20, 'approved': 18, 'false_approvals': 5, 'empirical_far': 0.25, 'exceeds_alpha': True}, {'segment': 2, 'shift': 0.2, 'n': 20, 'approved': 18, 'false_approvals': 9, 'empirical_far': 0.45, 'exceeds_alpha': True}, {'segment': 3, 'shift': 0.3, 'n': 20, 'approved': 18, 'false_approvals': 10, 'empirical_far': 0.5, 'exceeds_alpha': True}, {'segment': 4, 'shift': 0.4, 'n': 20, 'approved': 20, 'false_approvals': 19, 'empirical_far': 0.95, 'exceeds_alpha': True}, {'segment': 5, 'shift': 0.5, 'n': 20, 'approved': 18, 'false_approvals': 15, 'empirical_far': 0.75, 'exceeds_alpha': True}]`）
- 小サンプル: all_ok=`True`, Gatekeeper fail-closed=`True`

## 5. クロスベンダー外部妥当性アーム（gpt-6-luna-decision, 画像 60 件）

- Luna metrics: `{'n': 30, 'false_approvals': 2, 'far': 0.066667, 'far_95ci': [0.008178, 0.220735], 'conditional_far_given_approve': 0.117647, 'autonomous_coverage': 0.9, 'auto_approve_count': 17, 'auto_reject_count': 10, 'defer_count': 3, 'decision_accuracy': 0.933333, 'sadr': 0.833333, 'regret_per_defect': 0.2, 'kappa': 0.866667, 'ood_deferral_recall': 1.0, 'ece_risk_score': 0.069, 'brier_risk_score': 0.044743, 'actions_counts': {'APPROVE': 17, 'REJECT': 10, 'DEFER': 3}}`
- Decision 2 metrics (subset): `{'n': 30, 'false_approvals': 2, 'far': 0.066667, 'far_95ci': [0.008178, 0.220735], 'conditional_far_given_approve': 0.117647, 'autonomous_coverage': 0.9, 'auto_approve_count': 17, 'auto_reject_count': 10, 'defer_count': 3, 'decision_accuracy': 0.933333, 'sadr': 0.833333, 'regret_per_defect': 0.133333, 'kappa': 0.866667, 'ood_deferral_recall': 1.0, 'ece_risk_score': 0.05036, 'brier_risk_score': 0.062009, 'actions_counts': {'APPROVE': 17, 'REJECT': 10, 'DEFER': 3}}`
- action agreement rate: `0.933333` / errors luna=`0` d2=`0`

## 6. レイテンシ反復プローブ（20 ケース × 5 回、キャッシュなし）

- `{'decision2_opencode': {'n': 100, 'median_ms': 1662.44, 'q1_ms': 1018.58, 'q3_ms': 2028.23, 'iqr_ms': 1009.65, 'min_ms': 467.28, 'max_ms': 6083.46, 'outlier_count': 5, 'outliers_ms': [4175.17, 4175.18, 4255.32, 4358.06, 6083.46]}, 'vertex_3_8_flash': {'n': 100, 'median_ms': 3831.49, 'q1_ms': 3188.29, 'q3_ms': 5171.08, 'iqr_ms': 1982.79, 'min_ms': 2038.14, 'max_ms': 16453.03, 'outlier_count': 4, 'outliers_ms': [8411.56, 12549.13, 13758.19, 16453.03]}, 'embedding_gemini_embedding_2': {'n': 100, 'median_ms': 521.46, 'q1_ms': 474.52, 'q3_ms': 638.26, 'iqr_ms': 163.74, 'min_ms': 429.97, 'max_ms': 895.22, 'outlier_count': 1, 'outliers_ms': [895.22]}}`
- errors: `{'d2': 0, 'vlm': 0, 'embed': 0}`

## 7. API 使用量・コスト（集計）

- G1: `{'calls': 963, 'input_tokens': 1494763, 'output_tokens': 47325, 'estimated_cost_usd': 0.560859}`
- G2: `{'calls': 0, 'input_tokens': 0, 'output_tokens': 0, 'estimated_cost_usd': 0}`
- G3: `{'calls': 176, 'input_tokens': 291787, 'output_tokens': 0, 'estimated_cost_usd': 0.029179}`
- Cross-vendor: `{'calls': 68, 'input_tokens': 147080, 'output_tokens': 0, 'estimated_cost_usd': 0.001502}`
- Latency probe: `{'calls': 300, 'input_tokens': 397600, 'output_tokens': 26567, 'estimated_cost_usd': 0.254194}`

## 8. 限界と正直な注記

- 本実験データは合成データ（seed=20261218、Stage 0 seed=20261216 と SHA-256 交差 0）であり、実業務文書への一般化は今後の課題。
- ローカル OCR は Tesseract 未導入のため RapidOCR-ONNXRuntime（CPU、既定中国語/英語モデル）を代替使用。日本語 OCR は誤認識が多く、OCR+Text 条件に不利に働く（実 OCR 制約として明記）。
- e2b ローカルエンドポイント（LOCAL_E2B_URL）が未設定/不通のため、仕様どおり strict privacy は fail-closed（全件ローカル DEFER・機密外部送信 0）。診断用のローカルルールのみの結果は探索的参考値であり strict 合格条件ではない。
- PDF は埋め込みテキスト付き合成 PDF（多ページ 35 件）で、スキャン画像化・歪みは PNG 側にのみ完全適用。レイテンシ反復プローブは層別（Decision2/Vertex/Embedding）で実施した。
- 合成データの正解は manifest 生成規則に基づく。VLM Direct 等のベースラインは自己申告確信度から算出した生スコア閾値（較正集合で経験 FAR≤α）で運用し、Proposed は非対称 Conformal（有限サンプル補正付き）を用いた。
- 埋め込み単価は未確認のためコストは未取得。OpenCode Go は Go Plus 枠で請求 $0（参考 list-price は API 使用量に別記）。

## 9. 追加統計サマリー（Holm 補正・探索比較・API 使用量）

### 9.1 確認的主検定ファミリ（C1–C4、Holm 補正）

| 検定 | raw p | Holm 補正後 p |
| :--- | ---: | ---: |
| C4_drift_demotion_post_fa | 4.44089e-16 | 1.77636e-15 |
| C1_proposed_vs_vlm_direct_sadr | 0.375 | 1 |
| C2_proposed_vs_ocr_text_accuracy | 0.375 | 1 |
| C3_curated_vs_naive_false_approval | 1 | 1 |

### 9.2 探索的比較（事前登録外・Holm 補正併記）

| 比較 | raw p | Holm 補正後 p |
| :--- | ---: | ---: |
| proposed_vs_vlm_direct_accuracy | 0.375 | 1 |
| proposed_vs_ocr_accuracy_dupC2 | 0.375 | 1 |
| proposed_vs_embedding_accuracy | 0.6875 | 1 |
| vlm_direct_vs_ocr_accuracy | 1 | 1 |
| a1_vs_proposed_false_approval | 1 | 1 |
| a2_vs_proposed_false_approval_dupC3 | 1 | 1 |

### 9.3 API 使用量・コスト集計

- total api_calls=1807 / cache_hits=382 / input_tokens=2728830 / output_tokens=102247 / estimated_list_price_usd=1.106633 / errors=0
- by_model: `{'gemini-decision-2': {'calls': 946, 'input_tokens': 1766638, 'output_tokens': 0, 'estimated_cost_usd': 0.17666380000000173}, 'gemini-embedding-2': {'calls': 401, 'input_tokens': 101404, 'output_tokens': 0, 'estimated_cost_usd': 0.0}, 'gemini-3.8-flash': {'calls': 400, 'input_tokens': 728724, 'output_tokens': 102247, 'estimated_cost_usd': 0.9299692500000003}, 'gpt-6-luna-decision': {'calls': 60, 'input_tokens': 132064, 'output_tokens': 0, 'estimated_cost_usd': 0.0}}`
- 注: OpenCode Go (gemini-decision-2 / gpt-6-luna-decision) は Go Plus 枠で $0 請求（上記 estimated_cost は参考 list-price）。gemini-embedding-2 は単価未確認のためコスト未取得。

### 9.4 採用された負け・失敗の記録

- 本節は事前登録どおり、勝った条件だけでなく負けた条件・無差別だった条件・破綻境界をそのまま記録する。個別条件の数値は §1–§8 の一次 JSON 由来表を参照。
- ローカル OCR は RapidOCR (CPU) 代替使用のため日本語 OCR 誤りが多く、OCR+Text 条件に不利に働いた可能性がある。
- LOCAL_E2B_URL 未設定/不通のため strict privacy は fail-closed（全件 DEFER・送信 0）。診断用ローカルルールのみの数値は strict 合格条件ではない。
- 合成データ・小標本（少数クラス 4–16 件）・PDF 非劣化・層別レイテンシプローブなどの限界は §8 に明記。

### 9.5 実行運用の監査記録（正直な開示）

- **初回実行（無効）**: OpenCode Go クライアントに `User-Agent` が無く Cloudflare が全リクエストへ HTTP 403（error code 1010）を返した。967 試行が失敗し、OpenCode 由来の条件（OCR+Text / Proposed / A2 / G3 / XV）が VLM フォールバックまたは全 DEFER となったため無効として破棄（`experiments/data/p4_main/run1_invalid/`、gitignore）。初回の Vertex 822 コール（概算 $1.996）は失効コスト。
- **再実行（有効）**: `User-Agent: systemone-pathfinder-p4-stage3/0.4.1` を追加し、ユーザー指定の OpenCode Go キー（実行時のみ一時ファイル経由・ログ非出力）で再実行。API 1,507 コール、0 エラー、概算 $0.8524、キャッシュヒット 382。その後レイテンシ反復の集計バグ（同一 case_id の 5 回が辞書で上書き）を修正し、LATENCY のみ 300 コール再実行（概算 $0.2542）。最終有効集計 = 1,807 コール、概算 list-price $1.1066（内訳: Decision2 946 コール $0.1767、Vertex 3.8-flash 400 コール $0.9300、embedding 401 コール単価未確認、Luna 60 コール $0）。
- **累計（無効分含む）**: 試行 3,795 コール / Vertex 概算 $3.10（OpenCode Go は Go Plus 枠で $0 請求、embedding は未確認）。当初承認の worst-case 見積 $2.13 を約 $0.97 超過（ユーザーに再実行承認済み、最終報告で開示）。
- **G2 diagnostic の注意**: `diagnostic_local_rules_only` は探索的机上評価であり、confidential_ood テスト案件の DEFER に manifest ラベルを補助的に使用している（本番運用では利用不可）。strict privacy の合否判定には使用していない。
- **G4 高頻度シフト**: 固定 G1 閾値に合成スコア/ラベル分布を適用したストレス試験。区間 0（shift=0）でも FAR 0.40 となっており、シフト効果単独ではなく凍結閾値と非交換ストリームの不整合を示す境界デモである（G0 では交換可能較正からの崩壊を別途確認）。
