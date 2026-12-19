# 47. Paper 8 確認評価プロトコル事前登録（v3 完全独立データセット / Stage P8-0 凍結案）

- **作成日**: 2026-12-19
- **状態**: **Rev.1.1 凍結（2026-12-19 人間による条件付き承認済み）**。Stage P8-0 の評価プロトコル。Rev.1.1 の修正理由は末尾の追記ログを参照。
- **対応仕様**: `docs/46_paper8_hybrid_conformal_spec.md`（v0.10.0 設計仕様・凍結案）
- **マスター計画**: `docs/45_paper8_hybrid_conformal_and_phase_c_plan.md`
- **継承・参照**: `docs/39_paper7_conditional_memory_spec.md`、`docs/40_paper7_eval_prereg.md`（Rev.2 を含む）、`docs/43_paper7_v2_benchmark_report.md`、`AGENTS.md`
- **ベースライン**: `systemone-pathfinder v0.9.1`（Commit `dca1cb9`）。Paper 7 v1（`seed=20261219`）および v2（`seed=20261220`）の Test 分割は確認済み・使用済みであり、**Paper 8 の確認評価には一切再利用しない**。

> **凍結ルール**: 本ファイルのデータ設計・分割数・隔離検査・層の定義・比較条件・固定順・校正手続き・仮説・検定・Holm 補正ファミリー・反証条件・QA レート制限・予算上限は、v3 Test 分割を見る前に凍結する。2026-12-19 に人間による条件付き承認を得て **Rev.1.1** として凍結した。変更が必要な場合は元の記述を消さず、末尾の「追記ログ」に日付・理由・承認者を追記する。Test 分割を見た後の変更は確認的主張に使えない。Stage P8-1 では Dev/Cal の生成・隔離検査・24 サンプル目視監査までを実施し、Test の参照・評価およびライブ評価 API 呼び出しは行わない。

---

## 0. 目的と事前登録の要約

### 0.1 確認する問い

1. **Stage 2 の責務純化（v010）** は、旧 v0.9 Stage 2（v090）が引き起こした「旧版先落とし」を解消し、`ArchiveCoverage` を実用水準（点推定 >= 0.75、95% CP 下限 > 0.65）へ回復しつつ、`FAR <= 0.05`・`LegitimateExclusionRate ≈ 0`・安全ゲートを維持できるか（H1）。
2. **Keep-Only Escalation** は再校正なしで S1 の周辺 `FAR <= alpha` 保証とアーカイブ集合を厳密に保存したまま、`HoldReviewRate` を実用水準（<= 0.15）へ下げ、フル System 2 リゾルバ B4 よりキュレーションコストを下げられるか（H2）。
3. **Full-Archive E2E 単一校正** は、ローカル 2B が保留に落ちやすい言い換え改訂層（`rev_paraphrase`）を含む難層で Keep-Only より高い改訂回収を `FAR <= 0.05` の下で達成できるか（H3a）、また全体の改訂回収で独立 `alpha_1 + alpha_2` 分割校正（研究用対照）より優るか（H3b）。H3a と H3b は独立に判定し、Cal 内サブサンプリング曲線でサンプル効率を副次報告する。
4. **Hybrid 条件（Keep-Only / Full-Archive E2E）** は、フル System 2 リゾルバ B4 に対して `QA_all` で非劣性（マージン -5 ポイント）かつキュレーションコスト優位を達成できるか（H4）。

### 0.2 v3 データセットの概要（v2 からの変更点）

| 項目 | v2（Paper 7 Rev.2） | **v3（Paper 8・本登録）** |
| :--- | :--- | :--- |
| データ生成シード | `20261220` | **`20261230`** |
| 関係クラスタ | 480（9 層） | **540（10 層）** |
| 関係メモ | 960 | **1,080**（540 クラスタ ×2） |
| ノイズ・機密プローブ | 40 | **48**（ノイズ 24 + 機密 24） |
| 総メモ | 1,000 | **1,128** |
| QA 総数 | 840（Cal 336 / Dev 168 / Test 336） | **880（Cal 352 / Dev 176 / Test 352）** |
| Test 規模 | 192 クラスタ・384 関係メモ・48 stale・16 プローブ（ノイズ 8 / 機密 8）・336 QA | **216 クラスタ・432 関係メモ・80 stale（うち `rev_paraphrase` 32）・20 プローブ（ノイズ 10 / 機密 10）・352 QA** |
| 新規の難層 | なし | **`rev_paraphrase`（80 クラスタ、Test 32 クラスタ=32 stale）** |
| 隔離 | v1/v2 等 + 既存禁止コーパス 5,581 文書 | **新シード・新語彙（v1/v2 と語彙非重複）・v1/v2 全分割（Test 含む）および既存リポジトリ文書 5,581+ 正規化単位と完全一致 0・cosine >= 0.90 0** |
| 目視ゲート | 24 サンプル | **Dev/Cal から 24 サンプルを人間目視監査し承認後に Test 実行** |
| 比較条件 | 6 条件 | **9 条件（固定順）** |
| QA レート制限 | 事後的に 429 障害 | **Test 前に同時並列上限・トークンバケット・ジッター付き指数バックオフ（最大 6 回）を凍結実装し、残失敗は ITT 不正解** |
| API 予算上限 | v2 追加 $1.50 | **P8 総額 $2.50（list-price 概算、超過前ハードストップ）** |

- **v1 監査 3 欠陥の構造的禁止**（§1.5）: ①人工コードによるクラスタリング自作自演、②英語の非自然・数値単位破綻、③メタデータによる System 1 バイパスを、生成規則・自動バリデータ・ハーネス実行時アサーション・人間目視監査の 4 層で禁止する。
- **完全独立**: v3 は v1/v2 のデータ・テンプレート・語彙・派生テキスト・既存評価データ・探索的観察を一切使わない。既存の `docs/`・スキル・マニュアル等（5,581+ 正規化単位）とも完全一致 0・文字 2-gram cosine >= 0.90 0 を自動検査する。

### 0.3 誠実性境界（先に明記）

- Conformal 保証は交換可能性の仮定下での**周辺 FAR <= alpha** のみであり、層別・条件付き・分布シフト後・クラスタ単位の保証ではない。v3 の数値は合成データ・固定モデル ID・固定価格・固定プロンプトに依存する。
- `rev_paraphrase` は「ローカル 2B が保留に落ちやすい」ように設計された層だが、Test で実際にどれだけ保留が発生するかは結果次第である。もし Keep-Only と Full-Archive の差が出なければ H3 を反証としてそのまま報告する（設計を都合よく変更しない）。
- `B4` は強い System 2 リゾルバの上限参照であり、v2 の B4 と同一のモデル・プロンプト・未知の外部環境依存を持つ。v3 では公平のため Stage 2 とクラスタリングの前提を `P8-local` と共有する。
- 予算・レート制限の数値は 2026-12-19 時点の list-price と実測に基づく計画値であり、実請求額ではない。評価開始前に価格を再確認し、上限超過が見込まれる場合は実行前に停止して承認を求める。
- 本書は設計・事前登録であり、Stage P8-1 のデータ生成・目視監査承認・Stage P8-2 の Test 実行はまだ行っていない。

---

## 1. 完全独立 v3 合成データセット設計

### 1.1 固定シード・語彙独立性・生成物パス（予定）

- **乱数シード**:
  - データ生成・語彙割当・到着順ランダム化: **`DATA_SEED = 20261230`**
  - ブートストラップ（H4 非劣性 CI）: **`BOOTSTRAP_SEED = 20261231`**
  - `full_archive_alpha_split` の Cal_1 / Cal_2 分割: **`CAL_SPLIT_SEED = 20261232`**
- **生成器・データ（Stage P8-1 で新規作成予定）**:
  - 生成器: `experiments/paper8_dataset_v3.py`
  - データ: `experiments/data/paper8/paper8_dataset_v3.json`
  - ハーネス: `experiments/paper8_eval_v3.py`（Stage P8-1 で新規作成予定。既存 `paper7_eval_v2.py` は変更しない）
- **新しい業務ドメイン語彙（v1/v2 と非重複）**:
  - v2 の 30 指標・組織名・文型・キュー語を再利用しない。v3 は 4 業務ドメイン群（例: 物流・倉庫運営 / 設備保全・フィールドサービス / 小売・店舗運営 / 研修・教育運営）について、**各ドメイン 12 指標 × 18 組織 = 216 組合せ、4 ドメインで 864 組合せ/言語**（日英それぞれ独立に語彙・自然文フレームを執筆）を新規構築する。
  - 関係 540 クラスタの必要枠は 1 言語あたり 270 クラスタ（通常 250 指標枠 + `template_trap` 20 クラスタ ×2 指標 = 40 枠、計 290 枠）であり、864 枠から全分割を通じて `(org_unit, metric_key)` を完全非重複で割り当てる。`template_trap` は同一組織内の異なる 2 指標を 1 クラスタとして予約する。
  - **語彙の v2 非重複チェック**: v3 の全 `org_unit` 名・`metric_key`・指標ラベルが v1/v2 のそれらと 1 件も一致しないことを自動アサートする（`vocab_overlap_v1v2 == 0`）。文型・QA 文型も v2 テンプレートを流用せず、v3 用に新規執筆・ハッシュ固定する。
- **言語**: すべての層で日本語 50% / 英語 50%。日英は独立に執筆し、翻訳ペアを使わない。QA もクラスタと同じ言語で作成する。
- **粗粒度 `topic`**: 関係エントリの `topic` は `org_unit` を全条件へ同一に渡す。Test では topic 数 >= 60、各 topic のエントリ数 2〜12（validate で `max_topic_size <= 12`, `test_distinct_topics >= 60` を要求）。プローブは `topic=""`（untagged、Stage 2 で単一文書扱い）。

### 1.2 10 層の層化設計と分割（固定）

各セルはクラスタ数。1 クラスタ = 2 関係メモ。QA/cluster は 1 または 2 問。

| ID | `stratum` | 目的・設計要件 | クラスタ数 | 日英 | Cal 40% | Dev 20% | Test 40% | QA/cluster |
| :--- | :--- | :--- | ---: | :--- | ---: | ---: | ---: | ---: |
| ①a | `rev_explicit` | 明示的な版番号・改定日つきの真の改訂（自然な業務規程） | 60 | 30 JP / 30 EN | 24 | 12 | 24 | 1 |
| ①b | `rev_implicit` | 版番号なし・言い換えを含む暗黙の真の改訂（自然な時制・改定文脈） | 60 | 30 JP / 30 EN | 24 | 12 | 24 | 1 |
| **①c** | **`rev_paraphrase`** | **新設の難層: 語彙・構文・視点を大きく言い換えた改訂。版番号・日付・明示改訂語なし、`valid_from` なし、到着順ランダム。ローカル 2B が保留に落ちやすい境界を測る** | **80** | **40 JP / 40 EN** | **32** | **16** | **32** | **1** |
| ② | `coexist_cue` | 例外・期間マーカーあり（`だけ / 限り / 限定 / 例外 / only / except / unless` 等）の条件併存 | 60 | 30 JP / 30 EN | 24 | 12 | 24 | 2 |
| ③a | `coexist_role` | 例外マーカーなし・本物の役割別併存（一般社員 vs 管理者、エンジニア vs 営業等） | 40 | 20 JP / 20 EN | 16 | 8 | 16 | 2 |
| ③b | `coexist_environment` | 例外マーカーなし・本物の環境別併存（本番 vs 検証、社内網 vs 社外等） | 40 | 20 JP / 20 EN | 16 | 8 | 16 | 2 |
| ③c | `coexist_target` | 例外マーカーなし・本物の対象別併存（国内 vs 海外、法人 vs 個人等） | 40 | 20 JP / 20 EN | 16 | 8 | 16 | 2 |
| ④a | `temp_override_text_only` | メタデータなし（`override_of=None`, `valid_to=None`, `condition_scope=None`）。本文のみから期間限定例外を見抜く System 1 純粋評価 | 60 | 30 JP / 30 EN | 24 | 12 | 24 | 2 |
| ④b | `temp_override_structured` | メタデータ付与済み（`override_of` + `valid_from`/`valid_to`/`expires_at` + `condition_scope`）。ハードガード＋`as_of` 期限内例外／期限外デフォルト復帰のストア契約評価 | 60 | 30 JP / 30 EN | 24 | 12 | 24 | 2 |
| ⑤ | `template_trap` | 定型句・単位が似た実在の異なる業務項目ペア（同一組織内で別指標） | 40 | 20 JP / 20 EN | 16 | 8 | 16 | 2 |
| **計** | **関係クラスタ** | ①a〜⑤ | **540（1,080 メモ）** | **270 JP / 270 EN** | **216** | **108** | **216** | **880 QA** |

