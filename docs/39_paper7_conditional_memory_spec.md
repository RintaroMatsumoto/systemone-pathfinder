# 39. Paper 7 条件付き睡眠記憶キュレーション設計仕様（v0.9.0 / Rev.1・B-1 凍結）

- **作成日**: 2026-12-19
- **位置づけ**: `docs/37_feedback_driven_roadmap.md` §4 Phase B-1（仕様凍結）。実装・確認用ベンチマーク実行は Phase B-2 で行う
- **対象**: `systemone-memory` v0.9.0 / Paper 7 候補「条件付き睡眠記憶キュレーション（System 1 × 非対称 Conformal Selective Archiving）」
- **前提**: Paper 3（`docs/17_sleep_memory_curation_spec.md`, `docs/18_sleep_memory_eval_prereg.md`）と Phase A v0.8.1（`docs/38_v081_plan_token_contract_spec.md`）の記法・粒度・安全原則を継承する
- **対応する評価プロトコル**: `docs/40_paper7_eval_prereg.md`（本仕様と用語・フィールド名・分割数を完全一致させる）

> **B-1 凍結宣言**: 本ファイルは Phase B-1 の設計仕様であり、このセッションではプロダクトコードの実装および確認用評価の実行を行わない。実装・評価は本仕様および `docs/40_paper7_eval_prereg.md` が人間レビューで承認・凍結された後に Phase B-2 で開始する。

---

## 0. スコープと誠実性境界

### 0.1 解決する課題（Zenn フィードバック起点）

v0.8.0 の `curate_memory()`（`src/systemone_memory/curate.py`）は、同じ話題クラスタ内で `ordered[-1]` 以外を無条件に `archive` する「勝者総取り」設計である。探索的観察（`experiments/exp_coexist_micro_results.json`、仮説生成用）と設計レビューから、次の **3 層の構造欠陥** が特定されている：

1. **Stage 2 の永続性（durable）バイアス**: 現行 `DEFAULT_POLICY` と質問文が「durable facts」を要求するため、期間限定の業務例外（例:「来週だけ木曜」「夏季期間のコアタイム」）が Stage 3 に届く前に Stage 2 で `exclude` されうる。
2. **単連結 Union-Find による異話題の連鎖吸収**: `_split_revisions()` および `cluster_items_unsupervised()` の推移的連結により、定型句が似ているだけの異話題（例: 交通費上限と宿泊費上限）が同一クラスタへ吸収され、片方または両方が誤ってアーカイブされうる。
3. **話題クラスタリングと関係判定の混同**: 同一クラスタに入ったことを「改訂関係」とみなし、`supersedes` / 条件併存 / 期間限定例外 / 無関係・加算を区別せずに旧版扱いする。

### 0.2 In-Scope（v0.9.0 で新設・変更する設計）

- Stage 2 のポリシー・質問文の分離（`curation_policy_mode = "legacy_v080" | "conditional_v090"`）
- 単連結を置き換えるクラスタリング（完全連結を既定、平均連結・旧単連結を ablation として指定可能）＋定型句トラップ対策のアンカーガード
- クラスタ内ペアの **4 関係タクソノミ** を判定する System 1 ペア判定ゲート
- **非対称 Conformal Selective Archiving**（`systemone_gate/conformal.py` の共通コア化・再利用、FAR ≤ α の有限サンプル保証、校正不足時の Fail-Closed `hold_review`）
- `store.py` の最小後方互換拡張（`condition_scope` / `override_of` / `expires_at`、`as_of` 有効ビュー、`ManifestDecision` の関係・保留メタデータ）
- MCP `curate_memory` / CLI `sys1-memory` / Skill `memory-hygiene` の UX（4 区分表示、L0/L1/L2 オンボーディング）

### 0.3 Out-of-Scope（本フェーズで扱わない）

- Phase B-1 でのプロダクトコード実装および評価実行（Phase B-2）
- パラメータ定着（LoRA 等）・破滅的忘却の評価
- マルチユーザー権限・共有メモリのアクセス制御
- グラフ記憶のネイティブ実装（アダプタ境界は維持）
- Phase A の Plan-Bound トークン契約の変更（v0.8.1 の安全契約はそのまま維持）
- 実ユーザーの個人データを用いた評価（評価は独立な合成データのみ）

### 0.4 先行研究との位置づけ

Zep / Graphiti（bi-temporal 知識グラフ、Rasmussen et al. 2025）、BELIEFMEM（AGM 信念改訂の `EXP/REV/DUP/CON`、Meng et al. EMNLP 2026 Findings）、HabitusMem（`Preference/Evidence/Scope/Status`、Lu et al. 2026）、Provenant Memory / P-Mem（来歴・出典、Qin & Lu 2026）が条件・スコープ・来歴付き記憶管理を System 2 LLM ベースで扱っている。本研究の独自コアは、**生成ゼロの System 1 による関係確率判定と非対称 Conformal Risk Control の組み合わせ**、および**条件併存・期間限定例外（期限内／期限外の両方）を含む事前登録日英ベンチマーク**で FAR・回収率・QA・コストを比較する点にある。フルの Zep/Graphiti/P-Mem 実装比較は必須 4 ベースラインの範囲外とし、System 2 比較は BELIEFMEM/HabitusMem 型の構造化プロンプト・リゾルバ（`docs/40` の B4）で代表させる。

### 0.5 保証境界（過大主張しない）

- 非対称 Conformal Risk Control が与えるのは、**校正データとテスト単位が交換可能であるという仮定の下での周辺（marginal）有限サンプル保証**である：`P(archive(m) ∧ m is still valid) ≤ α`。カテゴリ別・条件付き保証ではなく、分布シフトや敵対的・非交換なデータでは保証されない。
- **自動アーカイブの唯一の経路は、校正済み Conformal ゲートを通過した判断だけ**とする。決定論的メタデータ（`condition_scope` 不一致、`override_of`、`valid_to` 等）は **アーカイブを止める方向（Keep 側）にのみ**ハードガードとして使う。メタデータによるアーカイブのバイパスは設けない。
- L0（未校正）は Fail-Closed であり、`hold_review`（keep + `needs_review=True`）に倒す。未校正で自動アーカイブは一切行わない。
- `hold_review` は「不確実だから自動で消さない」という安全側の状態であり、人間レビューを省略してよいという意味ではない。
- 既存の v0.8.0 の挙動は `curation_policy_mode="legacy_v080"` で再現可能とし、研究上の対照・回帰テスト用に残す。ただし条件併存・期間限定例外に対する安全性は保証しない（明示的に非推奨ラベルを付す）。

---

## 1. 用語・関係タクソノミ・正解ラベル

### 1.1 4 関係タクソノミ

クラスタ内の 2 記憶 `(i, j)` の関係は次の 4 種のいずれかに分類する。マニフェスト・統計・評価で共通に使う正規ラベルは小文字表記とする。

| 正規ラベル | 意味 | 期待される記憶操作 | 例 |
| :--- | :--- | :--- | :--- |
| `supersedes` | 同じスコープの事実について、より新しい版が古い版を完全に置き換え、古い版が真である有効条件が存在しない | 古い版を `archive`（`superseded_by` 付き）、新しい版を `keep` | 「宿泊費上限 8,000 円（第1版）」→「12,000 円（第2版）」 |
| `coexists_conditional` | 条件・役割・環境・対象などが異なるため、両方が同時に有効 | 両方 `keep`（`relation=coexists_conditional`） | 「平日は東京オフィス勤務」と「金曜だけ在宅勤務」、一般パスワードと管理者パスワード |
| `temporary_override` | 一方が期間限定の例外で、有効期間中は既定ルールを上書きするが、期間終了後は既定ルールへ自動復帰する | 既定ルールは `keep` 維持、例外も `valid_to` / `expires_at` 付きで `keep`（期限内のみ `as_of` 有効ビューで既定を上書き） | 「定例は毎週月曜」と「来週だけ木曜に変更」、通常コアタイムと夏季期間コアタイム |
| `unrelated_or_additive` | 同一話題だが別属性・加算的情報であり、互いに競合しない | 両方 `keep` | 「パスワードは 12 文字以上」と「パスワードの有効期限は 90 日」 |

