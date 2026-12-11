---
name: decision-organizer
description: >-
  Organize messy local folders, sort unstructured documents by body content (even without dates
  or clear filenames), and clean/deduplicate corporate files before building a RAG database,
  with safe Dry-run previews, A-vs-B preference wizards, and 1-command Undo via `sys1-sort`,
  `sys1-triage`, `sys1-curate`, or the built-in MCP server (`sys1-find mcp`).
---

# Decision Organizer — やさしいファイル整理・本文ソート・RAG お掃除スキル

事前のタグ付けやデータベース構築（下ごしらえ）なしで、手元の散らかったファイルを **「本文の中身」** に基づいて安全に並び替え・仕訳・RAG DB 前処理するための親切 UX スキルです。

---

## ローカル小型モデル利用時のクエリ最適化

- ローカル小型デシジョナ（`strands-decider-e2b` 等）は英語の技術文に対する較正が強く、日本語の自然文だけでは判定が揺れやすい。
- `sort_documents` の `criterion`、`triage_files` の `criterion`、`curate_for_rag` の `policy` は **英語または日英併記**で渡す（例: 「初版から最新改訂版 chronological old draft to latest revision」）。ユーザーへの表示は日本語で行う。
- 仕訳適用時は **`apply_triage_moves`（または `triage_files(apply=true)`）のみを使い、`Move-Item` / `mv` で直接移動しない**（Undo ジャーナルが失われるため）。

## ユーザー対応の 4 つの鉄則（親切 UX ガイド）

エージェントがこのスキルを使うときは、以下を徹底してください：

1. **専門用語をそのまま画面に出さない**
   - `HodgeRank`、`CurlRatio`、`Beta SPRT`、`Open-Set` のような内部アルゴリズム用語はユーザーへ出さず、**「✅ 自信あり」「⚠️ 少し迷ったファイル」「🆕 既存フォルダに該当なし」「📌 最新版（登録推奨）」** のような直感的な表現で伝えること。
2. **基準が曖昧なときは、ルールを書かせず 2 択で聞く**
   - ユーザーが「いい感じに並べて」「見やすい順に」と言った場合は、細かい条件を書かせる代わりに `suggest_criterion_questions`（CLI なら `--wizard`）を使い、**手元ファイルの具体例 2 択を 2〜3 問だけ聞いて方針を確定**させること。
3. **ファイル移動は必ず「プレビュー確認 → 承認 → 移動」＋「いつでも元に戻せる」**
   - `triage_files`（CLI: `sys1-triage`）は必ず **最初は `apply=false`（Dry-run プレビュー）** で実行し、移動前後の見やすい一覧をユーザーへ提示する。
   - ユーザーから承認をもらってから `apply=true`（`--apply`）を実行し、完了後は必ず **「万が一やり直したくなったら `undo_triage`（`sys1-find undo`）で元に戻せます」** と案内する。
4. **向き・不向きを正直に案内する**
   - **得意なこと**: ① 日付がないメモ・議事録の前後関係ソート、② ゴミ・個人メモ・機密ファイルを絶対に既存フォルダへ混ぜない安全な仕訳、③ RAG DB 構築前の旧版・重複・ノイズお掃除。
   - **別手段の方が速いこと**: ファイル名や本文に明確な西暦日付が入っているだけの大量ソート、単純な拡張子仕訳。

---

## 1. やりたいこと別コマンド早見表（CLI）

```bash
# ① 本文の中身で並び替え（基準が曖昧なら --wizard で 2 択質問から自動特定）
sys1-sort --dir ./notes --wizard
sys1-sort --dir ./notes --criterion "前提知識・初版から、応用・最新改訂版の順"

# ② 既存フォルダへの自動仕訳（デフォルトは動かさない安全なプレビュー）
sys1-triage --inbox ./downloads --target ./workspace

# ②-b プレビュー確認後に実際に移動（迷ったファイルや該当なしは自動スキップ＋復元ログ記録）
sys1-triage --inbox ./downloads --target ./workspace --apply

# ②-c やっぱり元に戻したいとき（ワンコマンドで完全復元）
sys1-find undo

# ③ RAG DB を作る前のお掃除（最新版厳選・旧版アーカイブ・ノイズ/機密除外、非破壊）
sys1-curate --dir ./company_docs --recursive --out-manifest ./rag_manifest.json
```

### ハイブリッド Pre-RAG（ローカル Stage 2 ＋ 上位モデル Stage 3）

機密文書を外部へ出さずに最新版判定の精度を上げたいときは、**Stage 2（ノイズ・機密除外）をローカルの小型モデル、Stage 3（改訂クラスタ内の最新版判定）だけ上位モデル**に任せられる。

- 有効化: `.env` に `DECIDER_STAGE3_PROVIDER=gemini`（または `systemone` / `mock`）を設定
  - 任意: `DECIDER_STAGE3_ESCALATION=always|uncertain_only`、`DECIDER_STAGE3_SYMMETRIC=true`
- CLI: `sys1-curate --dir ./company_docs --stage3-provider gemini --stage3-escalation uncertain_only`
- MCP: `curate_for_rag` は `.env` を自動検出する（`stage3_escalation_mode` / `stage3_symmetric` で上書き可）
- 使い分け: 機密が混ざる共有フォルダ → ハイブリッド。完全オフラインが要件 → ローカルのみ。

---

## 2. MCP ツールとしての使い方（推奨フロー）

`sys1-find mcp` を MCP サーバーとして登録すると、以下の親切ツールが使えます：

| ユーザーの要望 | 呼ぶ MCP ツール | 親切な案内ポイント |
| :--- | :--- | :--- |
| 「このメモ群、いい感じに並べて」 | 1. `suggest_criterion_questions`<br>2. `sort_documents` | 2〜3 問の Yes/No で方針を確定してから並べ替え、`needs_user_clarification` のペアだけ確認を促す |
| 「散らかったフォルダを片付けて」 | 1. `triage_files(apply=false)`<br>2. 承認後 `triage_files(apply=true)` | 必ず `ux_summary` のプレビューを見せて承認を取り、適用後は `undo_triage` で戻せる旨を添える |
| 「さっきの整理、元に戻して」 | `undo_triage` | 直前の移動バッチをすべて元のパスへ復元して件数を報告 |
| 「社内資料から RAG DB を作りたい」 | `curate_for_rag` | `keep_latest`（最新版）だけを Vector DB 投入対象として提案し、旧版・ゴミの削減率を報告 |
| 「未整理フォルダから資料を探して」 | `search_tree` / `bisect_history` | 検索専用ガイドは `ragless-tree-search` スキルを参照 |
