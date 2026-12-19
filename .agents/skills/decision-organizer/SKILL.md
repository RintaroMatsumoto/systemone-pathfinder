---
name: decision-organizer
description: >-
  Organize messy local folders, sort unstructured documents by body content (even without dates
  or clear filenames), and clean/deduplicate corporate files before building a RAG database,
  with safe Dry-run previews, plan-bound single-use triage tokens (anti-substitution / anti-replay /
  TOCTOU checks), A-vs-B preference wizards, Paper 5 v1.1 calibrated visual triage
  thresholds, and 1-command Undo via `sys1-sort`, `sys1-triage`, `sys1-curate`, or `sys1 mcp`.
---

# Decision Organizer — やさしいファイル整理・本文ソート・RAG お掃除スキル（v0.10.0）

事前のタグ付けやデータベース構築（下ごしらえ）なしで、手元の散らかったファイルを **「本文の中身」** に基づいて安全に並び替え・仕訳・RAG DB 前処理するための親切 UX スキルです。

## 対応モダリティ・4 象限・他スキルとの境界

- **本スキルの対象**: テキスト系ファイル（`.md` / `.txt` / `.json` / `.csv` / ソースコード等）、および **v0.6.1+（現行 v0.10.0）のネイティブ視覚整理**（マルチモーダル Decider 利用時の PNG/PDF の並び替え・Open-Set 仕訳・視覚改訂版の最新版特定／ノイズ・機密除外）。
- **視覚仕訳の自動校正閾値（Paper 5 v1.1）**: `triage_files` / `sys1-triage` で視覚ファイル（PNG/PDF）を読み込んだ場合、検証済み視覚閾値（`tau_accept=0.95 / tau_reject=0.05`）へ自動切替され、正常画像の過剰棄却を防ぎながら不要ファイル誤配置 0% を維持する（テキストのみ時は従来どおり `0.60 / 0.40`）。
- **v0.8.1 Plan-Bound 単回トークン契約**: MCP `triage_files(apply=false)` は `plan_token` / `plan_hash` / `plan_expires_at_utc` / `ready_to_apply_moves` / `ambiguous_candidate_moves` を返す。ユーザー承認後は `apply_triage_moves(moves, plan_token=...)` へ渡す（`ready_to_apply_moves` の**部分集合**可、曖昧候補は `ambiguous_candidate_moves` に提示したフォルダ範囲のみ）。トークンは既定 900 秒で失効する単回使用で、未提示の移動先・`reject_open_set` 混入・内容改変/symlink 差し替え（TOCTOU）・移動先消失を 1 ファイルも動かさず拒否する。
  - `triage_files(apply=true)` の MCP 一括適用は既定で `UNPREVIEWED_APPLY_DISABLED` を返して拒否する。自動化で必要な場合だけ環境変数 `SYS1_ALLOW_UNPREVIEWED_APPLY=1` を明示設定する。
  - CLI `sys1-triage --apply` は人間の明示コマンドとして、内部で同じ指紋・トークン・`plan_hash` 付き Undo ジャーナル経路を通る。
- **保証境界（過大主張しない）**: MCP トークン契約が保証するのは **Plan Integrity / 移動先・候補外への差し替え防止 / Open-Set 除外混入防止 / リプレイ防止 / プレビュー〜適用直前のファイル TOCTOU 検知 / モデル 0 回適用＋1 コマンド Undo**。トークンは**人間承認の暗号学的証明ではない**（ホスト側 MCP Elicitation / 承認 UI が必要）し、`mv` / `Move-Item` 等のシェル迂回の物理的阻止は **OS 権限分離またはワークスペースのスナップショット**の責務である。
- **ハーネス側 `mv` / `Move-Item` deny ルール（v0.10.0 追記・第 1 防衛線）**: エージェントが非敵対的な近道としてシェル移動し Undo ジャーナルを迂回する事故を減らすため、Claude Code の `.claude/settings.json` では `permissions.deny` に `Bash(mv:*)`, `Bash(mv *)`, `Bash(Move-Item:*)`, `Bash(Move-Item *)` 等を、OpenCode の `opencode.json` では `permission.bash` に `mv` / `mv *` / `Move-Item` / `Move-Item *` の `"deny"` を設定する例がある（キー名・構文は各ハーネスの現行バージョンの公式ドキュメントで確認する）。
  - **誠実な限界**: これは非敵対的ショートカット抑止の第 1 防衛線であり、セキュリティ境界ではない。シェルエイリアス・関数・ラッパー、フルパス実行、`cmd /c move`、`python -c "import shutil; ..."` やスクリプト実行、`git mv`、シンボリックリンク、ハーネス設定の改変、別シェル・別ハーネスからの実行までは止められない。敵対的・プロンプトインジェクションを含む物理的防御とツール非依存の原状回復には、OS 権限分離（対象をシェルから read-only にし書込みを MCP サーバーのみへ）またはワークスペース事前スナップショット / CoW Undo（Phase C: Tier 2/3）が必要である。deny ルールがあれば「何でも安全」と説明しない。
