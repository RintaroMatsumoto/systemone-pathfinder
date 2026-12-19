---
name: memory-hygiene
description: >-
  Keep long-running agent memory clean and trustworthy (v0.9.0 conditional memory): deduplicate,
  filter junk/confidential locally, distinguish true revisions from conditional coexistence and
  temporary overrides via System 1 relation probes plus calibrated asymmetric Conformal Selective
  Archiving (L0 fail-closed hold-review onboarding; 4-category plain-language UX), curate multimodal
  screenshot/PDF frames (`include_media="auto"|"true"|"false"`), preview safely before mutating any
  store (`dry_run=true` default on both `curate_memory` and `purge_memory`), physically purge
  `derived_from` DAG descendants, and undo manifest applications via `sys1-memory` or the unified
  MCP server (`sys1 mcp` / `sys1-memory mcp`).
---

# Memory Hygiene — エージェント記憶の睡眠型キュレーションスキル（v0.9.0）

エージェントがセッションをまたいで記憶を溜めると、同じ事実の旧版・矛盾・ゴミで膨らみ、回答精度が急落します（MemoryAgentBench 追記型 QA 26.0% → 整理後 100.0%）。このスキルは記憶を **既定 dry-run（非破壊プレビュー）** で点検し、監査可能なマニフェスト（keep / archive / exclude）にまとめて、ユーザー承認後に適用・巻き戻しするためのものです。

## 対応モダリティ・他スキルとの境界

- **本スキルの対象**: テキストベースのエージェント記憶ストア（事実・好み・決定事項・会話メモ）に加え、**マルチモーダル記憶**（Computer-Use スクリーンショット・動画フレーム・PDF。長辺 512 px 以上）。
- **機密保護の前提**: 機密レコードの外部送信ゼロを保つには、**ローカル閉域の判定モデル**（`sys1_capabilities` で `decider.local_only == true`）を使用する。クラウド探索実行でも、機密プローブは外部送信前にローカルガードで除外する。
- **v0.9.0 条件付きキュレーション（既定 `curation_policy_mode="conditional_v090"`）**: Stage 2 の durable バイアスを分離し、アンカーガード付き完全連結クラスタリング＋System 1 双方向ペア関係 probe（`supersedes` / `coexists_conditional` / `temporary_override` / `unrelated_or_additive`）＋**校正済み非対称 Conformal Selective Archiving** で判断する。自動アーカイブは校正済みゲート通過時のみで、未校正・校正不足・スコア指紋不一致は **L0 Fail-Closed**（全候補を `keep` + `needs_review=true`、自動アーカイブなし）。旧 v0.8.0 挙動は `curation_policy_mode="legacy_v080"` で再現できるが研究・回帰用であり、条件併存・期間限定例外の安全性は保証しない。
- **4 区分の平易な UX**: `ux_summary` は「✅ 最新版として採用」「🗄️ 旧版としてアーカイブ」「🤝 条件が違うため両方保持」「⚠️ 安全側で保留（要確認）」の件数を表示する。`Conformal` / `FAR` / `λ` などの専門用語は前面に出さない。保留は「消さずに残して確認待ち」であることを明示する。
- **L0 / L1 / L2 オンボーディング**: L0（未校正: 校正ファイルなし・`n_cal < n_min(α)`・指紋不一致・不成立）は自動判定せず、必要確認データ件数（例: α=0.05 で `n_min=19`）を案内する。L1（校正済み: 指紋一致・`n_cal >= n_min`・`admissible=true`）で校正済みゲートを許可する。L2 は監査付き継続運用の成熟度ラベルであり L1 より強い統計保証ではない。
- **マルチモーダル記憶**: `curate_memory` / `sys1-memory curate --include-media auto|true|false` で Stage 0 のメディア SHA-256 重複・連続同一フレーム圧縮と視覚 ContentPart 添付を行う。`auto` は `ModelCapabilities.is_multimodal` 連動で、テキスト専用 Decider では安全にテキストのみ処理して `skipped_media` を返す（画像をテキスト専用モデルへ送らない）。
  - 短い動画のトリアージは Paper 6 実測より、キーフレーム抽出より **動画直入力（`ContentPart.video`）** の方が高精度・低コスト。
  - `gpt-6-luna-decision` は 1,024 px 単一 PNG・テキストのみ対応（PDF 非対応）。PDF 記憶は `gemini-decision-2` を使う。