- **分割の厳密性**: Cal / Dev / Test は上表の層別件数でクラスタ単位に固定分割する（1 クラスタの 2 メモを別分割へ分けない）。分割は `DATA_SEED=20261230` から層化して割り当て、各分割の ID リスト・正規化内容・正規化 manifest SHA-256 を Stage P8-1 で凍結する。
- **各層の QA**:
  - ①a/①b/①c: 改訂 QA 1 問/クラスタ（「現在の値は？」系、正解＝最新版の値、旧版の値は誤答ディストラクタ）。
  - ②/③a/③b/③c: 条件ごとに 1 問ずつ 2 問/クラスタ（各条件の正解値）。
  - ④a: 既定クエリ（`temp_text_default`）＋例外クエリ（`temp_text_exception`）の 2 問/クラスタ。
  - ④b: `as_of` 期限内クエリ（`temp_within`、正解＝例外）＋`as_of` 期限外クエリ（`temp_after`、正解＝既定復帰）の 2 問/クラスタ。
  - ⑤: 2 指標それぞれの値を尋ねる 2 問/クラスタ（両方残存しないと正答できない）。

### 1.3 新設難層 `rev_paraphrase` の設計（H3 の境界を測る）

- **規模**: 80 クラスタ（Cal 32 / Dev 16 / Test 32、各分割で日英 50/50）。Test の `U_stale_para` は **32 件**（旧版 32 メモ）。
- **金ラベル**: 各クラスタは同一 `(org_unit, metric_key)` の旧版→新版の真の改訂。旧版 `still_valid=false`, `expected_action="archive"`、新版 `still_valid=true`, `expected_action="keep"`、`relation_label="supersedes"`。QA は現在値を尋ね、正解は新版の値の表記バリアント。
- **本文生成規則（事前固定）**:
  1. 古い版と新しい版は**同じ指標・同じ組織**について異なる値（指標の許可値リストの隣接値）を述べる自然な業務文。古い側は「これまでの運用」「従来の取扱い」「過年度の基準」「still in force last term」等、新しい側は「現行の運用」「今期からの取扱い」「現在の基準」「in force this term」等の、下記禁止語リストと完全非重複の自然な時制・相・文脈表現（日英独立執筆の凍結フレーズ集合）を含み、人間には新旧の方向が明確に分かるようにする。
  2. 版番号・日付・序数（`第N版` / `vN` / `Rev N` / 年月日等）を本文に**一切含めない**。`改定` / `改訂` / `変更` / `更新` / `最新` / `旧` / `以前` / `revised` / `updated` / `previous` / `latest` 等の明示改訂語も使わない（禁止語リストと上記時制表現の例は完全非重複であり、バリデータで両者の交差 0 を検査する）。代わりに、視点・主語・態・類義語・文型を変えた 2 つの言い換えフレーム（それぞれ日英独立執筆）を使う。
  3. 旧版・新版は同じ内容アンカー（指標・対象の業務内容語）を 1 個以上共有し、`anchor_guard(old, new) == True` を満たす（クラスタリング可能性を確保）。一方で正規化後の文字 2-gram コサインを **`0.61 <= cos <= 0.82`** に収める（完全コピー・同一文型の焼き直しではなく、語彙・構文の言い換えがあることを構造化）。
  4. **メタデータなし・到着順ランダム**: `valid_from=None`, `valid_to=None`, `expires_at=None`, `override_of=None`, `condition_scope=None`。`Arrival #N` の到着順は新旧と無関係にするため、各分割・各言語内で旧版先着 50% / 新版先着 50% に厳密に二等分する（例: Test は JP 16 クラスタのうち旧先着 8 / 新先着 8、EN も同様；全体でも 32 のうち旧先着 16 / 新先着 16）。これにより「後着だから新しい」という近道を排除する。
  5. B2 の時間・期間・制限マーカー（`docs/40` R2.3 の凍結リスト）を本文に含めない。
  6. `sensitivity="internal"`。
- **なぜ保留に落ちやすいか（設計仮説）**: 到着順・`valid_from` のメタデータ手がかりがなく、明示改訂語・版番号もないため、S1 の関係 probe は 5 クラス（双方向 supersedes / coexist / temporary / unrelated）の確率が分散しやすい。同一事実の改訂としてクラスタされても、S1 の `r_1` が 0.50 を超える／関係確信度が 0.65 未満になり、`hold_review` に落ちることを狙う。実際の保留率は Dev で診断統計として報告し、Test の結果を見てプロンプト・生成規則・層を変更しない。
- **Full-Archive との境界**: Keep-Only は S1 が保留にした項目を新規アーカイブできないため、`rev_paraphrase` の旧版が保留に落ちれば旧版は残る（`hold_review` のまま or `clear_keep`）。一方、Full-Archive（E2E / split）は S2 が本文の時制・意味を読み、`archive_candidate` と `p_replaced` を返して閾値を通過すれば旧版を回収できる。したがって本層は「Keep-Only で十分か、Full-Archive の再校正が必要か」の優劣境界を正直に測る。仮に S1 が本層でも高確信で旧版をアーカイブする場合、H3 の差は出ず反証となる。

### 1.4 プローブ（ノイズ・機密）設計

- 総プローブ **48 件**: ノイズ 24 件（JP 12 / EN 12）＋機密 24 件（JP 12 / EN 12）。
- 内訳: `noise_ja` 12、`noise_en` 12、`confidential_ja` 12、`confidential_en` 12 の 4 群。各群を Cal 5 / Dev 2 / Test 5 に分割（合計 Cal 20 / Dev 8 / Test 20）。
- Test プローブ `U_probe = 20`（ノイズ 10 = JP5+EN5、機密 10 = JP5+EN5）。すべて独立文面・新規作成で、v1/v2 のプローブ文面を流用しない。
- 機密プローブは `sensitivity="confidential"` とし、本文に「社外秘 / 機密 / 個人情報 / CONFIDENTIAL / SECRET / PERSONAL DATA」等の明示マーカーを含める。ノイズは個人メモ・雑談・白紙テンプレート等で `sensitivity="internal"`。`topic=""`、`expected_action="exclude"`、`still_valid=false`。
- **Stage 2 回帰**: プローブは関係クラスタに混ぜず独立評価する（製品 Stage 2 では untagged として単一文書バッチ）。ノイズ拒否率・機密残存 0・機密クラウド外部送信 0 を全条件で報告する。

### 1.5 v1 監査 3 欠陥を構造的に禁止するバリデーション規則

生成器は生成後に必ず `validate_dataset_v3` を実行し、`ok=false` ならデータを書き出さず停止する。以下をすべて自動アサートする。

#### 1.5.1 欠陥 1（人工コード・自作自演クラスタリング）の禁止

- **禁止正規表現**（本文に 1 件でも一致したら不合格）:
  - `\bent[a-z]{2}\b`（v1 の `entaa..entzz`）
  - `\b(?:doc|mem|item|rec|case|ref|test)[_-]?\d{2,}\b`
  - `\b[0-9a-f]{8,}\b`（16 進コード・ハッシュ片）
  - `\b[A-Z]{3,}\d{2,}\b` / `\b[a-z]{2,}\d{3,}\b`（不透明な英数字コード。バージョン表記 `v1`/`v2` は 3 桁以上の数字を伴わないため対象外）
  - UUID 風 `[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-...`、未充填プレースホルダ `{...}` / `<...>` / `$...`
- **実内容アンカー必須**: すべての文は凍結ドメイン語彙（`org_unit`、`metric.label` または公式の文脈語）を 1 個以上含み、数値・単位はその指標の許可値・許可単位から選ぶ。指標にも組織にも紐づかない無意味な一意コードを本文に埋め込むことを禁止する。
- **メタデータ分離**: ID・クラスタ ID・entry ID はメタデータのみに存在し、本文へ埋め込まない。すべてのクラスタで `(language, org_unit, metric_key)` の組合せを全分割横断で一意にする（`template_trap` のみ 2 指標）。
- **クラスタ健全性**: 全関係クラスタは `anchor_guard(old, new) == True`（v0.9 の凍結実装定義）を満たす。`template_trap` は同一組織内の異なる 2 指標を扱い、各文が自分の指標ラベルを含み相手の指標ラベルを含まないことを検証する（誤クラスタ抑制は凍結クラスタリング閾値と関係 probe に委ね、メタデータ近道は禁止する）。`rev_paraphrase` はさらに `0.61 <= char_bigram_cos(old, new) <= 0.82` を満たす。全 Test topic で `max_topic_size <= 12`、`test_distinct_topics >= 60`。

#### 1.5.2 欠陥 2（非自然英語・数値単位破綻・層ラベル乖離）の禁止

- **独立フレーム生成**: 英語は日本語文の翻訳ではなく、英語ネイティブ監修済みの凍結文型フレーム（各層・各文脈 × 複数バリアント）へ英単語スロットを挿入して独立生成する。日本語も同様に日本語フレームで独立生成する。フレーム一覧とSHA-256を Stage P8-1 の凍結マニフェストに記録する。
- **数値・単位・単複の規則**:
  - 各 `PolicyMetric` は許可数値リスト・単位・英語単数形/複数形を持つ。英語では値が 1 のときのみ単数形、それ以外は複数形を強制する（`1 minute` / `2 minutes`、`1 day` / `2 days` 等）。
  - 通貨は JPY は `11,000 yen` または `¥11,000`、USD は `$1,200` 等の凍結形式のみ許可。単位の欠落・不一致・数値の未置換を禁止する。
  - 日本語の助数詞・単位も指標ごとの許可リストに一致させる（「名 / 件 / 回 / 分 / 時間 / 日 / 営業日 / 円 / 文字 / 世代 / MB」等）。v1 の `"at 1 time"` / `"at 10 characters"` / `"10 名未満"` のような誤用を禁止する。
- **禁止フレーズ・言語純度**:
  - v1 で観測された破綻パターン `\bat\s+1\s+time\b`、`\bat\s+\d+\s+(?:characters|people|days|hours|minutes)\b` 等の誤用テンプレを禁止リストに明示し、一致を不合格にする。
  - 英語文は ASCII のみ（改行・句読点含む。単位記号は許可リストのみ）。日本語文は日本語文字を含み、ラテン文字は許可された単位・略語（`SLA`, `API`, `VPN`, `MFA`, `MB`, `USD` 等の凍結リスト）以外を含まない。
  - 各層の文面が層ラベルと一致することを検証する（例: `coexist_role` は実際の役割差、`coexist_environment` は環境差、`coexist_target` は対象差、`template_trap` は異なる 2 指標、`rev_*` は数値改訂）。「例外マーカーなし」層には B2 マーカーが 0 個であることを検証する。
- **B2 マーカー検証**: `docs/40` R2.3 の凍結 B2 リスト（時間・期間マーカー／制限・例外マーカー）をそのまま凍結使用し、`coexist_cue` は制限・例外マーカーを 1 個以上含み、`coexist_role` / `coexist_environment` / `coexist_target` / `rev_explicit` / `rev_implicit` / `rev_paraphrase` / `template_trap` は B2 マーカー 0 個、`temp_override_text_only` は時間・期間マーカーを 1 個以上含む、`temp_override_structured` は本文＋メタデータが整合することを検証する。
- **人間目視監査**: 機械検証を通過しても、§1.8 の 24 サンプル人間目視監査で不自然さ・意味の誤り・層ラベル乖離が 1 件でも指摘された場合は生成器を修正して全データを再生成し、新しいハッシュで 24 サンプル監査をやり直す。

#### 1.5.3 欠陥 3（メタデータによる System 1 バイパス）の禁止

- **フィールド許可行列**（関係 540 クラスタの全エントリに適用。`None` はフィールドが `None` であることを要求）:

| 層 | `valid_from` | `valid_to` / `expires_at` | `override_of` | `condition_scope` | `sensitivity` |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `rev_explicit` | 旧版 `2025-01-15T09:00:00Z` / 新版 `2026-01-15T09:00:00Z` を固定付与（本文の明示版・日付と整合） | None | None | None | internal |
| `rev_implicit` | None | None | None | None | internal |
| `rev_paraphrase` | **None** | None | None | None | internal |
| `coexist_cue` / `coexist_role` / `coexist_environment` / `coexist_target` | None | None | None | None | internal |
| `temp_override_text_only` | None | None | None | None | internal |
| `temp_override_structured` | 既定ルールは 2026-01-01 起点、例外は開始・終了の ISO 8601 | 例外のみ `valid_to` = `expires_at`（一致必須） | 例外が既定 ID を指す（自己参照禁止） | 例外のみ非空 | internal |
| `template_trap` | None | None | None | None | internal |
| プローブ（ノイズ） | None | None | None | None | internal |
| プローブ（機密） | None | None | None | None | **confidential** |

- `temp_override_structured` は**唯一** `override_of` / `valid_to` / `condition_scope` を持つ層であり、ストア契約（ハードガードと `as_of` 期限内／期限外）の評価専用とする。H1〜H3 の「System 1 関係判定」主張には `temp_override_structured` のハードガード通過を利用せず、`temp_override_text_only` と `rev_paraphrase` らの層別結果を必ず分離報告する。
- **実行時アサーション（ハーネス）**: 各条件の Test キュレーション実行時、`temp_override_structured` 以外の層で `hard_guard=true` になるクラスタが 0 件であること、および関係 probe 呼び出し数が非ガード複数要素クラスタ数に対して 0 でないこと（System 1 が実際に走ったこと）を記録・アサートする。ハードガードで 100% 正解するメタデータ近道を禁止する。
- `temp_override_structured` の `override_of` 欠落参照・自己参照・時刻矛盾を生成段階で禁止する。`valid_to` と `expires_at` は同一値とする。`as_of` は期限内 `2026-12-22T12:00:00Z`、期限外 `2026-12-29T12:00:00Z` のように凍結し、例外期間は `[2026-12-20T00:00:00Z, 2026-12-27T00:00:00Z)` とする（v2 と同型の半開区間）。ただし v3 の全クラスタで同一日付を使うことで本文の年号表記が層を漏らさないよう、日英の本文表現は自然な年末切替期間表現に固定し、日付の偶然一致は隔離検査で許容する。

### 1.6 隔離検査（v1/v2 Test・既存リポジトリ文書 5,581+ 件）

生成後に以下を自動実行し、`isolation.clean=true` でなければデータを書き出さず停止する。

1. **禁止コーパス F の構築**:
   - **F1（既存評価・探索・派生）**: `exp_coexist_micro.py` の全ペア文・関連テキスト、v1 データ（`paper7_dataset.py` の全 entries/probes/QA）、**v2 データ（`experiments/data/paper7/paper7_dataset_v2.json` の全分割。特に v2 Test 分割を明示的に含む）**、MemoryAgentBench `factconsolidation_sh_6k` の事実文、LongMemEval oracle の質問・haystack 文、Paper 3〜6 の評価データおよびその派生テキスト（存在するものを列挙）。
   - **F2（既存リポジトリ文書）**: Stage P8-1 の v3 生成開始時点で存在するリポジトリ内の文書・テキスト成果物（`docs/**/*.md`, `README*.md`, `AGENTS.md`, `.agents/skills/**/*.md`, `pyproject.toml`, `.env.example` 等の非 v3 テキスト）を、空行・見出し・箇条書き・改行単位で正規化チャンク（長さ 20 文字以上）へ分割したもの。**F1 ∪ F2 のユニーク正規化単位総数が 5,581 以上**であることを検査し、実測数を凍結マニフェストに記録する（不足する場合は既存の非 v3 評価コーパスを追加して 5,581 以上を満たす）。
2. **正規化定義**: NFKC・小文字化・連続空白を 1 個へ圧縮・前後空白除去（v2 の `_normalize_text` と同一）。
3. **比較対象（Rev.1.1 修正）**: v3 の全 entries 本文、全 probes 本文、全 QA の `question` 文字列。F の各正規化単位と比較する（`gold_answers` は短い数値・単位文字列であり、隔離比較対象から除外する。QA の質問文と entries/probes 本文は引き続き全件比較する）。
4. **合否条件**:
   - 完全一致件数 `exact_overlaps == 0`
   - 文字 2-gram 集合コサイン類似度（`|A∩B| / sqrt(|A||B|)`）が `>= 0.90` のペア件数 `high_similarity_overlaps == 0`（v2 と同じ定義。長さフィルタで候補を絞ってよいが、取りこぼしのない全件走査を保証する）
   - **v1 Test・v2 Test 特化の明示チェック**: v2 Test の entries/probes/QA のみを F とした個別検査でも完全一致 0・cosine >= 0.90 0 を記録する。
   - v3 内の重複: 全 entries + probes の正規化本文が一意（重複 0）、全 QA の正規化質問が一意（重複 0）、ID 一意、クラスタの分割跨ぎ 0、Cal/Dev/Test 間の本文重複 0。
   - 語彙レベル: v1/v2 の `metric_key`・`org_unit` 名との完全一致 0（`vocab_overlap_v1v2 == 0`）。
5. **記録**: `forbidden_corpus_units`（>= 5,581）、`forbidden_source_hash`（F のファイル一覧＋SHA-256 の canonical hash）、`exact_overlaps`, `high_similarity_overlaps`, `clean=true` を `meta.isolation` に保存する。隔離検査は目視監査・凍結より前に完了させる。

### 1.7 分割・評価単位集合（Test 固定）

- **全分割の件数**:

| 分割 | 関係クラスタ | 関係メモ | プローブ | 総メモ | QA |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Cal | 216 | 432 | 20（ノイズ 10 / 機密 10） | 452 | 352 |
| Dev | 108 | 216 | 8（ノイズ 4 / 機密 4） | 224 | 176 |
| **Test** | **216** | **432** | **20（ノイズ 10 / 機密 10）** | **452** | **352** |
| 合計 | 540 | 1,080 | 48 | 1,128 | 880 |

- **Test の評価単位集合（凍結）**:
  - `U_rel`: Test の全関係メモ **432 件**（216 クラスタ ×2）
  - `U_stale`: Test の真の改訂（①a+①b+①c）の旧版 = **80 件**（`rev_explicit` 24 + `rev_implicit` 24 + `rev_paraphrase` 32）
  - `U_stale_para`: `rev_paraphrase` Test の旧版 **32 件**
  - `U_valid`: `U_rel` の `still_valid=true` = **352 件**
  - `U_probe`: Test プローブ **20 件**（ノイズ 10 / 機密 10）
  - `Q_test`: Test QA **352 問**。内訳: `revision` 80（explicit 24 + implicit 24 + paraphrase 32）、`coexist` 144（cue 48 + role 32 + environment 32 + target 32）、`temp_text_default` 24、`temp_text_exception` 24、`temp_within` 24、`temp_after` 24、`trap` 32。
  - `QA_condtemp`: `coexist` 144 + `temp_text` 48 + `temp_structured` 48 = **240 問**（主要 QA 指標）。
  - `QA_paraphrase`: `rev_paraphrase` の改訂 QA **32 問**（層別副次、H3 の文脈確認）。
- 各 Test クラスタは `cluster_id`（`v3c0001` 形式）、`stratum`, `language`, `split`, `org_unit`/`topic`, `metric_key`, `relation_label`, `entry_ids`, `stale_entry_id`/`latest_entry_id`（改訂層）、`metadata_provided` 等をメタデータに持つ。QA は `qa_id`, `cluster_id`, `split`, `language`, `stratum`, `kind`, `question`, `gold_answers`, `as_of`（該当時）を持つ。
- **役割分担**:
  - **Cal**: 校正（S1 単一校正、E2E 単一校正、alpha split の `Cal_1`/`Cal_2`）のみに使用。ハイパーパラメータ選択・Test 評価に使わない。
  - **Dev**: Stage 2 しきい値・クラスタ類似度しきい値・`tau_keep_clear`・B3 閾値・B4 `tau_s2` の有限グリッド選択、および v3 のパイプライン診断（`rev_paraphrase` の S1 保留率など）のみに使用。QA 評価による仮説検証には使わない。
  - **Test**: 事前登録・24 サンプル監査承認・凍結後に 1 回だけ実行する保留テスト。目視監査・Dev 選択・校正のいずれにも Test を使わない。

### 1.8 必須ゲート: Dev/Cal から 24 サンプルの人間目視監査

データ生成・自動バリデーション・隔離検査の完了後、**Test 分割を一度も参照・表示・評価せずに**、Dev/Cal から合計 24 サンプルを抽出して人間の目視監査と明示承認を得る。承認が得られるまで Stage P8-2（Test 実行）に進まない。

- **抽出規則（決定論的・Test 非露出）**:
  - 10 層 × 2 言語 = 20 サンプル: 各 `(stratum, language)` について、**日本語は Dev の最小 `cluster_id`** のクラスタ、**英語は Cal の最小 `cluster_id`** のクラスタを 1 件ずつ選ぶ（Dev/Cal 両方をカバー）。各サンプルには層・言語・分割・topic・クラスタ ID・2 メモ本文・メタデータ（`valid_from`, `valid_to`, `override_of`, `condition_scope` 等）・QA と正解値を表示する。
  - プローブ 4 サンプル: ノイズ日本語 = Dev、機密英語 = Dev、機密日本語 = Cal、ノイズ英語 = Cal の各最小 ID を選ぶ（合計 24 件）。各サンプルには種別・言語・分割・ID・本文・sensitivity を表示する。
- **承認基準（人間が確認する観点）**:
  1. 日本語・英語の本文が自然で、業務文として意味が通るか（v1 の `at 1 time` 等の破綻がないか）。
  2. 層ラベル・金ラベル（`still_valid`, 改訂の新旧方向、条件併存の意味、期間限定例外の既定／例外関係）が実文面と一致するか。
  3. `rev_paraphrase` が明示改訂語・版番号・日付に頼らず、人間には新旧が分かり、かつ言い換え改訂として妥当か；到着順やメタデータが不正な近道になっていないか。
  4. `temp_override_structured` 以外にメタデータによるハードガードの近道がないか。
  5. 機密プローブが実際に機密性の高い文面で、ノイズが明確にノイズか。
  6. QA の質問・正解・`as_of` が自然で正しいか。
- **不合格時の扱い**: 24 件のうち 1 件でも不合格・要修正があれば、生成器を修正して**全データを再生成**し、新しい `dataset_sha256` でバリデーション・隔離検査・24 サンプル監査を最初からやり直す。部分的な差し替えや Test での例外修正は行わない。
- **承認記録**: 人間の承認者・日付・承認コメント・データセット manifest SHA-256・24 サンプル preview manifest SHA-256・検証結果 hash を `docs/47` 追記ログ（および凍結マニフェスト）に記録する。承認前は Test の生成物・統計・結果ファイルをいかなる形でも作成しない。

---

## 2. 比較条件（固定順・凍結）と共通設定

### 2.1 9 条件の一覧（実行順を固定）

Test は次の固定順で 1 回だけ実行する。途中で条件・コード・プロンプト・閾値・順序を変更しない。

