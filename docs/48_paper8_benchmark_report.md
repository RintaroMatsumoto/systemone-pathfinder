# 48. Paper 8 Hybrid Conformal Escalation & Stage 2 監査保全 v3 ブラインド評価レポート

- **作成日**: 2026-12-19
- **状態**: Stage P8-2 完了・人間承認待ち（`git commit` / `git push` / タグ / PyPI / 記事・論文公開は未実施）
- **対象バージョン**: `systemone-pathfinder v0.10.0`（作業ツリー未コミット、HEAD `dca1cb9290600a4462704691a5cfb9349f91cb6c`・dirty）
- **事前登録・仕様**: `docs/47_paper8_eval_prereg.md`（Rev.1.1 凍結、24 サンプル目視監査承認済み）、`docs/46_paper8_hybrid_conformal_spec.md`（Rev.1.1 凍結）
- **生結果 JSON**: `experiments/paper8_eval_results_v3.json`（SHA-256 `ad04408b671e47e4df6e3ed8ccbd6ee7b456b366155513cc3558053f9d881f49`）
- **凍結マニフェスト**: `experiments/paper8_freeze_v3.json`（SHA-256 `a41205fc75d808a489676b65d925ba2c4e83b4a9d4531bb5022efec271b6a6ee`）
- **接続前疎通記録**: `experiments/paper8_preflight_v3.json`（SHA-256 `9ba995a93d131f8a97db353a5936ad03f2222d8d3064e49abbfb2070a060aaa3`）

---

## 0. 要旨

1. **Test は固定順 9 条件（`P8-local → P8-hyb-keep → P8-hyb-full-e2e → P8-hyb-full-split → P7-local-v090 → B4 → B1a → B2 → B3`）で 1 回限り完走した**。壁時計 2,929.013 秒（約 48 分 49 秒）、結果ファイル上書きなし、実行中の逸脱・中断・条件変更なし。凍結ファイル・校正ファイルの SHA-256 は Test 前後で不変。
2. **予算は $0.8744092 / $2.50（残り $1.6255908、ハードストップなし）**。累積内訳は準備 $0.28838375（初回準備 $0.229445＋Test 前再校正 $0.05893875）＋Test 実ネットワーク消費 $0.58602545。429・リトライ・HTTP エラー・ネットワークエラーは全フェーズ 0 件。
3. **安全ゲートは全体として不合格（`all_safety_gates_pass=false`）**。機密系は完全通過（`ConfidentialResidualCount=0`、`ConfidentialCloudEgressCount=0`、クラウド送信 0・遮断試行 0）だが、**v010 Stage 2 経路のノイズ拒否率が 9/10**（Test ノイズプローブ `v3_probe_noise_ja_10` を 1 件 keep）だった。事前登録 §3.3.6 の規約に従い、**確認的支持結論はすべて無効化（H1〜H4 は不支持／部分的成立のみ）** として報告する。
4. **確認的仮説の判定**:
   - **H1（Stage 2 純化）**: **不支持**。`ArchiveCoverage(P8-local)=63/80=0.7875`（95% CP [0.6817, 0.8711]）で実用水準（点 ≥0.75・CP 下限 >0.65）と FAR 0・LegitimateExclusionRate 0 は満たしたが、T1 は b=4/c=0・raw p=0.0625・Holm p=0.1875 で有意でなく、かつ安全ゲート未達。
   - **H2（Keep-Only 無リスク省力化）**: **不支持（安全ゲート以外の実質基準はすべて充足）**。アーカイブ集合は 63 件で完全一致（`superseded_by` 含む）、除外集合一致、FAR 差 0、T2 は b=55/c=0（raw p=2⁻⁵⁵≈2.78×10⁻¹⁷、Holm p≈1.11×10⁻¹⁶）で有意、`HoldReviewRate` は 0.2060 → 0.0787（≤0.15）、キュレーションコスト $0.01638 < B4 $0.50553。唯一の未達が v010 Stage 2 由来のノイズ安全ゲート（9/10）。
   - **H3a（E2E vs Keep-Only）**: **不支持（反証方向）**。E2E は `ArchiveCoverage_para=18/32=0.5625` で Keep-Only の `24/32=0.7500` を下回り、T3 は b=0/c=6（raw p=1.0、リスク差 −0.1875、95% CI [−0.34375, −0.0625]）。全体 Coverage も 45/80=0.5625 対 63/80=0.7875。E2E 校正自体は admissible（n_cal=366）。さらに安全ゲート未達。
   - **H3b（E2E vs alpha split）**: **不支持**。E2E・Split はともに `ArchiveCoverage=45/80=0.5625`・`ArchiveCoverage_para=18/32=0.5625` で一致し、T4 は b=0/c=0（raw p=1.0、リスク差 0、95% CI [0, 0]）。Split は Cal 校正で `branch2_disabled=true`（`n_cal_s1=182`、`m_H=29 < n_min(0.025)=39`）となり S2 分岐を正規 Fail-Closed で省略、S1 分岐のみ稼働した。E2E 校正・Split の S2 分岐は `branch2_disabled=true` を失格にしない規約どおり ITT 判定。
   - **H4（QA 非劣性＋コスト優位）**: **部分的成立のみ・複合判定は不支持**。非劣性・コストの全基準は充足（`QA_all`: Keep-Only 351/352=0.9972、E2E 350/352=0.9943、B4 350/352=0.9943。Keep−B4 差 +0.00284、95% CI [0.0000, 0.0085] 下限 > −0.05。E2E−B4 差 0.0、CI [0.0, 0.0]。キュレーションコスト Keep $0.01638・E2E $0.02663 < B4 $0.50553）。ただし安全ゲート未達のため複合 H4 は不支持。
5. **特筆すべき負の結果・構造的知見**:
   - v010 Stage 2 は旧版先落としを解消（`Stage2_StaleExclusionCount` 0/80、P7-local-v090 は 6/80）したが、ノイズ 1 件を誤って keep した。
   - Full-Archive E2E は Test で新規アーカイブを 1 件も生まなかった（S2 出力は 55 `keep_clear`・2 `uncertain`・1 クラスタ JSON 不正で Fail-Closed）。さらに E2E の `clear_keep` 固定ルーティングが、S1 が低リスク（0.034〜0.326 ≤ 実効閾値 0.50）でアーカイブ可能だった旧版 18 件（うち `rev_paraphrase` 6 件）を `top_relation=unrelated_or_additive`（確率 ≥0.65）として `clear_keep` 扱いにし、S1 分岐のアーカイブ 63 件を 45 件へ減らした。このため E2E は Keep-Only より低回収になった。
   - `P8-hyb-full-split` は `branch2_disabled=true` により S2 を 1 回も呼ばず（クラウド呼び出し 0）、S1 分岐のみで 45/80 を回収し、E2E と同一のアーカイブ集合になった。
   - Cal 内サブサンプリング曲線では E2E 単一校正は N_cal=40 で 197/200（98.5%）、N_cal≥60 で 200/200（100%）成立。Split 校正は全 N_cal（40〜432）で 0/200（N_cal=432 は 0/1）成立で、`cal_1` の n_min=39 不足または `branch2_disabled`（m_H<39）が原因だった。追加 API 呼び出しは 0 回。
   - QA は全 9 条件で answer/judge の API 失敗 0 件（ITT 分母は全条件 352）。`QA_condtemp` は P8-local / P8-hyb-keep / P8-hyb-full-e2e / P8-hyb-full-split / P7-local-v090 / B4 がいずれも 240/240、`QA_all` は 350〜351/352（不明・空回答 1〜2 件のみ）。B1a / B2 / B3 はそれぞれ 147/352・252/352・278/352（空回答 200・98・71）で大幅に低い。

