# 38. v0.8.1 Plan-Bound Single-Use Token 契約仕様（Phase A / dev.to フィードバック回収）

- **作成日**: 2026-12-19
- **対象バージョン**: `systemone-pathfinder v0.8.1`（`systemone_pathfinder` / `systemone_memory` / `systemone_gate` 同梱パッケージ）
- **位置づけ**: [37_feedback_driven_roadmap.md](37_feedback_driven_roadmap.md) §3 Phase A の詳細仕様（実装前に凍結）
- **関連**: `src/systemone_pathfinder/plan_tokens.py`（新規）、`src/systemone_pathfinder/ux_ops.py`、`src/systemone_pathfinder/mcp_server.py`、`src/systemone_pathfinder/cli.py`、`src/systemone_pathfinder/decision_filing.py`、`experiments/test_v081_plan_token_security.py`

---

## 0. 北極星とスコープ

### 0.1 解決する実務課題（dev.to フィードバック）

`triage_files(apply=false)` のプレビューと `apply_triage_moves` の適用が独立しており、① プレビュー後に別の移動先へ差し替えても適用できてしまう、② `triage_files(apply=true)` がプレビューなしの裏口として残っている、③ プレビューから適用までの間にファイル内容・シンボリックリンク・移動先ディレクトリが変わる TOCTOU を検知できない、という実行安全上の穴があった。v0.8.1 は **プレビュー時に固定した指紋へ適用を束縛する単回トークン契約** を追加し、MCP / CLI / Undo ジャーナルを同一経路へ統一する。

### 0.2 高水準の設計原則

1. **非破壊プレビュー既定**を維持する（`triage_files` の既定は `apply=false`）。
2. **Fail-Closed**: トークン検証・計画照合・TOCTOU 再検証のいずれかに失敗したら、**1 ファイルも移動せず** 明示エラーコード付き JSON を返す。
3. **同一指紋・同一 Undo 経路**: MCP の承認済み適用、MCP オプトインの一括適用、CLI `--apply` はすべて同じ指紋計算・トークン検証・ジャーナル記録を通す。
4. **誠実な保証境界**: MCP 契約が保証する範囲と、ホスト側（MCP Elicitation / 承認 UI / OS 権限分離 / スナップショット）の責務を混同しない（§1）。

### 0.3 In-Scope / Out-of-Scope

- **In-Scope**:
  - `src/systemone_pathfinder/plan_tokens.py`（標準ライブラリのみの純粋トークンモジュール）
  - `ux_ops.py` のファイル指紋計算、トークン付き適用、TOCTOU 再検証、Undo ジャーナルへの `plan_hash` 記録
  - `decision_filing.py` の `FilingAction.candidate_folder_ids`（後方互換の任意フィールド）による曖昧候補の保持
  - MCP `triage_files` / `apply_triage_moves` の契約・スキーマ・description 更新
  - CLI `sys1-triage --apply` の同一経路化（新オプションは最小限）
  - バージョン `0.8.1` 同期、スキル・マニュアル・README 更新
  - 敵対的テスト `experiments/test_v081_plan_token_security.py` と既存テスト整合
- **Out-of-Scope（本フェーズでは実装しない）**:
  - ホスト側 MCP Elicitation / 承認 UI による人間承認の暗号学的証明
  - OS 権限分離・ワークスペース丸ごとの事前スナップショット / CoW によるシェル迂回の物理的阻止（Phase C）
  - 複数プロセス間・再起動をまたぐトークン永続化（トークンは単一 MCP サーバープロセスのメモリ内で完結）
  - 記憶キュレーションの条件付き Conformal 化（Phase B / v0.9.0）

---

## 1. 保証境界（誠実性ルール）

### 1.1 MCP トークン契約が構造的に保証すること

