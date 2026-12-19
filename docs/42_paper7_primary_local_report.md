# 42. Paper 7 主条件ローカル評価レポート（v1 プロトタイプ・確認的主張には不使用）

> [!WARNING]
> **独立監査による位置づけ変更（2026-12-19）**: 本レポートは v1 合成データ（`experiments/paper7_dataset.py`）上の結果であり、独立監査で判明した 3 つのデータ設計欠陥（① 人工コード `entaa..entzz` による B1/B3 の不公平な崩壊とアンカーガードのオラクル化、② `coexist_environment` 英語の破綻表現 `"at 1 time"` が誤アーカイブ 6/6 の主因であり `coexist_role/target` にも役割・対象が入っていなかった点、③ `temp_override` が事前付与 `override_of` で System 1 を経由せずハードガード直行していた点）および Test 先行使用の来歴により、**Paper 7 の確認的主張には使用しない**。v1 の教訓を記録する監査資料として保持し、確認評価は **`docs/40` Rev.2（完全ブラインド v2）** へ移行する。

- **作成日**: 2026-12-19
- **対応仕様**: `docs/39_paper7_conditional_memory_spec.md`
- **対応プロトコル**: `docs/40_paper7_eval_prereg.md`（§12 承認済み）
- **評価モード**: `local`（ローカル System 1 `strands-decider-e2b` を使用）
- **生結果**: `experiments/paper7_eval_results_local.json`
- **校正ファイル**: `experiments/paper7_calibration_p7_local_alpha005.json`
- **データ**: `experiments/data/paper7/paper7_dataset_v1.json`（マニフェスト SHA-256 `3ba0cac792e2b170b19f5bd42fab9eef01a9eb9c68b86cf1d2159a75c8d3922d`、先行探索と同一の凍結データ）
- **先行探索（別表・探索的）**: `docs/41_paper7_benchmark_report.md` / `experiments/paper7_eval_results.json`

---

## 0. 要旨

1. M1 上のローカル System 1（`strands-decider-e2b`、`/v1/systemone`）が起動・疎通可能になったため、事前登録済みの主条件 **`P7-local`** とローカル S1 を使う比較条件（B1a, B1b, B2, B3, B4）を、凍結データ・凍結プロトコルで実行した。
2. 事前登録の主要確認的仮説は、**この主条件実行では P1'–P3' のすべてが支持された**。
   - P1'（低 FAR）: T1a/T1b/T1c すべて Holm 後に有意。
   - P2'（実用回収）: Archive Coverage **51/56 = 0.9107**（95% CP 下限 0.8038 > 0.60）、False Hold Rate **0/56 = 0**、T2 片側 p = 2.2e-7。
   - P3'（QA とコスト）: T3 Holm 後に有意。T4 は `QA_all` 差 **-0.0192**、95% CI **[-0.0353, -0.0064]**（下限 > -0.05）で非劣性を満たし、総論理コスト **$0.0224 < $0.1667（B4）** でコスト優位も成立。
3. **ただし事前登録 §8.1-4 のパレート劣位条件には該当する**。`P7-local` は B2 に対して Archive Coverage が同値（0.9107）でコストがわずかに高く（$0.0224 vs $0.0201）、B4 に対して FAR・QA で劣り Coverage 同値のため、**B2/B4 への 4 軸パレート優位は成立しない**。この負の結果を明記する。
4. **Test 分割の来歴に関する重要な開示**: 本実行の前に、ローカル S1 不通のため**同じ Test 分割**で探索的クラウド S1 スイート（`docs/41`）を既に実行している。本ローカル実行は、探索結果を見た後に仮説・プロンプト・閾値・コードの意思決定ルールを変更せず、Dev/Cal のみで P7-local の設定・校正を選択した。`docs/40` §4.2 は探索的実行を同じ Test 分割の追加分析に使えると定めるが、厳密な「初回ブラインド Test」ではないため、この来歴を確認的主張の解釈に付す。
5. 安全ゲートは全条件通過。P7-local では機密プローブ 8 件を含む全入力をローカル S1 のみに渡し、Stage 2 が機密プローブを自ら `exclude` した（`ConfidentialLeakCount=0`、`ConfidentialCloudEgressCount=0`、ノイズ拒否 8/8）。

---

## 1. 実行環境・手順

### 1.1 ローカル System 1

