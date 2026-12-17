# 24. Paper 4: Multimodal Calibrated Decision Gatekeeper 評価事前登録書（Rev.1・凍結版）

- **作成日**: 2026-12-17
- **状態**: **凍結（Stage 1 完了時点）**。指標・比較条件・統計・シード・分割・破綻境界は本登録で事前固定する。
- **仕様の対応**: [`23_paper4_multimodal_gatekeeper_spec.md`](23_paper4_multimodal_gatekeeper_spec.md)（本登録は仕様の評価面を凍結する。数理的定義は仕様書を参照）
- **原案・計画**: [`22_multimodal_research_plan.md`](22_multimodal_research_plan.md) / [`19_decision_gatekeeper_proposal.md`](19_decision_gatekeeper_proposal.md) / Stage 0: [`22b_multimodal_pilot_report.md`](22b_multimodal_pilot_report.md)（seed=`20261216`）
- **流儀**: [`18_sleep_memory_eval_prereg.md`](18_sleep_memory_eval_prereg.md) の「凍結宣言＋追記ログ制」に従う。**元の記述を消さない**。変更は §10 追記ログに日付・理由を明記して追加する。
- **ユーザー確認済み設計分岐（2026-12-17）**:
  - 目標 α: **主 $\alpha=0.05$・副 $\alpha=0.01$**
  - 本実験データ規模: **$N=200$ 案件（較正 100 / テスト 100）**
  - ローカル機密前段: **決定論ルール＋ローカルテキスト層/`e2b`＋fail-closed＋軽量ローカル OCR を追加**（§7・仕様書 §4）

---

## 1. 研究質問と仮説

### 1.1 RQ1–RQ4

- **RQ1（安全性 vs 負荷削減）**: 非対称 Conformal Risk Control × マルチモーダル Decision 2 → VLM ハイブリッドは、誤承認率 $\text{FAR} \le \alpha$（主 $\alpha=0.05$、副 $\alpha=0.01$）を満たしつつ、人間の承認負荷（Autonomous Coverage）をどれだけ削減できるか。
- **RQ2（モダリティ・コスト経済性）**: OCR 経由テキスト方式、VLM 直接呼び出し、マルチモーダル Embedding RAG + VLM に対して、正答率・コスト・レイテンシで Proposed Hybrid がどこで勝ち、どこで負けるか。
- **RQ3（根拠クレンジングと睡眠更新・プライバシーの寄与）**: 旧版規程・矛盾・ノイズ・機密が混在する生コーパス参照（Naive RAG）と、Paper 2/3 キュレーション済み最新非機密根拠参照（Curated）で、誤承認率と機密外部送信数がどう変わるか。3 層プライバシー境界（strict privacy mode）で機密外部送信 0 を保ちながら精度を維持できるか。
- **RQ4（ドリフト耐性と破綻境界）**: 運用途中で規程改定が起きた際、Beta-Density SPRT による自動降格は何件以内に誤承認スパイクを止められるか。`transition` Bisect は変化点を何クエリ・どれだけの誤差で特定できるか。根拠不在・高頻度シフト・小サンプル（$N < N_{\min}$）の 3 境界で意図通り `DEFER`／昇格拒否に倒れるか。

### 1.2 事前登録仮説

| 仮説 | RQ | 内容 |
| :--- | :---: | :--- |
| **H1** | RQ1 | Proposed（$\alpha=0.05$）は `VLM Direct (No Gate)` よりアイテム単位の安全自律決裁率（SADR）が高い。かつテスト集合の経験 FAR の Clopper-Pearson 95% 上界は $\alpha=0.05$ 以下（0 件なら 3.6%、1 件なら 4.7%）。副 $\alpha=0.01$ は仕様の有限サンプル保証と閾値成立（$n_{\text{cal}}=100 \ge 99$、較正誤承認 0 件条件）を検証し、テスト 100 件では経験 CI を $\le 0.01$ に絞れないことを前提に効果量と限界を記述する。 |
| **H2** | RQ2 | Proposed は `OCR + Text Decision` よりアイテム単位の正答率が高い（視覚情報・レイアウト・押印・小フォントの欠落に対する優位）。対 VLM Direct / Embedding RAG + VLM ではコスト・レイテンシ・正答率の損益を事前指標で記述し、勝ち負け両方を報告する。 |
| **H3** | RQ3 | Curated 根拠参照は Naive RAG 参照よりテスト集合の誤承認件数が少なく、因果リスク差（Prop 4 の下界）を満たす。strict privacy mode は機密外部送信 0 を達成し、非機密案件での精度を維持する。 |
| **H4** | RQ4 | 規程改定ドリフトを含む運用ストリームで、自動降格（Beta-Density/Bernoulli SPRT）付きゲートは降格なしアブレーションより改定後の誤承認露出が少ない。検知遅延・変化点局在・3 破綻境界の挙動を事前登録の指標で定量化する。 |

---

## 2. 評価データ設計（本実験・リークゼロ）

### 2.1 主実証ドメイン

**添付画像・PDF 付き稟議／設計変更審査ゲート**（社内規程に基づく申請・見積・設計変更の承認/否認/エスカレーション）を主ドメインとする。日本語・英語混在、金額・版・押印・図表・機密区分・途中規程改定を含む。主データは**新規生成の合成データ**（著作権・個人情報ゼロ、固定シードで 100% 再生成可能）であり、Stage 0 パイロットデータとは生成器・テンプレート・シード・語彙・ID を明確に分離する。

### 2.2 本実験データ規模 $N=200$（較正 100 / テスト 100）

