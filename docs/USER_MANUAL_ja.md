# ユーザーマニュアル — System 1 Pathfinder (`v0.10.1`)

**System 1 Pathfinder（システムワン・パスファインダー）** は、事前のデータベース構築やインデックス作成を行わずに、手元のフォルダ・画像/PDF・履歴・長期記憶・承認審査を **System 1 デシジョンモデル** で安全に処理するための Python ライブラリ／統一 CLI（`sys1` および互換の `sys1-*` 6 コマンド）／4 スキル／統合 MCP サーバー（21 ツール）です。

> [!IMPORTANT]
> **最初に知っておいてほしい 3 つの大前提**
> 1. **裏側で必ず AI（デシジョンモデル）を呼び出します**: `--provider mock` は AI なしで動作確認するための**テスト用ダミー**です（意味理解はできません）。完全一致の文字列検索で済む場合は `grep` や既存 RAG を使う方が高速です。
> 2. **書き込みを伴う操作はすべて既定 Dry-run（プレビューのみ）＋ Undo 対応**: `sys1 triage` / `sys1 memory curate|calibrate` / `sys1 gate init|calibrate|teach|shadow|sleep` は、明示的に `--apply`（MCP では記憶・ゲートは `dry_run=false`、仕訳はプレビューで発行された単回 `plan_token` を使う `apply_triage_moves`）を指定しない限りファイルやストアを書き換えません（唯一、完全削除 `sys1 memory purge --apply` のみ復元不能です）。
> 3. **最初に `sys1 doctor`（MCP: `sys1_capabilities`）を 1 回打つと迷わない**: 現在のモデルがテキスト専用かマルチモーダルか、ローカル閉域か、4 象限・安全床・単回トークンの状態を自動診断してくれます。

---

## 1. 4 つの機能マップ（どれを使えばいい？）

| やりたいこと | 使うコマンド / MCP ツール | ひとこと目安 |
| :--- | :--- | :--- |
| **① 未索引フォルダ探索・履歴の変化点特定** | `sys1-find tree` / `bisect`<br>MCP: `search_tree`, `bisect_history` | 「どこに書いたっけ？」「どのコミットから変わった？」を DB なしで探す（PNG/PDF 視覚探索対応） |
| **② メモ並び替え・フォルダ仕訳・RAG 前掃除** | `sys1-sort` / `sys1-triage` / `sys1-curate`<br>MCP: `sort_documents`, `triage_files`, `apply_triage_moves`, `undo_triage`, `curate_for_rag`, `suggest_criterion_questions` | 日付なしメモの本文ソート、ゴミを混ぜない自動仕訳（Undo 付、MCP はプレビューの `plan_token` で差し替え・TOCTOU・リプレイを防止）、RAG DB 投入前の旧版・ゴミ掃除 |
| **③ エージェント長期記憶の条件付き整理・校正・完全削除** | `sys1 memory curate` / `calibrate` / `manifest` / `undo` / `purge`（互換 `sys1-memory`）<br>MCP: `curate_memory`, `memory_calibrate`, `memory_manifest`, `undo_memory`, `purge_memory` | 会話ログやスクショ記憶の重複・旧版・機密を整理し、条件併存・期間限定例外を保持。確認シートから校正 JSON を自動生成する `calibrate` と DAG ごと消去する `purge` 搭載 |
| **④ 申請・領収書・添付 PDF の承認ゲート** | `sys1-gate evaluate` / `init` / `calibrate` / `teach` / `undo`<br>MCP: `gate_init_bundle`, `gate_evaluate`, `gate_calibrate`, `gate_teach`, `gate_trust_report`, `gate_undo` | 自然文のチェック項目だけで即お試し（L0）→ 設定ファイル作成（L1）→ 実績校正して限定自動承認（L2）へ育成 |

### 既存の RAG がある環境との使い分け

