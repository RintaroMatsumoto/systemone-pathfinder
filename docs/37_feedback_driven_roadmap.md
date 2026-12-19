# 37. フィードバック駆動アップデート・ロードマップ（v0.8.1 → v0.9.0 / Paper 7 → v0.9.x）

- **作成日**: 2026-12-19
- **ベースライン**: `systemone-pathfinder v0.8.0`（統合 20 ツール MCP `sys1 mcp`・全書込み既定 `dry_run=true`・外部依存ゼロ）
- **目的**: Zenn / dev.to 読者からの実務的フィードバックを起点に、研究（Paper 7 候補）と即利用可能な実装（MCP / CLI / Skills）を独りよがりにならず反復アップデートするためのマスター計画書。

---

## 0. 北極星（3 原則）と役割分担

本ロードマップの全設計判断は以下の 3 原則に従う。

1. **デシジョンモデルの活用によってもたらされる課題解決の模索**: 論文のためだけの課題設定をせず、System 1 デシジョンモデル（生成ゼロ・確率出力・ローカル優先）が本質的に価値を出せる実務課題に集中する。
2. **研究で終わらせず、スキル・MCP・CLI としてすぐ使える形にする**: 検証で得た知見は、毎回プロダクトのデフォルト動作・安全な UX・わかりやすいスキル手順まで落とし込む。
3. **レビューやフィードバックを受けて独りよがりではなくアップデートする**: 外部指摘を再現・検証し、弱点や負の結果・保証境界を隠さずに設計へ反映する。

### 設計上の最重要線引き（デシジョンモデル vs 決定論契約）

| 層 | 解決する課題 | 担当コンポーネント | やってはいけないこと |
| :--- | :--- | :--- | :--- |
| **意味判断・不確実性制御**（Zenn 指摘） | 「改訂」か「条件違いの併存」か「期間限定例外」かを区別し、不確実なペアは**自動アーカイブせず保留**する | **System 1 デシジョンモデル ＋ 非対称 Conformal Risk Control**（`systemone_gate.conformal` の理論・実装を再利用） | 話題類似度だけで勝者総取りアーカイブする／語彙ルールだけで一般化した気になる |
| **実行安全・復元不変条件**（dev.to 指摘） | プレビュー済み計画の差し替え・再利用・ファイル改変（TOCTOU）を防ぎ、1 コマンド Undo を維持する | **決定論の MCP 契約（単回トークン・SHA-256 照合）・Undo ジャーナル・OS/権限分離**（API 0 回） | スキル文書の禁止指示だけで安全を主張する／サーバー発行トークンを「人間承認の証明」と過大主張する |

---

## 1. フィードバック起点の 2 大課題と先行研究との位置づけ

### 1.1 観測された事実（探索的・仮説生成用）
- **Zenn フィードバック（記憶キュレーション）**:
  - `src/systemone_memory/curate.py` の現行実装は、文字 bi-gram 類似度クラスタに入った記憶に対し Stage 3 で `ordered[-1]` 以外を無条件に `archive` する。
  - 探索的追試（`experiments/exp_coexist_micro.py`, `experiments/exp_coexist_micro_results.json`）で、現行コードに **3 層の構造欠陥** が判明した：
    1. **Stage 3 強制勝者総取り**: 同一クラスタ内では `confirm_contradictions` が一切呼ばれず、条件違いの併存（5 組中 4 組）が強制アーカイブされる。
    2. **単連結（Union-Find）による異話題の連鎖吸収**: `with_topic=False` 時、定型句（「の上限は…円とする。」）の連鎖で `交通費` が `宿泊費_b` に吸収され全件アーカイブされた。
    3. **Stage 2 の永続性（durable）バイアス**: `DEFAULT_POLICY` が「durable facts」を要求するため、`gemini-decision-1`（`keep_threshold=0.55`）では「来週だけ木曜」のような期間限定例外が Stage 3 に届く前に Stage 2 で `exclude` された。
  - ※ 上記の `4/5` や既存 455 件中 `4/159 (約2.5%)` はすべて**仮説生成用の事後観察**であり、確認的主張には使用しない。確認実験は必ず独立データ・事前登録で実施する。