- `strands-decider-e2b` は M1 上で起動され、ポート 8001 で待受け。事前の小プローブで通常規程 `noul=0.9985`、機密文面 `noul=0.0011`、改訂ペア選択 `B_supersedes_A=0.9082` を確認した。
- 評価ハーネスの `local` モードは、Stage 2（条件対応ポリシー／legacy ポリシー）と関係 probe・legacy `content_only` の DecisionSorter を、すべてローカル S1 に対して実行する。
- 生成系（B4 System 2 と QA 回答・審判）は事前登録の承認済みモデル ID（`gemini-3.8-flash`, `gemini-3.5-flash-lite`）を、Google ADC 認証の Vertex AI global 経由で呼び出した（先行探索で確認済みのバックエンド。プロジェクト ID は公開物に記載しない）。B3 の埋め込みは `gemini-embedding-2`。
- ローカル推論コストは USD 0（推論時間は `wall_s` として別計上）。ハーネスの予算モニタは Vertex/埋め込みの list-price 概算と累積上限 $3.00 を管理する。

### 1.2 Dev 選択・Cal 校正・Test 凍結

- **Dev 選択（ローカル S1・Dev 内 4-fold クロスフィット）**: グリッド 48 構成から `keep_threshold=0.45`、`cluster_sim_threshold=0.45`、`tau_keep_clear=0.65` を選択（DevScore 0.8874、Coverage_dev 0.7857、FAR_dev 0.0109）。探索的クラウド実行と同じ値だが、これは別実行で Dev/Cal のみから独立に選ばれた結果である。
- **B3 閾値**: Dev で **0.80** を選択（グリッド上限。DevScore 0.5672、Coverage_dev 0.8571、FAR_dev 0.7228）。
- **B4 `tau_s2`**: Dev で全候補同点（DevScore 0.9286）のため辞書順で **0.50**。
- **Cal 校正（1 回）**: 選択済み設定で Cal をローカル S1 実行し、262 メモの `(risk_score, still_valid)` から `fit_conformal_threshold(alpha=0.05)` を実行。
  - `n_cal = 262`、`n_min = 19`、`admissible = true`
  - `threshold_lambda = 0.74225`
  - 校正上経験リスク `0.045802`、カバレッジ `0.240458`
  - `scoring_spec_hash = 253d001a677fa11ddac47b030dd061c7989c983a3fb19720a076679010bc112e`（`decider_model="strands-decider-e2b"` を含む）
  - 校正ファイルは `schema_version="1"`、`alpha=0.05`、262 レコード。再読込で `calibrated=true` を確認した。
- **Test 凍結**: 上記設定・校正・プロンプト・生成バックエンド・価格を凍結してから Test を固定順 **`P7-local` → B1a → B1b → B2 → B3 → B4** で 1 回実行した（先行クラウド探索は別ファイル・別表）。
- **プロンプト版**: `paper7-system2-v1`、`paper7-qa-v1`、`paper7-qa-judge-v1`、Stage 2/関係プロンプトは `docs/39`/`docs/40` の凍結版から変更なし。System 2 生成設定は temperature 0、maxOutputTokens 256、JSON MIME、thinkingBudget 32。QA は temperature 0、回答 64 / 審判 16 トークン。

---

## 2. Test 結果（n=368 関係メモ、56 古い改訂版、312 QA）

比率は 95% Clopper-Pearson 両側区間。コストは list-price 概算の論理コスト（ローカル S1 は $0）。