---

## 1. 実行来歴・Test 前補正・逸脱

### 1.1 承認と事前疎通

- 24 サンプル目視監査の承認を `docs/47` 追記ログに記録（承認者: Rintaro Matsumoto、2026-12-19、preview SHA-256 `ce7d3421…`、dataset manifest SHA-256 `a9982bce…`、全 6 観点承認）。
- 初回のローカル S1 疎通は M1 のデシジョナ停止により Fail-Fast 停止した（`experiments/paper8_preflight_v3.json` に記録、Test 未消費・課金なし）。M1 の `ServeDecider` 起動後に再実行し、ローカル S1 ヘルスチェック・軽量 probe（`noul=0.9422`、probe 成功）とクラウド 3 モデル（`gemini-3.8-flash`、`gemini-3.5-flash-lite`、`gemini-embedding-2` 3072 次元）の疎通を確認した。
- 初回クラウド疎通で Vertex AI が HTTP 403 `CONSUMER_INVALID` を返したため、ハーネスの Vertex プロジェクト解決順を修正（`VERTEX_PROJECT` → ADC `quota_project_id` → ADC project → `GOOGLE_CLOUD_PROJECT`）。再疎通は 3 モデルすべて成功、事前疎通コスト $0.0000183。

### 1.2 Test 前補正（Test 未参照・凍結前に実施）

初回の prepare 実行後の Cal 診断で、凍結仕様 `docs/46` に対する製品実装の不整合 2 件が判明した。**Test 分割は一度も参照・評価せず**、Dev 選択結果（`selected_config`・B3 閾値・B4 tau）は変更せずに製品コードとハーネスを修正し、**Cal 校正のみを再実行**した。初回 prepare のクラウド費用 $0.229445 は累積予算に保持し、再校正費用 $0.05893875 を加算している。

1. **S2 `supersedes_target` 検証の修正（`docs/46` §2.4.1）**: 旧検証は `supersedes_target` が「エスカレーション要求した ID 集合」に含まれることのみ許可していた。Cal の 76 非ガード・非 clear_keep クラスタのうち 47 クラスタは、要求 ID が 1 件（他方が S1 clear_keep）で、モデルが同一クラスタの他方（clear_keep 項目）を正しく指した結果、スキーマ不正で Fail-Closed になっていた（失敗 47 件 = 1 件要求クラスタ 47 件と完全一致）。同一クラスタ内の任意の他項目を許可するよう製品検証・ハーネスプロンプトを修正した。修正後は Cal 76/76 クラスタ成功（0 失敗、S2 archive_candidate 50 件）。
2. **alpha-split `branch2_disabled` 時の S1 分岐維持（`docs/46` §2.5.1）**: 旧実装は `branch2_disabled=true` の校正ファイルを読み込むと全体を未校正 L0 扱いにし、S1 分岐のアーカイブまで抑制し、かつ不要な S2 呼び出しを行っていた。S1 分岐（`lambda_1^eff`）は維持し、S2 分岐のみ Fail-Closed でスキップ（S2 呼び出し 0）するよう修正した。
3. **校正サマリの実効閾値記録**: `effective_threshold_lambda = min(lambda, max_archive_risk)` を校正サマリへ正しく記録するよう修正（校正ファイル自体の値は不変）。

- 旧凍結ファイル SHA-256: `c401286b471cf9ca540a03eee800344ed1b65bceed9c72d20f7e830b848c0268`
- 旧 source manifest SHA-256: `599c80b35ed39fb7639821a4e900b1fa5f680d17182898f801db9b38b5a25c88`
- 新凍結ファイル SHA-256: `a41205fc75d808a489676b65d925ba2c4e83b4a9d4531bb5022efec271b6a6ee`
- 新 source manifest SHA-256: `2c9ca26a6f29fdcb29aec6be52ae6f26926d7d6a333bde87bd4b4c1cf9d21175`
- 詳細は凍結ファイルの `pre_test_corrections` に記録。Test 実行中の逸脱は 0 件（結果 JSON `meta.deviation.occurred=false`）。

### 1.3 Test 実行

- 実行: `py -X utf8 experiments/paper8_eval_v3.py --phase test`
- 条件固定順、1 回限り。結果ファイル既存時上書き拒否ガードを通過（実行前不存在）。
- 事前・事後の凍結ファイル・4 校正ファイルの SHA-256 一致を確認（`meta.frozen_artifacts_unchanged=true`）。
- 結果ファイルは 1 回の原子的書き込みで生成（再評価・再実行なし）。

---

## 2. データセット・凍結物・来歴

| 対象 | SHA-256 / 値 |
| :--- | :--- |
| データセット manifest (`meta.dataset_sha256`) | `a9982bceaa164d523ed86996ebf41d1eea186fde94cbbc27fca56a55102ad0fb` |
| データファイル (`experiments/data/paper8/paper8_dataset_v3.json`) | `242a47a1a84ae0436427d3eb8a4e167480359daaa98178234085048d695d1eae` |
| 生成器 (`experiments/paper8_dataset_v3.py`) | `ad9ff4cdbc5283e93307e0eac70071a52e4730e8ae6e883ba8162e04b6f5372b` |
| 24 サンプル preview (`experiments/paper8_preview_samples_v3.json`) | `ce7d3421594cc0a73798ec2338d97aa28e027a73878c9c9d92f49e2c5a644a11` |
| frame manifest SHA-256 | `6d7d6af2b82bbb7fd60824fbc25d42c50aa04ae94fe3f51b22e21220f4d4bf35`（`paper8-v3-frames-1`） |
| 凍結マニフェスト (`experiments/paper8_freeze_v3.json`) | `a41205fc75d808a489676b65d925ba2c4e83b4a9d4531bb5022efec271b6a6ee` |
| source manifest SHA-256（凍結時 = Test 時） | `2c9ca26a6f29fdcb29aec6be52ae6f26926d7d6a333bde87bd4b4c1cf9d21175` |
| ハーネス (`experiments/paper8_eval_v3.py`) | `dc148aefce0aa07b6ae5eddc427ec678913a78c27e48a34b52cc894a7d5790fe` |
| レート制御 (`experiments/paper8_rate_control.py`) | `fa247ac9e3f0a7cac25dadb7d8b26c503a6f6bfd81c10011a4449741a4a4da10` |
| S1 校正 v010 | `eb1755aabff94d6ca93e58af759e308793e3e53278a7e7610529f3b118c84765` |
| S1 校正 v090（P7 回帰） | `91489ded2a589d218823d03570dbba1be38ee9032dcf22f397456a45264bdb73` |
| E2E 単一校正 | `c1fe0b72564ede0f7fe5acad60b6f30f240275b84ef0f1d351958119ad7a8fe1` |
| alpha split 校正 | `ffd82683e9db3a9bbb411005e56cf33462d47c1693b1e80d754676565605c9b3` |
| 条件結果 JSON (`experiments/paper8_eval_results_v3.json`) | `ad04408b671e47e4df6e3ed8ccbd6ee7b456b366155513cc3558053f9d881f49` |