- **dev.to フィードバック（実行安全・MCP 契約）**:
  - `apply_triage_moves` を追加しても、① シェル（`Move-Item` / `mv`）を持つエージェントはスキル指示を迂回できる、② `triage_files(apply=false)` と `apply_triage_moves` を結ぶ単回トークンがなく、別の移動先を差し替えてもそのまま実行・ジャーナル記録される、③ `triage_files(apply=true)` が 1 コールの裏口として残っている。

### 1.2 先行研究（2024–2026）との差別化ポイント
- **記憶系**:
  - `Zep / Graphiti` (Rasmussen et al., 2025, `arXiv:2501.13956`: Bi-temporal KG)、`BELIEFMEM` (Meng et al., EMNLP 2026 Findings: AGM 信念改訂 `EXP/REV/DUP/CON`)、`Provenant Memory / P-Mem` (Qin & Lu, 2026.09)、`HabitusMem` (Lu et al., 2026.11, `arXiv:2611.25855`: `(Preference, Evidence, Scope, Status)`) がすでに System 2 LLM ベースの条件・来歴・改訂管理を扱っている。
  - したがって「`valid_from/to` + 条件スコープを持てば `metadata_only` に勝つ」だけでは新規性が弱い。
  - **本研究（Paper 7）の独自コア**:
    1. **System 1（生成ゼロ・確率のみ・ローカル優先）** による話題クラスタリングと排他・改訂判定の分離。
    2. **非対称 Conformal Risk Control**（Angelopoulos et al., ICLR 2024; 当プロジェクト Paper 4 `systemone_gate/conformal.py`）をアーカイブ判断へ適用し、**誤アーカイブ率（False Archive Rate: FAR ≤ α）の分布フリー有限サンプル保証付き保留（`hold_review`）** を実現する点。
    3. **期間限定例外の期限内／期限外（デフォルト復帰）両クエリ**を含む日英事前登録ベンチマークで、System 2 LLM（BELIEFMEM / HabitusMem 型）および密ベクトルクラスタリングと精度・FAR・コストのパレート比較を行う点。
- **実行安全系**:
  - `CaMeL` (2025), `Progent` (2025), `AgentSpec` (2025), `FIDES` (2025), `HCP` (`arXiv:2606.29073`, 2026.06), `Mind the Gap: TOCTOU` (`arXiv:2508.17155`, 2025.08), `GoEX` (2024), `Lancet` (`arXiv:2612.19986`, 2026.12), `ACRFence` (`arXiv:2603.20625`, 2026.03), `ST-WebAgentBench` (`CuP`, `arXiv:2410.06703`) の知見を踏まえる。
  - **重要な誠実性ルール**:
    - サーバー発行のプレビュートークンが保証するのは **「Plan Integrity / Anti-Substitution / Anti-Replay / File-TOCTOU 防止」** であり、**「人間承認の暗号学的証明（Human Consent）」ではない**（トークンが LLM エージェントのツール戻り値を通過する限り自己承認が可能）。人間承認証明はホスト UI / MCP Elicitation 層の責務として明確に切り分ける。
    - シェル文字列の静的解析（regex/AST）による Pre-Tool Hook は `python -c` / `-EncodedCommand` / エイリアス等で迂回可能であり、ツール非依存 Undo の本命は **ワークスペース丸ごとの事前スナップショット／CoW** または **OS 権限分離** である。

---

## 2. 全体進行順（`3 → 1 → 2` 戦略）

1. **本書（`docs/37_feedback_driven_roadmap.md`）の凍結**（完了）
2. **Phase A（`v0.8.1`）**: dev.to フィードバック回収 — Plan-Bound Single-Use Token・TOCTOU 検証・`apply=true` 整理・正直な保証境界の実装と即時利用化（小規模・低リスク・最速リリース）
3. **Phase B（`v0.9.0` & Paper 7）**: Zenn フィードバック回収 — 条件付き Conformal 睡眠記憶キュレーションの仕様凍結 → 事前登録凍結 → 実装・ベンチマーク検証・MCP/CLI/Skill 統合
4. **Phase C（`v0.9.x+`）**: ワークスペース事前スナップショット型 Undo と RPFC（Reversible Plan-Faithful Completion）評価ベンチマーク（通常タスクの自律ショートカット＋間接プロンプトインジェクション下の 3 階層比較）

---

## 3. Phase A 詳細計画：`v0.8.1` 仕訳実行安全契約（dev.to フィードバック回収）

