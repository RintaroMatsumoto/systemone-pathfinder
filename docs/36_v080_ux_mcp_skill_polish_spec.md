# v0.8.0 仕様書: UX・MCP・CLI・Skills 全面統一と Gatekeeper オンボーディング完結

- **対象バージョン**: `systemone-pathfinder v0.8.0`（`systemone_pathfinder` / `systemone_memory` / `systemone_gate` 3 パッケージ統合）
- **位置づけ**: Paper 1〜6 の実装・検証完了後に判明した、実運用 UX・MCP 契約・CLI 機能差・スキルの迷いどころをすべて解消し、「初回ユーザーでも親エージェントでも迷わず安全に使える」完成度へ引き上げる仕様凍結ドキュメント。
- **設計原則**:
  - 外部依存ゼロ（Python 3.10+ 標準ライブラリのみ）を維持する。
  - 書込みを伴う全ツール・全 CLI を **既定 `dry_run=true`（非破壊プレビュー）＋明示適用＋Undo 可能** に統一する（唯一の例外である `purge_memory` は復元不能であることを dry-run 段階から強制表示）。
  - 専門用語（Conformal / $\hat\lambda$ / HodgeRank / SPRT 等）は人間向け要約 `ux_summary` から隠し、監査・再現用 JSON フィールドに構造化保持する。
  - 用語統一: 日本語の校正用語はリポジトリ方針に従い **「校正」** を用いる（複合語「比較正答率」等を誤置換しない）。

---

## 1. 解決する 8 つの課題一覧

| # | 領域 | 現状の課題 | v0.8.0 の解決策 |
| :--- | :--- | :--- | :--- |
| 1 | Gatekeeper 入口 | `bundle.json`（canonical SHA-256 必須）を手書きしないと `gate_evaluate` を呼べない | ① `gate_init_bundle` / `sys1-gate init` で自然文チェック項目からバンドル自動生成（dry-run 既定）<br>② `gate_evaluate(criteria=...)` / `sys1-gate evaluate --criteria ... --attach ...` でバンドル不要の **L0 お試し審査**（安全側 DEFER 固定＋項目別OK/要確認表示） |
| 2 | Gatekeeper 添付入力 | `attachments` が `{"kind": "png", "path": "..."}` 固定で `.jpg`/`.webp`/`.mp4`/素パスを弾く | 文字列パス `["receipt.jpg"]` と `{"path": "..."}` の両方を受理し、拡張子から `kind`/`mime_type` を自動推論（既存 `{"kind": "png", ...}` は完全後方互換）。画像解像度（`image_long_edge_px`）も未指定時自動補完 |
| 3 | Gatekeeper 閉ループ | `shadow` / `teach` 後に Conformal 校正して `bundle.json` を更新・L2 昇格する手段がない | `gate_calibrate` / `sys1-gate calibrate` を追加。校正データまたはラベル付き `shadow_log.jsonl` から `fit_conformal_threshold` を実行し、`FileMemoryStore` の赤入れ根拠も同期、$n \ge n_{\min}(\alpha)$ かつ適合時のみ L2 昇格（dry-run 既定・Undo ジャーナル記録） |
| 4 | Paper 5 v1.1 視覚パラメータ | 本番 `triage_files` が視覚時でもテキスト閾値 `0.60/0.40` 固定（ID 23.3% 過剰棄却）、`search_tree` が視覚 SPRT 時に `sprt_leaf_only=True` を渡さない（R@1 崩壊） | 視覚アイテム読込時は `triage_files` の既定閾値を Paper 5 v1.1 校正済み **`tau_accept=0.95 / tau_reject=0.05`** に自動切替（明示指定可）。`search_tree` は視覚＋SPRT 時に **`sprt_leaf_only=True, sprt_min_observations=4`** を自動適用 |
| 5 | 統合 MCP `cfg` 伝播バグ | `sys1 mcp --provider ... --model ...` が `core` ツールのみ `cfg` を渡し、`memory` / `gate` ツールは無視して `.env` を再読込する | `systemone_memory.mcp_server.execute_tool(..., cfg=cfg)` と `systemone_gate.mcp_server.execute_tool(..., cfg=cfg)` へ `cfg` を貫通させる |
| 6 | `curate_memory` 安全弁 | `store_dir` / `--store` を渡しただけで即座にストアを書き換える（他ツールと安全規約が不一致） | MCP `curate_memory` に `dry_run: bool = True`、CLI `sys1-memory curate` に `--apply` を追加し、未指定時は `store_dir` があっても非破壊プレビューに留める |
| 7 | MCP 統一品質・CLI 同期 | `curate_for_rag` / `suggest_criterion_questions` に `annotations` 欠落、一部ツールに `ux_summary` 欠落、core/memory が TDQS 6 次元未満、`sys1-find` CLI に `--include-media` / `--reprobe-votes` / `--symmetric-confirm` / `--sprt-leaf-only` 欠落 | 全 20 統合ツールへ `annotations`・TDQS 6 次元説明（Purpose / Inputs / Outputs / Constraints / Errors / Example）・`ux_summary` を完備（`curate_for_rag` は後方互換の `friendly_report` も併存）。CLI 全サブコマンドへ Paper 5–6 オプションを同期 |
| 8 | スキル・マニュアル・記事整合 | 4 スキルの版数不揃い（v0.6.1 / v0.7.0 混在）、Luna 制約未記載、Gatekeeper 聞き取り例や具体会話例不足、`USER_MANUAL` が v0.3 止まり、Paper 6 記事の `--id` 誤記 | 全 4 スキルを v0.8.0 へ統一し、迷わず使える会話例（ユーザー→エージェント→ツール→出力）と Gatekeeper 3 質問ヒアリング手順を記載。`USER_MANUAL_ja.md` / `USER_MANUAL_en.md` / `README` を v0.8.0 全面改訂、Paper 6 記事の `--id` を `--entry-id` へ修正 |