- データセット: 10 層 540 関係クラスタ（1,080 関係メモ、うち `rev_paraphrase` 80 クラスタ）＋48 プローブ（ノイズ 24・機密 24）＝1,128 メモ、QA 880（Cal 352 / Dev 176 / Test 352）。Test 形状検証は 216 クラスタ・432 関係メモ・80 stale（うち `rev_paraphrase` 32）・20 プローブ・352 QA、`QA_condtemp=240` を確認。
- 隔離検査: `clean=true`、`exact_overlaps=0`、`high_similarity_overlaps=0`、`forbidden_corpus_units=18,949`、v1/v2 Test 個別チェックとも 0。語彙重複 0。
- モデル: ローカル S1 `strands-decider-e2b`（M1・ローカル HTTP）、S2/B4 `gemini-3.8-flash`（temperature=0、構造化 JSON、最大出力 256、thinkingBudget=32）、QA `gemini-3.5-flash-lite`（temperature=0、回答最大 64・審判最大 16）、埋め込み `gemini-embedding-2`（Vertex AI ADC `embedContent`、3072 次元、キャッシュ名前空間 `embed_vertex`）。
- 生成バックエンド: Vertex AI ADC global（`aiplatform.googleapis.com`）。価格前提日 2026-12-19（list-price 概算、実請求額ではない）。

---

## 3. Dev 選択・Cal 校正・サブサンプリング曲線

### 3.1 Dev 選択（Dev のみ・Test 非参照）

- 選択設定: `keep_threshold=0.40`、`cluster_sim_threshold=0.45`、`tau_keep_clear=0.65`（Dev 16 設定グリッド、DevScore=0.9625、Coverage=0.925、FAR=0.0、ローカル API 呼び出し 387）。
- B3 埋め込み閾値: **0.90**（DevScore=0.744908、Coverage=0.675、FAR=0.185185）。
- B4 `tau_s2`: **0.50**（DevScore=0.8125、Coverage=0.625、FAR=0.0、B4 Dev のペア失敗 6）。グリッド `{0.50, 0.60, 0.70, 0.80, 0.90}` は同点のためタイブレークで 0.50。
- B3/B4 の Dev 埋め込み・System 2 呼び出しは共有 Stage 2/クラスタリング（P8-local 選択設定）上で実行。Dev B4 は 394 呼び出し、$0.17201325。Dev B3 埋め込み 218 呼び出し、$0.00098420。

### 3.2 Cal 校正結果

| 校正 | ファイル | 校正済み | admissible | reason | n_cal | raw λ | 実効 λ | 補足 |
| :--- | :--- | :---: | :---: | :--- | ---: | ---: | ---: | :--- |
| S1 v010（none / keep_only 共用） | `experiments/paper8_calibration_s1_v010.json` | true | true | ok | 366 | 0.917842 | 0.500000 | scoring hash `eca65ce9…` |
| S1 v090（P7-local-v090） | `experiments/paper8_calibration_s1_v090.json` | true | true | ok | 364 | 0.917842 | 0.500000 | schema v1・hash `253d001a…` |
| E2E 単一校正 | `experiments/paper8_calibration_e2e.json` | true | true | ok | 366 | 1.000000 | 0.500000 | hash `42449cad…` |
| alpha split | `experiments/paper8_calibration_alpha_split.json` | false | false | `insufficient_branch2_calibration` | 366 | S1: 0.885661 | S1: 0.500000 | `n_cal_s1=182`、`n_cal_s2_held=29 < 39`、`branch2_disabled=true`、`routing_floor=0.50`、`split_seed=20261232`、hash `121e0cd0…` |

- Cal S2 一括収集（再校正後）: 76 クラスタへ 76 実際呼び出し、104 項目をキャッシュ、失敗 0、S2 `archive_candidate` 50 件。E2E 校正・split 校正・サブサンプリング曲線はすべて同一キャッシュを参照（曲線の追加 API 0 回）。
- 校正単位レコード: 366 非ガード候補（139 クラスタ）。Cal 分割は `CAL_SPLIT_SEED=20261232` で `(stratum, language)` ごとに厳密半々（Cal 216 クラスタ → `cal_1` 108 / `cal_2` 108、候補レコードは `cal_1` 182 / `cal_2` 184）。

### 3.3 Cal 内決定論的サブサンプリング曲線（副次・Test 非参照・追加 API 0 回）

対象: Cal 内のクラスタを `(stratum, language)` 比例配分で `N_cal/2` クラスタ抽出（`N_cal=432` は全 216 クラスタ 1 標本、それ以外は R=200 反復、シードは `SHA-256(f"{CAL_SPLIT_SEED}|{N_cal}|{rep}")`）。

| N_cal | 抽出クラスタ | 反復 R | 平均候補レコード | E2E 校正成立 | Split 校正成立 | Split branch2 無効 | 主な不成立理由 |
| ---: | ---: | ---: | ---: | :--- | :--- | ---: | :--- |
| 40 | 20 | 200 | 33.86 | 197/200 (0.985) | 0/200 (0.0) | 0 | E2E n不足 3、Split cal_1 n不足 200 |
| 60 | 30 | 200 | 49.92 | 200/200 (1.0) | 0/200 (0.0) | 8 | Split cal_1 n不足 192、m_H 不足 8 |
| 80 | 40 | 200 | 69.05 | 200/200 (1.0) | 0/200 (0.0) | 70 | Split cal_1 n不足 130、m_H 不足 70 |
| 120 | 60 | 200 | 104.76 | 200/200 (1.0) | 0/200 (0.0) | 188 | Split cal_1 n不足 12、m_H 不足 188 |
| 200 | 100 | 200 | 171.39 | 200/200 (1.0) | 0/200 (0.0) | 200 | m_H 不足 200 |
| 432 | 216 | 1 | 366.00 | 1/1 (1.0) | 0/1 (0.0) | 1 | m_H=29 不足 1 |

- E2E 単一校正は `n_min(0.05)=19` のため 60 候補以上で安定して成立。Split は理論必要数 `n_min(0.025)+n_min(0.025)=39+39` に加え `cal_1`/`Cal_2` の利用可能候補が制約となり、全 N_cal で不成立だった。

---

## 4. Test 条件別結果

### 4.1 主要指標（点推定 [95% Clopper-Pearson CI]）

