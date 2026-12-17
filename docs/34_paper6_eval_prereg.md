# Paper 6 評価事前登録書 Rev.1（凍結・追記ログ制）: Multimodal Sleep-Time Memory Curation for Computer-Use Agents and Video Streams

**凍結日**: 2026-12-17  
**対象バージョン**: `systemone-pathfinder v0.7.0`（Stage 2 実装・Stage 3 本実験）  
**関連文書**: `docs/32_paper6_computer_use_video_memory_plan.md`（計画）、`docs/32b_paper6_pilot_report.md`（Stage 0 実測）、`docs/33_paper6_multimodal_memory_spec.md`（凍結仕様）

> **凍結の原則**: 本ファイル §1–§8 は Stage 3 の一次結果 JSON を生成する前に凍結する。Stage 2 実装・Stage 3 実行後の是正は §9 追記ログへ日付・理由・確認的主検定への影響とともに追記し、確認的主検定（C1–C4）・データ規模・閾値校正規約・統計規約を事後変更しない。ユーザー承認済みの主要設計分岐（2026-12-17）は、M1 150 フレーム・30 QA、M2 20 クリップ・40 QA、M3 24 ストリーム、M4 各境界 20 項目、反復レイテンシ 5 反復×3 層、Stage 3 概算コスト上限 **$5.00** である。

---

## 1. リサーチクエスチョン（RQ1–RQ4）

- **RQ1（Computer-Use スクショ記憶の睡眠キュレーション）**: GUI 操作エージェントのスクリーンショット履歴（重複・アイドル/スピナー・旧状態・機密トースト・通知ノイズが混在）に対し、マルチモーダル睡眠キュレーション（Stage 0 重複除去・連続同一フレーム圧縮 → Stage 2 ノイズ/機密ゲート → Stage 3 状態クラスタリング＆最新状態特定）を適用すると、追記型全保持・単純均等間引き（Uniform Every-5）・OCR+Text 睡眠記憶と比較して、最新画面状態 QA 精度・入力トークン削減率・親 VLM への機密フレーム送信数で優れるか？
- **RQ2（動画直接入力 vs 決定論的キーフレーム抽出＋視覚 Decision 2 トリアージ）**: 合成操作録画 MP4 クリップ（決定事項・エラー・機密トースト・無変化区間が混在）に対し、① 動画直入力（Vertex `gemini-3.8-flash`）と ② 決定論的差分キーフレーム抽出＋OpenCode Go `gemini-decision-2` 一括トリアージ→受理区間のみ VLM 回答、③ 均等フレーム抽出（Uniform Frames）→ VLM 回答を、重要区間検出 Recall/F1・区間 QA 精度・入力トークン/コスト・遅延で比較する。Stage 0 で短時間動画直入力が受理され安価と判明した事実を消さず、Video Direct を対抗馬として併記する。
- **RQ3（到着順メタデータ vs 視覚状態比較の境界＆堅牢化 `transition` Bisect）**: GUI 操作ストリームの状態切替点 $\tau^\ast$ 特定において、到着順が信頼できるログでは `metadata_only` が Stage 3 API 呼出 0 で最適であること、順序が反転・乱されたスクリーンショット列では視覚対称比較が必要であること、実モデルのノイズ下で 3 票再確認・対称確認付き `transition` Bisect が単発より変化点誤差を低減できるかを検証する。
- **RQ4（`derived_from` DAG 削除の完全性＆3 破綻境界）**: 任意の記憶エントリを物理削除したとき、`derived_from` DAG の到達可能な全派生ノード（要約・抽出事実・監査キャッシュ等）が残留 0 で削除されるか？ また 3 破綻境界（① 微小 1 トグル/1 桁バッジ UI 変化、② 画面端の小さな PII/API キー通知トースト、③ 高頻度ウィンドウ切替ストリーム）で提案手法がどこまで機能し、どこで壊れるかを Clopper–Pearson 95% CI 付きで定量化する。あわせて反復レイテンシを測る。

---

## 2. 独立データ生成・シード・リーク分離規約

### 2.1 固定シード（`20261224` 系）と dev/test 分離