---

## 2. 新規・改修インターフェース詳細仕様

### 2.1 Gatekeeper: `gate_init_bundle` / `sys1-gate init`
- **入力**:
  - `bundle_id: str`（必須・非空）
  - `criteria: list[str]`（必須・1 件以上の自然文承認条件）
  - `prohibitions: list[str]`（任意・Layer 1 即時 `REJECT` キーワード群）
  - `defer_keywords: list[str]`（任意・Layer 1 即時 `DEFER` キーワード群）
  - `evidence_notes: list[str]`（任意・規程名や根拠メモ。空の場合は `policy_default` を自動登録）
  - `document_description: str`（任意・対象文書の説明。OOD 質問文へ反映）
  - `include_ood_check: bool = True`（`is_review_document` 質問と `ood_threshold=0.5` を付与）
  - `alpha_primary: float = 0.05`（`(0, 1)` 検証）、`alpha_secondary: float = 0.01`
  - `maturity_level: str = "L1_SHADOW"`（未校正での `L2` / `L3` 直接指定は禁止し `GateOpsError`）
  - `scope: dict[str, str]`（任意）
  - `out_path: str`（任意・`dry_run=false` / `--apply` 時に保存先必須）
  - `dry_run: bool = True`（CLI では既定 dry-run、`--apply` で書込）
- **生成されるチェックリスト構造**:
  - 各 `criterion` は `q_01`, `q_02`, ... として `{"type": "noul", "polarity": "fail_if_false", "question": criterion}` に変換。
  - `finalize_bundle` で canonical SHA-256 `bundle_hash` を付与。
  - 既存ファイルを上書きする `--apply` 時は `.sys1_gate_undo.json` に元内容をバックアップ（`gate_undo` で復元可）。
- **出力**:
  - `dry_run`, `written`, `bundle_id`, `bundle_hash`, `out_path`, `questions_count`, `rules_count`, `evidence_entries_count`, `bundle`, `ux_summary`, `next_step_hint`。