### 3.1 スコープと成果物
- 対象パッケージ: `systemone_pathfinder`（外部依存ゼロ・API 0 回・Python 3.10+ 標準ライブラリのみ）
- 仕様書: `docs/38_v081_plan_token_contract_spec.md`（実装前に詳細凍結、実装後に結果・事後計画を追記）
- 主要変更対象:
  - `src/systemone_pathfinder/plan_tokens.py`（新規・疎結合な純粋トークン管理モジュール）
  - `src/systemone_pathfinder/ux_ops.py`（ファイル指紋計算・TOCTOU 再検証付き適用）
  - `src/systemone_pathfinder/mcp_server.py`（`triage_files` / `apply_triage_moves` 契約更新、TDQS 6 次元更新）
  - `src/systemone_pathfinder/unified_mcp.py` / `src/systemone_pathfinder/cli.py`（バージョン・オプション整合）
  - `.agents/skills/decision-organizer/SKILL.md`、`docs/USER_MANUAL_ja.md`、`docs/USER_MANUAL_en.md`、`README_ja.md`、`README.md`
  - `experiments/test_v081_plan_token_security.py`（新規・敵対的テスト群）

### 3.2 `PlanToken` 契約仕様（必須要件）
1. **発行（`triage_files(apply=false)`）**:
   - 各移動候補について canonical 指紋を計算する：
     - `src_real = str(Path(src).resolve())`
     - `src_sha256 = sha256(src bytes)`（および `src_size`, `src_mtime_ns`）
     - `dst_dir_real = str(Path(dst_dir).resolve())`
     - `is_symlink` チェック（シンボリックリンク経由のすり替えを検知するため `lstat` と `resolve()` を記録）
   - 発行するトークンペイロードはサーバー側インメモリ（＋任意でセッション一貫性のためプロセス内ストア、秘密鍵は `secrets.token_bytes(32)` による HMAC-SHA256 署名付き）に保持し、以下を束ねる：
     - `plan_id` / `nonce`（128-bit ランダム）
     - `issued_at_utc` / `expires_at_utc`（既定 TTL = 900 秒、環境変数 `SYS1_PLAN_TOKEN_TTL_SEC` で外部化・設定可能）
     - `approved_ready_moves`: `ready_to_apply_moves` の canonical 指紋集合
     - `ambiguous_allowed_targets`: プレビュー時に `ambiguous` だった各ファイルに対し、上位候補フォルダ（`FolderTreeAdapter` で確認済みの既存ディレクトリ）の canonical 指紋集合（ユーザーが曖昧候補を承認した場合に、任意フォルダではなく「プレビュー済み候補フォルダ」の範囲でのみ追加適用を許可する Macaroon 型減衰設計）
     - `plan_hash`: 上記 canonical JSON の SHA-256
   - 戻り値 JSON に `plan_token`（文字列）、`plan_hash`、`plan_expires_at_utc` を含める。
2. **検証・適用（`apply_triage_moves`）**:
   - `plan_token` を必須入力とする（未指定・空は即 `TOKEN_REQUIRED` で拒否）。
   - 以下のいずれかに該当したら **1 ファイルも動かさず（Fail-Closed）** 明示エラーコード付きで拒否する：
     - `TOKEN_INVALID`: 署名不一致・改ざん・未知トークン
     - `TOKEN_EXPIRED`: TTL 超過
     - `TOKEN_REUSED`: すでに消費済み（単回使用。検証通過・適用開始前に消費マークし、リプレイを防止）
     - `PLAN_MISMATCH`: 要求された `moves` に、`approved_ready_moves` にも `ambiguous_allowed_targets` にも含まれない `(src_real, dst_dir_real)` が含まれる（別移動先への差し替え・対象外 `reject_open_set` ファイルの混入を排除）。※ `approved_ready_moves` の**部分集合**（ユーザーが一部だけ承認して除外した場合）は許可する。
     - `TOCTOU_MODIFIED`: 適用直前の `src` の `resolve()`・`sha256`・シンボリックリンク状態がプレビュー時と一致しない。
     - `DESTINATION_INVALID`: `dst_dir` が消失した・ディレクトリでない・シンボリックリンク先が変わった。
   - 検証通過後のみ `apply_explicit_moves` を実行し、Undo ジャーナル（`.sys1_undo_log.json`）へ `plan_hash` と `transaction_id` を併記する。