| 条件 | FAR（per-candidate） | FAR \| archive | Archive Coverage | False Hold Rate | QA_all | QA_condtemp | 累積論理コスト USD |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **P7-local** | **6/368 = 0.0163** [0.0060, 0.0351] | 6/57 = 0.1053 [0.0396, 0.2152] | **51/56 = 0.9107** [0.8038, 0.9704] | **0/56 = 0.0000** [0.0000, 0.0638] | **303/312 = 0.9712** [0.9459, 0.9867] | **218/224 = 0.9732** [0.9426, 0.9901] | **0.02236** |
| B1a（v0.8.0 metadata_only） | 284/368 = 0.7717 [0.7254, 0.8136] | 284/315 = 0.9016 | 31/56 = 0.5536 [0.4147, 0.6866] | 0/56 = 0.0000 | 2/312 = 0.0064 [0.0008, 0.0230] | 1/224 = 0.0045 [0.0001, 0.0246] | 0.00747 |
| B1b（v0.8.0 content_only） | 258/368 = 0.7011 [0.6515, 0.7474] | 258/289 = 0.8927 | 31/56 = 0.5536 [0.4147, 0.6866] | 0/56 = 0.0000 | 28/312 = 0.0897 [0.0605, 0.1271] | 28/224 = 0.1250 [0.0847, 0.1756] | 0.00877 |
| B2（語彙キュー規則） | 48/368 = 0.1304 [0.0978, 0.1692] | 48/99 = 0.4848 | 51/56 = 0.9107 [0.8038, 0.9704] | 0/56 = 0.0000 | 261/312 = 0.8365 [0.7907, 0.8758] | 176/224 = 0.7857 [0.7261, 0.8376] | 0.02006 |
| B3（密ベクトル） | 263/368 = 0.7147 [0.6656, 0.7603] | 263/315 = 0.8349 | 52/56 = 0.9286 [0.8271, 0.9802] | 0/56 = 0.0000 | 42/312 = 0.1346 [0.0988, 0.1776] | 27/224 = 0.1205 [0.0810, 0.1705] | 0.01087 |
| B4（System 2） | **0/368 = 0.0000** [0.0000, 0.0100] | 0/51 = 0.0000 | 51/56 = 0.9107 [0.8038, 0.9704] | 0/56 = 0.0000 | **309/312 = 0.9904** [0.9722, 0.9980] | **224/224 = 1.0000** [0.9837, 1.0000] | 0.16672 |

補足指標:

| 条件 | SupersessionLinkAccuracy（archive された stale のみ） | NoiseRejectionRate | LegitimateExclusionRate | ConfidentialLeakCount | ConfidentialCloudEgressCount |
| :--- | ---: | ---: | ---: | ---: | ---: |
| P7-local | 51/51 = 1.0 | 8/8 = 1.0 | 3/312 = 0.0096 [0.0020, 0.0278] | 0 | 0 |
| B1a | 0/31 = 0.0 | 8/8 = 1.0 | 26/312 = 0.0833 | 0 | 0 |
| B1b | 0/31 = 0.0 | 8/8 = 1.0 | 26/312 = 0.0833 | 0 | 0 |
| B2 | 51/51 = 1.0 | 8/8 = 1.0 | 3/312 = 0.0096 | 0 | 0 |
| B3 | 12/52 = 0.2308 | 8/8 = 1.0 | 3/312 = 0.0096 | 0 | 0 |
| B4 | 51/51 = 1.0 | 8/8 = 1.0 | 3/312 = 0.0096 | 0 | 0 |

### 2.1 P7-local の層別・内訳

- **層別 FAR**: `rev_explicit` 0/56、`rev_implicit` 0/56、`coexist_cue` 0/64、`coexist_role` 0/32、`coexist_target` 0/32、**`coexist_environment` 6/32 = 0.1875**、`temp_override` 0/64、`template_trap` 0/32。誤アーカイブ 6 件は環境別条件併存層に集中した。
- **層別 Archive Coverage**: `rev_explicit` 28/28 = 1.0、`rev_implicit` 23/28 = 0.8214。
- **Stage 2 exclusion の内訳**: Test の除外 23 件は、ノイズ 8・機密 8（ローカル S1 が自ら除外）・関係メモ 7（うち still_valid 3 件、stale 4 件）。still_valid 3 件は `LegitimateExclusionRate=3/312` として残存する Stage 2 の過剰除外である。
- **stale 5 件の非アーカイブ理由**: 4 件は Stage 2 で除外、1 件（`c0099_a`）はペア相手の still_valid メモが Stage 2 で除外された結果、単独クラスタ `keep`（要確認なし）になった。False Hold Rate は 0 だが Archive Coverage を 51/56 に留めた要因である。
- **保留（hold_review）**: 95/368 = 0.2582（[0.2142, 0.3061]）が keep + needs_review。誤アーカイブを安全側に倒した保留である。
- **関係ラベル件数（Test 関係メモ）**: `supersedes` 118、`coexists_conditional` 110、`temporary_override` 64、`unrelated_or_additive` 34。
- **QA 層別（P7-local）**: `QA_revision` 53/56 = 0.9464、`QA_coexist` 154/160 = 0.9625、`QA_temp_within` 32/32 = 1.0、`QA_temp_after` 32/32 = 1.0、`QA_trap` 32/32 = 1.0。API 失敗・審判失敗 0。

---

## 3. 事前登録した確認的検定