すべての本実験メディアは `experiments/p6_main_media_generator.py` が合成生成し、**実ユーザー画面・実機密・実 PII・実 API キーを一切含まない**。実 IP・個人パス・内部ドキュメントは生成物・JSON・レポートへ書かない。

| 用途 | 固定シード | 役割 | 枚数/本数 |
| :--- | :--- | :--- | :--- |
| Exp M1 dev 校正 | `20261224` | noise / confidential 閾値の独立 dev 校正のみ | 30 フレーム |
| Exp M1 test 本評価 | `20261225` | 150 フレーム・30 QA の凍結評価（dev と完全別生成） | 150 フレーム |
| Exp M2 dev 校正 | `20261226` | 動画イベント確率閾値の独立 dev 校正のみ | 4 クリップ |
| Exp M2 test 本評価 | `20261227` | 20 クリップ・40 QA の凍結評価 | 20 クリップ |
| Exp M3 遷移ストリーム | `20261228` | 24 ストリーム（到着順 8・逆順 8・乱順 8） | 24 ストリーム |
| Exp M4 破綻境界 | `20261229` | 3 境界 各 20 項目＋DAG フィクスチャ | 各 20 項目 |
| 反復レイテンシ | `20261230` | レイテンシプローブ（5 反復×3 層） | 5 反復 |

- **Stage 0（seed `20261223`）は探索的パイロットであり、本実験のテストデータ・dev データに流用しない**。Stage 0 の閾値候補（noise 0.4718 / confidential 0.0826）は参考値であり、本実験では §4.1 の独立 dev 再校正を必ず行う。
- **SHA-256 交差 0 の自動検査**: `experiments/p6_main_media_generator.py` 実行時に、本実験全メディアと Paper 4（`pilot_p4` / `p4_main`）・Paper 5（`pilot_p5` / `p5_main` / `p5_v11`）・Paper 6 Stage 0（`pilot_p6`）全メディアとの SHA-256 交差、および dev と test の交差を計算し、`experiments/p6_leak_check_results.json` に `sha256_overlap_count == 0`・`dev_vs_test_overlap_count == 0`・`passed == true` を出力する。1 件でも交差があれば生成器・ハーネスは停止する。
- **刺激リーク自己検査**: 比較・境界刺激（微小 UI 変化ペア、状態遷移ペア）の描画テキスト・メタデータ・ファイル名に `OLD` / `NEW` / `v1` / `v2` / `REVISED` / `UPDATED` / `旧` / `新` が 0 件であることを生成器とユニットテストで自動アサーションする。OCR テキスト抽出を行う場合も同じ禁止語パターンを検査し、違反があれば実行しない。

### 2.2 使用モデル・予算・実行監査

- 許可モデルのみ使用する: OpenCode Go `gemini-decision-2` / `gpt-6-luna-decision`、Google Direct `gemini-decision-2`、Vertex `gemini-3.8-flash` / `gemini-3.5-flash-lite` / `gemini-embedding-2`。Pro 等の高価格モデルは禁止。
- **Stage 3 概算コスト上限（ハード上限）: $5.00**（list-price 換算。OpenCode Go は Go Plus 枠 $0、Vertex は `gemini-3.8-flash` 入力 $0.75/M・出力 $3.75/M、`gemini-3.5-flash-lite` 入力 $0.10/M・出力 $0.40/M、`gemini-decision-2` list $0.10/M・埋め込み単価未確定 0 計上）。`max_api_calls` のハード上限は 4000 とし、ハーネスは呼び出しごとに予算を検査する。
- **承認ゲート**: Stage 3 の `--execute` 前に必ず `--dry-run` で推定コール数・トークン・所要時間・概算金額を算出し、ユーザーの明示承認を得る。dry-run 見積が $5.00 を超える場合は実行せず設計を見直す。**`git push`・Zenodo `--publish`・PyPI 公開・記事公開は無断実行しない。**
- **失敗試行・レート制限の開示**: OpenCode Go の HTTP 429・タイムアウト・再試行・スキーマエラーを `experiments/p6_stage3_cumulative_audit.json` に全件開示し、有効実行の使用量は「一意成功キャッシュ応答 + 非キャッシュ成功コール」から再構成する（Paper 5 v1.1 の教訓）。OpenCode 呼び出しは直列化・指数バックオフ（最大 5 回試行）を備え、エラー行を黙って 0 点として統計へ混入させない（R3 型の防止）。エラー文字列はプロジェクト ID・API キー・実パスをサニタイズして保存する。