1. **Plan Integrity / Anti-Substitution**: `triage_files(apply=false)` が返した `plan_token` に束縛された指紋集合の外にある `(src_real, dst_dir_real)` への移動は `PLAN_MISMATCH` で拒否される。
2. **部分集合適用の許可**: `ready_to_apply_moves` の一部だけを承認して適用できる（未承認の移動は実行されない）。
3. **Open-Set 保護**: `reject_open_set` に分類されたファイルはプレビュー計画に許可先を持たないため、混入指定は `PLAN_MISMATCH` になる。
4. **曖昧候補の範囲制限**: プレビューで `ambiguous` だったファイルは、そのときに提示した上位候補フォルダ（`FolderTreeAdapter` が解決した既存ディレクトリ）の範囲内のみ許可される。任意フォルダへの差し替えは `PLAN_MISMATCH`。
5. **Anti-Replay**: トークンは単回使用。2 回目以降は `TOKEN_REUSED`。適用開始前に原子的に消費済みマークを付ける。
6. **有効期限**: 既定 TTL 900 秒（環境変数 `SYS1_PLAN_TOKEN_TTL_SEC` で変更可能、0 以上）。期限超過は `TOKEN_EXPIRED`。
7. **改ざん検知**: サーバープロセス内の `secrets.token_bytes(32)` による HMAC-SHA256 署名。署名不一致・未知トークン・ペイロード改ざんは `TOKEN_INVALID`。
8. **File-TOCTOU 検知（プレビュー〜適用直前）**: 適用直前に `src` の `realpath`・SHA-256・サイズ・`mtime_ns`・`lstat` によるシンボリックリンク判定を再計算し、プレビュー時の指紋と一致しなければ `TOCTOU_MODIFIED`。移動先ディレクトリの消失・非ディレクトリ化・シンボリックリンク先変更は `DESTINATION_INVALID`。
9. **未プレビュー適用の抑止**: MCP `triage_files(apply=true)` は既定で `UNPREVIEWED_APPLY_DISABLED` を返し、モデル呼び出しもファイル移動も行わない。`SYS1_ALLOW_UNPREVIEWED_APPLY=1` の明示オプトイン時のみ、同一の指紋・トークン・Undo 経路を通して適用する。
10. **0 回モデル呼び出し適用＋1 コマンド Undo**: `apply_triage_moves` はモデル API を呼ばず、既存 `.sys1_undo_log.json` に `plan_hash` 付きで記録し、`undo_triage` で完全復元できる。

### 1.2 MCP トークン契約では保証できないこと（ホスト / OS 層の責務）

- **人間承認の暗号学的証明（Human Consent）**: トークンはサーバーが発行する**計画の完全性**を束縛するものであり、「ユーザーが承認した」ことの証明ではない。LLM エージェントがツール戻り値の `plan_token` を受け取り、ユーザー未確認のまま `apply_triage_moves` へ渡す自己承認は、**ホスト側 MCP Elicitation / 承認 UI の署名・確認フロー**で防ぐ必要がある。
- **シェル迂回の物理的阻止**: エージェントが `Move-Item` / `mv` / `python -c` 等で直接ファイルを操作する経路は、この MCP 契約の外である。物理的に防ぐには **OS 権限分離またはワークスペース事前スナップショット / CoW** が必要（Phase C）。
- **最終検証と OS rename の間の極小競合**: 適用直前の再照合でプレビュー後の改変は検知できるが、再照合完了から `shutil.move` 実行までの不可避なマイクロ秒の窓をゼロにはできない（完全な原子性にはディレクトリロックやスナップショットが必要）。

---

## 2. データ構造

### 2.1 ファイル指紋（MoveFingerprint）

`ux_ops.fingerprint_move(src, dst_dir) -> dict[str, Any]` が計算する canonical 辞書。トークン内の `approved_ready_moves` / `ambiguous_allowed_targets` の各要素になる。

| フィールド | 型 | 説明 |
| :--- | :--- | :--- |
| `src_path` | str | プレビュー時の移動元の字句的絶対パス（`os.path.abspath`）。Undo の復元先・適用対象に使う（シンボリックリンク自体を動かす挙動を保持） |
| `src_real` | str | `str(Path(src).resolve(strict=True))`。実体の正規化パス |
| `src_sha256` | str | 実体ファイル内容の SHA-256（16 進 64 文字） |
| `src_size` | int | 読み取ったバイト長（= 実体サイズ） |
| `src_mtime_ns` | int | 実体ファイルの `st_mtime_ns`（`os.stat` = シンボリックリンク追従） |
| `is_symlink` | bool | 移動元パスの `lstat` で `stat.S_ISLNK` を判定した結果 |
| `dst_dir_path` | str | プレビュー時の移動先の字句的絶対パス（`os.path.abspath`）。`DESTINATION_INVALID` と `PLAN_MISMATCH` の区別に使う |
| `dst_dir_real` | str | `str(Path(dst_dir).resolve(strict=True))`。存在するディレクトリであることを検証済み |

- `src_path` / `dst_dir_path` は canonical 照合の主キーではなく、**TOCTOU 事由の判定と Undo 復元先の保持**のために含める。移動可否の同一性は仕様の要求どおり `(src_real, dst_dir_real)` と上記内容指紋で判定する。
- 値はすべて JSON シリアライズ可能なプリミティブ。キー順は canonical JSON（`sort_keys=True`, `separators=(",", ":")`, `ensure_ascii=False`）で固定する。