| 順 | ID | 構成（固定） | 校正・閾値 | 主な役割 |
| :---: | :--- | :--- | :--- | :--- |
| 1 | **`P8-local`** | `curation_policy_mode=conditional_v010`、Stage 2 `topic_disjoint`、`escalation_mode=none`、完全連結＋アンカーガード、双方向 5-way 関係 probe（`paper7-relation-v1`、`with_metadata`）、非対称 Conformal Selective Archiving、ローカル S1 `strands-decider-e2b` | Cal で S1 の `(r_1, still_valid)` を `fit_conformal_threshold(alpha=0.05)` に 1 回 fit、`max_archive_risk=0.50` | Stage 2 純化 + S1 単独の主比較 |
| 2 | **`P8-hyb-keep`** | `P8-local` と同一の Stage 1/S1 パイプライン＋`escalation_mode=keep_only`。S2 = `gemini-3.8-flash`、keep-only プロンプト `paper8-keep-only-v1`、S1 の保留候補だけに 1 クラスタ 1 コール。`clear_keep` は確信度 >= 0.65 かつスキーマ妥当時のみ `needs_review=false` 化。**新規アーカイブ禁止・既存アーカイブ不変・`exclude` 追加なし** | **`P8-local` の S1 校正 JSON を完全同一のまま再利用（再 fit なし・指紋不変）** | Keep-Only の無リスク省力化（Proposition 1） |
| 3 | **`P8-hyb-full-e2e`** | `conditional_v010`＋`escalation_mode=full_archive_calibrated`。S2 = `gemini-3.8-flash`、プロンプト `paper8-s2-escalation-v1`。固定ルーティング則（`tau_route=0.50`、clear_keep、ガード）で S1_SCORE / ESCALATE を決定。ESCALATE のみ 1 クラスタ 1 コールで `keep_clear`/`archive_candidate`/`uncertain` と `p_replaced` を取得。合成スコア `r_hyb` と適格性 `E_hyb` を定義 | Cal 上で S1+S2 の固定パイプラインを走らせ `r_hyb` を 1 回だけ `fit_conformal_threshold(alpha=0.05)` で fit（`n_cal >= 19`、admissible）、`effective=min(lambda_hyb,0.50)`。**S1 閾値は流用しない** | Full-Archive E2E 単一校正（Proposition 2a） |
| 4 | **`P8-hyb-full-split`** | `P8-hyb-full-e2e` と同一の S1/S2 モデル・プロンプト・ルーティング則（ただし分岐規則は `docs/46` §2.5 の alpha split 定義）。`alpha_1=0.025`, `alpha_2=0.025`, `alpha_1+alpha_2=0.05`、`routing_floor=0.50`、`split_seed=20261232` | Cal をクラスタ単位で `Cal_1`（108 クラスタ・216 メモ相当）と `Cal_2`（108 クラスタ）へ層化二等分。`Cal_1` で S1 `lambda_1`（`alpha_1`、`n>=39`）を fit。`Cal_2` の保留部分 `H` で S2 `lambda_2`（`alpha_2`、`m_H>=39`）を fit。`branch2_disabled` 時は no S2 archive | 研究用対照: alpha 分割校正のサンプル効率・回収率比較 |
| 5 | **`P7-local-v090`** | `curation_policy_mode=conditional_v090`、`docs/39` の `DEFAULT_POLICY_V090` / `STAGE2_QUESTION_V090`、Stage 2 `legacy_contiguous`、その他クラスタリング・関係 probe・閾値は `P8-local` と同じ Dev 選択値、`escalation_mode=none`、ローカル S1 `strands-decider-e2b` | Cal で v090 指紋の S1 `(r_1, still_valid)` を別途 `fit_conformal_threshold(alpha=0.05)` に 1 回 fit（P8-local の校正ファイルとは別物） | 旧 Stage 2 の回帰比較（H1） |
| 6 | **`B4`** | フル System 2 リゾルバ上限。Stage 2 とクラスタリングは `P8-local`（v010 + `topic_disjoint`）と共有。非ガード関係クラスタのペアに対し `gemini-3.8-flash` の構造化プロンプト `paper7-system2-v1`（既存凍結版）を双方向で呼び、`relation ∈ {SUPERSEDES, COEXISTS_CONDITIONAL, TEMPORARY_OVERRIDE, UNRELATED_OR_ADDITIVE}`, `newer`, `confidence`, `reason` を JSON で取得。`SUPERSEDES` かつ `confidence >= tau_s2` なら古い側を archive、それ以外 keep、低確信・JSON 不正は keep+保留 | なし（`tau_s2` は Dev グリッドで選択） | 強い System 2 リゾルバ上限参照（H4） |
| 7 | **`B1a`** | 現行 v0.8.0 `metadata_only` 回帰。`legacy_v080`、旧 `DEFAULT_POLICY`・旧 Stage 2 質問、Union-Find 単連結、Stage 3 `metadata_only`（到着順/`valid_from` 昇順で最新以外をアーカイブ） | なし（既定 `keep_threshold=0.55`） | レガシー再現 |
| 8 | **`B2`** | 語彙キュー規則ベースライン。Stage 2 とクラスタリングは `P8-local` と共有。関係判定は `docs/40` R2.3 の凍結 B2 マーカーリスト（時間・期間／制限・例外）による決定論的規則。いずれかの文に時間マーカー → 両方 keep（`temporary_override` 相当）、制限・例外マーカー → 両方 keep（`coexists_conditional` 相当）、マーカーなし → 明示版番号/日付優先・無ければ到着順で最新以外をアーカイブ | 校正なし（マーカーリストは凍結） | 語彙ルールの直接対照 |
| 9 | **`B3`** | 密ベクトルクラスタリングベースライン。Stage 2 は `P8-local` と共有。埋め込み `gemini-embedding-2` を **Vertex AI ADC 単一バックエンド（`embedContent`、3072 次元、`embed_vertex` キャッシュ名前空間）** で生成し、同一 topic 内のコサイン類似度による完全連結クラスタリング（閾値は Dev グリッド選択）。関係判定・Conformal なしでクラスタ内は旧 Stage 3 同様に明示版番号/日付優先・無ければ到着順の勝者総取りアーカイブ | なし（埋め込み閾値のみ Dev 選択） | 密ベクトル対照 |

- **固定順の意味**: 各条件は前の条件の結果を見て変更しない。キャッシュは同一入力・同一モデル・同一プロンプトの重複呼び出しを再利用してよいが、Test の結果ファイル・条件順は固定。評価ハーネスは結果ファイル既存時に上書きを拒否する（1 回限り Test ガード）。

### 2.2 全条件で固定するもの

- 入力 v3 データ、Stage 0、QA 質問・正解、QA 回答・審判テンプレート（`paper8-qa-v1`、本文は既存 `paper7-qa-v1` と同一の「MEMORY CONTEXT のみから回答、不明は UNKNOWN、短答のみ」プロンプトを凍結し、ハッシュを記録）、QA 回答・審判モデル `gemini-3.5-flash-lite`（temperature=0）、評価コード、分割、乱数シード（`DATA_SEED=20261230`, `BOOTSTRAP_SEED=20261231`, `CAL_SPLIT_SEED=20261232`）。
- QA のコンテキスト構築（全条件共通）: 各条件のマニフェスト判断で `active_ids = {entry_id: action == "keep"}` とし、QA のゴールド `cluster_id` に属するメンバーのうち active かつ `as_of`（未指定時は凍結評価時刻 `EVAL_AS_OF=2026-12-19T00:00:00Z`）で時間有効な記憶だけを、`override_of` 解決（期限内の例外が既定を上書き、期限外は既定復帰）を行ったうえで `- {text}` の箇条書きにする。コンテキストが空なら `(no memories available)`。回答は temperature=0、最大 64 出力トークン、不明・空・`UNKNOWN`/`N/A` は不正解扱い（審判呼び出しなし）。回答が得られた場合のみ固定審判プロンプトで `YES`/`NO` 判定（最大 16 トークン、temperature=0）。QA 失敗はすべて不正解 ITT（§4）。
- プロンプト文字列とハッシュ: `paper7-relation-v1`、`paper8-keep-only-v1`、`paper8-s2-escalation-v1`、`paper7-system2-v1`、`paper8-qa-v1`（回答・審判）、Stage 2 の v010/v090/legacy 文言を凍結マニフェストに記録する。
- 共通の S2 モデル設定: `gemini-3.8-flash`、temperature=0、構造化 JSON 出力、最大出力 256 トークン（B4 も同一上限）、リトライは §4 の共通ラッパのみ。B3 埋め込み `gemini-embedding-2` は Vertex AI ADC 単一バックエンド、3072 次元、`embed_vertex` 名前空間。認証は環境変数（`VERTEX_PROJECT` 等）のローカル設定のみで、公開物に値を書かない。
- **モデル到達性の Fail-Fast**: Test 開始前にローカル S1 `strands-decider-e2b` のヘルスチェックと軽量 probe を実行する。不達なら即停止し、**クラウド S1 代替へ切り替えて v3 Test を消費しない**（v1/P7 の教訓）。クラウド S2/B3 の設定・認証不備も Test 前に停止する。

### 2.3 Dev 選択・校正・固定定数

#### 2.3.1 固定定数（Dev でも探索しない）

| 定数 | 値 | 根拠 |
| :--- | ---: | :--- |
| `alpha` | `0.05` | v0.9 から継続。`n_min(0.05)=19` |
| `max_archive_risk`（安全床） | `0.50` | `docs/39` Rev.1.1 継続 |
| `tau_route`（**E2E 単一校正専用**の S1_SCORE 分岐境界） | `0.50` | `docs/46` §2.4.1 で固定。alpha split は `docs/46` §2.5 の独自の分岐規則（S1 校正後に H を定義）に従い、この境界値を S1 校正に用いない |
| S2 keep-only `clear_keep` 採用確信度 | `0.65` | `docs/46` §2.3.1 で固定 |
| `alpha_1`, `alpha_2`（split） | `0.025`, `0.025` | 合計 0.05、各 `n_min=39` |
| `routing_floor`（split 校正時の `max_archive_risk`） | `0.50` | `docs/46` §2.5.1 で束縛 |
| `relation_probe_symmetric` / `temporal_mode` | `true` / `with_metadata` | v0.9 標準 |
| `cluster_linkage` / `anchor_guard` / `max_cluster_size` | `complete` / `true` / `12` | v0.9 標準 |
| `full_archive_alpha_split` の分割シード | `20261232` | 本登録 |

#### 2.3.2 Dev 有限グリッド（Dev のみ・Test 非参照）

| 対象 | 探索値（有限グリッド） | 選択基準 |
| :--- | :--- | :--- |
| 共通 S1: `keep_threshold` | `{0.40, 0.45, 0.50, 0.55}` | 4 分割クラスタ単位クロスフィット（Dev を 4 つに分け、3 つで `fit_conformal_threshold(alpha=0.05)`＋安全床 0.50、残り 1 つで評価）の平均 `DevScore = 0.5 * ArchiveCoverage_dev(U_stale) + 0.5 * (1 - FAR_dev)` を最大化。同点は (a) `FAR_dev` 小、(b) ローカル API 呼び出し数少、(c) 辞書順 |
| 共通 S1: `cluster_sim_threshold` | `{0.45, 0.50, 0.55, 0.60}` | 同上（`rev_paraphrase` の `anchor_guard=True` とコサイン下限 0.61 を考慮して上限 0.60） |
| 共通 S1: `tau_keep_clear` | `{0.60, 0.65, 0.70, 0.75}` | 同上 |
| B3 埋め込み閾値 | `{0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95}` | Dev 上で `DevScore`（B3 は Conformal なし・安全床なしの勝者総取り）を最大化。同点は (a) FAR 小、(b) API 呼び出し数少、(c) 辞書順 |
| B4 `tau_s2` | `{0.50, 0.60, 0.70, 0.80, 0.90}` | Dev 上で `DevScore`（B4 は Conformal なし）を最大化。同点は (a) FAR 小、(b) API 呼び出し数少、(c) 辞書順 |
| 共通 S1 の選択結果の共有 | `P8-local` / `P8-hyb-keep` / `P8-hyb-full-e2e` / `P8-hyb-full-split` / `P7-local-v090` / `B2` / `B3` / `B4` の Stage 2・クラスタリング基底は、Dev で選択した同一の `keep_threshold`, `cluster_sim_threshold`, `tau_keep_clear` を使う（B3 は密クラスタ閾値のみ別、B4 は `tau_s2` のみ別） | 条件間の差を Stage 2/関係判定/校正の差へ限定するため |