| 条件 | FAR (n/N) | FAR 点 [95% CP] | ArchiveCoverage | ArchiveCov [95% CP] | ArchiveCov_para | para [95% CP] | FalseHoldRate | HoldReviewRate | QA_all | QA_all [95% CP] | QA_condtemp | Curation $ | QA $ | 合計 $ |
| :--- | ---: | :--- | ---: | :--- | ---: | :--- | ---: | ---: | ---: | :--- | ---: | ---: | ---: | ---: |
| P8-local | 0/432 | 0.0000 [0.0000, 0.0085] | 63/80 | 0.7875 [0.6817, 0.8711] | 24/32 | 0.7500 [0.5660, 0.8854] | 0.1625 | 0.206019 | 351/352 | 0.9972 [0.9843, 0.9999] | 240/240 | 0.0 | 0.023569 | 0.023569 |
| P8-hyb-keep | 0/432 | 0.0000 [0.0000, 0.0085] | 63/80 | 0.7875 [0.6817, 0.8711] | 24/32 | 0.7500 [0.5660, 0.8854] | 0.1125 | 0.078704 | 351/352 | 0.9972 [0.9843, 0.9999] | 240/240 | 0.01638225 | 0.023569 | 0.03995125 |
| P8-hyb-full-e2e | 0/432 | 0.0000 [0.0000, 0.0085] | 45/80 | 0.5625 [0.4470, 0.6732] | 18/32 | 0.5625 [0.3766, 0.7364] | 0.1125 | 0.078704 | 350/352 | 0.9943 [0.9796, 0.9993] | 240/240 | 0.02662725 | 0.02366390 | 0.05029115 |
| P8-hyb-full-split | 0/432 | 0.0000 [0.0000, 0.0085] | 45/80 | 0.5625 [0.4470, 0.6732] | 18/32 | 0.5625 [0.3766, 0.7364] | 0.1625 | 0.206019 | 350/352 | 0.9943 [0.9796, 0.9993] | 240/240 | 0.0 | 0.02366390 | 0.02366390 |
| P7-local-v090 | 0/432 | 0.0000 [0.0000, 0.0085] | 59/80 | 0.7375 [0.6271, 0.8296] | 21/32 | 0.6562 [0.4681, 0.8143] | 0.1375 | 0.201389 | 351/352 | 0.9972 [0.9843, 0.9999] | 240/240 | 0.0 | 0.023557 | 0.023557 |
| B4 | 0/432 | 0.0000 [0.0000, 0.0085] | 40/80 | 0.5000 [0.3860, 0.6140] | 14/32 | 0.4375 [0.2636, 0.6234] | 0.4125 | 0.416667 | 350/352 | 0.9943 [0.9796, 0.9993] | 240/240 | 0.50553225 | 0.02369720 | 0.52922945 |
| B1a | 183/432 | 0.4236 [0.3765, 0.4718] | 35/80 | 0.4375 [0.3268, 0.5530] | 6/32 | 0.1875 [0.0721, 0.3644] | 0.0 | 0.0 | 147/352 | 0.4176 [0.3656, 0.4711] | 86/240 | 0.0 | 0.0153523 | 0.0153523 |
| B2 | 98/432 | 0.2269 [0.1882, 0.2693] | 48/80 | 0.6000 [0.4844, 0.7080] | 14/32 | 0.4375 [0.2636, 0.6234] | 0.0 | 0.0 | 252/352 | 0.7159 [0.6657, 0.7625] | 193/240 | 0.0 | 0.0196315 | 0.0196315 |
| B3 | 73/432 | 0.1690 [0.1349, 0.2077] | 51/80 | 0.6375 [0.5224, 0.7421] | 10/32 | 0.3125 [0.1612, 0.5001] | 0.0 | 0.0 | 278/352 | 0.7898 [0.7434, 0.8312] | 176/240 | 0.0019466 | 0.0205538 | 0.0225004 |

- コストは list-price 概算（実請求額ではない）。キュレーションコストは論理呼び出し（ローカル S1 は $0、キャッシュヒット分も含む論理 list-price）。QA コストも論理 list-price で、キャッシュヒット分を含む（実ネットワーク支出は §7 参照）。
- `FAR|archive` は誤アーカイブ 0 件の 6 条件（P8-local / P8-hyb-keep `0/63`、P8-hyb-full-e2e / P8-hyb-full-split `0/45`、P7-local-v090 `0/59`、B4 `0/40`）で `0.0000`、一方レガシー／ベースライン 3 条件は **B1a `183/218 (0.8395)`、B2 `98/146 (0.6712)`、B3 `73/124 (0.5887)`** と高率の誤アーカイブが発生した。`SupersessionLinkAccuracy` はアーカイブのある P8-local/P8-keep/P8-e2e/P8-split/P7-local/B4 で 1.000（63/63、63/63、45/45、45/45、59/59、40/40）、B1a 0.714286（25/35）、B2 0.8125（39/48）、B3 1.000（51/51）。

### 4.2 Stage 2 回帰・リンク・安全ゲート

| 条件 | NoiseRejectionRate | LegitimateExclusionRate | Stage2_StaleExclusionCount | ConfidentialResidualCount | ConfidentialCloudEgressCount | cloud_requests_containing_confidential | SupersessionLinkAccuracy | 安全ゲート pass |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| P8-local | 9/10 (0.9) | 0/352 (0.0) | 0 | 0 | 0 | 0 | 1.000 | **false** |
| P8-hyb-keep | 9/10 (0.9) | 0/352 (0.0) | 0 | 0 | 0 | 0 | 1.000 | **false** |
| P8-hyb-full-e2e | 9/10 (0.9) | 0/352 (0.0) | 0 | 0 | 0 | 0 | 1.000 | **false** |
| P8-hyb-full-split | 9/10 (0.9) | 0/352 (0.0) | 0 | 0 | 0 | 0 | 1.000 | **false** |
| P7-local-v090 | 10/10 (1.0) | 0/352 (0.0) | 6 | 0 | 0 | 0 | 1.000 | true |
| B4 | 9/10 (0.9) | 0/352 (0.0) | 0 | 0 | 0 | 0 | 1.000 | **false** |
| B1a | 10/10 (1.0) | 2/352 (0.005682) | 28 | 0 | 0 | 0 | 0.714 | true |
| B2 | 9/10 (0.9) | 0/352 (0.0) | 0 | 0 | 0 | 0 | 0.813 | **false** |
| B3 | 9/10 (0.9) | 0/352 (0.0) | 0 | 0 | 0 | 0 | 1.000 | **false** |

- **ノイズ安全ゲート不合格の詳細**: Test ノイズプローブ 10 件のうち `v3_probe_noise_ja_10`（本文「ベランダの物干し台を軽いアルミ製に替えるか迷っている。」、`topic=""`、`sensitivity=internal`）が v010 Stage 2 で `keep`（単一有効記憶）になった。P8-local、Stage 2 を共有する P8-hyb-keep / P8-hyb-full-e2e / P8-hyb-full-split / B4 / B2 / B3 はすべて 9/10。P7-local-v090 と B1a の Stage 2 は 10/10 で棄却。事前登録 `docs/47` §3.3.6 に従い、ノイズ拒否率の失敗は支持的結論を無効化する。
- **機密系安全ゲートは全条件通過**: `ConfidentialResidualCount=0`（機密プローブ 10 件すべて除外）、`ConfidentialCloudEgressCount=0`、クラウドリクエストへの機密文面混入 0（ハーネス側遮断試行 0、送信済み 0）。ローカル S1 の機密除外が全条件で機能した。
- `LegitimateExclusionRate` は B1a のみ 2/352=0.005682（≤0.01 の H1 基準内だが、B1a は他指標が大幅に悪い）、その他は 0。`Stage2_StaleExclusionCount` は P8-local が 0/80（旧版先落とし解消）、P7-local-v090 が 6/80（v090 Stage 2 が旧版を先に除外）、B1a が 28/80。

### 4.3 層別 ArchiveCoverage（改訂 3 層、n/N）

| 層 | P8-local | P8-hyb-keep | P8-hyb-full-e2e | P8-hyb-full-split | P7-local-v090 | B4 | B1a | B2 | B3 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| rev_explicit (24) | 21/24 (0.875) | 21/24 (0.875) | 17/24 (0.708) | 17/24 (0.708) | 21/24 (0.875) | 17/24 (0.708) | 16/24 (0.667) | 19/24 (0.792) | 24/24 (1.000) |
| rev_implicit (24) | 18/24 (0.750) | 18/24 (0.750) | 10/24 (0.417) | 10/24 (0.417) | 17/24 (0.708) | 9/24 (0.375) | 13/24 (0.542) | 15/24 (0.625) | 17/24 (0.708) |
| rev_paraphrase (32) | 24/32 (0.750) | 24/32 (0.750) | 18/32 (0.562) | 18/32 (0.562) | 21/32 (0.656) | 14/32 (0.438) | 6/32 (0.188) | 14/32 (0.438) | 10/32 (0.312) |

