# Paper 5 v1.1 改訂実験・製品パッチ計画書（校正・純粋刺激・SPRT 再設計・クロスベンダー切り分け）

**作成日**: 2026-12-17  
**ベースライン**: Paper 5 v1.0（Zenodo Version DOI: [10.5281/zenodo.25317403](https://doi.org/10.5281/zenodo.25317403) / Concept DOI: [10.5281/zenodo.25317402](https://doi.org/10.5281/zenodo.25317402)）、`systemone-pathfinder v0.6.0`  
**改訂目標**: Paper 5 v1.1（同一 Concept DOI `10.5281/zenodo.25317402` の新バージョン）および `systemone-pathfinder v0.6.1`

---

## 1. v1.0 の誠実な結果から抽出した 5 つの改訂課題

Paper 5 v1.0 は事前登録プロトコルどおり 4 つの確認的主検定（C1–C4）がすべて非有意に終わった事実を隠さず公開した。その一次データ分析から、モデルの根本能力とは別に **実験設計・校正・パラメータ由来の 5 つの明確な修正点** が特定されている：

| # | v1.0 で露呈した問題 | 一次データ上の原因 | v1.1 で実施する処置 |
| :--- | :--- | :--- | :--- |
| **R1** | **Exp V3 視覚 Open-Set 仕訳の ID 過剰棄却**（ID 正答 23.3%、正しい処理率 48.9%） | `exp_p5_stage3_main.py` L978 でテキスト用閾値（`tau_accept=0.60, tau_reject=0.40`）を未校正のまま視覚確率へ適用した | 独立校正セット（dev 30 件、test と SHA-256 交差 0）で視覚 `noul` 確率分布を実測し、`(tau_accept, tau_reject)` を校正してから凍結テスト（45 件＋拡張 90 件）へ適用 |
| **R2** | **Exp V4 Boundary 2（1 桁数値差分）の刺激リーク**（対称 100% で N2 未確認） | 合成スライドのフッターに `OLD` / `NEW` の明示語が混入し、視覚 1 桁差分を見ずにテキストで解けてしまった | `OLD`/`NEW`/版番号を完全除去し、「同一レイアウトで棒グラフ数値または合計金額の 1 桁のみ変化（日付小印のみ）」の純粋視覚差分 20 ペアで再測定 |
| **R3** | **Exp V1 の検出力不足（n=12）＆ SPRT 正例 R@1 崩壊（91.7%→8.3%）** | ① 視覚クエリ n=12 では 11/12 vs 7/12（4 勝 0 敗）でも McNemar $p=0.125$（Holm 0.500）で有意にならない。② `SPRTMonitor(theta0=0.15, theta1=0.50)` が非関連フォルダの低確率で早期停止し正例を潰した | ① 独立シードで視覚層クエリを **n=36**（クリーンテキスト 24・負例 16）へ拡張した v1.1 コホートで再検証。② **葉ノード限定観測＋最小展開下限 `min_leaf_checks`＋視覚校正 $(\theta_0, \theta_1)$** の SPRT に改訂し、正例 R@1 維持と負例削減の両立を検証 |
| **R4** | **クロスベンダー `gpt-6-luna-decision` の 8/8 API エラー** | HTTP 400 Bad Request と `input_tokens=715..719 < 1000` が発生し原因未切り分け | 最小 6 コールの切り分け診断（PNG 解像度 512/1024・base64 サイズ・単一質問 vs 複数質問・テキスト単体）を実施し、「設定不備で直る」か「`/v1/systemone` 上で Luna が画像未対応」かを確定事実として記録 |
| **R5** | **既存 `src/systemone_memory/curate.py` の mypy 4 件** | Paper 3 時代からの型注釈不足（L376 `cmp_to_key` lambda、L475 `questions` dict 型） | 型注釈を修正し、`src/` 全 3 パッケージ（`systemone_pathfinder` / `systemone_memory` / `systemone_gate`）で `mypy 0` を達成（`v0.6.1`） |

---

## 2. 事前登録の厳密な運用規約（v1.0 を絶対に上書き・隠蔽しない）

1. **追記ログ凍結**: 実験前に `docs/29_paper5_eval_prereg.md` へ **§9 追記ログ（Addendum 2: v1.1 改訂プロトコル）** を追加し、R1〜R4 の仮説・新シード（`20261221` 系）・サンプル数・Holm 補正対象（C1' / C3' / B2' / SPRT'）を凍結する。
2. **v1.0 一次データの完全保持**: `experiments/p5_v{1,2,3,4}_*.json`（v1.0）は **1 バイトも書き換えない**。v1.1 の結果はすべて `experiments/p5_v11_*.json` として独立保存し、論文内に **Table: Paper 5 v1.0 vs v1.1 差分比較表** を掲載する。
3. **リークゼロ保証**: v1.1 の校正セット（Exp V3-cal dev）とテストセットは厳密にシード分離し、Paper 4・Paper 5 Stage 0・Paper 5 v1.0 との SHA-256 交差検査結果を `experiments/p5_v11_leak_check_results.json` へ記録する（v1.0 テスト 45 件へ v1.1 校正閾値を適用する比較のみ、dev との交差 0 を証明する）。
4. **正直な報告**: 校正や標本拡張を行っても勝てない・有意にならない・Luna が画像非対応であれば、そのまま v1.1 に正直に書く。

---

## 3. 詳細実験設計（R1–R4）

### R1: Exp V3-cal（視覚 Open-Set 閾値の独立校正）
- **校正セット（dev, `seed=20261221`）**: 既存 4 フォルダに属する ID 画像 20 件 ＋ OOD 画像 10 件（個人写真風・ミーム風・機密スクショ）＝計 30 件。
- **手順**:
  1. dev 30 件に対し Layer B の生 `noul` 確率 $p_{\text{member}}$ を全件取得（キャッシュ保存）。
  2. dev 上で「OOD 誤配置率 0%（または上界 $\le 0.05$）を制約とし、ID 正答率を最大化する $(\tau_{\text{accept}}^*, \tau_{\text{reject}}^*)$」を決定論的に算出して凍結する。
  3. 凍結した $(\tau_{\text{accept}}^*, \tau_{\text{reject}}^*)$ を **未見のテスト集合**（① v1.0 同一テスト 45 件、② 新規拡張テスト 60 件：ID 40 / OOD 20）へ適用し、Embedding NN（Closed-Set）・OCR+Text・v1.0 未校正 Visual・v1.1 校正 Visual の 4 群を比較。
- **確認的主検定 C3'**: v1.1 校正 Visual vs Embedding NN の正しい処理率（McNemar 両側・Holm 補正）、および探索的：v1.0 未校正 vs v1.1 校正の ID 正答率改善。

### R2: Exp V4-B2'（語彙リークゼロ純粋 1 桁視覚差分）
- **刺激生成規約（自動検査付き）**:
  - 20 ペアの比較スライドを生成。各ペアは同一タイトル・同一レイアウト・同一色構成で、**棒グラフの 1 本の高さと数値ラベル（または表内の 1 セルの数値）の 1 桁だけ**が変化し、右下の極小日付（例 `2026-10` vs `2026-11`）のみ異なる。
  - **刺激リーク自動アサーション**: 生成テキスト／メタデータに `OLD`, `NEW`, `v1`, `v2`, `revised`, `updated`, `旧`, `新` が一切含まれないことをユニットテストで強制検証する。
- **評価**: 対称評価（A vs B と B vs A）あり・なしで正答率・方向一貫率・平均確信度を計測し、真の N2 破綻境界（対称あり < 0.60）を判定。

### R3: Exp V1-ext（視覚層 n=36 拡張 ＆ 葉限定 SPRT 再設計）
- **コード改善（`src/systemone_pathfinder/tree_search.py`）**:
  - `Pathfinder` に `sprt_leaf_only: bool = True`（葉ノード観測時のみ SPRT を更新し、非関連フォルダの枝刈り確率で誤停止しない）と `sprt_min_observations: int = 4` を後方互換追加（既定動作を壊さない）。
- **実験設計（`seed=20261222`）**:
  - 視覚層クエリ **36 問**（グラフ・フロー図・UI スクショ・スキャン帳票 各 9 問）、クリーンテキスト層 24 問、負例 16 問。
  - 比較アーム: Proposed（SPRT なし）、Proposed + 改訂 SPRT（葉限定・`min_observations=4`）、OCR+Text、Multimodal Embedding RAG（参考：テキスト/画像分離インデックス比較も探索的アームとして 1 本追加し、モダリティギャップ仮説を直接検証！）。
- **確認的主検定 C1'**: Proposed vs OCR+Text 視覚層 R@1（n=36、McNemar 両側・Holm 補正）。
- **確認的主検定 C_SPRT'**: 改訂 SPRT の負例コール削減（Wilcoxon）かつ正例視覚 R@1 の劣化なし（非劣性/McNemar）。

### R4: Exp V4-XV'（`gpt-6-luna-decision` 視覚入力切り分け診断・最大 6 コール）
- 6 プローブだけ実行し原因を確定：
  1. テキストのみ（1 コール）— 接続疎通確認
  2. 512 px 小容量 PNG（< 20 KB）＋ `image_url`（1 コール）
  3. 512 px 小容量 PNG ＋ Google 形式ではなく OpenAI 互換単一質問（1 コール）
  4. 2 頁 PDF ＋ `file`（1 コール）
  5. 入力トークン内訳と HTTP ステータスをサニタイズ記録。
- もし Luna が `/v1/systemone` で画像入力を正常受理した条件が見つかった場合のみ、8〜12 問の探索的クロスベンダーアームを再計測（予算承認範囲内）。受理しない場合は「OpenCode Go `/v1/systemone` 上の `gpt-6-luna-decision` は視覚入力未対応（テキスト専用またはゲートウェイ制限）」と確定事実として論文・`capabilities.py` へ反映する！

---

## 4. コスト上限・品質ゲート・公開手順

- **想定予算上限**: 実 API 実行前に `--dry-run` で見積もりを提示し、ユーザー明示承認後に実行（目安: Vertex 課金対象 **\$1.00 以内**、OpenCode Go は Go Plus 枠 \$0）。
- **品質ゲート**:
  - `unittest` 全 PASS（既存 246 ＋ v1.1 新規テスト）
  - `pytest` 6 PASS
  - `ruff check src scripts --select E9,F` 0 件
  - `mypy` **全 3 パッケージ**（`src/systemone_pathfinder` / `src/systemone_gate` / `src/systemone_memory`）**0 件**
  - TinyTeX PDF 再ビルド（Error 0 / Warning 0 / Overfull hbox 0）＋ `pypdf` 全頁抽出検査（ヒット数向き・`\\$` 崩れ・文字化け・`??` チェック）
  - 秘密情報スキャン CLEAN
- **Zenodo v1.1**: `scripts/publish_paper5_to_zenodo.py` に `--new-version-of 25317403` を追加し、`--dry-run` まで完了させて承認待ちで止める（無断 `git push` / Zenodo `--publish` / PyPI `v0.6.1` 公開禁止）。
