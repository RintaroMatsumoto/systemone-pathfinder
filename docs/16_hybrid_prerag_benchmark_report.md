# Hybrid Pre-RAG 実機ベンチマーク報告（Issue #10）

- 実施日: 2026-12-11
- 対象: GitHub Issue #10（Hybrid Pre-RAG Curation）
- 関連: [15_issue10_hybrid_prerag_design.md](15_issue10_hybrid_prerag_design.md) / [13_v031_issues_and_roadmap.md](13_v031_issues_and_roadmap.md) / [14_local_e2b_benchmark_report.md](14_local_e2b_benchmark_report.md)
- 生データ: `experiments/v032_hybrid_prerag_results.json`（一次 JSON は不変更）

## 1. 目的

Stage 2（ノイズ・機密除外）をローカル小型モデル、Stage 3（改訂クラスタ内の最新版判定）だけ上位モデルへ委譲するハイブリッド構成が、以下を両立できるかを実測する。

1. クラウド単独と同等の最新版回収精度（非劣性）
2. 機密・ノイズ文書のクラウド外部送信 **0 件**
3. クラウド API 呼出の削減

## 2. 環境とデータ

| 役割 | 実体 |
| :--- | :--- |
| Stage 2 / ローカル Stage 3 | `strands-decider-e2b`（M1 機、`DECIDER_ENDPOINT` 経由・$0） |
| クラウド Stage 3 | `gemini-decision-1`（Gemini Decisions API） |
| Embedding（RAG E2E） | `gemini-embedding-001` |
| コーパス | `build_prerag_corpus(seed=42)`: 70 文書（ID/旧版/ノイズ）・60 クエリ |

## 3. 結果（5 条件）

| 条件 | RAG R@1 | Stale 混入率 | Noise ヒット | ノイズ・機密のクラウド送信 | クラウド呼出 | 対 cloud_only 削減 | 実行時間 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `local_2b_default` | 0.5500 | 0.4500 | 0.0 | 0 | 0 | -100% | 7.5s |
| `local_2b_symmetric` | **1.0000** | **0.0000** | 0.0 | 0 | 0 | -100% | 12.7s |
| `hybrid_always` | 0.9000 | 0.1000 | 0.0 | **0** | 17 | -37.0% | 12.0s |
| `hybrid_uncertain_only` | 0.9000 | 0.1000 | 0.0 | **0** | **13** | **-51.9%** | 13.3s |
| `cloud_only`（参照） | 0.9000 | 0.1000 | 0.0 | **20** | 27 | 0% | 13.4s |

API 内訳（Stage 2 は `cloud_only` のみクラウド 7 回、他 4 条件はローカル 7 回）:

| 条件 | Stage 2 | Stage 3 ローカル | Stage 3 上位 | 上位へ委譲したクラスタ |
| :--- | :---: | :---: | :---: | :---: |
| `local_2b_default` | 7 | 17 | 0 | 0 |
| `local_2b_symmetric` | 7 | 52 | 0 | 0 |
| `hybrid_always` | 7 | 0 | 17 | 17 |
| `hybrid_uncertain_only` | 7 | 17 | 13 | 13 |
| `cloud_only` | 7 | 20（=クラウド） | 0 | 0 |

## 4. McNemar 正確検定（クエリ単位・R@1 の成否ペア）

| 比較 | 不一致（Aのみ / Bのみ） | p 値 | 解釈 |
| :--- | :---: | :---: | :--- |
| `hybrid_always` vs `local_2b_default` | 21 / 0 | **9.5e-07** | ハイブリッドで有意に精度回復 |
| `hybrid_always` vs `cloud_only` | 0 / 0 | 1.0 | 完全一致（非劣性） |
| `local_2b_symmetric` vs `local_2b_default` | 27 / 0 | **1.5e-08** | ローカルでも対称評価が有意に有効 |
| `hybrid_uncertain_only` vs `hybrid_always` | 0 / 0 | 1.0 | 同一精度（呼出は 13 vs 17） |

## 5. 考察

### 勝った点
- **機密隔離**: ハイブリッド 2 条件はノイズ・機密文書のクラウド送信が **0 件**（クラウド単独は 20 件）。
- **精度**: `hybrid_always` はクラウド単独と**完全一致**（R@1 0.90、p=1.0）。ローカル単独より有意に高い（p=9.5e-07）。
- **コスト**: クラウド呼出は `always` で 37%、`uncertain_only` で **52%** 削減。`uncertain_only` は精度を落とさずに呼出だけ減らせる。
- **ローカル改善**: `symmetric_eval=True` だけでローカル単独が R@1 0.55→1.00 に向上（p=1.5e-08）。位置バイアスの影響が大きいことを示す。

### 負けた点・注意点
- Stage 2 をローカルにしたことで、ノイズ 1 件が Stage 2 を通過してしまった（クラウド Stage 2 は 0 件）。単独クラスタのためクラウド送信はされていないが、RAG DB には残る。
- `local_2b_symmetric` の `1.0000`（最新版回収率 20/20、`stale_kept = 0`）は 70 文書・60 クエリの単一コーパス上の実測であり、より大規模・高難度な改訂履歴コーパスでの一般化は未検証。
- `uncertain_only` の事前判定は 17 クラスタ中 13 クラスタを委譲し、`always` との差はまだ小さい（ただし精度低下ゼロでクラウド呼出を 27→13 へ -51.9% 削減）。

### 限界
- 各条件 3 回反復で全指標が完全一致した（`v032_hybrid_prerag_results{,_run2,_run3}.json`）。ただし非自己回帰デシジョナは決定論的であるため、**3 回反復が証明するのは「サーバー動作の決定論的再現性」であり、他コーパスへの外部妥当性ではない**。
- 70 文書（最新版 20・旧版 30・ノイズ/機密 20）・60 クエリの単一日本語コーパスであり、実社内の表記揺れ・多言語・大規模フォルダへの一般化は今後の課題。
- Embedding は Gemini API 経由（Vertex 版とは数値がわずかに異なる可能性）。
- ※キュレーション単体の最新版回収率（`curation.latest_recall`, 分母＝最新版 20 件）は各条件で `0.55 / 1.00 / 0.90 / 0.90 / 0.90` であり、RAG E2E の `R@1` と一致する。

## 6. Paper 2 Rev.2 への反映可否

**可**。Paper 2 Rev.2 へ追記する統計的根拠は以下の 3 点に置く（決定論的 3 回反復ではなく、60 クエリ対の正確検定を主根拠とする）：
1. **ハイブリッド構成の有効性**: 機密・ノイズ文書のクラウド外部送信 **0 件**（`cloud_only` は 20 件）のまま、`cloud_only` と完全一致（`R@1 = 0.90`, McNemar `p = 1.0`）かつ `local_2b_default` を有意に上回り（`21/0`, `p = 9.5e-7`）、クラウド呼出を 37〜52% 削減。
2. **位置バイアス解消の発見**: ローカル 2B 単独でも `symmetric_eval=True` により `R@1` が `0.55 → 1.00` へ有意に改善（`27/0`, `p = 1.5e-8`, オフライン \$0）。
3. **正直な限界の併記**: 上記はいずれも 70 文書・60 クエリの単一日本語コーパスにおける結果であり、大規模・多言語実コーパスでの外部妥当性検証は今後の課題として明記する。

## 7. 再現方法

```powershell
$env:DECIDER_ENDPOINT="<ローカルデシジョナ>"   # .env でも可（実 IP は書かない）
$env:PYTHONPATH="."
py experiments/exp_v032_hybrid_prerag.py
```