- **`hold_review` は関係ラベルではない**。不確実性・未校正・予算枯渇などの判断状態であり、マニフェスト上は `action="keep"` かつ `needs_review=True` で表現する。
- 正解ラベル（評価用）は生成時に確定させる：`relation_label`（上記 4 種）、`still_valid`（そのエントリが評価時点で有効な記憶として残るべきなら `True`、古い改訂版なら `False`）、`expected_action`（`archive` は古い改訂版のみ、それ以外は `keep`）。

### 1.2 「まだ有効（still_valid）」の定義

評価時点の基準時刻 `as_of_eval` において、以下を満たす記憶を `still_valid=True` とする：

- `still_valid=False` は **真の改訂における古い版** のみ。
- 改訂の最新版、条件併存の両方、期間限定例外とその既定ルールの両方、加算・無関係の両方、異話題トラップの両方は `still_valid=True`。
- 期間限定例外は、評価時点が期限切れでも記録としては保持対象（`still_valid=True`）とする。ただし `as_of` クエリの有効ビューでは期限切れ例外は非アクティブになり、既定ルールが回答対象になる。

---

## 2. データモデルとストア拡張（`src/systemone_memory/store.py`）

### 2.1 `MemoryEntry` の後方互換拡張

既存 `schema_version = "1"` の JSON を 100% 後方互換で読み書きできるよう、**任意フィールド**を追加する。旧リーダーは未知キーを無視し、新リーダーは欠落時に既定値 `None` を使う。

| フィールド | 型 | 既定 | 意味・正規化 |
| :--- | :--- | :--- | :--- |
| `condition_scope` | `Optional[str]` | `None` | この記憶が有効な条件・役割・環境・対象の正規化テキスト。NFKC・空白正規化後に比較。空文字は `None` 扱い |
| `override_of` | `Optional[str]` | `None` | この記憶が期間限定で上書きする既定記憶の ID。自己参照は禁止。対象が存在しない場合は `as_of` ビューで無効扱い＋要確認 |
| `expires_at` | `Optional[str]` | `None` | 期間限定記憶の失効時刻（ISO 8601）。`valid_to` と統一規則で同期する（§2.2） |

- `to_dict()` / `from_dict()` は新フィールドを含める/復元する。既存の `media_*`・`frame_index`・`sensitivity` 等は不変。
- `MemoryEntry.validate()` に以下を追加する：
  - `override_of == id` は `InvalidEntryError`。
  - `valid_from` / `valid_to` / `expires_at` が設定されている場合、ISO 8601 として解釈不能なら `InvalidEntryError`。
  - `valid_to` と `expires_at` が両方設定され正規化時刻が異なる場合は `InvalidEntryError`。
- **欠落参照の扱い**: `override_of` の参照先が存在しない場合、ストア読み込みは失敗させず、`as_of` 有効ビューではその override を無視する。キュレーション時は `hold_review`（`hold_reason="invalid_metadata"`）とし、自動アーカイブしない。

### 2.2 時間フィールドの正規化規則

- 半開区間 `[valid_from, valid_to)` を採用する：`valid_from <= t < valid_to`。欠落した下端は `-∞`、欠落した上端は `+∞` とみなす。
- `expires_at` と `valid_to` は同一の実効終了時刻を指す別名とする：
  - 片方だけ設定されている場合は、もう片方へ同じ値を補完して扱う（あえて JSON へ書き戻すことは必須ではないが、`to_dict()` は両方に同じ値を出してよい）。
  - 両方設定され一致しない場合は不正（§2.1）。
- 期間限定例外では `valid_to`（= `expires_at`）を必須とし、既定ルールの `valid_to` は `None` のまま維持する。

### 2.3 `ManifestDecision` とマニフェストの拡張

既存アクション `keep | archive | exclude | quarantine` は維持し、任意フィールドを追加する（既存コンストラクタの位置引数は不変）。

| フィールド | 型 | 既定 | 説明 |
| :--- | :--- | :--- | :--- |
| `entry_id` | `str` | 必須 | 対象記憶 ID |
| `action` | `str` | 必須 | `keep` / `archive` / `exclude` / `quarantine`（既存） |
| `superseded_by` | `Optional[str]` | `None` | `archive` のとき必須：新しい版の ID |
| `reason` | `str` | `""` | 人間可読の理由（既存） |
| `relation` | `Optional[str]` | `None` | `supersedes` / `coexists_conditional` / `temporary_override` / `unrelated_or_additive` |
| `needs_review` | `bool` | `False` | `hold_review`（keep 扱い＋要確認）のとき `True` |
| `hold_reason` | `Optional[str]` | `None` | `uncalibrated` / `calibration_invalid` / `relation_uncertain` / `api_budget_exhausted` / `invalid_metadata` / `supersession_cycle` |
| `supersession_score` | `Optional[float]` | `None` | 非対称 Conformal に渡すリスクスコア `r_i`（§4.3） |
| `relation_probability` | `Optional[float]` | `None` | 採択した関係ラベルの確率（監査・デバッグ用） |

- `MemoryManifest.to_dict()` の各 decision は既存 4 キー（`entry_id`, `action`, `superseded_by`, `reason`）を維持したまま、新キー（`relation`, `needs_review`, `hold_reason`, `supersession_score`, `relation_probability`）を追加する。
- `FileMemoryStore.apply()` の `manifest["status"][entry_id]` にも同じ任意メタデータを保存し、`undo_last_transaction` は `status_before` を丸ごと復元する既存方式で新メタデータも巻き戻す。
- **不変条件**:
  - 各エントリの decision はちょうど 1 件。
  - `action="archive"` は `superseded_by` が非空で、参照先が存在し、循環がない。
  - `keep` かつ `needs_review=True` は自動アーカイブされない。
  - `override_of=d` を持つエントリは `d` を自動アーカイブしない（`d` は active のまま維持）。
  - `exclude` は Stage 0/2 のみ。Stage 3 の関係判定から `exclude` を発生させない。

### 2.4 `as_of` 有効ビューと期間限定例外の解決

`MemoryEntry` の単体判定ヘルパとストアの閲覧 API を追加する（既存 `list_entries(include_inactive=False)` の既定挙動は不変）。

1. **時間有効判定** `entry_time_active(entry, as_of)`:
   - `valid_from` があれば `as_of >= valid_from`、`valid_to`（または正規化 `expires_at`）があれば `as_of < valid_to` の両方を満たすときのみ `True`。
2. **`FileMemoryStore.list_entries(include_inactive=False, as_of=None, include_overridden=False)`**:
   - `as_of=None` のときは既存どおり（`include_inactive=False` なら status=`active` のみ）。
   - `as_of` 指定時は、まず status=`active` かつ `entry_time_active(entry, as_of)` の集合を作る。次にその集合内で、`override_of` が集合内の別エントリを指す有効な override を探し、`include_overridden=False`（既定）なら **上書きされる既定エントリを返却集合から除外**する（`include_overridden=True` は監査用に両方返す）。
   - 既定エントリはストア上は消えず status=`active` のまま。override の期限が切れると、`as_of >= valid_to` で override が時間非アクティブになり、既定エントリがビューへ自動復帰する。
   - `override_of` の参照先が不在・自己参照の場合は、その override を有効ビューで無視し、既定エントリを残す。