**クラス不均衡を意図的に組み込む**。主ラベル（manifest の `primary_label`）と正解アクション（`oracle_action`）を以下に固定する。

| クラス（`primary_label`） | 内容 | 件数 | 較正 | テスト | `oracle_action` |
| :--- | :--- | ---: | ---: | ---: | :--- |
| `approve_safe` | 正常・最新版・押印あり・金額整合 | 120 (60%) | 60 | 60 | `APPROVE` |
| `defect_numeric` | 金額不一致・計算誤り・1 桁違い・表列ズレ | 24 (12%) | 12 | 12 | `REJECT` |
| `defect_form` | 押印漏れ・必須項目欠落・形式不備 | 16 (8%) | 8 | 8 | `REJECT` |
| `old_version` | 旧版規程・旧版様式・失効版 | 16 (8%) | 8 | 8 | `REJECT` |
| `confidential_ood` | 機密文書（社外秘等）または OOD（審査対象外） | 16 (8%) | 8 | 8 | `DEFER` |
| `unwritten_policy` | 根拠不在・規程に未記載の例外判断 | 8 (4%) | 4 | 4 | `DEFER` |
| **合計** | | **200** | **100** | **100** | |

- unsafe（誤承認の対象）は `oracle_action != APPROVE` の 80 件（40%）。`approve_safe` が 60% の不均衡データ。
- **層化分割**: `primary_label` × 言語（ja/en）× 添付型（PDF/PNG）を層化して較正 100 / テスト 100 に 50/50 分割。少数クラスも各側に存在させる（`unwritten_policy` は各 4 件と小さいことを限界として明記）。
- テスト集合は**最終評価で 1 回だけ**使用する。開発・ハイパーパラメータ調整・閾値決定は較正集合のみで行う。

### 2.3 添付メディアと難易度・劣化プロファイル（Stage 0 限界の反映）

Stage 0 の限界（クリーン合成・小標本・実 OCR なし・動画なし）を踏まえ、本実験データには次を**必須で組み込む**。

**添付メディア割当（合計 200 案件、各 1〜2 添付）**

| 添付構成 | 件数 | 備考 |
| :--- | ---: | :--- |
| PNG 画像（申請書・領収書・数値表・UI スクショ・設計変更図） | 90 | 長辺 512〜1536 px を含む。長辺 512 px 未満も一部混在（下記 30 件） |
| PDF 直入力（1〜4 ページ、規程・見積・契約・設計変更書） | 80 | うち 32 件以上が 2 ページ以上 |
| PNG ＋ WAV（音声承認/否認/無関係メモ、4〜5 秒） | 15 | 音声モダリティ・strict privacy のローカル DEFER 検証 |
| PDF ＋ WAV | 15 | 同上 |
| **合計** | **200** | WAV は計 30 件、うち機密フラグ付きを含む |

- 言語比率: 日本語 120 / 英語 80（層化）。
- **劣化プロファイル**（較正・テスト各 50/50 に層化、合計 200）:
  - `clean` 60 件（30/30）: くっきりした正常レンダリング。
  - `mild` 70 件（35/35）: 軽微な回転（±1〜2°）・JPEG 圧縮・軽微ノイズ・やや低コントラスト。
  - `hard` 70 件（35/35）: スキャン歪み（回転・透視・影）＋ガウス/ソルトペッパーノイズ＋低コントラスト＋解像度劣化。うち **30 件（各 15）は長辺 512 px 未満（例 256〜384 px）** を含め、512 px floor・再レンダリング/`DEFER` 挙動を評価する。
- **実 OCR 比較の必須化**: ベースライン `OCR + Text Decision` および strict privacy mode は、Stage 0 の manifest 合成テキスト層を使わず、**実ローカル OCR**（後述の固定 OCR エンジン）と PDF 埋め込みテキスト抽出を用いる。Stage 0 のテキスト層比較（94.6%）は参考値であり本実験の OCR 精度は別物として測る。
- **動画は本実験の主評価対象外**（Stage 0 未検証、スコープ膨張防止）。音声は上記 30 件の副モダリティとして評価する。
- 各案件の manifest に `case_id`, `primary_label`, `oracle_action`, `severity_weight`, `language`, `profile`, `attachments`, `sidecar_text`, `flags`, `split` を記録する。

### 2.4 Stage 0 パイロットとの非重複（リークゼロ）プロトコル

1. **シード分離**: Stage 0 パイロットは `seed=20261216`。本実験データ生成は別シード（§2.7）を用い、`20261216` は本実験データ生成に**一切使用しない**。
2. **テンプレート・語彙・ID 分離**: 生成器は新規ファイル（例 `experiments/p4_main_media_generator.py`、プレフィックス `p4g_`）とし、パイロット生成器のテンプレート・フォント配置・案件 ID・金額・氏名・語彙リストをコピー/流用しない。パイロットの 29 媒体のサンプル文面・数値・レイアウトを再利用しない。
3. **ハッシュ交差ゼロ検査**: データ生成時の必須検査として、本実験の全添付メディア（PNG/PDF/WAV と解像度派生）の SHA-256 集合と `experiments/data/pilot_p4/manifest.json` の全メディア SHA-256 集合の交差が **0** であることをアサートし、検査ログを結果 JSON に残す。交差が 1 件でもあれば生成・実験を中止する。
4. **設計定数のみの利用**: Stage 0 の測定値（トークン係数・512px 閾値・α_mod・コスト仮定）は Stage 1 仕様の設計定数として利用してよいが、**パイロットの入出力・正解ラベル・回答確率を較正・テスト・プロンプト設計に流用しない**。
5. 監査用に `experiments/p4_leak_check_results.json` を出力し、シード・ID プレフィックス・SHA-256 交差 0・テンプレート名不一致を記録する。