### 2.2 PlanPayload（トークンに署名される内容）

```json
{
  "version": "1",
  "plan_id": "pln_<hex>",
  "nonce": "<32 hex chars = 128-bit>",
  "issued_at_utc": "YYYY-MM-DDTHH:MM:SSZ",
  "expires_at_utc": "YYYY-MM-DDTHH:MM:SSZ",
  "issued_at_epoch": 1790000000.0,
  "expires_at_epoch": 1790000900.0,
  "ttl_sec": 900.0,
  "approved_ready_moves": [MoveFingerprint, ...],
  "ambiguous_allowed_targets": [MoveFingerprint, ...]
}
```

- `approved_ready_moves`: `assign` 候補のうち指紋計算できたもの。順序は `FilingPlan.actions` 順。
- `ambiguous_allowed_targets`: `ambiguous` 候補の各ファイル × プレビューで提示した上位候補フォルダの `MoveFingerprint`。
- `plan_id`: `pln_` + `secrets.token_hex(12)`（表示・監査用）。
- `nonce`: `secrets.token_hex(16)`（128-bit、単回消費ストアのキー）。
- `plan_hash`: 上記 `PlanPayload` の canonical JSON を SHA-256 した 16 進 64 文字。`plan_hash` 自体は payload に含めず、発行結果・署名対象エンベロープ・Undo ジャーナルへ記録する。

### 2.3 トークン文字列と署名

- ワイヤ形式: `s1pt1.<base64url_nopad(canonical_payload_json)>.<base64url_nopad(hmac_sha256)>`
- 署名対象: `b"s1pt1." + payload_b64_ascii`（ドメイン分離のため接頭辞を含める）。
- HMAC 鍵: モジュールインポート時に 1 度だけ生成する `secrets.token_bytes(32)` のプロセス内秘密鍵。環境変数・ファイル・ログへは出さない。
- 署名比較は `hmac.compare_digest`。
- リプレイ防止ストア: モジュール内スレッド安全な辞書 `_ISSUED[nonce]` に `plan_id`, `plan_hash`, `expires_at_epoch`, `consumed_at_epoch`, `token_digest`（トークン文字列の SHA-256）を保持。`verify_plan_token` は署名・ストア照合・期限・未消費を確認し、`consume_plan_token` はロック内で未消費を再確認して `consumed_at_epoch` を設定する（競合時は後勝ちせず `TOKEN_REUSED`）。期限切れ・消費済みエントリは機会的に掃除するが、照合に必要な間は残す。

### 2.4 発行結果（IssuedPlanToken）

| フィールド | 型 | 説明 |
| :--- | :--- | :--- |
| `token` | str | 署名付きトークン文字列 |
| `plan_id` | str | プラン識別子 |
| `plan_hash` | str | canonical payload の SHA-256 |
| `issued_at_utc` | str | ISO 8601 UTC（`Z` 終端） |
| `expires_at_utc` | str | ISO 8601 UTC（`Z` 終端） |
| `ttl_sec` | float | 実効 TTL 秒 |

### 2.5 エラーコードと HTTP 風分類（MCP は例外ではなく構造化 JSON を返す）

`plan_tokens.PlanTokenError(code, message, details)` を定義する。

| コード | 発生条件 | ファイル移動 | 主な詳細 |
| :--- | :--- | :---: | :--- |
| `UNPREVIEWED_APPLY_DISABLED` | MCP `triage_files(apply=true)` で `SYS1_ALLOW_UNPREVIEWED_APPLY != "1"` | 0 件 | プレビュー→`apply_triage_moves` への誘導 |
| `TOKEN_REQUIRED` | `apply_triage_moves` の `plan_token` 欠落・空・非文字列 | 0 件 | `plan_token` を必須とする案内 |
| `TOKEN_INVALID` | 形式不正・署名不一致・改ざん・未知/未発行トークン | 0 件 | 再プレビューを促す |
| `TOKEN_EXPIRED` | `now >= expires_at_epoch`（境界は期限切れ扱い） | 0 件 | 再プレビューを促す |
| `TOKEN_REUSED` | すでに消費済み（単回使用） | 0 件 | 再プレビューを促す |
| `PLAN_MISMATCH` | 要求 `moves` が許可指紋集合（ready / ambiguous 候補範囲）に無い、`reject_open_set` 混入、重複・不正形式、任意パス差し替え | 0 件 | 不許可の要求一覧（秘密なし） |
| `TOCTOU_MODIFIED` | 適用直前の `src` 指紋（realpath/SHA-256/size/mtime_ns/is_symlink）不一致、消失 | 0 件 | 対象パスと不一致フィールド |
| `DESTINATION_INVALID` | プレビュー済み移動先パスが消失・非ディレクトリ・symlink 先変更 | 0 件 | 対象 `dst_dir` |

