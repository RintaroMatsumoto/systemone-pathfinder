---
name: memory-hygiene
description: >-
  Keep long-running agent memory clean and trustworthy: deduplicate, drop junk and confidential
  records locally, resolve which revision of a fact is current, and review/apply/undo an auditable
  manifest via `sys1-memory` or the unified MCP server (`sys1 mcp` / `sys1-memory mcp`).
---

# Memory Hygiene — エージェント記憶の睡眠型キュレーションスキル

エージェントがセッションをまたいで記憶を溜めると、同じ事実の旧版・矛盾・ゴミで膨らみ、回答精度が急落します（MemoryAgentBench 追記型 QA 26.0% → 整理後 100.0%）。このスキルは記憶を**非破壊**で点検し、監査可能なマニフェスト（keep / archive / exclude）にまとめて、必要なら適用・巻き戻しするためのものです。

## 対応モダリティ・他スキルとの境界

- **本スキルの対象**: テキストベースのエージェント記憶ストア（事実・好み・決定事項・会話メモ）。
- **機密保護の前提**: 機密レコードの外部送信ゼロを保つには、**ローカル閉域の判定モデル**（`sys1_capabilities` で `decider.local_only == true`）を使用する。
- **スキル境界**:
  - 社内文書フォルダの RAG 投入前お掃除 → `decision-organizer`（`curate_for_rag`）
  - 添付画像・PDF を含む稟議・設計変更の承認ゲート＆赤入れ学習 → `decision-gatekeeper`（`gate_teach` / `sys1-gate sleep`）
  - 未索引ディレクトリの探索 → `ragless-tree-search`

## 最重要の使い分け：`temporal_mode`（Paper 3 失敗境界）

本文だけから新旧を推測させると上位クラウドモデルでも誤判定するため、データの性質に応じて `temporal_mode` を明示的に切り替えてください：

| 記憶データの性質 | 推奨 `temporal_mode` | 理由 |
| :--- | :--- | :--- |
| **日時・到着順が信頼できる追記ログ**（通常のチャット履歴・事実ストリーム） | `metadata_only`（最速・Stage 3 API 0 回）または `prompt` | LongMemEval で 0.706 → 0.882 へ改善し Stage 3 誤判定 0 件 |
| **日時・順序が壊れた移行アーカイブ**（本文に「第1版〜第3版」等がある逆順データ） | `content_only`（＋両方向評価） | 小型 2B は到着順ヘッダがあると本文の版番号よりヘッダに引きずられるため |

## 安全ルール（親切 UX）

- **まずプレビュー**: `curate_memory` は `store_dir` を省略すれば読み取り専用。結果の `ux_summary` とアクション件数を人間向けの平易な言葉で提示し、承認後のみ `store_dir` を指定して適用する。
- **戻せる**: 適用後は `undo_memory` で巻き戻せる（物理削除は復元不可）。
- **手動削除しない**: `rm` / `del` で消さず、必ずマニフェスト経由で処理する。

## 1. 統合 MCP サーバー（推奨）

`sys1 mcp --profiles all`（または `--profiles memory` / 互換 `sys1-memory mcp`）で利用できます：

| やりたいこと | ツール | ポイント |
| :--- | :--- | :--- |
| 記憶を点検・整理する | `curate_memory` | `store_dir` 省略時はプレビューのみ。`temporal_mode` を上記表に従い指定 |
| マニフェストを確認する | `memory_manifest` | アクション別件数・revision を集計（読み取り専用） |
| 適用を戻す | `undo_memory` | `store_dir` の直近適用を巻き戻す |

## 2. CLI

```powershell
# 追記ログの非破壊点検（既定 prompt、日時信頼可なら metadata_only 推奨）
sys1-memory curate --dir ./memory --temporal-mode metadata_only --out-manifest ./manifest.json
sys1-memory manifest --path ./manifest.json

# 承認後にストアへ適用・やり直し
sys1-memory curate --dir ./memory --store ./memory_store --temporal-mode metadata_only --json
sys1-memory undo --store ./memory_store
```
