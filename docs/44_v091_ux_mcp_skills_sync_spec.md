# 44. `v0.9.1` UX・MCP・Skills・Docs 総仕上げ＆リリース整合ガード仕様

- **作成日**: 2026-12-19
- **対象バージョン**: `systemone-pathfinder v0.9.1`（外部依存ゼロ・Python 3.10+ 標準ライブラリのみ）
- **目的**:
  1. `v0.9.0` 公開後の横断監査で検出した UX・MCP・Skills・CLI・ドキュメントの 10 件の綻びを漏れなく解消し、「研究で終わらず、すぐ安全に使える道具」として完成度を引き上げる。
  2. 今後の研究フェーズ（Paper 8 / `v0.10.0` 以降）で MCP・Skills・CLI・ドキュメントが二度と置き去りにならないよう、**自動テスト（Release Parity Gate）** と **リポジトリ永続ルール（`AGENTS.md`）** を構造的に組み込む。
- **非対象（不変）**: Paper 7 の一次評価データ・凍結設定・Zenodo 公開物・Rev.2 検証結論には一切変更を加えない。

---

## 1. 監査で検出した 10 課題と解決仕様

| # | 領域 | 検出した課題 | `v0.9.1` での解決仕様 |
| :---: | :--- | :--- | :--- |
| 1 | 記憶校正 UX | L0 が「確認データがあと 19 件必要」と案内するのに、`calibration.json` を作る CLI/MCP/雛形が無い | 疎結合モジュール `src/systemone_memory/calibrate.py` を新設。`sys1-memory calibrate` と MCP `memory_calibrate`（統合 MCP 21 ツール目）を提供。プレビュー済みマニフェストから未ラベル確認シート出力（`--template-out`）、ラベル付き確認データからの自動 `scoring_spec_hash` 刻印＋Conformal 校正（既定 `dry_run=true`、`--apply`/`dry_run=false` で保存）を実現 |
| 2 | Memory MCP | `curate_memory` の `inputSchema.properties.policy.default` が旧 `DEFAULT_POLICY`（durable バイアス）。`description` に `max_archive_risk` 欠落＆2,625 文字と肥大 | `policy` から旧 `default` を削除（省略時はモード別既定ポリシーを自動選択）。`description` を 1,500 字前後へ整理し `max_archive_risk` と `memory_calibrate` を明記 |
| 3 | Triage MCP UX | `triage_files(apply=false)` の MCP 返却 `ux_summary` が CLI 用文面「`--apply` を付けて実行」を出し、`apply` 引数説明にも旧文言が残存 | `format_filing_plan_friendly(..., channel="cli"\|"mcp")` を追加（既定 `"cli"` で後方互換）。MCP は `channel="mcp"` で `apply_triage_moves`＋`undo_triage` を案内。`apply` 引数説明を `UNPREVIEWED_APPLY_DISABLED` 既定拒否と整合 |
| 4 | 能力診断 | `capabilities.py` の `tool_boundaries` が `v0.6.0`/`v0.7.0` 時代のまま。`sys1 doctor` に条件付き記憶と単回トークンが出ない | `tool_boundaries` 全 4 項目を `v0.9.1` へ更新。`memory_hygiene` に `conditional_curation`, `default_policy_mode`, `default_max_archive_risk`, `memory_calibrate` を追加。`triage_safety` セクションを新設し `sys1 doctor` 出力へ 1 行表示 |
| 5 | Agent Skills | 4 スキルの版が `v0.8.0` / `v0.9.0` 混在、生 LaTeX 残存、`memory-hygiene` に会話例が重複、`decision-organizer` の視覚閾値版表記ズレ | 4 スキルすべて `v0.9.1`・21 ツール統合 MCP・プレーンテキスト数式表記へ統一。`memory-hygiene` の重複を整理し `memory_calibrate` の L0→L1 手順を追加 |
| 6 | 設定例 | `.env.example` が `v0.4.0` 時代のまま（`gemini-decision-2`, `DECIDER_MODALITIES`, `GATE_SYSTEM2_*`, `SYS1_PLAN_TOKEN_*` 不在） | `.env.example` を `v0.9.1` フル対応へ更新（全環境変数に日本語コメント付き、秘密値は空／プレースホルダのみ） |
| 7 | Gate MCP UX | `gate_teach` の 3 引数（`topic`, `sensitivity`, `supersedes`）に `description` 欠落。`gate_evaluate` L0 で `ux_badge` と `ux_summary` 先頭が重複 | 3 引数へ `description` を追記。L0 `ux_badge` を `🔍 お試しチェック（L0）` に整理し重複感を解消 |
| 8 | マニュアル | `USER_MANUAL_ja.md` / `en.md` 冒頭に `MCP: apply=true` の古い記述。`USER_MANUAL_ja.md` 末尾 FAQ（317 行目）が回答欠落。用語集に新用語不足 | 冒頭記述を `apply_triage_moves(plan_token=...)` へ整合。末尾 FAQ 修復＋L0 保留 FAQ 追記。`sys1-memory calibrate` レシピと用語（Plan-Bound トークン / TOCTOU / 安全床）を日英両マニュアルへ追加 |
| 9 | 統一 CLI | 7 コマンド並立で初見に分かりにくい（`sys1` は `doctor`/`mcp` のみ） | `sys1 find / sort / triage / curate / undo / memory / gate` のパススルーサブコマンドを `sys1_cli.py` へ追加（既存 6 コマンドは 100% 後方互換維持） |
| 10 | README | 機能表の 1 セルが長大で初見 30 秒で全体像を掴みにくい | 日英 README の機能表を簡潔な 1〜2 行要点へ整理し、詳細契約・21 ツール・`sys1` 統一 CLI・`memory_calibrate` を分かりやすく配置 |

