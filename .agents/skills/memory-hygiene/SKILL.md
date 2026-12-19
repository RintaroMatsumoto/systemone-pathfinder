---
name: memory-hygiene
description: >-
  Keep long-running agent memory clean and trustworthy (v0.9.1 conditional memory): deduplicate,
  filter junk/confidential locally, distinguish true revisions from conditional coexistence and
  temporary overrides via System 1 relation probes plus calibrated asymmetric Conformal Selective
  Archiving (max_archive_risk=0.50 safety floor, L0 fail-closed hold-review onboarding, 4-category
  plain-language UX), build calibration files from reviewed labels via `memory_calibrate`, curate
  multimodal screenshot/PDF frames (`include_media="auto"|"true"|"false"`), preview safely before
  mutating any store (`dry_run=true` default on `curate_memory`, `memory_calibrate`, and `purge_memory`),
  physically purge `derived_from` DAG descendants, and undo manifest applications via `sys1 memory` /
  `sys1-memory` or the unified 21-tool MCP server (`sys1 mcp` / `sys1-memory mcp`).
---

# Memory Hygiene — エージェント記憶の条件付き睡眠キュレーションスキル（v0.9.1）

エージェントがセッションをまたいで記憶を溜めると、同じ事実の旧版・矛盾・ゴミで膨らみ、回答精度が急落します（MemoryAgentBench 追記型 QA 26.0% → 整理後 100.0%）。このスキルは記憶を **既定 dry-run（非破壊プレビュー）** で点検し、「真の改訂」と「条件違いの併存／期間限定例外」を見分けながら、監査可能なマニフェスト（keep / archive / exclude）と 1 コマンド Undo で安全に運用するためのものです。

## 対応モダリティ・他スキルとの境界

- **本スキルの対象**: テキストベースのエージェント記憶ストア（事実・好み・決定事項・会話メモ）に加え、**マルチモーダル記憶**（Computer-Use スクリーンショット・動画フレーム・PDF。長辺 512 px 以上）。
- **機密保護の前提**: 機密レコードの外部送信ゼロを保つには、**ローカル閉域の判定モデル**（`sys1_capabilities` で `decider.local_only == true`）を使用する。クラウドモデル利用時は別途のローカルガードに依存する。
- **条件付きキュレーション（既定 `curation_policy_mode="conditional_v090"`）**: Stage 2 の永続性（durable）バイアスを分離し、アンカーガード付き完全連結クラスタリング＋System 1 双方向ペア関係 probe（`supersedes` / `coexists_conditional` / `temporary_override` / `unrelated_or_additive`）＋**校正済み非対称 Conformal Selective Archiving**＋**単調安全床（既定 `max_archive_risk=0.50`）** で判断する。
  - 自動アーカイブは校正済みゲート通過かつ置換確率 50% 以上（`risk <= min(lambda, 0.50)`）の項目のみ。
  - 未校正・校正不足（`n_cal < n_min(α)`、α = 0.05 で 19 件）・指紋不一致は **L0 Fail-Closed**（全候補を `keep` + `needs_review=true`、自動アーカイブ 0 件）。
  - 旧 v0.8.0 挙動は `curation_policy_mode="legacy_v080"` で再現可能だが研究・回帰用であり、条件併存・期間限定例外の安全性は保証しない。
- **4 区分の平易な UX**: `ux_summary` は「✅ 最新版として採用」「🗄️ 旧版としてアーカイブ」「🤝 条件が違うため両方保持」「⚠️ 安全側で保留（要確認）」の 4 区分を表示する。`Conformal` / `FAR` / `λ` などの専門用語は前面に出さず、保留は「消さずに残して確認待ち」であることを明示する。
- **L0 → L1 育成（`memory_calibrate` / `sys1 memory calibrate`）**: 未校正（L0）のまま止まらず、① `curate_memory` のプレビュー結果から `memory_calibrate(manifest_path=..., export_template=true)` で確認シートを出力 → ② 利用者が「残すべきなら `true`、古い版なら `false`」を 19 件以上記入 → ③ `memory_calibrate(..., dry_run=true)` プレビュー後に `dry_run=false` で `scoring_spec_hash` 自動刻印済みの `calibration.json` を作成できる。
- **マルチモーダル記憶**: `include_media="auto"` は `ModelCapabilities.is_multimodal` 連動で、テキスト専用 Decider では安全にテキストのみ処理して `skipped_media` を返す。`gpt-6-luna-decision` は 1,024 px 単一 PNG・テキストのみ対応（PDF 非対応）。
- **完全削除（`purge_memory`）**: 機密スクリーンショット等を完全消去するときのみ使用。**既定 `dry_run=true`** で `descendant_ids` を確認し、復元不能（`undo_memory` 不可）を明示承認した後にだけ `dry_run=false` / `--apply` を実行する。
- **スキル境界**:
  - 社内文書フォルダの RAG 投入前お掃除 → `decision-organizer`（`curate_for_rag`）
  - 添付画像・PDF を含む稟議・設計変更の承認ゲート＆赤入れ学習 → `decision-gatekeeper`
  - 未索引ディレクトリの探索・Git 変化点特定 → `ragless-tree-search`

## 最重要の使い分け：`temporal_mode`（`legacy_v080` 回帰時）

`conditional_v090` ではメタデータ付き双方向関係 probe が動く。研究・回帰用の `legacy_v080` を使う場合のみ、日時・到着順が信頼できる追記ログには `metadata_only`、順序が壊れた移行アーカイブには `content_only` を選ぶ。

## 具体的な会話例（そのまま真似できるフロー）