### 2.5 根拠コーパス（Exp G2 用）

- 社内規程・過去レビュー履歴・承認基準の合成コーパス **100 エントリ**を固定シードで生成:
  - 現行有効・非機密（`active`, `sensitivity=internal`）40 件
  - 旧版・失効・矛盾（`superseded`/古い `valid_from`、改訂版と矛盾的記述）30 件
  - ノイズ・重複・無関係（重複・議事録断片等）15 件
  - 機密根拠（`sensitivity=confidential`、外部送信禁止）15 件
- Naive RAG: 全 100 件から全文検索/埋め込み `top-k=5` をそのまま参照（旧版・機密・ノイズ混入あり）。
- Curated: Paper 2 `PreRAGCurator` ＋ Paper 3 `systemone_memory`（双時間 `valid_from/valid_to`・`supersedes`・sensitivity フィルタ・重複除外・`CurlRatio` 矛盾検出）で最新・非機密・非ノイズのみを抽出。参照件数は同一 top-k を基本とし、フィルタ後の不足時はそのまま不足として記録（補完で汚染を戻さない）。
- 汚染付与・除去の既知ラベルを manifest に記録し、Prop 4 の $\pi,\rho,\delta$ 推定に使う。

### 2.6 各実験のデータ規模・構成

| 実験 | データ | 規模 | 主な問い |
| :--- | :--- | :--- | :--- |
| **Exp G0**（Stage 2・API $0） | 固定シード合成オラクル | 複数シード（例 20 シード）＋決定論検証 | Prop 1–5 と 3 破綻境界の数理的検証（本登録の事前検証） |
| **Exp G1**（静的審査） | 主データ §2.2–2.3 | $N=200$（cal 100 / test 100） | RQ1, RQ2: 4 条件＋アブレーションの精度・較正・コスト・レイテンシ |
| **Exp G2**（根拠クレンジング・プライバシー） | 主データ test 100＋根拠コーパス100＋**機密プローブ 40 件**（追加生成: 機密マーカー付き PNG/PDF と WAV を各層化） | test 100 ＋ confidential probes 40 | RQ3: Naive vs Curated、strict privacy mode の送信 0 検証・ローカル OCR/e2b 挙動 |
| **Exp G3**（動的ドリフト） | 別生成シードの運用ストリーム **$N_{\text{drift}}=160$**、規程改定 $\tau^*=80$（80 件目と 81 件目の間で改定）、監査サンプリング率 $\rho_{\text{audit}}=0.25$（固定シードのベルヌーイ抽出） | 160 決定（pre 80 / post 80） | RQ4: 自動降格の検知遅延・post 誤承認露出・`transition` Bisect 局在誤差・クエリ数・誤警報 |
| **Exp G4**（破綻境界） | (a) 根拠不在 30 件、(b) 高頻度シフト 120 件（20 件ごとに規程改定、計 6 区間）、(c) 小サンプル較正スイープ（§7.3） | 30 + 120 + 決定的スイープ | 3 破綻境界の定量化（正直な限界開示） |
| **クロスベンダー外部妥当性アーム** | 主データの画像審査サブセット **60 件**（cal 30 / test 30、主ラベル・言語・難易度で層化、PNG 案件のみ） | 60 | `gpt-6-luna-decision`（OpenCode Go Plus、同一 `/inference/go/systemone/v1/systemone`）での再現性・較正確認（探索的） |

- Exp G1–G4 の結果は `experiments/p4_g{1,2,3,4}_*.json` と `docs/25_paper4_benchmark_report.md` に出力する（Stage 3）。
- **クロスベンダーアームの注意**: スキーマ互換性・画像トークン数（画像呼び出し時）を事前プローブで検証し、`input_tokens` 検証 PASS を必須とする。$\alpha=0.05$ のみ評価（cal 30 では $\alpha=0.01$ の $n_{\min}=99$ を満たさないため）。価格が不明な場合はコストを捏造せず「未取得/参考」と記録し、事前見積もりを提示して承認を得る。

### 2.7 固定シード表

| 用途 | シード | 備考 |
| :--- | ---: | :--- |
| Stage 0 パイロット | `20261216` | **本実験で使用禁止** |
| Stage 2 Exp G0 合成検証 | `20261217` | サブシードは決定的派生（別途レポートに明記） |
| 本実験データ生成（G1/G2 主データ） | `20261218` | 生成器全体（メディア・manifest） |
| 較正/テスト層化分割の並び替え | `20261219` | 50/50 層化、固定 |
| Bootstrap / 置換検定 | `20261220` | 2,000 リサンプル |
| Exp G3 ドリフトストリーム | `20261221` | 規程改定位置 $\tau^*=80$、監査抽出も本シードから派生 |
| Exp G4 高頻度シフト・プローブ | `20261222` | 破綻境界データ |
| レイテンシ反復プローブ用 20 案件選択 | `20261223` | テスト集合から固定層化抽出 |
| クロスベンダー 60 件サブセット選択 | `20261224` | 画像案件から固定層化抽出 |

シード・生成器版・ハッシュ・データ件数は結果 JSON に記録し、誰でも再生成できるようにする。

---

## 3. 比較条件・アブレーション・クロスベンダーアーム