| 探したい対象 | どちらを使うべき？ | 理由 |
| :--- | :--- | :--- |
| **すでに RAG に登録済みの文書・会話ログ** | **既存の RAG を優先** | 構築済みの RAG の方が圧倒的に速く（数十〜数百 ms）、フォルダ名から中身が読めない会話ログにも強いため。 |
| **RAG に未登録の初見フォルダ・コードベース** | **`sys1-find tree`** | インデックス作成の待ち時間なしで、今ある階層構造をそのまま探索できるため。 |
| **Git のコミット履歴・CHANGELOG の変化点** | **`sys1 find bisect --mode transition`** | 通常の RAG が苦手な「いつから挙動が変わったか」を O(log N) で特定できるため。 |
| **これから RAG DB に投入する社内資料フォルダ** | **`sys1-curate` で事前お掃除** | 旧版・ゴミ・機密を投入前に弾き、旧版汚染（古い規程を AI が答える事故）を防ぐため。 |

---

## 2. インストール方法

必要なのは **Python 3.10 以上** だけです（追加の外部ライブラリは一切不要です）。

```bash
# PyPI からインストール
pip install systemone-pathfinder

# またはリポジトリから開発インストール
git clone https://github.com/RintaroMatsumoto/systemone-pathfinder.git
cd systemone-pathfinder
pip install -e .
```

インストールせずに試す場合は `uvx --from systemone-pathfinder sys1 doctor --provider mock` も使えます。

---

## 3. API と接続先の設定手順（`.env`）

プロジェクトの作業ディレクトリに `.env` ファイルを作成します（ひな形は `.env.example`）。

### パターン①：Google Gemini Decisions API（マルチモーダル対応 `gemini-decision-2` 推奨）
```ini
DECIDER_PROVIDER=gemini
DECIDER_MODEL=gemini-decision-2
GEMINI_API_KEY=<your-api-key>
```
※ テキスト専用版は `gemini-decision-1` を指定します。

### パターン②：ローカルの Strands Decider v2 / Laya（完全ローカル・機密保護に最適）
別ターミナルで `strands-decider serve` 等をポート `8001` で起動し、`.env` に記載します：
```ini
DECIDER_PROVIDER=systemone
DECIDER_ENDPOINT=http://127.0.0.1:8001
DECIDER_MODEL=strands-decider-e2b
DECIDER_API_KEY=
# LAN / Tailscale 上の信頼する自前マシンを使う場合のみ明示設定（既定は loopback のみローカル判定）
# DECIDER_LOCAL_ONLY=true
```

### パターン③：OpenCode Go / クラウド `/v1/systemone`（`gemini-decision-2` / `gpt-6-luna-decision` / `jev-v1`）
```ini
DECIDER_PROVIDER=systemone
DECIDER_ENDPOINT=https://your-systemone-endpoint
DECIDER_MODEL=gemini-decision-2
DECIDER_API_KEY=ここにAPIキーを貼る
```

> [!NOTE]
> **モデル別の画像・PDF 対応メモ（実測ベース）**
> - `gemini-decision-2`: テキスト・画像（長辺 **512 px 以上**）・PDF（複数頁は PNG 分割より PDF 直入力が安価・高精度）・音声・動画に対応。
> - `gpt-6-luna-decision`: テキスト・**1,024 px 以上の単一 PNG** のみ対応（PDF は HTTP 400 非対応）。
> - `strands-decider-e2b` / `laya` / `gemini-decision-1`: **テキスト専用**。画像/PDF は直接送らず、`skipped_media` 報告＋ローカル OCR または親 VLM 確認へ自動で切り替わります。

設定後、まず 1 回だけ診断コマンドを実行します：
```bash
sys1 doctor --caller-modalities text,image,pdf --check-health
```

---

## 4. 目的別・そのままコピペできる実践レシピ（CLI）