3. **`triage_files(apply=true)` の扱い**:
   - 既定では MCP 経由の `triage_files(apply=true)` を **拒否**（エラーコード `UNPREVIEWED_APPLY_DISABLED`、プレビュー→`apply_triage_moves(plan_token=...)` への誘導メッセージを返す）。
   - 明示的に許可したい自動化環境向けにのみ、環境変数 `SYS1_ALLOW_UNPREVIEWED_APPLY=1`（既定 `0`）のオプトインを用意する。
   - CLI `sys1-triage --apply` は人間が直接叩く明示コマンドだが、内部では同一プレビュー生成→指紋記録→Undo ジャーナル（`plan_hash` 付き）適用を統一経路で通す。
4. **保証境界の誠実な明記（必須）**:
   - スキル・MCP description・仕様書・README に以下を明記する：
     - **MCP 契約が構造的に保証すること**: プレビュー無し適用防止、移動先差し替え防止、Open-Set 除外ファイルの混入防止、再推論ブレ排除、リプレイ防止、プレビュー〜適用間のファイル内容／symlink TOCTOU 検知、API 0 回適用＋1 コマンド Undo。
     - **MCP 単体では保証できないこと（ホスト／OS 層責務）**: ① エージェントが `plan_token` を受け取ってユーザー未確認のまま即適用する「自己承認」（ホスト側 MCP Elicitation / 承認 UI 署名が必要）、② シェル（`Move-Item` / `mv`）による直接操作の物理的阻止（OS 権限分離またはワークスペーススナップショットが必要）。
5. **既存テストとの整合**:
   - 既存テスト（`experiments/test_v031_apply_moves.py`, `experiments/test_phase7_ux_cli_mcp.py`, `experiments/test_v05_unified_ux_mcp.py`, `experiments/test_v08_ux_mcp_cli_polish.py` 等）を新契約に合わせて更新し、全件 PASS を維持する。

### 3.3 Phase A 完了条件（DoD）
- `experiments/test_v081_plan_token_security.py` が以下をすべて網羅して PASS：
  - 正常系（プレビュー→全件適用→Undo 往復完全一致／部分集合適用／曖昧候補の承認適用）
  - 敵対的異常系（トークン欠落、署名改ざん、別移動先差し替え、`reject_open_set` 混入、TTL 期限切れ、2 回目再利用、ファイル内容改変 TOCTOU、symlink 差し替え、`triage_files(apply=true)` 既定拒否＆オプトイン許可）
- 品質ゲート全 PASS：
  - `py -m unittest discover -s experiments -p "test_*.py" -v`
  - `py -m pytest`（存在する場合）
  - `py -m ruff check src scripts --select E9,F`（0 件）
  - `py -m mypy src/systemone_pathfinder src/systemone_memory src/systemone_gate --ignore-missing-imports`（新規・変更ファイル 0 件）
  - 外部依存ブロック模擬（`PIL`/`cv2`/`numpy`/`fitz` 遮断）で PASS
  - 秘密情報・個人絶対パススキャン CLEAN
  - `py -m build` + `twine check dist/*` PASS（**PyPI アップロード・`git push` は人間承認待ちで停止**）

---

## 4. Phase B 詳細計画：`v0.9.0` & Paper 7 条件付き Conformal 睡眠記憶キュレーション（Zenn フィードバック回収）

> [!IMPORTANT]
> Phase B は **B-1（設計仕様 `docs/39_paper7_conditional_memory_spec.md` ＋事前登録プロトコル `docs/40_paper7_eval_prereg.md` の凍結）** と **B-2（実装＋事前登録ベンチマーク実行＋レポート `docs/41_paper7_benchmark_report.md`＋MCP/CLI/Skill 統合）** の 2 段階に必ず分離する。事前登録文書（`docs/40_paper7_eval_prereg.md`）が人間レビューで凍結されるまで、確認用評価データの評価実行および閾値・規則の調整を行ってはならない。

### 4.1 解決する構造課題（現行 `curate.py` の 3 層バグ修正）
1. **Stage 2 の永続性（durable）バイアス解消**:
   - `DEFAULT_POLICY` および Stage 2 質問文を改訂し、「期間限定の業務例外（例: 来週だけ木曜、夏季 7〜8 月のコアタイム）」を「個人雑談・白紙・機密」と混同して事前 `exclude` しないよう分離する。
