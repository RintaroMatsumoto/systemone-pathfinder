# System 1 統合 UX・能力宣言・MCP ゲートウェイ設計仕様書（v0.5.0）

**作成日**: 2026-12-17  
**対象バージョン**: `systemone-pathfinder v0.5.0`（Paper 1–4 資産の製品 UX 統合）  
**基本原則**: コーディングマニフェスト準拠（外部依存ゼロ / 疎結合 / 既定 Dry-run・fail-closed / 後方互換 100% / 日本語ファースト UX）

---

## 1. 背景と解決すべき UX 課題

Paper 1–4 の研究を段階的に進めた結果、機能と数理の検証は揃った一方で、ユーザーおよび親エージェント（MCP クライアント）から見た UI/UX に次の 5 つの断絶が生じていた。

1. **4 象限の能力差が不可視**: デシジョンモデル（テキスト専用 vs マルチモーダル）と親 LLM（テキスト専用 vs VLM）の組み合わせによって最適な役割分担が異なるのに、実行時に能力を問い合わせる手段がなかった。
2. **`sys1-gate` がライブ未配線**: `gate_evaluate` がオフライン `answers` 注入専用になっており、スキル説明と実装にギャップがあった。
3. **MCP サーバーの分裂**: `sys1-find mcp`（9 ツール）・`sys1-memory mcp`（3 ツール）・`sys1-gate mcp`（4 ツール）の 3 プロセス登録が必要で、類似ツール（`curate_*` / `undo_*`）が散在していた。
4. **スキル間の UX 温度差と鮮度ズレ**: `decision-organizer` は専門用語を隠す親切設計なのに対し、`decision-gatekeeper` は研究者用語が前面に出ており、`memory-hygiene` は `--temporal-mode` ガイドが未反映だった。
5. **非テキストファイルの無言スキップ**: テキスト専用ツール（`sort` / `triage` / `curate`）がフォルダ内の画像・PDF を無言で飛ばしていた。

---

## 2. 4 象限ケイパビリティ設計（`capabilities.py`）

`src/systemone_pathfinder/capabilities.py`（stdlib のみ）を新設し、設定済みプロバイダ・モデル・ローカル環境・親 LLM 能力から 4 象限と推奨ルーティングを決定論的に解決する。

### 2.1 モデル能力レジストリ（`ModelCapabilities`）

| モデルパターン | `modalities` | `recommended_query_language` | `min_image_long_edge_px` | 備考 |
| :--- | :--- | :--- | :---: | :--- |
| `strands-decider*`, `laya*`, `jev*`, `gemini-decision-1*` | `("text",)` | `en_or_bilingual`（小型ローカル）/ `any` | `0` | テキスト専用。画像/PDF は事前遮断 |
| `gemini-decision-2*`, `gpt-6-luna-decision*` | `("text", "image", "pdf", "audio", "video")` | `any` | `512` | Paper 4 実測（512 px 下限・video は実験的） |
| `mock` | `("text", "image", "pdf", "audio")` | `any` | `512` | オフライン検証・CI 用 |

- 環境変数 `DECIDER_MODALITIES`（例: `text,image,pdf`）による上書きを許容し、未知の将来モデルにもコード変更なしで対応する。
- `local_only` は `provider == "mock"` または `endpoint` が `127.0.0.1` / `localhost` / `::1` の場合のみ `True` とする。

### 2.2 4 象限ルーティング規約

```mermaid
flowchart TD
    Start["親エージェントが sys1_capabilities / health_check を照会"] --> D{"Decider はマルチモーダル対応か？"}
    D -- "No (text only)" --> L1{"親 LLM は VLM か？"}
    D -- "Yes (image/pdf/audio)" --> L2{"親 LLM は VLM か？"}

    L1 -- "No" --> Q1["Q1: テキスト専用 × テキスト専用<br/>メディアはローカル OCR 必須・不能なら fail-closed"]
    L1 -- "Yes" --> Q2["Q2: テキスト専用 × 親 VLM<br/>テキスト処理は Decider / 画像は親 VLM または OCR<br/>gate escalation_mode='caller'"]
    L2 -- "No" --> Q3["Q3: マルチモーダル × テキスト専用<br/>Layer 1.5 は Decider が直接視覚判定<br/>要精査は internal VLM でテキスト理由を返却"]
    L2 -- "Yes" --> Q4["Q4: マルチモーダル × 親 VLM<br/>Layer 1.5 は Decider が高速ゲート<br/>既定 escalation_mode='caller' で二重 VLM 課金を回避"]
```

| 象限 ID | Decider | 親 LLM | 推奨 `gate` エスカレーション | メディア入力時の規約 |
| :--- | :--- | :--- | :--- | :--- |
| `Q1_TEXT_DECIDER__TEXT_LLM` | テキスト専用 | テキスト専用 | `none`（または `internal`） | 画像/PDF はローカル OCR 抽出または `unsupported_modality` で fail-closed |
| `Q2_TEXT_DECIDER__VLM_CALLER` | テキスト専用 | VLM | `caller` | 画像/PDF は親 VLM が視認し、テキスト判定だけ Decider へ委譲 |
| `Q3_MM_DECIDER__TEXT_LLM` | マルチモーダル | テキスト専用 | `internal`（未設定時は `caller`＋警告） | Layer 1.5 は Decider が直接処理。Layer 2 がテキスト Rationale を返して橋渡し |
| `Q4_MM_DECIDER__VLM_CALLER` | マルチモーダル | VLM | `caller`（独立監査時のみ `internal`） | Layer 1.5 で高速ゲート、要精査のみ `caller_handoff` 付き `DEFER` で親 VLM へ返却 |

