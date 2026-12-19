# Repository Engineering & Release Parity Rules (`systemone-pathfinder`)

本リポジトリは「System 1 デシジョンモデルの研究（Papers 1–7+）」と「そのまま使えるプロダクト（外部依存ゼロ Python ライブラリ / 統一 CLI `sys1` / 統合 MCP `sys1 mcp` / 4 Agent Skills / 日英ドキュメント）」を**必ず同期して進化させる**ことを原則とする。

## 1. 絶対原則（研究が進んでもプロダクトを置き去りにしない）

新しい論文・実験・アルゴリズム改善を `src/` に実装したフェーズでは、**研究レポートや論文を書いて完了としてはならない**。リリース・コミット前に、以下の **Release Parity Checklist** をすべて満たし、`experiments/test_v091_release_parity.py` を含む全テストを PASS させること。

### Release Parity Checklist（全フェーズ必須）
1. **バージョン単一真実源の同期**:
   - `pyproject.toml`
   - `src/systemone_pathfinder/__init__.py` / `src/systemone_memory/__init__.py` / `src/systemone_gate/__init__.py`
   - `src/systemone_pathfinder/unified_mcp.py` / `mcp_server.py` / `src/systemone_memory/mcp_server.py` / `src/systemone_gate/mcp_server.py`（`SERVER_INFO["version"]`）
   - `src/systemone_pathfinder/capabilities.py`（`triage_safety` / `memory_hygiene` / `visual_search` の version と `tool_boundaries`）
   - 全 4 スキル（`.agents/skills/*/SKILL.md`）の見出し版表記
   - `README.md`, `README_ja.md`, `docs/USER_MANUAL_ja.md`, `docs/USER_MANUAL_en.md`
2. **MCP スキーマ & UX 整合（Glama TDQS 6 次元＋親切 UX）**:
   - 新設・変更したすべてのツールで `Purpose:` / `Inputs:` / `Outputs:` / `Constraints:` / `Errors:` / `Example:` と `annotations` を完備すること。
   - すべての `inputSchema.properties` に意味のある `description` を書くこと。
   - MCP ツールの `ux_summary` に CLI 専用フラグ（`--apply` 等）を混ぜないこと。
   - すべての書込み操作は既定 `dry_run=true`（非破壊プレビュー）＋ 1 コマンド Undo 対応を維持し、不可逆操作（`purge_memory` 等）のみ明示警告を付けること。
   - 専門用語（Conformal, λ, FAR, HodgeRank, SPRT 等）を一般利用者向けの第一報 `ux_summary` に出さないこと。
   - 「未校正だから保留しました」で終わらせず、利用者が迷わず次の一手（例: `memory_calibrate`, `gate_calibrate`）へ進める導線を用意すること。
3. **能力診断（`sys1 doctor` / `sys1_capabilities`）と設定テンプレート（`.env.example`）**:
   - 新機能・新安全契約・新環境変数を追加したら、必ず `capabilities.py`、`sys1_cli.py`（`sys1 doctor`）、および `.env.example` を同時更新すること。
4. **4 スキルと日英マニュアル・README**:
   - 4 つの `SKILL.md` には生の LaTeX（`$...$`）を使わず、プレーン表記と具体会話例で統一すること。
   - 機能追加・契約変更が既存マニュアルの冒頭注意書きや FAQ と矛盾しないか必ず確認すること。
   - 保証できること・できないこと（誠実性境界）と負の結果を隠さずに記載すること。

## 2. 品質ゲート（変更・リリース前に必ず全通過）

- `py -m unittest discover -s experiments -p "test_*.py" -q`（`test_v091_release_parity.py` を含む全件 PASS）
- `py -m pytest -q`
- `py -m ruff check src scripts --select E9,F`（0 件）
- `py -m mypy src/systemone_pathfinder src/systemone_memory src/systemone_gate --ignore-missing-imports`（0 件）
- 外部依存遮断（`PIL`, `cv2`, `numpy`, `fitz`, `google` ブロック）下での全 unittest PASS（コアは Python 3.10+ 標準ライブラリのみ、`dependencies = []` 維持）
- 秘密情報・個人絶対パス・実 IP・プロジェクト ID スキャン CLEAN
- `py -m build` + `py -m twine check dist/*` PASS