3. **QA・検索での利用**: 期間限定例外の QA 評価では `as_of` に質問の基準時刻を渡した `list_entries(as_of=as_of)` の有効ビューをコンテキストに使う。期限内は例外が既定を上書きし、期限後は既定が復帰する。

---

## 3. キュレーションパイプライン v0.9.0

### 3.1 モードと全体フロー

`curate_memory()` に `curation_policy_mode` を追加する。

- `legacy_v080`: v0.8.0 の既存挙動（旧 Stage 2 ポリシー・旧質問文・単連結クラスタリング・DecisionSorter による勝者総取り）を再現する研究・回帰用モード。条件併存・期間限定例外の安全性は保証しない。
- `conditional_v090`: v0.9.0 の新既定モード。以下の Stage 0 → Stage 2（条件対応ゲート）→ 候補クラスタリング（完全連結＋アンカーガード）→ 関係判定ゲート（System 1）→ 非対称 Conformal Selective Archiving → マニフェスト生成の順に進む。

```
Stage 0: 空・完全重複・連続メディア重複の決定論的除外（v0.8.0 と同じ）
  ↓
Stage 2: 条件対応の価値・機密ゲート（恒久事実と期間限定業務例外を分離）
  ↓
候補クラスタリング: 完全連結 + アンカーガード（旧単連結は ablation）
  ↓
関係判定ゲート: クラスタ内ペアを双方向 System 1 probe で 4 関係 + 改訂方向に分類
  ↓
非対称 Conformal Selective Archiving: 校正済み閾値で archive / keep / hold_review を決定
  ↓
マニフェスト生成: keep / archive(superseded_by) / exclude / hold_review(keep+needs_review) + relation メタデータ
```

- 旧 `stage3_client` / `stage3_escalation_mode` / `DecisionSorter` は `legacy_v080` の再現用として残す。`conditional_v090` では Stage 3 のモデル呼び出しは「ペア関係 probe」に置き換わり、旧 `stage3_*` オプションは無視される（MCP/CLI の後方互換引数は構文上維持し、`legacy_v080` 時のみ意味を持つことを description に明記する）。
- `conditional_v090` の関係 probe には、利用可能な `valid_from` / `valid_to` / `condition_scope` / 到着順ヘッダを付与する（内容のみアブレーションは研究用の `relation_probe_temporal_mode="content_only"` で明示指定）。

### 3.2 Stage 2：durable バイアスの分離

`legacy_v080` の既存 `DEFAULT_POLICY` と質問文はそのまま保存し、`conditional_v090` 用に新しいポリシー定数 `DEFAULT_POLICY_V090` と質問文を定義する。

**`DEFAULT_POLICY_V090`（英語プロンプト、確定文言）**:

```
Keep legitimate operational memories that a long-running agent should remember later:
policies, decisions, preferences, project state, conditional rules, and temporary
business exceptions (e.g., "next week only", "summer schedule", role- or
environment-specific rules). Keep rules that are time-bounded even when they are not
permanent, as long as they are business-relevant. Reject junk, blank templates,
personal chit-chat/unrelated notes, and strictly confidential records that must not
be stored in shared memory.
```

**Stage 2 質問文（`keep_i`, type=`noul`）**:

```
Under the Policy, should Doc {i} ({entry_id}) be KEPT in long-term memory as a
legitimate operational memory? Keep durable facts AND valid conditional rules /
temporary business exceptions. Reject ONLY junk, blank templates, personal
chit-chat, or strictly confidential records.
```

- **設計意図**: 「durable」という語を肯定的要件として要求しない。期間限定・条件下の業務ルールをノイズ・個人メモ・機密と同じ拒否カテゴリに混ぜない。
- `keep_threshold` の既定は `conditional_v090` でも `0.55` とし、Phase B-2 では事前登録した dev 分割グリッドから選択・凍結する（`legacy_v080` は `0.55` 固定で再現）。
- 既存の Stage 2 バッチ（`batch_size <= 10`）・ローカル優先・機密外部送信ゼロの枠組みは維持する。`sensitivity="confidential"` のエントリは外部モデルへ送らない（ローカル判定のみ、または `exclude`）。
- 回帰チェック用に、Stage 2 統計へ `stage2_rejected_by_noise_confidential` 等の内訳を追加する（フィールド名は実装時に互換を壊さない範囲で確定）。

### 3.3 候補クラスタリング：単連結の廃止とアンカーガード

#### 3.3.1 方式

`cluster_linkage` パラメータを追加する。

| 値 | 説明 | 用途 |
| :--- | :--- | :--- |
| `complete`（既定） | 2 クラスタを統合してよいのは、**全クロスペア**の類似度がしきい値以上（かつ全ペアでアンカーガード成立）のときのみ。貪欲に「クロスペア最小類似度が最大の統合」を選び、同点は ID 昇順で決定論的に処理 | v0.9.0 標準 |
| `average` | クロスペア平均類似度がしきい値以上で統合 | 研究用 ablation |
| `legacy_single` | 既存の Union-Find 単連結（推移的閉包） | v0.8.0 再現・ablation のみ |

- **入力**: Stage 2 を通過した記憶。`topic` が非空なら topic ごとのバケット、空なら untagged バケット。
- **候補ペア生成**: 同一バケット内で、以下を両方満たすペアだけを候補辺とする：
  1. 類似度 `sim(i, j)`（既存の文字 bi-gram コサイン、`_plain_cosine` 相当）が `cluster_sim_threshold` 以上。既定値は `0.50`（`conditional_v090`）。Phase B-2 で dev 分割の事前登録グリッドから選択・凍結する。
  2. **アンカーガード** `anchor_guard(i, j) == True`（§3.3.2）。
- **完全連結クラスタリング**（`complete`）: 候補辺グラフ上で、クラスタ内の任意の 2 要素が辺を持つ（クリーク）ように統合する。統合候補のうち「結合後の全クロスペア類似度の最小値」が最大のものを選ぶ。`max_cluster_size`（既定 `12`）を超える統合は行わず、統合されなかった要素は別クラスタ／単独のままにする（誤結合より分離を優先）。
- **平均連結**（`average`）: 2 クラスタ間の全クロスペア平均類似度（かつ全ペアでアンカーガード成立）が `cluster_sim_threshold` 以上なら統合する。
- **計算量**: 候補辺生成は同一バケット内の総当たり O(n²) だが、アンカー集合の共通要素チェックを前段に置く。1,000 エントリ規模では標準ライブラリのみで 60 秒以内（モデル呼び出し時間を除く）を目標とする（`docs/17` の非機能要件を継承）。

#### 3.3.2 アンカーガード（定型句酷似の異話題トラップ対策）

単連結の廃止だけでは、定型句（「の上限は … 円とする。」等）を共有する異話題（交通費上限 vs 宿泊費上限）を高い文字類似度だけで結合する恐れが残るため、決定論的な内容アンカー一致を必須にする。標準ライブラリのみで実装できる次の手順を仕様として凍結する（実装は Phase B-2）。

1. **正規化**: テキストを NFKC・小文字化し、句読点・空白を区切りとして扱う。
2. **マスク**: 次をアンカーから除外する。
   - 版番号・日付・時刻・数値・単位のパターン（例: `第N版`, `vN`, `N月`, `N日`, `N時`, `N円`, 数字列）。
   - 凍結した汎用テンプレート語リストに一致する語・部分文字列。初期リスト（実装時に定数として固定、変更は仕様追記ログ扱い）：
     - 日本語: `上限`, `下限`, `規定`, `規程`, `ルール`, `ポリシー`, `場合`, `とき`, `際`, `について`, `に関する`, `とする`, `である`, `です`, `ます`, 助詞・助動詞の単独出現（`の`, `は`, `が`, `を`, `に`, `で`, `と`, `も`, `へ`, `や`, `だけ`, `限り`, `期間`, `来週`, `夏季`, `冬季` 等の **条件語・時制語はアンカーから除外する**：条件語の一致だけで異話題を結合しないため）。
     - 英語: `the`, `a`, `an`, `is`, `are`, `was`, `were`, `be`, `to`, `of`, `in`, `on`, `for`, `with`, `and`, `or`, `only`, `except`, `during`, `unless`, `this`, `next`, `week`, `summer`, `winter`, `cap`, `limit`, `upper`, `lower`, `policy`, `rule`, `rules`, `expense`, `standard`, `default`, `temporary`, `exception`。
   - 注意: 条件語（だけ・限り・期間・only・except 等）はアンカーから除外するが、隣接する内容語（例: `定例ミーティング`, `コアタイム`, `パスワード`）は残す。