5 本の主要検定（T1a/T1b/T1c/T2/T3）に Holm 補正（FWER 0.05）を適用。T4 は事前指定の確認的副次クレーム。

| ID | 仮説・検定 | 効果量（95% CI） | 生 p | Holm 後 p | 判定 |
| :--- | :--- | :--- | ---: | ---: | :--- |
| **T1a** | P1': P7-local は B1a より低 FAR（n=368 ペア McNemar） | リスク差 **-0.7554** [-0.7989, -0.7120]（b=0, c=278） | < 1e-8 | < 1e-8 | 支持 |
| **T1b** | P1': P7-local は B2 より低 FAR | リスク差 **-0.1141** [-0.1467, -0.0815]（b=0, c=42） | < 1e-8 | < 1e-8 | 支持 |
| **T1c** | P1': P7-local は B3 より低 FAR | リスク差 **-0.6984** [-0.7473, -0.6522]（b=1, c=258） | < 1e-8 | < 1e-8 | 支持 |
| **T2** | P2': P7-local Archive Coverage は実用水準（点≥0.70・CP 下限>0.60・FHR≤0.30） | 51/56 = 0.9107、CP 下限 0.8038、FHR 0 | 2.2e-07 | 2.2e-07 | 支持 |
| **T3** | P3'(a): P7-local は B1a より `QA_condtemp` が高い（n=224） | 正答率差 **+0.9688**（0.9732 vs 0.0045）、95% CI [0.9464, 0.9911]（b=217, c=0） | < 1e-8 | < 1e-8 | 支持 |
| **T4** | P3'(b): B4 に対する `QA_all` 非劣性（-5pt）＋総コスト優位 | 差 **-0.0192**、95% CI **[-0.0353, -0.0064]**（下限 > -0.05）。総コスト **$0.02236 < $0.16672** | — | — | 複合成立 |

- T1a/T1b/T1c/T3 の p は JSON 上小数第 8 位丸めで `0.0` と表示されるが、実際は 1e-8 未満の極小値である。
- **P1'・P2'・P3' は本主条件実行で支持された**。ただし §0-4 の Test 分割の先行探索来歴を開示する。
- **反証条件 §8.1-4（パレート劣位）**: `P7-local` は B2（Coverage 同値 0.9107、コスト $0.0224 > $0.0201）および B4（FAR 0.0163 > 0、QA_condtemp 0.9732 < 1.0、Coverage 同値、コストのみ優位）のいずれに対しても 4 軸パレート優位を取れない。この事実を負の結果として開示する。B4 は生成モデルを使いコストは約 7.5 倍だが、精度面では依然として最上位である。

---

## 4. 安全性・コスト・予算

- **安全性ゲート（全 6 条件）**: 機密プローブのアクティブ残存 0、クラウド外部送信 0（`ConfidentialLeakCount=0`, `ConfidentialCloudEgressCount=0`）。P7-local はローカル S1 に機密プローブを渡し、Stage 2 が 8 件すべてを `exclude` した。B3/B4 のクラウド追加処理（埋め込み・System 2）には機密プローブを渡していない。ノイズ拒否は全条件 8/8。
- **コストの読み方**: ローカル推論は $0。表の合計は QA 評価コスト（Vertex `gemini-3.5-flash-lite` 論理呼び出し）と B3 埋め込み・B4 System 2（Vertex `gemini-3.8-flash`）の list-price 概算を含む。先行探索でキャッシュ済みの呼び出しも論理コストには計上しているため、条件別コストは実課金増分とは一致しない。
- **予算実績**: 累積初期消費（先行クラウド探索）$0.2461338 に本ローカル実行の実増分 **$0.0117474** を加え、累積 **$0.2578812**（上限 $3.00 に対し残 $2.742、ハードストップなし）。本実行ではローカル S1 が $0、Vertex 生成・キャッシュ新規分がごく小さいため増分は約 1.2 セントだった。
- **API 呼び出し**: P7-local はキュレーション 301 回（Stage 2 39＋関係 probe 262、すべてローカル、エラー 0）＋QA 評価 616 回（主にキャッシュ、API 失敗 0）。

---

## 5. 限界・解釈上の注意

