---
name: ragless-tree-search
description: >-
  Search unindexed local directories, documentation trees, or ordered release/git histories
  without building a Vector DB or RAG index, using local or cloud System 1 decision models
  via `sys1-find` CLI or the built-in MCP stdio server (`sys1-find mcp`).
---

# RAG-less Tree Search & Bisect (`sys1-find`)

インデックスや Vector DB を事前構築せず、ローカル／クラウドのネイティブ System 1 デシジョンモデル（`Strands Decider v2` / `Laya` / `Jev` / Google `gemini-decision-1`）と統一尺度 $-\log(p)$ 経路探索・Burnashev-Zigangirov 二分探索・Beta SPRT を利用するためのスキル。

## 使い分け（既存 RAG との競合防止）

- 実行時には必ず `.env` 等で設定したローカル／クラウドのデシジョンモデルを呼び出します（`--provider mock` はテスト用ダミー）。
- **すでに Vector + FTS5 RAG がある対象（索引済み文書・会話ログ）や単純な `grep` で見つかるものは既存ツールを優先** し、本ツールは **(1) RAG 未構築の初見フォルダ探索（`tree`）** と **(2) Git 履歴／CHANGELOG の変化点特定（`bisect`）** に限定して使い分けてください。

## ローカル小型モデル利用時のクエリ最適化

- ローカル小型デシジョナ（`strands-decider-e2b` 等）は英語の技術文に対する確率較正が強く、**日本語の自然文クエリ単体では `search_tree` が0件を返しやすい**。
- 親エージェント側で、ユーザーの日本語を **英語の技術用語を併記したクエリ**へ変換してから渡す（例: 「探索の打ち切り early stopping SPRT」）。ユーザーへの最終報告は日本語で行う。
- `search_tree` が0件のときは、英語キーワードまたは日英併記での再検索をユーザーへ提案する。

## セットアップ（外部依存ゼロ）

```bash
pip install -e .
```

プロバイダ切り替えは `.env` または `--provider` で行う（`systemone` / `gemini` / `mock`）。

## 1. CLI からの利用（`sys1-find`）

```bash
# 階層ディレクトリ・ドキュメント木の RAG レス探索（JSON 出力可）
sys1-find tree --root . --query "Where is Beta-density SPRT implemented?" --json

# 自然言語版 git bisect（コミット履歴から変化点を O(log N) 特定; 境界探索時は --mode transition を指定）
sys1-find bisect --git-log --repo . --max-commits 50 --mode transition --query "Added Beta-density SPRT" --json

# Markdown 時系列ログ・CHANGELOG の二分探索
sys1-find bisect --file CHANGELOG.md --query "When did latency drop below 200ms?" --json

# プロバイダ接続チェック
sys1-find health --json
```

## 2. MCP サーバーとしての組み込み（推奨）

Claude Code / Cursor / OpenCode / Antigravity 等の MCP 設定へ以下を追加するだけで、検索（`search_tree`, `bisect_history`, `health_check`）に加えて、v0.3.0 のソート・仕訳・Pre-RAG お掃除ツール（`sort_documents`, `triage_files`, `undo_triage`, `curate_for_rag`, `suggest_criterion_questions`）もすべてネイティブに利用できます（整理・ソート・RAG 前処理の親切運用ガイドは `decision-organizer` スキルを参照してください）：

```json
{
  "mcpServers": {
    "systemone-pathfinder": {
      "command": "sys1-find",
      "args": ["mcp"],
      "env": {
        "DECIDER_PROVIDER": "systemone",
        "DECIDER_ENDPOINT": "http://127.0.0.1:8001",
        "DECIDER_MODEL": "strands-decider-e2b"
      }
    }
  }
}
```