- 処理順序: ①`plan_token` 必須チェック → ②署名・ストア・期限・未消費チェック → ③要求 `moves` の形式・部分集合・曖昧範囲照合 → ④`src` TOCTOU 再検証 → ⑤移動先妥当性検証 → ⑥原子的消費 → ⑦`apply_explicit_moves` 実行 → ⑧Undo ジャーナル追記。
- ③〜⑤のいずれかで失敗した場合、⑥は実行しない（トークンは未消費のまま。修正して再試行可能。ただし失敗後は要件上再プレビューを推奨）。⑥以降の適用で個別ファイルの OSError が起きても、トークンは消費済みで再利用不可。
- 失敗時の MCP 戻り値は例外を JSON-RPC error にせず、通常のツール結果 JSON として返す（`applied=false`, `ok=false`, `moved_count=0`, `error_code`, `error`, `errors`, `ux_summary`, `next_step_hint` を含む）。`plan` は `[]`。

---

## 3. 操作契約

### 3.1 MCP `triage_files`

#### `apply=false`（既定・非破壊プレビュー）

既存の `FilingPlan.to_dict()` 出力に加えて以下を返す：

| フィールド | 型 | 説明 |
| :--- | :--- | :--- |
| `plan_token` | str | 署名付き単回トークン |
| `plan_hash` | str | canonical payload の SHA-256 |
| `plan_expires_at_utc` | str | ISO 8601 UTC |
| `plan_id` | str | プラン識別子（任意の監査補助） |
| `ready_to_apply_moves` | list[{src, dst_dir}] | トークンに束縛された `assign` 候補（部分集合適用可） |
| `ambiguous_candidate_moves` | list[{src, dst_dir}] | 曖昧候補ファイルごとの、プレビューで提示した上位候補フォルダ一覧。この範囲内のみ追加適用可 |

- `plan` の各要素には任意で `candidate_folders`（list[str]）を含める（`ambiguous` 時の上位候補）。既存の `plan` 要素キー（`item_id`, `rank_or_folder`, `status`）は維持する。
- トークンは毎回新規発行する（同一プレビュー再実行でも別トークン）。TTL は発行時の `SYS1_PLAN_TOKEN_TTL_SEC`（未設定 900 秒）。

#### `apply=true`

- 既定は `error_code="UNPREVIEWED_APPLY_DISABLED"` を返し、**triage のモデル呼び出しもファイル移動も行わない**。`ux_summary` と `next_step_hint` で `apply=false` プレビュー → `apply_triage_moves(plan_token=...)` を案内する。
- `SYS1_ALLOW_UNPREVIEWED_APPLY=1` の場合のみ許可。内部でプレビューと同じ FilingPlan 生成 → 指紋計算 → トークン発行 → `apply_triage_moves_with_token` と同一の検証・消費・適用・ジャーナル経路を実行する（`ambiguous` / `reject_open_set` は自動移動しない）。応答には `applied=true`, `transaction`（`plan_hash` を含む）を返す。

### 3.2 MCP `apply_triage_moves`

- **入力**:
  - `moves`（必須）: `[{src: <str>, dst_dir: <str>}, ...]`。`ready_to_apply_moves` の部分集合、または `ambiguous` の場合は `ambiguous_candidate_moves` に提示された `(src, dst_dir)` のいずれか。重複・空パス・不正型は `PLAN_MISMATCH`。
  - `plan_token`（必須）: `triage_files(apply=false)` が返した署名付きトークン。
  - `journal_path`（任意、既定 `.sys1_undo_log.json`）。
- **出力（成功）**: 既存フィールド（`schema_version`, `task_type`, `applied`, `transaction_id`, `moved_count`, `skipped_count`, `errors`, `plan`, `ux_summary`, `next_step_hint`）に加え、`ok: true`, `plan_hash`, `plan_id`, `journal_path`。`plan` は `{"item_id": <実際の src>, "rank_or_folder": <実際の dst>, "status": "moved"}` の列。
- **出力（失敗）**: 上記の共通エラー形状。`error_code` は §2.5 のいずれか。
- **適用対象の正規化**: 検証で一致したプレビュー済みの `src_path` / `dst_dir_path` を使って移動する（要求側の別表記エイリアスに引っ張られない）。ジャーナルには `transaction_id`, `created_at_utc`, `moves`, `undone: false` に加えて `plan_hash`, `plan_id` を記録する。`undo_last_transaction` / `undo_triage` は既存どおり `moves` を逆順に戻し、追加フィールドを無視して完全互換で動作する。

