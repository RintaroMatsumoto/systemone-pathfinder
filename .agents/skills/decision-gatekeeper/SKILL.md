---
name: decision-gatekeeper
description: >-
  Run the Calibrated Multimodal Decision Gatekeeper (Paper 4, v0.10.1): onboard approval rules from
  plain Japanese/English via `gate_init_bundle` or instant L0 `gate_evaluate(criteria=...)`, evaluate
  multimodal requests (PNG/JPG/WEBP/PDF/WAV/MP3/MP4) with conformal FAR control, Trust Certificates,
  privacy boundaries, 4-quadrant VLM/caller handoff, closed-loop `gate_calibrate` (L1->L2 promotion),
  and reversible `gate_teach`/`gate_undo` via `sys1 gate` / `sys1-gate` CLI or the unified 21-tool
  MCP server (`sys1 mcp`).
---

# Decision Gatekeeper — 校正済みマルチモーダル承認ゲートスキル（v0.10.1）

添付画像（PNG/JPG/WEBP）・PDF・音声（WAV/MP3）・動画を含む申請書・領収書・見積・設計変更を、決定論ガード → 校正済み System 1 → 必要時の上位精査 → 非対称誤承認率ガードの 4 層で判定し、平易な判定要約（`ux_summary`）と監査用 Trust Certificate を返すスキルです。

## 最初に迷わないための「3 段階スタート」設計（v0.8.0）

ユーザーから「この申請・領収書をチェックして」「承認ゲートを作りたい」と言われたとき、**`bundle.json` を手書きさせてはいけません**。状況に応じて次の 3 段階から選びます：

1. **今すぐ 1 件だけ試したい（L0 お試しチェック・バンドル不要）**
   - ユーザーにチェック観点（2〜5 個の自然文）を聞き、**`gate_evaluate(criteria=[...], request={...}, live=true)`** をそのまま呼ぶ。
   - `attachments` は `["receipt.jpg"]` のようにファイルパス文字列の配列でそのまま渡せる（拡張子から形式・MIME・画像解像度を自動判定）。
   - L0 は未校正のため **必ず安全側 `DEFER`（自動承認なし）** で止まりつつ、項目ごとの適合見込み（`criterion_results`）と分かりやすい `ux_summary` を返す。
2. **繰り返し使う承認ゲートを作る（L1 Shadow 運用）**
   - ユーザーへ次の **3 つの質問** だけを平易な日本語で聞く：
     1. **合格の条件は？（2〜5 個）** 例:「日付と金額が明記」「合計 5 万円以内」「承認者の押印または署名がある」
     2. **即アウト（差戻し）や必ず人間確認にするキーワードはある？** 例:「テストデータ」「社外秘」「例外申請」
     3. **機密情報を含む？（社外クラウド送信禁止か？）** → Yes なら `privacy_mode="strict_privacy"` ＋ローカル閉域 Decider が必要
   - 聞き取った内容で **`gate_init_bundle(bundle_id=..., criteria=..., prohibitions=..., dry_run=true)`** を呼び、プレビュー確認後に `dry_run=false` + `out_path` で SHA-256 署名済み `bundle.json` を保存する。
3. **実績が貯まったら自動承認へ育てる（L1 → L2 昇格）**
   - 誤判定や社内独自ルールが見つかったら **`gate_teach`** で一言理由付き赤入れを記録する（既定 `dry_run=true`）。
   - 人間の正解ラベル付き実績が `n >= n_min(α)` 件（α = 0.05 なら **最低 19 件**）集まったら、**`gate_calibrate(bundle_path=..., samples_path=..., store_dir=..., promote_to_l2=true, dry_run=true)`** で安全閾値を算出し、承認後に `dry_run=false` で反映する。不足時は fail-closed で不足件数を自動案内する。

## 具体的な会話例（そのまま真似できるフロー）

