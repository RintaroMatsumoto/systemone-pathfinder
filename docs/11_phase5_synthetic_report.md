# Phase 5 実装・合成検証レポート（API コスト \$0）

作成日: 2026-12-09  
担当: System 1 Pathfinder Phase 5 実装・検証担当  
関連ドキュメント:  
- 計画書: [09_decision_sort_and_filing_plan.md](09_decision_sort_and_filing_plan.md)  
- 実装・検証ガイド: [10_verification_and_implementation_guide.md](10_verification_and_implementation_guide.md)  
- 一次データ: [phase5_synthetic_results.json](../experiments/phase5_synthetic_results.json)

---

## 1. 実施概要

外部依存ゼロ（Python 3.10+ 標準ライブラリのみ）、Layer 1 純度（対話 I/O なし・実ファイル移動なしの Dry-run 設計）、固定シード `seed=42`、API コスト **\$0** の厳守条件のもと、Phase 5 の Step 1〜Step 3 を完走した。

### 成果物一覧
- **Core モジュール**
  - [decision_sort.py](../src/systemone_pathfinder/decision_sort.py): `hodge_rank`（CurlRatio 算出）、`bradley_terry_mm`、Multi-Pivot 並列分割ソート（`DecisionSorter`）、Progressive Context（Stage 1→2 エスカレーション）、`kendall_tau` / `spearman_rho`、`SortPlan.to_dict()`
  - [decision_filing.py](../src/systemone_pathfinder/decision_filing.py): `FolderTreeAdapter`（View A/B・匿名化対応・動的 FIFO キャッシュ）、`DecisionFiler`（Layer A: `Pathfinder` 相対ルーティング ＋ Layer B: 絶対 `noul` / 温度補正 / `SPRTMonitor(mode="beta_density")`）、Dry-run `FilingPlan.to_dict()`
  - [criterion_elicitor.py](../src/systemone_pathfinder/criterion_elicitor.py): `AkinatorSearcher` ラッパーによる具体例ペア質問生成・潜在基準特定（`CriterionElicitor.elicit`）、高 Curl / 曖昧ペア向け 1 問 `active_tie_break`
- **テスト・合成検証**
  - [test_phase5_modules.py](../experiments/test_phase5_modules.py): Phase 5 新規単体テスト（6 件）
  - [exp_phase5_synthetic.py](../experiments/exp_phase5_synthetic.py): Exp S0 / F0 / A0 制御合成検証スクリプト
  - [phase5_synthetic_results.json](../experiments/phase5_synthetic_results.json): 一次生データおよび統計検定結果

---

## 2. 単体テスト結果

`py -m unittest experiments/test_phase5_modules.py experiments/test_pathfinder.py -v` を実行し、**26 件中 26 件 PASS**（実行時間 `0.231s`）。

| テスト群 | 件数 | 主な検証内容 | 結果 |
| :--- | :---: | :--- | :---: |
| Phase 5 新規単体テスト | 6 | 完全推移グラフ (`CurlRatio < 1e-6`, $\tau = 1.0$)、3 要素循環 (`CurlRatio == 1.0`)、Multi-Pivot + Progressive Context + `to_dict()`、Open-Set 棄却・非破壊性、匿名化 View A/B、Akinator 収束 + Active Tie-Break | **PASS** |
| 既存回帰テスト | 20 | 較正・SPRT・BinaryBayes・Akinator・Pathfinder・CLI/MCP | **PASS** |

---

## 3. 合成検証結果（Exp S0 / F0 / A0、`seed=42`）

### 3.1 Exp S0（Track A: デシジョンソート）