### 3.3 CLI `sys1-triage`

- 既定（`--apply` なし）は従来どおり非破壊プレビュー。モデル呼び出し・出力形式を維持する。
- `--apply` は人間が直接実行する明示コマンドとして許可する（環境変数オプトイン不要）。内部では FilingPlan 生成後に `issue_triage_plan_token` → `apply_triage_moves_with_token` を通し、**同一の指紋・TOCTOU 検証・単回消費・`plan_hash` 付き Undo ジャーナル**を実行する。
- `--json` 出力では `applied`, `effective_thresholds`, `media_report`, `transaction`（`transaction_id`, `moved_count`, `journal_path`, `plan_hash`）を含める。トークンはプロセス内で消費されるため CLI のプレビュー出力にはトークンを載せない（別プロセスへ持ち越すと `TOKEN_INVALID` になるため）。

### 3.4 Undo ジャーナル互換

```json
[
  {
    "transaction_id": "20261219T012345Z",
    "created_at_utc": "20261219T012345Z",
    "moves": [{"src": "...", "dst": "..."}],
    "undone": false,
    "plan_hash": "<64 hex>",
    "plan_id": "pln_..."
  }
]
```

既存の `transaction_id` / `created_at_utc` / `moves` / `undone` / `undone_at_utc` の意味は不変。`plan_hash` / `plan_id` は監査用の追加フィールドであり、旧ジャーナル（これらが無いエントリ）もそのまま Undo 可能。

---

## 4. 曖昧候補の保持（`decision_filing.py` 後方互換拡張）

- `FilingAction` に末尾の任意フィールド `candidate_folder_ids: Tuple[str, ...] = ()` を追加する（既存の位置引数 7 個の呼び出しは不変）。
- `DecisionFiler.file_items` は Layer A の `search_res.targets[:self._top_m]` のノード ID を `candidate_folder_ids` に保持する。`ambiguous` のとき、この集合がプレビュー時の上位候補フォルダ群となる。`assign` でも保持してよい。
- `FilingPlan.to_dict()` の各 `plan` 要素に `candidate_folders` を追加する（既存キーは維持）。
- `issue_triage_plan_token` は `ambiguous` アクションについて `candidate_folder_ids`（空なら `target_folder_id` のみ）を既存ディレクトリとして指紋化し、`ambiguous_allowed_targets` に含める。`reject_open_set` は含めない。

---

## 5. 検証ロジック詳細（`validate_requested_moves`）

入力: 検証済み `PlanPayload`、要求 `moves`。出力: 正規化された実行 `[{"src": <src_path>, "dst_dir": <dst_dir_path>}]`。

1. `moves` がリストでない、要素が dict でない、`src` / `dst_dir` が空・非文字列 → `PLAN_MISMATCH`。
2. 要求ごとに `req_src_abs = os.path.abspath(src)`, `req_dst_abs = os.path.abspath(dst_dir)`。
3. `all_entries = payload.approved_ready_moves + payload.ambiguous_allowed_targets`。
4. 要求 `src` の現在指紋を計算する（存在しなければ下記の事由判定）：
   - `src_path == req_src_abs` のプレビュー項目がある場合:
     - ファイル消失・読み取り不能 → `TOCTOU_MODIFIED`。
     - 現在指紋（`src_real`, `src_sha256`, `src_size`, `src_mtime_ns`, `is_symlink`）がいずれの項目とも一致しない → `TOCTOU_MODIFIED`（内容改変・symlink 差し替え・realpath 変更を含む）。
   - 同一パスの項目が無い場合:
     - 現在の実体が存在し、`src_real` が一致するプレビュー項目があるなら、内容指紋が一致する項目のみ候補にする。一致しなければ `TOCTOU_MODIFIED`。
     - `src_real` がどの項目にも一致しない（またはファイル不在）→ `PLAN_MISMATCH`（未プレビューファイルの混入）。