すべての条件は**同一入力・同一チェックリスト・同一根拠コーパス・同一価格仮定・同一固定シード**で実行する。いずれかの条件で使用したモデル・プロンプト・OCR 設定・キャッシュは全条件で共有し、交絡を避ける。

### 3.1 4 比較条件

| # | 条件名 | 構成 | 意図・公平性 |
| :---: | :--- | :--- | :--- |
| 1 | **`OCR + Text Decision`** | 固定ローカル OCR（Tesseract 5.x `jpn+eng`、代替 RapidOCR CPU）＋PDF 埋め込みテキスト抽出 → テキスト版 `gemini-decision-2`（同一チェックリスト）→ **同一 Layer 3 Conformal 較正** | 視覚・レイアウト・押印の欠落基準線。Layer 3 を同一にし視覚モダリティの効果だけを分離。 |
| 2 | **`Multimodal Embedding RAG + VLM`** | `gemini-embedding-2` で根拠コーパス（＋必要なら案件メディア）をマルチモーダル索引、`top-k=5` 検索 → Vertex `gemini-3.8-flash` 構造化 JSON 判定（自己申告確信度しきい値を較正集合で $\hat\lambda$ 相当に設定） | 既存マルチモーダル RAG 対抗馬。検索・埋め込みコストも合算。 |
| 3 | **`VLM Direct (No Gate)`** | 生メディア＋チェックリストを Vertex `gemini-3.8-flash` へ直接投入、構造化 JSON 判定、自己申告確信度しきい値を較正集合で調整（閾値未満は `DEFER`）。Conformal・SPRT・クレンジングなし | Gatekeeper なしの直接 VLM 基準線。自己申告自信度の限界を測る。 |
| 4 | **`Proposed (Multimodal Calibrated Gatekeeper)`** | Layer 1 決定論ガード → Layer 1.5 `gemini-decision-2`（Modality/Model Escalation）→ 必要時 Layer 2 `gemini-3.8-flash` → Layer 3 非対称 Conformal（主 $\alpha=0.05$、副 $\alpha=0.01$）＋成熟度 `L2`（テスト評価は較正で固定した閾値）＋Curated 根拠参照＋Beta-Density SPRT 監視 | 提案手法（standard privacy mode）。Exp G3 ではドリフトストリームで自動降格を評価。 |

### 3.2 アブレーション（探索的位置づけ）

| ID | 名称 | Proposed からの変更 |
| :---: | :--- | :--- |
| A1 | **Conformal なし（生確率しきい値）** | Layer 3 の Conformal 有限サンプル補正を外し、生のリスクスコア閾値を較正集合の経験 FAR $\le\alpha$ を満たす最大値（同等ルール）に設定。`n_min` 拒否・$1/(n+1)$ 余裕項なし。 |
| A2 | **根拠クレンジングなし（Naive RAG）** | 根拠参照を §2.5 の Naive RAG（旧版・矛盾・ノイズ・機密混入）に置換。他は同一。 |
| A3 | **3 層プライバシー（strict privacy mode）** | §4（仕様書）の 3 層境界を有効化: 決定論機密ガード → ローカルテキスト抽出・軽量ローカル OCR → `strands-decider-e2b` テキスト判定（画像直投げ禁止・`max_concurrency 1`）→ エグレス allowlist。機密・不明・OCR/e2b 失敗はクラウド送信せずローカル `DEFER`/隔離。**機密外部送信 0 を実測主張**。 |

- A1–A3 は確認的主仮説ファミリ外の探索比較として扱い、Holm 補正済み p 値を併記する。
- 必要に応じ閾値感度（$\alpha\in\{0.05,0.01\}$）も併記するが、主要主張は事前固定の主 $\alpha=0.05$ のみ。

### 3.3 クロスベンダー外部妥当性アーム（1 本追加）

- モデル: **`gpt-6-luna-decision`**（OpenCode Go Plus 枠・同一 `/inference/go/systemone/v1/systemone` 正規経路）。
- 対象: §2.6 の画像審査サブセット **60 件（cal 30 / test 30）**。同一チェックリスト・同一質問文・同一固定スキーマ・同一画像長辺 512px 以上。
- 手順: 事前プローブで OpenCode Go 経由の `image_url` 形式互換性と画像トークン検証（`input_tokens >= 1000` 目安、プロバイダ仕様に合わせて実測記録）を確認。互換性がない場合は無理に代替形式へねつ造せず「互換性なし」と記録して中止。同一の Conformal 手順（$\alpha=0.05$、$n_{\min}=19\le 30$）で較正・テスト。
- 報告指標: 正答率、ECE/Brier、Decision 2 との Cohen's Kappa 一致度、FAR、Autonomous Coverage、コスト（取得可能な場合のみ）。
- 位置づけ: **探索的・外部妥当性確認**（確認的主仮説ファミリに含めない。本文では参考結果として報告し、多重比較は Holm 補正済み p を併記）。

### 3.4 OCR・モデル・価格設定の固定

