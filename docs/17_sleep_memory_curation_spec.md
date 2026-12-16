# 17. 睡眠型記憶キュレーション 設計仕様（Rev.1）

- 作成: 2026-12-14
- 対象: 次期研究「Sleep-Time Memory Curation」
- 関連: `internal_research_ideas.md`（§11 A1〜A6 / §12 アダプタ）、`internal_sleep_memory_survey.md`（先行研究）
- 計画: `internal_post_v041_action_plan.md` M-00〜M-06

## 0. スコープ（M-00）

**In-Scope（Rev.1）**
- A2 単純な注入ポリシー
- A6 削除の意味論（論理削除 / 物理削除 / 派生要約への伝播）
- 記憶の整理（重複除外・機密/ノイズゲート・改訂クラスタリング・現在版の特定・マニフェスト）
- ローカル/クラウドのハイブリッド境界（M-06）

**Out-of-Scope（Rev.1）**
- パラメータ定着（LoRA 等）と破滅的忘却の評価 → Discussion / Future Work / Rev.2
- マルチユーザーの権限層
- グラフ記憶のネイティブ実装（アダプタで吸収）

## 1. データモデル（A4）

`MemoryEntry`（1 記憶 = 原則 1 つの原子的な事実）:

| フィールド | 型 | 必須 | 意味 |
| :--- | :--- | :---: | :--- |
| `schema_version` | str | ✓ | 形式バージョン（現在 `"1"`） |
| `id` | str | ✓ | 安定 ID（生成テキストではなく連番/ULID） |
| `text` | str | ✓ | 記憶の本文 |
| `topic` | str | | 話題ラベル（クラスタリングの補助） |
| `valid_from` | str \| None | | この事実が真になった時刻（ISO 8601） |
| `valid_to` | str \| None | | 偽になった時刻。None = 現在も有効 |
| `source` | str | | 出典（セッション ID・ファイル・URL） |
| `sensitivity` | str | | `public` / `internal` / `confidential` / `personal` |
| `supersedes` | list[str] | | この記憶が置き換える旧記憶 ID |
| `derived_from` | list[str] | ✓（空でも可） | 元記憶 ID の配列。派生要約の削除伝播に必須 |
| `extra` | dict | | 拡張（ベクトル ID・タグ等） |

**不変条件**
- `id` は一意で不変。
- `derived_from` は DAG でなければならない（自己参照・循環は拒否）。
- `supersedes` の指す先が存在しない場合は警告（削除済みの可能性）。

## 2. 記憶ストア抽象化（§12 / M-02）

5 メソッドの契約:

```python
class MemoryStore(Protocol):
    def list_entries(self, include_inactive: bool = False) -> list[MemoryEntry]: ...
    def read(self, entry_id: str) -> MemoryEntry | None: ...
    def apply(self, manifest: MemoryManifest) -> dict[str, object]: ...
    def delete(self, entry_id: str, *, physical: bool = False) -> dict[str, object]: ...
    def capabilities(self) -> StoreCapabilities: ...
```

- `apply`: マニフェスト（keep / archive / exclude / superseded_by 等）をストアへ反映する。楽観ロック（`expected_revision`）が一致しなければ `StaleRevisionError`。
- `delete`: 既定は**論理削除**（検索・注入から外す）。`physical=True` で実体を削除し、`derived_from` DAG の子孫へ伝播する。
- `capabilities`: `bitemporal`（valid_from/to を持てるか）、`physical_delete`、`transactional_apply`、`max_entries`。

MVP のネイティブ実装は**ファイル型**（`entries/<id>.md` ＋ `manifest.json`）のみ。SQLite / Vector DB / グラフは将来アダプタで対応し、判断層は変更しない。

## 3. A1 書き込み粒度

- 既定は**原子的な事実＋出典リンク**（例:「経費上限は 5000 円（出典: セッション 12）」）。
- 会話の断片は書き込まず、事実へ分解してから保存する（断片のまま保存すると重複とノイズが増える）。
- `derived_from` は「要約がどの事実から来たか」を必ず記録する。

## 4. A2 注入ポリシー（Rev.1 は単純形）

毎ターン、予算 `B`（既定: 2,000 トークン）以内で:

1. **アクティブ**かつ `valid_to` が過去でない記憶だけを候補にする。
2. スコア = `w1 * 検索類似度 + w2 * 最近性(updated_at) + w3 * 重要度(extra.importance, 既定 0) - w4 * 未解決矛盾ペナルティ`
   - 既定 `w1=0.6, w2=0.25, w3=0.15, w4=0.2`
3. 貪欲に予算まで選ぶ。同一トピックは最大 `k=3` 件まで。
4. 注入した ID を応答ログに残す（評価用）。

## 5. A3 正解データ生成（合成マルチセッション）

生成器がセッション列を生成し、各事実に既知ラベルを埋め込む:
- `truth_at(session)`: 各時点で真の事実（旧版→新版の変化を含む）
- `is_confidential`, `is_noise`, `is_duplicate`, `should_be_deleted_at`
- 暗黙の矛盾（例: 「来月大阪へ引っ越す」と 3 週間後の「東京オフィスに通勤」）を意図的に混ぜる

ラベルは生成時に確定し、人間の判断には頼らない。

## 6. A5 誤削除対策

- `dry-run` が既定（`apply` を呼ばない）
- マニフェスト適用前の状態を Undo ジャーナルへ記録（B4）
- `archive`（検索対象外・保存）と `quarantine`（要確認）を用意し、物理削除は明示操作のみ

## 7. A6 削除の意味論

| 種類 | 対象 | 効果 |
| :--- | :--- | :--- |
| 論理削除 | レコードの状態 | 検索・注入・一覧（既定）から外れる。本文は残る |
| 物理削除 | 本文・派生要約・メタデータ | 復元不可。DAG の子孫にも伝播 |

**物理削除のアルゴリズム**
1. 対象 `id` をルートに、`derived_from` の逆辺（子 → 親の参照）を BFS で辿り、影響集合 `S` を求める（循環は検出して停止）。
2. `S` の各要素を検証（他に残すべき祖先が無いか）。
3. トランザクション開始 → `S` の本文を削除し、`tombstone`（id・削除時刻・理由のみ）を残す。
4. マニフェストを更新し、ジャーナルに記録して commit。
5. 外部ストア（Vector DB 等）は `capabilities().physical_delete` に応じてアダプタが翻訳する。

## 8. キュレーションパイプライン（既存資産の再利用）

1. **Stage 0**: 空・SHA-256 完全重複を除外（決定論・0 ms）
2. **Stage 2**: 価値・機密ゲート（`noul` バッチ、ローカル優先。外部送信ゼロを既定）
3. **クラスタリング**: 話題の同一性（文字 n-gram TF-IDF ＋ 既存の類似度。短文では `topic` 一致も併用）
4. **Stage 3**: クラスタ内で現在版を特定（`DecisionSorter`、双時間の `valid_to` 更新。必要時のみ上位モデルへ）
   - **時間メタデータ連携（2026-12-16 追補）**: 本文中に版番号や日付が無い記憶ストリームでは、内容だけでは新旧を判定できない（MemoryAgentBench / LongMemEval 評価で確認）。そのため `curate_memory()` は `stage3_temporal_mode` で時間情報（`valid_from` と入力到着順 `arrival_seq`）の扱いを明示指定できる：
     - `content_only`: 本文のみを渡す（従来のアブレーション・再現用）。
     - `prompt`: Stage 3 の比較テキスト先頭と矛盾確認プロンプトへ `[Recorded: <valid_from> | Arrival #<seq>]`（`valid_from` が無ければ `[Arrival #<seq>]`）を付与し、基準文にも「本文に明示的な日付・版番号があればそれを優先し、無ければ記録時刻・到着順を使う」旨を明記する。クラスタリング時の類似度計算には混ぜない。
     - `prompt_prior`: `prompt` に加え、ペア比較 $(i, j)$ のログオッズへ反対称な時間事前バイアス $\lambda \cdot \mathrm{sign}(t_j - t_i)$（既定 $\lambda = 1.0$、$t$ は正規化 `valid_from` 優先・同値/欠損時は `arrival_seq`）を加算する。モデルが内容から強い確信で逆転を示したとき（$|\mathrm{logit}(p)| > \lambda$）は内容を優先して到着順を覆せる一方、内容が曖昧なときは時間順に安定収束する。
     - `metadata_only`: クラスタ内を `(valid_from, arrival_seq)` 昇順で決定論的に並べ、Stage 3 のモデル呼び出しを 0 にする（時刻・到着順が完全に信頼できる追記ストリーム向けベースライン）。