5. 候補項目のうち移動先を照合する:
   - `dst_dir_path == req_dst_abs` の項目がある場合: その項目の `dst_dir_real` が現在も実在ディレクトリの `resolve(strict=True)` と一致しなければ `DESTINATION_INVALID`。一致すれば採択。
   - 上記が無い場合: 要求 `dst_dir` が実在ディレクトリなら `resolve` を取得し、候補項目の `dst_dir_real` と一致するものを探す。無ければ `PLAN_MISMATCH`（存在しない・ディレクトリでない要求先も、プレビュー済みパスでなければ `PLAN_MISMATCH`）。
6. 同じ `src_real`（または同じ `src_path`）が複数回指定されたら `PLAN_MISMATCH`。
7. 採択された項目（プレビュー時の `src_path` / `dst_dir_path`）を実行対象として返す。

- `approved_ready_moves` と `ambiguous_allowed_targets` のいずれから来たかをエラーで区別する必要はない（どちらも許可集合）。
- 要求が空リストの場合は検証通過とし、トークン消費後に `moved_count=0` で成功終了する（ジャーナルは追記されない）。

---

## 6. 環境変数・設定

| 変数 | 既定 | 説明 |
| :--- | :--- | :--- |
| `SYS1_PLAN_TOKEN_TTL_SEC` | `900` | トークン TTL 秒（0 以上の数値。不正値はプレビュー時に ValueError で fail-closed） |
| `SYS1_ALLOW_UNPREVIEWED_APPLY` | 未設定（無効） | `"1"` のときだけ MCP `triage_files(apply=true)` を許可。それ以外の値は無効（fail-closed） |

- トークン秘密鍵・nonce・トークン文字列はログ・出力の `ux_summary` に含めない（`plan_token` は要求どおり MCP プレビュー応答にのみ返す）。
- MCP サーバーは単一プロセス常駐を前提とする。プロセス再起動で秘密鍵と未消費ストアは失われ、旧トークンは `TOKEN_INVALID` になる（安全側）。

---

## 7. 後方互換方針

1. **既存 `apply_explicit_moves` 関数**は低レベル API として維持し、任意キーワード `plan_hash` / `plan_id` を追加する。直接呼び出しの既存テストは動作継続。
2. **MCP `apply_triage_moves` は破壊的契約変更**: `plan_token` が必須になる。旧来の `moves` のみの呼び出しは `TOKEN_REQUIRED` を返す（黙って適用しない）。
3. **MCP `triage_files(apply=true)` は既定拒否へ変更**: `UNPREVIEWED_APPLY_DISABLED`。オプトイン環境変数で従来の一括適用が必要な自動化だけ許可。
4. `triage_files` の既存入力・既存 `plan` 要素キー・`ready_to_apply_moves` キーは維持し、追加フィールドのみ増やす。
5. `FilingAction` は位置引数 7 個のまま末尾にデフォルト付きフィールドを追加するため、既存の合成テスト構築は不変。
6. Undo ジャーナルの既存フィールド・`undo_triage` / `undo_last_transaction` の互換を維持。

---

## 8. テスト計画（`experiments/test_v081_plan_token_security.py` ほか）

- **正常系**:
  - プレビューが `plan_token` / `plan_hash` / `plan_expires_at_utc` を返す。
  - 全件適用 → 移動完了 → `undo_triage` で全ファイル原状回復（ジャーナル `plan_hash` 一致・`undo` 後 `undone=true`）。
  - `ready_to_apply_moves` の部分集合適用（残りは動かない・未承認はジャーナルに無い）。
  - `ambiguous` 候補の許可範囲内適用と `undo` 往復一致（モック/合成 FilingPlan で候補複数を持たせる）。
- **異常系（すべて `moved_count=0`・ファイル未移動・`error_code` 一致）**:
  - `plan_token` 欠落・空 → `TOKEN_REQUIRED`
  - 署名改ざん・ペイロード差し替え・未知トークン → `TOKEN_INVALID`
  - TTL 期限切れ（`SYS1_PLAN_TOKEN_TTL_SEC=0` 等）→ `TOKEN_EXPIRED`
  - 同一トークン 2 回使用 → `TOKEN_REUSED`
  - 未プレビューの移動先差し替え → `PLAN_MISMATCH`
  - `reject_open_set` ファイル混入 → `PLAN_MISMATCH`
  - 重複指定・不正形式 → `PLAN_MISMATCH`
  - ファイル内容改変（SHA-256 変化）→ `TOCTOU_MODIFIED`
  - symlink 差し替え（realpath / `is_symlink` 変化）→ `TOCTOU_MODIFIED`
  - 移動先ディレクトリ消失・非ディレクトリ化・symlink 先変更 → `DESTINATION_INVALID`
  - `triage_files(apply=true)` 既定拒否 → `UNPREVIEWED_APPLY_DISABLED`、モデル呼び出し 0・移動 0
  - `SYS1_ALLOW_UNPREVIEWED_APPLY=1` で一括適用が成功しジャーナルに `plan_hash` が残る
  - CLI `sys1-triage --apply` が指紋・トークン・ジャーナル経路を通る（モック）
  - トークン内の機密・秘密鍵が応答やジャーナルに露出しない