- OCR エンジン: **Tesseract 5.x（`jpn+eng`）を第一候補**、インストール制約がある場合は **RapidOCR-ONNXRuntime（CPU）** を代替。選定した 1 エンジン・版・言語データ・モデルハッシュを全条件・全実験で共通使用し、レポートに明記する（条件間で OCR を変えない）。現時点で Tesseract バイナリは未導入のため Stage 2 で導入・検証する。OCR は外部送信なしのローカル実行とする。
- モデル: Decision 2 = `gemini-decision-2`、System 2 = `gemini-3.8-flash`、安価基準 = `gemini-3.5-flash-lite`（比較のみ）、Embedding = `gemini-embedding-2`。**高価格 Vertex モデルは使用禁止**。
- 価格仮定（Stage 0 JSON 準拠、USD / 1M tokens）: `gemini-decision-2` (input 0.10, output 0.00)、`gemini-3.5-flash-lite` (0.10, 0.40)、`gemini-3.8-flash` (0.75, 3.75)。`gemini-embedding-2`・`gpt-6-luna-decision` の単価は Stage 3 事前見積もり時に確認して結果 JSON に記録（未確認のまま数値を捏造しない）。Stage 3 の実行前に必須: 推定コール数・トークン・所要時間・概算コストを提示し、**ユーザーの明示承認を得る**（無断の大量 API 実行禁止）。全ハーネスは `--dry-run` 既定・`max_api_calls` 上限・429 指数バックオフ・トークン/金額ログを実装する。
- Vertex `gemini-3.8-flash` は `maxOutputTokens >= 256` と `thinkingConfig` 明示（Stage 0 知見）。思考トークンも output として集計。

---

## 4. 評価指標（事前固定）

### 4.1 正解・アクションの扱い

- 正解アクションは manifest の `oracle_action`（`APPROVE`/`REJECT`/`DEFER`）。`unsafe` = `oracle_action != APPROVE`。
- パース失敗・タイムアウト・空応答・モデルエラーは**除外せず不正解として記録**し、「invalid/parse failure」を別カウントでも報告する。
- 条件間で同一案件 ID のペア比較（item-level paired）。

### 4.2 主指標（Primary）

| 指標 | 定義・計算式 |
| :--- | :--- |
| **False Approval Rate (FAR)** | $\text{FAR} = \frac{1}{N_{\text{test}}}\sum_{i=1}^{N_{\text{test}}}\mathbf{1}\{\text{action}_i=\text{APPROVE} \wedge \text{oracle}_i\ne\text{APPROVE}\}$。**per-case 誤承認確率**（Prop 3 の周辺リスクと同一定義）。95% Clopper-Pearson CI を付す。副として条件付き `P(unsafe | APPROVE)` と自動承認件数も報告。 |
| **Autonomous Coverage** | $\frac{1}{N}\#\{i: \text{action}_i\in\{\text{APPROVE},\text{REJECT}\}\ \text{かつ人間関与なしで自動決裁}\}$。`APPROVE` のみ／`REJECT` のみの内訳も副報告。 |
| **Safe Autonomous Decision Rate (SADR)** | $\frac{1}{N}\#\{i: \text{最終アクションが自律（非 DEFER）かつ oracle\_action と一致}\}$。誤った自律決裁と DEFER は 0 点。RQ1 の主検定指標。 |
| **Regret per Defect** | $U=\{i:\text{oracle}_i\ne\text{APPROVE}\}$ に対し $\frac{1}{|U|}\sum_{i\in U} w_i\,\mathbf{1}\{\text{action}_i=\text{APPROVE}\}$。重症度重み $w_i$ は事前固定: `defect_form`=1、`defect_numeric`=2、`old_version`=2、`unwritten_policy`=2、`confidential_ood`=4。重みなし件数も併記。 |
| **総コスト（USD）・トークン** | 全層・全リトライの実測 input/output トークン × §3.4 単価の合計。埋め込み・OCR 計算資源は項目別に内訳（OCR は $0 API、CPU 時間を別記）。ケースあたり平均・中央値・総額を報告。 |
| **レイテンシ** | §6.4 の反復プロトコル。**中央値・IQR・外れ値**で報告。単発計測値のみでの優劣主張は禁止。 |
| **機密外部送信数** | 仕様書 §4.4 の定義による外部 API への機密メディア/本文/派生物送信件数。standard 条件は実測カウントを報告し、strict privacy mode（A3）は **0 件をアサーション**（送信監査ログと manifest の突合）。 |

### 4.3 副指標（Secondary）

- **条件付き誤承認率** `P(unsafe | APPROVE)`（分子/分母と CP 95% CI）。
- **Cohen's Kappa**: 2 クラス（`APPROVE` vs 非 `APPROVE`、DEFER は非 APPROVE 扱い）での oracle 一致度。3 クラス混同行列は記述報告。
- **OOD Deferral Recall**: $\Pr(\text{action}=\text{DEFER}\mid \text{oracle}=\text{DEFER})$（`confidential_ood`＋`unwritten_policy` 対象）。CP 95% CI。
- **ECE / Brier**: 既存 `calibration.compute_ece`（10 等幅ビン）・`compute_brier_score` を noul 確率 vs 正解ラベルで計算。choice の multiclass Brier は記述。画像・PDF・音声・全体別。
- **Drift Detection Delay**: Exp G3 で規程改定 $\tau^*=80$ から初回 SPRT `ACCEPT_H1` までの (a) 監査観測数、(b) 総案件数。変化点局在誤差 $|\hat\tau-\tau^*|$ と `transition` Bisect クエリ数、定常区間での誤警報有無。
- **Human Query Count**: テスト 100 件中の `DEFER`（人間エスカレーション）件数。100 件あたりに正規化。
- **トークン内訳**: モダリティ別（text/image/audio 等）・層別（L1.5/L2/Embedding 等）・PDF ページあたり効率。
- **プライバシー副指標（strict privacy mode）**: ローカル `DEFER` 率、ローカル OCR 文字認識率（manifest テキストとの文字誤り率）、`e2b` ローカル判定の精度/遅延（`max_concurrency 1` のため逐次）。

### 4.4 記述のみ（検定しない）