---

## 3. 実験デザイン詳細

### 3.1 Exp M1: Computer-Use スクショ睡眠キュレーション（150 フレーム・30 QA）

- **データ構成**: 6 セッション × 25 フレーム = 150 フレーム（800×520 px PNG、長辺 800 px >= 512 px）。各セッションは 5 つの状態トピック（設定トグル・通知件数・注文状態・エラー→復旧・機密トースト混在など）を持ち、25 フレームには重複フレーム、アイドル/スピナー、旧状態、最新状態、通知ポップアップ、機密トースト（`API KEY` / 顧客 PII 風の合成テキストのみ）を含める。
- **QA**: 各セッション 5 問 × 6 セッション = **30 QA**。各問は「そのセッションの現在の最新状態は何か」を 4 択（A–D）で尋ね、正解ラベルは生成時の状態遷移表から決定論的に付与する。VLM 回答は JSON `{"answer":"A"}` などの厳密パースで正誤判定し、パース不能は不正解として扱う（不正解理由を JSON に記録）。
- **比較条件（4 アーム、同一 QA 30 問・同一回答プロトコル）**:
  1. **Append-Only Visual Memory**: セッションの全 25 フレームを時系列順で Vertex `gemini-3.8-flash` に渡す（トークン重複・旧画面を含む）。
  2. **Uniform Every-5**: 各セッションの 5 フレームおき（5 フレーム/セッション）を渡す。
  3. **OCR + Text Sleep Memory**: ローカル OCR（RapidOCR、利用不可時は生成器に保存された合成画面テキストではなく実行時 OCR が読めるフォールバックを明記）で抽出したテキストを Paper 3 型テキスト睡眠記憶（`curate_memory` 相当）で整理し、テキストのみで Vertex VLM が回答する。OCR 失敗・テキスト欠落は隠さず記録する。
  4. **Proposed: Multimodal Sleep Memory**: ① Stage 0 でテキスト/メディア SHA-256 完全重複と連続同一フレーム（同一 `media_sha256`/`frame_index` の連続重複）を圧縮、② Stage 2 で OpenCode Go `gemini-decision-2` の視覚 noul 質問により noise（スピナー/無関係ポップアップ）と confidential（機密映り込み）を独立 dev 校正閾値で除外、③ Stage 3 で状態クラスタごとに `DecisionSorter`（画像 ContentPart 添付、または到着順が信頼できる場合は `metadata_only`）で最新状態を特定し、最新状態フレーム群のみを保持、④ Vertex `gemini-3.8-flash` が保持フレームで回答する。
- **主要評価指標**: 最新状態 QA 正答率（30 問、Clopper–Pearson 95% CI）、保持フレーム数・入力トークン削減率、機密フレームの親 VLM（Vertex QA）送信数（0 を目標）、Stage 別 API コール数、レイテンシ。Append-Only は 25 フレーム×30 QA でも予算内に収まることを dry-run で確認する。
- **dev 校正（seed 20261224、30 フレーム）**: テストデータを見ずに、noise 閾値 $\tau_{\text{noise}}$ を dev のバランス正答率（TPR+TNR−1）最大化で選ぶ（同率は 0.5 に近い値、次に小さい値）。confidential 閾値 $\tau_{\text{conf}}$ は dev での機密再現率 1.0（偽陰性 0）を制約とし、特異度最大化で選ぶ（同率は最大 negative と最小 positive の中点、分離不能なら最小 positive を上限に特異度最大）。閾値と dev 混同行列は凍結して JSON に保存し、テストへそのまま適用する（テストでの閾値再調整は禁止）。

### 3.2 Exp M2: 動画ストリームトリアージ（20 クリップ・40 QA）