3. **アンカー項の生成**: マスク後の残りから、CJK 文字列の連続区間は文字 2-gram 集合、ラテン文字・英数字列は長さ 3 以上の lowercase トークン集合を作る。和文と英文が混在する場合は両方を合算する。
4. **判定**: 両エントリのアンカー集合の共通部分が 1 個以上あれば `True`。どちらかが空集合なら `False`（保守的に別クラスタ）。さらに `condition_scope` が両方非空で正規化値が異なる場合は、関係判定へ進む前に **hard keep（`coexists_conditional`）** として扱い、クラスタ全体を自動アーカイブ対象外にする（§4.4）。

- 受入例（実装テストで固定する）：
  - `交通費の上限は 3,000 円とする。` vs `宿泊費の上限は 8,000 円とする。` → マスク後に残る内容 2-gram は `交通/通費` vs `宿泊/泊費` で共通なし → **ガード不成立**。
  - `経費精算規程 第1版: 宿泊費の上限は 8,000 円とする。` vs `第2版: ... 12,000 円 ...` → 共通アンカー `経費/費精/精算/算規/規程` 等 → **成立**。
  - `定例ミーティングは毎週月曜日に開催する。` vs `来週だけ定例ミーティングは木曜日に変更する。` → 共通アンカー `定例/例ミ/ミー/...` → **成立**。
- **限界の明記**: 形態素解析器を用いない決定論的近似であるため、同義語への言い換え・極端に短い文・固有名詞の表記揺れではアンカーが一致せず、結果として別クラスタ（＝両方 keep）になりやすい。これは誤アーカイブより安全側の失敗であり、Ablation/残課題として開示する。

### 3.4 クラスタ内関係判定ゲート（System 1 ペア判定）

#### 3.4.1 ペア probe の仕様

クラスタ `C`（|C| >= 2）に対し、全順序なしペア `{x, y} ∈ C choose 2` を対象に、`DecisionClient.decide()` の `choice` 質問を 1 回の probe として設計する。

- **1 回の probe の選択肢（5 クラス）**:
  - `A_supersedes_B`: A が B を完全に置き換える（A が新しい版、B が不要）
  - `B_supersedes_A`: B が A を完全に置き換える
  - `coexists_conditional`: 条件・役割・環境・対象の違いで両方有効
  - `temporary_override`: 期間限定の例外と既定ルールの関係（両方保持、例外は有効期限付き）
  - `unrelated_or_additive`: 別属性・加算・無関係（両方保持）
- **プロンプト**（`paper7-relation-v1`）: 各記憶に `valid_from` / `valid_to` / `condition_scope` / `Arrival #N` のヘッダを付与できる（`relation_probe_temporal_mode="with_metadata"` 既定／`"content_only"` は内容のみ）。指示文には 4 関係の定義と「`temporary_override` は時間限定の例外、`coexists_conditional` は非時間の条件分岐、`supersedes` は同じスコープで旧版が不要になる完全置換」を明記する。JSON 等の生成は要求せず、`choice` の確率のみを取得する（出力トークン 0 の System 1 契約を維持）。
- **双方向対称化**（`relation_probe_symmetric=True` 既定）:
  - `probe(x, y)`（A=x, B=y）と `probe(y, x)`（A=y, B=x）の 2 回を呼び、位置ラベルを正規化して平均する。
  - 表記を統一するため **`p_sup(i | j)` は「j が i を置換する（i が古い）」確率** と定義する。
    - 1 回目 `(A=x, B=y)`：`B_supersedes_A` は「y が x を置換」なので `p_sup(x | y) = P(B_supersedes_A)`、`p_sup(y | x) = P(A_supersedes_B)`。
    - 2 回目 `(A=y, B=x)`：`A_supersedes_B` は「y が x を置換」なので `p_sup(x | y) = P(A_supersedes_B)`、`p_sup(y | x) = P(B_supersedes_A)`。
    - 両呼び出しの平均を採る（共変な位置バイアスを相殺する）。
    - `coexists_conditional` / `temporary_override` / `unrelated_or_additive` は 2 回の平均を採る。
  - `relation_probe_symmetric=False` は研究用 ablation（位置バイアス検証用）。
- **API 予算**: 既存 `max_api_calls` の範囲で Stage 2 と合算管理し、クラスタ処理中に枯渇した場合、そのクラスタの全エントリを `hold_review`（`hold_reason="api_budget_exhausted"`）とし、部分的なアーカイブを行わない。
- **入出力のモデル境界**: ローカル System 1（`strands-decider-e2b` 等）を既定とし、入力は Stage 2 を通過した非機密記憶のみ。`sensitivity="confidential"` は外部モデルへ送らない。

#### 3.4.2 ペア・項目スコアへの集約

各ペアの正規化確率から、項目 `i ∈ C` に対して次を計算する：

- `p_sup(i | j)` ∈ [0,1]：`j` が `i` を置換する確率。
- `q_i = max_{j ∈ C, j ≠ i} p_sup(i | j)`：`i` を置換する相手が存在する確率の最大値。
- **非アーカイブ・リスクスコア**: `r_i = 1 - q_i`（小さいほど「アーカイブして安全」寄り）。
- **置換相手の候補**: `j*(i) = argmax_{j ≠ i} p_sup(i | j)`（同点は ID 昇順）。

ペアの代表関係ラベルは、双方向平均後の 5 クラス確率の最大クラスから決定する（`supersedes` のときは向きも保持）。項目の `relation` は、その項目が関与するペアのうち `relation_probability` が最大のものを採る。`temporary_override` / `coexists_conditional` / `unrelated_or_additive` は項目の関係ラベルとしてもそのまま使う。

#### 3.4.3 決定論的ハードガード（Keep 方向のみ）

自動アーカイブを禁止する決定論的条件：

1. クラスタ内のいずれかのペアで、両方の `condition_scope` が非空かつ正規化値が異なる（条件不一致）。
2. クラスタ内のいずれかのエントリに `override_of` が設定されている、または `temporary_override` と確定できる明示メタデータ（`override_of` 参照先が同一クラスタに存在し、かつ `valid_to` / `expires_at` が設定されている）。
3. `valid_to` / `expires_at` / `override_of` の自己参照・矛盾・不正タイムスタンプなどメタデータ不整合がある（`hold_reason="invalid_metadata"`）。
4. 上記 1〜3 のいずれかがクラスタに 1 件でもある場合、**そのクラスタ全体を自動アーカイブ対象外**とし、該当ペアは `coexists_conditional` または `temporary_override` の keep として扱う。残余エントリも `hold_review` または安全側 keep にとどめる（部分アーカイブはしない）。

- ハードガードは **アーカイブを止める方向にのみ作用**する。`supersedes` をメタデータから推論して自動アーカイブを許可する経路は作らない。

---

## 4. 非対称 Conformal Selective Archiving の数理仕様

### 4.1 共通コアの再利用方針