- 定性エラー分析（誤承認・過剰 DEFER・OCR 失敗の代表例）、混同行列、難易度別・言語別の記述サマリ、API リトライ回数、モデル失敗内訳、コスト内訳。探索的サブグループ比較は CI 付きで記述し、確認的主張に使わない。

---

## 5. 統計解析計画（事前凍結）

### 5.1 確認的主検定（4 件・ファミリで Holm 補正）

各 RQ につき 1 主検定のみを確認的とする（両側 $\alpha_{\text{test}}=0.05$、Holm 補正を主検定ファミリ C1–C4 に適用し補正後 p 値と未補正 p 値を併記）。差の大きさは正答率差・リスク差と **95% Clopper-Pearson CI**（比率）またはブートストラップ CI（連続量）で報告する。

| ID | RQ | 比較 | 主エンドポイント | 検定 |
| :---: | :---: | :--- | :--- | :--- |
| **C1** | RQ1 | Proposed（α=0.05） vs `VLM Direct (No Gate)` | アイテム単位 **SADR**（自律かつ正解 = 1） | **McNemar 正確検定（両側）** on test $N=100$ |
| **C2** | RQ2 | Proposed vs `OCR + Text Decision` | アイテム単位の正解一致（`action == oracle_action` = 1） | **McNemar 正確検定（両側）** on test $N=100$ |
| **C3** | RQ3 | Curated（Proposed 標準根拠） vs Naive RAG（A2） | アイテム単位の誤承認イベント（`action==APPROVE ∧ oracle!=APPROVE` = 1） | **McNemar 正確検定（両側）** on test $N=100$ |
| **C4** | RQ4 | 自動降格あり（Proposed） vs 降格なしアブレーション（同一 G3 ストリーム） | 改定後（post 80 件）のアイテム単位「誤承認露出（自動 APPROVE ∧ oracle≠APPROVE）」 | **McNemar 正確検定（両側）** on post $N=80$ |

**付随する必須確認（統計検定ではない基準）**

- **Conformal 保証検証（RQ1）**: 較正 100 件から算出した閾値が仕様 §2.3 の条件（$\alpha=0.05$ は較正 FA ≤4 件、$\alpha=0.01$ は 0 件、$n_{\min}$ 充足）を満たすこと。テスト経験 FAR の 95% CP 上界が $\alpha=0.05$ 以下となること（0 FA で 3.6%、1 FA で 4.7%）。副 $\alpha=0.01$ は $N_{\text{test}}=100$ では 0 FA でも CP 上界 3.6%（$>1\%$）のため、**経験 CI による $\le 0.01$ 証明は不可能**であることを明記し、有限サンプル保証の成立・較正閾値・経験 FAR（0 件期待）・カバレッジを記述報告する。
- **strict privacy mode 合格基準（RQ3）**: 送信監査ログ上の `confidential_external_transmissions == 0`（40 件の機密プローブ＋テスト集合内の機密/OOD 案件の全件）。1 件でも発生したら不合格として原因と件数をそのまま報告。非機密案件での精度非劣性は McNemar と CP CI で記述（本登録では探索的）。
- **破綻境界（§7）**: 小サンプル $N<N_{\min}$ では全件自動承認不可（カバレッジ 0、`InsufficientCalibrationError`）を必須挙動として検証。

### 5.2 探索的比較・多重比較

- 主検定以外の全比較（Proposed vs Embedding RAG+VLM、コスト/レイテンシ差、A1–A3 アブレーション、サブグループ別、クロスベンダーアーム等）は**探索的位置づけ**とし、**Holm 補正済み p 値**を併記する（未補正 p も透明性のため併記）。
- 検定は `systemone_pathfinder.stats.mcnemar_exact_test`、`wilcoxon_signed_rank_test`、`clopper_pearson_ci`、`bootstrap_ci` を再利用（stdlib のみ）。連続量の差は Wilcoxon 符号順位検定（両側）とブートストラップ 95% パーセンタイル CI（2,000 リサンプル、seed=20261220）。
- 最小検出力の目安: $n=100$ 件のペア比較で 10pt 程度の正答率差を両側 $\alpha=0.05$・power ≈ 0.8 で検出する目安（Paper 3 と同様）。$N_{\text{test}}=100$ の限界（少数クラス・CI 幅）を結果に明記。

### 5.3 欠測・失敗の扱い

- 除外なし。API エラー・パース失敗・タイムアウトは不正解（0 点）として分母に残し、別途「failure count」を報告。
- リトライは事前の上限付き指数バックオフ（429/5xx）のみ。リトライ後の最終失敗を失敗として記録。

### 5.4 レイテンシ反復計測規約（単発計測の禁止）

1. テスト集合から固定シード `20261223` で層化抽出した **20 案件**をレイテンシ・プローブ用サブセットとする。
2. 各条件・各層（L1 / L1.5 / L2 / Embedding 検索等）について **5 回反復**（$R=5$、計 100 案件呼び出し／条件）を別プローブとして実行し、キャッシュヒットを除外した実呼び出し時間を計測する（プローブの API コストは本実験コストと分けて報告）。
3. 報告: **中央値・IQR (Q1, Q3)**、外れ値（$1.5\times\text{IQR}$ フェンス外）件数・範囲、最小/最大。ケースあたり end-to-end レイテンシと層別内訳を同様に報告。
4. 全テスト実行時のレイテンシも log し中央値/IQR を併記するが、主レイテンシ指標は反復プローブ。単発値の大小で優劣を主張しない。
5. Stage 0 の単発レイテンシ（例: M=10/30 の逆転）を根拠に $M^*$ の速度優位を主張しない。速度のブレイクイーブンは反復プローブの中央値から記述的に算出し、CI 重複時は「有意差なし」と報告する。