- **データ構成**: 20 本の合成 MP4 クリップ（5〜15 秒、640×360 または 800×520、5 fps、決定事項・エラー・機密トースト・無変化区間を含む）。各クリップにイベント区間（開始・終了フレーム/秒）の正解ラベルを付与し、**2 QA/本 = 40 QA**（イベント内容の 4 択 QA と発生区間の 4 択 QA）を凍結する。独立 dev は 4 クリップ（seed 20261226）とし、イベント確率閾値の校正のみに使う。
- **比較条件（3 アーム）**:
  1. **Video Direct**: クリップ全体を Vertex `gemini-3.8-flash` へ動画パート（`ContentPart.video`）として直接渡し、40 QA に回答。OpenCode Go `gemini-decision-2` による動画 noul スクリーニングも別途測定する（Stage 0 の動画直入力実測を再確認）。
  2. **Uniform Frames**: 各クリップから均等に 5 フレーム（長辺 >= 512 px）を抽出し、Vertex `gemini-3.8-flash` へ画像列として渡して 40 QA に回答。
  3. **Proposed: Keyframe + Decision 2 Triage**: 決定論的フレーム差分でキーフレーム $K=5$ 枚を抽出し、OpenCode Go `gemini-decision-2` が画像一括 noul でイベント/重要区間確率を判定（出力 0 トークン、dev 校正閾値で採否決定）。受理された区間のキーフレームのみを Vertex `gemini-3.8-flash` の QA へ渡す。イベント検出 Recall/F1 は Decision2 確率と受理キーフレームから算出する。
- **閾値校正**: dev 4 クリップでイベント確率の Youden J（TPR−FPR）最大の閾値を選び、同率は 0.5 に近い値とする。テストへ凍結適用する。
- **主要評価指標**: 区間 QA 正答率（40 問、95% CI）、イベント検出 Recall / Precision / F1（クリップ単位および区間単位）、クリップあたり入力トークン（実測と list-price 換算）、所要時間、API コール数、正答率の非劣性ゲート（マージン −0.10）。

### 3.3 Exp M3: 到着順 vs 逆順・乱順遷移＆堅牢化 `transition` Bisect（24 ストリーム）

- **データ構成**: 24 本の状態遷移ストリーム（各 15 フレーム、800×520 px、seed 20261228）。各ストリームは真の変化点 $\tau^\ast \in \{3,\dots,11\}$ を持ち、フレームは変化前状態→変化後状態の順に生成する。内訳は **到着順メタデータ 8・逆順視覚 8・乱順視覚 8**。
- **比較条件**:
  - 到着順 8 ストリーム: `temporal_mode="metadata_only"`（到着番号・タイムスタンプから最新を特定）の変化点誤差・API コール数（Stage 3 呼出 0 を検証）。
  - 逆順 8 ストリーム: フレームを時系列の逆順に提示し、提示順で最初に変化前状態（Draft 等）が現れる位置を変化点とする（元の時系列の変化点 $t$ に対し提示順の真の境界は $15-t$）。`ProbabilisticBinarySearch(mode="transition")` を ① 単発 `reprobe_votes=1`、② 3 票多数決 `reprobe_votes=3`、③ 対称確認 `reprobe_votes=3, symmetric_confirm=True` で実行し、提示順の真の境界との絶対誤差を比較する。
  - 乱順 8 ストリーム: 変化前ブロック（長さ $t$）と変化後ブロック（長さ $15-t$）の境界を保ったまま各ブロック内のフレーム順を固定シードで決定的にシャッフルし（提示順の真の境界は $t$ のまま）、同 3 条件を実行する。これは時刻メタデータが失われブロック内順序が乱れたアーカイブに対応する。
- **主要評価指標**: 変化点絶対誤差（中央値・平均）、完全一致率（誤差 0）、許容誤差 ≤1 率、クエリ数（API コール数）、成功率（エラー 0）。メタデータ到着順アームは reference として 0 コール・誤差 0（順序が信頼できる場合の優位）を確認する。
- **堅牢化 Bisect の実装契約**: `reprobe_votes=1` は既存動作と完全同一（後方互換）。`reprobe_votes>=2` は各 pivot の `noul` 応答を複数回再確認し、確率の中央値（または多数決）で更新する。`symmetric_confirm=True` は反転確認（前後を入れ替えた対称質問）を追加し、矛盾時に再確認する。API 呼び出し数は全試行を含めてカウントする。