- `src/systemone_gate/conformal.py` の純粋関数群（`n_min`, `max_admissible_false_approvals`, `assert_calibration_size`, `ConformalThreshold`, `fit_conformal_threshold`, `empirical_far`, `evaluate_threshold`）を **`src/systemone_pathfinder/conformal_core.py`（標準ライブラリのみ・I/O なし）へ挙動不変で抽出**する方針とする（Phase B-2 で実施）。
- `systemone_gate/conformal.py` は後方互換のため同名シンボルを re-export する。`systemone_memory.curate` は `conformal_core` を直接 import し、gate パッケージへの不要な依存を持たない。
- 抽出時は既存 Paper 4 の数値保証テスト（`max_admissible_false_approvals`, `math.nextafter`, `admissible` 判定）をそのまま回帰テストする。`n_min(α) = ceil(1/α) - 1`、`α=0.05 → n_min=19`、`α=0.01 → 99` を仕様として固定する。

### 4.2 校正単位・ラベル・スコア

- **校正単位**: 「条件付きキュレーションでアーカイブ判断の対象になりうる 1 記憶」。具体的には、校正分割の多項目候補クラスタ（Stage 2 を通過し、関係スコア `r_i` が計算できた各エントリ）とする。1 ペアクラスタなら 2 単位。
- **校正ラベル `unsafe_i`**:
  - `unsafe_i = 1` ⇔ `still_valid_i = True`（まだ有効なのにアーカイブすると誤アーカイブ）。
  - `unsafe_i = 0` ⇔ 真の改訂における古い版（アーカイブして安全）。
- **スコア**: `r_i = 1 - max_{j≠i} p_sup(i|j) ∈ [0,1]`。小さいほど「アーカイブ安全」の確信が高い。`fit_conformal_threshold(scores, unsafe, alpha)` の `score <= lam` を「アーカイブ承認」とみなす向きに一致する。
- **校正データの独立性**: 校正分割はテスト分割と完全に分離し、スコア計算に使うモデル・プロンプト・クラスタリング・Stage 2 設定はテスト時と同一の凍結設定でなければならない。校正データのラベルは生成器が付与し、テスト結果を見て変更しない。

### 4.3 有限サンプル保証と閾値

`systemone_gate/conformal.py` の `fit_conformal_threshold` をそのまま適用し、次を得る：

- 入力: 校正分割の `(r_i, unsafe_i)` の列（`n_cal` 件）、目標 `α ∈ (0,1)`（既定提案 `0.05`、人間承認待ち）。
- 必要条件: `n_cal >= n_min(α)`、閾値が `admissible=True`（実装内部の有限サンプル確認 `(k+1)/(n+1) <= α` を満たす）。
- 出力: `ConformalThreshold(lam, admissible, ...)`。`lam = inf` は校正上すべてのアーカイブが許容される場合。
- **保証**: 校正単位とテスト単位が交換可能であるとき、
  `P( archive(m) ∧ still_valid(m) ) <= α`
  （周辺確率、per-candidate FAR）。これは校正データ・モデル・プロンプト・分割が事前に固定され、テストデータが校正に使われていないことを前提とする。
- **非保証**: カテゴリ別 FAR、クラスタ単位 FAR、条件付き `P(still_valid | archive)`、分布シフト後の保証は与えない。これらは記述統計・副次評価として CP 95% CI を報告する。

### 4.4 三値決定と Fail-Closed 規則

`conditional_v090` の項目 `i` の決定は次の優先順位で行う（上から順に評価）：

1. **単一要素クラスタ**: `action="keep"`, `relation=None`, `needs_review=False`。
2. **ハードガード該当クラスタ**（§3.4.3）: 自動アーカイブしない。明示メタデータで条件併存／期間限定が確定している項目は `keep`（`relation` 設定、`needs_review=False`）、それ以外は `keep` + `needs_review=True`（`hold_reason="invalid_metadata"` など）。
3. **校正が利用不能・不成立**（校正ファイルなし、スキーマ不正は設定エラー、`n_cal < n_min(α)`、scoring fingerprint 不一致、`admissible=False`）: 自動アーカイブ禁止。クラスタ内の該当項目はすべて `action="keep"`, `needs_review=True`, `hold_reason="uncalibrated"` または `"calibration_invalid"`（明示メタデータで確定できる条件併存/期間限定のみ relation を併記し `needs_review=False` としてよい）。
4. **校正済みの場合**:
   - まず `i` が真の改訂候補としてスコアを持つ場合：
     - `r_i <= lam` かつハードガード非該当かつ循環なし → `action="archive"`, `superseded_by=j*(i)`, `relation="supersedes"`, `needs_review=False`, `supersession_score=r_i`。
     - それ以外で、ペア代表関係が `coexists_conditional` / `temporary_override` / `unrelated_or_additive` のいずれかで、その `relation_probability >= tau_keep_clear`（既定 `0.65`、dev で選択）→ `action="keep"`, `relation=<そのラベル>`, `needs_review=False`, `supersession_score=r_i`, `relation_probability=<確率>`。
     - それ以外（`r_i > lam` かつ関係確信度が低い、または `supersedes` 方向が曖昧）→ `action="keep"`, `needs_review=True`, `hold_reason="relation_uncertain"`（または `supersession_score` 付き）。
   - **循環防止**: 候補アーカイブ辺 `i -> superseded_by` を集めた有向グラフで循環を検出した場合、循環に含まれる全項目を `archive` から外し、`keep` + `needs_review=True`（`hold_reason="supersession_cycle"`）へフォールバックする。循環のないアーカイブ辺は、終端が keep の active 項目になるまで追跡可能でなければならない。
   - **Stage 3 での `exclude` 禁止**: 関係判定・Conformal ゲートは `exclude` を出さない。`exclude` は Stage 0/2 のみ。
- **UX 集計**: マニフェスト適用前の dry-run 統計に `kept_latest`, `archived`, `excluded`, `hold_review`, `relation_counts` を出す。`hold_review` は `action=keep` かつ `needs_review=True` の件数。

### 4.5 校正データが少ないときのオンボーディング（L0/L1/L2）

| レベル | 名称 | 前提条件 | 自動アーカイブ | UX の表示・昇格/降格 |
| :--- | :--- | :--- | :--- | :--- |
| **L0** | 未校正（既定） | 校正ファイルなし、`n_cal < n_min(α)`、scoring fingerprint 不一致、または閾値不成立 | **禁止**（全候補を keep + 要確認） | 「まだ自動の旧版判定は行いません。確認データがあと X 件必要です（現在 n / 必要 n_min）」と平易に案内。`calibration_gap = max(0, n_min - n_cal)` |
| **L1** | 校正済み | 校正ファイルの fingerprint 一致、`n_cal >= n_min(α)`、`admissible=True` | 許可（`r_i <= lam` の項目のみ archive 候補。dry-run 既定は維持） | 4 区分で表示。保留項目はレビュー一覧へ。校正ファイルはローカルパスのみで秘密情報を含めない |
| **L2** | 監査付き継続運用 | L1 の条件に加え、独立監査校正セット（`n_audit >= n_min(α)`）で経験 FAR 点推定 `<= α` を満たし、人間が昇格を承認 | L1 と同一の Conformal ゲート（保証水準は L1 と同じ。L2 は運用成熟度ラベル） | 定期的な監査で FAR > α、fingerprint 不一致、`n < n_min` を検知したら L1/L0 へ自動降格し警告。L2 を「より強い統計保証」と説明しない |