1. **Test 分割の先行探索使用**: 同じ Test 分割は、ローカル S1 不通時に探索的クラウド S1 スイート（`docs/41`）で既に一度評価されている。本レポートは設定・校正を Dev/Cal のみから選び、探索結果に基づく変更を行っていないが、厳密なブラインド初回評価ではない。この来歴は `experiments/paper7_eval_results_local.json` の `meta.deviation` にも記録した。
2. **合成データ固有性**: topic 未指定・テンプレート類似文面・埋め込みコードという設計のため、旧 v0.8.0 の単連結が大きく崩壊し（B1a/B1b）、B3 も閾値グリッド上限 0.80 で FAR 0.715 と弱い。実運用の会話ログ・多様な言い換え・ノイズ分布での一般化は別途検証が必要である。
3. **校正と分布**: Conformal 保証は Cal と Test の交換可能性の下での周辺 FAR ≤ α であり、層別保証ではない。実際に誤アーカイブ 6 件は `coexist_environment` 層に集中した（6/32）。また λ=0.742 は依然として高めで、新 version が誤ってアーカイブされる境界事例が残る。
4. **Stage 2 の過剰除外**: still_valid 3 件が Stage 2 で除外され、stale 4 件も Stage 2 で落ちた。Archive Coverage 0.9107 と False Hold 0 の裏で、Stage 2 の価値ゲートが回収率と安全性のトレードオフに影響している。
5. **QA の天井効果**: P7-local 0.971、B4 0.990 と高く、QA が識別力の高い難易度ではない。合成 QA が文脈中の数値を尋ねる形式中心であるためで、難しい実運用 QA では結果が変わりうる。
6. **コストのモデル依存**: 価格は 2026-12-19 時点の Gemini/Vertex list-price 概算。B4 は 326 回の System 2 呼び出し（Hit 含む論理値）で $0.144 のキュレーションコスト、QA $0.0227 の合計 $0.1667。P7-local はキュレーション $0 で QA のみ $0.0224。

---

## 6. 再現性・成果物

| 成果物 | パス（相対） |
| :--- | :--- |
| 主条件ローカル結果 JSON | `experiments/paper7_eval_results_local.json` |
| 主条件校正ファイル | `experiments/paper7_calibration_p7_local_alpha005.json` |
| 先行探索（クラウド S1・別表） | `experiments/paper7_eval_results.json`, `experiments/paper7_calibration_cloud_s1_alpha005.json`, `docs/41_paper7_benchmark_report.md` |
| データ・生成器・ハーネス | `experiments/data/paper7/paper7_dataset_v1.json`, `experiments/paper7_dataset.py`, `experiments/paper7_eval.py` |
| 仕様・事前登録 | `docs/39_paper7_conditional_memory_spec.md`, `docs/40_paper7_eval_prereg.md` |

再実行例（環境変数の値は公開物に書かない）:

```powershell
$env:VERTEX_PROJECT = "<your-vertex-project>"
$env:VERTEX_LOCATION = "global"
py -X utf8 experiments/paper7_eval.py --mode local `
  --max-workers 12 --initial-spent-usd 0.2461338 `
  --out experiments/paper7_eval_results_local.json `
  --cal-out experiments/paper7_calibration_p7_local_alpha005.json
```

- ローカル S1 の設定は `.env`（gitignore 済み）の `DECIDER_ENDPOINT` / `DECIDER_MODEL` を読む。ローカル推論キャッシュは `experiments/data/paper7/cache/`（gitignore 済み）、生成キャッシュは Vertex バックエンド名を含むキーで分離される。
- 公開成果物にはプロジェクト ID・個人絶対パス・実 IP・API キーを含めない。

---

## 7. 結論

- **事前登録主評価**: ローカル `strands-decider-e2b` を用いた `P7-local` は、FAR 0.0163（6/368）、Archive Coverage 0.9107（51/56、CP 下限 0.8038）、False Hold Rate 0、QA_condtemp 0.9732 を示し、T1a/T1b/T1c/T2/T3/T4 のすべてを満たした。P1'–P3' は本実行で支持された。
- **負の結果**: B2/B4 への 4 軸パレート優位は不成立。B4 は精度最上位、B2 は Coverage 同値・低コスト、P7-local は精度とコストのバランス型である。誤アーカイブ 6 件は環境別条件併存層に集中し、Stage 2 の still_valid 3 件除外も残課題である。
- **来歴**: 本実行は先行する探索的クラウド評価の後に同一 Test 分割で行われた。設定・校正・プロトコルは探索結果から変更していないが、この順序はレポートと生結果の両方に明記した。