### レシピ A：フォルダ検索と自然言語 `git bisect`（`sys1-find`）
```bash
# 未索引フォルダから自然文で探す（PNG/PDF 視覚ファイル込み、SPRT は視覚時に葉限定へ自動保護）
sys1-find tree --root ./my_docs --query "エラー時のリトライ処理 retry backoff" --include-media auto --sprt --json

# 直近 50 コミットから初回変化点を特定（--mode transition、ノイズが多い場合は --reprobe-votes 3 --symmetric-confirm）
sys1-find bisect --git-log --repo . --max-commits 50 --mode transition --query "タイムアウト処理を非同期化" --json

# CHANGELOG.md の変化点を特定
sys1-find bisect --file CHANGELOG.md --query "レイテンシが 200ms 以下になった版" --json
```

### レシピ B：メモ並び替え・安全なフォルダ仕訳・RAG お掃除（`sys1-sort` / `sys1-triage` / `sys1-curate`）
```bash
# 1. 本文の中身で並び替え（基準が曖昧なら --wizard で 2 択 2〜3 問だけ答える）
sys1-sort --dir ./notes --wizard
sys1-sort --dir ./slides --criterion "概要から詳細仕様へ" --include-media auto

# 2. 散らかったフォルダを既存フォルダへ仕分け（既定 Dry-run → 確認後 --apply → 1 発 undo）
#    ※ PNG/PDF を含む視覚仕訳では Paper 5 v1.1 校正済み閾値 (0.95/0.05) へ自動切替されます
sys1-triage --inbox ./downloads --target ./workspace --include-media auto
sys1-triage --inbox ./downloads --target ./workspace --include-media auto --apply
sys1-find undo

# 3. RAG DB 構築前の旧版・ゴミ・機密除外（完全非破壊でマニフェスト出力）
sys1-curate --dir ./company_docs --recursive --include-media auto --out-manifest ./rag_manifest.json
```

**MCP での安全な仕訳（v0.8.1 Plan-Bound 単回トークン）**

1. `triage_files(inbox_dir=..., target_root=..., apply=false)` を呼ぶ。プレビューは `plan_token` / `plan_hash` / `plan_expires_at_utc` / `ready_to_apply_moves` / `ambiguous_candidate_moves` を返します（ファイルは動きません）。
2. `ux_summary` と `ready_to_apply_moves` をユーザーへ見せて承認を得ます。
3. 承認された移動だけを `apply_triage_moves(moves=[...], plan_token=...)` へ渡します（`ready_to_apply_moves` の**部分集合**可、`ambiguous` は `ambiguous_candidate_moves` に提示された候補フォルダのみ可）。モデル呼び出しは 0 回で、Undo ジャーナルに `plan_hash` が記録されます。
4. 取り消しは `undo_triage()` を 1 回呼びます。

- トークンは既定 900 秒（環境変数 `SYS1_PLAN_TOKEN_TTL_SEC`）で失効する単回使用です。欠落・改ざん・期限切れ・再利用・未提示の移動先・内容改変（TOCTOU）・移動先消失は `TOKEN_REQUIRED` / `TOKEN_INVALID` / `TOKEN_EXPIRED` / `TOKEN_REUSED` / `PLAN_MISMATCH` / `TOCTOU_MODIFIED` / `DESTINATION_INVALID` として **1 ファイルも動かさず** 拒否されます。
- MCP の `triage_files(apply=true)` は既定で `UNPREVIEWED_APPLY_DISABLED` を返します。自動化で明示的に許可する場合だけ `SYS1_ALLOW_UNPREVIEWED_APPLY=1` を設定してください（CLI `sys1-triage --apply` は人間の明示操作として同じ指紋・トークン・Undo 経路を通ります）。
- **保証できる範囲**: プレビュー済み計画との一致（Plan Integrity）、移動先・候補外への差し替え防止、Open-Set 除外ファイルの混入防止、リプレイ防止、プレビュー〜適用直前のファイル内容・symlink TOCTOU 検知、0 回モデル呼び出し適用と 1 コマンド Undo。
- **MCP 単体では保証できない範囲**: トークンは「人間が承認した証明」ではありません（エージェントの自己承認はホスト側 MCP Elicitation / 承認 UI で防ぎます）。またシェル（`mv` / `Move-Item`）による迂回の物理的阻止は OS 権限分離またはワークスペースのスナップショットが必要です。
- **ハーネス側 `mv` / `Move-Item` deny 設定例（v0.10.0・第 1 防衛線）**: Claude Code の `.claude/settings.json` では `"permissions": {"deny": ["Bash(mv:*)", "Bash(mv *)", "Bash(Move-Item:*)", "Bash(Move-Item *)"]}`、OpenCode の `opencode.json` では `"permission": {"bash": {"mv *": "deny", "Move-Item *": "deny", "move *": "deny"}}` のように設定できます（キー名・構文は各ハーネスの現行バージョンの公式ドキュメントで確認してください）。ただしこれは非敵対的な近道を減らす第 1 防衛線であり、シェルエイリアス・関数・ラッパー、フルパス実行、`cmd /c move`、`python -c` やスクリプト経由の `shutil.move`、`git mv`、シンボリックリンク、ハーネス設定の改変、別シェルからの実行などの迂回は止められません。物理的な原状回復・権限逸脱防止には OS 権限分離またはワークスペース事前スナップショット（Phase C の Tier 2/3）が必要であり、deny ルールだけで「何でも安全」にはなりません。

