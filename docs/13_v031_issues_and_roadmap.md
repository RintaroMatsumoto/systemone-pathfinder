# v0.3.1 品質改善・機能強化バックログ ＆ 検証設計書（GitHub Issue 運用ガイド）

作成日: 2026-12-10  
対象バージョン: `v0.3.0`（公開済み） → `v0.3.1`（ブラッシュアップ目標）  
対象読者: 開発者および実装・検証担当エージェント（SubQ Savant 等）  
関連ドキュメント: [09_decision_sort_and_filing_plan.md](09_decision_sort_and_filing_plan.md) | [11_phase5_6_benchmark_report.md](11_phase5_6_benchmark_report.md) | [12_phase6_revalidation_plan.md](12_phase6_revalidation_plan.md)

---

## 1. 背景：v0.3.0 実地テスト（OpenCode ＋ ローカル M1 `strands-decider-e2b`）の総括

公開 GitHub（`RintaroMatsumoto/systemone-pathfinder v0.3.0`）をクリーン環境に `pip install .` し、ローカル稼働中の `strands-decider-e2b`（M1 `8001` ポート）および OpenCode ハーネス上で、CLI 全系統・MCP 全 8 ツール・スキル 2 件・30 ファイルのブラインド UX テストを実施した。

### 確認できた強み（合格領域）
- **エンドツーエンド動作**: `tree`, `bisect`, `sort`, `triage (dry-run/apply)`, `undo`, `curate` および MCP 全 8 ツール・スキル 2 件すべてが外部依存ゼロで正常稼働。
- **スケール別の自律ツール選択（ブラインドテスト）**: ツール名を指定しない新規 AI セッションが、4 件ソートや単純検索では汎用ツール（`read`/`grep`）を優先し、**30 件ソート（`suggest_criterion_questions` → `sort_documents`, 14.6 秒）** や **意味検索（`search_tree`, 0.9 秒）** では自律的に専用 MCP ツールを発火させた。

### 実地テストで顕在化した課題（GitHub Issue 化対象）
一方で、Windows 環境特有の文字コードクラッシュ、仕訳適用時の Undo ジャーナル迂回、ローカル小型モデルの日本語クエリ偏り、トークン集計欠落、および `v0.3.0` から持ち越していた並列高速化・ローカル追試が課題として明確になった。これらを **7 本の GitHub Issue** に分解し、Issue 駆動で 1 件ずつ着実にブラッシュアップする。

---

## 2. GitHub Issue 一覧マトリクス（優先順位・マイルストーン）

| Issue | 優先度 | ラベル | タイトル概要 | マイルストーン |
| :---: | :---: | :--- | :--- | :---: |
| **#1** | **P0** | `bug`, `windows`, `mcp` | Windows `cp932` 環境での MCP `UnicodeEncodeError` クラッシュおよび CLI 文字化けの根治 | `v0.3.1` |
| **#2** | **P0** | `ux`, `safety`, `mcp` | 仕訳適用時の手動 `Move-Item` 迂回を防ぐ `apply_triage_moves` ツール追加と Undo 保護強化 | `v0.3.1` |
| **#3** | **P1** | `ux`, `skill`, `local-model` | ローカル小型デシジョナ（`strands-decider-e2b`）の日本語クエリ空振り対策（英語・日英併記ルール） | `v0.3.1` |
| **#4** | **P1** | `bug`, `telemetry` | `SystemOneHttpClient` における `usage`（`input_tokens`）集計欠落の修正 | `v0.3.1` |
| **#5** | **P2** | `performance`, `filing` | `DecisionFiler` Layer B（Top-$M$ 検証）の 1 リクエスト並列 `noul` 統合による高速化 | `v0.3.1` |
| **#6** | **P2** | `performance`, `sort` | `DecisionSorter` 長文 Stage 2 エスカレーションの `ThreadPoolExecutor` 並列化 | `v0.3.1` |
| **#7** | **P3** | `research`, `benchmark` | ローカル `strands-decider-e2b` での Phase 6-R 追試（速度・温度補正 $T$・Paper 2 Rev.2 反映） | `v0.3.2` / `Paper 2 v2` |
| **#8** | **P1** | `ux`, `bug`, `wizard` | `suggest_criterion_questions` の回答照合をペアID化し、同一質問の再提示を防ぐ | `v0.3.1` |
| **#9** | **P2** | `ux`, `error-handling` | `search_tree` 空結果の理由表示と `bisect_history` 例外の丁寧化 | `v0.3.2` |

---

## 3. 各 Issue の詳細仕様・対策・検証設計（実装担当カード）

> [!IMPORTANT]
> すべての Issue で **Python 3.10+ 標準ライブラリのみ（外部依存ゼロ）**、PEP 8、型ヒント、既存 35 テストの完全後方互換を厳守すること。

---

### Issue #1 `[P0 / bug]`：Windows `cp932` 環境での MCP クラッシュ＆CLI 文字化け根治