- **完全削除（purge）**: 機密スクリーンショット等を完全消去する場合は `purge_memory`（CLI `sys1-memory purge --store <dir> --entry-id <id>`）を **まず dry-run**（既定）で計画確認し、`dry_run=false` / `--apply` を明示した場合のみ実行する。`derived_from` DAG の全派生ノード（要約・抽出事実・監査キャッシュ）を物理削除するため **復元不能** であり、`undo_memory` では戻せない。単に記憶から外すだけなら非破壊の `curate_memory`（`exclude`）を使う。
- **スキル境界**:
  - 社内文書フォルダの RAG 投入前お掃除 → `decision-organizer`（`curate_for_rag`）
  - 添付画像・PDF を含む稟議・設計変更の承認ゲート＆赤入れ学習 → `decision-gatekeeper`（`gate_teach` / `gate_calibrate`）
  - 未索引ディレクトリの探索 → `ragless-tree-search`

## 最重要の使い分け：`temporal_mode`（Paper 3 & 6 失敗境界）

本文や画像だけから新旧を推測させると上位クラウドモデルでも誤判定するため、データの性質に応じて `temporal_mode` を明示的に切り替えてください（v0.9.0 の `conditional_v090` では Stage 3 がメタデータ付き関係 probe に置き換わるため、下記は `legacy_v080` の DecisionSorter 経路が対象です）：

| 記憶データの性質 | 推奨 `temporal_mode` | 理由 |
| :--- | :--- | :--- |
| **日時・到着順が信頼できる追記ログ / スクショ履歴**（通常のチャット履歴・Computer-Use ログ） | `metadata_only`（最速・Stage 3 API 0 回）または `prompt` | LongMemEval で 0.706 → 0.882、Paper 6 高頻度ウィンドウ切替でも 100% 維持 |
| **日時・順序が壊れた移行アーカイブ**（本文に「第1版〜第3版」等がある逆順データ） | `content_only`（＋両方向評価） | 小型 2B は到着順ヘッダがあると本文の版番号よりヘッダに引きずられるため |

## 具体的な会話例（迷わない手順）

### 例 1: 溜まった会話メモとスクショ記憶を安全に棚卸しする
- **ユーザー**: 「`./agent_memory` にスクショと会話メモが溜まってるから、`./memory_store` に反映する前に整理して」
- **エージェント**:
  1. `sys1_capabilities()` で Decider のローカル閉域・マルチモーダル対応を確認。
  2. まずプレビュー実行（`dry_run=true` が既定なので `store_dir` を渡しても書き換えない）:
     ```json
     {
       "directory": "./agent_memory",
       "store_dir": "./memory_store",
       "curation_policy_mode": "conditional_v090",
       "conformal_alpha": 0.05,
       "calibration_path": null,
       "temporal_mode": "metadata_only",
       "include_media": "auto",
       "dry_run": true
     }
     ```
  3. 返却された `ux_summary`（4 区分: 最新版採用 / 旧版アーカイブ / 条件違い併存 / 安全側保留）と `stats.conformal` を提示して承認を取り、`dry_run=false` で適用。L0 の場合は「自動の旧版判定はまだ行わず、すべて安全側で保留にしました。確認データがあと何件必要か」を伝え、勝手に `legacy_v080` へ切り替えない。間違えたら `undo_memory(store_dir="./memory_store")` で戻せる旨を添える。

### 例 2: 機密が映り込んだスクショと派生要約を完全に消す（DAG パージ）
- **ユーザー**: 「`screen_secret_001` にパスワードが映ってた。これから作った要約も含めて完全に消して」
- **エージェント**:
  1. 必ず dry-run から: `purge_memory(store_dir="./memory_store", entry_id="screen_secret_001", dry_run=true)`。
  2. `ux_summary` と `descendant_ids`（巻き込んで消える派生要約 ID 一覧）を見せ、「実行すると復元不能（`undo_memory` 不可）ですが本当に削除してよいですか？」と明示確認。
  3. 承認後のみ `purge_memory(store_dir="./memory_store", entry_id="screen_secret_001", dry_run=false)` を実行。

## 安全ルール（v0.9.0 統一規約）

- **全書込みツールが既定 `dry_run=true`**: `curate_memory` も `purge_memory` も、既定ではプレビューのみ返しストアを書き換えない。ユーザー承認後に `dry_run=false`（CLI は `--apply`）を明示指定する。
- **戻せる操作と戻せない操作を明確に分ける**: `curate_memory` の適用は `undo_memory` で復元可能だが、`purge_memory(dry_run=false)` は復元不能。
- **手動削除しない**: `rm` / `del` で直接消さず、必ずマニフェストまたは `purge_memory` 経由で処理する。
- **未校正で自動アーカイブを強制しない**: L0 では全候補が `keep` + `needs_review=true` になる。`legacy_v080` へ勝手に切り替えたり、`calibration_path` の指紋を改ざんしたりしない。
- **保証境界を「100% 安全」と説明しない**: Conformal の保証は校正データとテスト単位の交換可能性の下での周辺（marginal）FAR ≤ α にとどまり、カテゴリ別・条件付き・分布シフト後の安全を保証しない。`hold_review` は人間レビューを省略してよいという意味ではない。