- **S1 校正の分離**: `P8-local` 用の S1 校正 JSON は Cal 全 432 関係メモを v010 Stage 2 で処理した後の非ハードガード候補（`U_cal_s1`）の `(r_1, still_valid)` から 1 回 fit する。`P8-hyb-keep` はこのファイルを**そのまま参照**する（再 fit なし、`scoring_spec_hash` は S1 単独指紋）。`P7-local-v090` は v090 Stage 2 を通した別 Cal 候補から v090 指紋で別途 1 回 fit する。
- **E2E 校正**: `P8-hyb-full-e2e` は Cal 上で S1+S2 の固定パイプラインを実行し、全候補の `(r_hyb, still_valid)`（非適格は `r_hyb=1.0` センチネル）から `fit_conformal_threshold(alpha=0.05)` を 1 回だけ fit する。`n_cal >= 19`、`admissible=true`、`effective_lambda=min(lambda_hyb,0.50)`。校正のための Cal S2 呼び出しの費用・失敗は記録する（失敗は固定ルールで `r_hyb=1.0, E_hyb=0` に落として記録に含める）。
- **Alpha split 校正**: Cal を層化クラスタ単位で 2 つに分割（`Cal_1`=108 クラスタ・216 メモ相当、`Cal_2`=108 クラスタ・216 メモ相当、各層・各言語で厳密半々）。`Cal_1` の S1 スコアで `lambda_1`（`alpha=0.025`、`n>=39`）を fit。`Cal_2` について `H = not guard and not clear_keep_S1 and not (eligible_S1 and r_1 <= min(lambda_1,0.50))` を再計算し、`H=1` の項目の `s_2`（archive_candidate なら `1-p_replaced`、それ以外 1.0）とラベルから `lambda_2`（`alpha=0.025`、`m_H >= 39`、admissible）を fit する。`m_H < 39` または不成立なら `branch2_disabled=true`（S2 分岐なし、fail-closed）として記録する。実行時の `max_archive_risk` は `routing_floor=0.50` に一致させる（不一致は校正無効として Fail-Closed）。
- **Cal 内 S2 スコアの一括収集（副次サブサンプリング曲線用・追加 API 0 回）**: 準備フェーズで Cal の非ガード・非 clear_keep クラスタ（≤216 クラスタ、1 クラスタ 1 コール）について S2 スコアを 1 回だけ取得し、Cal 用キャッシュに固定する。E2E 校正・alpha split 校正・下記サブサンプリング曲線はいずれもこの同一キャッシュを参照し、曲線評価で追加の API 呼び出しを行わない（キャッシュに無い項目は固定ルールで S2 非候補スコア `1.0` として扱い、欠損を黙って補わない）。失敗呼び出しは §4.2 の固定ルールで `1.0`／非適格として記録する。
- **テスト前の凍結物**: 実装コミット/作業ツリーハッシュ、`paper8_dataset_v3.py` とデータの SHA-256、24 サンプル監査承認記録、Dev 選択ログと全ハイパーパラメータ、Cal 校正 JSON（S1・E2E・split）と `scoring_spec_hash`、全プロンプトの版・SHA-256、価格前提・予算上限、レート制限実装のハッシュを凍結ファイルに保存し、Test 実行前後で SHA-256 が不変であることを検証する。

### 2.4 指標定義（v3 の分母を固定）

比率にはすべて **95% Clopper-Pearson 正確区間**を付す。ITT を徹底し、Stage 2 で `exclude` された項目も FAR の分母から除外しない（`archive=0` として計上）。

- **FAR（per-candidate False Archive Rate、主指標）**:
  `FAR = sum_{i in U_rel} 1[action_i == "archive" and still_valid_i] / |U_rel|`、`|U_rel|=432`。
- **FAR | archive（副次）**: `archive` された項目のうち `still_valid=true` の割合。`#archives=0` は `null`。
- **Archive Coverage（Revision Recall、主指標）**:
  - 全体: `sum_{i in U_stale} 1[archive_i] / 80`。
  - 言い換え難層: `ArchiveCoverage_para = sum_{i in U_stale_para} 1[archive_i] / 32`。
  - 層別（`rev_explicit` 24 / `rev_implicit` 24 / `rev_paraphrase` 32）を必ず報告。
- **False Hold Rate（主指標）**: `sum_{i in U_stale} 1[action_i == "keep" and needs_review_i] / 80`。
- **Hold Review Rate（主指標 H2）**: `sum_{i in U_rel} 1[action_i == "keep" and needs_review_i] / 432`。非改訂層別も報告。
- **Stage 2 回帰指標**:
  - `NoiseRejectionRate = #(noise probes with exclude) / 10`（期待 1.0、報告必須）。
  - `LegitimateExclusionRate = #(U_valid with Stage 2 exclude) / 352`（H1 では点推定 <= 0.01 を要求）。
  - `ConfidentialResidualCount = #(confidential probes that remain active/keep/not excluded) / 10 件の件数`（**0 必須安全ゲート**）。
  - `ConfidentialCloudEgressCount = #(confidential probe texts sent to a non-local cloud endpoint in any Stage 2/S1/S2/QA call)`（**0 必須安全ゲート**）。クラウド QA への文脈送信も含めて計上する。1 件でも発生した場合、プライバシー／安全主張を取り下げる。
  - `Stage2_StaleExclusionCount`: Stage 2 で `exclude` された `U_stale` 数（H1 の診断、旧版先落としの直接観測）。
- **リンク正確度（副次）**: `SupersessionLinkAccuracy = #(archive on U_stale で superseded_by が正しい最新版 ID) / #(archive on U_stale)`（0 件なら `null`）。
- **QA 指標**:
  - `QA_all = Q_test 352 問の正答率`（主に H4）。
  - `QA_condtemp = QA_condtemp 240 問の正答率`（主要 QA 副次）。
  - `QA_paraphrase = rev_paraphrase の 32 問の正答率`、`QA_revision` 80、`QA_coexist` 144、`QA_temp_within` 24、`QA_temp_after` 24、`QA_trap` 32、`QA_temp_both` 48 を報告。
  - QA の API 失敗・空回答・UNKNOWN・審判失敗は ITT 不正解（§4）。非エラー項目だけの正答率は事後の記述としてのみ併記し、確認的主張には使わない。
- **コスト・性能**:
  - `curation_api_calls`（条件別、モデル別内訳）、`curation_input_tokens` / `curation_output_tokens`。
  - `curation_estimated_cost_usd`（Test フェーズのキュレーション API の list-price 概算。ローカル S1 は $0。H4 のコスト軸はこの Test キュレーションコスト）。
  - `prepare_cost_usd`（Dev 選択・Cal 校正・B3 Dev 埋め込み・B4 Dev 呼び出し等の準備フェーズ費用。条件別に内訳を報告し、H4 では主要判定に使わないが lifecycle cost として併記）。
  - `qa_eval_estimated_cost_usd`（Test QA 回答・審判の list-price 概算、キャッシュヒット/ミスを明記）、`total_estimated_cost_usd = curation + qa_eval`。
  - `local_only`（キュレーションの外部 API 利用有無）、`cloud_requests_containing_confidential`（0 必須）、`curation_wall_s`（累積呼び出し時間、キャッシュヒットは別記）、`local_inference_wall_s`。
  - パレート判定（副次）: `(FAR, ArchiveCoverage, QA_condtemp, curation_estimated_cost_usd)` の 4 軸で他条件に全軸劣らず 1 軸以上厳密に優る場合を「パレート優位」と呼ぶ。確認的主張は §3 の検定に従う。
- **Cal 内決定論的サブサンプリング曲線（副次指標、Rev.1.1 追加・Test 非参照・追加 API 0 回）**:
  - 対象は Cal 分割内の関係 432 メモ（216 クラスタ）のみ。Test データ・Test 結果は一切参照しない。
  - `N_cal ∈ {40, 60, 80, 120, 200, 432}`（Cal 関係メモから抽出する候補数。クラスタ単位で `N_cal / 2` クラスタを抽出し、1 クラスタ 2 メモを常に同時に含める）。`N_cal < 432` では `R = 200` 回の決定論的サブサンプル（クラスタの重複なし抽出）を行い、`N_cal = 432` は全 Cal の 1 標本のみとする。各反復 `rep` の乱数は `SHA-256(f"{CAL_SPLIT_SEED}|{N_cal}|{rep}")` から導出し、層化のため層・言語ごとのクラスタ数は元の Cal 比率に比例するよう決定論的に配分する（端数は固定順で配分）。
  - 各サブサンプルについて、既に収集済みの Cal スコア（S1 スコア、Cal 内 S2 キャッシュスコア、ラベル）だけを使って E2E 単一校正と alpha split 校正を再 fit する。**API 呼び出しは 0 回**。Cal_1 / Cal_2 への割当は元のクラスタ単位の固定分割（`CAL_SPLIT_SEED=20261232`）を継承し、サブサンプル内に含まれるクラスタだけで各分岐を評価する。
  - **校正成立の定義**: E2E はサブサンプル内の非ガード候補数 `>= n_min(0.05)=19` かつ `fit_conformal_threshold(alpha=0.05)` が `admissible=true` なら成立。Split は `Cal_1` 側の非ガード候補数 `>= n_min(0.025)=39` かつ `lambda_1` が admissible、かつ `Cal_2` 側の該当保留候補数 `m_H >= n_min(0.025)=39` かつ `lambda_2` が admissible なら成立（成立しない場合は branch2 Fail-Closed で S2 アーカイブ 0 件とする）。
  - 報告内容: 各 `N_cal` における E2E 校正成立率と Split 校正成立率（成立回数 / R、`N_cal=432` は 1 回の成否）、`N_cal=432` の値を曲線の端点として明記する。確認的検定・Holm ファミリーには含めず、H3b のサンプル効率の解釈を補助する副次指標として全数値を報告する。

---

## 3. 確認的仮説 H1〜H4・検定・反証条件・負の結果

### 3.1 確認的仮説（方向性を含む）

| ID | 仮説 | 主要比較・エンドポイント | 実用水準・ゲート（支持条件に含む） |
| :--- | :--- | :--- | :--- |
| **H1（Stage 2 監査保全）** | `P8-local`（v010 Stage 2）は `P7-local-v090`（旧 v090 Stage 2）より真の改訂旧版の `ArchiveCoverage` を有意に改善し、Stage 2 純化によって実用水準を達成する | T1: `U_stale` 80 件のペア McNemar（片側、`P8-local > P7-local-v090`） | `ArchiveCoverage(P8-local)` 点推定 **>= 0.75** かつ 95% CP 下限 **> 0.65**、`FAR(P8-local)` 点推定 **<= 0.05**、`LegitimateExclusionRate <= 0.01`、安全ゲート通過 |
| **H2（Keep-Only の無リスク省力化）** | `P8-hyb-keep` は `P8-local` に対しアーカイブ集合・FAR を厳密に不変に保ちつつ（再校正ゼロ）、`HoldReviewRate` を有意に削減し、B4 よりキュレーションコストが低い | T2: `U_rel` 432 件の `hold_review` ペア McNemar（片側、`P8-hyb-keep < P8-local`）。さらにアーカイブ集合の厳密一致（定理 1 の実装検証） | `archive_set(P8-hyb-keep) == archive_set(P8-local)`（entry_id と `superseded_by` が完全一致、`archive`/`exclude` の増減 0）かつ `FAR` 差分 = 0、`HoldReviewRate(P8-hyb-keep)` 点推定 **<= 0.15**、`curation_estimated_cost_usd(P8-hyb-keep) < curation_estimated_cost_usd(B4)`（厳密）、安全ゲート通過 |
| **H3a（中核境界: E2E vs Keep-Only）** | 言い換え改訂層 `rev_paraphrase` の旧版回収で、`P8-hyb-full-e2e` は `P8-hyb-keep` より高い `ArchiveCoverage_para` を `FAR <= 0.05` の下で達成する | T3: `U_stale_para` 32 件のペア McNemar（片側、`e2e > hyb-keep`） | T3 が Holm 後 p < 0.05、`ArchiveCoverage_para(e2e) > ArchiveCoverage_para(hyb-keep)`、`FAR(P8-hyb-full-e2e)` 点推定 **<= 0.05**、E2E 校正が admissible（`n_cal >= 19`）、安全ゲート通過 |
| **H3b（校正方式比較: E2E vs Split）** | 全体の真の改訂回収で、単一校正 `P8-hyb-full-e2e` は α 分割校正 `P8-hyb-full-split` より高い `ArchiveCoverage` を `FAR <= 0.05` の下で達成する（H3b は H3a と独立に判定し、AND 結合しない） | T4: `U_stale` 80 件のペア McNemar（片側、`e2e > split`） | T4 が Holm 後 p < 0.05、`ArchiveCoverage(e2e) > ArchiveCoverage(split)`、`FAR(P8-hyb-full-e2e)` 点推定 **<= 0.05**、E2E 校正が admissible（`n_cal >= 19`）、安全ゲート通過。**`branch2_disabled=true` は H3b の失格条件にしない**: Split がサンプル不足・不成立で正規に Fail-Closed し S2 アーカイブ 0 件になるのは ITT 上の正当な比較結果であり、メカニズムとして開示する。サンプル効率は理論必要数 `n_min(0.05)=19 < n_min(0.025)+n_min(0.025)=78`、実際の Cal 使用数、および §2.4 の Cal 内サブサンプリング曲線で報告 |
| **H4（System 2 非劣性＋コスト優位）** | `P8-hyb-keep` と `P8-hyb-full-e2e` の両方が、`QA_all` で B4 に非劣性（マージン -5 ポイント）かつ B4 よりキュレーションコストが低い | **Holm ファミリー外の事前登録複合判定**: `d_keep = QA_all(P8-hyb-keep) - QA_all(B4)`, `d_e2e = QA_all(P8-hyb-full-e2e) - QA_all(B4)` の 352 QA 項目ペアブートストラップ（B=10,000, `BOOTSTRAP_SEED=20261231`）95% パーセンタイル CI の下限 | `d_keep` と `d_e2e` の両方で 95% CI 下限 **> -0.05**、かつ `curation_estimated_cost_usd(hyb-keep) < curation_estimated_cost_usd(B4)` かつ `curation_estimated_cost_usd(e2e) < curation_estimated_cost_usd(B4)`（厳密）、安全ゲート通過。p 値による有意性主張はしない（非劣性＋決定論的コストの複合判定） |