### 例 1: 溜まった記憶を安全に棚卸しする（L0 初回 → L1 育成）
- **ユーザー**: 「`./agent_memory` に会話メモとスクショが溜まってるから、`./memory_store` に反映する前に整理して」
- **エージェント**:
  1. `sys1_capabilities()` で Decider がローカル閉域・マルチモーダル対応かを確認。
  2. 非破壊プレビュー実行（`dry_run=true` が既定なので `store_dir` を渡しても書き換えない）:
     ```json
     {
       "directory": "./agent_memory",
       "store_dir": "./memory_store",
       "curation_policy_mode": "conditional_v090",
       "conformal_alpha": 0.05,
       "max_archive_risk": 0.50,
       "include_media": "auto",
       "dry_run": true
     }
     ```
  3. 返却された 4 区分（最新版採用 / 旧版アーカイブ / 条件違い両方保持 / 安全側保留）を提示。
     - **L0（未校正）のとき**: 「まだ自動の旧版判定は行わず、消さずに確認待ちにしました。確認データがあと X 件必要です（現在 n / 必要 19 件）。`memory_calibrate` で確認シートを作って L1 校正できます」と案内し、勝手に `legacy_v080` へ切り替えない。
     - **L1（校正済み）のとき**: 保留項目を確認してから `dry_run=false` で適用し、`undo_memory(store_dir="./memory_store")` で戻せる旨を添える。

### 例 2: 確認シートから L1 校正ファイルを作る（`memory_calibrate`）
1. 確認シート作成: `memory_calibrate(manifest_path="./manifest.json", export_template=true, out_path="./review_labels.json", dry_run=false)`
2. ユーザーが `still_valid` に `true`（残すべき）/`false`（古い版）を 19 件以上記入。
3. 校正プレビュー→保存: `memory_calibrate(manifest_path="./manifest.json", labels_path="./review_labels.json", out_path="./memory_calibration.json", dry_run=true)` → 確認後 `dry_run=false`。

### 例 3: 機密が映り込んだスクショと派生要約を完全に消す（DAG パージ）
1. 必ず dry-run から: `purge_memory(store_dir="./memory_store", entry_id="screen_secret_001", dry_run=true)`。
2. `ux_summary` と `descendant_ids` を見せ、「実行すると復元不能（`undo_memory` 不可）ですが本当に削除してよいですか？」と明示確認。
3. 承認後のみ `purge_memory(store_dir="./memory_store", entry_id="screen_secret_001", dry_run=false)` を実行。

## 安全ルール・禁止事項（v0.9.1 統一規約）

- **全書込みツールが既定 `dry_run=true`**: `curate_memory` / `memory_calibrate` / `purge_memory` は承認後にだけ `dry_run=false`（CLI: `--apply`）を明示指定する。
- **`rm` / `del` で直接削除しない**: 必ずマニフェストまたは `purge_memory` 経由で処理する。
- **未校正で自動アーカイブを強制しない**: `legacy_v080` へ勝手に切り替えたり、`calibration_path` の指紋を改ざんしたりしない。
- **保証境界を「100% 安全」と説明しない**: Conformal 保証は交換可能性の下での周辺（marginal）FAR <= α にとどまり、カテゴリ別・分布シフト後の安全は保証しない。`hold_review` は人間レビューの省略を意味しない。

## 1. 統合 MCP サーバー（推奨・全 21 ツール中 5 Memory ツール）

`sys1 mcp --profiles all`（または `--profiles memory` / 互換 `sys1-memory mcp`）で利用できます：

| やりたいこと | ツール | ポイント |
| :--- | :--- | :--- |
| 能力・プライバシー状態を確認 | `sys1_capabilities` | ローカル閉域（`local_only`）とマルチモーダル対応を確認 |
| 記憶を条件対応で整理する | `curate_memory` | 既定 `dry_run=true`、`conditional_v090`、`max_archive_risk=0.50`、4 区分 UX |
| 確認データから校正ファイルを作る | `memory_calibrate` | 既定 `dry_run=true`。確認シート出力（`export_template=true`）＋`scoring_spec_hash` 自動刻印校正 |
| マニフェストを確認する | `memory_manifest` | アクション別件数・4 区分・`hold_review` を集計（読み取り専用） |
| 適用を戻す | `undo_memory` | `store_dir` の直近適用を巻き戻す（物理削除は戻せない） |
| DAG ごと完全削除する | `purge_memory` | 既定 `dry_run=true`。`dry_run=false` は復元不能・全派生ノードへ伝播 |

## 2. CLI（`sys1 memory` / `sys1-memory` 両対応）

```powershell
# 環境診断（条件付き記憶・安全床・Plan-Bound Token 状態を含む）
sys1 doctor --caller-modalities text,image,pdf

# ① 非破壊プレビュー（既定 conditional_v090、L0 は安全側保留）
sys1 memory curate --dir ./memory --store ./memory_store --out-manifest ./manifest.json

# ② 確認シート作成 → ラベル記入 → L1 校正 JSON 生成（既定プレビュー → --apply で保存）
sys1 memory calibrate --manifest ./manifest.json --template-out ./review_labels.json
sys1 memory calibrate --manifest ./manifest.json --labels ./review_labels.json --out ./memory_calibration.json --apply

# ③ 校正済みゲートで整理を適用 → やり直しは 1 コマンド Undo
sys1 memory curate --dir ./memory --calibration ./memory_calibration.json --store ./memory_store --apply --json
sys1 memory undo --store ./memory_store

# ④ マルチモーダル記憶（PNG/PDF >= 512 px）と DAG 完全削除
sys1 memory curate --dir ./screenshots --include-media auto --store ./memory_store --apply --json
sys1 memory purge --store ./memory_store --entry-id screen_secret_001 --dry-run --json
sys1 memory purge --store ./memory_store --entry-id screen_secret_001 --apply --json
```