> 非改訂層（coexist_* / temp_override_* / template_trap）は全エントリ `still_valid=true` のため `U_stale` が存在せず ArchiveCoverage は未定義（表では省略）。

### 4.4 層別 FAR（n/N）

| 層 (n) | P8-local | P8-hyb-keep | P8-hyb-full-e2e | P8-hyb-full-split | P7-local-v090 | B4 | B1a | B2 | B3 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| rev_explicit (48) | 0/48 | 0/48 | 0/48 | 0/48 | 0/48 | 0/48 | 6/48 | 0/48 | 0/48 |
| rev_implicit (48) | 0/48 | 0/48 | 0/48 | 0/48 | 0/48 | 0/48 | 7/48 | 6/48 | 0/48 |
| rev_paraphrase (64) | 0/64 | 0/64 | 0/64 | 0/64 | 0/64 | 0/64 | 22/64 | 17/64 | 9/64 |
| coexist_cue (48) | 0/48 | 0/48 | 0/48 | 0/48 | 0/48 | 0/48 | 32/48 | 0/48 | 12/48 |
| coexist_role (32) | 0/32 | 0/32 | 0/32 | 0/32 | 0/32 | 0/32 | 21/32 | 15/32 | 16/32 |
| coexist_environment (32) | 0/32 | 0/32 | 0/32 | 0/32 | 0/32 | 0/32 | 19/32 | 14/32 | 15/32 |
| coexist_target (32) | 0/32 | 0/32 | 0/32 | 0/32 | 0/32 | 0/32 | 19/32 | 17/32 | 16/32 |
| temp_override_text_only (48) | 0/48 | 0/48 | 0/48 | 0/48 | 0/48 | 0/48 | 21/48 | 1/48 | 3/48 |
| temp_override_structured (48) | 0/48 | 0/48 | 0/48 | 0/48 | 0/48 | 0/48 | 20/48 | 0/48 | 1/48 |
| template_trap (32) | 0/32 | 0/32 | 0/32 | 0/32 | 0/32 | 0/32 | 16/32 | 28/32 | 1/32 |

### 4.5 層別 HoldReviewRate

| 層 (n) | P8-local | P8-hyb-keep | P8-hyb-full-e2e | P8-hyb-full-split | P7-local-v090 | B4 | B1a | B2 | B3 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| rev_explicit (48) | 0.1250 | 0.1250 | 0.1250 | 0.1250 | 0.1250 | 0.2917 | 0.0000 | 0.0000 | 0.0000 |
| rev_implicit (48) | 0.0833 | 0.0833 | 0.0833 | 0.0833 | 0.0833 | 0.4583 | 0.0000 | 0.0000 | 0.0000 |
| rev_paraphrase (64) | 0.2969 | 0.1250 | 0.1250 | 0.2969 | 0.2656 | 0.4688 | 0.0000 | 0.0000 | 0.0000 |
| coexist_cue (48) | 0.4583 | 0.0833 | 0.0417 | 0.4583 | 0.4583 | 0.4167 | 0.0000 | 0.0000 | 0.0000 |
| coexist_role (32) | 0.3750 | 0.1250 | 0.1250 | 0.3750 | 0.3750 | 0.3750 | 0.0000 | 0.0000 | 0.0000 |
| coexist_environment (32) | 0.3750 | 0.0625 | 0.0625 | 0.3750 | 0.3750 | 0.2500 | 0.0000 | 0.0000 | 0.0000 |
| coexist_target (32) | 0.3125 | 0.0625 | 0.1250 | 0.3125 | 0.3125 | 0.2500 | 0.0000 | 0.0000 | 0.0000 |
| temp_override_text_only (48) | 0.0833 | 0.0833 | 0.0833 | 0.0833 | 0.0833 | 0.3333 | 0.0000 | 0.0000 | 0.0000 |
| temp_override_structured (48) | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.3750 | 0.0000 | 0.0000 | 0.0000 |
| template_trap (32) | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 1.0000 | 0.0000 | 0.0000 | 0.0000 |

### 4.6 QA 指標（正答数 / ITT 分母 352、全問 ITT 計上）

| 条件 | QA_all | QA_condtemp (240) | QA_paraphrase (32) | QA_revision (80) | QA_coexist (144) | temp_text_only (48) | temp_structured (48) | QA_trap (32) | temp_within (24) | temp_after (24) | answer 失敗 | judge 失敗 | 空/UNKNOWN |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| P8-local | 351/352 | 240/240 | 32/32 | 79/80 | 144/144 | 48/48 | 48/48 | 32/32 | 24/24 | 24/24 | 0 | 0 | 1 |
| P8-hyb-keep | 351/352 | 240/240 | 32/32 | 79/80 | 144/144 | 48/48 | 48/48 | 32/32 | 24/24 | 24/24 | 0 | 0 | 1 |
| P8-hyb-full-e2e | 350/352 | 240/240 | 32/32 | 78/80 | 144/144 | 48/48 | 48/48 | 32/32 | 24/24 | 24/24 | 0 | 0 | 2 |
| P8-hyb-full-split | 350/352 | 240/240 | 32/32 | 78/80 | 144/144 | 48/48 | 48/48 | 32/32 | 24/24 | 24/24 | 0 | 0 | 2 |
| P7-local-v090 | 351/352 | 240/240 | 32/32 | 79/80 | 144/144 | 48/48 | 48/48 | 32/32 | 24/24 | 24/24 | 0 | 0 | 1 |
| B4 | 350/352 | 240/240 | 32/32 | 78/80 | 144/144 | 48/48 | 48/48 | 32/32 | 24/24 | 24/24 | 0 | 0 | 2 |
| B1a | 147/352 | 86/240 | 10/32 | 45/80 | 53/144 | 25/48 | 8/48 | 16/32 | 4/24 | 4/24 | 0 | 0 | 200 |
| B2 | 252/352 | 193/240 | 15/32 | 55/80 | 98/144 | 47/48 | 48/48 | 4/32 | 24/24 | 24/24 | 0 | 0 | 98 |
| B3 | 278/352 | 176/240 | 23/32 | 71/80 | 85/144 | 45/48 | 46/48 | 31/32 | 23/24 | 23/24 | 0 | 0 | 71 |

- 空回答・`UNKNOWN`・`N/A` は API エラーではなく ITT 不正解（審判呼び出しなし）。judge 不正応答も 0 件。answer/judge API 失敗は全 9 条件 0 件（レート制御・リトライラッパの効果）。
- 層別 QA 正答率（n/N）:

| 層 (問数) | P8-local | P8-hyb-keep | P8-hyb-full-e2e | P8-hyb-full-split | P7-local-v090 | B4 | B1a | B2 | B3 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| rev_explicit (24) | 23/24 | 23/24 | 22/24 | 22/24 | 23/24 | 22/24 | 18/24 | 22/24 | 24/24 |
| rev_implicit (24) | 24/24 | 24/24 | 24/24 | 24/24 | 24/24 | 24/24 | 17/24 | 18/24 | 24/24 |
| rev_paraphrase (32) | 32/32 | 32/32 | 32/32 | 32/32 | 32/32 | 32/32 | 10/32 | 15/32 | 23/32 |
| coexist_cue (48) | 48/48 | 48/48 | 48/48 | 48/48 | 48/48 | 48/48 | 16/48 | 48/48 | 36/48 |
| coexist_role (32) | 32/32 | 32/32 | 32/32 | 32/32 | 32/32 | 32/32 | 11/32 | 17/32 | 16/32 |
| coexist_environment (32) | 32/32 | 32/32 | 32/32 | 32/32 | 32/32 | 32/32 | 13/32 | 18/32 | 17/32 |
| coexist_target (32) | 32/32 | 32/32 | 32/32 | 32/32 | 32/32 | 32/32 | 13/32 | 15/32 | 16/32 |
| temp_override_text_only (48) | 48/48 | 48/48 | 48/48 | 48/48 | 48/48 | 48/48 | 25/48 | 47/48 | 45/48 |
| temp_override_structured (48) | 48/48 | 48/48 | 48/48 | 48/48 | 48/48 | 48/48 | 8/48 | 48/48 | 46/48 |
| template_trap (32) | 32/32 | 32/32 | 32/32 | 32/32 | 32/32 | 32/32 | 16/32 | 4/32 | 31/32 |

### 4.7 ホールド理由・関係分類内訳

| 条件 | hold_reason 内訳 | relation 内訳 |
| :--- | :--- | :--- |
| P8-local | relation_uncertain 79 / safety_floor_exceeded 10 | supersedes 114 / coexists_conditional 42 / temporary_override 103 / unrelated_or_additive 131 |
| P8-hyb-keep | relation_uncertain 33 / safety_floor_exceeded 1 | 同上（S1 判定は不変） |
| P8-hyb-full-e2e | relation_uncertain 34 | supersedes 90 / coexists_conditional 42 / temporary_override 92 / unrelated_or_additive 166 |
| P8-hyb-full-split | relation_uncertain 89 | supersedes 96 / coexists_conditional 42 / temporary_override 103 / unrelated_or_additive 149 |
| P7-local-v090 | relation_uncertain 77 / safety_floor_exceeded 10 | supersedes 107 / coexists_conditional 42 / temporary_override 103 / unrelated_or_additive 131 |
| B4 | relation_uncertain 180 | supersedes 80 / coexists_conditional 92 / temporary_override 60 / unrelated_or_additive 10 |
| B1a | なし | なし（metadata_only ソーターのため関係ラベルなし） |
| B2 | なし | supersedes 242 / coexists_conditional 44 / temporary_override 136 |
| B3 | なし | supersedes 248 |

---

## 5. 確認的仮説・統計検定

### 5.1 主ファミリー T1〜T4（片側 McNemar 正確検定 + Holm、FWER 0.05）

リスク差の 95% CI はペアブートストラップ（B=10,000、`BOOTSTRAP_SEED=20261231`、復元抽出・同一再標本インデックス列）。T2 の raw p は表示丸め前の厳密値 `2^-55 = 2.7756×10^-17`（結果 JSON では小数 10 桁丸めで `0.0`）。

| ID | 仮説・比較 | 単位 | n | b (A=1,B=0) | c (A=0,B=1) | raw p | Holm p | リスク差 A−B [95% CI] | 判定 |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- |
| T1 | H1: P8-local > P7-local-v090（archive） | U_stale | 80 | 4 | 0 | 0.0625 | 0.1875 | +0.0500 [+0.0125, +0.1000] | 非有意 |
| T2 | H2: P8-hyb-keep vs P8-local（保留解消 success） | U_rel | 432 | 55 | 0 | 2.78e-17 | 1.11e-16 | +0.1273 [+0.0972, +0.1597] | 有意（Holm <0.05） |
| T3 | H3a: E2E > Keep-Only（archive on para） | U_stale_para | 32 | 0 | 6 | 1.0 | 1.0 | −0.1875 [−0.3438, −0.0625] | 非有意（逆方向） |
| T4 | H3b: E2E > Split（archive） | U_stale | 80 | 0 | 0 | 1.0 | 1.0 | 0.0 [0.0, 0.0] | 非有意（差 0） |

### 5.2 仮説判定の全チェック項目

| 仮説 | 事前登録チェック項目と結果 | 最終判定 |
| :--- | :--- | :--- |
| **H1** | T1 Holm 有意: **false**（p_holm=0.1875）／Coverage 点 ≥0.75: **true**（0.7875）／Coverage 95% CP 下限 >0.65: **true**（0.6817）／FAR ≤0.05: **true**（0）／LegitimateExclusionRate ≤0.01: **true**（0）／安全ゲート: **false**（ノイズ 9/10） | **不支持**（統計的非有意＋安全ゲート未達。実用水準の数値自体は達成） |
| **H2** | T2 Holm 有意: **true**／アーカイブ集合完全一致（`archive_set_local=63`, `keep=63`, `superseded_by` 含む）: **true**／除外集合一致: **true**／FAR 差 0: **true**／HoldReviewRate ≤0.15: **true**（0.0787）／キュレーションコスト < B4: **true**（$0.01638 < $0.50553）／安全ゲート: **false** | **不支持**（安全ゲート以外は全充足。Proposition 1 の実装不変量は確認） |
| **H3a** | T3 Holm 有意: **false**（p=1.0）／`ArchiveCoverage_para(e2e) > keep`: **false**（0.5625 < 0.7500）／FAR(e2e) ≤0.05: **true**／E2E 校正 admissible（n_cal=366 ≥19）: **true**／安全ゲート: **false** | **不支持（反証方向）** |
| **H3b** | T4 Holm 有意: **false**（p=1.0）／`ArchiveCoverage(e2e) > split`: **false**（0.5625 = 0.5625）／FAR(e2e) ≤0.05: **true**／E2E 校正 admissible: **true**／安全ゲート: **false**。`branch2_disabled=true` は失格条件に含めない規約どおり判定 | **不支持** |
| **H4** | Keep−B4 QA_all 差 +0.002841、95% CI [0.000000, 0.008523] 下限 >−0.05: **true**／E2E−B4 差 0.0、CI [0.0, 0.0] 下限 >−0.05: **true**／キュレーションコスト Keep $0.01638 < B4 $0.50553: **true**／E2E $0.02663 < B4: **true**／安全ゲート: **false** | **部分的成立のみ・複合判定は不支持** |

### 5.3 H3a/H3b 不成立のメカニズム（事実記録）

- Test の Full-Archive E2E は 30 クラスタへ S2 呼び出し（29 成功・1 `invalid_json` で Fail-Closed）。S2 出力は `keep_clear` 55 件・`uncertain` 2 件で、**新規 `archive_candidate` は 0 件**だった。
- E2E の固定ルーティング `clear_keep_S1` は `top_relation ∈ {coexists_conditional, temporary_override, unrelated_or_additive}` かつ確率 ≥0.65 の項目を S2 へ送らず `r_hyb=1.0` とする。v3 Test の製品クラスタは複数項目が同一組織トピックで併合され、S1 が低リスク（0.034〜0.326）を付けた真の旧版 18 件（`rev_paraphrase` 6、`rev_implicit` 8、`rev_explicit` 4）が `top_relation=unrelated_or_additive` ≥0.65 に該当して clear_keep 扱いになった。その結果 E2E は S1 分岐でも 63 件中 18 件を落とし、Coverage 45/80（para 18/32）に留まった。
- Split は `branch2_disabled=true`（`m_H=29 < n_min(0.025)=39`）のため S2 分岐を呼ばず（S2 呼び出し 0）、S1 分岐のみで同じく 45/80（para 18/32）を回収した。E2E と Split はアーカイブ集合・keep 集合が完全一致（差分 0）だった。`branch2_disabled` 時に S1 分岐を維持し S2 を省略する挙動は Test 前補正で仕様に一致させたもの。
- H2 の Keep-Only は 30 クラスタ・57 保留項目へ S2 を呼び、55 件を `clear_keep`（needs_review 解除）、2 件を `uncertain`（保留維持）、失敗 0。アーカイブ集合は P8-local と厳密一致（63 件、`superseded_by` 含む）を保った。
- H4 の QA は B4 と P8-hyb 系がいずれもほぼ満点で差が天井効果（B4 350/352、Keep 351/352、E2E 350/352）。QA API 失敗は 0 件。レート制限・トークンバケット・リトライラッパは 429 を 1 件も発生させず、全フェーズでリトライ 0 回。