### 例 1: 初見の領収書を今すぐチェックする（L0 お試し）
- **ユーザー**: 「この `receipt_0412.jpg`、経費精算に出して大丈夫か見て。条件は『日付と金額がある』『5 万円以内』『飲食の領収書である』の 3 つ」
- **エージェント**:
  1. まず `sys1_capabilities(caller_modalities=["text","image","pdf"])` で現在の 4 象限を確認（例: Q4 なら `live=true, escalation_mode="caller"`）。
  2. `gate_evaluate` をバンドルなしで呼び出す：
     ```json
     {
       "criteria": [
         "領収書に日付と金額が明記されている",
         "合計金額が 5 万円以内である",
         "飲食費の領収書である"
       ],
       "request": {
         "case_id": "receipt_0412",
         "text": "出張時の会食精算申請",
         "attachments": ["receipt_0412.jpg"]
       },
       "live": true,
       "escalation_mode": "caller"
     }
     ```
  3. 結果の `ux_summary` と `criterion_results` をそのままユーザーへ提示し、「毎回同じチェックをするなら `gate_init_bundle` で設定ファイル化できます」と添える。

### 例 2: 承認ゲートを正式に作って L2 自動承認まで育てる
1. ユーザーから 3 質問で条件を聞く → `gate_init_bundle(bundle_id="expense_v1", criteria=[...], prohibitions=["社外秘","テスト"], out_path="expense_bundle.json", dry_run=true)` → プレビュー承認後 `dry_run=false` で保存。
2. 現場ルールを追加したいとき → `gate_teach(store_dir="gate_store", text="1万円超は領収書原本の押印必須", rationale="経理監査で差戻し対象のため", source="keiri-lead", dry_run=true)` → 承認後 `dry_run=false`。
3. ラベル付き実績 20 件が貯まったら → `gate_calibrate(bundle_path="expense_bundle.json", samples_path="labeled_shadow.jsonl", store_dir="gate_store", promote_to_l2=true, dry_run=true)` → 閾値・カバレッジ確認後 `dry_run=false`。間違えたら `gate_undo` で 1 発復元。

## 対応モダリティ・4 象限ルーティング（最初に `sys1_capabilities` を確認）

| 象限 | Decider | 親エージェント | 推奨 `gate_evaluate` 呼び出し | 振る舞い |
| :--- | :--- | :--- | :--- | :--- |
| **Q1** | テキスト専用 | テキスト専用 | `live=true, escalation_mode="none"` | テキスト審査のみ。画像/PDF は事前ガードで安全に `DEFER`（ローカル OCR 推奨） |
| **Q2** | テキスト専用 | VLM | `live=true, escalation_mode="caller"` | テキスト判定は Decider、添付画像/PDF は親 VLM が視認または OCR 抽出 |
| **Q3** | マルチモーダル | テキスト専用 | `live=true, escalation_mode="internal"` | Layer 1.5 は Decider が視覚判定、要精査時は内部 VLM（`GATE_SYSTEM2_*`）がテキスト根拠を返却 |
| **Q4** | マルチモーダル | VLM | `live=true, escalation_mode="caller"` | **最強ハイブリッド**。Layer 1.5 で高速一括ゲートし、`caller_handoff.needed=true` だけ親 VLM が精査（二重 VLM 課金防止） |

- **解像度とモデル制約（実測ベース）**:
  - `gemini-decision-2`: 画像は **長辺 512 px 以上** を維持（縮小してもトークンは減らず精度だけ落ちる）。複数ページ資料は PNG 分割より **PDF 直入力** を優先。
  - `gpt-6-luna-decision`: **1,024 px 以上の単一 PNG 画像とテキストのみ対応（PDF 非対応: HTTP 400）**。PDF 案件は `gemini-decision-2` またはローカル OCR を使うこと。
- **オフライン再現・単体検証**: 固定 `answers` JSON を渡す（`live=false` 既定）。`answers` 未指定かつ `live=false` は fail-closed で `DEFER`（親 LLM が適当な確率を捏造して `answers` へ入れてはいけない）。
- **スキル境界**: テキスト・視覚ファイル探索は `ragless-tree-search`、並び替え/仕訳/Pre-RAG は `decision-organizer`、記憶の睡眠整理・DAG パージは `memory-hygiene`。

## ユーザー対応の鉄則（親切 UX ＋ 監査可能性の両立）