### 2.3 事前モダリティガード & スキップメディア可視化

- **事前ガード (`check_request_modalities`)**: 非対応モダリティ（例: `strands-decider-e2b` に PNG 添付）は HTTP 送信前に検知し、`unsupported_modality:<kind>:model=<model>` として即座に fail-closed とする。
- **非テキスト可視化 (`scan_skipped_media`)**: `sort_documents` / `triage_files` / `curate_for_rag` がディレクトリ内の画像・PDF・音声をスキップした場合、レスポンスへ `skipped_media`（拡張子別件数）と `skipped_media_note` を付与し、黙って取りこぼさない。

---

## 3. `sys1-gate` ライブ接続と親切 UX（`live_adapter.py` / `ops.py`）

### 3.1 実行モードと後方互換

既存の `evaluate_request(bundle, request, answers)` は 100% 後方互換を維持し、新しく次を追加する：

- `live: bool = False`:
  - `False`（既定）: オフライン決定論実行。`answers` 未指定時は従来どおり fail-closed で `DEFER` となり、さらに `next_step_hint` で「実モデル評価は `live=true` を指定」と案内する。
  - `True`: `.env`（または明示 `PathfinderConfig`）から `DecisionClient` を生成し、Layer 1.5 でチェックリスト全問を 1 回の共有メディアバッチ（`[ContentPart.text(...), *request.parts]`）で評価する。
- `escalation_mode: Literal["caller", "internal", "none"] = "caller"`（`live=True` 時）:
  - **`caller`（既定）**: Layer 1.5 がエスカレーション発火（OOD / 曖昧帯 / 高リスク / 強制エスカレーション）したとき、外部 VLM を二重呼び出しせず、Layer 2 で `DEFER` ＋ 構造化 `caller_handoff`（理由・要確認チェック項目・対象添付一覧・親エージェントへの指示文）を返す。
  - **`internal`**: `GATE_SYSTEM2_ENDPOINT` / `GATE_SYSTEM2_MODEL`（OpenAI 互換チャットエンドポイントまたは設定済みコールバック）が構成されていれば内部 VLM を呼んでテキスト Rationale を取得する。未構成・エラー時は fail-closed で `DEFER`（＋`caller_handoff`）へ落とす。
  - **`none`**: エスカレーション発火時点で即 `DEFER`（fail-closed）。
- **`strict_privacy` の実行時強制**:
  - `live=True` かつ `request.privacy_mode == "strict_privacy"` のとき、接続先 Decider が `local_only=False`（クラウド）であれば **外部送信前に必ず遮断し `DEFER`（`strict_privacy_cloud_decider_blocked`）** とする。

### 3.2 親切 UX サマリ（`format_gate_decision_friendly`）

`evaluate_request`（および MCP `gate_evaluate`）の返却 JSON に、既存の `certificate`（監査用フルデータ）と並べて人間向けの `ux_badge`・`ux_summary`・`caller_handoff` を常に付与する。

- `APPROVE` → `✅ 承認可`（平易な理由のみ表示、Conformal/lambda 等の数理用語は `certificate` に格納）
- `REJECT` → `🛑 差戻し`（該当ルール・不備項目を明示）
- `DEFER` → `⚠️ 人間・上位確認が必要` または `🔒 機密・安全ガードによりローカル遮断`（なぜ止まったか＋次アクションを 1–2 文で提示）

---

## 4. 統合 MCP ゲートウェイ ＆ `sys1` CLI（`unified_mcp.py`）

### 4.1 1 サーバー設定への集約

```json
{
  "mcpServers": {
    "systemone": {
      "command": "sys1",
      "args": ["mcp", "--profiles", "all"],
      "env": {
        "DECIDER_PROVIDER": "systemone",
        "DECIDER_ENDPOINT": "http://127.0.0.1:8001",
        "DECIDER_MODEL": "strands-decider-e2b"
      }
    }
  }
}
```

- 新エントリポイント `sys1`（`pyproject.toml` に追加）：
  - `sys1 mcp [--profiles all|core,memory,gate] [--caller-modalities text|text,image,pdf]`：単一の MCP stdio サーバー（UTF-8 強制）。
  - `sys1 doctor [--caller-modalities ...] [--json]`（エイリアス `sys1 capabilities`）：現在の設定・4 象限・対応モダリティ・疎通結果・推奨設定を 1 コマンドで診断。