- **既存テスト更新**: `test_v031_apply_moves.py` の `apply_triage_moves` 呼び出しにプレビュートークンを付与、`test_v08_ux_mcp_cli_polish.py` / `test_p5_stage4_product.py` のバージョン期待値更新等。

## 9. 品質ゲート（DoD）

- `py -m unittest discover -s experiments -p "test_*.py" -v`
- `py -m pytest`（存在するテスト）
- `py -m ruff check src scripts --select E9,F`
- `py -m mypy src/systemone_pathfinder src/systemone_memory src/systemone_gate --ignore-missing-imports`
- 外部依存ブロック模擬（`PIL`/`cv2`/`numpy`/`fitz` 遮断）でテスト PASS
- 秘密情報・個人絶対パススキャン CLEAN（追跡ファイル・新規ファイルに、`<user>` 等のプレースホルダ以外の個人絶対パス・メールアドレス・API キー様式・実 IP を含まない）
- `py -m build` + `twine check dist/*` PASS（アップロード・push は承認待ち）

---

## 10. 実装結果・事後計画（2026-12-19 実施）

### 10.1 実施済み内容

- **新規モジュール**: `src/systemone_pathfinder/plan_tokens.py`（外部依存ゼロ）
  - HMAC-SHA256 署名トークン `s1pt1.<payload>.<sig>`、128-bit nonce、既定 TTL 900 秒（`SYS1_PLAN_TOKEN_TTL_SEC`）、プロセス内単回消費ストア（`threading.Lock` で原子的消費）、`plan_hash`（canonical JSON の SHA-256）。
  - エラーコード: `TOKEN_REQUIRED` / `TOKEN_INVALID` / `TOKEN_EXPIRED` / `TOKEN_REUSED` / `PLAN_MISMATCH` / `TOCTOU_MODIFIED` / `DESTINATION_INVALID` / `UNPREVIEWED_APPLY_DISABLED`。
- **`ux_ops.py`**:
  - `fingerprint_move()`: `src_path` / `src_real` / `src_sha256` / `src_size` / `src_mtime_ns` / `is_symlink` / `dst_dir_path` / `dst_dir_real` を計算。
  - `issue_triage_plan_token()`: `FilingPlan` から承認済み移動と曖昧候補許可先を指紋化。
  - `validate_plan_moves()` / `apply_triage_moves_with_token()`: 部分集合許可、曖昧候補範囲制限、未提示先差し替え・重複・不正形式の拒否、内容/ symlink TOCTOU、移動先消失/非ディレクトリ/リンク先変更の検証、検証通過後の原子的消費。
  - `apply_explicit_moves(..., plan_hash=, plan_id=)` と `_append_journal`: Undo ジャーナルへ `plan_hash` / `plan_id` を記録（既存 `undo_triage` / `undo_last_transaction` 互換）。
- **`decision_filing.py`**:
  - `FilingAction.candidate_folder_ids`（任意・末尾フィールド）を追加し、Layer A の上位候補フォルダ群を保持。`FilingPlan.to_dict()` の各 `plan` 要素に `candidate_folders` を追加（既存キー維持）。
- **`mcp_server.py`**:
  - `triage_files(apply=false)`: `plan_token` / `plan_hash` / `plan_id` / `plan_expires_at_utc` / `ready_to_apply_moves` / `ambiguous_candidate_moves` を返却。
  - `triage_files(apply=true)`: 既定で `UNPREVIEWED_APPLY_DISABLED` を返し、モデル呼び出し・ファイル移動を行わない。`SYS1_ALLOW_UNPREVIEWED_APPLY=1` の明示オプトイン時のみ同一の指紋・トークン・ジャーナル経路で実行。
  - `apply_triage_moves`: `plan_token` 必須化、PlanTokenError を構造化 JSON（`ok=false`, `applied=false`, `error_code`, `error`, `moved_count=0`, `ux_summary`, `next_step_hint`）へ変換。成功時は `plan_hash` / `plan_id` / `journal_path` を返却。
  - `TOOLS_SCHEMA` の TDQS 6 次元記述・`annotations` を維持しつつ、`plan_token` 必須・保証境界（Human Consent はホスト側、シェル迂回の物理阻止は OS / スナップショット側）を明記。
