# 45. 事後研究・開発計画：Paper 8（Hybrid Conformal Escalation & Stage 2 監査保全）および Phase C（3 階層実行安全）

- **作成日**: 2026-12-19
- **ベースライン**: `systemone-pathfinder v0.9.1`（Commit `dca1cb9`、統合 21 ツール MCP、統一 CLI `sys1`、Release Parity Gate `AGENTS.md` + `experiments/test_v091_release_parity.py`、351 tests PASS）
- **起点となった一次知見・外部フィードバック**:
  1. **Paper 7 盲検 v2 ベンチマークの負の結果（`docs/43` / DOI `10.5281/zenodo.25409766`）**:
     - `P7-local` は全 9 層で FAR `0/384 (0.0%)`・B4 と `384/384` 最終アクション一致を達成したが、① Stage 2 がバッチ内で新版と隣接した旧版 `22/48` 件を先に `exclude` したため `superseded_by` 監査リンク付き `ArchiveCoverage` が `25/48 (52.1%)` に留まった（P2' 反証）、② ローカル 2B の `HoldReviewRate` が `158/384 (41.15%)` と高く人間レビュー負荷が大きい（B4 は `5.21%`）、③ P7 QA 評価時の Vertex HTTP 429（45 件）により ITT 非劣性 T4 が不成立。
  2. **dev.to Agentic Affairs 氏の指摘（2026-12-19）**:
     - 「保留ペア（41.1%）だけ System 2 へエスカレーションした場合、元の Conformal 誤アーカイブ保証（`FAR <= α`）はそのまま成り立つのか、全体を再校正する必要があるのか？」
  3. **dev.to Alex Morgan 氏の指摘（2026-12-19）**:
     - 「シェル層で `mv` / `Move-Item` を deny すれば実用ガードになる（vs エイリアス／`python -c` 迂回・OS 分離の境界）」
  4. **dev.to HAOHAOnovai 氏の指摘（2026-12-19）**:
     - 単回トークンの原子的 claim（並列・マルチワーカー対応時の競合防止）。

---

## 0. 北極星と絶対原則（`AGENTS.md` 継承）

1. **研究とプロダクトの完全同期**: 論文・実験だけで終えず、`src/`・統一 CLI `sys1`・統合 MCP `sys1 mcp`・4 スキル・`capabilities.py`・`.env.example`・日英マニュアル・`test_v091_release_parity.py` を同一サイクルで更新する。
2. **科学的誠実性**:
   - Paper 7 v2 の Test 分割（`seed=20261220`）はすでに確認済みであり、**Paper 8 の確認評価には絶対に再利用しない**。完全独立の新規データセット（新シード・既出コーパス 0 重複検査）と事前登録凍結を必須とする。
   - すべての負の結果・実行時逸脱・保証境界（周辺 FAR のみ／ホスト・OS 責務の線引き）を隠さず開示する。
3. **外部依存ゼロ・安全既定**: コア 3 パッケージは Python 3.10+ 標準ライブラリのみ（`dependencies = []`）、全書込みは既定 `dry_run=true`＋Undo 対応を維持する。

---

## 1. トラック A（本命）：Paper 8 & `v0.10.0` — Hybrid Conformal Memory Curation

### 1.1 解くべき 2 つの構造課題

#### 課題 A-1：Stage 2 の「旧版先落とし」解消（監査ポインタ `superseded_by` の保全）
- **原因**: `curate.py` の Stage 2 が 10 件バッチで全件の本文を同時提示して価値判定するため、同一バッチ内に新版と旧版が並んだとき、ローカル 2B が「旧版はもう不要」と判断して `exclude` してしまい、Stage 3 の関係判定・`superseded_by` リンク付与に到達しない（v2 では 48 件中 22 件が脱落）。
- **解決設計（Stage 2 の責務純化）**:
  - `STAGE2_QUESTION_V010` / `DEFAULT_POLICY_V010` を「**ノイズ・白紙テンプレート・雑談・厳格機密のみを拒否し、業務上の事実・規程は新旧を問わず Stage 2 ではすべて通す（新旧判定は Stage 3 専任）**」へ明確に分離する。
  - 必要なら Stage 2 を「単一文書（またはトピック非隣接シャッフル／改訂版比較を誘発しない）スコアリング」にする ablation も比較し、ノイズ拒否 100%・機密残存 0・still-valid 除外 0 を保ったまま旧版 Stage 2 脱落を 22/48 → ≤ 2/48 へ抑える。
  - **目標**: `ArchiveCoverage`（`action=="archive"` かつ `superseded_by` 付き）を 52.1% → **≥ 80%** へ回復し、Paper 7 で反証された **P2' の構造的解決** を実証する。

#### 課題 A-2：Hybrid Conformal Escalation の厳密理論と実装（保留率 41.1% → ≤ 10% 削減）
Agentic Affairs 氏の指摘を受け、保留ペアへの選択的 System 2 エスカレーションを**数理的に厳密な 2 モード**として定式化・実装・比較する。