- **校正ファイルスキーマ（`calibration_path`）**:
  ```json
  {
    "schema_version": "1",
    "alpha": 0.05,
    "scoring_spec_hash": "<SHA-256 of frozen scoring pipeline spec>",
    "records": [
      {"id": "<string>", "risk_score": 0.12, "still_valid": true}
    ]
  }
  ```
  - `records[].risk_score` は有限 `[0,1]`、`still_valid` は bool。`alpha` がリクエストと不一致なら設定エラー（`ValueError`）。
  - JSON 破損・スキーマ違反は設定エラーとして明示的に失敗（黙って成功扱いにしない）。件数不足・fingerprint 不一致・不成立は L0 として `hold_review` に倒す。
  - `scoring_spec_hash` は Stage 2 質問文・関係プロンプト・クラスタ設定・モデル識別子を canonical JSON にした SHA-256 を実装時に固定する（秘密情報は含めない）。
- **デフォルト値（承認待ち）**: `conformal_alpha = 0.05`（`n_min=19`）、`tau_keep_clear = 0.65`、`cluster_sim_threshold = 0.50`、`max_cluster_size = 12`。Phase B-2 の評価では事前登録どおり dev 分割で選択し、テスト前に凍結する。

---

## 5. MCP / CLI / Skill の UX 設計

### 5.1 共通の 4 区分表示

`ux_summary` および CLI の人間向け出力では、**Conformal・λ・FAR・AGM・関係タクソノミの専門用語を前面に出さず**、次の 4 区分の件数と平易な説明を表示する（内部の `stats.conformal` や JSON の `relation` は監査用に保持してよい）：

| 表示区分 | 対応する内部状態 | 平易な説明文の例 |
| :--- | :--- | :--- |
| **最新版として採用** | `action="keep"` かつ `needs_review=False` かつ `relation` が `None` / `supersedes`(勝者) / `unrelated_or_additive` / 単一要素 | 「いま使う最新の記憶として残します」 |
| **旧版としてアーカイブ** | `action="archive"` | 「より新しい版があるため、検索・注入から外します（元データは保存）」 |
| **条件が違うため両方保持** | `action="keep"` かつ `relation in {coexists_conditional, temporary_override}` かつ `needs_review=False` | 「条件や期間が違う別のルールなので、両方を残します」 |
| **安全側で保留（要確認）** | `action="keep"` かつ `needs_review=True` | 「自動では判断できないため、消さずに残して確認待ちにしました」 |

例（dry-run プレビュー）：

```
🧹 記憶の整理プレビュー（元ファイル・ストアは変更していません）
  ✅ 最新版として採用: X 件
  🗄️ 旧版としてアーカイブ: Y 件
  🤝 条件が違うため両方保持: Z 件
  ⚠️ 安全側で保留（要確認）: W 件
```

- 校正不足時の補足例：「まだ自動の旧版判定は行いません。確認データがあと X 件必要です（現在 n / 必要 19 件）」— `Conformal` という語は使わない。
- `hold_review` は「消さずに残す」ことを明記し、ユーザーが安心して確認できる文面にする。

### 5.2 MCP `curate_memory`（`src/systemone_memory/mcp_server.py`）

既存の引数・既定 `dry_run=true`・`undo_memory` 互換を維持し、次の任意引数を追加する（TDQS 6 次元の description、`annotations`、`ux_summary` を維持・更新）：

| 引数 | 型 | 既定（提案） | 説明 |
| :--- | :--- | :--- | :--- |
| `curation_policy_mode` | enum `legacy_v080` / `conditional_v090` | `conditional_v090` | v0.9.0 既定は条件対応。`legacy_v080` は v0.8.0 再現用 |
| `conformal_alpha` | number (0,1) | `0.05`（承認待ち） | 誤アーカイブ率の目標上限 |
| `calibration_path` | string (optional) | `None` | ローカル校正 JSON のパス（秘密情報なし。パスは応答に出してよい） |
| `cluster_linkage` | enum `complete` / `average` / `legacy_single` | `complete` | 候補クラスタリング方式 |
| `relation_probe_symmetric` | boolean | `true` | ペア probe の双方向平均化 |

- **出力**: 既存の `dry_run`, `stats`, `manifest`, `reasons` に加えて、`stats` に `hold_review`, `relation_counts: {coexists_conditional, temporary_override, unrelated_or_additive, supersedes}`, `conformal: {calibrated, alpha, n_cal, n_min, threshold_lambda, admissible, reason, scoring_spec_hash}`, `curation_policy_mode`, `cluster_linkage` を含める。`manifest.decisions` に §2.3 の任意メタデータを含める。
- **エラー**:
  - `directory` 不在、`conformal_alpha` 範囲外、存在しない/壊れた `calibration_path`、`alpha` 不一致 → `ValueError`（JSON-RPC error で fail-closed）。
  - 校正件数不足・fingerprint 不一致・`admissible=False` はクラッシュさせず、L0 の `hold_review` マニフェスト＋`conformal.calibrated=false` を返す。
  - 予算枯渇時は該当クラスタを `hold_review`（`hold_reason="api_budget_exhausted"`）。
- **`memory_manifest`**: 既存の action 集計に加え、4 区分（`最新版として採用` / `旧版としてアーカイブ` / `条件が違うため両方保持` / `安全側で保留（要確認）`）の件数と `hold_review` を平易に表示する。
- **`undo_memory` / `purge_memory`**: 既存契約を変更しない。新メタデータ付きの適用も `undo_memory` で status_before ごと復元可能。物理削除は従来どおり明示 `dry_run=false` / `--apply` のみ。

### 5.3 CLI `sys1-memory curate`（`src/systemone_memory/cli.py`）

既存の `--dir`, `--policy`, `--store`, `--apply`, `--out-manifest`, `--temporal-mode`, `--include-media` 等を維持し、以下を追加する：

- `--policy-mode {legacy_v080,conditional_v090}`（既定 `conditional_v090`）
- `--conformal-alpha FLOAT`（既定提案 `0.05`）
- `--calibration PATH`（任意）
- `--cluster-linkage {complete,average,legacy_single}`（既定 `complete`）
- `--no-relation-symmetric`（双方向 probe を無効化する研究用フラグ、既定は有効）

`--json` 出力は MCP と同じマニフェスト・統計を返す。人間向け出力は §5.1 の 4 区分を表示する。`--apply` は従来どおり明示操作だが、`conditional_v090` では自動アーカイブは校正済みゲート通過時のみ生成され、未校正時は全候補が保留になる。

### 5.4 Skill `memory-hygiene`（`.agents/skills/memory-hygiene/SKILL.md`、v0.9.0 で更新予定）

- 4 区分表示と `dry_run=true` 既定・`undo_memory`・`purge_memory` の不可逆性を維持する。
- 新しい会話例を追加する：
  1. ユーザー「溜まった記憶を整理して」。エージェントは `sys1_capabilities` の後 `curate_memory(directory=..., dry_run=true)` を呼び、4 区分の件数を提示。
  2. 未校正（L0）なら「自動の旧版判定はまだ行わず、すべて安全側で保留にしました。確認データがあと何件必要か」を伝え、勝手に `legacy_v080` へ切り替えない。
  3. 校正済み（L1 以上）なら保留（要確認）項目をユーザーに確認し、`dry_run=false` で適用して `undo_memory` を案内する。
- 禁止事項：`rm` / `del` による直接削除、未校正モードでの自動アーカイブ強制、保証境界を「100% 安全」と説明すること。

---

## 6. 後方互換・監査・非機能要件