---

## 2. `memory_calibrate` 詳細設計（`src/systemone_memory/calibrate.py`）

### 2.1 ユーザーフロー（L0 → 確認シート → L1 校正）
1. **ステップ 1（L0 プレビュー）**: `sys1-memory curate --dir ./memory --out-manifest ./manifest.json`（または MCP `curate_memory`）。
   - 未校正 L0 のため自動アーカイブは 0 件、候補は `keep + needs_review=True` かつ `supersession_score` 付きでマニフェストに出力される。
2. **ステップ 2（確認シート作成・任意）**: `sys1-memory calibrate --manifest ./manifest.json --template-out ./review_labels.json`
   - マニフェスト中の `supersession_score` を持つ候補から `[{"id": "...", "risk_score": 0.12, "still_valid": null, "hint": "..."}]` を出力。ユーザーは「残すべきなら `true`、古い版なら `false`」を埋めるだけ。
3. **ステップ 3（校正プレビュー → 適用）**:
   - `sys1-memory calibrate --manifest ./manifest.json --labels ./review_labels.json --out ./calibration.json`（既定 dry-run）
   - 問題なければ `--apply`（MCP は `dry_run=false`）で `calibration.json`（`schema_version="1"`, `alpha`, `scoring_spec_hash`, `records`）を原子的書き込みで保存。
   - `records`（`[{id, risk_score, still_valid}]`）または `records_path` を直接渡すショートカットにも対応（`scoring_spec_hash` 未指定時は `manifest_path` の `stats.conformal.scoring_spec_hash`、または現在のクライアント設定から自動算出）。
4. **安全規則（Fail-Closed）**:
   - ラベル済み件数が `n_min(α)`（α=0.05 なら 19 件）未満、または閾値不成立（`admissible=False`）の場合、`apply=True` でも L1 有効とは主張せず、不足件数（`samples_needed`）と平易な `ux_summary` を返す（`--allow-partial` を付けない限りファイル書込みも行わない Fail-Closed 設計）。
   - 既存ファイルの上書き時は `.bak` ではなく原子的置換＋任意 Undo 情報を返す。

---

## 3. 研究とプロダクトの自動同期ガード（置き去り防止機構）

### 3.1 リポジトリ永続ルール（`AGENTS.md`）
リポジトリ直下に `AGENTS.md` を設置し、今後のすべてのセッション・エージェントに対して以下を義務付ける：
- 研究成果・新機能を `src/` に実装したフェーズでは、リリース・コミット前に必ず「**Release Parity Checklist**（MCP スキーマ・`ux_summary`・`capabilities.py` / `sys1 doctor`・全 4 `SKILL.md`・`.env.example`・`USER_MANUAL_{ja,en}.md`・`README{_ja,}.md`）」を同期し、`experiments/test_v091_release_parity.py` を PASS させること。

### 3.2 自動テスト（`experiments/test_v091_release_parity.py`）
通常の `unittest` / `pytest` に組み込み、以下を自動検証する：
1. バージョン単一真実源：`pyproject.toml` == 3 パッケージ `__version__` == 全 MCP `SERVER_INFO["version"]` == `capabilities.py` バージョン == 4 つの `SKILL.md` 見出し == `README.md` / `README_ja.md` / `USER_MANUAL_{ja,en}.md` 見出し。
2. 全 21 MCP ツールで TDQS 6 次元完備、`annotations` 完備、全引数に `description` 完備、`curate_memory` に旧 `policy.default` がないこと、`triage_files` MCP の `ux_summary` に `--apply` が混入しないこと。
3. 4 スキルに生の LaTeX `$...$` や重複会話見出しがないこと。
4. `.env.example` に必須の現行環境変数が揃っていること。
5. `USER_MANUAL_ja.md` / `USER_MANUAL_en.md` の FAQ 回答が途中で切れていないこと、および `sys1` 統一 CLI の全サブコマンドが正常にヘルプ・ルーティングできること。