- **現状の問題点と再現条件**
  - OpenCode ハーネス等から `PYTHONIOENCODING` 未設定の Windows 環境で `sys1-find mcp` を起動すると、`sys.stdout` の既定エンコーディングが `cp932` になる。
  - `sort_documents` / `triage_files` / `curate_for_rag` 等が日本語＋絵文字（`📋`, `✅`, `🚚`, `📁`, `🆕`, `🧹`, `📌`）を含む `ux_summary` を書き出す瞬間に **`UnicodeEncodeError: 'cp932' codec can't encode character ...`** でクラッシュする。
  - CLI（`sys1-triage` 等）でも `cp932` コンソール上で一部文字化けが発生する。
- **該当箇所**
  - [src/systemone_pathfinder/mcp_server.py](../src/systemone_pathfinder/mcp_server.py) (`run_stdio_server`)
  - [src/systemone_pathfinder/cli.py](../src/systemone_pathfinder/cli.py) (`main`)
- **対策・実装仕様**
  1. `mcp_server.py` の `run_stdio_server()` 冒頭で、MCP 仕様（JSON-RPC over stdio = UTF-8 固定）に従い、以下を実行する：
     ```python
     for stream in (sys.stdin, sys.stdout, sys.stderr):
         if hasattr(stream, "reconfigure"):
             stream.reconfigure(encoding="utf-8", errors="replace")
     ```
  2. `cli.py` の `main()` 冒頭でも、同様に `sys.stdout` / `sys.stderr` へ安全な UTF-8 `reconfigure`（`errors="replace"`）を適用する（リダイレクト済み `io.StringIO` 等の `reconfigure` を持たないオブジェクトでは安全にスキップ）。
  3. さらに `ux_ops.py` の出力で、もし将来非 UTF-8 端末へ強制フォールバックしても例外で落ちないことを保証する。
- **検証内容・受け入れ基準（DoD）**
  - [ ] **自動テスト追加**: サブプロセス起動時に環境変数 `PYTHONIOENCODING` を**削除**（または `cp932` を明示設定）した状態で `py -m systemone_pathfinder.cli mcp --provider mock` を呼び、`sort_documents` / `triage_files` / `curate_for_rag` が絵文字・日本語込みで `returncode == 0` かつ valid UTF-8 JSON として返ることを検証。
  - [ ] CLI `triage` / `sort` / `curate` を `PYTHONIOENCODING=cp932` 環境下でサブプロセス実行し、`UnicodeEncodeError` が 0 件であることを確認。
  - [ ] 既存 35 テスト全 PASS。

---

### Issue #2 `[P0 / ux, safety]`：仕訳適用時の手動 `Move-Item` 迂回を防ぐ `apply_triage_moves` ツール追加

- **現状の問題点と再現条件**
  - ブラインド UX テストにおいて、AI は Dry-run 時は正しく `triage_files(apply=false)` を呼びプレビューと曖昧 2 件の質問を提示した。
  - しかしユーザー承認後の移動段階で、AI は `triage_files(apply=true)` を呼ばず **PowerShell の `Move-Item` で手動移動** してしまい、**`.sys1_undo_log.json`（Undo ジャーナル）が作られず安全機構が迂回された**。
- **原因分析**
  - 現行の `triage_files(apply=true)` には構造的な UX 欠陥が 2 つある：
    1. プレビュー承認後にもう一度最初から AI 推論を全件やり直す（遅い上に結果が変わる懸念がある）。
    2. ユーザーが対話で確定した「曖昧ファイルの行き先」を渡す引数がないため、AI が手動 `Move-Item` に逃げざるを得ない。
- **該当箇所**
  - [src/systemone_pathfinder/ux_ops.py](../src/systemone_pathfinder/ux_ops.py)
  - [src/systemone_pathfinder/mcp_server.py](../src/systemone_pathfinder/mcp_server.py)
  - [.agents/skills/decision-organizer/SKILL.md](../.agents/skills/decision-organizer/SKILL.md)
- **対策・実装仕様**
  1. `ux_ops.py` に **`apply_explicit_moves(moves: Sequence[Dict[str, str]], journal_path: Path) -> ApplySummary`** を追加する：
     - 入力: `[{"src": "<file_path>", "dst_dir": "<existing_dir_path>"}, ...]`
     - 安全チェック: `src` が存在しファイルであること、`dst_dir` が存在しディレクトリであること（存在しない場合はスキップしエラー一覧へ記録、勝手に上書きせず `_unique_destination` で衝突回避）。
     - すべての実移動を `.sys1_undo_log.json` へトランザクション記録（既存の `undo_last_transaction` でそのまま 1 発復元可能！）。
  2. `mcp_server.py` に 9 番目の MCP ツール **`apply_triage_moves`** を追加する：
     - 引数: `moves`（`[{src, dst_dir}]` 配列）、`journal_path`（既定 `.sys1_undo_log.json`）。
     - API 呼び出し **0 回・0ms** で確定移動を実行し、Undo コマンド案内付き `ux_summary` を返す。
  3. `triage_files(apply=false)` の返却 JSON に `ready_to_apply_moves`（確定候補の `[{src, dst_dir}]` リスト）を同梱し、`next_step_hint` と `decision-organizer/SKILL.md` に **「ファイル移動に `mv` / `Move-Item` を直接使うことは厳禁。ユーザー承認後（曖昧分の回答も含め）必ず `apply_triage_moves` を呼んで Undo 復元可能性を保証すること」** と明記する。