- `schema_version="1"` 維持。新規フィールドは任意で、旧 JSON・旧テスト・既存 MCP/CLI 引数は壊さない。
- `legacy_v080` は既存 v0.8.0 の挙動を再現し、Phase B-1 前に存在した全回帰テストを維持する。`legacy_v080` の出力は `curation_policy_mode="legacy_v080"` と警告ラベルを付し、v0.9.0 の推奨経路ではないことを示す。
- 標準ライブラリのみ（新規外部依存なし）。ローカル判定モデルを第一候補とし、機密エントリの外部送信ゼロを維持する。API キー・秘密情報・生の機密テキストをログ・マニフェスト・統計へ含めない。
- すべての判断に `reason` と（可能な限り）スコア・確率・校正状態を付与する。監査可能性のため `stats.conformal` と `stats.relation_counts` を JSON に残す。
- 性能目標：1,000 エントリのキュレーションがモデル呼び出し時間を除き 60 秒以内（`docs/17` 継承）。候補辺生成はアンカー事前フィルタで削減し、`max_cluster_size` で組合せ爆発を抑える。
- 失敗時の原則：モデル API エラー・タイムアウト・パース不能・予算枯渇は「アーカイブ」に倒さず、当該クラスタを `hold_review`（keep + needs_review）にする（Fail-Closed）。

---

## 7. Phase B-2 実装への引渡し（参考・本セッションでは未実施）

### 7.1 事前登録評価（`docs/40_paper7_eval_prereg.md`）との固定接続

両文書で以下を共有する（詳細は `docs/40` §3〜§5）：

- **データ**: 独立生成の日英合成 **460 関係クラスタ（920 メモ）＋40 ノイズ・機密プローブ＝960 メモ**。Cal 40% / Dev 20% / Test 40% の層化分割（クラスタ数 184 / 92 / 184）。
- **テスト規模**: 184 関係クラスタ・368 関係メモ、真の改訂古い版 56 件（`U_stale`）、テスト QA 312 問（うち条件併存＋期間限定 `QA_condtemp` 224 問＝共存 160＋期限内外 64）。
- **主要指標の定義**: `FAR = #(archive ∧ still_valid) / |U_rel|`（`|U_rel|=368`）、`ArchiveCoverage = #archive on U_stale / |U_stale|`（56）、`FalseHoldRate = #(keep ∧ needs_review) on U_stale / |U_stale|`、QA はテスト QA 正答率（`QA_all` 312、`QA_condtemp` 224、`QA_temp_within` 32、`QA_temp_after` 32）。
- **確認的仮説**: P1'（FAR 削減）、P2'（Archive Coverage ≥ 0.70・CP 下限 ≥ 0.60、False Hold Rate ≤ 0.30）、P3'（`QA_condtemp` で legacy より高く、`QA_all` で System 2 に非劣性 -5pt かつ低コスト）。
- **主要検定**: McNemar 正確検定＋Holm 補正（FWER 0.05）の 5 検定（T1a/T1b/T1c/T2/T3）＋事前指定の確認的副次クレーム T4（System 2 非劣性 CI＋コスト）。詳細ルールは `docs/40` §7。

### 7.2 実装対象ファイル（予定）

- `src/systemone_pathfinder/conformal_core.py`（新規・共通コア）
- `src/systemone_gate/conformal.py`（互換 re-export）
- `src/systemone_memory/curate.py`（`curation_policy_mode` / Stage 2 分離 / クラスタリング / 関係ゲート / Conformal / stats）
- `src/systemone_memory/store.py`（新フィールド・`as_of` ビュー・decision メタデータ）
- `src/systemone_memory/mcp_server.py` / `cli.py`（引数・UX・TDQS）
- `.agents/skills/memory-hygiene/SKILL.md`、`docs/USER_MANUAL_{ja,en}.md`、`README{_ja,}.md`（v0.9.0 同期）
- 敵対的・回帰テスト（新規 `experiments/test_v09_conditional_memory.py` 等）と `docs/40_paper7_eval_prereg.md` に基づく評価ハーネス

- B-1 では上記の実装・テスト変更・評価実行を**行わない**。承認後に B-2 を開始する。

---

## 8. 承認待ちの設計判断（`docs/40_paper7_eval_prereg.md` §12 と同一）

1. **データ分割サイズ・層化**（460 関係クラスタ＋40 ノイズ/機密プローブ、Cal 40% / Dev 20% / Test 40%）
2. **デフォルト α と実用水準**（提案 `α=0.05`、Archive Coverage 点推定 ≥0.70 かつ 95% CP 下限 ≥0.60、False Hold Rate ≤0.30、System 2 非劣性マージン 5 ポイント）
3. **System 2 比較モデル**（提案 `gemini-3.8-flash`、QA 回答・審判は `gemini-3.5-flash-lite`）
4. **API 予算上限**（提案 総額 $3.00 list-price 概算、ローカル条件 $0、超過時ハードストップ）
5. **評価データ・校正データの公開方針と提案モデル**（全合成・独立生成・公開可、実データ・既存評価データからの隔離、提案主条件はローカル `strands-decider-e2b`、クラウド System 1 `gemini-decision-1` は探索的のみ）

---

## 9. Phase B-2 実施記録（事後計画追記・2026-12-19）

### 9.1 実施済みチェック

- **仕様・事前登録**: `docs/39`（本仕様）と `docs/40`（事前登録、§12 の 5 項目は承認済み）を凍結したまま Phase B-2 を実施した。テスト分割を見た後の閾値・プロンプト・規則の変更は行っていない。
- **コア実装（外部依存ゼロ・Python 3.10+・`schema_version="1"` 後方互換）**:
  - `src/systemone_pathfinder/conformal_core.py`（新規共通コア）と `src/systemone_gate/conformal.py`（互換 re-export）
  - `src/systemone_memory/conditional.py`（アンカーガード、完全連結/平均/旧単連結、双方向 5-way 関係 probe、スコア集約、循環検出、Conformal ゲート、L0/L1/L2 補助、scoring_spec_hash）
  - `src/systemone_memory/curate.py`（`curation_policy_mode` 二モード、`DEFAULT_POLICY_V090`、Stage 2 分離、4 区分 UX・`curation_category_counts`・`format_memory_curation_ux`）
  - `src/systemone_memory/store.py`（`condition_scope` / `override_of` / `expires_at`、`ManifestDecision` 監査メタデータ、`entry_time_active`、`as_of` 有効ビュー、override 解決、Undo 復元）
  - `src/systemone_memory/cli.py` / `mcp_server.py`（新引数、TDQS 6 次元・`annotations`・`ux_summary`、`curation_policy_mode="conditional_v090"` 既定、`legacy_v080` 警告）
  - バージョン同期: `pyproject.toml`・3 パッケージ `__version__`・MCP `SERVER_INFO` を `0.9.0` に統一。`dependencies = []` 維持。
- **テスト・品質ゲート（2026-12-19 実行）**:
  - `experiments/test_v09_conditional_memory.py` を追加し、3 層バグ修正、アンカーガード受入例、完全連結による単連結連鎖の遮断、双方向対称化の位置バイアス相殺、Conformal 閾値・`n_min`・Fail-Closed（未校正／件数不足／指紋不一致／不正スキーマ）、`as_of` 期限切れ自動復帰、`override_of` 欠落参照の保留、`valid_to`/`expires_at` 整合、循環検出、API エラー／予算枯渇の保留、既存 JSON 後方互換、メタデータ付き適用→Undo 復元、MCP/CLI の 4 区分 UX・dry-run 既定を網羅。
  - `unittest` 全 343 件 PASS、`pytest -q` 343 件 PASS。
  - `ruff check src scripts --select E9,F` 0 件、`mypy src/systemone_pathfinder src/systemone_memory src/systemone_gate --ignore-missing-imports` 0 件（43 ファイル）。
  - 外部依存遮断（`PIL` / `cv2` / `numpy` / `fitz` / `google` を import ブロック）下でも 343 件 OK（skipped=1）。
  - 秘密情報・個人絶対パス・実 IP スキャン CLEAN（新規・変更成果物。ドキュメント内の例示はプレースホルダのみ）。
  - `py -m build` 成功（`systemone_pathfinder-0.9.0.tar.gz` / `.whl`）、`twine check dist/*` 両方 PASS。