### 条件付きキュレーションの会話例（v0.9.0 追加）

1. **ユーザー**: 「溜まった記憶を整理して」
   - **エージェント**: `sys1_capabilities` の後 `curate_memory(directory=..., dry_run=true)` を呼び、4 区分の件数（最新版として採用 / 旧版としてアーカイブ / 条件が違うため両方保持 / 安全側で保留）を提示する。
2. **L0（未校正）の場合**: 「自動の旧版判定はまだ行わず、すべて安全側で保留にしました。確認データがあと X 件必要です（現在 n / 必要 19 件）」と伝える。勝手に `legacy_v080` へ切り替えない。
3. **L1 以上（校正済み）の場合**: 保留（要確認）項目をユーザーに確認し、承認後に `dry_run=false` で適用して `undo_memory` を案内する。

### 禁止事項

- `rm` / `del` による直接削除。
- 未校正モードでの自動アーカイブ強制。
- 保証境界を「100% 安全」と説明すること。

## 1. 統合 MCP サーバー（推奨）

`sys1 mcp --profiles all`（または `--profiles memory` / 互換 `sys1-memory mcp`）で利用できます：

| やりたいこと | ツール | ポイント |
| :--- | :--- | :--- |
| 現在の能力・プライバシー状態を確認 | `sys1_capabilities` | ローカル閉域（`local_only`）とマルチモーダル対応を確認 |
| 記憶を点検・整理する | `curate_memory` | 既定 `dry_run=true`（`store_dir` 指定時も非破壊プレビュー）。既定 `curation_policy_mode="conditional_v090"`、4 区分 UX。承認後 `dry_run=false` で適用 |
| マニフェストを確認する | `memory_manifest` | アクション別件数・4 区分・`hold_review`・revision を集計（読み取り専用） |
| 適用を戻す | `undo_memory` | `store_dir` の直近適用を巻き戻す（物理削除は戻せない） |
| DAG ごと完全削除する | `purge_memory` | 既定 `dry_run=true` で計画のみ。`dry_run=false` は復元不能・全派生ノードへ伝播 |

`curate_memory` の v0.9.0 主な任意引数: `curation_policy_mode`（`conditional_v090` 既定 / `legacy_v080` 再現用）、`conformal_alpha`（既定 0.05、`n_min=19`）、`max_archive_risk`（既定 0.50、置換確率 50% 未満を自動アーカイブしない単調安全床）、`calibration_path`（省略時 L0）、`cluster_linkage`（`complete` 既定 / `average` / `legacy_single`）、`relation_probe_symmetric`（既定 true）。

## 2. CLI（`sys1` / `sys1-memory`）

```powershell
# 環境診断（マルチモーダル記憶・purge_memory 対応状況を含む）
sys1 doctor --caller-modalities text,image,pdf

# 追記ログの非破壊点検（既定プレビュー、日時信頼可なら metadata_only 推奨）
sys1-memory curate --dir ./memory --temporal-mode metadata_only --store ./memory_store --out-manifest ./manifest.json
sys1-memory manifest --path ./manifest.json

# 承認後に --apply でストアへ適用・やり直しは undo
sys1-memory curate --dir ./memory --temporal-mode metadata_only --store ./memory_store --apply --json
sys1-memory undo --store ./memory_store

# 追加（v0.9.0）: 条件対応モードで点検（既定）・校正ファイル指定・再現用 legacy
sys1-memory curate --dir ./memory --policy-mode conditional_v090 --conformal-alpha 0.05 --store ./memory_store --json
sys1-memory curate --dir ./memory --calibration ./calibration.json --store ./memory_store --json
sys1-memory curate --dir ./memory --policy-mode legacy_v080 --json   # 研究・回帰用（非推奨）

# マルチモーダル記憶（PNG/PDF は長辺 512 px 以上）と DAG 完全削除
sys1-memory curate --dir ./screenshots --include-media auto --store ./memory_store --apply --json
sys1-memory purge --store ./memory_store --entry-id screen_secret_001 --dry-run --json
# 対象子孫と復元不能の警告をユーザーへ提示し、明示承認後のみ:
sys1-memory purge --store ./memory_store --entry-id screen_secret_001 --apply --json
```
