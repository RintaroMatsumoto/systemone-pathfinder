# Paper 6 研究・実験計画書：Multimodal Sleep-Time Memory Curation for Computer-Use Agents and Video Streams

**作成日**: 2026-12-17  
**シリーズ位置づけ**: Paper 1（[10.5281/zenodo.24972909](https://doi.org/10.5281/zenodo.24972909)）・Paper 2（[10.5281/zenodo.25001970](https://doi.org/10.5281/zenodo.25001970)）・Paper 3（[10.5281/zenodo.25267409](https://doi.org/10.5281/zenodo.25267409)）・Paper 4（[10.5281/zenodo.25314795](https://doi.org/10.5281/zenodo.25314795)）・Paper 5（[10.5281/zenodo.25317402](https://doi.org/10.5281/zenodo.25317402)）を統合するシリーズ第 6 論文（集大成）  
**製品化目標**: `systemone-pathfinder v0.7.0`（`systemone_memory` マルチモーダル記憶拡張・`derived_from` 削除伝播 CLI/MCP・動画キーフレームトリアージ）

---

## 1. 研究背景と問題意識

ブラウザ操作・デスクトップ自動化を担う **Computer-Use エージェント** や **会議・作業録画を扱う常駐エージェント** は、1 セッションで数百〜数千枚のスクリーンショットや長時間動画を蓄積する。これをそのまま記憶として保持すると、テキスト記憶（Paper 3 で追記型 QA が 26.0% まで急落）以上に深刻な 4 つの破綻が起きる：

1. **Stale Screen Poisoning（旧画面汚染）**: 設定変更前の画面・修正前のエラーダイアログ・旧版の注文状態が最新画面と並存し、後続の VLM が古い画面状態を現在と取り違える。
2. **冗長フレーム爆発**: ローディングスピナー・アイドル画面・微細スクロールなど情報量ゼロの重複フレームが画像トークン（1,064 tok/枚固定、Paper 4 実測）を浪費する。
3. **機密映り込みの不可逆漏洩**: パスワード欄・API キー・顧客 PII・通知トーストが一瞬映り込んだスクショや動画区間を外部 VLM へ丸投げすると、後から削除できない。
4. **要約による出自喪失と削除不能**: スクショをテキスト要約へ潰すと視覚根拠が失われ、後から「あの顧客画面を消してほしい」と要求されても派生要約から確実に消去できない。

Paper 6 は、Paper 3 の **非破壊・可逆な睡眠型記憶キュレーション（マニフェスト＋Undo＋`derived_from` DAG 削除伝播）** に、Paper 4–5 の **マルチモーダル System 1 判定モデル（`gemini-decision-2`）＋ 512 px 下限 ＋ 4 象限ルーティング ＋ 厳格プライバシー境界** を統合し、**Computer-Use スクリーンショット列と動画ストリームの睡眠記憶整理** を数理・実験・実装の三面から確立する。

---

## 2. リサーチクエスチョン（RQ1–RQ4）と 4 つの形式命題

### 2.1 リサーチクエスチョン

- **RQ1（Computer-Use スクショ記憶の睡眠キュレーション ＆ 旧画面汚染の低減）**:
  GUI 操作エージェントのスクリーンショット履歴（120〜180 フレーム：重複・アイドル・状態上書き遷移・通知ノイズ・機密画面が混在）に対し、マルチモーダル睡眠キュレーション（Stage 0 バイト/フレーム差分重複除去 → Stage 2 ノイズ/機密ゲート → Stage 3 画面状態クラスタリング＆最新状態特定）を適用すると、追記型全保持・単純均等間引き（Uniform Every-$K$）・テキスト要約のみと比較して、最新画面状態 QA 精度・トークン削減率・機密外部送信数で有意に優れるか？
- **RQ2（動画直接入力 vs 決定論キーフレーム抽出＋視覚 Decision 2 トリアージ）**:
  合成操作録画・会議録画動画（MP4 クリップ：決定事項・エラー発生・機密ポップアップ・無変化区間が混在）に対し、① 動画直入力（`ContentPart.video` on `gemini-decision-2` / Vertex `gemini-3.8-flash`） vs ② 決定論差分キーフレーム抽出 → 視覚 Decision 2 一括トリアージ（出力 0 トークン） → 該当区間のみ VLM 根拠抽出、のコスト・トークン・レイテンシ・重要区間検出 Recall/F1 を定量比較する。
- **RQ3（到着順メタデータ vs 視覚状態比較の境界 ＆ 堅牢化 `transition` Bisect）**:
  Paper 3（`temporal_mode` 境界）および Paper 4 Exp G3（実モデル単発 `transition` Bisect の失敗）の教訓を受け継ぎ、GUI 操作ストリーム上の状態切替点 $\tau^*$ の特定において、① 時系列追記ログでの `metadata_only` vs 視覚判定、② 順序が壊れた逆順/乱順スクショ群での対称視覚比較、③ 実モデルノイズ下で **多数決/再確認付き `transition` Bisect** が変化点誤差を回復できるかを検証する。
- **RQ4（`derived_from` DAG 削除の完全性 ＆ 3 つの破綻境界）**:
  機密スクショ 1 枚を物理削除した際、そこから VLM が生成した全派生要約・操作ログが `derived_from` DAG 走査で 100% 不可視化されるか？ さらに 3 つの破綻境界（① 高解像度画面上の 1 トグル/1 桁バッジのみの微小 UI 変化、② 画面端の小さな PII/API キー通知トースト、③ 高頻度ウィンドウ切替ストリーム）でどこまで機能しどこで壊れるかを定量化する。

### 2.2 形式命題（Stage 1 で数理凍結）

1. **Prop. 1（マルチモーダル睡眠圧縮のトークン削減と鮮度保存）**: 重複フレーム率 $\pi_{\text{dup}}$・ノイズ率 $\pi_{\text{noise}}$・上書き旧画面率 $\pi_{\text{sup}}$ のストリームに対する正味入力トークン削減率 $\Delta T/T$ と、最新画面保持率の因果関係。
2. **Prop. 2（動画キーフレーム 2 段階トリアージのコスト優位条件）**: 動画直入力トークン曲線 $T_{\text{vid}}(D)$（Stage 0 実測）に対し、差分キーフレーム $K$ 枚の視覚 Decision 2 スクリーニング（$1{,}064$ tok/枚・出力 0）＋採用率 $q_{\text{seg}}$ の VLM 精査が全編 VLM 直入力より安価になる条件 $q_{\text{seg}} < q^*_{\text{vid}}$。
3. **Prop. 3（視覚記憶における到着順・内容比較の分離契約）**: 追記操作ストリームでは `temporal_mode="metadata_only"` が Stage 3 呼出 0 で最適となり、タイムスタンプ欠損アーカイブでは視覚対称比較が必要となる境界（Paper 3 Prop. 2 のマルチモーダル拡張）。
4. **Prop. 4（`derived_from` DAG 削除伝播の不変条件）**: 任意のソースメディア記憶 $u$ を物理削除したとき、DAG 到達可能集合 $\mathrm{Desc}(u)$ の全派生ノード（要約・抽出事実・監査キャッシュ）が到達不能（残留 0）となる決定論的保証。

---

## 3. 比較条件・統計規約・Paper 4–5 からの教訓反映

| アーム | 役割 | モデル / 手法 |
| :--- | :--- | :--- |
| **Baseline 1: Append-Only Visual Memory** | キュレーションなし（全スクショ保持） | 全フレームまたは Top-$k$ をそのまま Vertex `gemini-3.8-flash` へ渡す |
| **Baseline 2: Uniform Subsampling (Every-$K$)** | 単純タイムスタンプ間引き | 一定間隔でフレームを間引き → VLM QA / 動画処理 |
| **Baseline 3: Video / VLM Direct** | ゲートなしの直接 VLM 処理 | Vertex `gemini-3.8-flash`（動画直入力 or 全キーフレーム直接読込） |
| **Baseline 4: OCR + Text Sleep Memory** | Paper 3 既存テキスト方式 | RapidOCR 抽出テキスト → `systemone_memory`（テキストのみ） |
| **Proposed: Multimodal Sleep Memory** | 提案手法（4 段階睡眠キュレーション＋キーフレームトリアージ） | Stage 0 差分重複除去 → Stage 2 ローカル前段/視覚ゲート → Stage 3 `gemini-decision-2` ＋必要区間のみ `gemini-3.8-flash` |

### Paper 4–5 の教訓を最初から組み込む設計規約
1. **Stage 0 独立パイロットを絶対に省略しない**: Paper 5 で Stage 0 省略が境界設計ミス（OLD/NEW 語混入・1 頁 PDF トークン不足・V3 閾値未較正）に繋がった教訓を活かし、Paper 6 では必ず Stage 0 で **① MP4 動画直入力の可否・トークン曲線、② GUI スクショの状態比較確率分布（dev 較正）、③ 微小 UI 変化刺激に語彙リークがないこと** を事前実測する。
2. **視覚 Open-Set / ノイズ閾値は独立 dev セットで事前較正**: テキスト用閾値を流用せず、Stage 0/dev で視覚確率分布を測ってからテストへ凍結適用する。
3. **混合モダリティの分離評価**: テキスト抽出と画像埋め込みを無造作に単一コサイン空間へ混ぜない（Paper 5 モダリティギャップの教訓）。
4. **合成データ＋リークゼロ保証**: 実ユーザー画面・実機密・実 PII は一切使わず、全画面・動画は合成生成（`seed=20261224` 系）とし、Paper 4・Paper 5 全メディアとの SHA-256 交差 0 を強制検証する。
5. **統計規約**: アイテム単位 McNemar / Wilcoxon・Clopper–Pearson 95% CI・Holm 補正・反復レイテンシプローブ・全失敗試行の累積監査 JSON 開示。

---

## 4. 5 段階の実行ロードマップ

### Stage 0: 探索的パイロット（動画直入力 vs キーフレーム実測・予算上限 \$0.20）
- **測定 4 項目**:
  1. **動画直入力プローブ（`ContentPart.video`）**: 合成 MP4 動画（5 秒・10 秒・15 秒、決定事項フレーム 1 枚入り）を OpenCode Go `gemini-decision-2` および Google Direct / Vertex `gemini-3.8-flash` へ送信し、対応可否・秒あたり入力トークン $T_{\text{vid}}(D)$・レイテンシ・正答率を実測。
  2. **キーフレーム比較**: 同じ動画から決定論的フレーム差分で抽出した 512 px+ PNG キーフレーム群を `gemini-decision-2` で一括判定し、動画直入力とのトークン・精度・コストを比較。
  3. **Computer-Use スクショ状態遷移プローブ**: 合成 GUI 画面（設定 ON/OFF、注文ステータス更新、エラー→復旧、スピナー重複、API キー映り込み）各 5 組で、視覚ノイズ/機密確率分布と dev 較正候補を実測。
  4. **刺激リーク自己検査**: 微小 UI 変化ペアに `OLD`/`NEW`/版番号等の明示テキストが一切入っていないことをコードで自動検証。
- **成果物**: `experiments/p6_pilot_media_generator.py`, `experiments/exp_p6_stage0_pilot.py`, `experiments/p6_stage0_pilot_results.json`, `docs/32b_paper6_pilot_report.md`（Go/No-Go 判定）。

### Stage 1: 仕様書（`docs/33`）＆ 評価事前登録書（`docs/34`）の凍結
- Stage 0 実測に基づき `docs/33_paper6_multimodal_memory_spec.md`（Prop 1–4 数理凍結、`v0.7.0` `systemone_memory` マルチモーダル＆`purge` 契約）と `docs/34_paper6_eval_prereg.md`（RQ1–4、確認的主検定 C1–C4、独立 dev 較正規約、3 破綻境界、追記ログ制）を凍結する。

### Stage 2: `v0.7.0` コア実装（`src/systemone_memory/` 拡張）＋ 合成証明 Exp M0（\$0）
- **外部依存ゼロ（stdlib のみ）** で `src/systemone_memory/` を後方互換拡張：
  - `MemoryEntry` へ任意の `media_ref: Optional[str]`, `media_sha256: str`, `media_kind: str`, `frame_index: Optional[int]` を後方互換追加。
  - Stage 0 の決定論的重複除去を「テキスト SHA-256 ＋ メディア SHA-256 ＋ 連続同一フレーム圧縮」へ拡張。
  - `curate_memory` に `include_media="auto"|"true"|"false"`（`ModelCapabilities` 連動・512 px 下限・テキスト専用モデル時は自動安全フォールバック）と、**`purge`（`derived_from` DAG 全派生ノードへの物理削除伝播、`dry_run` 既定・`--apply` 明示時のみ実行）** を CLI (`sys1-memory purge`) および MCP (`purge_memory`) へ追加。
  - 堅牢化 `transition` Bisect（多数決再確認オプション）を `src/systemone_pathfinder/binary_bayes.py` へ後方互換追加。
- **Exp M0（\$0 合成証明）**: `experiments/exp_p6_m0_synthetic.py` で Prop 1–4・DAG 削除不変条件・3 破綻境界を完全検証。

### Stage 3: 本実験（Exp M1–M4・見積承認ゲート必須）
- 独立生成器 `experiments/p6_main_media_generator.py`（Paper 4/5・Stage 0 と SHA-256 交差 0）とハーネス `experiments/exp_p6_stage3_main.py`（`--dry-run` / `--execute` / `--resume` / キャッシュ / `max_api_calls` / 429 バックオフ）を構築し、**見積承認後に実行**：
  - **Exp M1**: Computer-Use スクショ記憶の睡眠キュレーション（150 フレーム・多セッション・30 最新状態 QA、Append-Only / Uniform Every-$K$ / OCR+Text / Proposed 比較）
  - **Exp M2**: 動画ストリームトリアージ（20 合成 MP4 クリップ・イベント検出 Recall/F1・区間 QA・トークン/コスト曲線：Video Direct vs Uniform Frames vs Proposed Keyframe + Decision 2）
  - **Exp M3**: 到着順 vs 逆順スクショ遷移 ＆ 堅牢化 `transition` Bisect（変化点誤差・クエリ数、単発 vs 多数決再確認）
  - **Exp M4**: `derived_from` DAG 物理削除伝播検証（0 残留証明）＋ 3 破綻境界（微小 1 トグル UI・画面端 PII トースト・高頻度ウィンドウ切替）＋ 反復レイテンシプローブ
- **成果物**: `experiments/p6_m{1,2,3,4}_*.json`, `experiments/p6_stage3_stats_summary.json`, `docs/35_paper6_benchmark_report.md`。

### Stage 4: 製品仕上げ（`v0.7.0`）・Paper 6 執筆・PDF ビルド・Zenodo `--dry-run`
- `memory-hygiene` スキル・`sys1 mcp`・`sys1 doctor` へマルチモーダル記憶衛生と `purge_memory` を統合。
- `scripts/gen_paper6_numbers.py`（ヒット数向き自動アサーション付き）→ `paper/paper6_results.tex` 自動生成、`paper/paper6_multimodal_sleep_memory.tex` 執筆（Paper 1–5 の確定 DOI 5 本すべて引用）。
- TinyTeX で PDF ビルド（Error 0 / Warning 0 / Overfull hbox 0）＋ **`pypdf` 全頁テキスト抽出検査**。
- `scripts/publish_paper6_to_zenodo.py --dry-run` 完了、全 3 パッケージ `mypy 0`・`ruff 0`・全テスト PASS・リーク CLEAN を確認してローカルコミット（無断 `git push` / Zenodo `--publish` / PyPI `v0.7.0` / 記事公開禁止）。