1. **専門用語をそのまま画面に出さない**: 第一報は必ず `ux_badge` / `ux_summary`（`✅ 承認可` / `🛑 差戻し` / `⚠️ 要確認` / `🔍 お試しチェック結果` / `🔒 機密ガードによりローカル遮断`）で伝える。`Conformal`・`lambda`・`n_min`・`Trust Certificate` 内部は監査確認を求められたときのみ補足開示する。
2. **既定は dry-run ＋ Undo 必須**: `gate_init_bundle` / `gate_calibrate` / `gate_teach` / `sys1-gate shadow` / `sys1-gate sleep` はすべて既定 dry-run（書き込みなし）。ユーザー承認後のみ `dry_run=false`（CLI: `--apply`）を実行し、必ず `gate_undo`（`sys1-gate undo`）で戻せる旨を案内する。
3. **fail-closed と機密境界を厳守**: 根拠不足・校正不足・未対応モダリティ・`strict_privacy` 下でのクラウド接続はいずれも自動承認せず `DEFER`。秘密情報（API キー・トークン・個人パス）は bundle / request / teach テキストへ絶対に入れない。

## 1. 統合 MCP サーバー（推奨・6 Gate ツール）

`sys1 mcp --profiles all`（または `--profiles gate` / 互換 `sys1-gate mcp`）で利用できます：

| 目的 | ツール | ポイント |
| :--- | :--- | :--- |
| 現在の能力・4 象限を確認 | `sys1_capabilities` | 実行前に Decider 能力と推奨 `escalation_mode` を取得 |
| 自然文からバンドルを作成 | `gate_init_bundle` | 既定 `dry_run=true`。チェック項目と禁止語から SHA-256 署名済み JSON を生成 |
| 1 案件を審査（L0 / 本番） | `gate_evaluate` | `bundle_path` またはアドホック `criteria` を指定。`live=true`＋`attachments: ["file.jpg"]` 対応 |
| 校正して L2 自動承認へ昇格 | `gate_calibrate` | 既定 `dry_run=true`。ラベル付き実績＋赤入れ根拠から Conformal 校正（`n >= n_min` 必須） |
| 赤入れ（一言理由）を記録 | `gate_teach` | 既定 `dry_run=true`。`dry_run=false` で記憶ストアへ記録・Undo 可能 |
| 信頼状態を確認 | `gate_trust_report` | 校正・成熟度・ルール/根拠サマリ（読み取り専用） |
| 直近書込みを巻き戻す | `gate_undo` | shadow 追記・bundle 作成/更新・記憶マニフェスト適用を原状回復 |

## 2. CLI（`sys1 gate` / `sys1-gate` 両対応）

```powershell
# 現在の能力・4 象限を診断
sys1 doctor --caller-modalities text,image,pdf

# ① 今すぐ 1 件お試しチェック（バンドル・request.json 不要、L0・常に安全側 DEFER）
sys1-gate evaluate --criteria "日付と金額が明記されている" --criteria "5万円以内である" --attach receipt.jpg --text "出張精算" --live

# ② 自然文からバンドル作成（既定プレビュー → --apply で保存）
sys1-gate init --id expense_v1 --criteria "日付と金額が明記されている" --criteria "5万円以内である" --prohibit "社外秘" --out expense_bundle.json
sys1-gate init --id expense_v1 --criteria "日付と金額が明記されている" --criteria "5万円以内である" --prohibit "社外秘" --out expense_bundle.json --apply

# ③ 本番・Shadow 審査と赤入れ
sys1-gate evaluate --bundle expense_bundle.json --request request.json --live --escalation-mode caller --json
sys1-gate shadow --bundle expense_bundle.json --request request.json --store .\gate_store --live --apply --json
sys1-gate teach --store .\gate_store --text "押印必須" --rationale "押印なしは否認" --source reviewer-1 --apply --json

# ④ 実績が集まったら校正＆ L2 昇格（既定プレビュー → --apply で更新、undo で巻戻し）
sys1-gate calibrate --bundle expense_bundle.json --samples labeled_shadow.jsonl --store .\gate_store --promote-to-l2
sys1-gate calibrate --bundle expense_bundle.json --samples labeled_shadow.jsonl --store .\gate_store --promote-to-l2 --apply
sys1-gate undo --store .

# ⑤ バンドル診断・統合 MCP 起動
sys1-gate trust-report --bundle expense_bundle.json
sys1 mcp --profiles all
```