- **`cli.py`**: `sys1-triage --apply` は内部で `issue_triage_plan_token` → `apply_triage_moves_with_token` を通し、同一指紋・TOCTOU・`plan_hash` 付きジャーナル経路へ統一。失敗時は Fail-Closed で非 0 終了。
- **バージョン同期**: `pyproject.toml`、3 パッケージ `__init__`、各 MCP `SERVER_INFO`、`capabilities.py`、`sys1_cli.py`、`systemone_gate/live_adapter.py` を `0.8.1` へ更新。
- **ドキュメント・スキル**: `.agents/skills/decision-organizer/SKILL.md`、`docs/USER_MANUAL_ja.md`、`docs/USER_MANUAL_en.md`、`README_ja.md`、`README.md` を `0.8.1` のトークン契約・保証境界込みで更新。
- **テスト**: `experiments/test_v081_plan_token_security.py` を新設（19 テスト）。既存テスト（`test_v031_apply_moves.py`、`test_p5_stage4_product.py`、`test_p5_stage2_visual.py`、`test_v08_ux_mcp_cli_polish.py`、`test_pathfinder.py` の UTF-8 サブプロセス出力検証）を新契約・バージョンへ整合。

### 10.2 実施済みチェック（品質ゲート）

| ゲート | 結果 |
| :--- | :--- |
| `py -m unittest discover -s experiments -p "test_*.py" -v` | **313 tests OK（exit 0、新規 19 テスト含む）** |
| `py -m pytest` | **313 passed（23.55 s）** |
| `py -m ruff check src scripts --select E9,F` | **All checks passed!（0 件）** |
| `py -m mypy src/systemone_pathfinder src/systemone_memory src/systemone_gate --ignore-missing-imports` | **41 source files, 0 issues** |
| 外部依存ブロック模擬（`PIL` / `cv2` / `numpy` / `fitz` 遮断） | **313 tests OK（skipped=1・exit 0）**（`rapidocr_onnxruntime` も併せて遮断した変種も同結果） |
| 秘密情報・個人絶対パススキャン（変更・新規 30 ファイル） | **CLEAN（0 hits）** |
| `py -m build` | **sdist / wheel `0.8.1` 生成成功** |
| `py -m twine check dist/*` | **既存 0.8.0 含め全 4 ファイル PASSED** |

### 10.3 次に行うべきこと（承認待ち・未実行）

1. 変更内容のレビューと `git commit`（本作業ではコミット・タグ作成・push は未実行）。
2. `git push origin main` およびタグ `v0.8.1` の作成・push。
3. PyPI へ `systemone-pathfinder v0.8.1` を公開（`twine upload dist/systemone_pathfinder-0.8.1*`）。
4. Zenn / dev.to のコメント返信投稿（本作業では外部投稿を一切実行していない。返信メモは回答内に別掲）。
5. GitHub Release ノート作成および `docs/37_feedback_driven_roadmap.md` の Phase A 完了チェック更新。

### 10.4 残された課題・将来の拡張

1. **プロセス内ストアの制約**: 単回消費ストアと HMAC 秘密鍵は単一 MCP サーバープロセスのメモリ内にある。再起動で未使用トークンは `TOKEN_INVALID` になり安全側だが、複数プロセス / 水平スケール構成ではスティッキーセッションまたは共有ストア（例: OS キーチェーン / DB）が必要。
2. **ホスト側 Human Consent 境界**: トークンは計画の完全性を束縛するが、人間承認の暗号学的証明ではない。MCP Elicitation / 承認 UI の署名フローは引き続きホスト側の実装課題。
3. **物理的迂回の阻止**: シェル（`mv` / `Move-Item` / `python -c`）による直接操作の防止は OS 権限分離またはワークスペース事前スナップショット（Phase C）で取り組む。
4. **最終検証と rename の間の極小 TOCTOU 窓**: 適用直前の再照合でプレビュー後の改変は検知できるが、再照合完了から `shutil.move` 実行までの不可避なマイクロ秒の窓はディレクトリロックやスナップショットなしにはゼロにできない（仕様 §1.2 に明記）。
5. **CLI の 2 段階トークン化（任意）**: 現在の CLI `--apply` は単一プロセス内の一括プレビュー→適用でトークンを内部消費する。CLI の別プロセスへ `plan_token` を持ち越す 2 段階運用が必要になった場合は、プロセスをまたぐ永続ストア／ファイルベースの消費台帳を追加する必要がある。