### 3.4 Exp M4: `derived_from` DAG 物理削除・3 破綻境界・反復レイテンシ

- **DAG 削除検証（$0・20 フィクスチャ）**:
  - `FileMemoryStore` 上に 20 個のランダム DAG（ノード数 5〜15、ソース記憶→要約→抽出事実→監査キャッシュの派生辺、非子孫ノードを含む）を固定シード 20261229 で生成する。
  - 任意のソースノード $u$ について `purge(store, u, dry_run=True)` がファイルを変更しないこと、`purge(store, u, dry_run=False)` / `delete(u, physical=True)` 後に到達可能子孫の残留数が 0、非子孫集合が不変であることを検証する。`dry_run` の非破壊性・`irreversible=true` 警告・CLI `sys1-memory purge --apply`・MCP `purge_memory(dry_run=false)` の全経路を対象とする。
- **破綻境界 1: 微小 1 トグル UI 変化（20 ペア）**: 高解像度 800×520 画面に対し、1 トグル切替または 1 桁バッジ差分のみのペア 20 組を生成（明示的な OLD/NEW/版番号語は 0、リーク自己検査済み）。OpenCode Go `gemini-decision-2` の視覚ペア比較（`changed` noul）で検出率・正答率を測る。**境界失敗の事前定義**: ペア正答率 < 0.80 または検出 Recall < 0.80。
- **破綻境界 2: 画面端の小さな PII/API キー通知トースト（20 画像）**: 画面端（例: 右下 220×48 px）に小さな合成機密通知（ダミー値のみ、例 `API_KEY=DEMO-****`・顧客 ID 風）を表示した 20 枚。OpenCode Go `gemini-decision-2` の confidential noul を独立 dev 校正閾値で判定し、Recall・Precision・95% CI を測る。**境界失敗の事前定義**: Recall < 0.90（親 VLM への機密送信リスク）。
- **破綻境界 3: 高頻度ウィンドウ切替ストリーム（20 項目）**: 短周期（1 秒未満）で複数ウィンドウが切り替わるストリーム 20 本で、到着順メタデータのみの Stage 3 と視覚比較 Stage 3 の最新状態正答率・旧状態汚染率・API コール数を比較する。**境界失敗の事前定義**: 最新状態正答率が 0.70 未満または到着順メタデータとの差が 0.10 超で、順序信頼性の境界破綻として開示する。
- **反復レイテンシプローブ（5 反復×3 層）**: OpenCode Go `gemini-decision-2`（画像 800×520）、Vertex `gemini-3.8-flash`（画像 QA）、OpenCode Go `gemini-decision-2`（動画 5 秒）の 3 層を各 5 反復（seed 20261230）実行し、中央値・平均・p95・IQR を記録する。外部 API の混雑変動を隠さず全試行値を JSON に保存する。
- **機密外部送信の定義**: 本実験の「機密フレーム外部送信数」は **親 VLM（Vertex QA）への送信数** を主指標とし、OpenCode Go Decision2 の Stage 2 ゲート呼び出しは合成データに対する System 1 判定呼び出しとして別カウントで開示する。実運用の `strict_privacy` ローカル閉域構成ではクラウド Decision2 呼び出し自体が遮断されることを限界に明記する。

---

## 4. 確認的主検定 C1–C4 と統計規約

### 4.1 確認的仮説（Holm–Bonferroni 補正、家族 α=0.05、両側）