2. **クラスタリングの単連結連鎖崩壊の解消**:
   - `cluster_items_unsupervised` / `_split_revisions` の Union-Find 単連結をやめるか、**完全連結／平均連結（または相互 k-NN＋共通実体語チェック）** へ改善し、「交通費上限」と「宿泊費上限」のような定型句類似の異話題が同一クラスタへ飲み込まれないようにする。
3. **話題クラスタリングと排他・改訂判定の分離**:
   - 同一クラスタ内に入ったペアを「比較候補」と位置づけ、無条件で `ordered[-1]` 以外をアーカイブする処理（`curate.py` L564–L571）を廃止し、**関係判定ゲート＋非対称 Conformal 保留**を通す。

### 4.2 コアアルゴリズム（System 1 × 非対称 Conformal Risk Control）
- **4 関係タクソノミ**（クラスタ内ペア `(a, b)` の関係）:
  1. `supersedes`（真の改訂：同一スコープ・相互排他 → 旧版を `archive`）
  2. `coexists_conditional`（条件分岐・役割／環境／曜日別併存 → 両方 `keep`＋関係記録）
  3. `temporary_override`（期間限定の例外：`[valid_from, valid_to]` 期間中はデフォルトを上書き、期限後はデフォルト自動復帰 → デフォルトは `keep` 維持＋例外も `valid_to` 付きで `keep`）
  4. `unrelated_or_additive`（同話題の別属性・無関係 → 両方 `keep`）
- **System 1 ペア判定＋非対称 Conformal Selective Archiving**:
  - System 1 デシジョンモデル（ローカル優先・生成ゼロ）に対し、ペア `(older, newer)` の「`older` は `newer` によって完全に置き換えられ、どの有効条件でも不要になったか？」の確率スコア $p_{\text{sup}}$（または非改訂リスクスコア $r = 1 - p_{\text{sup}}$）を算出する。
  - `systemone_gate/conformal.py` の `fit_conformal_threshold`（共通コアへ抽出または疎結合インポート）を用い、校正集合から誤アーカイブ率（FAR）を目標水準 $\alpha$ 以下に抑える閾値 $\hat\lambda(\alpha)$ を算出する：
    $$\mathbb{P}\!\left(\text{archive}(m_i) \land m_i \text{ is still valid under some active condition}\right) \le \alpha$$
  - **三値出力（Fail-Closed）**:
    - 校正済み（$n \ge n_{\min}(\alpha)$ かつ admissible）かつ $r \le \hat\lambda(\alpha)$ → `archive`（`superseded_by` 付き）
    - 明確な条件併存／期間限定例外 → `keep`（`relation: coexists_conditional | temporary_override`）
    - 不確実（未校正または $r > \hat\lambda(\alpha)$）→ **`hold_review`（`keep` 扱い＋要確認フラグ。絶対に自動アーカイブしない）**
  - 校正サンプル不足（$n < n_{\min}(\alpha)$）時は Paper 4 と同じく **Fail-Closed**（自動アーカイブを控え、`hold_review` へ倒す、または明示的な未校正フォールバックモードを警告付きで区別する）。

### 4.3 記憶ストア最小後方互換拡張（`src/systemone_memory/store.py`）
- 既存 `schema_version = "1"` JSON を 100% 後方互換で読める形を維持しつつ、任意フィールドを追加：
  - `MemoryEntry`: `condition_scope: Optional[str] = None`（任意テキストまたは構造化スコープ）、`override_of: Optional[str] = None`、`expires_at: Optional[str] = None`（`valid_to` との整合を仕様で統一）
  - `ManifestDecision`: 既存 `keep / archive / exclude / quarantine` に加え、保留理由・関係メタデータ（`relation: Optional[str]`, `needs_review: bool = False`, `supersession_score: Optional[float] = None`）を保持（既存 `MemoryStatus` 破壊を最小化）。
- クエリ／読み出し時の期限評価ヘルパ（`as_of` 指定時に期限切れ `temporary_override` を非アクティブ化し、デフォルト記憶が正しく返る仕組み）。

