# 49. `v0.10.1` MCP 安定稼働ハードニング・プロトコル刷新・UI/UX＆スキル整合 仕様書

- **作成日**: 2026-12-21
- **対象バージョン**: `systemone-pathfinder v0.10.1`（`v0.10.0` からのパッチ・ハードニング）
- **目的**: 実機監査で判明した MCP stdio サーバーのクラッシュ耐性・プロトコル不統一・4 象限 Q3 矛盾・LAN ローカル判定・MCP 応答への CLI 文言漏れ・ネストスキーマ欠落・`memory-hygiene` スキル取り残しを一括解消し、外部依存ゼロ（Python 3.10+ 標準ライブラリのみ）のまま本番安定稼働と親切 UX を両立する。

---

## 1. 解決する課題と設計

### 1.1 共通プロトコル基盤 `src/systemone_pathfinder/mcp_protocol.py`（新設・疎結合）
4 つの MCP サーバー（`unified_mcp`, `pathfinder/mcp_server`, `memory/mcp_server`, `gate/mcp_server`）に重複していた JSON-RPC 2.0 / stdio 処理を 1 モジュールへ集約し、全サーバーで挙動を厳密統一する。

1. **クラッシュ不能な受信ガード**:
   - `json.loads` 失敗 → JSON-RPC `-32700 Parse error` を返し継続稼働。
   - デコード結果が `dict` 以外（`[]`, `null`, `123`, `"str"` 等）→ クラッシュせず `-32600 Invalid Request` を返し継続稼働。
   - 処理ループ最上位で想定外例外を捕捉し、stdio プロセスが異常終了しない。
2. **JSON-RPC 2.0 通知（Notification）の厳密無視**:
   - `"id" not in msg`、または `msg.get("id") is None` かつメソッドあり（`notifications/initialized`, `notifications/roots/list_changed`, `notifications/cancelled` 等）は一切レスポンスを返さない（`None`）。
3. **MCP プロトコルバージョンネゴシエーション**:
   - サポート版: `("2025-06-18", "2025-03-26", "2024-11-05")`。
   - `initialize.params.protocolVersion` がサポート内ならその版を採用、未指定時は後方互換の `"2024-11-05"`、未知の新版指定時は最新サポート版 `"2025-06-18"` を返却。
4. **`tools/call` の応答形式統一（`content` + `structuredContent` + `isError`）**:
   - **正常応答**: `content`（整形 JSON テキスト）、`structuredContent`（生 dict — MCP 2025-06-18 構造化応答）、`isError: False`（ツール戻り値が `ok is False` かつ `error_code` を持つ安全拒否ペイロードの場合は `isError: True`）。
   - **プロトコル層エラー（未知ツール・未ロードプロファイル・必須引数欠落・引数型不正）**: JSON-RPC `-32602 Invalid params`（`MCPInvalidParamsError` 経由）。
   - **ツール実行時エラー（ファイル不存在、バリデーション失敗、`GateOpsError`、`StaleRevisionError`、`OSError` 等）**: JSON-RPC 異常終了にせず、MCP 仕様準拠のツール結果 `result: {content, structuredContent: {ok: False, error_type, error, ux_summary, next_step_hint}, isError: True}` を返し、親エージェントが内容を読んで自己修復・ユーザー案内できるようにする。
5. **スキーマキャッシュ**:
   - `unified_mcp.py` でプロファイルごとのスキーマ＆ディスパッチ表をキャッシュし、ツール呼び出し毎の再構築を省く。

### 1.2 能力診断・LAN ローカル判定・Q3 矛盾修正（`capabilities.py` / `sys1_cli.py`）
1. **Q3（マルチモーダル Decider × テキスト専用親 LLM）の整合**:
   - 内部 System 2 VLM（`GATE_SYSTEM2_*`）が設定済み → `recommended_gate_escalation_mode = "internal"`。
   - 未設定 → `recommended_gate_escalation_mode = "none"`（画像を読めないテキスト専用親 LLM へ `"caller"` を推奨しない）、`summary_ja` / `summary_en` も未設定時の正確な案内に分岐。
2. **LAN / プライベート IP 検知と `DECIDER_LOCAL_ONLY` 環境変数**:
   - `is_local_endpoint` で明示環境変数 `DECIDER_LOCAL_ONLY`（`true`/`false`）を優先評価（`mock` は常に `True`）。未設定時は従来どおり loopback のみ `True` の安全側デフォルトを維持。
   - `ipaddress` 標準ライブラリで RFC 1918 / Tailscale CGNAT (`100.64.0.0/10`) / IPv6 ULA / Link-Local / `.local` を検知した場合、`capabilities` レポートおよび `sys1 doctor` に `private_lan_detected: True` と `DECIDER_LOCAL_ONLY=true` 設定ガイドを表示。

### 1.3 UX 文言の完全分離・メディアスキップ親切化・スキーマ＆スキル整備
1. **MCP 応答からの CLI 表記完全除去**:
   - `mcp_server.py`（`apply_triage_moves`）、`systemone_gate/ops.py`（`init_bundle`, `calibrate_bundle`, `teach`, `sleep_hygiene`）、`systemone_memory/calibrate.py`（`calibrate_memory_gate`）にチャネル分離（既定 `channel="mcp"`、CLI 側のみ `channel="cli"`）を導入し、MCP の `ux_summary` / `next_step_hint` / `undo_hint` から `--apply`, `sys1-find undo`, `sys1-gate undo`, `--calibration` を完全に排除する。
2. **メディアスキップ案内の状況別改善＋JPEG 低解像度保護**:
   - `ux_ops.py` の `format_skipped_media_note` を拡張し、`include_media="false"`＋マルチモーダル Decider 時は `include_media="auto"` への導線を案内、512 px 未満除外も明示。
   - `_media_parts_for_file` で `.png` に加え `.jpg` / `.jpeg` も 512 px 長辺チェックを実施。