5. **マニフェスト生成**: `keep_latest` / `archive_stale`（superseded_by）/ `exclude_noise` ＋ `stats`

## 9. B3 並行性

- キュレーションは**スナップショット**を読んでマニフェストを作る
- `apply` は `expected_revision` 付き（楽観ロック）。競合したら最新スナップショットで再生成
- ファイル型は書き込みを 1 プロセスに限定（ロックファイル `.lock`）

## 10. B4 クラッシュ安全性

- すべての書き込みは「一時ファイル → `os.replace`」（原子置換）
- `apply` は「ジャーナル記録 → 変更 → ジャーナル commit」の順に実行
- 既存の `ux_ops.undo_last_transaction` と同じジャーナル構造を使い、起動時に未 commit のトランザクションを検出して巻き戻す

## 11. M-06 ハイブリッド境界（核心）

**仮説**: 文脈をまたぐ暗黙の矛盾（例: 引っ越しと通勤の矛盾）はローカル 2B では検出できず、明示的な矛盾（同じトピック・同じ語彙）は検出できる。

**エスカレーション条件**（`uncertain_only`）:
- `ambiguous_pairs` が空でない
- `CurlRatio > 0.15`
- 最新候補と次点のスコア差 `< 0.5`
- または `topic` が同じで `text` の類似度が低い（暗黙矛盾の候補）

**比較条件**: ローカル単独 / ハイブリッド（always）/ ハイブリッド（uncertain_only）/ クラウド単独
**指標**: 矛盾の検出率・誤検出率・外部送信数・呼び出し数・コスト

## 12. C5 パッケージ配置（要ユーザー判断）

| 観点 | A: 既存 `systemone-pathfinder` に追加 | B: `systemone-memory` として分離 |
| :--- | :--- | :--- |
| 発見性 | 既存の MCP サーバーに 3 ツール追加で、既存ユーザーに届く | 記憶特化で名前が明確、別の検索面を持てる |
| 配布コスト | 既存の Registry / Glama / PyPI / Docker をそのまま使える（低） | 配布先を二重に維持（中） |
| スコープ | 9→12 ツールで肥大化、TDQS の一貫性が薄れる | 記憶専用の小さなサーバーで TDQS が高い |
| 互換性 | 既存 86 テストへの影響は小さい | 完全独立で既存に影響なし |
| 推奨 | | **B（Rev.1 は分離）**。記憶は用途が広く、サーバーが小さいほど説明が明確になる。ただし論文の貢献はパッケージ非依存 |

## 13. 非機能要件

- 外部依存ゼロ（標準ライブラリのみ）
- 1,000 エントリのキュレーションが 60 秒以内（ローカルモデル除く）
- API キー・個人情報をログに残さない（`sensitivity` を尊重し、機密本文はハッシュのみ記録）
- すべての判断に理由（reason）と出典を付ける

## 14. 用語

- **記憶**: エージェントがセッションをまたいで保持する事実・経験の集合
- **キュレーション**: 何を残し、何が現在の真実か、何を忘れるかを決める整理
- **定着（consolidation）**: 確定した知識をパラメータ等へ焼き込む下流工程（Rev.1 対象外）
- **双時間**: 「事実が真だった期間」と「システムがそれを知った期間」を別に持つこと
- **マニフェスト**: ストアへ適用する判断の指示書（keep / archive / exclude / superseded_by）

## 15. 承認が必要な分岐

1. **C5**: 既存パッケージ拡張（A）か分離（B）か → 推奨は B
2. **ローカル小型 LLM 候補**（ベースライン用）: **Qwen3.5-4B（4B 級・決定）**。3B〜8B 級の要件を満たす（Q8_0・64K コンテキスト・llama.cpp で稼働。thinking の扱いは `18_sleep_memory_eval_prereg.md` の追記ログで固定）
3. **合成コーパスの規模**: 例 30 セッション × 平均 20 事実 = 600 事実（Rev.1 の推奨）
