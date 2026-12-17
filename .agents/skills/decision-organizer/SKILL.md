---
name: decision-organizer
description: >-
  Organize messy local folders, sort unstructured documents by body content (even without dates
  or clear filenames), and clean/deduplicate corporate files before building a RAG database,
  with safe Dry-run previews, A-vs-B preference wizards, Paper 5 v1.1 calibrated visual triage
  thresholds, and 1-command Undo via `sys1-sort`, `sys1-triage`, `sys1-curate`, or `sys1 mcp`.
---

# Decision Organizer — やさしいファイル整理・本文ソート・RAG お掃除スキル（v0.8.0）

事前のタグ付けやデータベース構築（下ごしらえ）なしで、手元の散らかったファイルを **「本文の中身」** に基づいて安全に並び替え・仕訳・RAG DB 前処理するための親切 UX スキルです。

## 対応モダリティ・4 象限・他スキルとの境界

- **本スキルの対象**: テキスト系ファイル（`.md` / `.txt` / `.json` / `.csv` / ソースコード等）、および **v0.6.1+（現行 v0.8.0）のネイティブ視覚整理**（マルチモーダル Decider 利用時の PNG/PDF の並び替え・Open-Set 仕訳・視覚改訂版の最新版特定／ノイズ・機密除外）。
- **v0.8.0 視覚仕訳の自動校正閾値**: `triage_files` / `sys1-triage` で視覚ファイル（PNG/PDF）を読み込んだ場合、Paper 5 v1.1 の検証済み視覚閾値（`tau_accept=0.95 / tau_reject=0.05`）へ自動切替され、正常画像の過剰棄却を防ぎながら不要ファイル誤配置 0% を維持する（テキストのみ時は従来どおり `0.60 / 0.40`）。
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
  2. `ux_summary` と `skipped_media_note` を見せ、「この案で移動してよいですか？（移動後も 1 コマンドで元に戻せます）」と確認。
  3. 承認されたら **`apply_triage_moves(moves=preview.ready_to_apply_moves)`**（API 0 呼出・Undo ログ記録）で実行。`mv` / `Move-Item` は絶対に使わない。
  4. 「やっぱり戻して」と言われたら `undo_triage()` で完全原状回復。

### 例 3: RAG DB を作る前に旧版とゴミを掃除する（非破壊）
- **ユーザー**: 「`./company_docs` を RAG に入れたいけど、古い版と個人メモが混ざってる」
- **エージェント**:
  1. `curate_for_rag(directory="./company_docs", recursive=true, include_media="auto")` を実行（完全読み取り専用）。
  2. `ux_summary` で `keep_latest`（採用）・`archive_stale`（旧版）・`exclude_noise`（ゴミ/機密）件数を平易に提示。

## ユーザー対応の 4 つの鉄則（親切 UX ガイド）

1. **専門用語をそのまま画面に出さない**: `HodgeRank`、`CurlRatio`、`Beta SPRT`、`Open-Set` は隠して、`ux_summary` の直感的な表現で伝える。
2. **基準が曖昧なときは 2 択で聞く**: `suggest_criterion_questions`（CLI: `--wizard`）で 2〜3 問聞くだけにする。
3. **ファイル移動は必ず「Dry-run → 承認 → `apply_triage_moves`」＋「`undo_triage` 案内」**: `mv` / `Move-Item` で直接動かさない。
4. **向き・不向きを正直に案内する**: 小型ローカルモデル（`recommended_query_language == "en_or_bilingual"`）時は `criterion` / `policy` を英語または日英併記で渡す。全件に明確な西暦日付が入っている大量ソートは通常スクリプトの方が速い旨を伝える。

## 1. 統合 MCP サーバー（推奨）

`sys1 mcp --profiles all`（または `--profiles core` / 互換 `sys1-find mcp`）で利用できます：

| ユーザーの要望 | 呼ぶ MCP ツール | 親切な案内ポイント |
| :--- | :--- | :--- |
| 「このメモ群、いい感じに並べて」 | 1. `suggest_criterion_questions`<br>2. `sort_documents` | 2〜3 問の Yes/No で方針確定 → `ux_summary` と `skipped_media_note` を提示 |
| 「散らかったフォルダを片付けて」 | 1. `triage_files(apply=false)`<br>2. 承認後 `apply_triage_moves` | 視覚ファイルは `0.95/0.05` 自動適用。承認後は 0 コール適用＋`undo_triage` 案内 |
| 「さっきの整理、元に戻して」 | `undo_triage` | 直前の移動バッチを元のパスへ完全復元 |
| 「社内資料から RAG DB を作りたい」 | `curate_for_rag` | `ux_summary` と `keep_latest` のみ投入推奨（元ファイル非破壊） |

## 2. CLI コマンド早見表

```bash
# 現在の能力・4 象限チェック
sys1 doctor --caller-modalities text,image,pdf

# ① 本文ソート（基準が曖昧なら --wizard、視覚込みは --include-media auto）
sys1-sort --dir ./notes --wizard
sys1-sort --dir ./slides --criterion "導入概要から詳細手順へ" --include-media auto

# ② 安全なフォルダ仕訳（既定 Dry-run → 承認後 --apply → 復元 undo）
sys1-triage --inbox ./downloads --target ./workspace --include-media auto
sys1-triage --inbox ./downloads --target ./workspace --include-media auto --apply
sys1-find undo

# ③ RAG 構築前のお掃除（ハイブリッド Pre-RAG は DECIDER_STAGE3_PROVIDER で有効化）
sys1-curate --dir ./company_docs --recursive --include-media auto --out-manifest ./rag_manifest.json
```
