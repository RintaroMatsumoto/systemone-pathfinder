---
name: ragless-tree-search
description: >-
  Search unindexed local directories, documentation trees, or ordered release/git histories
  without building a Vector DB or RAG index, using local or cloud System 1 decision models
  via `sys1-find` CLI or the unified MCP server (`sys1 mcp` / `sys1-find mcp`).
---

# RAG-less Tree Search & Bisect (`sys1-find`)

インデックスや Vector DB を事前構築せず、ローカル／クラウドのネイティブ System 1 デシジョンモデル（`Strands Decider v2` / `Laya` / `Jev` / `gemini-decision-1` / `gemini-decision-2` / `gpt-6-luna-decision`）と統一尺度 $-\log(p)$ 経路探索・Burnashev-Zigangirov 二分探索・Beta SPRT を利用するためのスキル。

## 対応モダリティと他スキルとの境界

- **本スキルの対象**: テキスト／Markdown／ソースコードの未索引ディレクトリ探索、および Git 履歴・CHANGELOG の変化点特定。
- **最初に環境確認**: 現在のモデル能力や 4 象限（テキスト専用 vs マルチモーダル）が不明な場合は、先に **`sys1_capabilities`**（または `health_check`）を呼び出す。
- **スキル境界**:
  - フォルダの並び替え・自動仕訳・RAG 構築前のお掃除 → `decision-organizer`
  - エージェントの長期記憶の整理・重複/旧版アーカイブ → `memory-hygiene`
  - 画像・PDF・音声を含む稟議・申請の承認ゲート審査 → `decision-gatekeeper`
- **既存ツールとの使い分け**: 既に Vector + FTS5 RAG がある対象や、完全一致の文字列が分かっている `grep` / `glob` は既存ツールを優先する。

## ローカル小型モデル利用時のクエリ最適化

- `sys1_capabilities` の `decider.recommended_query_language == "en_or_bilingual"`（`strands-decider-e2b` 等の小型ローカルモデル）のときは、日本語単体だと `search_tree` が 0 件になりやすい。
- 親エージェント側で **英語または日英併記クエリ** へ変換してから渡す（例: `探索の打ち切り early stopping SPRT`）。ユーザーへの最終回答は日本語で行う。
- `search_tree` が 0 件のときは、日英併記での再検索を提案する。

## 1. 統合 MCP サーバーとしての組み込み（推奨・1 登録で全機能利用可能）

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

> ツール数を絞りたい場合は `--profiles core` を指定する。後方互換の個別サーバー `sys1-find mcp` も引き続き利用可能。

## 2. CLI からの利用（外部依存ゼロ）

```bash
# 現在のモデル能力・4 象限・疎通を一括診断
sys1 doctor --caller-modalities text,image,pdf --check-health

# 階層ディレクトリ・ドキュメント木の RAG レス探索（JSON 出力可）
sys1-find tree --root . --query "Where is Beta-density SPRT implemented?" --json

# 自然言語版 git bisect（境界探索時は --mode transition を指定）
sys1-find bisect --git-log --repo . --max-commits 50 --mode transition --query "Added Beta-density SPRT" --json

# Markdown 時系列ログ・CHANGELOG の二分探索
sys1-find bisect --file CHANGELOG.md --query "When did latency drop below 200ms?" --json
```