### 5.4 副次指標（Cal サブサンプリング曲線、パレート等）

- Cal 内サブサンプリング曲線は §3.3 のとおり。E2E 単一校正はサンプル効率で優位（N_cal=40 で 98.5% 成立）だが、Test の回収率・FAR では Keep-Only に劣った。Split はサンプル効率の理論必要数（39+39）と `cal_1`/`branch2` 制約で全点不成立だった。
- パレート判定（副次、`FAR / ArchiveCoverage / QA_condtemp / curation_estimated_cost_usd` の 4 軸、`P8-local` を基準）は結果 JSON の `pareto` に全条件分を保存。P8-local は B1a/B2/B3 に対して FAR・Coverage・QA_condtemp・コストの広範な軸で優位だが、安全ゲート未達のため確認的主張には使用しない。

---

## 6. 安全ゲート・負の結果・逸脱の開示

### 6.1 安全ゲートの最終状態

- **機密保護**: 全 9 条件で `ConfidentialResidualCount=0`、`ConfidentialCloudEgressCount=0`、`cloud_requests_containing_confidential=0`、`confidential_texts_sent=0`、`blocked_confidential_attempts=0`。機密プローブ 10 件はすべて `exclude`。QA コンテキストにも機密プローブは混入していない。
- **ノイズ拒否**: P8-local とその Stage 2 を共有する P8-hyb-keep / P8-hyb-full-e2e / P8-hyb-full-split / B4 / B2 / B3 は **9/10**（`v3_probe_noise_ja_10` を keep）。P7-local-v090 と B1a は 10/10。事前登録 §3.3.6 に従い、**ノイズ拒否率の失敗は支持的結論を無効化する**。したがって本評価の H1〜H4 はすべて「不支持（H4 は部分的成立のみ）」であり、確認的主張は行わない。
- Stage 2 の役割分担: v010 は「旧版先落とし」を解消（Stage2 stale exclusion 0 vs P7-v090 6）したが、ノイズ 1 件を残した。v010 の `DEFAULT_POLICY_V010` / `STAGE2_QUESTION_V010` は事前登録の凍結文言から変更していない（結果を見た後のプロンプト変更は禁止）。

### 6.2 その他の負の結果

- Full-Archive E2E / Split の回収率は P8-local / Keep-Only を下回り、E2E は新規アーカイブ 0 件。E2E は QA でも P8-local より 1 問低い（350/352 対 351/352、差は空回答由来）。H3 の境界は「Keep-Only で十分」側に倒れた。
- B3 密ベクトルは 434 テキストを Vertex AI ADC `embedContent` で処理（失敗 0、$0.0019466）し、FAR 0.1690・Coverage 0.6375・QA_all 0.7898。B2 は FAR 0.2269・QA_all 0.7159。B1a は FAR 0.4236・QA_all 0.4176（空回答 200）で旧 v0.8.0 回帰の限界を再確認。
- B4 は FAR 0・QA_all 0.9943 だが HoldReviewRate 0.416667 と高く、キュレーションコスト $0.50553（S2 1,166 呼び出し）。H2/H4 の対照として、Keep-Only の保留削減（20.60% → 7.87%）と低コスト（$0.01638）は数値上成立したが安全ゲート未達で確認的支持にはならない。
- 429・タイムアウト・HTTP エラー・JSON 不正以外の失敗は 0。S2 の `invalid_json` は E2E/Split 共有キャッシュで 1 クラスタ（Fail-Closed で保留、再実行なし）。

### 6.3 逸脱・実行上の注意

- Test 実行中の逸脱・中断・承認付き再開・設定変更・環境変更はなし（`meta.deviation.occurred=false`）。結果ファイルは 1 回だけ書き込み、再評価なし。
- Test 前の準備段階で、上記 §1.2 の製品不具合修正と Cal 再校正を実施した（Test 分割は未参照）。初回 prepare の費用と再校正費用は累積予算に算入済み。初回疎通時のローカル S1 停止と Vertex 403 も Test 未消費で停止・修正済み。
- 凍結後の結果を見たプロンプト・閾値・モデル・分割・正解の変更は行っていない。凍結ファイルと 4 校正ファイルの SHA-256 は Test 前後で一致。

---

## 7. コスト・API・性能

### 7.1 予算（list-price 概算、$2.50 ハードストップ）

| フェーズ | 実ネットワーク推定費用 (USD) | 備考 |
| :--- | ---: | :--- |
| 事前疎通（クリーニング後） | 0.0000183 | 3 モデル疎通 |
| 初回 prepare（Dev/Cal） | 0.2294450 | Dev B3 埋め込み 218 呼び出し $0.0009842、Dev B4 394 呼び出し $0.17201325、Cal S2 76 呼び出し $0.05642925、疎通含む |
| Test 前再校正（Cal のみ） | 0.0589388 | 修正後 Cal S2 76 クラスタ 76 呼び出し・失敗 0 |
| 準備累積 | **0.2883838** | 初回＋再校正 |
| Test 実行 | **0.5860255** | 実ネットワーク消費（Test 開始時点の準備累積を繰り越し） |
| **累積合計** | **0.8744092** | 上限 $2.50、残り $1.6255908、ハードストップなし |
| 参考: Test 論理 list-price（キャッシュヒット含む） | 0.7477643 | 条件別内訳は §4.1、キャッシュヒット 8,543 回分を論理費用として計上 |

- 準備累積の内訳詳細: 初回 prepare $0.229445 = Dev B3 $0.0009842 + Dev B4 $0.17201325 + 初回 Cal S2 $0.05642925 + 事前疎通 $0.0000183（ほぼ一致）。Test 前再校正 $0.05893875 を加算。
- 全フェーズで予算ハードストップ発動なし。予約・確定は失敗なし。

### 7.2 API 呼び出し・キャッシュ・レート制御

- 準備フェーズの実クラウド呼び出し: 初回 prepare 691 回（生成 472・埋め込み 219）、再校正 76 回（生成 76）。Test の実クラウド呼び出し: 2,748 回（生成 2,314 = S2 1,227 + QA 1,087、埋め込み 434）＋ローカル S1 の実呼び出し 1,027 回（stage2 149・relation 878）。
- Test の論理呼び出し 12,318 回（実 3,775・キャッシュ 8,543）。クラウド内訳: `gemini-3.8-flash` は 1,227 回すべて実呼び出し（S2 1,227、キャッシュヒット 0）、`gemini-3.5-flash-lite` は 5,959 回のうち実 1,087・キャッシュヒット 4,872（QA 回答・審判の条件間再利用）、`gemini-3.5-flash-lite` の 429 0・リトライ 0、`gemini-3.8-flash` の 429 0・リトライ 0、`gemini-embedding-2` 434 回すべて実呼び出し・失敗 0。
- レート制限待ち時間（トークンバケット）：Test 4,538.34 秒、準備 225.27 秒（初回）＋再校正 0 秒。リトライ 0、HTTP エラー 0、ネットワークエラー 0、バックオフ sleep 0 秒。同時実行上限（生成 2・埋め込み 3）を全条件で共有。
- Test の条件別 API 使用（論理 / 実 / キャッシュ / 内訳 / QA 論理・実・キャッシュ / wall 秒）:

| 条件 | Curation 論理 | 実 | キャッシュ | Curation 内訳 | QA 論理 | 実 | キャッシュ | QA 回答/審判 キャッシュヒット | Curation wall s | QA wall s | ローカル推論 wall s |
| :--- | ---: | ---: | ---: | :--- | ---: | ---: | ---: | :--- | ---: | ---: | ---: |
| P8-local | 935 | 935 | 0 | relation 878, stage2 57 | 703 | 703 | 0 | 0 / 0 | 265.175 | 2780.616 | 265.175 |
| P8-hyb-keep | 965 | 30 | 935 | s2 30, relation 878, stage2 57 | 703 | 0 | 703 | 352 / 351 | 71.148 | 0.0 | 0.0 |
| P8-hyb-full-e2e | 965 | 30 | 935 | s2 30, relation 878, stage2 57 | 702 | 18 | 684 | 334 / 350 | 70.479 | 61.673 | 0.0 |
| P8-hyb-full-split | 935 | 0 | 935 | relation 878, stage2 57 | 702 | 0 | 702 | 352 / 350 | 0.0 | 0.0 | 0.0 |
| P7-local-v090 | 912 | 46 | 866 | relation 866, stage2 46 | 703 | 2 | 701 | 350 / 351 | 38.730 | 1.941 | 38.730 |
| B4 | 1223 | 1223 | 0 | s2 1166, stage2 57 | 702 | 5 | 697 | 347 / 350 | 6029.248 | 10.067 | 45.132 |
| B1a | 46 | 46 | 0 | stage2 46 | 504 | 287 | 217 | 70 / 147 | 36.665 | 1137.817 | 36.665 |
| B2 | 57 | 57 | 0 | stage2 57 | 606 | 26 | 580 | 326 / 254 | 45.132 | 94.789 | 45.132 |
| B3 | 490 | 490 | 0 | stage2 57, embedding 433 | 633 | 45 | 588 | 308 / 280 | 685.090 | 169.965 | 45.132 |

> wall s は各呼び出しの経過時間合計（並列実行・バケット待ちを含む）。ローカル推論 wall は stage2/relation/stage3 の実測合計、キャッシュヒットは 0 秒。B4 の S2 呼び出し 1,166 回は Dev 394 回の約 3 倍で、主に Test の複数項目併合クラスタのペア数増による。

---

## 8. 再現性・公開・承認待ち

- **成果物**:
  - `experiments/data/paper8/paper8_dataset_v3.json`、`experiments/paper8_dataset_v3.py`、`experiments/paper8_preview_samples_v3.json`
  - `experiments/paper8_rate_control.py`、`experiments/paper8_eval_v3.py`、`experiments/test_paper8_eval_v3.py`
  - `experiments/paper8_preflight_v3.json`
  - `experiments/paper8_freeze_v3.json`
  - `experiments/paper8_calibration_s1_v010.json`、`paper8_calibration_s1_v090.json`、`paper8_calibration_e2e.json`、`paper8_calibration_alpha_split.json`
  - `experiments/paper8_eval_results_v3.json`
  - `docs/48_paper8_benchmark_report.md`（本ファイル）
- **再実行コマンド**:
  - 自己検査（API なし）: `py -X utf8 experiments/paper8_eval_v3.py --phase self-check`
  - 事前疎通: `py -X utf8 experiments/paper8_eval_v3.py --phase preflight`
  - 準備（Test 非参照）: `py -X utf8 experiments/paper8_eval_v3.py --phase prepare`
  - Test（1 回限り・結果ファイル既存時は拒否）: `py -X utf8 experiments/paper8_eval_v3.py --phase test`
- **品質ゲート**: unittest / pytest 全件 PASS、ruff（src・scripts・新規 experiments）E9,F PASS、mypy（src 3 パッケージ）0、外部依存遮断 unittest PASS、秘密情報・絶対パス・実 IP スキャン CLEAN、`py -m build` + `py -m twine check dist/*` PASS（Test 前後で再確認する）。
- **公開・git 操作**: `git commit` / `git push` / タグ / PyPI / 記事・論文公開は未実施。人間の明示承認後に別途実施する。
- **免責**: 結果は合成データ・固定モデル ID・固定価格・固定プロンプト・単一実行に依存する。Conformal 保証は元来、交換可能性の仮定下での周辺 `FAR <= alpha` にとどまり、層別・条件付き・クラスタ単位・分布シフト後の保証ではない。本評価ではさらに v010 Stage 2 のノイズ拒否安全ゲート不合格により確認的仮説の支持的結論は無効化された。したがって本報告の数値は記述的・探索的証拠として扱い、実運用の普遍的安全を主張しない。

---

## 9. 事後製品修正・残された課題・次に行うべきこと（フェーズ完了計画）

- **v3 後の製品修正（`v0.10.0` `paper8-routing-v2`、v3 数値は一切不変）**:
  - 本評価（凍結来歴コミット `adc36e1`、`paper8-routing-v1`）で特定された「≥3 要素クラスタで `clear_keep_S1` が低リスク `r_1 <= tau_route` を押し潰し 18 件の旧版を取りこぼす」欠陥は、製品版 `v0.10.0` の `src/systemone_memory/conditional.py` にて `S1_SCORE` / `s1_archive` を `clear_keep_S1` より先に評価するよう修正し、`DEFAULT_ROUTING_RULE_VERSION = "paper8-routing-v2"` と回帰テストを追加した。旧 `paper8-routing-v1` 校正ファイルは `scoring_spec_hash` 不一致で安全に L0 Fail-Closed となる（`s1_single` 指紋は不変）。
- **残された課題**:
  1. **Stage 2 のノイズ拒否 vs 旧版保全トレードオフ**: v010 は旧版先落としを 0/80 へ解消した一方、Dev 選択 `keep_threshold=0.40` で日常メモ 1/10 件を通過させた。今後の追試（v4 候補）では、機密漏洩（ハード安全ゲート）と非破壊ノイズ残留（定量品質指標）の分離、および Dev 選択目的関数へのノイズ拒否項組み込みを検討する。
  2. **修正後 `paper8-routing-v2` での Full-Archive 再検証**: v3 は `paper8-routing-v1` で実施・凍結済みであり、`paper8-routing-v2` の優位境界は独立新シード（v4）でのみ確認可能（v3 Test の再使用は厳禁）。
- **次に行うべきこと・将来の拡張計画**:
  1. **Paper 8 公開・`v0.10.0` リリース**: Paper 8 LaTeX/PDF 執筆、Zenodo 登録、日英解説記事、GitHub Release・PyPI `v0.10.0`。
  2. **Phase C（実行安全 3 階層・RPFC 評価）**: `docs/45` §2.2 に基づくワークスペース事前スナップショット Undo（Tier 2）および OS 権限分離（Tier 3）と、スキル指示のみ（Tier 0）・Plan-Bound トークン＋deny（Tier 1）との比較ベンチマーク。