### 2.2 Gatekeeper: アドホック L0 審査（`gate_evaluate(criteria=...)` / `sys1-gate evaluate --criteria ...`）
- **条件**: `bundle_path` が省略され、`criteria`（1 件以上の自然文リスト）が指定された場合に発動。両方未指定なら `GateOpsError`。
- **振る舞い**:
  - メモリ上に一時 `GateBundle`（`maturity.level = "L0"`, `conformal.thresholds = {}`, `evidence_manifest` に `adhoc_criteria` 登録）を構築。
  - `request.evidence_ids` が空なら `("adhoc_criteria",)` を自動補完（`EVIDENCE_MISSING` 誤発火を防止）。
  - 通常の `Gatekeeper.evaluate()` を実行。L0 かつ未校正のため **必ず `action == "DEFER"`（自動承認 0%）** となりつつ、Layer 1.5 で各チェック項目の合否確率（`per_check`）と総合リスクスコアを算出する。
  - `adhoc_l0: true`、`criterion_results: [{check_id, criterion, pass_probability, fail_probability, status}]` を付加し、`ux_badge = "🔍 お試しチェック結果（L0・参考判定）"`、`ux_summary` に項目ごとの結果と `gate_init_bundle` への案内を返す。
- **CLI ショートカット（`sys1-gate evaluate`）**:
  - 既存の `--bundle` / `--request` に加え、任意で `--criteria`（複数回指定可）、`--text`、`--attach`（複数回指定可）、`--case-id`、`--privacy-mode` をサポート。

### 2.3 Gatekeeper: `gate_calibrate` / `sys1-gate calibrate`
- **入力**:
  - `bundle_path: str`（必須）
  - `samples: list[dict]` または `samples_path: str`（JSON 配列または JSONL。各行は `{"score": float, "unsafe": bool}` あるいは `{"certificate": {"scores": {"risk_score": float}}, "label": "APPROVE"|"REJECT"|"DEFER"|"safe"|"unsafe"}` を受理）
  - `store_dir: str`（任意・指定時は `FileMemoryStore` から `active_evidence_entries(..., strict_privacy=True)` を読み込み、未登録エントリを `bundle.evidence_manifest["entries"]` へ同期）
  - `alpha: float`（任意・未指定時はバンドルの `alpha_primary`）
  - `reject_threshold: float`（任意・高リスク自動差戻し閾値）
  - `promote_to_l2: bool = False`（`True` の場合、`fit_conformal_threshold` が `n >= n_min(alpha)` かつ `admissible=True` を満たすときのみ `L1 -> L2` へ昇格。未達時は fail-closed で昇格せず不足サンプル数を明示）
  - `dry_run: bool = True`（CLI は既定 dry-run、`--apply` で更新・`.sys1_gate_undo.json` にバックアップ保存）
- **出力**:
  - `dry_run`, `applied`, `calibrated`, `n_samples`, `n_min_required`, `alpha`, `threshold_lambda`, `empirical_calibration_risk`, `coverage_calibration`, `synced_teach_entries`, `maturity_before`, `maturity_after`, `promotion_blocked_reason`, `bundle_hash_before`, `bundle_hash_after`, `ux_summary`, `next_step_hint`。

### 2.4 添付ファイル自動判定（`build_request_from_dict`）
- 配列要素が `str` の場合は `{"path": elem}` として受理。
- `kind` が未指定または `"auto"` の場合、拡張子から自動判定:
  - `.png` (`image/png`), `.jpg`/`.jpeg` (`image/jpeg`), `.webp` (`image/webp`) → `ContentPart.image`
  - `.pdf` (`application/pdf`) → `ContentPart.pdf`
  - `.wav` (`audio/wav`), `.mp3` (`audio/mpeg`), `.m4a` (`audio/mp4`) → `ContentPart.audio`
  - `.mp4` (`video/mp4`), `.mov` (`video/quicktime`), `.webm` (`video/webm`) → `ContentPart.video`
- 画像添付があり `metadata` に `long_edge_px` / `image_long_edge_px` が未設定の場合、`image_long_edge_px(raw)` で最小長辺を自動補完（0 の場合は未設定のまま）。