3. **スキーマ・スキル・ドキュメントの完全同期（Release Parity Gate 強化）**:
   - ネストした入力スキーマ 13 項目（`apply_triage_moves.moves[]`, `suggest_criterion_questions.answers[]`, `gate_evaluate.request.*`）すべてに `description` を追加。
   - `systemone_memory/mcp_server.py` の `policy`（`DEFAULT_POLICY_V010`）と `calibration_path`（`schema_version='2'`）説明を更新、`memory_manifest` の `action` 参照を破損耐性化。
   - `.agents/skills/memory-hygiene/SKILL.md` の見出し番号（例 1 → 2 → 3 → 4）と `conditional_v010` 統一。
   - 全バージョン単一真実源を `0.10.1` へ同期し、`experiments/test_v091_release_parity.py` へ再帰的ネストスキーマ検査・CLI 漏れ検査を追加。

### 1.4 ローカル環境整備
- `py -m pip install -e . --no-build-isolation --no-deps` で `sys1` を含む全 7 CLI エントリポイントをローカル Python Scripts へ再インストールし実機確認する。

---

## 2. 品質ゲート（完了条件）
- `py -m unittest discover -s experiments -p "test_*.py" -q`（新設 `test_v0101_mcp_ux_hardening.py` 含む全 PASS）
- `py -m pytest -q`
- `py -m ruff check src scripts --select E9,F`（0 件）
- `py -m mypy src/systemone_pathfinder src/systemone_memory src/systemone_gate --ignore-missing-imports`（0 件）
- 外部依存遮断（`PIL`, `cv2`, `numpy`, `fitz`, `google` ブロック）下での全 unittest PASS
- 秘密情報・個人絶対パス・実 IP スキャン CLEAN
- `py -m build` + `py -m twine check dist/*` PASS（外部公開操作は人間承認待ちで停止）

---

## 3. 事後計画・残された課題・将来の拡張（フェーズ完了記録）

- **実施済み（`v0.10.1`）**:
  - 共通 MCP プロトコル基盤 `src/systemone_pathfinder/mcp_protocol.py` を新設し、4 つの MCP サーバー（`unified_mcp` / `pathfinder` / `memory` / `gate`）を統合。非 dict JSON・破損 JSON・未知通知の無停止耐性、プロトコルネゴシエーション（`2025-06-18` / `2025-03-26` / `2024-11-05`）、`structuredContent`＋`isError` 返却統一、`resources/list`・`resources/read` 及び `--ui-html` / `SYS1_UI_HTML_PATH` 経由のオプトイン MCP Apps UI メタデータ付与、プロファイルキャッシュを実装。
  - `capabilities.py` の Q3（マルチモーダル Decider × テキスト専用親 LLM、内部 VLM 未設定時）矛盾を `escalation_mode='none'` へ整合させ、プライベート LAN 検知＋`DECIDER_LOCAL_ONLY` 環境変数オーバーライドと `sys1 doctor` ガイドを追加。
  - MCP / CLI のチャネル分離により全 MCP 応答（`ux_summary` / `next_step_hint` / `undo_hint`）から CLI 専用フラグ・コマンドを一掃。`format_skipped_media_note` の状況別案内と JPEG 512px 長辺チェックを追加。
  - ネスト入力スキーマ 13 項目・`memory-hygiene/SKILL.md` 見出し順および `conditional_v010` 統一・`pyproject.toml` SPDX `license = "MIT"`・単一真実源 `0.10.1` を同期し、Release Parity Gate を再帰検査へ強化。
  - ローカル Python 環境へ `systemone-pathfinder 0.10.1` を editable 再インストールし、全 7 CLI バイナリ（`sys1.exe` 等）とユーザー PATH・ワークスペース `.env`（`DECIDER_LOCAL_ONLY=true`）を整備。
  - Antigravity 向け MCP Apps プラグイン（`~/.gemini/config/plugins/systemone/`）を構築・配置（`@modelcontextprotocol/ext-apps` 単一バンドル HTML `ui://systemone/app.html`、`aux_pane` / `global` エントリポイント、SVG ロゴ、4 スキル同梱、Antigravity ランゲージサーバー認識確認済み）。
- **次に行うべきこと（人間承認待ち）**:
  1. 今回の `v0.10.1` 変更の `git commit` / `git push` / タグ `v0.10.1` / PyPI・Official MCP Registry 公開の要否判断。
  2. ローカル PC の PATH へ `Python313\Scripts` を追加するか、Antigravity / MCP クライアント設定へ `sys1 mcp` を実登録する（LAN 上のローカルモデルを `local_only=True` にしたい場合は `.env` へ `DECIDER_LOCAL_ONLY=true` を追記）。
- **残された課題・将来の拡張計画**:
  1. **MCP Apps（インタラクティブ UI）対応**: 今回 `structuredContent` の土台が整ったため、次段階で Antigravity プラグイン（`ui://systemone/...` + `@modelcontextprotocol/ext-apps` 単一バンドル HTML）として「仕訳プレビュー承認表」「記憶 4 区分ダッシュボード」「Gatekeeper 審査カード」を対話 UI 化する選択肢がある（コア Python パッケージの外部依存ゼロは維持しつつプラグイン側へ分離）。
  2. **Phase C（実行安全 3 階層・RPFC 評価）**: `docs/45` §2.2 のワークスペース事前スナップショット Undo（Tier 2）および OS 権限分離（Tier 3）の設計・検証。
  3. **dev.to 未解決監査**: Keep-Only で残った 2 件の内訳監査（`docs/internal_external_feedback.md`）。
