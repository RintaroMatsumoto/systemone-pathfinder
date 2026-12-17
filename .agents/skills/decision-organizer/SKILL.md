---
name: decision-organizer
description: >-
  Organize messy local folders, sort unstructured documents by body content (even without dates
  or clear filenames), and clean/deduplicate corporate files before building a RAG database,
  with safe Dry-run previews, A-vs-B preference wizards, and 1-command Undo via `sys1-sort`,
  `sys1-triage`, `sys1-curate`, or the unified MCP server (`sys1 mcp` / `sys1-find mcp`).
---

# Decision Organizer — やさしいファイル整理・本文ソート・RAG お掃除スキル

事前のタグ付けやデータベース構築（下ごしらえ）なしで、手元の散らかったファイルを **「本文の中身」** に基づいて安全に並び替え・仕訳・RAG DB 前処理するための親切 UX スキルです。

## 対応モダリティ・4 象限・他スキルとの境界

- **本スキルの対象**: テキスト系ファイル（`.md` / `.txt` / `.json` / `.csv` / ソースコード等）、および **v0.6.1 のネイティブ視覚整理**（マルチモーダル Decider 利用時の PNG/PDF の並び替え・Open-Set 仕訳・視覚改訂版クラスタリング／ノイズ・機密除外）。
- **画像・PDF・音声の扱い（無言スキップ禁止）**:
  - MCP ツール `sort_documents` / `triage_files` / `curate_for_rag` に `include_media="auto"` を渡すと、マルチモーダル Decider（`gemini-decision-2` 等）では PNG/PDF をネイティブ評価する（画像は**長辺 512 px 以上**のみ、512 px 未満は `skipped_low_resolution` として除外報告）。
  - **テキスト専用 Decider**（`strands-decider-e2b` 等）では `include_media="auto"` は自動的にテキスト専用フォールバックとなり、画像・PDF は読み込まず `skipped_media` / `skipped_media_note` を返す。この場合は対象外ファイルの存在を必ずユーザーへ明示し、ローカル OCR テキスト化・親 VLM での確認・マルチモーダル Decider への切替を案内する（無言スキップ禁止・テキスト専用モデルへ画像を直接送らない fail-closed）。
  - 既定の `include_media="false"` は従来どおりテキストのみ処理し、`skipped_media` を報告する。添付資料の承認審査が必要なら `decision-gatekeeper` を案内する。
- **最初に環境確認**: モデル能力やクエリ言語の最適化が必要なときは **`sys1_capabilities`** で確認する。
- **スキル境界**:
  - 初見フォルダの探索・Git 変化点特定 → `ragless-tree-search`
  - エージェントの長期記憶の棚卸し → `memory-hygiene`
  - 画像・PDF・音声つきの承認ゲート審査 → `decision-gatekeeper`

## ユーザー対応の 4 つの鉄則（親切 UX ガイド）

1. **専門用語をそのまま画面に出さない**
   - `HodgeRank`、`CurlRatio`、`Beta SPRT`、`Open-Set` のような内部アルゴリズム用語はユーザーへ出さず、`ux_summary` の **「✅ 自信あり」「⚠️ 少し迷ったファイル」「🆕 既存フォルダに該当なし」「📌 最新版（登録推奨）」** のような直感的な表現で伝えること。
2. **基準が曖昧なときは、ルールを書かせず 2 択で聞く**
   - 「いい感じに並べて」と言われたら `suggest_criterion_questions`（CLI: `--wizard`）を使い、手元ファイルの具体例 2 択を 2〜3 問だけ聞いて方針を確定させること。
3. **ファイル移動は必ず「Dry-run プレビュー → 承認 → 適用」＋「Undo 案内」**
   - `triage_files` は必ず最初 `apply=false` で実行し、プレビュー承認後は **`apply_triage_moves`（API 0 呼出）** で適用する。`mv` / `Move-Item` で直接動かさない（Undo ジャーナルが失われる）。完了後は必ず `undo_triage`（`sys1-find undo`）で戻せる旨を添える。
4. **向き・不向きを正直に案内する**
   - 小型ローカルモデル（`recommended_query_language == "en_or_bilingual"`）利用時は `criterion` / `policy` を英語または日英併記で渡す（表示は日本語）。
   - 明確な西暦日付が全件に入っている大量ソートや単純な拡張子仕訳は、通常スクリプトの方が速い旨を正直に伝える。

## 1. 統合 MCP サーバー（推奨）

`sys1 mcp --profiles all`（または `--profiles core` / 互換 `sys1-find mcp`）で以下が利用できます：

| ユーザーの要望 | 呼ぶ MCP ツール | 親切な案内ポイント |
| :--- | :--- | :--- |
| 「このメモ群、いい感じに並べて」 | 1. `suggest_criterion_questions`<br>2. `sort_documents` | 2〜3 問の Yes/No で方針確定 → `ux_summary` と `skipped_media_note` を提示 |
| 「散らかったフォルダを片付けて」 | 1. `triage_files(apply=false)`<br>2. 承認後 `apply_triage_moves` | プレビュー確認後に 0 コール適用、完了後は `undo_triage` で戻せる旨を案内 |
| 「さっきの整理、元に戻して」 | `undo_triage` | 直前の移動バッチを元のパスへ完全復元 |
| 「社内資料から RAG DB を作りたい」 | `curate_for_rag` | `keep_latest` のみ投入推奨、`skipped_media` があれば件数を明示 |
| 「画像・スライド資料も混ぜて整理・RAG 化したい」 | `sort_documents` / `triage_files` / `curate_for_rag` + `include_media="auto"` | `sys1_capabilities` で `is_multimodal` を確認。マルチモーダルなら視覚改訂版の最新版特定・ノイズ/機密除外まで実行、テキスト専用なら `skipped_media` を明示して OCR / 親 VLM へ誘導 |

## 2. CLI コマンド早見表

```bash
# 現在の能力・4 象限チェック
sys1 doctor --caller-modalities text,image,pdf

# ① 本文ソート（基準が曖昧なら --wizard）
sys1-sort --dir ./notes --wizard

# ② 安全なフォルダ仕訳（既定 Dry-run → 承認後 --apply → 復元 undo）
sys1-triage --inbox ./downloads --target ./workspace
sys1-triage --inbox ./downloads --target ./workspace --apply
sys1-find undo

# ③ RAG 構築前のお掃除（ハイブリッド Pre-RAG は DECIDER_STAGE3_PROVIDER で有効化）
sys1-curate --dir ./company_docs --recursive --out-manifest ./rag_manifest.json
```