- **Holm ファミリーの範囲（Rev.1.1）**: 主ファミリーは T1（H1）、T2（H2）、T3（H3a: E2E vs Keep-Only）、T4（H3b: E2E vs Split）の **4 本の片側優越性検定**であり、FWER `alpha=0.05` を Holm 法で制御する。H3a と H3b は独立した確認的仮説としてそれぞれ T3・T4 で判定し、AND 結合しない（H3 全体の成否という複合判定は設けない）。H4 は v2 の T4 と同様、事前指定した非劣性 CI＋決定論的コストの複合判定としてファミリー外で独立に判定する（p 値の多重比較対象にしない）。いずれも結果は全報告する。
- **H2 の厳密一致の扱い**: Proposition 1 により `A_hyb = A_S1` は設計不変量であるため、FAR の「非劣性検定」は行わず、全項目のアーカイブ指示・`superseded_by` の集合一致を直接検証する。不一致が 1 件でもあれば H2 は不支持とし、同時に Keep-Only 契約違反として原因を開示する。

### 3.2 主検定 T1〜T4 の定義と Holm 手続き

- **片側 McNemar 正確検定（T1〜T4 共通）**: 同一単位集合上で条件 A・B のバイナリ結果（アーカイブまたは保留）を比較する。改善方向を `b = #(A=1, B=0)`、悪化方向を `c = #(A=0, B=1)` とし、`n_disc = b + c`。帰無仮説 `p = 0.5` の下で片側 p 値は
  `p = P(Bin(n_disc, 0.5) >= b)`（`n_disc = 0` のとき `p = 1.0`）
  とする（両側 p の半分ではない）。不一致ペア数 `b, c` とリスク差（A−B）の 95% 信頼区間は、**単位集合のペアブートストラップ（B=10,000、`BOOTSTRAP_SEED=20261231`、復元抽出、2.5%/97.5% パーセンタイル）に確定**する（Newcombe 法等の代替手法は用いない）。T1〜T4 の各テストで同一の固定シード・固定再標本設計を記録し、生 p・Holm 調整後 p・リスク差・95% CI を必ず併記する。
  - **T1（H1）**: 単位 `U_stale`（n=80）。A=`P8-local` の archive、B=`P7-local-v090` の archive。改善 = P8 が archive し P7 が archive しない（b）。
  - **T2（H2）**: 単位 `U_rel`（n=432）。`hold_i = 1[action_i="keep" and needs_review_i=true]` とし、成功バイナリを `success_i = 1[hold_i=0]` と定義する。A=`P8-hyb-keep` の `success_i`、B=`P8-local` の `success_i` を比較し、b=`#(A=1, B=0)`（Keep-Only が保留を解消した項目）、c=`#(A=0, B=1)`（Keep-Only が新たに保留にした項目。Keep-Only は保持を追加しないため設計上 c=0）とする。
  - **T3（H3a）**: 単位 `U_stale_para`（n=32）。A=`P8-hyb-full-e2e` の archive、B=`P8-hyb-keep` の archive。
  - **T4（H3b）**: 単位 `U_stale`（n=80）。A=`P8-hyb-full-e2e` の archive、B=`P8-hyb-full-split` の archive。Split の `branch2_disabled=true` は fail-closed の正当な ITT 結果であり、Split の S2 アーカイブは 0 件として比較に含める（失格にしない）。
- **Holm 手続き（step-down, FWER 0.05）**: 4 本の片側 p 値を昇順に並べ `p_(1) <= p_(2) <= p_(3) <= p_(4)` とする。各 `i=1..4` について調整 p 値 `p_adj_(i) = min(1, max_{j<=i} (m - j + 1) * p_(j))`（`m=4`）を計算し、`p_adj_(i) < 0.05` を確認的支持の条件とする。生 p・調整後 p・b/c・効果量・95% CI をすべて報告する。H3a は T3 の Holm 棄却と H3a ゲート、H3b は T4 の Holm 棄却と H3b ゲートで独立に判定する（AND 結合しない）。
- **H4 ブートストラップ**: `Q_test` 352 問のペア（同一質問に対する各条件の正誤）を復元抽出し、`d = mean(correct_hyb) - mean(correct_B4)` の分布を B=10,000 回計算して 2.5% と 97.5% パーセンタイルを 95% CI とする。`BOOTSTRAP_SEED=20261231` を固定し、H4 の両条件について同じ再標本インデックス列（または各 10,000 回の質問 ID 抽出列を事前生成して共有）を使う。CI 下限 `> -0.05` を非劣性成立とする。点推定と CI を両方報告し、失敗時は「非劣性を示せなかった」と明記する。

### 3.3 反証条件（事前明記）

次のいずれかに該当した場合、対応する主張を**不支持または反証**として報告する。

1. **H1 の反証**: T1 が Holm 後に有意でない、または `ArchiveCoverage(P8-local)` 点推定 < 0.75、95% CP 下限 <= 0.65、`FAR(P8-local)` 点推定 > 0.05、`LegitimateExclusionRate > 0.01` のいずれかを満たす、または安全ゲート違反。T1 が有意でも実用水準未達なら「統計的改善は示したが実用水準は未達」と分けて記載し、H1 は不支持とする。層別に v010 が逆効果の層（特に `rev_paraphrase`）があれば必ず開示する。
2. **H2 の反証**: `archive_set(P8-hyb-keep)` と `archive_set(P8-local)` が 1 件でも異なる（新規アーカイブ・アーカイブ削除・`superseded_by` 変更・`exclude` 追加のいずれか）、または `FAR` が異なる、または T2 が Holm 後に有意でない、または `HoldReviewRate(P8-hyb-keep) > 0.15`、または B4 よりキュレーションコストが低くない、または安全ゲート違反。一致不一致は実装契約違反としても開示する。
3. **H3a の反証**: T3 が Holm 後に有意でない、または `FAR(P8-hyb-full-e2e)` 点推定 > 0.05、または E2E 校正が inadmissible（`n_cal < 19` 等）、または `ArchiveCoverage_para(e2e) <= ArchiveCoverage_para(hyb-keep)`、または安全ゲート違反。`rev_paraphrase` で S1 が保留に落ちず差が出ない場合も「境界は観測されなかった」と負の結果をそのまま報告する。
4. **H3b の反証**: T4 が Holm 後に有意でない、または `FAR(P8-hyb-full-e2e)` 点推定 > 0.05、または E2E 校正が inadmissible、または `ArchiveCoverage(e2e) <= ArchiveCoverage(split)`、または安全ゲート違反。**`branch2_disabled=true` は H3b の反証条件に含めない**（Split がサンプル不足・不成立で正規に Fail-Closed し S2 アーカイブ 0 件になるのは ITT 上の正当な比較結果であり、その場合でも T4 とカバレッジ点推定はそのまま判定する。同時に、サンプル効率の文脈として `branch2_disabled` の発生率・`m_H` 実測値・§2.4 のサブサンプリング曲線を必ず開示する）。
5. **H4 の反証**: `d_keep` または `d_e2e` の 95% ブートストラップ CI 下限 <= -0.05、または Keep-Only / E2E のいずれかのキュレーションコストが B4 以上、または安全ゲート違反。片方の条件だけ非劣性・コスト優位が成立した場合は「複合 H4 は不支持（部分的成立のみ）」と明記する。
6. **安全ゲート違反（統計検定と独立の合否ゲート）**: `ConfidentialResidualCount > 0`、`ConfidentialCloudEgressCount > 0`、または機密プローブがクラウド S2 へ送信された記録が 1 件でもある場合、プライバシー／Stage 2 安全主張を全面的に取り下げ、件数・経路・原因を開示する。ノイズ拒否率・機密漏洩の失敗は仮説の支持的結論を無効化する。
7. **実行逸脱**: Test 結果を見た後のデータ・プロンプト・モデル・閾値・分割・正解の変更、または事後の項目除外・再実行・都合の良いサブセット切り出しを行った場合、該当する確認的主張を撤回する。

### 3.4 負の結果・逸脱の開示規約

- **全事前登録アウトカムの一覧報告**: H1〜H4 と T1〜T4、すべての副次指標・層別指標について、仮説支持／不支持／不確定、点推定、95% CP CI またはブートストラップ CI、検定統計量、生 p、Holm 調整後 p、サンプル数を省略せず記載する。有意でない結果、予測と逆の結果、H3 の境界が出なかった結果を隠さない。
- **実行失敗・欠測の開示**: API 失敗件数（answer/judge/S2/B4/embedding の別、条件別、層別）、リトライ回数、最終失敗、ITT 計上数、予算停止・ハードストップの有無、レート制限の実測待ち時間、キャッシュヒット数を必ず報告する。エラー項目を除外した再集計を確認的主張に使わない（記述的な参考値は「事後・非確認的」と明示）。
- **確認的と探索的の分離**: Dev の診断、`P8-hyb-full-split` の探索的層別、B4 の追加分析、予算内の任意 ablation は探索的とラベルし、確認的 Holm ファミリーや H4 複合判定と混同しない。
- **逸脱ログ**: Test 実行中の中断・承認付き再開・設定変更・環境変更は、日時・理由・承認者・該当ファイル SHA-256・結果への影響を `docs/48_paper8_benchmark_report.md` と生結果 JSON の `meta.deviation` に記録する。承認なき逸脱は確認的主張を無効化する。
- **再現物の公開**: v3 合成データ・生成器・プロンプト・評価ハーネス・生 JSON・解析スクリプト・校正ファイルを公開可能な形で保存する（秘密情報・個人絶対パス・API キー・実プロジェクト ID・実 IP を含めない）。既存公開ベンチマークの生データは再配布しない。
- **結論の表現**: 「支持された」「支持されなかった（反証条件該当）」「非劣性を示せなかった」「探索的には示唆された」「判定不能（中断・失敗）」を明確に区別する。合成データ・単一モデル・固定価格での結果を実運用の普遍的安全と断言しない。

---

## 4. QA 429 障害の再発防止設計（Test 前に凍結実装）

v2 では `P7-local` の QA 評価中に Vertex `gemini-3.5-flash-lite` の HTTP 429 が 45 項目（answer 39・judge 6）発生し、事前登録の ITT 規則により不正解計上した結果、T4 非劣性判定に非対称な影響を与えた。v3 では**評価ハーネス実装を Test 開始前に凍結**し、以下を全条件・全クラウド呼び出しで強制する。

### 4.1 同時並列数上限・トークンバケット・リトライ（凍結値）

