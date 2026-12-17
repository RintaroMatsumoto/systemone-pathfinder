---
name: decision-gatekeeper
description: >-
  Run the Calibrated Multimodal Decision Gatekeeper (Paper 4): evaluate approval requests with conformal
  FAR control, Trust Certificates, maturity levels, privacy boundaries, and reversible teaching/undo via
  `sys1-gate` CLI or the 4-tool MCP server (`sys1-gate mcp`).
---

# Decision Gatekeeper - 較正済みマルチモーダル承認ゲート

添付画像・PDF・音声を含む申請・設計変更・規程文書を、決定論ガード → 較正済み System 1 → 必要時の System 2 → 非対称 Conformal + 成熟度ゲートの 4 層で判定し、`APPROVE / REJECT / DEFER` と Trust Certificate を返すスキルです。

## いつ使うか

- 添付資料つきの稟議・見積・設計変更を「承認してよいか / 差し戻すか / 人間確認か」に振り分けたいとき
- 誤承認率の上限（$\alpha$）を数値で保証しつつ、人間レビュー負荷を減らしたいとき
- 機密文書をクラウドへ出さず、ローカル前段で遮断したいとき（`strict_privacy` モード）
- 監査ログ・成熟度（L0–L3）・自動降格・赤入れ（一言理由）を監査可能に残したいとき

## 安全ルール

- **既定は dry-run**: `shadow` / `sleep` / `teach` は書き込まずにプレビューを返します。適用は `--apply`（MCP では `dry_run=false`）を明示したときのみ。
- **Undo 必須**: 書込みはジャーナルに記録され、`sys1-gate undo --store <dir>`（MCP `gate_undo`）で巻き戻せます。物理削除は復元できません。
- **fail-closed**: 根拠不足（`evidence_support_count <= 0`）、較正不足（$n < n_{\min}(\alpha)$）、オラクル未設定・エラー、`strict_privacy` でローカル OCR/`e2b` 不通時は自動承認せず `DEFER` とします。
- **秘密情報を入れない**: API キー・トークン・内部パスを bundle、request、記憶エントリ、ログへ書かないでください。バンドルは秘密情報フィールドを拒否します。
- **機密外部送信 0 は `strict_privacy` のみ**: 通常クラウド経路では「機密外部送信 0」を主張しません。

## CLI（`sys1-gate`）

```powershell
# 判定（読み取り専用。answers 省略時は fail-closed の DEFER）
sys1-gate evaluate --bundle bundle.json --request request.json --answers answers.json --json

# Shadow 評価（既定 dry-run、--apply で shadow_log.jsonl へ追記・Undo 可能）
sys1-gate shadow --bundle bundle.json --request request.json --store .\store --json
sys1-gate shadow --bundle bundle.json --request request.json --store .\store --apply --json

# Trust Certificate の要約表示
sys1-gate cert --decision decision.json --json

# バンドルの較正・成熟度・根拠サマリ
sys1-gate trust-report --bundle bundle.json --json

# 決定論的睡眠整理（既定 dry-run）と適用
sys1-gate sleep --store .\store --json
sys1-gate sleep --store .\store --apply --json

# 人間の一言理由付き赤入れ（既定 dry-run）
sys1-gate teach --store .\store --text "押印必須" --rationale "押印なしは否認" --source reviewer-1 --json
sys1-gate teach --store .\store --text "押印必須" --rationale "押印なしは否認" --source reviewer-1 --apply --json

# 直近の書込みを巻き戻す
sys1-gate undo --store .\store --json

# MCP stdio サーバー（4 ツール）
sys1-gate mcp
```

## MCP ツール

| 目的 | ツール | ポイント |
| :--- | :--- | :--- |
| 1 案件を判定 | `gate_evaluate` | `bundle_path` + `request` + 任意 `answers`。`GateDecision` と Trust Certificate を返す（読み取り専用） |
| 赤入れを記録 | `gate_teach` | 既定 `dry_run=true`。`dry_run=false` で FileMemoryStore へ書込み・Undo 可能 |
| 信頼状態を確認 | `gate_trust_report` | Conformal 閾値・$n_{\text{cal}}$・成熟度・ルール/根拠数（読み取り専用） |
| 巻き戻し | `gate_undo` | shadow 追記または記憶マニフェスト適用を戻す |

## 判断の見方

- **Trust Certificate** の `privacy` は `mode` / `local_only` / `confidential_external_transmissions` を記録。
- `conformal.valid=false` や `maturity.level` が `L1` 以下なら自動承認されず `DEFER`。
- `escalation.to="L2"` は高精度 VLM への段階昇格、`reasons` に `evidence_missing`・`insufficient_calibration`・`ood_flag_defer` 等の理由が残ります。
- ドリフト時は Beta-Density / Bernoulli SPRT の警報で成熟度を即時 `L1` へ自動降格し、`transition` Bisect で変化点を特定します。
