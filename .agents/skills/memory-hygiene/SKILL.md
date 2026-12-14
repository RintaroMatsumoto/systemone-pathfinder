---
name: memory-hygiene
description: >-
  Keep long-running agent memory clean and trustworthy: deduplicate, drop junk and confidential
  records locally, resolve which revision of a fact is current, and review/apply/undo an auditable
  manifest via `sys1-memory` or the 3-tool MCP server (`sys1-memory mcp`).
---

# Memory Hygiene - 記憶の衛生スキル

エージェントがセッションをまたいで記憶を溜めると、同じ事実の旧版・矛盾・ゴミで膨らみ、検索が古い情報を返すようになります。このスキルは、記憶を**非破壊**で点検し、監査可能なマニフェスト（keep / archive / exclude）にまとめて、必要なら適用・巻き戻しするためのものです。

## いつ使うか

- 「前の話を覚えていて」と言われたのに、古い情報が混ざっている気配があるとき
- 記憶フォルダが大きくなってきた・矛盾するメモが増えたとき
- 機密文書が外部 API に送られない形で記憶を整理したいとき

## 安全ルール

- **まずプレビュー**: `curate_memory` は `store_dir` を指定しない限り何も変更しません。結果の `ux_summary` と `manifest` を見せてから適用する。
- **適用は明示承認後**: `store_dir` を渡すのはユーザーが納得したときだけ。
- **戻せる**: 適用後は `undo_memory` で巻き戻せる（物理削除は戻せない）。
- **手動削除しない**: 記憶ファイルを `rm` / `del` で消さない。必ずマニフェスト経由。
- 機密の本文をログや外部モデルへ渡さない（Stage 2 はローカル判定）。

## CLI

```powershell
# 点検だけ（マニフェストをファイルに保存）
sys1-memory curate --dir ./memory --out-manifest ./manifest.json

# 記憶ストアへ適用（要承認）
sys1-memory curate --dir ./memory --store ./memory_store --json

# マニフェストの確認
sys1-memory manifest --path ./manifest.json

# 直近の適用を巻き戻す
sys1-memory undo --store ./memory_store

# MCP サーバー（3 ツール）
sys1-memory mcp
```

## MCP ツール

| やりたいこと | ツール | ポイント |
| :--- | :--- | :--- |
| 記憶を点検・整理する | `curate_memory` | `store_dir` 省略時は読み取りのみ。結果は `stats` / `manifest` / `reasons` |
| マニフェストを確認する | `memory_manifest` | アクション別件数・revision を集計（読み取りのみ） |
| 適用を戻す | `undo_memory` | `store_dir` の直近適用を巻き戻す |

## マニフェストの読み方

- `keep`: 現在有効な記憶
- `archive`: より新しい版がある（`superseded_by` が指す先を見る）
- `exclude`: ノイズ・個人メモ・機密として除外
- `quarantine`: 判断が怪しいので要確認

`stats.stage2_api_calls` はローカル除外、`stage3_local_api_calls` / `stage3_escalated_api_calls` は最新版判定の内訳です。