### レシピ C：エージェント長期記憶の条件付き整理・L1 校正・DAG 完全削除（`sys1 memory` / `sys1-memory`）
```bash
# 1. まず非破壊プレビュー（--store を付けても --apply 無しなら書き換えません）
#    既定は条件対応モード（conditional_v010: Stage 2 純化 + topic_disjoint/anchor_disjoint）。
#    未校正 L0 は自動アーカイブせず安全側で保留します
sys1 memory curate --dir ./agent_memory --include-media auto --store ./memory_store --out-manifest ./mem_manifest.json

# 2. 【L0 → L1 育成】確認シートを出力 → still_valid に true（残す）/ false（旧版）を 19 件以上記入 → 校正 JSON を自動生成
sys1 memory calibrate --manifest ./mem_manifest.json --template-out ./review_labels.json
sys1 memory calibrate --manifest ./mem_manifest.json --labels ./review_labels.json --out ./calibration.json
sys1 memory calibrate --manifest ./mem_manifest.json --labels ./review_labels.json --scope s1_single --out ./calibration.json --apply

# 3. 校正済みゲートで適用（--max-archive-risk 0.50 安全床が既定有効。undo で元に戻せます）
sys1 memory manifest --path ./mem_manifest.json
sys1 memory curate --dir ./agent_memory --calibration ./calibration.json --include-media auto --store ./memory_store --apply
sys1 memory undo --store ./memory_store

# 3'. 任意の Hybrid Escalation（既定 escalation_mode=none。例: Keep-Only でアーカイブを増やさず確認待ちだけ削減）
#     S2 は MEMORY_ESCALATION_*（systemone / gemini_decision / mock / gemini_generate / openai_compat）で設定
sys1 memory curate --dir ./agent_memory --calibration ./calibration.json --escalation-mode keep_only --strict-privacy --store ./memory_store
#     Full-Archive E2E は専用の E2E 校正（--scope hybrid_e2e_single）が必要。S1 閾値の流用は不可
sys1 memory calibrate --manifest ./e2e_manifest.json --labels ./e2e_labels.json --scope hybrid_e2e_single --out ./e2e_calibration.json --apply

# 4. 機密スクショと派生要約を DAG ごと物理削除（必ず --dry-run 確認後に --apply、復元不能！）
sys1 memory purge --store ./memory_store --entry-id screen_secret_001 --dry-run --json
sys1 memory purge --store ./memory_store --entry-id screen_secret_001 --apply --json
```

**会話例（専門用語を出さない平易な案内）**