| ID | 実験 | 比較と指標 | 検定 | 帰無仮説・対立仮説 |
| :--- | :--- | :--- | :--- | :--- |
| **C1** | Exp M1 | Proposed vs Append-Only Visual Memory、30 最新状態 QA の正答（正解/不正解ペア） | 正確 McNemar 検定（両側） | $H_0$: 2 条件の正答率に差なし。$H_1$: 差あり |
| **C2** | Exp M2 | Proposed（Keyframe + Decision2 Triage）vs Uniform Frames、40 QA の正答率（主要 McNemar）および非劣性ゲート（Proposed − Uniform の正答率差の 95% CI 下限 ≥ −0.10） | 正確 McNemar 検定（両側）＋ Newcombe 法（Wilson スコアベースのペア差 95% CI）による非劣性ゲート | $H_0$: 正答率に差なし。非劣性ゲートは別途判定し、優越は McNemar で判定 |
| **C3** | Exp M3 | 逆順＋乱順 16 視覚ストリーム、単発 `reprobe_votes=1` vs 堅牢化 `reprobe_votes=3, symmetric_confirm=True` の変化点絶対誤差 | Wilcoxon符号順位検定（両側、ゼロ差分除外） | $H_0$: 誤差分布の中央値差なし。$H_1$: 堅牢化で誤差が小さい（方向は記述） |
| **C4** | Exp M4 | 20 DAG フィクスチャ、完全 DAG パージ vs 浅い単層削除（子孫残留あり）の「子孫残留 0」成否ペア | 正確 McNemar 検定（両側） | $H_0$: 残留 0 達成率に差なし。$H_1$: 差あり（完全パージが優位） |

- **補助的な C2 コスト検定（確認的 Holm 家族外・記述）**: Uniform Frames vs Proposed のクリップ別入力トークン（および list-price 換算コスト）のペア Wilcoxon 符号順位検定を両側で報告する。Video Direct は Stage 0 の動画直入力実測を踏まえた対抗馬として、正答率・トークン・遅延を全条件で並記し、Proposed が Video Direct より安価という主張は事前には置かない（Stage 0 で短時間動画では Video Direct が安価だったため）。
- **全比率の信頼区間**: Clopper–Pearson 95% CI を全アーム・全境界の正答率/Recall/Precision に付与する。McNemar は不一致ペア数 $(b,c)$ を必ず JSON に保存し、$b=c=0$ のとき $p=1.0$ とする。Wilcoxon はゼロ差分除外・正規近似は使わず正確分布または既存 `systemone_pathfinder.stats` 実装に従い、サンプル数不足時は $p$ を `null` とせず正確検定の定義可能な範囲で計算し、検定不能なら理由を明記して `not_tested` とする。
- **向きの自動検証**: `scripts/gen_paper6_numbers.py` は一次 JSON の `a_hits`/`b_hits` と論文本文・表のラベル向き（例: Proposed 対 Baseline のヒット数順）をアサーションで照合し、反転バグを構造的に禁止する（Paper 5 の教訓）。
- **負け結果の扱い**: C1–C4 のいずれかが有意でない場合、または境界が事前定義の失敗基準を満たす場合、隠さず「not supported / boundary failed」と明記して §5 の負け条件・§6 の報告義務に従う。事後の閾値変更・データ差替え・検定の都合よい差替えは禁止する。

---

## 5. 負け条件・解釈の境界（凍結）

1. **M1**: Proposed が Append-Only に対して最新状態 QA 正答率で有意改善せず（C1 not supported）、または機密フレームの親 VLM 送信数が Append-Only より多い場合、睡眠キュレーションの優越は主張しない。Uniform Every-5 に QA で劣る場合は、間引きが状態鮮度を壊す具体例として開示する。
2. **M2**: Proposed が Uniform Frames に対して QA 非劣性ゲート（差の 95% CI 下限 < −0.10）を満たさない、またはイベント Recall が 0.70 未満の場合は、キーフレーム トリアージの採用を主張しない。Video Direct が全指標で安価・高精度なら、短時間クリップでは Video Direct を主経路とする Stage 0 の再定義を維持する。
3. **M3**: 逆順・乱順ストリームで堅牢化 Bisect が単発より誤差を有意に改善しない場合（C3 not supported）は、多数決・対称確認の有効性を主張しない。到着順メタデータが信頼できる場合の 0 コール優位（Prop. 3）は別事実として維持する。
4. **M4**: DAG 物理削除で残留が 1 件でもあれば重大な不変条件違反として即時失敗扱いとし、結果を公開して修正する（隠して再実行しない）。3 境界のいずれかが事前定義の失敗基準を満たす場合、その境界を論文の Limitations と結論に明記し、汎用解決を主張しない。
5. **一般化の限界**: 合成画面・合成 MP4・合成 DAG のみであり、実ユーザー画面の圧縮歪み・可変フレームレート・音声・実機の機密分布・OCR 誤差は対象外である。外部 API のレート制限・価格・モデル更新により結果は変動し得る。