- **画像・PDF・音声の扱い（無言スキップ禁止）**:
  - MCP `sort_documents` / `triage_files` / `curate_for_rag`（CLI は `--include-media auto`）を使うと、マルチモーダル Decider（`gemini-decision-2` 等）では PNG/PDF をネイティブ評価する（画像は **長辺 512 px 以上** のみ、512 px 未満は `skipped_low_resolution` として除外報告）。
  - `gpt-6-luna-decision` は 1,024 px 以上の単一 PNG・テキストのみ対応（PDF 非対応: HTTP 400）。PDF を含む視覚整理は `gemini-decision-2` を使用すること。
  - **テキスト専用 Decider**（`strands-decider-e2b` 等）では `include_media="auto"` は自動的にテキスト専用フォールバックとなり、画像・PDF は読み込まず `skipped_media` / `skipped_media_note` を返す。対象外ファイルの存在を必ずユーザーへ明示し、ローカル OCR・親 VLM・マルチモーダル Decider への切替を案内する（無言スキップ禁止・テキスト専用モデルへ画像を直接送らない fail-closed）。
  - 既定の `include_media="false"` はテキストのみ処理し、`skipped_media` を報告する。
- **最初に環境確認**: モデル能力やクエリ言語の最適化が必要なときは **`sys1_capabilities`** で確認する。
- **スキル境界**:
  - 初見フォルダの探索・Git 変化点特定 → `ragless-tree-search`
  - エージェントの長期記憶の棚卸し・DAG パージ → `memory-hygiene`
  - 画像・PDF・音声つきの承認ゲート審査 → `decision-gatekeeper`

## 具体的な会話例（そのまま使える手順）

### 例 1: 曖昧な「いい感じに並べて」要望（2 択ウィザード）
- **ユーザー**: 「`./notes` のメモ、ファイル名がバラバラだからいい感じに並べて」
- **エージェント**:
  1. 基準が曖昧なので `suggest_criterion_questions(directory="./notes", answers=[])` を呼ぶ。
  2. 返ってきた `next_question`（例:「『会議メモA』より『企画書B』を先に置きますか？」）を 1 問だけユーザーに聞く。
  3. 回答を `answers=[{"pair_id": "...", "answer_yes": true}]` として再呼び出し（最大 2〜3 問で `status="identified"`）。
  4. 特定された `criterion_description` で `sort_documents(directory="./notes", criterion=...)` を呼び、`ux_summary` を提示。

### 例 2: 散らかったダウンロードフォルダを安全に仕分ける（Dry-run → 0 コール適用 → Undo）
- **ユーザー**: 「`./downloads` のファイルを `./workspace` の既存フォルダに仕分けて。スクショも入ってる」
- **エージェント**:
  1. 必ず最初は非破壊プレビュー: `triage_files(inbox_dir="./downloads", target_root="./workspace", apply=false, include_media="auto")`。
  2. `ux_summary` / `ready_to_apply_moves`（必要なら `ambiguous_candidate_moves`）を見せ、「この案で移動してよいですか？（移動後も 1 コマンドで元に戻せます）」と確認。`plan_token` はこのプレビューに紐づく単回トークンで、画面には `plan_hash` を添えてよいがトークンそのものはログへ出さない。
  3. 承認された移動だけを **`apply_triage_moves(moves=<承認した moves の部分集合>, plan_token=preview.plan_token)`**（API 0 呼出・`plan_hash` 付き Undo ログ記録）で実行。`mv` / `Move-Item` は絶対に使わない。曖昧候補をユーザーが選んだ場合は `ambiguous_candidate_moves` に提示された `{src, dst_dir}` だけを渡す。
  4. 「やっぱり戻して」と言われたら `undo_triage()` で完全原状回復。トークンは単回使用のため、別の移動を追加する場合は再プレビューして新しい `plan_token` を得る。
  5. `PLAN_MISMATCH` / `TOCTOU_MODIFIED` / `DESTINATION_INVALID` / `TOKEN_EXPIRED` / `TOKEN_REUSED` が返ったら 1 ファイルも動いていないので、原因を伝えて再プレビューする。