- **利用者**: 「溜まった記憶を整理して」
- **エージェント**: `sys1_capabilities` で判定モデルがローカル閉域かを確認してから `curate_memory(directory=..., dry_run=true)` を呼び、次の 4 区分の件数を提示します：
  - 最新版として採用: X 件
  - 旧版としてアーカイブ: Y 件
  - 条件が違うため両方保持: Z 件
  - 安全側で保留（要確認）: W 件
- **未校正（確認データが足りない）とき**: 「まだ自動の旧版判定は行いません。消さずに残して確認待ちにしました。確認データがあと X 件必要です（現在 n / 必要 19 件）」と伝え、勝手に `legacy_v080` へ切り替えません。
- **校正済みのとき**: 保留（要確認）項目をユーザーに確認してから `dry_run=false` / `--apply` で適用し、`undo_memory` / `sys1-memory undo` を案内します。

**正直な制約**

- 保証は「校正データと評価単位が交換可能」という仮定の下での周辺（marginal）的な誤アーカイブ率 ≤ α に限られます。条件別・カテゴリ別の安全、分布シフト後の安全、100% 安全は保証しません。
- **Stage 2 と Escalation の責務（v0.10.0）**: 既定 `conditional_v010` の Stage 2 はノイズ・白紙・雑談・非業務フィラー・厳格機密だけを拒否し、業務上の事実・規程は新旧を問わず Stage 3 へ通します。同一トピックは同じバッチに混ぜず、topic なしの通常テキストは内容アンカーを共有しない文書同士だけをまとめます（機密・メディア付き・アンカー空は単一文書）。Stage 2 API エラー項目は `stage2_api_error` として常に保留し、S2 へ送りません。
- **Hybrid Escalation の 3 モード**: `none`（既定）／`keep_only`（S1 の保留だけを確認し、新規アーカイブなし・既存 S1 校正を再利用）／`full_archive_calibrated`（S2 の旧版候補も使うため E2E 専用校正が必要）＋研究用 `full_archive_alpha_split`。`stage3_escalator` は確率 API の `DecisionClient` ではなく専用プロトコル `EscalationClient` を使い、生成系 JSON アダプタ（`gemini_generate` / `openai_compat` / カスタム callable）と `DecisionClientEscalatorAdapter`（`systemone` / `gemini_decision` / `mock`）がある。校正 JSON 読み込みの互換判定は raw `escalation_mode` ではなく `calibration_scope` 互換表（`s1_single` は none/keep_only 両方、`hybrid_e2e_single` は E2E 専用、`hybrid_alpha_split` は split 専用）で行います。
- **機密・strict_privacy**: `sensitivity="confidential"` を含むクラスタはクラウド System 2 へ一切送らず `confidential_escalation_blocked` で保留します。`--strict-privacy`（または `MEMORY_ESCALATION_STRICT_PRIVACY=1`）では非ローカル S2 を全面停止して `strict_privacy_escalation_blocked` で fail-closed 保留にします（ローカル閉域 S2 のみ許可）。
- 校正済みでも、既定の安全床 `--max-archive-risk 0.50`（実効閾値 `min(λ, 0.50)`）により置換確率 50% 未満の記憶は自動アーカイブせず安全側保留（`safety_floor_exceeded`）にします。
- 機密の外部送信ゼロを保つには、`sys1_capabilities` で `decider.local_only == true` のローカル判定モデルを使う必要があります。クラウドモデルでは機密保護は別途のローカルガード・運用設定に依存します。
- 校正ファイルなし・校正サンプルが `n_min(α)` 未満（既定 α=0.05 で 19 件）・指紋不一致・閾値不成立のときは自動アーカイブを一切行わず、全候補を `keep` + 要確認（安全側保留）にします。
- `hold_review`（安全側保留）は人間の確認を省略してよいという意味ではありません。
- `--policy-mode legacy_v080` は v0.8.0 の挙動を再現する研究・回帰用で、条件併存・期間限定例外の安全性は保証しません。