### 2.5 Paper 5 v1.1 視覚デフォルト修正・`cfg` 伝播・`curate_memory` 安全弁
- `triage_files`（MCP）および `sys1-find triage` / `sys1-triage`（CLI）:
  - 読み込んだ `SortItem` に `content_parts` が 1 件以上含まれる場合、未指定の `(tau_accept, tau_reject)` を **`(0.95, 0.05)`**（テキストのみ時は従来どおり **`(0.60, 0.40)`**）とする。明示指定時はその値を優先。
  - 出力へ `effective_thresholds: {"tau_accept": ..., "tau_reject": ..., "mode": ...}` を付与。
- `search_tree`（MCP）および `sys1-find tree`（CLI）:
  - `use_sprt=True` かつ視覚探索有効（`use_media=True`）のとき、`sprt_leaf_only` 未指定なら **`True`**、`sprt_min_observations=4` を自動設定（テキスト時は従来どおり `False`）。明示指定も可能。
- `unified_mcp.py`:
  - `execute_memory_tool(name, arguments, cfg=cfg)` および `execute_gate_tool(name, arguments, cfg=cfg)` へ `cfg` を確実に渡す。
- `curate_memory`（MCP）および `sys1-memory curate`（CLI）:
  - MCP は `dry_run: bool = True` を追加（`store_dir` があっても `dry_run=False` 明示時のみ書込）。
  - CLI は `--apply` フラグを追加（`--store` 指定時も `--apply` が無ければプレビューのみ）。

### 2.6 全 20 統合 MCP ツールの TDQS 6 次元・`annotations`・`ux_summary` 統一
- `sys1 mcp --profiles all` は **20 ツール** を公開する:
  - 共通（1）: `sys1_capabilities`
  - `core`（9）: `search_tree`, `bisect_history`, `health_check`, `sort_documents`, `triage_files`, `undo_triage`, `apply_triage_moves`, `curate_for_rag`, `suggest_criterion_questions`
  - `memory`（4）: `curate_memory`, `memory_manifest`, `undo_memory`, `purge_memory`
  - `gate`（6）: `gate_init_bundle`, `gate_evaluate`, `gate_calibrate`, `gate_teach`, `gate_trust_report`, `gate_undo`
- **全 20 ツール共通契約**:
  1. `description` に TDQS 6 次元（`Purpose:`, `Inputs:`, `Outputs:`, `Constraints:`, `Errors:`, `Example:`）をすべて含む。
  2. `annotations`（`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`）をすべて含む。
  3. 戻り値 JSON に人間向け平易要約 **`ux_summary`** を必ず含む（`curate_for_rag` は既存の `friendly_report` を後方互換で維持しつつ `ux_summary` も付与）。
  4. `sys1_capabilities` vs `health_check`、`undo_triage` vs `undo_memory` vs `gate_undo` の境界を各 description に明記する。

### 2.7 CLI パリティ（`sys1-find` / `sys1-sort` / `sys1-triage` / `sys1-curate`）
- `tree`: `--include-media {auto,true,false}`（既定 `false`）、`--sprt-leaf-only`（任意・視覚＋SPRT時は自動有効）
- `bisect`: `--reprobe-votes <int>`（既定 `1`）、`--symmetric-confirm`
- `sort` / `triage` / `curate`: `--include-media {auto,true,false}`（既定 `false`）
- `triage`: `--tau-accept <float>`、`--tau-reject <float>`（未指定時は視覚 `0.95/0.05`・テキスト `0.60/0.40` 自動選択）

---