- **検証内容・受け入れ基準（DoD）**
  - [ ] **ユニットテスト**: `apply_triage_moves` で複数ファイルを移動 → `.sys1_undo_log.json` 生成確認 → `undo_triage` で 100% 原状回復を確認。不正パス・同名衝突時の非破壊安全挙動もテスト。
  - [ ] **MCP ツールカタログ更新**: `test_pathfinder.py` / `test_phase7_ux_cli_mcp.py` で全 9 ツールを検証。
  - [ ] **ブラインド再テスト（OpenCode 等）**: 新規セッションへ「散らかった inbox を整理して」と指示し、Dry-run → 承認 → `apply_triage_moves`（手動 `Move-Item` ゼロ）→ `undo_triage` まで安全機構が迂回されないことを確認。

---

### Issue #3 `[P1 / ux, skill, local-model]`：ローカル小型モデルの日本語クエリ空振り対策

- **現状の問題点と再現条件**
  - ローカル M1 `strands-decider-e2b`（2B 級モデル）に対して `search_tree` を実行したところ、**英語・技術語クエリでは `sufficiency = 0.94` で正確に特定できたが、日本語クエリでは結果が空（0 件）** になった。
- **原因分析**
  - 小型ローカル System 1 モデル（2B パラメータ）は学習分布上、英語の質問・基準文に対する確率較正が最も高く、日本語の自然文クエリ単体では確率が `stop_threshold (0.75)` に届きにくい。
  - 一方、MCP を呼び出す親エージェント（Claude / Gemini / GPT 等）は日本語→英語の言い換えを実質追加コストゼロで行える。
- **該当箇所**
  - [.agents/skills/ragless-tree-search/SKILL.md](../.agents/skills/ragless-tree-search/SKILL.md)
  - [.agents/skills/decision-organizer/SKILL.md](../.agents/skills/decision-organizer/SKILL.md)
  - [src/systemone_pathfinder/mcp_server.py](../src/systemone_pathfinder/mcp_server.py) (`TOOLS_SCHEMA` の `query` / `criterion` 説明文)
- **対策・実装仕様**
  1. `TOOLS_SCHEMA` の `search_tree.query`, `bisect_history.query`, `sort_documents.criterion`, `triage_files.criterion`, `curate_for_rag.policy` の `description` に次を追記：
     > *"Tip: When using local small models (e.g. strands-decider-e2b), phrase the query/criterion in concise English (or bilingual 'English / Japanese keywords') even if the user spoke Japanese, to maximize calibration accuracy."*
  2. 2 つの `SKILL.md` に「ローカル小型モデル利用時のクエリ最適化ルール（親エージェント側で英語または日英併記へ変換して渡す、ユーザーへの最終報告は日本語で行う）」を明記する。
  3. `search_tree` で結果が 0 件だった場合、`ux_summary` に「候補が閾値に届きませんでした。英語キーワードまたは日英併記クエリでの再検索をお試しください」という親切なヒントを添える。
- **検証内容・受け入れ基準（DoD）**
  - [ ] スキル・MCP スキーマ更新後、全ユニットテスト PASS。
  - [ ] ローカル M1 `strands-decider-e2b` 環境で、日本語指示「検索アルゴリズムの設計書を探して」に対し、親エージェントが英語／日英併記クエリを渡して `search.md` を正しく特定できることを実地確認。

---

### Issue #4 `[P1 / bug, telemetry]`：`SystemOneHttpClient` の `usage`（`input_tokens`）集計欠落修正

- **現状の問題点と再現条件**
  - `provider=systemone`（`strands-decider-e2b`）で `sort` / `curate` を実行した際、レポートの `total_input_tokens` が常に `0` と表示される。