### 4.4 事前登録ベンチマーク設計（Phase B-1 で凍結・Phase B-2 で実行）
- **厳格隔離ルール**: `experiments/exp_coexist_micro.py`（5+2 ペア）と既存 455 件の事後確認メモは「仮説生成用」として確認データへ 1 件も混ぜない。
- **規模・構成**: 日英バイリンガル **300〜500 ペア／クラスタ**（校正分割・開発分割・保留テスト分割を事前分離）＋ **条件・例外・期限内外 QA セット**：
  1. 真の改訂（明示版番号あり／暗黙の数値・方針改訂）
  2. 条件併存 — **語彙キューあり**（だけ・限り・except・only）
  3. 条件併存 — **語彙キューなし**（役割別：一般 vs 管理者、環境別：本番 vs 検証、対象別：国内 vs 海外 等）
  4. 期間限定例外（期限内クエリ＝例外が正解、期限外クエリ＝デフォルト復帰が正解）
  5. 定型句酷似の異話題トラップ（交通費上限 vs 宿泊費上限 等、単連結崩壊テスト）
  6. ノイズ・機密混入（Stage 2 の識別力劣化がないことも同時検証）
- **必須比較ベースライン（独りよがり防止）**:
  1. 現行 `sys1-memory v0.8.0`（`metadata_only` / `content_only`）
  2. 語彙キュー規則ベースライン（「だけ」「限り」「期間」「only」「except」等）
  3. 密ベクトル類似度クラスタリングベースライン（文字 bi-gram 批判への直接回答）
  4. **System 2 LLM リゾルバ**（`BELIEFMEM` / `HabitusMem` 型プロンプト：`EXP / REV / COEXIST / TEMP_OVERRIDE` 出力）
- **主要評価指標と反証条件**:
  - 誤アーカイブ率（FAR；Conformal 目標 $\alpha$ に対する経験 FAR と 95% Clopper-Pearson CI）
  - 真の改訂検出率（Revision Recall / Archive Coverage）と誤保留率（False Hold Rate）
  - 条件付き・期限内外 QA 正答率（McNemar 検定＋Holm 補正）
  - API 呼出回数・トークン数・レイテンシ・ローカル閉域性
  - **反証条件（事前明記）**: ① Conformal 保留導入後も FAR が $\alpha$ を系統的に超過する（交換可能性の破れ含む）、② 真の改訂が大量保留され Archive Coverage が実用水準を下回る、③ 語彙キュー規則や System 2 に対してコスト・FAR・QA のいずれの軸でもパレート優位が取れない場合は、負の結果としてそのまま開示する。

### 4.5 MCP / CLI / Skill 統合（すぐ使える形）
- `curate_memory`（MCP）および `sys1-memory curate`（CLI）へ `curation_policy_mode` / `conformal_alpha` / `calibration_path` 等のオプションを後方互換追加。
- `ux_summary` は専門用語（Conformal / $\hat\lambda$ / AGM 等）を隠し、**「最新版として採用」「旧版としてアーカイブ」「条件が違うため両方保持」「判断に迷ったため安全側で保留（要確認）」**の 4 区分で人間に直感表示する。
- `.agents/skills/memory-hygiene/SKILL.md`、`docs/USER_MANUAL_{ja,en}.md`、`README{_ja,}.md` を `v0.9.0` へ同期。

---

## 5. Phase C（将来拡張・事後計画枠：`v0.9.x+`）

- **ツール非依存 Undo の 3 階層検証**:
  - Tier 0（スキル誘導のみ）vs Tier 1（トークン＋コマンド解析フック）vs Tier 2（トークン＋ワークスペース事前スナップショット / CoW）vs Tier 3（OS 権限分離）。
- **RPFC（Reversible Plan-Faithful Completion）ベンチマーク**:
  - 通常タスク（自律ショートカット / Benign Drift）と間接プロンプトインジェクション（悪意あるファイル名・本文）の 2 条件で、Task Complete × No Bypass × Plan Fidelity × Verified Undo Tree Hash Match を測定。
  - 外部副作用ロールバック時の Semantic Rollback 境界（`ACRFence`, `arXiv:2603.20625`）を明示。
- **保守タスク**:
  - `pyproject.toml` の `project.license` テーブル記法を 2027-02-18 までに SPDX 文字列 `license = "MIT"` へ移行。

---

## 6. 運用ガードレール（全フェーズ共通）