### レシピ D：マルチモーダル承認ゲート（`sys1-gate` — 0 から L2 自動承認まで）
`bundle.json` や `request.json` を手書きする必要はありません。3 ステップで育てられます：

```bash
# ステップ 1（L0 お試しチェック）: 今すぐ手元の領収書を自然文チェック項目だけで試す
# ※ 未校正 L0 のため自動承認せず安全側 DEFER で止まり、項目別の適合見込みを表示します
sys1-gate evaluate \
  --criteria "領収書に日付と金額が明記されている" \
  --criteria "合計金額が 5 万円以内である" \
  --attach ./receipt_0412.jpg \
  --text "出張時の会食精算申請" \
  --live

# ステップ 2（L1 Shadow 設定作成）: 繰り返し使うルールを SHA-256 署名済み bundle.json へ保存
sys1-gate init \
  --id expense_v1 \
  --criteria "領収書に日付と金額が明記されている" \
  --criteria "合計金額が 5 万円以内である" \
  --prohibit "社外秘" --prohibit "テストデータ" \
  --out ./expense_bundle.json
# プレビューを確認したら --apply で保存（sys1-gate undo --store . で復元可能）
sys1-gate init --id expense_v1 \
  --criteria "領収書に日付と金額が明記されている" \
  --criteria "合計金額が 5 万円以内である" \
  --prohibit "社外秘" --prohibit "テストデータ" \
  --out ./expense_bundle.json --apply

# 現場の例外ルールを赤入れ学習（既定 dry-run → --apply で記録）
sys1-gate teach --store ./gate_store --text "1万円超は領収書原本の押印必須" --rationale "経理監査で差戻し対象のため" --source keiri-lead --apply

# ステップ 3（L1 → L2 校正・昇格）: 人間の正解ラベル付き実績が 19 件以上（alpha=0.05）集まったら校正
sys1-gate calibrate --bundle ./expense_bundle.json --samples ./labeled_shadow.jsonl --store ./gate_store --promote-to-l2
# 閾値とカバレッジを確認したら --apply で反映（sys1-gate undo --store . で復元可能）
sys1-gate calibrate --bundle ./expense_bundle.json --samples ./labeled_shadow.jsonl --store ./gate_store --promote-to-l2 --apply

# いつでも現在の信頼状態を確認（読み取り専用）
sys1-gate trust-report --bundle ./expense_bundle.json
```

---

## 5. AI コーディングエージェント連携（統合 MCP サーバー `sys1 mcp`・全 21 ツール）

Claude Code、Cursor、OpenCode、Antigravity などの MCP 設定に **1 つだけ** 登録すれば、全ドメインの **21 ツール** が使えます（ツール数を絞りたい場合は `--profiles core,gate` のように指定してください）：

```json
{
  "mcpServers": {
    "systemone": {
      "command": "sys1",
      "args": ["mcp", "--profiles", "all", "--caller-modalities", "text,image,pdf"],
      "env": {
        "DECIDER_PROVIDER": "gemini",
        "DECIDER_MODEL": "gemini-decision-2",
        "GEMINI_API_KEY": "ここにAPIキー"
      }
    }
  }
}
```

> 起動時の `--provider` / `--model` / `--endpoint` 指定は、`core`・`memory`・`gate` の全 20 ツールへ自動で引き継がれます。

| プロファイル | ツール一覧 |
| :--- | :--- |
| 共通（1） | `sys1_capabilities`（まず最初に呼ぶ 4 象限・能力診断） |
| `core`（9） | `search_tree`, `bisect_history`, `health_check`, `sort_documents`, `triage_files`, `apply_triage_moves`, `undo_triage`, `curate_for_rag`, `suggest_criterion_questions` |
| `memory`（5） | `curate_memory`, `memory_calibrate`, `memory_manifest`, `undo_memory`, `purge_memory` |
| `gate`（6） | `gate_init_bundle`, `gate_evaluate`, `gate_calibrate`, `gate_teach`, `gate_trust_report`, `gate_undo` |

