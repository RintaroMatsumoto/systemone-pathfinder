# Paper 5 Stage 2 Exp V0 合成証明レポート（API コスト $0）

- 固定シード: `20261219` / 試行: 2000
- 総合判定: **PASS**
- API コスト: `$0.00`

## Prop 1: 視覚 Vectorless 損益分岐 $Q^*_{\text{vis}}$
- 150 文書での list-price 換算 $Q^*_{\text{vis}} = 12$ クエリ、VLM 単価では有限の 2 クエリ。
- OpenCode Go `gemini-decision-2` は Go Plus 枠で実課金 $0 のため、判定単価 0 では分母が負となり $Q^*_{\text{vis}}=\infty$（事前索引を行わない Vectorless が厳密に有利）を確認。

## Prop 2: Modality-First 階層ルーティング
- 優位閾値 $q_{\text{esc}} < 0.78$ を格子点で確認。
- ルータ再現率 0.92 時の最悪 Recall 損失上界: 0.076。

## Prop 3: 視覚 Pre-RAG 汚染低減
- 旧版汚染による正答リスク差: 実測合成 0.3585 ≥ 事前登録下界 0.15。
- 索引削減率: 1.0（64 → 0 件）。

## Prop 4: Open-Set 視覚仕訳 OOD 棄却
- Closed-Set OOD 誤配置率 1.0 → Open-Set 0.03、ID 正答率（assign 時）0.9574。

## 3 破綻境界
1. 低解像度・極小文字・回転: 対照 0.92 → 256px 0.42 / 極小 0.5 / 回転 0.58（劣化確認）。
2. 微小 1 桁差分改訂: 対称評価時正答率 0.5 < 0.6（破綻境界）。
3. 厳格プライバシー: 外部送信 0 件・全件 DEFER（fail-closed）。

> 本レポートの数値は API を呼ばない合成検証であり、実モデルの測定値は `docs/30_paper5_benchmark_report.md` に記載する。