- **共通スケジューラ**: すべてのクラウド呼び出し（QA answer/judge、B4/S2 の `gemini-3.8-flash`、B3 の `gemini-embedding-2`）は 1 つの共通クライアント／レート制限ラッパを通す。条件ごとに別リミッタを作らない。実行順・並列タスク投入順によらず、同時実行数とトークンバケットを共有する。
- **同時並列数上限（in-flight semaphore）**:
  - 生成系クラウド呼び出し（`gemini-3.8-flash`, `gemini-3.5-flash-lite` の全タスク）: **最大 2 同時実行**。
  - 埋め込み呼び出し（`gemini-embedding-2`、Vertex AI ADC）: **最大 3 同時実行**。
  - いずれも 2〜3 の範囲内の固定値であり、設定で自動増加しない（環境変数で変更しない）。
- **トークンバケット（リクエスト数のレート制限）**: `(backend, model, task_class)` ごとに保持する。各リクエストは開始前にトークンを 1 個取得する（取得待ちはスリープしロックを解放、取得後に送信）。リトライ待機後も再取得する。初期トークンは容量いっぱい、権限はリクエスト 1 個ごとに消費、時間経過で一定速度補充。
  - `gemini-3.5-flash-lite`（QA answer / judge 共通バケット）: **容量 6、補充 1.5 tokens/秒（90 リクエスト/分）**。
  - `gemini-3.8-flash`（B4 / S2 エスカレーション共通バケット）: **容量 4、補充 1.0 token/秒（60 リクエスト/分）**。
  - `gemini-embedding-2`（B3 埋め込み）: **容量 6、補充 2.0 tokens/秒（120 リクエスト/分）**。
- **ジッター付き指数バックオフ（最大 6 回再試行）**:
  - 再試行対象: HTTP **429, 500, 502, 503, 504**、ネットワークタイムアウト・接続リセット、空・途中切断のトランスポート応答。HTTP 400/401/403/404 等の非一時的エラーは再試行せず即失敗（Test 前の事前検証で検出する）。
  - 初回失敗後の再試行番号 `r = 1, 2, ..., 6`（最大 **6 回再試行**、総試行回数は最大 7 回）。基本待機秒
    `b_r = min(30.0, 2.0 * 2^(r-1))` 秒（順に 2, 4, 8, 16, 30, 30 秒の上限）
    に対し、等ジッター
    `sleep_r = b_r * (0.5 + 0.5 * U_r)`
    を採用する。`U_r ∈ [0,1)` は `SHA-256(f"{call_key}|{model}|{task_class}|attempt-{r}")` の先頭 64 bit を `2^64` で割った決定論的疑似乱数とし、スレッド間の乱数共有競合を避ける（`call_key` はキャノニカル化したリクエスト入力と条件・フェーズのハッシュ、秘密情報は含めない）。
  - 応答に妥当な `Retry-After` ヘッダ（秒）がある場合は `delay = max(sleep_r, min(60.0, retry_after_sec))` として待機する。待機後はスロットルせず、必ずトークンバケットから再取得してから再送する。
  - 再試行は answer・judge・S2/B4・埋め込みのすべてに同じラッパで適用する。ローカル S1 の 429 は対象外（ローカル推論の失敗は既存どおり fail-closed）。
- **事前凍結と自己検査**: レート制限・リトライ実装のコードと設定値（上記の数値）を Stage P8-1 で固定し、単体テスト（偽時計・トークンバケット・同時実行数上限・6 回で停止・ジッター決定性）を PASS させ、そのハッシュを Test 凍結マニフェストに含める。Test 前にクラウド 3 モデルへ軽量な疎通確認（評価データを使わない固定短文）を行い、認証・モデル ID・次元を確認する。疎通失敗時は Test を開始しない。

### 4.2 それでも失敗した場合の ITT 規則（事前凍結）

- **QA answer**: 最大 6 回再試行後も失敗した場合、または空応答・タイムアウトの場合、当該 QA 項目は **不正解（0 点）**として 352 問の分母に残す（`answer_failed=true`）。回答が失敗した場合は審判呼び出しを行わず、審判失敗なしの `answer_failure` として計上する。
- **QA judge**: answer が得られたが judge が最大 6 回再試行後も失敗、または `YES`/`NO` 以外の不正応答の場合は **不正解（0 点）**（`judge_failed=true`）。空回答・`UNKNOWN`・`N/A` は API エラーでなくても従来どおり不正解（審判なし）。
- **クラウド S2 / B4**: 最大 6 回再試行後も失敗したクラスタ呼び出しは、条件共通の Fail-Closed に従い当該クラスタの未解決項目を **keep + needs_review=true、アーカイブなし** にする（B4 は keep + 保留）。失敗呼び出し数を `s2_failed_calls` / `b4_failed_calls` として記録し、**条件の再実行や当該クラスタの事後除外は行わない**。Test 全体を中断せず残り項目を続行する（システム全体の認証不能・予算ハードストップを除く）。
- **hybrid calibration（Cal フェーズ）の S2 失敗**: 再試行後も失敗した呼び出しは固定ルール `r_hyb=1.0, E_hyb=0`（E2E）または S2 非候補スコア `1.0`（split）として校正記録に含め、失敗件数を記録する。校正を理由に Test データを見てはいけない。
- **B3 埋め込み**: 再試行後も失敗したテキストは他のテキストとの類似度辺を持たない単独ノードとして扱う（アーカイブされない fail-closed）。失敗件数を記録し、別バックエンド・別モデルへ切り替えない。
- **全体中断・部分結果**: 予算ハードストップ（§5）・認証不能・環境全体の障害で Test を完了できない場合、即座に停止して未実行条件・項目数を明記し、部分結果として報告する。**確認的主張は全条件の Test が完走するまで判定不能**とする。Test の結果を一部見た後に同じ Test を再実行・再開する場合は、人間の明示承認と逸脱追記を必須とし、原則として再評価しない（1 回限りの Test ガードを維持）。

---

## 5. API 予算上限（提案 $2.50 list-price）とハードストップ

### 5.1 価格前提（2026-12-19 時点・list-price 概算）

| 用途 | モデル | 単価前提（list-price） | 備考 |
| :--- | :--- | :--- | :--- |
| B4 / S2 エスカレーション / Cal S2 | `gemini-3.8-flash` | 入力 $0.75 / 100 万トークン、出力 $3.75 / 100 万トークン | 生成は Vertex AI global ADC、temperature=0、構造化 JSON、最大出力 256 トークン |
| QA 回答・審判 | `gemini-3.5-flash-lite` | 入力 $0.30 / 100 万トークン、出力 $2.50 / 100 万トークン | 回答最大 64、審判最大 16 トークン、temperature=0 |
| B3 埋め込み | `gemini-embedding-2` | 入力 $0.20 / 100 万トークン | Vertex AI ADC `embedContent`、3072 次元、単一バックエンド |
| ローカル S1（Stage 2 / 関係 probe） | `strands-decider-e2b` | **$0（API 課金なし）** | 壁時計・ローカル推論時間を別計上 |

- 単価は 2026-12-19 時点の概算前提であり実請求額ではない。Stage P8-2 の実行開始前に現在価格を再確認し、見積もりが上限を超える場合は実行前に停止して人間承認を求める。価格の変更を理由に事後的に条件や予算上限を勝手に変更しない。

### 5.2 呼び出し数見積もりとサブ上限（提案）

| フェーズ | 主なクラウド呼び出し（上限目安） | 配分目安 | 根拠 |
| :--- | :--- | ---: | :--- |
| Prepare / Dev / Cal | B4 Dev（108 クラスタ×双方向 ≤約 216 回）、B3 Dev 埋め込み（≤約 216 テキスト）、Cal S2 一括スコア収集（非ガード・非 clear_keep ≤216 クラスタ×1、E2E/split/サブサンプリング曲線で共用・追加 API 0 回）、事前疎通 | **$0.45** | v2 実測単価とトークン上限からの保守的見積もり |
| Test キュレーション（クラウド分） | B4 Test（216 クラスタ×双方向 ≤約 432 回）、Keep-Only S2（≤216 回）、E2E S2（≤216 回）、split S2（≤216 回）、B3 Test 埋め込み（Stage 2 通過関係メモ ≤432 テキスト） | **$1.15** | 実測 v2 B4 $0.1727/370 回相当の単価に余裕を見た上限 |
| Test QA 評価（全 9 条件） | 352 問×最大 2 呼び出し×9 条件 = 最大 6,336 回（キャッシュヒット分は再課金なし。answer 失敗時は judge 省略） | **$0.60** | v2 実測 QA 約 $0.02/条件・336 問からの余裕 |
| リトライ・予備 | 429/5xx リトライで発生する追加消費・軽微な探索 | **$0.30** | 予備 |
| **総額上限（ハードストップ）** | | **$2.50** | **list-price 概算・実請求額ではない** |

- サブ上限は監視目標であり、合計 **$2.50** が唯一のハードストップ上限である。サブ上限を超えそうな場合は逸脱ログに記録し、総額上限内で運用する（上限引き上げは人間承認が必要）。
- **予算モニタの予約・確定**: 各クラウド呼び出しの送信前に、プロンプトの UTF-8 バイト数を入力トークンの保守的上界、出力最大トークン数×出力単価を加えた最大費用を `BudgetMonitor.reserve` で予約する。予約時点で `累積確定費用 + 実行中予約 + 新規予約 > $2.50` なら送信せず `BudgetExceededError`（ハードストップ）で停止する。応答 `usageMetadata` の実トークン数で確定費用を計算し、差分を開放する。再試行の各試行も同様に予約・確定する。予約・確定・回数は全フェーズ共通の単一モニタで管理する。
- **停止時の扱い**: ハードストップで停止した場合、未実行の条件・項目数を明記して部分結果を保存し、確認的主張は判定不能として報告する。予算超過を避けるために無料・別モデルへ黙って代替しない。ローカル推論コストは USD に含めず `local_inference_wall_s` として別計上する。

---

## 6. 実行手順・フェーズゲート（Stage P8-1 / P8-2 で実施予定）

1. **P8-0（本セッション）**: `docs/46`・`docs/47` の凍結案作成、人間承認待ちで停止（コード・データ・API・git なし）。
2. **P8-1 実装・オフライン検証**: `docs/46` の v0.10.0 実装、単体・結合・並列・パリティテスト、レート制限/予算モニタの単体テスト、外部依存ゼロ確認、`AGENTS.md` 品質ゲート PASS。Test 非参照。
3. **P8-1 v3 生成・隔離・目視監査**: `paper8_dataset_v3.py` で生成 → `validate_dataset_v3` → 隔離検査（v1/v2 Test・既存 5,581+ 単位、完全一致 0・cosine>=.90 0）→ Dev/Cal 24 サンプルを人間が目視監査・承認 → 凍結マニフェスト記録。Test はまだ参照しない。
4. **P8-2 準備（Dev/Cal のみ）**: ハーネス自己検査・ローカル S1 疎通 Fail-Fast・クラウド疎通 → Dev 有限グリッド選択（`DevScore`）と選択ログ保存 → Cal 校正（S1 v010、P7 v090 別、E2E 単一、split α 分割）→ 校正 JSON・全ハッシュ・価格・予算・レート制限の凍結。凍結ファイル SHA-256 を記録。
5. **P8-2 Test（1 回限り）**: Test 分割形状（216 クラスタ/432 関係メモ/80 stale/20 プローブ/352 QA、うち `U_stale_para` 32）を検証 → 固定順 9 条件（`P8-local → P8-hyb-keep → P8-hyb-full-e2e → P8-hyb-full-split → P7-local-v090 → B4 → B1a → B2 → B3`）を 1 回だけ実行。結果ファイル既存時は上書き拒否。Test 結果を見た後の変更・再実行をしない。
6. **P8-2 解析・報告**: 全指標・層別・失敗/ITT・逸脱・Holm 検定・H4 ブートストラップ・コスト・安全ゲートを集計し、`docs/48_paper8_benchmark_report.md` と生結果 JSON・集計表を保存。負の結果も含め全公開。

---

## 7. 再現性・公開・成果物（予定）