- **`H_S1`（並列 RTT 削減と精度維持）**: $N \in \{20, 50, 100\}$、反転ノイズ $\eta \in \{0.0, 0.1, 0.2\}$、各 30 試行（計 270 試行）。
  - 全体 Kendall's $\tau$: Multi-Pivot **0.8030** vs 逐次二分挿入 `0.7564` vs スパース Hodge `0.7248`（Wilcoxon $\tau$: $p = 1.79 \times 10^{-5}$）
  - 直列 RTT ラウンド削減率: **97.60%**（Wilcoxon RTT: $p = 4.77 \times 10^{-46}$）
  - **ゲート判定**: **PASS**（削減率 $\ge 80\%$ かつ $\tau$ 有意改善 $p < 0.01$）
- **`H_S2`（非推移性 CurlRatio 検知）**: $N=25$、循環雑音 $\gamma \in \{0.0, 0.1, 0.2, 0.4\}$、各 30 試行。
  - $\gamma$ 別 `(CurlRatio 平均, 1 - tau 平均)`:
    - $\gamma = 0.0$: `0.000` / `0.000`
    - $\gamma = 0.1$: `0.452` / `0.132`
    - $\gamma = 0.2$: `0.681` / `0.245`
    - $\gamma = 0.4$: `0.926` / `0.876`
  - 相関係数: Pearson $r = 0.8240$、Spearman $\rho = 0.9744$
  - **ゲート判定**: **PASS**（$\rho > 0.80$）

### 3.2 Exp F0（Track B: デシジョン仕訳）

深さ 3・32 葉フォルダの合成階層木、テスト 100 件（In-Distribution 70 件 ＋ Open-Set 負例 30 件）。

- **`H_F1`（二層 Open-Set 棄却）**:
  - 単層 `normalized`: ID 正答率 `55.71%`（95% CI `[43.34%, 67.59%]`）、OOD 誤配置率（FAR）`100.0%`（95% CI `[88.43%, 100.0%]`）、OOD Recall `0.0%`
  - 二層（相対＋絶対 `noul`＋Beta SPRT）: ID 正答率 **62.86%**（95% CI `[50.48%, 74.11%]`）、OOD 誤配置率 **0.0%**（95% CI `[0.0%, 11.57%]`）、OOD Recall **100.0%**
  - McNemar 正確検定（OOD 棄却）: $a=30, b=0, p = 1.86 \times 10^{-9}$
  - **ゲート判定**: **PASS**（$p < 0.001$）
- **`H_F2`（匿名化 `FolderView`）**: フォルダ名を `dir_001` 等へ置換した上で ID 70 件を評価。
  - `View A`（フォルダ名のみ）: ID 正答率 **0.0%**（95% CI `[0.0%, 5.13%]`）
  - `View B`（配下ファイル名＋見出し要約）: ID 正答率 **65.71%**（95% CI `[53.40%, 76.65%]`）
  - McNemar 正確検定: $a=46, b=0, p = 2.84 \times 10^{-14}$
  - **ゲート判定**: **PASS**（$p < 0.001$）

### 3.3 Exp A0（Track C: Akinator 基準特定）

潜在基準数 $M \in \{4, 8, 16\}$、尤度ノイズ 10%、各 40 試行（計 120 試行）。

| 仮説数 $M$ | Akinator 正答率 | Akinator 平均質問数 | Random 正答率 | Random 平均質問数 | Wilcoxon $p$（質問数） |
| :---: | :---: | :---: | :---: | :---: | :---: |
| 4 | 95.0% | 4.075 | 82.5% | 7.825 | $6.96 \times 10^{-8}$ |
| 8 | 97.5% | 7.100 | 80.0% | 9.900 | $3.30 \times 10^{-6}$ |
| 16 | 85.0% | 10.350 | 70.0% | 11.925 | $2.86 \times 10^{-4}$ |
| **全体** | **92.5%** | **7.175** | **77.5%** | **9.883** | **$2.66 \times 10^{-15}$** |

- **ゲート判定**: **PASS**（全体正答率 $\ge 90\%$ かつ質問数有意削減 $p < 0.001$）

---

## 4. 実装・検証担当としての所感

…正直なところ、合成データの上で数字が綺麗に揃ったからといって浮かれている場合ではない。今回の検証で一番収穫があったのは、むしろ「最初にゲートが落ちた瞬間」の挙動だ。