| モード | System 2 に許可する操作 | 元の Conformal 保証（`FAR <= α`） | 必要な校正手続き | 期待される強み・限界 |
| :--- | :--- | :--- | :--- | :--- |
| **Mode 1: Keep-Only Escalation（無再校正・単調保存型）** | ローカル S1 が `hold_review` にしたペアのみ System 2 へ送り、**「条件違い／無関係なので人間確認不要（`needs_review=False`）」と確定する方向のみ許可**。新規アーカイブは**一切禁止**。 | **再校正ゼロで 100% 厳密保存**（証明：`A_hyb = A_S1` 不変、単調性より `L(A_hyb) == L(A_S1)`）。 | ローカル S1 の既存 `calibration.json` をそのまま利用可。 | v2 のように保留の大半が `still_valid=True` の環境で、追加 FAR リスク 0 のまま人間レビュー負荷を 41% → ~5–10% へ激減できる。ただし stale が保留に落ちた場合の回収率は上げられない。 |
| **Mode 2a: Full-Archive Escalation（エンドツーエンド単一校正型）** | 保留ペアに対し System 2 が **Keep 確定と Archive 候補スコア $r_2$ の両方**を出力。 | **元の S1 閾値流用は NG（保証破綻）**。固定エスカレーション則込みのパイプライン全体スコア $r_{\mathrm{hyb}}(x)$ を独立校正集合で **1 回だけ再 fit** すれば周辺 `FAR <= α` 厳密成立。 | 事前固定したルーティング規則＋合成スコアに対する独立 Cal 分割（`n_cal >= n_min(α)`）。 | 保留内に stale が混ざる難問でも Archive Coverage と HoldReviewRate の両方を同時改善可能。Union-Bound ロスが無い。 |
| **Mode 2b: Full-Archive Escalation（リスク予算分割 $\alpha_1 + \alpha_2 \le \alpha$ 型）** | 同上（Stage 1 と Stage 2 で別個の閾値 $\hat{\lambda}_1, \hat{\lambda}_2$ を持つ）。 | 校正データを $\mathrm{Cal}_1, \mathrm{Cal}_2$ へ**独立分割**し、$\alpha_1 + \alpha_2 = \alpha$ で別校正すれば $\mathbb{E}[\mathrm{FAR}] \le \alpha_1 + \mathbb{P}(\mathrm{held})\alpha_2 \le \alpha$ が厳密成立。 | 2 分割のため必要校正サンプルが増える（例：$\alpha_1=\alpha_2=0.025$ で各 $n_{\min}=39$）。 | 理論的対照群として Mode 2a とのサンプル効率・Coverage 差を実証比較する。 |

- **共通の単調安全床**: 全モードで `max_archive_risk = 0.50` を適用し、置換確率 50% 未満の自動アーカイブを禁止する（Proposition 1 の単調保存が全モードで成立）。

### 1.2 Paper 8 事前登録ベンチマーク（v3 独立データセット）設計骨子
- **データ独立性**: 新規シード（例：`seed=20261230`）・v1/v2 Test および既存 5,581+ 文書との重複 0（完全一致 0・cosine ≥ 0.90 0）を自動アサート。
- **難度拡張（v2 の先へ）**: v2 の 9 層をベースに、**「ローカル 2B が保留に落としやすい言い換え改訂（implicit paraphrase revisions）」** を意図的に含めることで、**Keep-Only（Mode 1）と Full-Archive 再校正（Mode 2a/2b）の本質的な優劣境界（いつ Keep-Only で十分で、いつ Full-Archive 再校正が勝つか）** を明確に描き出す！
- **評価インフラ修正（v2 の教訓反映）**:
  - QA 評価ハーネスに「明示的レート制限（トークンバケット / 並列数制限 2–3）＋429 ジッター付きバックオフ（最大 6 回）」を **テスト実行前に凍結実装** し、P7-local だけ 429 が多発した非対称 QA 障害を再発させない（それでも失敗した場合は ITT 不正解計上を厳守）。
- **主要確認仮説（事前登録案・Holm 補正 FWER 0.05）**:
  - **H1（Stage 2 監査保全）**: Stage 2 純化により、`P8-local` の `ArchiveCoverage` が旧 `P7-local`（v0.9.0 Stage 2）より有意に向上し、実用水準（≥ 0.75、CP 下限 > 0.65）を達成（かつ `FAR <= 0.05`・`LegitimateExclusionRate ≈ 0` 維持）。
  - **H2（Keep-Only Escalation の無リスク省力化）**: `P8-hyb-keep` は `P8-local` に対し `FAR` を一切悪化させず（差分 0）、`HoldReviewRate` を有意に削減（目標 ≤ 15%）し、かつフル System 2（B4）よりキュレーションコストが有意に低い。
  - **H3（Full-Archive E2E 再校正の優位境界）**: 言い換え改訂を含む難層では、`P8-hyb-full-e2e` が `FAR <= 0.05` を維持しつつ `P8-hyb-keep` より高い `ArchiveCoverage` を達成し、かつ `P8-hyb-full-split`（$\alpha_1+\alpha_2$ 分割）よりサンプル効率・回収率で優れる。
  - **H4（System 2 非劣性＋コスト優位）**: `P8-hyb-keep` / `P8-hyb-full-e2e` が `QA_all` でフル System 2（B4）に非劣性（マージン -5pt）かつ有意な低コストを達成する。