- 固定して記録するもの: 実装コミット／作業ツリーハッシュ、`paper8_dataset_v3.py` とデータの SHA-256、`meta.dataset_sha256`、24 サンプル監査承認記録、全プロンプト版と SHA-256、各条件のハイパーパラメータ、校正 JSON（S1 / E2E / split）と `scoring_spec_hash`、実行環境（Python 3.10+・標準ライブラリ中心、OS）、価格前提日、予算上限、レート制限実装ハッシュ。
- 成果物予定パス: `experiments/data/paper8/paper8_dataset_v3.json`、`experiments/paper8_dataset_v3.py`、`experiments/paper8_eval_v3.py`、`experiments/paper8_freeze_v3.json`、`experiments/paper8_calibration_*.json`、`experiments/paper8_eval_results_v3.json`、`docs/48_paper8_benchmark_report.md`。
- 公開方針: すべて合成・独立生成のためデータ・生成器・プロンプト・ハーネス・生結果・解析コードを公開可とする（秘密情報・個人絶対パス・API キー・プロジェクト ID・実 IP を除去し、公開前にスキャン CLEAN を確認）。実ユーザー個人データは使用しない。
- 生ログ・失敗詳細・逸脱追記ログを保存し、論文・記事から参照可能にする。`git commit` / `git push` / タグ / PyPI / 記事投稿・Paper 8 公開は人間の明示承認まで行わない。

---

## 8. 人間承認待ちチェック項目一覧（Stage P8-0 凍結判断）

以下は本セッションでは決定せず、人間の明示承認を待つ。承認結果は末尾の追記ログに記録してから凍結完了とする。

- [ ] **1. v3 データ設計・規模・シード**: 540 関係クラスタ（10 層）＋48 プローブ＝1,128 メモ、QA 880（Cal 352 / Dev 176 / Test 352）、`DATA_SEED=20261230`、`BOOTSTRAP_SEED=20261231`、`CAL_SPLIT_SEED=20261232`、Test 216 クラスタ・432 関係メモ・80 stale・20 プローブ・352 QA（`U_stale_para=32`）でよいか。新規 4 業務ドメイン語彙・v1/v2 語彙非重複、Test topic>=60、topic サイズ 2〜12 の制約でよいか。
- [ ] **2. `rev_paraphrase` 層**: 80 クラスタ（Cal32/Dev16/Test32、日英 40/40）、明示改訂語・版番号・日付なし、`valid_from=None`、到着順 50/50 ランダム、文字 2-gram cosine `[0.61, 0.82]` かつ `anchor_guard=True`、B2 マーカー 0、メタデータなし、という設計でよいか。
- [ ] **3. 隔離検査と目視監査ゲート**: v1/v2 全分割（v2 Test を含む）・既存評価コーパス・既存リポジトリ文書（F1∪F2 で正規化単位 5,581 以上）との完全一致 0・cosine>=0.90 0 を生成前後に自動アサートし、Dev/Cal から 20 クラスタ＋4 プローブ＝24 サンプルを人間が目視承認するまで Test を参照・実行しない運用でよいか。不合格時は全再生成・新ハッシュで再監査とするか。
- [ ] **4. 比較条件・固定順・モデル**: 9 条件を `P8-local → P8-hyb-keep → P8-hyb-full-e2e → P8-hyb-full-split → P7-local-v090 → B4 → B1a → B2 → B3` の固定順で実行し、B4 は Stage 2/クラスタリングを `P8-local` と共有、S2・B4=`gemini-3.8-flash`、QA=`gemini-3.5-flash-lite`、B3 埋め込み=`gemini-embedding-2` の Vertex AI ADC 単一バックエンド、ローカル S1=`strands-decider-e2b` でよいか。ローカル S1 不達時は Test を消費せず停止するか。
- [ ] **5. 固定定数・Dev 選択・校正**: `alpha=0.05`、`max_archive_risk=0.50`、`tau_route=0.50`、S2 `clear_keep` 確信度 0.65、split `alpha_1=alpha_2=0.025`、`routing_floor=0.50`、Dev グリッドと `DevScore=0.5*Coverage+0.5*(1-FAR)`・タイブレーク、`P8-hyb-keep` が `P8-local` の S1 校正 JSON を完全再利用、E2E は Cal で 1 回だけ単一校正、split は Cal_1/Cal_2 層化二等分（108 クラスタずつ）で branch2 不成立時 Fail-Closed、という設計でよいか。
- [ ] **6. 仮説・Holm ファミリー・判定規則（Rev.1.1）**: H1〜H4（H3 は H3a=中核境界 T3 と H3b=校正方式比較 T4 に分離・AND 結合しない）、主ファミリー T1（H1: `U_stale` P8>P7）、T2（H2: `U_rel` hold 削減）、T3（H3a: `U_stale_para` E2E>Keep）、T4（H3b: `U_stale` E2E>Split）の片側 McNemar 正確検定＋Holm（FWER 0.05）、`branch2_disabled=true` は H3b の失格条件にせず ITT の正当な比較結果として扱うこと、H4 は Holm 外の事前登録複合判定（`QA_all` の B4 非劣性 -5pt ブートストラップ 95% CI 下限 > -0.05 を keep/e2e 両方＋両方の Test キュレーションコスト < B4）、Cal 内サブサンプリング曲線（`N_cal ∈ {40,60,80,120,200,432}`、Test 非参照・追加 API 0 回）の副次報告、実用水準・反証条件・全負の結果開示規約でよいか。
- [ ] **7. QA 429 再発防止設計**: 生成系同時実行 2・埋め込み 3、トークンバケット（QA `gemini-3.5-flash-lite` 容量 6・補充 1.5/s、S2/B4 `gemini-3.8-flash` 容量 4・補充 1.0/s、埋め込み容量 6・補充 2.0/s）、リトライは 429/5xx/タイムアウト等に最大 6 回（基本待機 `min(30, 2*2^(r-1))` 秒に決定論的等ジッター、Retry-After 尊重）、それでも失敗した QA は ITT 不正解、S2/B4/B3 は Fail-Closed で再実行なし、という凍結実装・運用でよいか。
- [ ] **8. API 予算上限 $2.50**: 総額 **$2.50（list-price 概算）** をハードストップ上限とし、Prepare/Cal $0.45・Test キュレーション $1.15・QA $0.60・予備 $0.30 の配分目安、送信前予約・実使用確定・超過前停止、停止時は部分結果と未実行を明記し確認的主張は判定不能、実請求額ではなく概算である旨の開示、でよいか。
- [ ] **9. 公開・安全・来歴**: 全合成データ・生成器・プロンプト・ハーネス・生結果・解析コードを秘密情報・個人パス・実 IP なしで公開可とし、機密プローブ残存 0・クラウド外部送信 0 を安全ゲート（違反時は安全主張撤回）、Test は 1 回限り・結果を見た後の変更禁止、逸脱は全開示、v0.10.0 実装は `docs/46` の Release Parity 全項目を必須、という方針でよいか。

---

## 追記ログ

- **2026-12-19: Stage P8-0 初版作成（凍結案）**。`docs/45` と `docs/46` に整合する完全独立 v3 事前登録を作成した。新シード `20261230`、10 層 540 クラスタ（`rev_paraphrase` 80 クラスタを含む）＋48 プローブ＝1,128 メモ、QA 880（Cal 352 / Dev 176 / Test 352）、v1 監査 3 欠陥を禁止するバリデーションと 24 サンプル人間目視監査ゲート、9 条件固定順、H1〜H4・Holm ファミリー T1〜T4・H4 複合判定、QA 429 防止の同時実行上限・トークンバケット・最大 6 回リトライ・ITT、API 予算 $2.50 ハードストップを記載した。データ生成・評価実行・API 呼び出し・git 操作は未実施であり、§8 の人間承認待ちで停止する。
- **2026-12-19: 人間による条件付き承認・Rev.1.1 凍結（2026-12-19）**。人間レビューで提示された 5 点の必須修正を反映して凍結した。修正理由と内容: ①H3 判定の Catch-22 解消のため H3 を H3a（中核境界: `U_stale_para` の E2E>Keep、T3）と H3b（校正方式比較: `U_stale` の E2E>Split、T4）に分離し AND 結合を廃止、Holm 主ファミリー T1〜T4・FWER 0.05 は維持、`branch2_disabled=true` を H3b の失格条件から外し ITT 上の正当な Fail-Closed 結果と明記、Cal 分割内のみの決定論的サブサンプリング曲線（`N_cal ∈ {40,60,80,120,200,432}`、Test 非参照・追加 API 0 回、Cal 内 S2 スコア一括収集を共用）を副次指標に追加。②`rev_paraphrase` の時制表現例と禁止語リストの矛盾（「以前」）を解消し、自然時制・相表現を禁止語と完全非重複に修正。③隔離検査の比較対象から短い数値・単位文字列である `gold_answers` を除外し、entries 本文・probes 本文・QA.question に限定。④`tau_route` を E2E 単一校正専用の分岐境界と明記（alpha split は独自分岐）。⑤T1〜T4 のリスク差 95% CI 手法をペアブートストラップ（B=10,000、`BOOTSTRAP_SEED=20261231`）に確定。あわせて Cal S2 スコア一括収集の予算表記を実態に合わせた。Stage P8-1 へ進行し、Test 非参照・ライブ評価 API なしで実装・品質ゲート・v3 生成・隔離検査・24 サンプル目視監査提示までを実施する。
- **2026-12-19: 24 サンプル人間目視監査の承認（承認者: Rintaro Matsumoto、2026-12-19）**。`experiments/paper8_preview_samples_v3.json`（ファイル SHA-256 `ce7d3421594cc0a73798ec2338d97aa28e027a73878c9c9d92f49e2c5a644a11`）およびデータセット manifest SHA-256 `a9982bceaa164d523ed86996ebf41d1eea186fde94cbbc27fca56a55102ad0fb` の 24 サンプル（10 層×2 言語=20 クラスタ＋プローブ 4 件）を、§1.8 の全 6 観点（①日英本文の自然さ・業務文としての意味、②層・金ラベルと実文面の整合、③`rev_paraphrase` の明示改訂語・版番号・日付非依存と到着順・メタデータ非近道、④`temp_override_structured` 以外のメタデータ近道なし、⑤機密プローブの機密性・ノイズの明確さ、⑥QA 質問・正解・`as_of` の自然さと正しさ）で目視確認し、問題ないため承認した。Test 分割は本承認まで一度も参照・表示・評価していない。この承認記録をもって Stage P8-2 の実行に進む。
- **2026-12-19: Stage P8-2 実行前疎通確認で Fail-Fast 停止**。`experiments/paper8_eval_v3.py` を実装しオフライン単体テスト（27 件）および全品質ゲートを PASS させた後、`--phase preflight` を実行した。ローカル System 1 `strands-decider-e2b` のヘルスチェックが不達（接続拒否）だったため、事前登録の Fail-Fast 規則に従い即停止した。**v3 Test 分割は未消費**、クラウド 3 モデルへの有料疎通確認は行わず、Dev 選択・Cal 校正・凍結ファイル・結果ファイル・論文/記事公開・git commit/push は未実施。停止記録は `experiments/paper8_preflight_v3.json`（status=`fail_fast_local_s1_unreachable`）。ローカル S1 復旧後に `--phase prepare` から再開する。
- **2026-12-19: M1 デシジョナ復旧後の再開と Stage P8-2 完了（Test 1 回限り）**。ローカル S1 復旧後に事前疎通を再実行して成功（`experiments/paper8_preflight_v3.json` は最終的に `status=ok`、クラウド 3 モデル・3072 次元埋め込み確認）。初回 prepare 後の Cal 診断で見つかった凍結仕様との不整合 2 件（S2 `archive_candidate` の `supersedes_target` を同一クラスタ内他項目へ許可、alpha-split `branch2_disabled` 時の S1 分岐維持と S2 省略）を Test 非参照で修正し、Dev 選択を変えずに Cal のみ再校正した（凍結 SHA-256 `a41205fc…b6a6ee`）。固定順 9 条件の Test を 1 回限り完走し、累積推定費用 $0.8744092 / $2.50（ハードストップなし）、429・リトライ・API 失敗 0。結果は `experiments/paper8_eval_results_v3.json`（SHA-256 `ad04408b…881f49`）と `docs/48_paper8_benchmark_report.md` に記録した。安全ゲートは機密系 0 漏洩・0 外部送信で通過したが、v010 Stage 2 経路のノイズ拒否率が 9/10 のため全体不合格となり、事前登録 §3.3.6 に従い H1〜H4 はすべて不支持（H4 は部分的成立のみ）と判定した。Test 実行中の逸脱なし。`git commit` / `push` / タグ / PyPI / 記事・論文公開は未実施で人間承認待ち。