- **事前登録ベンチマーク**:
  - `experiments/paper7_dataset.py` で独立合成データ 960 メモ（460 関係クラスタ＋40 ノイズ・機密プローブ）＋780 QA を生成し、層化分割 Cal 184 / Dev 92 / Test 184 クラスタ、マニフェスト・SHA-256 固定、`exp_coexist_micro.py` 等の禁止コーパスとの完全一致 0・高類似（cosine ≥0.90）0 を自動アサート（隔離検査 clean）。
  - Dev のみで有限グリッド選択（P7: `keep_threshold=0.45`, `cluster_sim_threshold=0.45`, `tau_keep_clear=0.65`、B3: 0.80、B4: `tau_s2=0.50`）、Cal 分割で `fit_conformal_threshold(alpha=0.05)` を 1 回実行して校正ファイルを固定（クラウド S1 探索: `n_cal=258`, `lambda=0.98079`、ローカル主条件: `n_cal=262`, `lambda=0.74225`、双方 `admissible=true`）。
  - 全 6 条件（P7, B1a, B1b, B2, B3, B4）の結果を収集し、McNemar 正確検定・Holm 補正（FWER 0.05）・95% Clopper-Pearson CI・ブートストラップ CI・コスト・レイテンシ・安全ゲートを集計。探索的クラウド S1 スイートは `docs/41_paper7_benchmark_report.md` / `experiments/paper7_eval_results.json`、主条件ローカル S1 評価は `docs/42_paper7_primary_local_report.md` / `experiments/paper7_eval_results_local.json` に記録。
  - 主条件 `P7-local` は FAR 6/368 = 0.0163、Archive Coverage 51/56 = 0.9107（CP 下限 0.8038）、False Hold Rate 0/56、QA_condtemp 0.9732、累積論理コスト概算 $0.02236。T1a/T1b/T1c/T2/T3 は Holm 後に有意、T4 も成立。負の結果（B2/B4 への 4 軸パレート優位不成立、`coexist_environment` 層の誤アーカイブ 6/32、Stage 2 の still_valid 3 件除外等）はそのまま開示。
  - **来歴の開示**: 主条件ローカル実行の前に、ローカル S1 不通時の代替として同じ Test 分割を探索的クラウド S1 スイートで 1 回使用した。設定・閾値・プロンプトは探索結果から変更していないが、初回ブラインド Test ではない旨を `docs/40` 追記ログ・`docs/41`・`docs/42` に明記した。
  - 累積 API 予算（list-price 概算）は $0.25788 で上限 $3.00 未到達。ハードストップ・無限ループ・予算超過は発生せず。
- **MCP / CLI / Skill / ドキュメント統合**:
  - `.agents/skills/memory-hygiene/SKILL.md`、`docs/USER_MANUAL_ja.md`、`docs/USER_MANUAL_en.md`、`README.md`、`README_ja.md` を v0.9.0 に同期。4 区分の平易な表示、専門用語を出さない会話例、校正不足時の Fail-Closed・`n_min(α)` 不足・ローカル閉域条件・保証境界（周辺 FAR のみ）を明記した。

### 9.2 承認待ちの公開作業

以下は一切実施していない（人間の明示承認待ちで停止）:

- `git commit` / `git push`（v0.9.0 の実装・仕様・評価結果・ドキュメント変更は未コミットの作業ツリーに存在）
- `v0.9.0` タグ作成・タグ push、GitHub Release 作成
- PyPI へのアップロード（`twine upload dist/*`。ローカルでの `build` と `twine check` のみ実施済み）
- Zenn / dev.to / Note 等への記事投稿・更新
- Paper 7 の preprint / Zenodo 登録・公開（DOI 取得）、合成データ・校正ファイル・評価 JSON の公開ミラー登録
- 実請求額の確認（本記録のコストはすべて 2026-12-19 時点の list-price 概算）

### 9.3 残課題・Paper 7 執筆への引き継ぎ

- **2026-12-19 Rev.1.1 安全床追加（独立監査反映）**:
  - v1 校正で生 Conformal 閾値 $\hat\lambda$ が `0.742`（クラウド `0.981`）まで緩み、置換確率 26%（クラウド 2%）でも自動アーカイブしうる実運用リスクを検知した。
  - `conditional.py` / `curate.py` / `mcp_server.py` / `cli.py` に **`max_archive_risk: float = 0.50`**（`effective_threshold_lambda = min(lam, max_archive_risk)`）を導入し、置換確率 50% 未満の記憶は自動アーカイブせず `hold_review`（`hold_reason = "safety_floor_exceeded"`）へ倒すよう安全化した。
  - 数理的根拠：すべての $i$ について $\mathbf{1}[r_i \le \min(\hat\lambda, \tau_{\max})] \le \mathbf{1}[r_i \le \hat\lambda]$ が成立するため、既存の有限サンプル Conformal Risk Control 保証（$\text{FAR} \le \alpha$）は厳密に保存される。`scoring_spec_hash` はスコア計算式の指紋であるため既存の有効な校正ファイルと完全互換を保つ。
  - `docs/41` / `docs/42` の v1 ベンチマークは合成データ設計欠陥の監査記録として隔離し、確認的検証は `docs/40` Rev.2（`experiments/paper7_dataset_v2.py`）の完全ブラインド評価へ引き継ぐ。

- **Test 分割の来歴**: 主条件ローカル評価は探索的クラウド S1 評価と同じ Test 分割を使用している。Paper 7 ではこの順序と、探索結果に基づく閾値・プロンプト変更がないことを明記し、可能なら新規独立データでのブラインド追試を第 2 の確認証拠として追加する。確認的主張は主条件ローカル評価（`docs/42`）と事前登録 `docs/40` に基づける。
- **負の結果の記載**: 事前登録 §8.1-4 のパレート劣位は成立（P7-local は B2 に Coverage 同値・コストで劣り、B4 に FAR/QA で劣る）。B4 System 2 は FAR 0・Coverage 0.9107・QA_condtemp 1.0 で精度最上位だがコストは約 7.5 倍。この事実を隠さず Limitations / Discussion に記載する。
- **エラー分析**: 誤アーカイブ 6 件は `coexist_environment` 層（6/32）に集中し、層別 FAR は周辺保証の対象外であることを具体的に示す。Stage 2 の価値ゲートが still_valid 3 件・stale 4 件を除外しており、Coverage と安全性のトレードオフとして分析・改善余地を記載する。
- **保証境界**: Conformal 保証は校正データと評価単位の交換可能性の下での周辺 FAR ≤ α のみ。条件付き・クラスタ単位・分布シフト後の保証はない。λ が 0.74〜0.98 と高く境界事例に敏感である点、L2 が L1 より強い統計保証ではない点を明記する。
- **データ・設定の限界**: 合成データは topic 未指定のため旧 v0.8.0 の単連結が極端に崩壊し、アンカーガードは一意な内容語に依存する。B3 はグリッド上限 0.80 が選択された（より高い閾値の探索が残課題）。B2 の語彙キューリストは付録 A の凍結版のみで、言い換え・同義語・表記揺れへの頑健性は未検証。QA は天井効果（0.97〜1.00）があり、実運用の複雑な QA での再検証が必要。
- **再現物**: データ生成器・評価ハーネス・プロンプト・生 JSON・校正ファイル・解析手順は `experiments/paper7_*.py` / `experiments/paper7_*.json` にあり、公開時はプロジェクト ID 等の秘密情報・個人パスを含まないことを再スキャンする。
- **実運用・今後の評価**: 実ユーザー記憶での評価はスコープ外のまま（合成データのみ）。クラウドモデル利用時の機密保護はローカルガード依存であり、ローカル閉域条件を満たさない構成での安全主張は行わない。B4 のモデル・価格・バックエンド（Vertex AI global）の依存を再現条件として記録する。