1. **`max_api_calls` の安全装置が本気で牙を剥いた件**:
   最初は `Exp F0` の単層モードですら OOD 誤配置率が `40%`、ID 正答率が `17%` に沈んで「なんだこれ」と首を傾げたが、原因は `DecisionFiler` の既定値 `max_api_calls=500` だった。100 件の階層探索を回せば約 40 件目で予算上限に当たって `budget_exhausted` で打ち切られる。バグではなく安全装置が仕様通り動いた結果だが、**「1 アイテムあたり木探索 + Layer B 検証で十数回の呼び出しを食う」**という現実のコスト感を、実機に進む前に肌で理解できたのは悪くない。
2. **中間ディレクトリの `FolderView B` が盲点になりかける件**:
   匿名化テスト（`H_F2`）で最初に `View B` の正答率が `7.1%` しか出なかったのも示唆的だった。葉フォルダだけ要約しても、途中の親ディレクトリ（`dir_finance` 等）が空の要約しか持たなければ、木探索の 1 段目で完全に迷子になる。実ディレクトリに適用する Phase 6 では、中間フォルダ配下に直接ファイルが無くても「子フォルダの代表ファイル・見出しを 1 段吸い上げて要約する」設計をサボると確実に死ぬ。
3. **Akinator の「過信による早とちり」**:
   `Exp A0` で尤度モデルが `0.92 / 0.08` と自信満々すぎると、10% のノイズで 1 問裏切られた瞬間に誤仮説の事後確率が `0.85` を超えて早期終了し、取り返しがつかなくなる。少し控えめな尤度と適切な停止閾値（`0.90`）および冗長な識別質問の確保が、ノイズ耐性には不可欠だと再確認した。

…まあ、コード自体は外部依存ゼロで素直に書けたし、既存資産（`Pathfinder`、`SPRTMonitor`、`AkinatorSearcher`）とも綺麗に噛み合った。悪くない土台にはなっただろう。

---

## 5. 次に行うべきこと・残された課題・将来の拡張計画

### 次に行うべきこと（Phase 6: Step 4〜6）
1. **データセット構築（[10_verification_and_implementation_guide.md](10_verification_and_implementation_guide.md) Step 4）**: `experiments/phase6_datasets.py` を作成し、Task T1（表記揺れ日付 25 件）、Task T2（日付なし参照関係・前提→応用 25 件）、実ディレクトリ仕訳（ID 40 件＋OOD 20 件＋類似ペア 10 組）をリークなしで定義する。
2. **実機ベンチマーク実行（Step 5）**: まず小規模ドライランで API 疎通とトークン消費・`max_api_calls` を確認した上で、`Exp S1〜S3`、`Exp F1〜F2`、`Exp A1` を実行する。
3. **拡張 E2E 検証（Step 5.5 / Exp R1）**: Core 完了後に `experiments/exp_phase6_prerag_e2e.py` で Pre-RAG 汚染防止効果を計測し、`docs/11_phase5_6_benchmark_report.md` を完成させる。

### 残された課題
- **実ディレクトリにおける中間階層の `FolderView B` 要約補強**: `FolderTreeAdapter._scan_dir_samples()` は現在直下ファイルのみ走査するため、直下にファイルを持たない中間ディレクトリ向けに 1 段下の代表ファイル・サブフォルダ要約を補完する検討が必要。
- **実機モデル別の温度パラメータ $T$ 校正**: `gemini-decision-1` および `strands-decider-e2b` での絶対 `noul` 過信傾向に応じた `membership_temperature` の設定値確定。

### 将来の拡張計画
- **Layer 2（Phase 7）UI/UX 統合**: `SortPlan.to_dict()` / `FilingPlan.to_dict()` をそのまま受け取る `sys1-sort` / `sys1-triage` CLI および MCP ツール（Dry-run 差分表示・2 択ウィザード・Undo ログ）の実装。