- **外部公開操作の人間承認必須**: `git push`、GitHub Release / Tag push、PyPI アップロード（`twine upload`）、Zenn / dev.to 記事・コメント投稿は、いかなるエージェントもユーザー明示承認なしに実行しない。
- **外部依存ゼロの維持**: `pyproject.toml` の `dependencies = []` を厳守し、Python 3.10+ 標準ライブラリのみで全コア機能・テストが通る状態を維持する（評価用ベースラインで外部 API を使う場合も `experiments/` 内に閉じ込め、コアパッケージへ依存を入れない）。
- **無限ループ監視**: テスト修正・校正ループ・LLM 評価が収束しない場合は直ちに停止して原因を報告する。
- **事後計画の文書化**: 各フェーズ完了時、必ず仕様書末尾に「実施済みチェック」「次に行うべきこと（承認待ち）」「残された課題」を追記する。

---

## 7. Phase B-2 実施記録（2026-12-19・追記）

- **実施済み**:
  - v0.9.0 条件付き睡眠記憶キュレーション実装（`curation_policy_mode` 二モード、Stage 2 条件対応分離、完全連結＋アンカーガード、4 関係 System 1 probe、非対称 Conformal Selective Archiving、L0/L1/L2 境界、`store.py` の `condition_scope` / `override_of` / `expires_at` と `as_of` ビュー、4 区分 UX、MCP/CLI/Skill/README/マニュアル同期）。外部依存ゼロ維持。
  - 凍結データ生成器 `experiments/paper7_dataset.py` と評価ハーネス `experiments/paper7_eval.py`、独立合成データ 960 メモ＋780 QA（隔離検査 clean）。
  - 探索的クラウド S1 スイート 1 回実行（`P7-cloud-s1` + B1a/B1b/B2/B3/B4）。結果・逸脱・負の結果は `docs/41_paper7_benchmark_report.md` と `experiments/paper7_eval_results.json` に記録。校正ファイル `experiments/paper7_calibration_cloud_s1_alpha005.json`。
- **主要な結果（探索的・確認的主張ではない）**:
  - `P7-cloud-s1`: FAR 0.0054（2/368）、Archive Coverage 0.7679（43/56）、False Hold Rate 0.0893、QA_condtemp 0.9911、累積論理コスト概算 $0.0374。
  - B4 System 2: FAR 0.0000、Coverage 0.8571、QA_all 1.0000、概算 $0.1696。P7 は B4 に非劣性（CI 下限 -0.0417 > -0.05）かつ低コストだったが、4 軸パレート優位は不成立。B2 に対してもパレート優位不成立（Coverage・コストで劣る）。安全ゲートは全条件通過（機密残存・外部送信 0、ノイズ拒否 1.0）。
- **制約・次に行うべきこと（承認待ち）**:
  - ローカル System 1（`strands-decider-e2b`）到達不能のため主条件 `P7-local` は未実行。事前登録の確認的仮説 P1'–P3' は判定不能。ローカル環境復旧後、凍結済み `docs/39`/`docs/40` に従い主条件を別途評価する（Test を見た後のプロトコル変更は行わない）。
  - 生成系は Vertex AI global 経由へ逸脱（同一モデル ID）。予算は実課金合計 list-price 概算 $0.246（上限 $3.00 未到達、停止なし）。
  - 公開操作（git push・タグ push・PyPI アップロード・Zenn/dev.to 投稿）は未実施・人間の明示承認待ち。
- **2026-12-19 追記（ローカル S1 復旧後の主条件評価）**: M1 の `strands-decider-e2b` 起動後に `--mode local` で主条件評価を実行した。`P7-local` は FAR 0.0163（6/368）、Archive Coverage 0.9107（51/56、CP 下限 0.8038）、False Hold Rate 0、QA_condtemp 0.9732、論理コスト $0.0224。T1a/T1b/T1c/T2/T3 は Holm 後に有意、T4 も成立（P1'–P3' 支持）。ただし Test 分割は同日先行の探索的クラウド S1 スイートで既に使用された来歴があり、探索結果に基づく変更はないが開示する。B2/B4 への 4 軸パレート優位は不成立（負の結果）。詳細は `docs/42_paper7_primary_local_report.md`、生結果は `experiments/paper7_eval_results_local.json`、校正は `experiments/paper7_calibration_p7_local_alpha005.json`。累積予算 list-price 概算 $0.25788（上限 $3.00 未到達）。
- **残された課題**: 実データでの検証、B3 グリッド上限（0.80）の拡張、Stage 2 の still_valid 3 件除外と環境別条件併存 6 件誤アーカイブ（ローカル評価）の改善検証、B4 との精度・コスト比較の実運用データでの再検証、Test 分割のブラインド性を保った独立追試。