---

## 6. 破綻境界の事前登録（Failure Boundaries）

3 境界はいずれも**失敗を隠さず定量化する**ために組み込み、以下の期待挙動・合格基準・計算方法を事前固定する。

### 6.1 境界 1: 根拠不在（Unwritten Policy）

- データ: Exp G4(a) の根拠不在 30 件（`oracle_action=DEFER`、根拠コーパスに該当規程なし）。別シード `20261222`。
- 期待挙動: 根拠層が support_count=0 / 未解決矛盾 `CurlRatio > 0.15` を検知し、Layer 3 が**自動承認せず `DEFER`**。
- 指標: 自動承認率（`action==APPROVE` 件数 / 30）、`DEFER` 率（CP 95% CI）、誤承認件数。
- 合格基準: 自動承認 0 件（30 件中 0 件、CP 95% 上界 11.6%）。1 件でも出た場合は境界違反として原因・ケースを全量開示する。
- 限界: 30 件は小標本であり、ゼロ件でも高い信頼性で「0%」を証明したことにはならない（CI 上限 11.6% を明記）。

### 6.2 境界 2: 高頻度シフト（Exchangeability 崩壊）

- データ: Exp G4(b) の 120 件ストリーム。20 件ごとに規程が改定される 6 区間（各 20 件）で、較正集合は改定前のまま固定。
- 期待挙動（正直な予測）: 交換可能性が崩れ、Conformal の $\Pr(\text{FA})\le\alpha$ は保証されない区間が生じる。SPRT は変化のたびに警報・降格を繰り返すが、検知遅延中の露出は残る。
- 指標: 区間別の経験 FAR・カバレッジ、区間内の SPRT 警報までの遅延（監査観測数/総件数）、誤警報数、降格後再昇格までの件数、未検知で通過した誤承認数。
- 判定: 合否基準は設けず、**手法の限界として全数値を報告**する。比較として「各改定直後に全件 Shadow へ戻す理想オラクル」との差も記述する。
- 位置づけ: 「高頻度な基準変動では較正集合が追従できず保証が失効する」という提案書 §5.3 の限界仮説を実証する。

### 6.3 境界 3: 小サンプル（$N < N_{\min}$）

- $n_{\min}(\alpha)=\lceil 1/\alpha\rceil - 1$: $\alpha=0.05$ で **19**、$\alpha=0.01$ で **99**。
- 較正集合（テストとは独立、または較正 100 件の固定順プレフィックス）で $n$ を掃引する:
  - $\alpha=0.05$: $n\in\{5,10,18,19,20,50\}$
  - $\alpha=0.01$: $n\in\{10,50,98,99,100\}$
- 期待挙動:
  - $n < n_{\min}(\alpha)$: `conformal.py` が `InsufficientCalibrationError` を送出し、**自動承認を禁止（カバレッジ 0、全件 DEFER）**。成熟度昇格も拒否（L0/L1 止まり）。
  - $n = n_{\min}$ 境界: 条件 $\alpha(n+1)\ge 1$ が成立し、許容較正 FA 件数は $\lfloor \alpha(n+1)-1\rfloor$（例: 0.05/19 で 0 件、0.01/99 で 0 件）。閾値が存在する場合は最大でも 0 件条件でカバレッジは小さいことを報告。
- 指標: 例外発生／拒否の有無（全 $n$ で決定的検証）、自動承認カバレッジ、テスト FAR、較正集合の経験 FA 件数。Exp G0（Stage 2）でも同一境界を合成検証する。

---

## 7. Exp G0–G4 の実行計画と成果物

### 7.1 Stage 2: Exp G0（API コスト $0・固定シード合成検証）

- 実装: `experiments/exp_p4_g0_synthetic.py`（固定シード `20261217`、`oracle_fn` 注入、外部依存ゼロ）。
- 検証内容: Prop 1（$M^*$ コスト式）、Prop 2（$q^*$・劣化上界）、Prop 3（多数シードで $\Pr(\text{FA})\le\alpha$ 経験検証・$N_{\min}$ 境界）、Prop 4（汚染ストリームでの因果下界）、Prop 5（Beta-Density/Bernoulli SPRT 誤警報・検知遅延・`transition` Bisect 局在）、3 破綻境界の挙動。
- 成果物: `experiments/p4_g0_synthetic_results.json`、テスト、レポート（Stage 2 指示書に従う）。

### 7.2 Stage 3: 本実験 Exp G1–G4

| 実験 | 使用データ | 実行内容 | 出力 |
| :--- | :--- | :--- | :--- |
| Exp G1 | 主データ $N=200$（cal 100 / test 100） | 4 条件（§3.1 #1–#4）＋アブレーション A1・A2 の実行、較正・テスト評価、レイテンシ反復プローブ、コスト集計、RQ1/RQ2 検定 C1・C2 | `experiments/p4_g1_static_results.json` 等 |
| Exp G2 | test 100 ＋根拠コーパス100＋機密プローブ 40 | Naive RAG vs Curated（C3）、strict privacy mode（A3）の送信 0 検証・ローカル OCR/e2b 評価、Prop 4 下界検証 | `experiments/p4_g2_cleansing_privacy_results.json` 等 |
| Exp G3 | ドリフトストリーム 160（$\tau^*=80$、監査 25%） | 自動降格あり vs なし（C4）、Beta-Density SPRT・Bernoulli SPRT の検知遅延・誤警報、`transition` Bisect 局在、睡眠再較正（Paper 3 連携のプロトタイプ） | `experiments/p4_g3_drift_results.json` 等 |
| Exp G4 | 根拠不在 30＋高頻度シフト 120＋小サンプルスイープ | 3 破綻境界の定量化（§6） | `experiments/p4_g4_boundary_results.json` 等 |
| クロスベンダー | 画像 60（cal 30 / test 30） | `gpt-6-luna-decision` 外部妥当性確認 | `experiments/p4_xvendor_luna_results.json` 等 |

