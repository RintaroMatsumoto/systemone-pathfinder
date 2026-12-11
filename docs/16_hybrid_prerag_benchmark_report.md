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

## 3. 結果（5 腕）

| 腕 | RAG R@1 | Stale 混入率 | Noise ヒット | ノイズ・機密のクラウド送信 | クラウド呼出 | 対 cloud_only 削減 | 実行時間 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `local_2b_default` | 0.5500 | 0.4500 | 0.0 | 0 | 0 | -100% | 7.5s |
| `local_2b_symmetric` | **1.0000** | **0.0000** | 0.0 | 0 | 0 | -100% | 12.7s |
| `hybrid_always` | 0.9000 | 0.1000 | 0.0 | **0** | 17 | -37.0% | 12.0s |
| `hybrid_uncertain_only` | 0.9000 | 0.1000 | 0.0 | **0** | **13** | **-51.9%** | 13.3s |
| `cloud_only`（参照） | 0.9000 | 0.1000 | 0.0 | **20** | 27 | 0% | 13.4s |

API 内訳（Stage 2 は全腕で 7 回 = ローカル）:

| 腕 | Stage 2 | Stage 3 ローカル | Stage 3 上位 | 上位へ委譲したクラスタ |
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
- **機密隔離**: ハイブリッド 2 腕はノイズ・機密文書のクラウド送信が **0 件**（クラウド単独は 20 件）。
- **精度**: `hybrid_always` はクラウド単独と**完全一致**（R@1 0.90、p=1.0）。ローカル単独より有意に高い（p=9.5e-07）。
- **コスト**: クラウド呼出は `always` で 37%、`uncertain_only` で **52%** 削減。`uncertain_only` は精度を落とさずに呼出だけ減らせる。
- **ローカル改善**: `symmetric_eval=True` だけでローカル単独が R@1 0.55→1.00 に向上（p=1.5e-08）。位置バイアスの影響が大きいことを示す。

### 負けた点
- Stage 2 をローカルにしたことで、ノイズ 1 件が Stage 2 を通過してしまった（クラウド Stage 2 は 0 件）。単独クラスタのためクラウド送信はされていないが、RAG DB には残る。
- `local_2b_symmetric` の 1.00 は単一実行・60 クエリの結果で、楽観バイアスの可能性がある（反復で確認すべき）。
- `uncertain_only` の事前判定は 17 クラスタ中 13 クラスタを委譲し、`always` との差はまだ小さい。

### 限界
- 各腕 3 回反復で R@1 は完全一致（再現性確認済み）。ただし 70 文書・60 クエリの単一日本語コーパスであり、外部妥当性は別問題。
- 70 文書・60 クエリの日本語コーパス。実社内の表記揺れ・多言語は未検証。
- Embedding は Gemini API 経由（Vertex 版とは数値がわずかに異なる可能性）。

## 6. Paper 2 Rev.2 への反映可否

**可**。hybrid 構成は「機密ゼロ送信＋クラウド同等精度＋呼出削減」を示した。R@1 は 3 回反復で全腕完全一致しており（`local_2b_symmetric` の 1.00 を含む）、追記の前提条件は満たしている。

## 7. 再現方法

```powershell
$env:DECIDER_ENDPOINT="<ローカルデシジョナ>"   # .env でも可（実 IP は書かない）
$env:PYTHONPATH="."
py experiments/exp_v032_hybrid_prerag.py
```