---

## 6. Python ライブラリとして組み込む

```python
from systemone_pathfinder import (
    FileSystemTreeAdapter,
    Pathfinder,
    ProbabilisticBinarySearch,
    SPRTMonitor,
    create_client,
    load_config,
)
from systemone_gate import GateRequest, evaluate_adhoc_criteria, init_bundle

cfg = load_config()
client = create_client(cfg)

# 1. 階層木探索（視覚対応＋葉限定 SPRT）
finder = Pathfinder(
    client=client,
    adapter=FileSystemTreeAdapter(".", include_media=True),
    sprt_monitor=SPRTMonitor(theta0=0.35, theta1=0.55),
    sprt_leaf_only=True,
)
result = finder.search("校正ドリフトの補正はどこ？", root_id=".")

# 2. Gatekeeper のアドホック L0 チェック
preview = evaluate_adhoc_criteria(
    ["日付と金額が明記されている", "5万円以内である"],
    GateRequest(case_id="demo_1", text="出張精算 12,000円（2026-12-01）"),
    live=True,
    cfg=cfg,
)
print(preview["ux_summary"])
```

---

## 7. わかりやすく詳しい用語解説（英語の略語の読み方つき）

### AI・検索まわりの用語

| 略語・用語 | 読み方（カタカナ） | わかりやすい解説 |
| :--- | :--- | :--- |
| **System 1** | システムワン | 人間の「直感的な素早い判断」になぞらえた呼び方。文章を考え込まずに「Yes か No かの確率」だけを出力トークン 0 で返すタイプの AI モデルです（じっくり文章を書く通常の LLM は **System 2**）。 |
| **VLM** | ブイエルエム | *Vision-Language Model*（視覚言語モデル）。画像や PDF ページを直接見て説明・抽出できる AI のことです。 |
| **RAG** | ラグ | *Retrieval-Augmented Generation*（検索拡張生成）。社内文書を検索して参考資料を AI に読ませてから回答を作らせる仕組みです。 |
| **Vector DB** | ベクターディービー | *Vector Database*。文章を数値配列（ベクトル）に変換して保存し、意味が近い文章を高速検索する専用データベースです。 |
| **RAG レス** | ラグレス | Vector DB や事前インデックスを作らず、今あるフォルダやファイルをそのまま直接たどって探すアプローチです。 |

### アルゴリズム・安全保証まわりの用語

| 略語・用語 | 読み方（カタカナ） | わかりやすい解説 |
| :--- | :--- | :--- |
| **SPRT** | エスピイアールティ | *Sequential Probability Ratio Test*（逐次確率比検定）。データを 1 個ずつ見ながら「当たりかハズレか」を統計的に判定し、確信が持てた瞬間に途中で打ち切るブレーキです。 |
| **Beta 密度比** | ベータみつどひ | 0〜1 の連続確率を統計的に正しく積み上げる計算式。SPRT の誤打ち切り保証を保つために使います。 |
| **HodgeRank** | ホッジランク | 「A は B より前、B は C より前…」というペア比較から、全体の総合順位を数学的に計算する手法です。 |
| **Open-Set** | オープンセット | 「既存フォルダのどれにも当てはまらない異物（ゴミ・個人メモ・機密）」が混ざってくる前提。無理に押し込まず専用ゲートで弾きます。 |
| **Conformal 校正** | コンフォーマルこうせい | 過去の正解ラベル付き実績から「誤承認や誤アーカイブの確率が α 以下になる安全な閾値」を数学的に逆算する手法です（α = 0.05 なら最低 19 件必要）。 |
| **安全床（`max_archive_risk`）** | あんぜんしょう | 記憶整理の校正しきい値が緩みすぎたときでも、「古い版である確信が 50% 未満の記憶は絶対に自動アーカイブしない（既定 `0.50`）」ための上限ガードです。 |
| **Plan-Bound 単回トークン** | プランバウンドたんかいトークン | MCP の仕訳プレビューで発行される 1 回限りの署名付きチケット（`plan_token`）。承認済みファイルと移動先の指紋を束ね、差し替えや再利用を防止します。 |
| **TOCTOU** | トクトゥー | *Time-of-Check to Time-of-Use*。プレビュー（確認時点）と実際の移動（実行時点）のあいだにファイル中身やリンク先が書き換わってしまう事故のことです。 |
| **fail-closed** | フェイルクローズド | 根拠不足・校正不足・モデル非対応・機密検出など少しでも不安があれば「自動で通さず安全側に止める（DEFER / 保留）」設計原則です。 |
| **Trust Certificate** | トラスト・サーティフィケート | 承認ゲートが「なぜその判断をしたか・どの規程と校正閾値を使ったか」を記録した監査用 JSON 証明書です。 |
| **Dry-run / Undo** | ドライラン / アンドゥ | 最初は変更せずプレビューだけ見るのが Dry-run、適用後に 1 コマンドで元へ戻すのが Undo です。 |
| **derived_from DAG** | デライブド・フロム・ダグ | 元のスクショや記録から作られた要約・抽出事実の親子関係グラフ。`purge` はこの子孫を漏れなく物理削除します。 |