- 提供ツール（`--profiles all` 時、計 17 ツール）：
  - **共通（1）**: `sys1_capabilities`（4 象限・モダリティ・プライバシー境界・推奨 `escalation_mode` の一括照会）
  - **`core`（9）**: `health_check`（`capabilities` フィールドを後方互換追加）, `search_tree`, `bisect_history`, `sort_documents`, `triage_files`, `apply_triage_moves`, `undo_triage`, `curate_for_rag`, `suggest_criterion_questions`
  - **`memory`（3）**: `curate_memory`, `memory_manifest`, `undo_memory`
  - **`gate`（4）**: `gate_evaluate`（`live`・`escalation_mode`・`ux_summary`・`caller_handoff` 対応）, `gate_teach`, `gate_trust_report`, `gate_undo`
- 既存の 3 MCP サーバー（`sys1-find mcp` / `sys1-memory mcp` / `sys1-gate mcp`）と既存 6 CLI は **100% 後方互換** のまま維持する。

---

## 5. 全 4 スキルの統一規約（`.agents/skills/*/SKILL.md`）

4 スキルすべてに以下の統一セクションを先頭配置する：
1. **対応モダリティと 4 象限ルーティング**（最初に `sys1_capabilities` で環境確認する原則、テキスト専用 vs マルチモーダル時の振る舞い）
2. **他スキルとの境界表**（検索・整理・記憶衛生・承認ゲートの迷わない振り分け）
3. **統合 MCP 設定（`sys1 mcp`）**（3 サーバー乱立を解消）
4. **親切 UX 鉄則**（専門用語を人間画面に出さず `ux_summary` を優先、Dry-run→承認→適用→Undo を全スキルで統一）

---

## 6. 受入基準（品質ゲート）

- 既存 209 `unittest` ＋ 6 `pytest` が 1 件も壊れないこと
- 新規統合テスト（`experiments/test_v05_unified_ux_mcp.py`）で以下を網羅：
  - 4 象限判定（Q1–Q4）・`DECIDER_MODALITIES` 上書き・`check_request_modalities` 事前遮断
  - `skipped_media` 検出（`sort_documents` / `triage_files` / `curate_for_rag`）
  - `gate_evaluate` のオフライン互換 / `live=True` + `mock` / `escalation_mode="caller"` の `caller_handoff` / `strict_privacy` でクラウド Decider 遮断 / テキスト専用 Decider への画像添付事前遮断 / `ux_summary`
  - 統合 MCP（`sys1 mcp`）の `--profiles` フィルタ・`sys1_capabilities`・全 17 ツール登録・stdio E2E・`sys1 doctor` CLI
- `ruff check src scripts --select E9,F` 0 件、`mypy src/systemone_pathfinder src/systemone_gate` 0 件、外部依存ゼロ（stdlib のみ）

---

## 7. 実装完了記録・残された課題・次の拡張計画（v0.5.0 事後計画）

### 完了済み（2026-12-17）
- `src/systemone_pathfinder/capabilities.py`: モデル能力レジストリ・`DECIDER_MODALITIES` 上書き・4 象限分類（Q1–Q4）・事前モダリティガード実装済み。
- `src/systemone_pathfinder/ux_ops.py` / `mcp_server.py`: `health_check` への能力統合、テキスト専用ツール（`sort` / `triage` / `curate`）での `skipped_media` 可視化を実装済み。
- `src/systemone_gate/live_adapter.py` / `ops.py` / `cli.py` / `mcp_server.py`: `live=true` ライブ実行、`escalation_mode="caller"|"internal"|"none"`、`caller_handoff`、事前モダリティ遮断、`strict_privacy` クラウド遮断、親切 UX サマリ（`ux_badge` / `ux_summary`）を実装済み。
- `src/systemone_pathfinder/unified_mcp.py` / `sys1_cli.py`: 統合 MCP ゲートウェイ `sys1 mcp`（17 ツール・`--profiles` 切替）と `sys1 doctor` を実装済み。
- `.agents/skills/*/SKILL.md`・`README.md`・`README_ja.md`: 全 4 スキルとドキュメントを統一済み。
- 品質ゲート: `unittest` 222 件 PASS / `pytest` 6 件 PASS / `ruff` 0 件 / `mypy` 31 ファイル 0 件。

### 残された課題・将来の拡張計画
1. **Paper 5（Vectorless Visual Document Search & Pre-RAG Curation）へのマルチモーダル拡張**: 現状 `sys1-find` / `sys1-sort` / `sys1-triage` / `sys1-curate` は `skipped_media` で画像・PDF を可視化しつつ安全にスキップする設計。Paper 5 で `DecisionClient` の `ContentPart` をこれら探索・整理ローダーへ直結し、マルチモーダル Decider 利用時は画像・PDF も直接探索・仕訳・Pre-RAG 対象にする。
2. **ローカル OCR テキスト自動抽出のライブ前段配線**: 現状は OCR エンジン検知と fail-closed までを stdlib 層で完結している。Paper 5/実運用向けに、任意導入済みの `tesseract` / `rapidocr` から抽出テキストを `strict_privacy` 経路へ自動投入するオプショナルアダプタを検討。
3. **PyPI `v0.5.0` リリース**: `sys1` / `sys1-memory` / `sys1-gate` を含むパッケージ公開はユーザー承認後に実施。
