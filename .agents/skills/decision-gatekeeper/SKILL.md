---
name: decision-gatekeeper
description: >-
  Run the Calibrated Multimodal Decision Gatekeeper (Paper 4): evaluate approval requests with conformal
  FAR control, Trust Certificates, maturity levels, privacy boundaries, 4-quadrant VLM/caller handoff,
  and reversible teaching/undo via `sys1-gate` CLI or the unified MCP server (`sys1 mcp` / `sys1-gate mcp`).
---

# Decision Gatekeeper — 校正済みマルチモーダル承認ゲートスキル

添付画像（PNG）・PDF・音声（WAV）を含む申請・見積・設計変更を、決定論ガード → 校正済み System 1 → 必要時の上位精査 → 非対称誤承認率ガードの 4 層で判定し、平易な判定要約（`ux_summary`）と監査用 Trust Certificate を返すスキルです。

## 対応モダリティ・4 象限ルーティング（最初に `sys1_capabilities` を確認）

本ツールを実行する前に **`sys1_capabilities(caller_modalities=...)`** を呼び出し、現在の Decider と親エージェントの組み合わせ（4 象限）に合わせて `live` と `escalation_mode` を選びます：

| 象限 | Decider | 親エージェント | 推奨 `gate_evaluate` 呼び出し | 振る舞い |
| :--- | :--- | :--- | :--- | :--- |
| **Q1** | テキスト専用 | テキスト専用 | `live=true, escalation_mode="none"` | テキスト審査のみ実行。画像/PDF は事前ガードで安全に `DEFER`（ローカル OCR 推奨） |
| **Q2** | テキスト専用 | VLM | `live=true, escalation_mode="caller"` | テキスト判定は Decider、添付画像/PDF は親 VLM が視認または OCR 抽出 |
| **Q3** | マルチモーダル | テキスト専用 | `live=true, escalation_mode="internal"` | Layer 1.5 は Decider が視覚判定、要精査時は内部 VLM（`GATE_SYSTEM2_*`）がテキスト根拠を返却 |
| **Q4** | マルチモーダル | VLM | `live=true, escalation_mode="caller"` | **最強ハイブリッド**。Layer 1.5 で高速一括ゲートし、`caller_handoff.needed=true` の案件だけ親 VLM が精査（二重 VLM 課金を防止） |

- **オフライン再現・単体検証**: 固定 `answers` JSON を渡す（`live=false` 既定）。`answers` 未指定かつ `live=false` の場合は安全側 fail-closed で `DEFER` となる（親 LLM が適当な確率を捏造して `answers` へ入れてはいけない）。
- **解像度とファイル形式の鉄則（Paper 4 実測）**: 画像は **長辺 512 px 以上** を維持（縮小してもトークンは減らず精度だけ落ちる）。複数ページ資料は PNG 分割ではなく **PDF 直入力** を優先する。
- **スキル境界**: テキスト探索は `ragless-tree-search`、ファイル並び替え/仕訳/Pre-RAG は `decision-organizer`、記憶の睡眠整理は `memory-hygiene`。

## ユーザー対応の鉄則（親切 UX ＋ 監査可能性の両立）

1. **専門用語をそのまま画面に出さない**
   - ユーザーへの第一報は必ず `ux_badge` / `ux_summary` を使い、**「✅ 承認可」「🛑 差戻し」「⚠️ 人間・上位確認が必要」「🔒 機密ガードによりローカル遮断」** で端的に伝える。
   - `Conformal`、`lambda`、`n_min`、`Beta-SPRT`、`Trust Certificate` 内部フィールドは、監査確認を求められたときや補足詳細としてのみ開示する。
2. **既定は dry-run ＋ Undo 必須**
   - `shadow` / `sleep` / `teach`（MCP: `gate_teach`）は既定 dry-run（書き込みなし）。ユーザー承認後に `--apply`（MCP: `dry_run=false`）で適用し、必ず `sys1-gate undo`（MCP: `gate_undo`）で巻き戻せる旨を案内する。
3. **fail-closed と機密境界を厳守**
   - 根拠不足（`evidence_support_count <= 0`）、校正不足、未対応モダリティ、`strict_privacy` 下でのクラウド Decider 接続はいずれも自動承認せず `DEFER` で止める。
   - 秘密情報（API キー・トークン・内部パス）は bundle / request / teach テキストへ絶対に入れない。

## 1. 統合 MCP サーバー（推奨）

`sys1 mcp --profiles all`（または `--profiles gate` / 互換 `sys1-gate mcp`）で利用できます：

| 目的 | ツール | ポイント |
| :--- | :--- | :--- |
| 現在の能力・4 象限を確認 | `sys1_capabilities` | 実行前に Decider 能力と推奨 `escalation_mode` を取得（統合サーバー） |
| 1 案件を審査 | `gate_evaluate` | 実モデル審査は `live=true`＋`escalation_mode="caller"\|"internal"\|"none"`。`ux_summary` と `caller_handoff` を返却 |
| 赤入れ（一言理由）を記録 | `gate_teach` | 既定 `dry_run=true`。`dry_run=false` で記憶ストアへ記録・Undo 可能 |
| 信頼状態を確認 | `gate_trust_report` | 校正・成熟度・ルール/根拠サマリ（読み取り専用） |
| 直近書込みを巻き戻す | `gate_undo` | shadow 追記または記憶マニフェスト適用を原状回復 |

## 2. CLI（`sys1` / `sys1-gate`）

```powershell
# 現在の能力・4 象限を診断
sys1 doctor --caller-modalities text,image,pdf

# ライブ審査（既定 escalation-mode=caller、読み取り専用）
sys1-gate evaluate --bundle bundle.json --request request.json --live --escalation-mode caller --json

# オフライン再現審査（静的な answers JSON を注入、未指定時は fail-closed で DEFER）
sys1-gate evaluate --bundle bundle.json --request request.json --answers answers.json --json

# Shadow 評価・睡眠整理・赤入れ（すべて既定 dry-run、--apply で記録、undo で巻戻し）
sys1-gate shadow --bundle bundle.json --request request.json --store .\store --live --json
sys1-gate teach --store .\store --text "押印必須" --rationale "押印なしは否認" --source reviewer-1 --json
sys1-gate teach --store .\store --text "押印必須" --rationale "押印なしは否認" --source reviewer-1 --apply --json
sys1-gate undo --store .\store --json

# バンドル診断・MCP 起動
sys1-gate trust-report --bundle bundle.json --json
sys1 mcp --profiles all
```