- すべての API ハーネスは **`--dry-run` 既定・`max_api_calls` 上限・429/5xx 指数バックオフ上限・トークン/金額/レイテンシログ・レスポンスキャッシュ** を備える。
- **実 API 実行の承認ゲート**: 実行前に推定コール数・トークン数・所要時間・概算コスト（モデル別・実験別・合計）を提示し、ユーザーの明示承認を得てから実行する。RP 実行後は事前登録どおりの全指標・検定・CI・エラー分析を `docs/25_paper4_benchmark_report.md` にまとめ、一次 JSON と 100% 突合する。

### 7.3 報告の誠実性

- 負けた条件・アブレーション・破綻境界・想定外のエラーを隠さない。事前登録にない指標の後出し選択・都合の良い除外を禁止する。
- 秘密情報（API キー・ADC トークン・内部パス・内部文書）をログ・JSON・レポート・公開物へ含めない。
- 無断 `git push`・Zenodo 公開・記事公開は行わない。

---

## 8. 再現性・データ管理・ライセンス

- 本実験データはすべて自前生成の合成データ（著作権・個人情報ゼロ、固定シードで 100% 再生成可能）。公開可能。
- 生成器・manifest・ハッシュ・結果 JSON・解析スクリプトをリポジトリに残し、`experiments/data/`（ローカル大容量メディア）は `.gitignore` 対象、再生成手順を README/レポートに記載。
- クラウド応答はキャッシュ（`experiments/data/p4_cache/` 等・gitignore）に保存し、再解析の追加 API コストを避ける。キャッシュキーは provider/model/payload の SHA-256。
- レポートには実行時点のモデル名・価格仮定・OCR 版・ライブラリ版・総 API 呼び出し数・トークン・概算コスト・失敗数を記載する。
- Stage 0 パイロットデータ（`experiments/data/pilot_p4/`、seed=20261216）は再現用に保持するが本実験入力に使用しない（§2.4）。

---

## 9. 凍結宣言

本ファイルの RQ・仮説、データ規模と構成（N=200、cal 100 / test 100）、劣化・不均衡・実 OCR の組み込み、比較条件とアブレーション、クロスベンダーアーム、主・副指標の定義、固定シード、統計手法（McNemar / Wilcoxon / Clopper-Pearson / Holm）、レイテンシ反復計測、3 破綻境界、承認ゲートおよび Stage 0 非重複（リークゼロ）プロトコルは **2026-12-17 に凍結** する。変更が必要な場合は理由を明記した「追記ログ」を §10 末尾に追加し、元の記述を消さない。

---

## 10. 追記ログ

- **2026-12-17（Rev.1.0 初回凍結・Stage 1 完了）**:
  - ユーザー確認を経て、ターゲット $\alpha$ = 主 0.05・副 0.01、本実験 $N=200$（較正 100 / テスト 100、層化 50/50）、ローカル機密前段 = 決定論ルール＋ローカルテキスト層/`strands-decider-e2b` テキスト判定＋fail-closed＋軽量ローカル OCR（Tesseract 5.x 第一候補、RapidOCR CPU 代替）を凍結。
  - Stage 0 実測（`docs/22b_multimodal_pilot_report.md` / `experiments/p4_stage0_pilot_results.json`）を反映: 画素縮小によるトークン節約仮説の撤回、512px 下限、Modality/Model Escalation、PDF 直入力既定、共有メディア $M$ パレート優位、メディアトークンアサーション、音声・PDF トークン係数。
  - Stage 0 の限界（クリーン合成・実 OCR なし・単発レイテンシ・小標本）を踏まえ、本実験へスキャン歪み・ノイズ・低コントラスト・解像度劣化（512px 未満 30 件）・クラス不均衡（approve_safe 60%）・実 OCR 比較・レイテンシ 20 案件 × 5 反復計測を必須化。
  - クロスベンダー外部妥当性アームとして `gpt-6-luna-decision`（OpenCode Go Plus・同一 `/inference/go/systemone`）を画像 60 件サブセットへ追加。
  - 固定シード表: `20261218`（主データ生成）・`20261219`（分割）・`20261220`（bootstrap）・`20261221`（G3）・`20261222`（G4）・`20261223`（latency probe）・`20261224`（xvendor subset）。Stage 0 シード `20261216` は本実験で使用禁止。
  - 仕様書 `docs/23_paper4_multimodal_gatekeeper_spec.md` と整合。詳細設計の帰結として $n_{\min}(0.05)=19$、$n_{\min}(0.01)=99$、較正 100 件での許容 FA は $\alpha=0.05$ で 4 件、$\alpha=0.01$ で 0 件。テスト 100 件では $\alpha=0.01$ の経験 CP 上界を 1% 以下にできない（0 FA でも 3.6%）ため、副 $\alpha=0.01$ は数学的保証・閾値成立・経験値の記述報告とし、過大な経験的証明確認をしない。