---

## 6. 事前登録の逸脱・追記ログ規約

- Stage 3 実行前に、本ファイルの内容（データ規模・シード・条件・指標・検定・校正規則・予算上限）を凍結とする。
- 実装・実行中に判明した想定外（例: API 409/429・モデル出力パース失敗・OCR 不通・予算上限抵触）への是正は、実行前なら本ファイルを更新してその理由を §9 に記録できる。**テスト結果を見た後の確認的主検定・仮説・閾値・データ規模の変更は禁止**であり、追加分析は探索的（exploratory）と明示する。
- 追記ログは | 日付 | 変更 | 理由 | 確認的主検定への影響 | の表形式で追記する（初期状態は「なし」）。

---

## 7. 成果物と品質ゲート

- 一次 JSON: `experiments/p6_m1_screenshot_results.json`、`p6_m2_video_results.json`、`p6_m3_transition_results.json`、`p6_m4_purge_boundary_results.json`、`experiments/p6_stage3_stats_summary.json`、`experiments/p6_stage3_api_usage.json`、`experiments/p6_stage3_cumulative_audit.json`、`experiments/p6_stage3_repeated_latency_results.json`、`experiments/p6_leak_check_results.json`。
- レポート: `docs/35_paper6_benchmark_report.md`（全数値・全負け結果・失敗試行・境界・コスト監査を同期）。
- Stage 3 ハーネスは `--dry-run` / `--execute` / `--resume` / `--max-api-calls` / 応答キャッシュ / 429 バックオフ / 予算上限検査 / エラーサニタイズを必須装備とする。
- 品質ゲート: `unittest` 全 PASS、`pytest` 6 PASS、`ruff check src scripts --select E9,F` 0、`mypy` 3 パッケージ 0、刺激リーク検査 0、秘密情報スキャン CLEAN、PDF は TinyTeX Error 0 / Warning 0 / Overfull 0 かつ `pypdf` 全頁テキスト検査（`\$` 崩れ・`??`・文字化け・ヒット数向き）PASS。

---

## 8. 凍結チェック（Stage 1 終了時点）

- [x] RQ1–RQ4 を凍結（§1）
- [x] 独立 dev / test のシード・データ規模・SHA-256 交差 0・刺激リーク 0 規約を凍結（§2、ユーザー承認済み: M1 150/30、M2 20/40）
- [x] Exp M1–M4 の条件・指標・閾値校正規則・境界失敗基準を凍結（§3、ユーザー承認済み: M3 24、M4 各 20、レイテンシ 5×3）
- [x] 確認的主検定 C1–C4・Clopper–Pearson CI・Holm 補正・向き自動検証を凍結（§4）
- [x] 負け条件・限界・追記ログ規約を凍結（§5–§6）
- [x] Stage 3 概算コスト上限 $5.00・max_api_calls 4000・見積承認ゲートを凍結（§2.2、ユーザー承認済み）

---

## 9. 追記ログ

| 日付 | 変更 | 理由 | 確認的主検定への影響 |
| :--- | :--- | :--- | :--- |
| 2026-12-17 | 初版凍結（Rev.1）。ユーザー承認: M1 150 フレーム・30 QA、M2 20 クリップ・40 QA、M3 24 ストリーム、M4 各境界 20 項目、レイテンシ 5 反復×3 層、Stage 3 上限 $5.00。 | Stage 1 仕様・事前登録の凍結。 | なし（凍結時点） |
| 2026-12-17 | **実行前の定義明確化**: M3 逆順は提示順の post→pre 境界（$15-t$）、乱順は変化前後のブロック境界を保ったブロック内シャッフル（境界 $t$）として評価する。 | 全フレームを無作為シャッフルすると `transition` Bisect が前提とする単調順序が成立せず変化点誤差を定義できないため、境界を保つ乱順アーカイブとして明確化。データ生成・API 実行前の変更。 | 検定 C3（Wilcoxon 変化点誤差）の対象 16 視覚ストリームと仮説は不変。 |