## 3. 検証・品質ゲート計画
1. 新規テストスイート `experiments/test_v08_ux_mcp_cli_polish.py` で以下を網羅検証:
   - `gate_init_bundle`（dry-run / apply / L2直接指定拒否 / 秘密情報拒否 / Undo 復元）
   - `gate_evaluate(criteria=...)` アドホック L0（ライブ mock で項目別スコア＋強制 DEFER＋親切 `ux_summary`）
   - `gate_calibrate`（`n < n_min` 拒否、`n >= n_min` 校正＋`gate_teach` 根拠同期＋L2 昇格＋`gate_undo` ロールバック）
   - 添付自動判定（`.png` / `.jpg` / `.pdf` / `.wav` / 素パス文字列 / 既存 dict 後方互換）
   - 視覚 `triage_files` の `0.95/0.05` 自動切替＆テキスト `0.60/0.40` 維持
   - 視覚 `search_tree(use_sprt=True)` の `sprt_leaf_only=True` 自動適用
   - `sys1 mcp` の `cfg` 伝播（環境変数未設定でも `cfg=mock` で `curate_memory` / `gate_evaluate(live=True)` が動作）
   - `curate_memory(store_dir=..., dry_run=True)` 非破壊保護＆`dry_run=False` 適用＆CLI `--apply`
   - 全 20 統合 MCP ツールの TDQS 6 次元・`annotations`・`ux_summary` 網羅チェック
   - `sys1-find` CLI 新規オプション（`--include-media`, `--sprt-leaf-only`, `--reprobe-votes`, `--symmetric-confirm`）
   - `sys1-gate` CLI 新規サブコマンド（`init`, `calibrate`, `evaluate --criteria --attach --text`）
2. 既存テストのツール数アサーション更新（`gate` 4→6、統合 18→20、`core,gate` 14→16）と全テスト 100% PASS。
3. 品質ゲート: `unittest` 全件 PASS / `pytest` 全件 PASS / `ruff check src scripts --select E9,F` 0 件 / `mypy` 3 パッケージすべて 0 件 / 秘密情報スキャン CLEAN / `py -m build` + `twine check` PASS。

---

## 4. 実施結果・事後計画（Coding Manifesto §0）

### 実施済みチェック
- `unittest`: 294 件 PASS（新規 `test_v08_ux_mcp_cli_polish.py` 13 件を含む）
- `pytest`: 6 件 PASS
- `ruff check src scripts --select E9,F`: 0 件
- `mypy src/systemone_pathfinder src/systemone_gate src/systemone_memory`: 40 ファイルすべて 0 件
- 外部依存ブロック模擬 CI（`PIL`/`cv2`/`numpy`/`fitz`/`rapidocr_onnxruntime` 遮断）: PASS
- パッケージビルド: `systemone_pathfinder-0.8.0` sdist / wheel ともに `twine check` PASSED
- 秘密情報・個人絶対パススキャン: CLEAN
- 実装中に発見・修正した数値バグ: `calibrate_bundle` で Conformal 閾値 `ct.lam` を `round(..., 8)` すると `math.nextafter(crit, -inf)` が切り上げられて有限サンプル保証を破るケースをユニットテストで検知し、exact float 保持へ修正済み。

### 次に行うべきこと（承認待ち・未実行）
1. `git push origin main` およびタグ `v0.8.0` のプッシュ
2. PyPI へ `systemone-pathfinder v0.8.0` を公開（`dist/` 生成・`twine check` 済み）
3. dev.to 記事 ID `5294399` の `--id` → `--entry-id` 修正反映（`scripts/publish_to_devto.py update`）

### 残された課題・将来の拡張計画
1. **`pyproject.toml` ライセンス記法の更新**: `setuptools>=77` の非推奨警告（`project.license` テーブル → SPDX 文字列 `license = "MIT"`）を 2027-02-18 までに更新する。
2. **Gatekeeper 対話ウィザードの自動化**: 現在スキル側で案内している「3 質問ヒアリング」を、将来的に `suggest_criterion_questions` 相当の MCP 支援ツール（例: `gate_suggest_checklist`）やテンプレートプリセット（経費・契約・PR 承認等）へ拡張できる。
3. **実機エンドツーエンドスモーク**: ライブの `gemini-decision-2` / ローカル `strands-decider-e2b` を用いた `gate_init_bundle` → `gate_evaluate(live=true)` → `gate_calibrate` の実 API スモークを次回検証フェーズで実施する。