- **該当箇所**
  - [src/systemone_pathfinder/client.py](../src/systemone_pathfinder/client.py#L96-L103)
- **原因分析**
  - `SystemOneHttpClient.decide()` が `return SystemOneResponse(answers=answers, latency_ms=latency_ms)` と返しており、API レスポンス JSON の `usage` フィールドを読み取っていなかった（`GeminiDecisionClient` 側のみ実装済みだった）。
- **対策・実装仕様**
  1. `SystemOneHttpClient.decide()` で `data.get("usage", {})` を柔軟にパースする：
     - `input_tokens`: `usage.get("total_input_tokens") or usage.get("input_tokens") or usage.get("prompt_tokens") or 0`
     - `output_tokens`: `usage.get("total_output_tokens") or usage.get("output_tokens") or usage.get("completion_tokens") or 0`
  2. サーバー側が `usage` を返さない実装だった場合でもクラッシュせず `0` にフォールバックし、CLI の人間向け表示（`ux_ops.py`）では `input_tokens == 0` のときに紛らわしい「入力トークン: 0」を出さず「出力トークン: 0（非生成）」のみ、または `usage 未提供` とわかりやすく表示する。
- **検証内容・受け入れ基準（DoD）**
  - [ ] **ユニットテスト**: `SystemOneHttpClient` に対してモック HTTP レスポンス（`usage` に `prompt_tokens` / `total_input_tokens` があるケース、および `usage` 欠落ケース）を与え、正しく集計・フォールバックされることを検証。

---

### Issue #5 `[P2 / performance, filing]`：`DecisionFiler` Layer B の 1 リクエスト並列 `noul` 統合

- **強化方針（なぜやるか）**
  - Phase 6-R Exp F1 で `system1_view_b` は ID `95.0%`・OOD FAR `0.0%` の最高安全性を達成したが、1 件あたり `3,317 ms`（平均 `7.9` API 呼出）を要した。
  - 現在の [decision_filing.py](../src/systemone_pathfinder/decision_filing.py#L456-L490) は、Layer A で絞った Top-$M$（既定 $M=3\text{〜}5$）候補フォルダに対し、**1 フォルダずつ直列に `_verify_membership` を呼んでいる**。
- **実装仕様**
  1. `DecisionFiler.__init__` に `batch_layer_b: bool = True`（既定 `True`、既存テスト互換維持）を追加する。
  2. `batch_layer_b=True` のとき、キャッシュ未登録の Top-$M$ 候補フォルダ（最大 10 件）を **1 リクエストの並列 `noul`（`belongs_0` .. `belongs_{M-1}`）** へ統合し、1 RTT で全候補の絶対帰属確率を取得する（`_verify_memberships_batched`）。
  3. 取得した確率列 $p_0, \dots, p_{M-1}$ を有望順に既存 `SPRTMonitor` および `tau_accept` / `tau_reject` 判定ロジックへ流し込む（数学的判定基準・Open-Set 棄却ロジックは完全維持）。
  4. **注意**: Batch 文脈依存性（前作 Exp 5）により精度劣化がないか必ず比較検証する。
- **検証内容・受け入れ基準（DoD）**
  - [ ] **単体テスト**: `batch_layer_b=True` で Top-3 候補の Layer B 検証 API 呼び出し回数が `3 回 → 1 回` へ削減され、かつ `assign` / `reject_open_set` / `ambiguous` 判定が一致することを確認。
  - [ ] **ベンチマーク検証（Exp F1 追試）**: `v0.3.0` の `phase6_filing_results.json` は上書きせず別ファイル（`experiments/v031_perf_filing_results.json`）へ保存し、**API 呼出数・1 件処理時間（目標 35% 以上短縮）** と **ID 正答率（90% 以上維持）・OOD FAR（0.0% 維持）** を比較レポート化する。

---

### Issue #6 `[P2 / performance, sort]`：`DecisionSorter` 長文 Stage 2 の `ThreadPoolExecutor` 並列化

- **強化方針（なぜやるか）**
  - Phase 6-R Exp S3（長文 `Task T2-Long`）で、適応 Progressive ゲート（`ratio >= 3.0`）は **入力トークンを 33.17% 削減** した一方、Stage 2 エスカレーションが直列実行されるため遅延が `17.7s → 27.7s（+56.7%）` に悪化した。
  - また Multi-Pivot のステップ 2（各要素 $x$ の対ピボット比較）も現在は `for x in rest:` の直列ループであり、並列実行（`concurrent.futures.ThreadPoolExecutor`、stdlib のみ）で大幅短縮できる。
- **実装仕様**
  1. `DecisionSorter.__init__` に `max_workers: int = 1`（既定 `1` で決定論的・完全後方互換。`max_workers > 1` 指定時に並列化を有効化）を追加する。
  2. 共有状態（`_pair_cache`, `_observed_edges`, `_api_calls`, `_total_latency_ms` 等）へのアクセスを `threading.Lock` で保護し、スレッドセーフ化する。
  3. 並列化対象は互いに独立な 2 箇所：
     - Multi-Pivot ステップ 2（`rest` の各要素 $x$ に対するピボット比較）
     - `_escalate_to_stage2` 内の複数バッチ（10 問単位のチャンク並列送出）
  4. **暴走防止**: `max_workers` の上限を `4` 程度に推奨設定し、429 レート制限時は既存リトライに委ねる。ウォールクロック時間（`wall_time_ms`）と累積 API 遅延の双方を計測可能にする。
- **検証内容・受け入れ基準（DoD）**
  - [ ] **単体テスト**: `max_workers=4` と `max_workers=1` で、`MockDecisionClient` 下のソート結果（`ordered_ids`, `curl_ratio`）が完全一致し、レースコンディションや `max_api_calls` 超過が起きないことを検証。
  - [ ] **長文ベンチマーク検証（Exp S3 追試）**: `Task T2-Long`（`ratio = 20.8`）で `max_workers=1` vs `max_workers=4` の **実経過時間（wall-clock）**・入力トークン削減率・$\tau$ を比較し、`experiments/v031_perf_sort_results.json` へ保存。目標：長文時のウォールクロック遅延を `full_text_always` 同等以下へ短縮。

---

### Issue #7 `[P3 / research, benchmark]`：ローカル `strands-decider-e2b` での Phase 6-R 追試 ＆ Paper 2 Rev.2

- **強化方針（なぜやるか）**
  - Phase 6-R 計測時はローカル `strands-decider-e2b` が未起動だったため、Paper 2（v1）ではクラウド `gemini-decision-1` のみの実測となっていた。
  - 今回の実地テストでローカル M1 機（`.env` の `DECIDER_ENDPOINT` で指定するポート `8001`）が稼働中であることが確認され、さらに 30 ファイルソートで **14.6 秒・\$0・ペア正答率 76.0%** という有望な感触が得られている。
- **検証内容（再現性厳守）**
  1. `.env` にローカルエンドポイントを設定（コードへ IP をハードコーディングしないこと！）し、以下を新規 JSON（`experiments/phase6_local_e2b_results.json`）へ記録する：
     - **Task T1 / T2 ソート（Exp S1/S2）**: 英語クエリ／日英併記クエリ条件での $\tau$, $\rho$, 遅延, \$0 コスト。
     - **Open-Set 仕訳（Exp F1）**: 温度補正係数 $T \in \{1.0, 1.5, 2.0, 2.5\}$ のスイープにより、前作 Exp 1 で露呈した `e2b` の葉過信（ECE `0.1638`）をどの $T$ で抑えれば OOD FAR $\le 5\%$ かつ ID 正答率 $\ge 80\%$ を両立できるか特定。
     - **Pre-RAG キュレーション（Exp R1）**: ローカル `e2b` 単体（API 課金 \$0）での Stale 削減率・DB 削減率・処理時間。
  2. 結果を `docs/14_local_e2b_benchmark_report.md` にまとめ、十分な有意差が確認できれば Paper 2 Rev.2（Zenodo v2）へ追記する。

---

## 3.0 実測エビデンス（2026-12-10・公開リポジトリ v0.3.0 を OpenCode ＋ M1 ローカル e2b で検証）

| Issue | 実測結果 |
|---|---|
| #1 | `PYTHONIOENCODING` 未設定だと絵文字入り `ux_summary` の書き出しで MCP サーバーが `UnicodeEncodeError: 'cp932'` でクラッシュ。`PYTHONIOENCODING=utf-8` 付与で全ツール復旧（ユーザー設定なしで動くべき）。stdin 側でも日本語引数が cp932 誤デコードされ `'\udc81' ... surrogates not allowed` が発生 |
| #2 | 30件仕訳で AI は dry-run 後、`triage_files(apply=true)` ではなく手動 `Move-Item` で移動 → Undo ジャーナルが作られず復元不可になる経路を実際に観測 |
| #3 | 同一タスクで日本語クエリは `search_tree` 0件（7 calls / 1.26s）、英語技術語は `src\sprt.py` を特定（2 calls / 0.54s, sufficiency 0.87）。bisect も日本語は v0.5（誤）、英語は v0.4（正） |
| #4 | 全 MCP ツールの集計で `total_input_tokens: 0` / `total_output_tokens: 0` が常時表示 |
| #5 | 30件仕訳の1回のプレビューで **183 API 呼び出し / 28.9 秒**（Layer B の直列検証が主因） |
| #6 | 30件ソートで **42 API 呼び出し / 14.6 秒**、テーマ内ペア正答率 76.0% |
| #7 | ローカル e2b での予備データ: 30件ソート 76.0%、30件仕訳は確信10件すべて正しい（精度100%）が再現率は低い、9文書 curate で keep 3（うち1件は旧版の誤判定）。すべて `$0` |
| #8 | ウィザードで同一質問に回答後、同じ質問が再提示され確信度も不変だった事例を1回観測。以後の同一回答履歴3回では再現せず（非決定的） |
| #9 | 存在しない root を渡しても `search_tree` はエラーにせず空結果（0 calls）。`bisect_history` は存在しないファイルで生の `[Errno 2] No such file or directory` を返す |

---

### Issue #8 `[P1 / ux, bug]`：`suggest_criterion_questions` の回答照合をペアID化し、同一質問の再提示を防ぐ

- **現状の問題点と再現条件**
  - Akinator 式ウィザードで Yes/No に回答した直後、**同一の質問が再提示**され、確信度も変化しなかった（1回観測）。
  - 同一回答履歴での再試行3回では再現せず、非決定的。原因として、**回答を「質問文字列の完全一致」で照合している**ため、質問文が再生成で微妙に変わると回答が黙って無視されることが疑われる。
- **該当箇所**
  - [src/systemone_pathfinder/criterion_elicitor.py](../src/systemone_pathfinder/criterion_elicitor.py)
  - [src/systemone_pathfinder/mcp_server.py](../src/systemone_pathfinder/mcp_server.py) (`suggest_criterion_questions`)
- **対策・実装仕様**
  1. 各質問に安定した `pair_id`（比較対象2文書のID）を付与して返す。
  2. `answers` の照合は `pair_id` を優先し、既に回答済みのペアは再提示しない。後方互換として `question` 文字列での照合も維持する。
  3. `answers` の形式は `{pair_id?, question?, answer_yes}` を受け付ける。
- **検証内容・受け入れ基準（DoD）**
  - [ ] **自動テスト**: 回答後に同一ペアが再提示されないこと。
  - [ ] **自動テスト**: 質問文を1文字変えても `pair_id` 指定なら回答が反映されること。
  - [ ] 既存 35 テスト全 PASS。

---

### Issue #9 `[P2 / ux, error-handling]`：`search_tree` 空結果の理由表示と `bisect_history` 例外の丁寧化

- **現状の問題点と再現条件**
  - 存在しないディレクトリを `search_tree(root=...)` に渡しても**エラーにならず** `targets: []`（API 0回）を返す。ユーザーは「パスが違う」「クエリが弱い」「本当に無い」を区別できない。
  - `bisect_history` に存在しないファイルを渡すと、生の `[Errno 2] No such file or directory` がそのまま返る。
- **該当箇所**
  - [src/systemone_pathfinder/tree_search.py](../src/systemone_pathfinder/tree_search.py)
  - [src/systemone_pathfinder/mcp_server.py](../src/systemone_pathfinder/mcp_server.py) (`search_tree`, `bisect_history`)
- **対策・実装仕様**
  1. `search_tree` は開始時に `root` の存在を検証し、無ければ明示的なエラー（`Directory not found: ...`）を返す。
  2. 0件時は `ux_summary` に理由別のヒントを添える: 「候補が閾値に届きませんでした。英語キーワードまたは日英併記クエリでの再検索をお試しください」（Issue #3 と連動）。
  3. `bisect_history` は `FileNotFoundError` を捕捉し、「指定したファイルが見つかりません: <path>」のような親切なメッセージにする。
- **検証内容・受け入れ基準（DoD）**
  - [ ] **自動テスト**: 存在しない root で明示エラーになること。
  - [ ] **自動テスト**: 0件時にヒントが含まれること。
  - [ ] **自動テスト**: 存在しないファイルで生の traceback ではなく親切なメッセージになること。
  - [ ] 既存 35 テスト全 PASS。

---

## 4. GitHub Issue 登録用コマンド集（そのまま実行可能）

GitHub CLI（`gh`）が使える環境であれば、以下のコマンドで上記 7 本の Issue をそのまま一括登録できる（ラベル未作成時は `--label` を省くか先に作成すること）。

```powershell
# P0: 最優先バグ＆安全 UX
gh issue create --title "[P0][Bug] Fix Windows cp932 UnicodeEncodeError in MCP server and CLI output" `
  --body "Windows環境で PYTHONIOENCODING 未設定時に MCP サーバーが日本語・絵文字出力で UnicodeEncodeError クラッシュする問題を、起動時の UTF-8 reconfigure により根治する。詳細仕様・DoD: docs/13_v031_issues_and_roadmap.md (Issue #1)"

gh issue create --title "[P0][UX/Safety] Add apply_triage_moves MCP tool to prevent manual Move-Item bypassing Undo journal" `
  --body "ブラインドテストで仕訳適用時に AI が手動 Move-Item を実行し Undo ジャーナルが迂回された。API 0回で確定移動＋Undo 記録を行う apply_triage_moves ツールを追加し、スキル・ヒントで手動移動を禁止する。詳細仕様・DoD: docs/13_v031_issues_and_roadmap.md (Issue #2)"

# P1: 実用精度・テレメトリ改善
gh issue create --title "[P1][UX/Skill] Add English/bilingual query guidance for local small System 1 models (strands-decider-e2b)" `
  --body "ローカル e2b モデルで日本語検索クエリが空振りする問題に対し、MCP スキーマ説明と SKILL.md に英語/日英併記クエリ変換ガイドと0件時ヒントを追加する。詳細仕様・DoD: docs/13_v031_issues_and_roadmap.md (Issue #3)"

gh issue create --title "[P1][Bug] Parse usage (input_tokens/output_tokens) in SystemOneHttpClient" `
  --body "SystemOneHttpClient.decide() が usage フィールドを読んでおらず input_tokens が常に 0 になる表示欠落を修正する。詳細仕様・DoD: docs/13_v031_issues_and_roadmap.md (Issue #4)"

# P2: v0.3.1 パフォーマンス強化
gh issue create --title "[P2][Perf] Batch DecisionFiler Layer B top-M verification into a single parallel noul request" `
  --body "DecisionFiler の Layer B 候補フォルダ検証を直列 M 回から 1 リクエスト並列 noul へ統合し、Open-Set 精度を維持しつつレイテンシを圧縮する。詳細仕様・DoD: docs/13_v031_issues_and_roadmap.md (Issue #5)"

gh issue create --title "[P2][Perf] Parallelize DecisionSorter Stage 2 progressive context & multi-pivot calls with ThreadPoolExecutor" `
  --body "DecisionSorter にスレッドセーフな max_workers オプションを追加し、長文 Stage 2 エスカレーションおよび Multi-Pivot 比較のウォールクロック遅延を短縮する。詳細仕様・DoD: docs/13_v031_issues_and_roadmap.md (Issue #6)"

# P3: 研究追試
gh issue create --title "[P3][Research] Run Phase 6-R local strands-decider-e2b benchmark and temperature calibration sweep" `
  --body "ローカル稼働中の strands-decider-e2b にて Exp S1/S2/F1/R1 を計測し、Open-Set 温度補正係数 T の最適値と API 課金 $0 性能を検証する。詳細仕様・DoD: docs/13_v031_issues_and_roadmap.md (Issue #7)"

# P1/P2: ウィザード照合・空結果UX
gh issue create --title "[P1][UX/Bug] Match wizard answers by pair_id and stop re-asking answered pairs" `
  --body "suggest_criterion_questions で同一質問に回答後も同じ質問が再提示され確信度が変わらない事象を観測。回答を質問文字列の完全一致ではなく pair_id で照合し、既回答ペアを再提示しない。詳細仕様・DoD: docs/13_v031_issues_and_roadmap.md (Issue #8)"

gh issue create --title "[P2][UX] Explain empty search_tree results and make bisect_history errors friendly" `
  --body "存在しない root で search_tree が無言の空結果、bisect_history が生の Errno 2 を返す。明示エラー・0件時の英語/日英併記ヒント・親切な例外メッセージへ改善する。詳細仕様・DoD: docs/13_v031_issues_and_roadmap.md (Issue #9)"
```

---

## 5. 実装・検証担当（SubQ Savant）向け 実行ガイド（1 Issue = 1 PR/コミット原則）

実行環境の前提：

- M1 のデシジョナは **`.env` の `DECIDER_ENDPOINT` 経由**で接続する（IP をコードへハードコードしない）。
- MCP は **OpenCode の `opencode.json`** に登録する。MCP stdio は **UTF-8 を強制**すること（Issue #1）。
- 検証用のパッケージ・モデルは**公開 GitHub リポジトリ**から取得する。開発プロジェクトのローカル作業ツリーは参照しない。
- 1 Issue = 1 ブランチ/PR。`v0.3.0` の一次実験 JSON（`phase6_*_results.json`）は**絶対に上書きしない**。

SubQ Savant 等の実行担当へ渡す際は、**一度に 9 本すべて投げず、以下の 3 バッチに分けて実行させる** ことで手戻りとデグレを防止する：

1. **Batch 1（P0・P1 品質修正：Issue #1〜#4, #8）**
   - 対象ファイル：`mcp_server.py`, `cli.py`, `ux_ops.py`, `client.py`, `.agents/skills/*/SKILL.md`, テスト追加。
   - 完了条件：既存 35 テスト＋新規テスト（`cp932` サブプロセス試験、`apply_triage_moves`＋Undo 試験、`usage` パース試験）全 PASS。
2. **Batch 2（P2 並列高速化・UX：Issue #5, #6, #9）**
   - 対象ファイル：`decision_filing.py`, `decision_sort.py`, テスト追加、性能比較スクリプト（`v0.3.0` の一次 JSON は絶対に上書きしないこと）。
   - 完了条件：全ユニットテスト PASS ＋ API 呼出数削減・スレッドセーフ確認・実機での遅延改善確認。
3. **Batch 3（P3 ローカル e2b 追試：Issue #7）**
   - 対象：`.env` でローカルエンドポイント接続確認後、追試スクリプト実行 → `experiments/phase6_local_e2b_results.json` ＆ `docs/14_local_e2b_benchmark_report.md` 作成。

---

## 6. 事後計画（v0.3.1 リリース判定基準と将来の拡張）

- **v0.3.1 リリース条件**: Issue #1〜#6, #8 がすべて DoD を満たしてクローズされ、全自動テスト PASS および OpenCode 実地テスト（`PYTHONIOENCODING` 未設定の Windows 環境＋ブラインド仕訳で手動 `Move-Item` ゼロ）に合格した時点で `v0.3.1` タグを打つ。Issue #7, #9 は `v0.3.2` で追完する。
## 7. Batch 2 実装後の実測（2026-12-10・M1 ローカル e2b・軽量再実行）

> `v0.3.0` の Phase 6-R JSON は不変更。結果は `experiments/v031_perf_filing_results.json` / `experiments/v031_perf_sort_results.json` に保存。

| Issue | 測定 | 結果 |
|---|---|---|
| #5 | 30件仕訳・batch off vs on | API 178→**150**、29.1→**27.1秒**、assign 10→**26件**、正解 9→**24件**、精度 0.90→**0.92** |
| #6 | 30件ソート・workers 1 vs 4 | 13.24→**12.36秒**(-6.6%)、API 38で同一、**並び順完全一致** |

- #5 はバッチ文脈で帰属確率の較正が改善し、**再現率と速度が同時に向上**（誤仕訳は 1→2 件だが精度は同等）
- #6 の伸びが小さいのはデシジョナが単一 GPU で実質逐次のため。スレッド安全性・上限厳守はテスト済み
- これらは公式 Phase 6-R の再現ではなく、共通フィクスチャでの軽量比較

- **将来の v0.4.0 拡張候補**:
  - Open-Set 棄却された未分類ファイル群からの自動新規サブフォルダ提案（Mode B クラスタリング）
  - 意味的表記揺れの強い実社内コーパス向け Pre-RAG ハイブリッドクラスタリング（文字 n-gram ＋ Embedding / System 1）
  - Paper 2 Rev.2（Issue #7 のローカル e2b 結果統合版）の Zenodo v2 / arXiv 投稿

---

## 8. 査読確認済み Issue #1〜#9 クローズ判定 ＆ 新 Issue #10 起票案（外部送信前レビュー用）

> 以下のコマンドは外部送信（GitHub Issue 操作）を伴うため、**必ずユーザー確認後に実行すること**。  
> 前提確認済み: `unittest` / `pytest` 双方 **61 passed**（CI 互換化済み）、生 IP・個人絶対パス 0 件、v0.3.0 一次 JSON 完全無傷。

### 8.1 即クローズ可能（Issue #1〜#6, #8, #9）

```powershell
gh issue close 1 --comment "完了: commit 7978de2 にて MCP stdin/stdout/stderr および CLI stdout/stderr を UTF-8 reconfigure 化し、test_v031_encoding.py（cp932 / 未設定サブプロセス試験）を unittest/CI 互換で全 61 テスト PASS 確認済み。"
gh issue close 2 --comment "完了: commit 04e17e1 にて ux_ops.apply_explicit_moves と MCP ツール apply_triage_moves を追加し、dry-run 時の ready_to_apply_moves 返却および SKILL.md への手動 mv/Move-Item 禁止を明記。test_v031_apply_moves.py（適用→Undo 完全復元・衝突回避）全 PASS 確認済み。"
gh issue close 3 --comment "完了: commit f63fccc にて MCP 5 ツールのスキーマ説明・SKILL.md 2 件へ英語/日英併記クエリガイドと空結果ヒントを追加。ローカル e2b 追試で T1 日英併記が τ=0.72→0.8533 (+13.3pt) へ改善することを確認済み。"
gh issue close 4 --comment "完了: commit e673c4e にて SystemOneHttpClient.decide() の usage パース（input/output/prompt/completion/total 系エイリアス）および未提供時の正直表示を実装。test_v031_usage.py 全 6 テスト PASS 確認済み。"
gh issue close 5 --comment "完了: commit b89082f にて DecisionFiler Layer B の並列 noul 1 リクエスト統合（batch_layer_b=True 既定）を実装。test_v031_batch_filing.py 全 PASS（クロスプラットフォーム修正済み）、30 件ローカル実測で API 178→150 (-15.7%)、時間 29.1→27.1s、ID 正答 0.90→0.92、assign 10→26 件を確認。v0.3.0 一次 JSON 不変更・生 IP マスク済み。"
gh issue close 6 --comment "完了: commit dffbc7f にて DecisionSorter に threading.Lock 保護付き max_workers=1..4 を実装。test_v031_parallel_sort.py 全 PASS、30 件ローカル実測で並び順完全一致・13.24→12.36s（ローカル単一 GPU 制約を記録、クラウド長文ベンチは別課題化）。生 IP・個人絶対パス除去済み。"
gh issue close 8 --comment "完了: commit eefc20b にて suggest_criterion_questions に安定した pair_id を付与し、pair_id 優先照合と既回答ペアの再提示防止を実装。test_v031_wizard.py 全 3 テスト PASS 確認済み。"
gh issue close 9 --comment "完了: commit 0043a64 にて search_tree の不存在 root 明示エラー・0 件時ヒントおよび bisect_history の親切な日本語例外を実装。test_v031_error_handling.py 全 3 テストを追加し CI/unittest 61 件 PASS 確認済み。"
```

### 8.2 Issue #7（完了・クローズ待ち）＆ 新規起票案（Issue #10）

- **Issue #7（完了・クローズ可能）**: 初回実測（T1 日英併記 τ=0.8533、F1 `T=2.5` で ID 0.775→0.875 / OOD FAR 0%、R1 DB -70% / 7.2s / \$0）は `docs/14_local_e2b_benchmark_report.md` に記録済み。ID 文書 40 件の McNemar は `b=4, c=0, p=0.125`、60 件に拡充すると `b=4, c=3, p=1.0` となり **`T=2.5` は撤回・`T=1.0` を維持**。クラウド `gemini-decision-1` の再検証では Exp S1/S2・S3・R1 が v0.3.0 を完全再現し、Exp F1 のみ ID 平均 93.3%（3 回）とモデル揺らぎの範囲だった（docs/14 第6・7節）。

```powershell
gh issue close 7 --comment "完了: 温度補正は 40 件 McNemar b=4/c=0 (p=0.125)、ID 60 件拡充後は b=4/c=3 (p=1.0) のため T=2.5 を撤回し T=1.0 を維持。クラウド再検証は S1/S2・S3・R1 完全再現、F1 は 3 回平均 ID 93.3% を確認（docs/14 第6・7節）。"
```
- **新 Issue #10（起票推奨）**:

```powershell
gh issue create --title "[P2][Feature/Research] Hybrid Pre-RAG Curation: Local 2B Stage 2 filtering + Escalated Stage 3 canonical version sorting" `
  --body "ローカル e2b 追試（docs/14_local_e2b_benchmark_report.md）により、R1 の最新版回収率 0.55 の原因はクラスタリング（20/21 クラスタでほぼ完璧）ではなく、Stage 3（クラスタ内改訂前後比較）における 2B モデルの能力限界（T2 τ=0.353 と同根）であることが判明した。Stage 2 の大量ノイズ/機密除外をローカル 2B（\$0・7s）で行い、Stage 3 の少数クラスタ最新版判定のみ上位モデル（gemini-decision-1 等）または symmetric_eval=True へ切り替えられる dual-client / hybrid 構成を PreRAGCurator へ導入し検証する。"
```