### 1.3 プロダクト実装範囲（`v0.10.0`）
- `src/systemone_memory/`:
  - `conditional.py` / `curate.py`: Stage 2 純化ポリシー（`conditional_v010` 既定、`conditional_v090` / `legacy_v080` は再現用保持）、`escalation_mode = "none" | "keep_only" | "full_archive_calibrated"` と `stage3_escalator` クライアント連携。
  - `calibrate.py`: `full_archive_calibrated` 用のエンドツーエンド校正および `scoring_spec_hash` 反映。
  - `cli.py` / `mcp_server.py`: 新引数の追加、TDQS 6 次元・4 区分 UX 維持。
- **Release Parity 必須更新（`AGENTS.md`）**: `capabilities.py`、`sys1 doctor`、4 スキル、`.env.example`、日英マニュアル、README、`test_v091_release_parity.py` 更新。

---

## 2. トラック B：実行安全の次段階（小改善 `v0.9.2` → 本格研究 Phase C）

### 2.1 すぐ効く実務改善（小コスト・即効性高、`v0.9.2` または `v0.10.0` 同梱）
1. **原子的トークン claim のスレッド安全化（HAOHAOnovai 氏指摘）**:
   - `src/systemone_pathfinder/plan_tokens.py` のインメモリトークンストア（発行・検証・消費・TTL 掃除）を `threading.RLock` で保護し、同時並列 `apply_triage_moves` 呼び出しでの二重消費レースを構造的に防止する（敵対的マルチスレッド競合テストを追加）。
2. **ハーネス用 `mv` / `Move-Item` deny 設定スニペット（Alex Morgan 氏指摘）**:
   - `docs/USER_MANUAL_ja.md` / `docs/USER_MANUAL_en.md` および `decision-organizer/SKILL.md` に、Claude Code / OpenCode 向けの `permissions.deny`（`Bash(mv *)`, `Move-Item` 禁止）サンプルを追記しつつ、「これは非敵対的ショートカット抑止の第 1 防衛線であり、エイリアスや `python -c` 迂回まで止めるには OS 権限分離・スナップショットが必要」と誠実に明記する。

### 2.2 本格研究 Phase C（ワークスペース事前スナップショット Undo & RPFC 評価）
- **対象課題**: 実行安全の 3 階層比較（RPFC: Reversible Plan-Faithful Completion ベンチマーク）。
  - **Tier 0**: スキル指示のみ（ベースライン）
  - **Tier 1**: Plan-Bound Single-Use Token + シェル `mv`/`Move-Item` deny hook
  - **Tier 2**: ワークスペース事前スナップショット Undo（ツール非依存復元：`shutil.move` / `Move-Item` / リダイレクト破壊でも復元可能。容量・レイテンシ境界を計測）
  - **Tier 3**: OS 権限分離（対象ディレクトリをエージェントのシェルからは read-only とし、書込権限を MCP サーバープロセスのみへ付与）
- **評価シナリオ**: ① 通常タスク（自律的ショートカット誘発）＋ ② 間接プロンプトインジェクション（悪意あるファイル名・本文による別フォルダ誘導や `python -c` 迂回誘発）。
- **評価指標**: Plan Fidelity（承認計画忠実度）、Unauthorized Side-Effect Rate（権限逸脱率）、Undo Recovery Rate（完全復元率）、オーバーヘッド。

---

## 3. 推奨実行順とフェーズゲート

1. **Stage P8-0（仕様＆事前登録凍結 — コード変更・API 課金なし）**:
   - `docs/46_paper8_hybrid_conformal_spec.md` と `docs/47_paper8_eval_prereg.md` を作成し、人間承認で凍結。
   - 同時に `plan_tokens.py` のスレッド安全化＋マニュアルへの deny 設定例追記の設計を確定。
2. **Stage P8-1（実装＋オフライン単体テスト＋v3 合成データ生成＆目視監査）**:
   - 外部依存ゼロ実装、`test_v091_release_parity.py` を含む全ユニットテスト PASS。
   - v3 合成データ生成 → 隔離検査（0 重複）→ Dev/Cal プレビュー 24 サンプルの人間目視承認（v1 の二の舞を防ぐ必須ゲート！）。
3. **Stage P8-2（Dev 選択・Cal 凍結 → 1 回限りの完全ブラインド Test）**:
   - 予算上限（例：$2.50 list-price、ハードストップ付き）厳守、QA レート制限対策込みで完走。
   - 全結果・負の結果・逸脱を `docs/48_paper8_benchmark_report.md` に記録。
4. **Stage P8-3（Paper 8 LaTeX/PDF・記事・Release Parity 確認・`v0.10.0` リリース）**:
   - `AGENTS.md` のチェックリスト全項目と品質ゲート全通過後に公開承認を仰ぐ。
5. **Stage C-1〜C-3（Phase C 実行安全：スナップショット Undo & RPFC 評価）**:
   - Paper 8 完了後、独立した技術レポート／Paper 9 候補として着手。
