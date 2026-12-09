# Phase 6-R：査読耐性リバリデーション修正記録・実行ガイド

作成日: 2026-12-09  
対象プロジェクト: デシジョンモデル応用研究  
関連ドキュメント: [09_decision_sort_and_filing_plan.md](09_decision_sort_and_filing_plan.md) | [10_verification_and_implementation_guide.md](10_verification_and_implementation_guide.md) | [11_phase5_6_benchmark_report.md](11_phase5_6_benchmark_report.md)

---

## 1. 査読で発見された 6 つの欠陥と完了済みコード修正

Phase 5（Core 3 モジュール実装＋制御合成検証）は全ゲートを通過したが、Phase 6 初回実機計測の一次 JSON およびコード査読で判明した 6 つの欠陥を、以下の通りコード修正＋自動テスト検証（全 31 テスト PASS）で解消した。

| # | 発見された欠陥 | 修正ファイル・対策内容 | 自動検証テスト |
| :-: | :--- | :--- | :--- |
| **1** | **タイトル連番リーク** (`_00`〜`_24` が正解順位と一致) | [phase6_datasets.py](../experiments/phase6_datasets.py): `_unique_opaque_names` により連番ゼロの完全ランダム符号のみへ置換。 | `test_no_title_rank_leak_in_sort_datasets` PASS |
| **2** | **Exp R1 オラクル・グルーピング＆露骨定型句** (`clusters[d.topic_id]` 使用) | [exp_phase6_prerag_e2e.py](../experiments/exp_phase6_prerag_e2e.py) / [phase6_datasets.py](../experiments/phase6_datasets.py): `d.topic_id` 使用を撤去し、stdlib 文字 bi-gram TF-IDF 教師なしクラスタリング（`cluster_docs_unsupervised`、純度 `1.000`, 20 クラスタ）へ置換。露骨注記撤去＋トピック番号ファイル名削除＋`Keyword-Rule Curated` 対照群追加。 | `test_exp_r1_no_leaks_and_unsupervised_clustering` PASS |
| **3** | **Task T1 `extract_then_sort_llm` の API 失敗汚染** | [exp_phase6_sort_real.py](../experiments/exp_phase6_sort_real.py): `ProxyHandler({})`＋429/503 指数バックオフ追加、正味レイテンシと待機時間を分離、全 5 シード（`llm_pairwise` 含む）へ公平拡充。 | — (実機ドライラン確認対象) |
| **4** | **Exp F1 言語不一致（英語フォルダ×日本語文書）＆ LLM 厳密一致バグ** | [phase6_datasets.py](../experiments/phase6_datasets.py) / [exp_phase6_filing_real.py](../experiments/exp_phase6_filing_real.py): フォルダ内シード文書を日本語へ統一し、文字 bi-gram TF-IDF ベースラインへ強化（ID `100%` / OOD 誤配置 `55%` の公平な強敵化）。`llm_summary_json` へ柔軟パス正規化パーサ `_resolve_folder_prediction` と `ProxyHandler({})` を導入。 | `test_filing_language_unified_and_fair_baselines` PASS |
| **5** | **Exp A1 疑似反復＆構造化 KV 表記** (`date=...` 固定 4 問の 5 回ループ) | [phase6_datasets.py](../experiments/phase6_datasets.py) / [exp_phase6_filing_real.py](../experiments/exp_phase6_filing_real.py): 非構造化ビジネス文書 16 件プールから試行シードごとに異なる 8 ペアを抽出する独立 20 試行へ刷新。後段ソートを「無指定 / 特定基準のみ / 特定基準＋簡潔アンカー」3 条件で比較。 | `test_exp_a1_unstructured_and_independent_trials` PASS |
| **6** | **Exp S3 短文逆転＆Exp R1 検出力/429 混入** | [decision_sort.py](../src/systemone_pathfinder/decision_sort.py) / [exp_phase6_sort_real.py](../experiments/exp_phase6_sort_real.py) / [exp_phase6_prerag_e2e.py](../experiments/exp_phase6_prerag_e2e.py): 適応 Progressive ゲート（`adaptive_stage2_ratio=3.0`）＋ヘッドテール抽出（`_clip_head_tail`）＋長文コーパス `Task T2-Long`（約 8〜10 倍長）を追加。Exp R1 を **60 クエリ**化し、`embed_net_ms` と `embed_rate_limit_wait_ms` を厳密分離。 | `test_t2_long_dataset_ratio_and_adaptive_gate` PASS |

---

## 2. ハイドロジェン実行手順（Phase 6-R 再計測）

1. **回帰テスト確認（API \$0）**
   ```powershell
   py -m unittest experiments/test_pathfinder.py experiments/test_phase5_modules.py experiments/test_phase6_revalidation.py
   ```
2. **ドライラン疎通確認（必須）**
   ```powershell
   py -m experiments.exp_phase6_sort_real --dry-run
   py -m experiments.exp_phase6_filing_real --dry-run
   ```
3. **本計測の順次実行（レート制限を避けるため 1 本ずつ実行）**
   - `py -m experiments.exp_phase6_sort_real` → `experiments/phase6_sort_results.json`
   - `py -m experiments.exp_phase6_filing_real` → `experiments/phase6_filing_results.json`
   - `py -m experiments.exp_phase6_prerag_e2e` → `experiments/phase6_prerag_results.json`
   - ※ローカル `strands-decider-e2b` が起動している場合はそれも計測・記録し、未起動時は推測値を入れず未接続と明記すること。
4. **レポート更新**
   - 一次 JSON の確定値のみで [docs/11_phase5_6_benchmark_report.md](11_phase5_6_benchmark_report.md) を **Phase 6-R（査読リバリデーション完了版）** へ全面更新する。

---

## 3. 事後ロードマップ（Phase 6-R 完了後）

- **Phase 7（Layer 2 実用統合）**:
  1. `sys1-curate`（Pre-RAG キュレーション）＋ `sys1-triage`（Open-Set 仕訳：並列高速化）
  2. `sys1-sort`（適応ゲート付き本文ベース相対ソート）
  3. 2 択具体例ウィザード・Dry-run 差分プレビュー・トランザクション Undo ログ
- **Phase 8（対外展開）**: `systemone-pathfinder v0.3.0` リリースおよび Paper 2（Zenodo / arXiv）執筆。
