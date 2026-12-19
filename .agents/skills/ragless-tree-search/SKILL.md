---
name: ragless-tree-search
description: >-
  Search unindexed local directories, documentation trees, native visual PNG/PDF leaves, or
  ordered release/git histories without building a Vector DB or RAG index, using local or cloud
  System 1 decision models via `sys1-find` CLI or the unified MCP server (`sys1 mcp` / `sys1-find mcp`).
---

# RAG-less Tree Search & Bisect（`sys1 find` / `sys1-find`・v0.10.0）

インデックスや Vector DB を事前構築せず、ローカル／クラウドのネイティブ System 1 デシジョンモデル（`Strands Decider v2` / `Laya` / `Jev` / `gemini-decision-1` / `gemini-decision-2` / `gpt-6-luna-decision`）と統一尺度 `-log(p)` 経路探索・Burnashev-Zigangirov 二分探索・Beta SPRT を利用するためのスキルです。

## 対応モダリティと他スキルとの境界

- **本スキルの対象**: テキスト／Markdown／ソースコードの未索引ディレクトリ探索、Git 履歴・CHANGELOG の変化点特定、および **v0.6.1+（現行 v0.10.0）のネイティブ視覚探索**（マルチモーダル Decider 利用時の PNG/PDF 図表・UI スクショ・スキャン文書の Modality-First 探索）。
- **最初に環境確認**: 現在のモデル能力や 4 象限（テキスト専用 vs マルチモーダル）が不明な場合は、先に **`sys1_capabilities`**（または `sys1 doctor`）を呼び出す。ライブ疎通確認が必要なときだけ `health_check`（または `sys1_capabilities(check_health=true)`）を使う。
- **スキル境界**:
  - フォルダの並び替え・自動仕訳・RAG 構築前のお掃除 → `decision-organizer`
  - エージェントの長期記憶の整理・重複/旧版アーカイブ・DAG パージ → `memory-hygiene`
  - 画像・PDF・音声を含む稟議・申請の承認ゲート審査 → `decision-gatekeeper`
- **既存ツールとの使い分け**: 既に Vector + FTS5 RAG がある対象や、完全一致の文字列が分かっている `grep` / `glob` は既存ツールを優先する。

## ネイティブ視覚探索（v0.6.1+ / v0.8.0 改善）とテキスト専用時の境界

- **ネイティブ視覚（`gemini-decision-2` / `gpt-6-luna-decision` 等のマルチモーダル Decider）**:
  - MCP `search_tree` / CLI `sys1-find tree` に `include_media="auto"`（CLI: `--include-media auto`）を渡すと、フォルダ名・ファイル名・テキスト層をテキスト判定で枝刈りし、視覚葉ノード（PNG/PDF）のみ画像/PDF 添付で十分性判定する（Modality-First 2 段階探索）。
  - **v0.8.0 視覚 SPRT 保護**: 視覚探索で `use_sprt=true`（CLI: `--sprt`）を使う場合、`sprt_leaf_only=true`（最小観測数 4）が自動で有効になり、視覚 R@1 崩壊を防ぎつつ負例 API 呼出を半減する。
  - 画像は **長辺 512 px 以上** のみ送信する（512 px 未満は `skipped_low_resolution` へ記録して除外）。複数頁資料は PNG 分割より **PDF 直入力** を優先する。
  - **`gpt-6-luna-decision` の制約（Paper 5 v1.1 実測）**: 1,024 px 以上の単一 PNG とテキストのみ対応（PDF 非対応: HTTP 400）。PDF を含む視覚探索は `gemini-decision-2` を使用する。
  - `include_media="true"` は強制読込、`include_media="false"`（既定・後方互換）はテキストのみ探索して `skipped_media` を報告する。