---

## 8. よくある質問（困ったときは）

- **`sys1` / `sys1-find` コマンドが見つからないと言われます**
  Python のスクリプトフォルダにパスが通っていない可能性があります。`py -m systemone_pathfinder.sys1_cli doctor` のように `-m` で直接実行できます。
- **「`API request failed`」などのエラーが出ます**
  `.env` ファイルが作業ディレクトリにあるか確認し、`sys1 doctor --check-health` で接続先とモデル名を確認してください。
- **`gate_evaluate` がいつも `DEFER` になります**
  次のいずれかです（`ux_summary` と `reasons` に理由が出ます）：① `live=true` を付けていない、② アドホック L0 または L1 Shadow 状態（未校正）、③ 校正サンプルが `n_min(α)` 未満、④ `strict_privacy` でクラウドモデルへ接続しようとした。`sys1 gate trust-report --bundle <file>` で不足条件を確認できます。
- **`curate_memory` がいつも「安全側で保留（要確認）」になり自動アーカイブされません**
  未校正（L0）の安全動作です。`sys1 memory calibrate --manifest ./manifest.json --template-out ./review_labels.json`（MCP は `memory_calibrate(manifest_path=..., export_template=true)`）で確認シートを出し、`still_valid` を 19 件以上記入して `memory_calibrate` で校正 JSON（schema v2、`calibration_scope` 付き）を作成してください。v0.9 の校正ファイルは v010 では自動移行されないため、`--policy-mode conditional_v010` のまま再校正するか、再現時のみ `--policy-mode conditional_v090` を明示してください。
- **Escalation を有効にしたのに保留が減りません／エラーになります**
  既定は `escalation_mode="none"` です。`keep_only` / `full_archive_calibrated` 等を指定する場合は `MEMORY_ESCALATION_PROVIDER`（`systemone` / `gemini_decision` / `mock` / `gemini_generate` / `openai_compat`）または Python API の `stage3_escalator`（`EscalationClient` または callable）が必要です。`full_archive_calibrated` は `calibration_scope="hybrid_e2e_single"` の専用校正が必要で、S1 校正ファイルを流用すると L0 保留になります。機密・`strict_privacy` によるブロックは安全側の仕様です。
- **フォルダ探索で存在するはずのファイルが見つかりません（`--sprt` 使用時）**
  `--sprt` は「存在しない探し物を早く見切る」ための統計ブレーキです。確実に存在するターゲットを網羅的に探したい場合は `--sprt` を外して実行してください（視覚探索では誤打ち切りを防ぐ葉限定モード `sprt_leaf_only=True` が自動で有効になります）。
  SPRT はハズレが続くと早期打ち切りするブレーキです。確実に引き返したい場合は `--sprt` を外して実行してみてください。
