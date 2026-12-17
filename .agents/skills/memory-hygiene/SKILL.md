---
name: memory-hygiene
description: >-
  Keep long-running agent memory clean and trustworthy: deduplicate, drop junk and confidential
  records locally, resolve which revision of a fact is current, curate multimodal screenshot/PDF
  memory frames (v0.7.0 `include_media="auto"|"true"|"false"`), physically purge `derived_from`
  DAG descendants (`purge_memory`, dry-run by default), and review/apply/undo an auditable
  manifest via `sys1-memory` or the unified MCP server (`sys1 mcp` / `sys1-memory mcp`).
---

# Memory Hygiene — エージェント記憶の睡眠型キュレーションスキル

エージェントがセッションをまたいで記憶を溜めると、同じ事実の旧版・矛盾・ゴミで膨らみ、回答精度が急落します（MemoryAgentBench 追記型 QA 26.0% → 整理後 100.0%）。このスキルは記憶を**非破壊**で点検し、監査可能なマニフェスト（keep / archive / exclude）にまとめて、必要なら適用・巻き戻しするためのものです。

## 対応モダリティ・他スキルとの境界

- **本スキルの対象**: テキストベースのエージェント記憶ストア（事実・好み・決定事項・会話メモ）に加え、**v0.7.0 のマルチモーダル記憶**（Computer-Use スクリーンショット・動画フレーム・PDF。長辺 512 px 以上）。
- **機密保護の前提**: 機密レコードの外部送信ゼロを保つには、**ローカル閉域の判定モデル**（`sys1_capabilities` で `decider.local_only == true`）を使用する。
- **v0.7.0 マルチモーダル記憶**: `curate_memory` / `sys1-memory curate --include-media auto|true|false` で Stage 0 のメディア SHA-256 重複・連続同一フレーム圧縮と視覚 ContentPart 添付を行う。`auto` は `ModelCapabilities.is_multimodal` 連動で、テキスト専用 Decider では安全にテキストのみ処理して `skipped_media` を返す（画像をテキスト専用モデルへ送らない）。短い動画は Stage 0 実測より動画直入力（`ContentPart.video`）がキーフレーム画像より安価なため、動画直入力と必要時のキーフレームを併用する。
- **完全削除（purge）**: 機密スクリーンショット等を消す場合は `purge_memory`（CLI `sys1-memory purge --store <dir> --entry-id <id>`）を **まず dry-run**（既定）で計画確認し、`dry_run=false` / `--apply` を明示した場合のみ実行する。`derived_from` DAG の全派生ノード（要約・抽出事実・監査キャッシュ）を物理削除するため**復元不能**であり、`undo_memory` では戻せない。実行前に必ず対象子孫一覧と警告をユーザーへ提示して承認を得る。単に記憶から外すだけなら `curate_memory` / `exclude` の非破壊マニフェストを使う。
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
| 記憶を点検・整理する | `curate_memory` | `store_dir` 省略時はプレビューのみ。`temporal_mode` を上記表に従い指定。`include_media="auto"\|"true"\|"false"`（既定 false）で視覚メディアを添付 |
| マニフェストを確認する | `memory_manifest` | アクション別件数・revision を集計（読み取り専用） |
| 適用を戻す | `undo_memory` | `store_dir` の直近適用を巻き戻す（物理削除は戻せない） |
| DAG ごと完全削除する | `purge_memory` | 既定 `dry_run=true` で計画のみ。実行は `dry_run=false` 明示時のみ。復元不能・全子孫へ伝播 |

## 2. CLI

```powershell
# 追記ログの非破壊点検（既定 prompt、日時信頼可なら metadata_only 推奨）
sys1-memory curate --dir ./memory --temporal-mode metadata_only --out-manifest ./manifest.json
sys1-memory manifest --path ./manifest.json

# 承認後にストアへ適用・やり直し
sys1-memory curate --dir ./memory --store ./memory_store --temporal-mode metadata_only --json
sys1-memory undo --store ./memory_store

# v0.7.0: マルチモーダル記憶（PNG/PDF は長辺 512 px 以上）と DAG 完全削除
sys1-memory curate --dir ./screenshots --include-media auto --store ./memory_store --json
sys1-memory purge --store ./memory_store --entry-id screenshot_001 --dry-run --json
# 対象子孫と復元不能の警告をユーザーへ提示し、明示承認後のみ:
sys1-memory purge --store ./memory_store --entry-id screenshot_001 --apply --json
```

`sys1 doctor` は `Memory Hygiene v0.7.0: multimodal_memory=... include_media=auto|true|false purge_memory=True (dry_run_default=True, derived_from_dag_cascade=True)` を表示します。