- **テキスト専用 Decider（`strands-decider-e2b` / `laya` / `gemini-decision-1` 等）時の境界**:
  - `include_media="auto"` は画像・PDF を読み込まず、テキストのみ探索して `skipped_media` を返す。ネイティブ視覚は利用できない。
  - 画像・PDF を探索したい場合は、① マルチモーダル Decider へ切替、② ローカル OCR（RapidOCR / Tesseract）でテキスト化してから探索、③ 親エージェントが VLM として確認、のいずれかを選ぶ（テキスト専用モデルへ画像を直接送らない fail-closed）。
  - `sys1 doctor` の `Native Vision` / `Visual Tools` 表示で `native_visual` か `text_only_fallback` かを必ず確認できる。

## 具体的な会話例（迷わない使い方）

### 例 1: 初見のリポジトリや資料フォルダから該当ファイルを探す
- **ユーザー**: 「このプロジェクトのどこにリトライ制御とエラー処理が書いてある？あと構成図の PNG も含めて探して」
- **エージェント**:
  1. `sys1_capabilities(caller_modalities=["text","image","pdf"])` を呼んで `decider.is_multimodal` と `recommended_query_language` を確認。
  2. `search_tree(root=".", query="リトライ制御 エラー処理 retry backoff error handling architecture diagram", top_k=3, include_media="auto")` を実行。
  3. 結果の `ux_summary` と `targets` を日本語で提示（`skipped_low_resolution` があれば解像度不足ファイルの存在も伝える）。

### 例 2: Git 履歴や CHANGELOG から「いつから変わったか」を特定する
- **ユーザー**: 「直近 50 コミットの中で、タイムアウト値が変更された最初のコミットを見つけて」
- **エージェント**:
  1. 変化点の初回特定なので `mode="transition"` を選び、`bisect_history(git_repo=".", max_commits=50, mode="transition", query="timeout configuration changed")` を実行（ノイズが多いログでは `reprobe_votes=3, symmetric_confirm=true` を併用可能）。
  2. 結果の `ux_summary`・`best_label`・`confidence` を提示。

## ローカル小型モデル利用時のクエリ最適化

- `sys1_capabilities` の `decider.recommended_query_language == "en_or_bilingual"`（`strands-decider-e2b` 等）のときは、日本語単体だと `search_tree` が 0 件になりやすい。
- 親エージェント側で **英語または日英併記クエリ** へ変換して渡す（例: `探索の打ち切り early stopping SPRT`）。ユーザーへの最終回答は日本語で行う。

## 1. 統合 MCP サーバー（推奨・1 登録で全 21 ツール利用可能）

```json
{
  "mcpServers": {
    "systemone": {
      "command": "sys1",
      "args": ["mcp", "--profiles", "all", "--caller-modalities", "text,image,pdf"],
      "env": {
        "DECIDER_PROVIDER": "systemone",
        "DECIDER_ENDPOINT": "http://127.0.0.1:8001",
        "DECIDER_MODEL": "strands-decider-e2b"
      }
    }
  }
}
```

> ツール数を絞りたい場合は `--profiles core` を指定する。後方互換の `sys1-find mcp` も利用可能。

## 2. CLI からの利用（外部依存ゼロ・`sys1 find` / `sys1-find` 両対応）

```bash
# 現在のモデル能力・4 象限・疎通を一括診断
sys1 doctor --caller-modalities text,image,pdf --check-health

# 階層ディレクトリ・ドキュメント木の RAG レス探索（視覚込み＋安全 SPRT）
sys1 find tree --root . --query "Where is Beta-density SPRT implemented?" --include-media auto --sprt --json

# 自然言語版 git bisect（境界探索時は --mode transition、ノイズ対策時は --reprobe-votes 3 --symmetric-confirm）
sys1-find bisect --git-log --repo . --max-commits 50 --mode transition --query "Added Beta-density SPRT" --json

# Markdown 時系列ログ・CHANGELOG の二分探索
sys1-find bisect --file CHANGELOG.md --query "When did latency drop below 200ms?" --json
```