### 例 3: RAG DB を作る前に旧版とゴミを掃除する（非破壊）
- **ユーザー**: 「`./company_docs` を RAG に入れたいけど、古い版と個人メモが混ざってる」
- **エージェント**:
  1. `curate_for_rag(directory="./company_docs", recursive=true, include_media="auto")` を実行（完全読み取り専用）。
  2. `ux_summary` で `keep_latest`（採用）・`archive_stale`（旧版）・`exclude_noise`（ゴミ/機密）件数を平易に提示。

## ユーザー対応の 4 つの鉄則（親切 UX ガイド）

1. **専門用語をそのまま画面に出さない**: `HodgeRank`、`CurlRatio`、`Beta SPRT`、`Open-Set` は隠して、`ux_summary` の直感的な表現で伝える。
2. **基準が曖昧なときは 2 択で聞く**: `suggest_criterion_questions`（CLI: `--wizard`）で 2〜3 問聞くだけにする。
3. **ファイル移動は必ず「Dry-run → 承認 → `apply_triage_moves(plan_token=...)`」＋「`undo_triage` 案内」**: `mv` / `Move-Item` で直接動かさない。MCP `triage_files(apply=true)` は既定拒否（`UNPREVIEWED_APPLY_DISABLED`）なので使わない。
4. **向き・不向きを正直に案内する**: 小型ローカルモデル（`recommended_query_language == "en_or_bilingual"`）時は `criterion` / `policy` を英語または日英併記で渡す。全件に明確な西暦日付が入っている大量ソートは通常スクリプトの方が速い旨を伝える。
5. **保証境界を正直に伝える**: トークン契約は計画の完全性・差し替え防止・リプレイ防止・ファイル TOCTOU 検知・Undo を守るが、人間承認の証明はホスト側の確認 UI、シェル迂回の阻止は OS 権限分離 / スナップショットが担う。トークンがあれば何でも安全、と説明しない。

## 1. 統合 MCP サーバー（推奨）

`sys1 mcp --profiles all`（または `--profiles core` / 互換 `sys1-find mcp`）で利用できます：

| ユーザーの要望 | 呼ぶ MCP ツール | 親切な案内ポイント |
| :--- | :--- | :--- |
| 「このメモ群、いい感じに並べて」 | 1. `suggest_criterion_questions`<br>2. `sort_documents` | 2〜3 問の Yes/No で方針確定 → `ux_summary` と `skipped_media_note` を提示 |
| 「散らかったフォルダを片付けて」 | 1. `triage_files(apply=false)`<br>2. 承認後 `apply_triage_moves(moves, plan_token=...)` | 視覚ファイルは `0.95/0.05` 自動適用。プレビューは `plan_token` / `plan_hash` を発行し、承認後は部分集合適用＋0 コール・TOCTOU 検証＋`undo_triage` 案内 |
| 「さっきの整理、元に戻して」 | `undo_triage` | 直前の移動バッチを元のパスへ完全復元 |
| 「社内資料から RAG DB を作りたい」 | `curate_for_rag` | `ux_summary` と `keep_latest` のみ投入推奨（元ファイル非破壊） |

## 2. CLI コマンド早見表（`sys1 sort/triage/curate/undo`・`sys1-*` 両対応）

```bash
# 現在の能力・4 象限・安全契約チェック
sys1 doctor --caller-modalities text,image,pdf

# ① 本文ソート（基準が曖昧なら --wizard、視覚込みは --include-media auto）
sys1 sort --dir ./notes --wizard
sys1 sort --dir ./slides --criterion "導入概要から詳細手順へ" --include-media auto

# ② 安全なフォルダ仕訳（既定 Dry-run → 承認後 --apply → 復元 undo）
#    CLI --apply も内部で指紋・単回トークン・plan_hash 付き Undo ジャーナル経路を通ります
sys1 triage --inbox ./downloads --target ./workspace --include-media auto
sys1 triage --inbox ./downloads --target ./workspace --include-media auto --apply
sys1 undo

# ③ RAG 構築前のお掃除（ハイブリッド Pre-RAG は DECIDER_STAGE3_PROVIDER で有効化）
sys1 curate --dir ./company_docs --recursive --include-media auto --out-manifest ./rag_manifest.json
```
