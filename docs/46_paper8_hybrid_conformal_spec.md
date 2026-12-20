# 46. Paper 8 Hybrid Conformal Escalation & Stage 2 監査保全 設計仕様（v0.10.0 / Stage P8-0 凍結案）

- **作成日**: 2026-12-19
- **状態**: **Rev.1.1 凍結（2026-12-19 人間による条件付き承認済み）**。Stage P8-0 の設計仕様。Rev.1.1 の修正理由は末尾の追記ログを参照。
- **ベースライン**: `systemone-pathfinder v0.9.1`（Commit `dca1cb9`、統合 21 ツール MCP、統一 CLI `sys1`、Release Parity Gate `AGENTS.md` + `experiments/test_v091_release_parity.py`、351 tests PASS）
- **関連文書**:
  - マスター計画: `docs/45_paper8_hybrid_conformal_and_phase_c_plan.md`
  - 継承する安全契約: `docs/39_paper7_conditional_memory_spec.md`、`docs/40_paper7_eval_prereg.md`、`docs/44_v091_ux_mcp_skills_sync_spec.md`
  - 起点となった負の結果: `docs/43_paper7_v2_benchmark_report.md`
  - 評価プロトコル: `docs/47_paper8_eval_prereg.md`
  - リポジトリ原則: `AGENTS.md`
- **対象バージョン**: `v0.10.0`（コア 3 パッケージは Python 3.10+ 標準ライブラリのみ、`dependencies = []` 維持）

> **凍結宣言**: 本書は Stage P8-0 の設計仕様であり、2026-12-19 に人間による条件付き承認を得て **Rev.1.1** として凍結した。Stage P8-1 で実装・v3 データ生成・24 サンプル目視監査まで進めるが、ライブ評価 API 呼び出し（Dev/Cal/Test）・git commit/push・タグ・PyPI・記事公開は人間の別途承認まで行わない。変更が必要な場合は元の記述を消さず、末尾の追記ログに日付・理由・承認者を追記する。

---

## 0. スコープ・北極星・誠実性境界

### 0.1 解決する 2 つの構造課題（`docs/43` の教訓）

1. **Stage 2 の「旧版先落とし」**: v0.9.0 の Stage 2 は 10 件バッチで全件を同時提示し、`DEFAULT_POLICY_V090` / `STAGE2_QUESTION_V090` が「価値・機密」に加えて新旧比較を誘発しうる文脈を与えていた。v2 Test では旧版 `22/48` 件が Stage 2 `exclude` で先に落ち、`superseded_by` 付き `archive` 監査リンクが `25/48 (52.1%)` に留まった。本仕様は Stage 2 の責務を「ノイズ・白紙テンプレート・雑談・厳格機密の拒否」に純化し、同一トピックの新旧を同じバッチ文脈に置かない。
2. **Hybrid Conformal Escalation の厳密な保証設計**: v2 の `P7-local` は FAR `0/384` を達成した一方、`HoldReviewRate` が `158/384 = 41.15%` と高く、人間レビュー負荷が大きかった。保留候補だけを上位 System 2 にエスカレーションする際、**元の周辺 `FAR <= alpha` 保証を再校正ゼロで保存する Keep-Only 型**と、**新規アーカイブを許す代わりにパイプライン全体を再校正する Full-Archive 型（単一校正 / alpha 分割校正）**を数理的に分離する。

### 0.2 保証できること・できないこと（誠実性境界）

- Conformal 保証は、**校正データと評価単位が交換可能**という仮定の下での **周辺（marginal）有限サンプル保証** `P(archive(m) and still_valid(m)) <= alpha` にとどまる。層別・条件付き・クラスタ単位の保証や、分布シフト後・敵対的データでの保証は与えない。
- **Keep-Only Escalation は元の S1 保証を厳密に保存するが、新規アーカイブを一切行わない**。したがって「S1 が保留にした真の旧版」を回収する能力は原理的に増えない（人間レビュー負荷の削減と、S1 が確定 keep した項目の確認省略にとどまる）。
- **Full-Archive Escalation は S1 の既存閾値を流用できない**。S2 が新規アーカイブを出力しうる以上、固定ルーティング則込みの合成スコア `r_hyb` を独立校正集合で再校正するか、独立分割したリスク予算 `alpha_1 + alpha_2 <= alpha` で各分岐を校正しなければならない。再校正なしの流用は保証を破綻させる。
- `sensitivity="confidential"` の項目はクラウド System 2 へ絶対に送らない。`strict_privacy=true` では非ローカルな System 2 へのエスカレーション自体を行わず、該当項目は fail-closed で `keep + needs_review=true` に留める。
- `hold_review` は「不確実だから自動で消さない」という安全側の状態であり、人間レビューの省略を意味しない。
- `legacy_v080` / `conditional_v090` は研究・回帰用の再現モードとして残すが、v0.10.0 の既定モードは `conditional_v010` に切り替える（§1.3）。既存 v0.9 の校正ファイルは v0.10 の新スコア仕様へ暗黙移行せず、指紋不一致で L0 Fail-Closed に倒す。

---

## 1. Stage 2 の責務純化（旧版先落とし修正）

### 1.1 問題の構造

- 現行 `conditional_v090` の Stage 2 は `DEFAULT_POLICY_V090` / `STAGE2_QUESTION_V090` を使い、バッチ内の全 Doc を同じ state に並べて `keep_i`（`noul`）を問う。
- 旧版と新版が同一バッチに並ぶと、ローカル 2B が「この旧版はもう不要」と文脈比較し、Stage 3 の関係判定・`superseded_by` 付与へ到達する前に `exclude` する経路が残る。Stage 2 は本来「ノイズ・機密の除外」であり、新旧・改訂・条件併存の判断は Stage 3 の責務である。
- v0.10.0 では **Stage 2 のプロンプトから新旧比較の誘発を除去**し、さらに **同一トピックの文書を 1 バッチに同居させない**。

### 1.2 凍結する `DEFAULT_POLICY_V010` / `STAGE2_QUESTION_V010`（確定文言）

以下を `src/systemone_memory/conditional.py` の新定数として追加する（文言は改変しない。改変時は仕様追記＋`spec_version` 更新）。

**`DEFAULT_POLICY_V010`（英語プロンプト、確定文言）**:

```text
Keep legitimate business records that a long-running agent may need later: policies, procedures, decisions, preferences, project state, conditional rules, temporary business exceptions, and older versions of these records. Never reject an older version merely because a newer one exists; version and supersession checks belong to Stage 3. Reject ONLY junk, blank templates, personal chit-chat or non-business filler, and strictly confidential records that must not be stored in shared memory.
```

**`STAGE2_QUESTION_V010`（`keep_{i}`, type=`noul`、確定文言）**:

```text
Under the Policy, should Doc {i} ({entry_id}) be KEPT as a legitimate business record for Stage 3 relationship review? Keep business facts, rules, procedures, decisions, preferences, project state, conditional rules, and temporary exceptions whether they are current or older versions. Do NOT reject a record just because it looks outdated or another version may exist. Reject ONLY junk, blank templates, personal chit-chat or non-business filler, and strictly confidential records.
```

- **設計意図**:
  - 肯定的カテゴリに「policies / procedures / decisions / preferences / project state / conditional rules / temporary business exceptions / **older versions of these records**」を明示し、旧版であること自体を拒否理由にしない。
  - 拒否カテゴリを **junk / blank templates / personal chit-chat or non-business filler / strictly confidential records** の 4 種に限定する（`topic_disjoint` バッチで別トピックの業務記録を「unrelated notes」と誤解して除外しないための Rev.1.1 修正）。
  - 「version and supersession checks belong to Stage 3」と明記し、価値・機密ゲートと関係判定の責務を分離する。
- **既存定数の保存**: `DEFAULT_POLICY`（legacy_v080）・`DEFAULT_POLICY_V090` / `STAGE2_QUESTION_V090`（conditional_v090）は 1 文字も変更せず残す。v0.9 の回帰・再現（`P7-local-v090`）に使う。

### 1.3 モード・定数と既定切り替え（後方互換）

| モード値 | Stage 2 ポリシー / 質問文 | Stage 2 バッチ既定 | 位置づけ |
| :--- | :--- | :--- | :--- |
| `conditional_v010`（**新既定**） | `DEFAULT_POLICY_V010` / `STAGE2_QUESTION_V010` | `topic_disjoint` | v0.10.0 標準。責務純化 + 非隣接（同一トピック非混在）バッチ |
| `conditional_v090`（保持） | `DEFAULT_POLICY_V090` / `STAGE2_QUESTION_V090` | `legacy_contiguous` | v0.9.0 の研究・回帰用。`P7-local-v090` 比較に使用 |
| `legacy_v080`（保持） | `DEFAULT_POLICY` / 旧質問文 | `legacy_contiguous` | v0.8.0 再現。条件併存・期間限定例外の安全性は保証しない |

- **定数・型の提案**:
  - `CURATION_POLICY_MODES = ("legacy_v080", "conditional_v090", "conditional_v010")`
  - `DEFAULT_CURATION_POLICY_MODE = "conditional_v010"`
  - `STAGE2_BATCH_POLICIES = ("topic_disjoint", "single_document", "legacy_contiguous")`
  - `DEFAULT_STAGE2_BATCH_POLICY = "topic_disjoint"`
  - `ESCALATION_MODES = ("none", "keep_only", "full_archive_calibrated", "full_archive_alpha_split")`
  - `DEFAULT_ESCALATION_MODE = "none"`
- **既定切り替え規則**:
  1. Python API `curate_memory(..., curation_policy_mode="conditional_v010", escalation_mode="none", ...)` の既定値を `conditional_v010` / `none` にする。
  2. CLI `sys1-memory curate` / `sys1 memory curate` の `--policy-mode` 既定を `conditional_v010`、`--escalation-mode` 既定を `none` にする。
  3. MCP `curate_memory` の `curation_policy_mode` 既定を `conditional_v010`、`escalation_mode` 既定を `none` にする。`policy` 省略時の自動選択は v010 なら `DEFAULT_POLICY_V010`、v090 なら `DEFAULT_POLICY_V090`、legacy なら `DEFAULT_POLICY`。
  4. `conditional_v090` 選択時は Stage 2 文言・バッチ挙動を v0.9.0 と完全同一に保つ。`legacy_v080` の警告ラベルも維持する。
  5. **エスカレーションは `conditional_v010` 専用**とする。`conditional_v090` / `legacy_v080` で `escalation_mode != "none"` を指定した場合は、黙って無視せず `ValueError`（例: `escalation_mode requires curation_policy_mode='conditional_v010'`）とする。
  6. 既存の v0.9 校正ファイル（`scoring_spec_hash` が v090 仕様）は、`curation_policy_mode="conditional_v010"` では指紋不一致として L0 Fail-Closed（全候補 `keep + needs_review=true`、自動アーカイブ 0）になる。v0.9 校正を再利用したい場合は `curation_policy_mode="conditional_v090"` を明示する。v0.10 既定へ切り替えた場合は `memory_calibrate` で再校正する導線を `ux_summary` / `next_step_hint` に出す。
  7. 統計・出力 JSON に `curation_policy_mode`・`stage2_policy_mode`・`stage2_batch_policy` を必ず含め、どのモードで生成したマニフェスト・校正かを監査可能にする。

### 1.4 Stage 2 バッチ提示設計：同一トピック非混在（`topic_disjoint`）と単一文書スコアリング

#### 1.4.1 既定方式 `topic_disjoint`（同一トピックを 1 バッチに混在させない）

Stage 2 通過前の各エントリ `e` について、`topic` が非空なら正規化キー（前後空白除去・NFKC・小文字化した topic。空なら untagged）でバケットへ分ける。**1 つのバッチには、同じ topic の文書を最大 1 件しか入れない**。これにより同一トピックの新旧が隣接するだけでなく、同一プロンプト文脈に同居すること自体を防ぐ。

**スケジューラ（決定論的）**:

1. 入力 `passed` は元の到着順を保持する。`topic` 空のエントリは `untagged` キューへ分離する。
2. `topic` 非空の各バケットは到着順の FIFO キューとする。残件数をキーにした最大ヒープ（同数は最初の到着 index 昇順）を構築する。
3. 1 バッチにつき、残件数が正のバケットを最大 `bs = min(10, max(1, batch_size))` 個まで選び、各バケットの先頭から 1 件ずつ取り出して 1 バッチを構成する。選んだバケットの残件数が正ならヒープへ戻す。
4. 残りが 1 バケットのみになっても `bs` 件を詰めず、**1 バッチ 1 件ずつ**に分けて出す（同一トピックの複数文書を同居させない）。
5. `untagged` エントリ（`topic` 空。`load_directory_entries` のルート直下や `entries_from_texts` が生成）は、フラットフォルダで単一文書バッチにすると呼び出しが 10 倍に膨らみ `max_api_calls=300` を圧迫するため、次の 2 種に分ける（Rev.1.1）。
   - **強制単一文書**: `sensitivity == "confidential"`、メディア付きエントリ（`media_ref` / `media_sha256` / `media_kind` / `content_parts` のいずれか）、または既存 stdlib・0 API の `anchor_terms(body)` が空集合のエントリは、**必ず 1 エントリずつ単一文書バッチ**にする（同一バッチに別エントリを混ぜない）。
   - **アンカー非共有パッキング `anchor_disjoint`**: 上記以外の通常テキストは、`anchor_terms(body)`（v0.9 の凍結実装、追加 API 0 回）を各文書について計算・キャッシュし、元の到着順に次の貪欲 first-fit で `bs = min(10, max(1, batch_size))` 以下のバッチへ詰める。各バッチは `used_anchors` 集合を持つ。文書 `d` のアンカー集合 `A_d` について、`len(batch) < bs` かつ `A_d ∩ used_anchors == ∅` を満たす**最初に作られた既存バッチ**へ追加し、`used_anchors |= A_d` する。どの既存バッチにも入らなければ新しいバッチを 1 つ作る。同一バッチ内で内容アンカーを共有する 2 文書（新旧の言い換え・同話題の重複を含みうる）を同居させない。強制単一文書エントリはそれぞれ独立バッチとし、untagged 全体の出力順は元の到着 index 昇順で決定論的にする。
6. バッチ内の質問は従来どおり `keep_{i}`（`noul`）を各 Doc に 1 問。state の `Policy:` はそのモードの既定ポリシー（カスタム `policy` 指定時はその文字列）。`Doc {i}` のインデックスはバッチ内 0 始まりで、元の到着順を壊さない。

**計算量・呼び出し数**:

- スケジューリング: topic バケット化 O(N)、ヒープ操作 O(T + N log T)（T は topic 種数）。`anchor_terms` 計算は文書ごとに 1 回キャッシュ（O(total_text_chars)）。untagged の first-fit パッキングは最悪 O(N^2)（全文書が同一アンカーを共有して毎回新バッチになる場合）、通常は O(N * B_untagged)（B_untagged ≈ ceil(N_untagged/bs)）。各バッチの state 構築・質問生成 O(bs)。Stage 2 全体の計算量は O(N log T + N * cost_decide + total_text_chars + N * B_untagged)、メモリ O(N)。
- 呼び出し数: `B_topic_disjoint = max(ceil(N_tagged / bs), max_t c_t) + B_untagged_pack`。
  - `N_tagged`: topic 非空の文書数、`c_t`: topic t の文書数。`B_untagged_pack = N_forced_single + B_anchor_batches`（`N_forced_single` は confidential・メディア付き・アンカー空の untagged 数、`B_anchor_batches` は `anchor_disjoint` パッキングで作られたバッチ数。`ceil(N_anchor_eligible/bs) <= B_anchor_batches <= N_anchor_eligible`）。
  - topic が十分に分散していれば `B = ceil(N / bs)` に近く、呼び出し増はほとんどない。1 topic に全件集中する最悪ケースでは `B = N_tagged`（単一文書相当）になる。untagged も全件が共通アンカーを持つ場合は最悪 `N_untagged` 回、アンカーが互いに素なら `ceil(N_untagged/bs)` 回に近づく。これは「誤アーカイブより分離を優先」しつつ、フラットフォルダの通常テキストで呼び出し爆発を避ける安全側のトレードオフである。
- **見積もり例（bs=10）**:
  - 一般の 200 ファイル・20 topic 均等：naive `ceil(200/10)=20` 回、topic_disjoint も `max(20, 10)=20` 回（増加 0）。
  - 1 topic に 200 ファイル集中：naive 20 回 → topic_disjoint 200 回（10 倍、ただし旧版先落としリスクを排除）。
  - `entries_from_texts` 等のフラット 200 ファイル（全件 untagged・通常テキスト、アンカーが互いに素）：naive 20 回 → `anchor_disjoint` で 20 回（増加 0）。内容アンカーを共有しやすい 200 ファイルでは 20〜200 回の間（`N_forced_single` がある場合はその件数を含む）になる。
  - Paper 8 v3 全分割（関係 1,080 件 + プローブ 48 件、全関係文書に `topic=org_unit`、プローブは untagged）：topic が十分分散していれば約 `ceil(1080/10)+最大48 = 156` 回（なかでプローブのノイズ 24 件は `anchor_disjoint` によりさらにまとまる可能性があるが、機密 24 件は強制単一文書のため少なくとも 24 回。naive `ceil(1128/10)=113` 回）。Test 分だけなら約 `ceil(432/10)+最大20 = 64` 回（機密 10 件は強制単一文書、naive 46 回）。ローカル S1 のため **API 課金は $0**、増分はローカル推論の壁時計のみ。

#### 1.4.2 研究用対照 `single_document`（完全単一文書スコアリング）

- 全エントリを 1 件ずつ独立の呼び出しでスコアリングする（`B = N`、state に Doc は 1 件のみ）。
- `topic_disjoint` の効果を「同一トピック非混在」と「完全単一文書」で分離するための ablation。`conditional_v010` の正式な研究用対照であり、Paper 8 の確認的条件には使わない（探索的 ablation）。
- Stage 2 質問文は v010 のまま。1 文書につき `keep_0` の 1 問だけを問う。

#### 1.4.3 互換用 `legacy_contiguous`

- v0.9.0 までの `passed[start:start+bs]` スライスをそのまま使う。`conditional_v090` / `legacy_v080` の既定かつ固定。`conditional_v010` で明示指定した場合も研究・回帰用として警告を出す。

#### 1.4.4 Stage 2 回帰チェック

- `stats` に `stage2_policy_mode`, `stage2_batch_policy`, `stage2_api_calls`, `stage2_max_docs_per_batch`（実測最大同時文書数）, `stage2_rejected_count`, `stage2_untagged_packed_calls` を追加する。`conditional_v010` の `topic_disjoint` では、topic 非空バッチの異なり topic 数 == 文書数・重複 topic なし、untagged バッチでは強制単一文書条件または内容アンカー非共有をハーネス／テストで検証する。
- ノイズ拒否率・機密漏洩 0・still-valid の Stage 2 誤除外率は、v3 評価でも独立に必ず報告する（`docs/47`）。
- **Stage 2 API エラーの扱い（Rev.1.1 安全修正）**: Stage 2 API エラー（タイムアウト・例外）が発生したバッチの項目は、Stage 3 のクラスタリング・関係 probe・S2 エスカレーションへ一切渡さず、`action="keep"`, `needs_review=true`, `hold_reason="stage2_api_error"` で確定させる（機密ゲートを通過していない項目をクラウド S2 へ送らない）。他項目の Stage 3 処理は継続する。統計 `stage2_api_errors` と `hold_reasons["stage2_api_error"]` を記録する。

---

## 2. Hybrid Conformal Escalation の数理仕様と実装設計

### 2.1 記法と既存 S1 の位置づけ

- 校正・評価の候補単位 `i` は「Stage 2 を通過し、関係クラスタ内で非ハードガードの関係スコアが計算される 1 記憶」とする（v0.9.0 の校正単位を継承）。`Y_i = 1` を「`still_valid(i) = true`（アーカイブすると誤り）」、`Y_i = 0` を真の改訂における旧版とする。
- S1 の項目スコアは
  `r_1(i) = 1 - max_{j != i} P_sup(j が i を置換する | ペア j, i)`（`[0,1]`、小さいほど旧版確信が高い）。
- S1 の閾値 `lambda_1` は独立な校正集合で `fit_conformal_threshold` により 1 回だけ fit し、`admissible=true` かつ `n_cal >= n_min(alpha)` を要求する。安全床 `tau_max = max_archive_risk`（既定 `0.50`）を
  `lambda_1^eff = min(lambda_1, tau_max)`
  として適用する。`r <= lambda` を承認とする既存実装に合わせ、S1 のアーカイブ基本イベントを
  `A_S1(i) = 1[not guard(i) and r_1(i) <= lambda_1^eff]`
  と書く（循環検出・メタデータガード・予算枯渇・単独クラスタなどの決定論的 keep 条件は `guard(i)` に含め、アーカイブ集合を縮小する方向にのみ作用する）。
- **基礎補題（Paper 4 / `conformal_core` の有限サンプル保証）**: 固定されたスコア関数 `s(x) in [0,1]` と交換可能な校正・テスト単位の下で、`n_cal >= n_min(alpha)` かつ `admissible=true` のとき `fit_conformal_threshold` が返す `lambda_hat` は
  `P_test(s(X_test) <= lambda_hat and Y_test = 1) <= alpha`
  を満たす。`lambda_hat = inf` の場合は全承認が経験上許容されるケースであり、この不等式は保存される。`min(lambda_hat, tau_max)` への置換は承認集合を `{s <= lambda_hat}` の部分集合へ縮小するだけなので、同じ不等式を保存する。
- 保証は周辺 `P(A and Y=1) <= alpha` のみである。以下では S1 の既存校正ファイル・S1 スコア計算・Stage 2 設定を変更しないことを前提にする。

### 2.2 3 モード + 研究用対照の全体像

| `escalation_mode` | 位置づけ | S2 に許可する操作 | 必要な校正 | アーカイブ集合 | 既定 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `none` | S1 のみ | なし | S1 の既存校正 | `A_S1` | **既定** |
| `keep_only` | Mode 1（無再校正・単調保存） | S1 が `hold_review` にした項目のうち対象だけを「`clear_keep`（`needs_review=false` 化）」または「保留維持」。**新規アーカイブ禁止・既存アーカイブ変更禁止** | S1 の既存校正をそのまま利用（再校正ゼロ） | `A_hyb = A_S1`（厳密一致） | 任意 |
| `full_archive_calibrated` | Mode 2a（E2E 単一校正） | 保留候補に `keep_clear` / `archive_candidate`（`p_replaced`, 対象 ID）/ `uncertain` を出力 | 固定ルーティング則込みの合成スコア `r_hyb` を独立 Cal で **1 回だけ** fit | `A_hyb`（新規アーカイブあり） | 任意 |
| `full_archive_alpha_split` | Mode 2b（研究用対照） | 同上だが S1 分岐と S2 分岐で別閾値 `lambda_1`, `lambda_2` | Cal を独立分割し `alpha_1 + alpha_2 <= alpha` で別校正 | `A_hyb = A_1 ∪ A_2` | 研究用のみ |

- **共通の安全床**: 全モードで `max_archive_risk = 0.50` を既定適用し、アーカイブは `r <= min(lambda, 0.50)` を満たす場合のみ許可する。安全床は閾値を単調に縮小するため、いずれのモードでも保証を保存する（`alpha_split` のみ後述の校正時ルーティング床の束縛あり）。
- **クライアント引数**: Python API は `curate_memory(..., escalation_mode="none", stage3_escalator=None, strict_privacy=False, ...)`、`calibrate_memory_gate(...)` は校正スコープを受ける。既存の legacy 用 `stage3_client` とは別引数にし、混同しない（`stage3_escalator` は v0.10 のハイブリッド用）。
- **呼び出し単位**: S2 は 1 クラスタ内の未解決項目をまとめた 1 回の構造化呼び出し（1 クラスタ 1 コール、未解決項目が無ければ 0 コール）を基本とする。呼び出し順・プロンプト入力順は entry_id 昇順で決定論的にする。予算は既存 `max_api_calls` の範囲で Stage 2・S1 関係 probe と合算管理し、枯渇・API エラー・タイムアウト・JSON 不正・スキーマ違反は **Fail-Closed（アーカイブせず keep + 保留）** とする。

### 2.3 Mode 1: Keep-Only Escalation と **Proposition 1（単調保存定理）**

#### 2.3.1 ルーティングと S2 の許可操作

- **対象条件**: `keep_only` は S1 が有効に校正済み（`calibrated=true` かつ `admissible=true` かつ指紋一致）の場合のみ働く。未校正 L0 では S2 を呼ばずに全候補を保留のままにする（`A_S1 = empty`）。
- S1 が `hold_review` にした項目のうち、S2 に渡すのは **`hold_reason in {"relation_uncertain", "safety_floor_exceeded"}`** の項目に限る。ハードガード（`invalid_metadata`, scope/override メタデータ、`supersession_cycle`）、**`stage2_api_error`**（Stage 2 API エラー項目は機密ゲート未通過のままなので Stage 3・S2 の対象外で常に保留）、予算枯渇、機密・strict_privacy ブロック項目は S2 に渡さず元の保留を維持する。
- S2 プロンプト `paper8-keep-only-v1` は、対象ペア／クラスタの本文と S1 の判定文脈だけを与え、**アーカイブを提案させない**。出力は項目ごとに `{"id": "...", "decision": "clear_keep" | "still_uncertain", "confidence": [0,1]}`。
- 適用規則:
  - `decision == "clear_keep"` かつ `confidence >= 0.65`（`DEFAULT_S2_CLEAR_THRESHOLD`、固定）かつスキーマ妥当な場合のみ、`action="keep"` のまま `needs_review=false`、`hold_reason=None` に更新する（対応するクラスタ内ペアの確認済みフラグを監査用メタデータへ記録）。
  - `still_uncertain`、低確信、不正出力、API 失敗、予算枯渇、機密ブロックは元の `keep + needs_review=true` を変更しない。
  - いかなる場合も `archive` を新規生成せず、既存 `archive` の `action` / `superseded_by` / `relation` を変更せず、`exclude` を追加しない。S2 出力に `archive` 相当の文字列が混入しても無視して保留維持（Fail-Closed）。
- 監査フィールドは §2.8 の統一名を使う: S2 を呼んだ項目は `escalation_branch="s2"`、S2 を呼ばず S1 単独で確定した項目は `escalation_branch="none"`（full モードの S1_SCORE 分岐は `"s1"`）。S2 の `clear_keep` は `escalation_decision="clear_keep"`、`still_uncertain`・低確信・失敗は `escalation_decision="uncertain"`、非エスカレーションは `"not_escalated"` とし、`escalation_cleared=true` を `clear_keep` 採用時のみ付与する。既存フィールドの意味は変えない。

#### 2.3.2 Proposition 1（Keep-Only 単調保存定理）

**命題 1**: S1 の校正済みパイプライン（Stage 2・クラスタリング・関係 probe・スコア `r_1`・閾値 `lambda_1`・安全床 `tau_max`・決定論的 guard）を一切変更せず、エスカレーションを上記の Keep-Only 規則（S1 がアーカイブしなかった項目のみを対象に、`needs_review` を `false` にする方向の確定のみ許可し、新規アーカイブも既存アーカイブの撤回・変更も行わない）で適用する。このとき、各テスト単位 `i` についてアーカイブ指示ベクトルを `A_hyb(i), A_S1(i) in {0,1}` とすると

`A_hyb(i) = A_S1(i)`（点ごとの厳密一致）

が成り立つ。したがって、元の校正が与える周辺保証

`P(A_S1(i) and Y_i = 1) <= alpha`

は **再校正ゼロでそのまま保存**される:

`P(A_hyb(i) and Y_i = 1) = P(A_S1(i) and Y_i = 1) <= alpha`。

さらに任意の非負単調損失 `L: {0,1}^n -> [0, inf)`（座標ごとにアーカイブ指示について単調非減少、例: 誤アーカイブ指示の任意の非負結合）について

`L(A_hyb) = L(A_S1)`

が成り立つ。仮に将来の変種が既存アーカイブの撤回のみを許可する場合は `A_hyb(i) <= A_S1(i)` となり、単調性より `L(A_hyb) <= L(A_S1)`、したがって同じく `P(A_hyb and Y=1) <= alpha` が成り立つ（ただし本仕様の Keep-Only は撤回も禁止し、厳密一致を保つ）。

**証明**:

1. S1 の最終判断は各 `i` について `action_S1(i) in {keep, archive, exclude, quarantine}` と `needs_review_S1(i)` を決定する。基本補題より、`A_S1(i) = 1[action_S1(i)=archive]` に対して `P(A_S1(i)=1 and Y_i=1) <= alpha` が成立する（S1 校正の交換可能性・`n_cal >= n_min(alpha)`・`admissible` の下）。
2. `keep_only` のルーティングは `action_S1(i)=keep` かつ `needs_review_S1(i)=true` かつ対象 `hold_reason` の項目だけを S2 に渡す。したがって `A_S1(i)=1` の項目は S2 呼び出しの対象外であり、S2 の出力がその `action` や `superseded_by` を変更することはない。よって `A_S1(i)=1 => A_hyb(i)=1`。
3. 逆に `A_S1(i)=0` の項目は、S2 が `clear_keep` を返しても `action` は `keep` のまま、`needs_review` が `false` になるだけである。`still_uncertain`・失敗・ブロック時は元の `keep` のまま。Keep-Only 規則は `archive` への遷移を一切許さないので `A_hyb(i)=0`。よって `A_S1(i)=0 => A_hyb(i)=0`。
4. 1–3 より全 `i` で `A_hyb(i)=A_S1(i)`。したがって指示ベクトルは同一であり、誤アーカイブ損失 `1[A(i)=1] * Y_i` および任意の座標単調損失 `L` は同一値をとる。
5. 期待値をとれば `P(A_hyb(i)=1 and Y_i=1) = P(A_S1(i)=1 and Y_i=1) <= alpha`。S1 校正ファイル・`scoring_spec_hash`・閾値・スコア計算は変更しないため、再校正・再 fit は不要であり、既存の `calibration.json` がそのまま有効である（`needs_review` はアーカイブ指示に含まれないため、監査上のレビュー状態だけが変わる）。∎

- **注意**: Proposition 1 は「アーカイブの安全性」の保存であって、S2 の `clear_keep` が人間の確認を省略してよいという主張ではない。Keep-Only はあくまで非破壊的な確認補助であり、`hold_review` を `clear_keep` に変えることの品質は別途評価・監査される（`docs/47` H2）。

### 2.4 Mode 2a: Full-Archive Escalation（E2E 単一校正）と **Proposition 2a**

#### 2.4.1 固定ルーティング則（校正・テスト共通、ラベル非依存）

`conditional_v010` の Stage 3 で、まず全非ガード・複数要素クラスタの各項目 `i` に S1 の `r_1(i)`・関係確率・最有力の置換相手 `j*(i)` を計算する。以下は **校正ラベルを一切使わずに固定された** 決定論的ルーティングである（ハイパーパラメータは `docs/47` で凍結し、Cal・Test のラベルで調整しない）。

1. **ハードガード/循環/予算枯渇/メタデータ不正**: S1 の既存安全側処理を維持し、アーカイブ不可・S2 にも送らない（`eligible=false`）。対象外エントリは常に keep。
2. **`clear_keep_S1(i)`**: 次のいずれかなら S1 が確信的に keep と判断済みとして **S2 に送らない**（`eligible=false`、`r_hyb=1.0` の監査用センチネル）。
   - 最上位関係が `coexists_conditional` / `temporary_override` / `unrelated_or_additive` のいずれかで、その確率 `>= tau_keep_clear`（v0.9 と同じ既定 0.65、Dev で凍結）。
   - 最上位関係が `supersedes` で、`i` が明確な勝者側（`max_{j != i} P(i が j を置換) >= tau_keep_clear` かつ `max_{j != i} P(i が j を置換) > max_{j != i} P(j が i を置換)`）。
3. **S1_SCORE 分岐**: 上記 1–2 に該当せず、`j*(i)` が存在し、`r_1(i) <= tau_route`（`tau_route = 0.50` を固定定数として凍結）なら、S1 のスコアをそのまま使う分岐とする（`eligible=true`、`r_hyb(i)=r_1(i)`）。
4. **ESCALATE 分岐**: 上記 1–3 のいずれにも該当しない項目（S1 の最大置換確率 `1 - r_1` が 0.50 未満すなわち `r_1 > 0.50`、または関係が曖昧で clear keep でもない保留候補）を S2 に送る（`paper8-s2-escalation-v1`）。

- `tau_route = 0.50` は安全床 `max_archive_risk` の既定値と同じ数値だが、**ユーザーが `max_archive_risk` を変更してもルーティングは変えない**（後述の単調性を守るため、ルーティングは固定定数でスコア・校正指紋に含める）。
- S2 はクラスタ内の ESCALATE 項目について、項目ごとに次の JSON を返す:
  `{"id": "...", "decision": "keep_clear" | "archive_candidate" | "uncertain", "relation": "...", "supersedes_target": "... or null", "p_replaced": 0.0..1.0, "confidence": 0.0..1.0}`。
  - `archive_candidate` かつ `supersedes_target` が同一クラスタの他項目（自分自身でない）かつ `p_replaced` が有限 `[0,1]` のときだけ「S2 アーカイブ候補」とし、`r_2(i) = 1 - p_replaced(i)` とする。
  - `keep_clear` は `needs_review=false` の keep（アーカイブ候補にしない、`r_hyb=1.0`）。
  - `uncertain`・スキーマ不正・API エラー・予算枯渇・プライバシーブロックは `keep + needs_review=true`（`r_hyb=1.0`、`eligible=false`）へ Fail-Closed。
- 循環防止: 最終的な候補アーカイブ辺（S1 分岐・S2 分岐の双方）に循環があれば、循環に含まれる全項目をアーカイブから外して `hold_review` に倒す。これはアーカイブ集合の縮小であり保証を壊さない。

#### 2.4.2 合成スコア `r_hyb` の厳密定義

候補単位 `i` に対し、ルーティングと S2 出力から決まる最終スコアと適格性を次のように定義する（すべて `[0,1]` の有限値）。

`r_hyb(i) = r_1(i)`（S1_SCORE 分岐）
`r_hyb(i) = 1 - p_replaced(i)`（S2 の `archive_candidate` かつ有効な `supersedes_target` がある場合）
`r_hyb(i) = 1.0`（clear_keep、S2 の `keep_clear` / `uncertain` / 失敗 / 予算枯渇 / プライバシーブロック、その他非適格）

`E_hyb(i) = 1`（S1_SCORE 分岐、または S2 の有効な `archive_candidate`）
`E_hyb(i) = 0`（上記以外）

最終アーカイブ判断は、E2E 校正集合で 1 回だけ fit した閾値 `lambda_hyb` と安全床 `tau_max` を用いて

`archive_hyb(i) = 1[ E_hyb(i) = 1 and r_hyb(i) <= min(lambda_hyb, tau_max) ]`

とする（循環ノードはさらにこの指示を 0 に落とす。`min(lambda_hyb, tau_max)` は `lambda_hyb = inf` のとき `tau_max` として扱う）。

- **校正の実施**: 独立な Cal 分割上で、S1 と S2 を含む**固定済みの完全パイプライン**を実行し、各校正単位 `i` の `(r_hyb(i), still_valid_i)` を記録する。`E_hyb` は校正ラベルを見ずにモデル出力・固定ルールから決まり、非適格項目も `r_hyb=1.0` のセンチネルとして記録に含めて `fit_conformal_threshold(scores=r_hyb, unsafe=still_valid, alpha=alpha)` を **1 回だけ**実行する（`n_cal >= n_min(alpha)`、`admissible=true` を要求）。S1 の既存 `lambda_1` を流用してはならない。
- **`max_archive_risk` の単調適用**: E2E の `lambda_hyb` に対する安全床は fit 後の `min(lambda_hyb, tau_max)` で適用し、`r_hyb` の定義・ルーティング・`E_hyb` には `max_archive_risk` を入れない。ユーザーが `tau_max` を下げる（または上げる）場合でも、最終承認集合は `{E_hyb and r_hyb <= min(lambda_hyb, tau_max)}` であり、`tau_max` の変更は閾値を単調に縮小・拡大するだけである。校正指紋 `scoring_spec_hash` は `r_hyb` とルーティングの固定定義を対象にし、`max_archive_risk` は含めない（§3.5 の表）。したがって既存の有効な E2E 校正ファイルは異なる安全床設定でもそのまま使え、床を下げればアーカイブは減る（保証は保存）。
- **`scoring_spec_hash` への反映**: E2E の指紋は、v0.9 までの S1 フィールド（`stage2_policy_mode` / 確定 `stage2_question` / `stage2_batch_policy` / `relation_prompt_version` / `cluster_*` / `tau_keep_clear` / `s1_decider_model` 等）に加えて、`spec_version="paper8-v1"`、`calibration_scope="hybrid_e2e_single"`、`routing_rule_version`、`tau_route=0.50`、`clear_keep` 規則の定義、`s2_model`、`s2_prompt_version`、`s2_prompt_sha256`、`s2_temperature`、`s2_max_output_tokens`、`s2_schema_version`、`score_1` の式、`score_2 = 1 - p_replaced`、`r_hyb` の分段式、`eligible` の定義を含める。API キー・エンドポイント URL・実パス・秘密情報は含めない。S1 単独の校正（`none` / `keep_only` 用）は v0.9 互換の S1 指紋（`calibration_scope="s1_single"` 相当）を使い、E2E の校正ファイルとは指紋で明確に分離する。

#### 2.4.3 Proposition 2a（Full-Archive E2E 単一校正の有限サンプル保証）

**命題 2a**: 固定ルーティング則 `rho`、S1 スコア `r_1`、S2 スコア `r_2` および合成規則 `(r_hyb, E_hyb)` を、Cal ラベルから独立に事前固定する。校正単位とテスト単位が交換可能で、Cal で `n_cal >= n_min(alpha)`、`admissible=true` の `lambda_hyb` を 1 回 fit したとき、テスト単位の誤アーカイブ率は

`P(archive_hyb(X_test) = 1 and Y_test = 1) <= alpha`

を満たす。ここで `E_hyb` と `r_hyb` は各単位の入力・モデル出力・固定ルールの関数であり、ラベル `Y` を使わない。

**証明**:

1. `X -> s_hyb(X) = r_hyb(X)` は校正ラベルに依存せず固定された `[0,1]` 値スコア関数である（S2 のモデル・プロンプト・温度・ルーティング則・閾値 `tau_route` は Cal 前に固定。校正で fit するのは `lambda_hyb` のみ）。したがって基礎補題を `s_hyb` に適用でき、
   `P(s_hyb(X_test) <= lambda_hyb and Y_test = 1) <= alpha`。
2. 最終アーカイブは `archive_hyb(X) = E_hyb(X) * 1[s_hyb(X) <= min(lambda_hyb, tau_max)]` であり、`min(lambda_hyb, tau_max) <= lambda_hyb` より
   `1[archive_hyb(X)=1] <= 1[s_hyb(X) <= lambda_hyb]`。
3. 両辺に `1[Y=1]` を掛けて期待値をとると
   `P(archive_hyb(X_test)=1 and Y_test=1) <= P(s_hyb(X_test) <= lambda_hyb and Y_test=1) <= alpha`。
   `E_hyb` による除外（非適格項目）と循環検出による除外は承認集合をさらに縮小するだけであり、期待値を増やさない。∎

- **S1 閾値流用が NG である理由（明示）**: 元の S1 保証はイベント `{r_1 <= lambda_1^eff}` に対するものであり、S2 が新たに作るアーカイブイベント `{E_hyb=1 and r_2 <= lambda_1^eff}` は一般にその部分集合ではない。S2 へ回る項目は S1 の保留条件（例: `r_1 > 0.50` や関係不明）で選択されているため、S2 のスコア分布は S1 校正時の分布と異なり、`lambda_1` をそのまま `r_2` に適用しても交換可能な校正保証は得られない。`A_hyb = A_S1` の単調性も、新規アーカイブを許す以上は成立しない。したがって E2E 校正（または後述の独立分割校正）が必須である。
- **S2 呼び出し失敗時**: 校正時・テスト時のいずれも固定ルールで `r_hyb=1.0, E_hyb=0` に落とす（ラベル非依存の縮小）。したがって API 失敗は新規アーカイブを生まず、保証を破らない。テスト時の失敗件数は ITT で開示する。

### 2.5 Mode 2b（研究用対照）: `full_archive_alpha_split` の独立分割校正

#### 2.5.1 手続き

1. 候補単位 Cal を、クラスタ単位・層化を保った固定シード（Paper 8 評価では `split_seed=20261232`、製品既定は引数）で互いに素な `Cal_1`, `Cal_2` に分割する。
2. リスク予算 `alpha_1, alpha_2 > 0` を `alpha_1 + alpha_2 <= alpha` で事前固定する（Paper 8 評価は `alpha_1=alpha_2=0.025`、`alpha=0.05`。`n_min(0.025)=39`、`n_min(0.05)=19`）。
3. **S1 分岐校正**: `Cal_1` の全候補単位の S1 スコア `r_1` とラベルから `fit_conformal_threshold(scores=r_1, unsafe=still_valid, alpha=alpha_1)` を 1 回 fit し、`lambda_1`（admissible、`n_1 >= n_min(alpha_1)`）を得る。実行時の S1 アーカイブ許可集合は
   `A_1(i) = 1[eligible_S1(i) and r_1(i) <= lambda_1^eff]`, `lambda_1^eff = min(lambda_1, floor)`（`eligible_S1` は非ガードかつ clear_keep でないなどの固定条件）。
4. **保留集合の定義**: S1 がアーカイブしなかった非ガード項目のうち、clear_keep でないものを
   `H(i) = 1[not guard(i) and not clear_keep_S1(i) and not A_1(i)]`
   とする（S1 分岐でアーカイブ済みの項目は `H=0`）。
5. **S2 分岐校正**: `Cal_2` のうち `H(i)=1` の項目だけで S2 を実行し（`m_H = |{i in Cal_2: H(i)=1}|`）、その S2 分岐スコア `s_2(i)`（S2 の有効な `archive_candidate` なら `r_2=1-p_replaced`、それ以外は `1.0`）とラベルから `fit_conformal_threshold(scores=s_2|_{H}, unsafe=still_valid|_{H}, alpha=alpha_2)` を 1 回 fit し `lambda_2` を得る。`m_H >= n_min(alpha_2)` かつ `admissible=true` を要求し、満たさない場合は S2 分岐を Fail-Closed で無効化する（S2 アーカイブ 0 件、S1 分岐のみ）。この場合 `calibration_invalid` / `branch2_disabled` を明示する。
6. 実行時の最終 S2 アーカイブを
   `A_2(i) = 1[H(i)=1 and eligible_S2(i) and s_2(i) <= lambda_2^eff]`, `lambda_2^eff = min(lambda_2, floor)`
   とする（`H` は実行時にも同じ `lambda_1^eff` と固定ルールで再計算）。`A_hyb = A_1 ∪ A_2`（定義より互いに素）。

- **安全床とルーティング床の束縛（重要）**: `H(i)` は `lambda_1^eff = min(lambda_1, floor)` に依存するため、`full_archive_alpha_split` では校正時の `routing_floor`（既定 `0.50`）を固定仕様として `scoring_spec_hash` と校正 JSON に含める。実行時に要求された `max_archive_risk` が校正時 `routing_floor` と一致しない場合は、`H` の定義が変わり S2 分岐の条件付き校正が無効になるため、Fail-Closed（`calibration_invalid` / 全候補保留）とする。`none` / `keep_only` / `full_archive_calibrated` では `max_archive_risk` は fit 後クランプのみでハッシュに含めない（§2.4.2）。
- **校正スコア指紋**: `full_archive_alpha_split` の指紋は E2E と同様に S1/S2 のモデル・プロンプト・スキーマ・ルーティング則・`routing_floor` を含め、`calibration_scope="hybrid_alpha_split"` とする。`alpha_1`, `alpha_2` と分割シードは校正ファイルのメタデータに固定し、ローダーが再 fit 時に検証する。

#### 2.5.2 Proposition 2b（alpha 分割校正の有限サンプル保証）

**命題 2b**: `Cal_1`, `Cal_2` が独立に分割され、S1 分岐の `lambda_1` が `Cal_1` で `alpha_1` に対して admissible、S2 分岐の `lambda_2` が `Cal_2` の保留部分 `H`（固定 `lambda_1` とラベル非依存ルールで選択）で `m_H >= n_min(alpha_2)` かつ `alpha_2` に対して admissible であるとき、テスト単位の周辺誤アーカイブ率は

`P(A_1(X_test) and Y_test=1) + P(A_2(X_test) and Y_test=1) <= alpha_1 + P(H(X_test)=1) * alpha_2 <= alpha_1 + alpha_2 <= alpha`

を満たす。

**証明**:

1. `Cal_1` とテストの交換可能性から、基礎補題を S1 スコア `r_1` に適用して `P(A_1(X_test)=1 and Y_test=1) <= alpha_1`（`A_1` は `eligible_S1` と `lambda_1^eff <= lambda_1` による縮小を含むので不等式は保存される）。
2. `lambda_1` は `Cal_1` のみの関数であり `Cal_2` のラベルから独立である。固定された `lambda_1` と固定ルールの下で、`Cal_2` のうち `H=1` の項目は、テスト単位を `H=1` に条件づけた分布と交換可能である（`H` は入力と固定ルールのみの関数でありラベルを使わない）。したがって S2 スコア `s_2` に基礎補題を適用でき、`m_H >= n_min(alpha_2)` と admissible の下で
   `P(A_2(X_test)=1 and Y_test=1 | H(X_test)=1, lambda_1) <= alpha_2`。
   両辺に `P(H=1)` を掛け、全期待値の法則より
   `P(A_2(X_test)=1 and Y_test=1) <= P(H(X_test)=1) * alpha_2 <= alpha_2`。
3. 定義より `A_1` は `H=0` の項目にのみ生じ、`A_2` は `H=1` の項目にのみ生じるので両イベントは排反である。よって和の確率は各確率の和に等しく、1–2 より
   `P((A_1 ∪ A_2)(X_test)=1 and Y_test=1) <= alpha_1 + P(H=1) alpha_2 <= alpha_1 + alpha_2 <= alpha`。
   テスト集合上の経験 FAR は単位指示の平均なので、その期待値も同じ上界を持つ（`E[FAR]` 表記と同値）。∎

- **サンプル効率の比較（理論値）**: 単一 E2E 校正は 1 つの閾値のため最低 `n_min(alpha)` 件（`alpha=0.05` で 19 件）で済む。`alpha_split` は `alpha_1=alpha_2=0.025` で `Cal_1` に 39 件、`Cal_2` の保留部分に 39 件が必要であり、保留率 `p_H` の下では最低 `39 + ceil(39 / p_H)` 件の生 Cal 候補を要する（`p_H<=1` でも最低 78 件）。保証を維持したまま分割するコストがサンプル効率の損失であり、`docs/47` H3b および §2.4 の Cal 内決定論的サブサンプリング曲線でこの差を事前登録指標として報告する。
- **注意**: `P(A_1∧Y)` は S1 が `eligible_S1` でない項目を含まないため `alpha_1` より小さくなりうるが、上界として `alpha_1` を使う。`alpha_1+alpha_2 < alpha` とすればさらに保守的になる。

### 2.6 機密境界・`strict_privacy`・fail-closed 保留

- **判定材料**: `MemoryEntry.sensitivity`（`public`, `internal`, `confidential`, `personal`）と `strict_privacy` フラグ、および S2 クライアントの局所性判定（`EscalationClient.local_only` 属性。`DecisionClientEscalatorAdapter` / 生成系アダプタは既存 `is_local_endpoint(provider, endpoint)` と同等の判定でこの属性を設定する）。クラウド＝非ローカル（外部ホスト）または局所性不明（`local_only=False`）とみなす。
- **規則（表）**:

| 条件 | S2 がローカル閉域（`local_only=true`） | S2 がクラウド/非ローカル |
| :--- | :--- | :--- |
| 通常（`strict_privacy=false`）かつ `sensitivity != "confidential"` | エスカレーション可 | エスカレーション可（設定された S2 へ） |
| `sensitivity == "confidential"`（クラスタ内のいずれか 1 件でも該当） | ローカル S2 のみ可（外部送信なし） | **絶対に送信しない**。該当未解決項目は keep + `needs_review=true`、`hold_reason="confidential_escalation_blocked"` |
| `strict_privacy=true` | ローカル S2 のみ可（confidential も含め外部送信なし） | **全エスカレーションを停止**（S2 を 1 回も呼ばない）。S1 の保留項目は keep + `needs_review=true`、`hold_reason="strict_privacy_escalation_blocked"` |
| S2 クライアント未設定 / 局所性不明 | 設定エラー（§3.2） | 設定エラー（エスカレーションを黙ってクラウドへフォールバックしない） |

- ルーティング単位はクラスタ全体で判定する。1 件でも `confidential` が含まれるクラスタは S2 へ送らず、`clear_keep` も行わず保留のまま（他の非機密メンバーだけを抜き出して送ることもしない）。`strict_privacy` 時はモード・S2 設定にかかわらず非ローカル S2 を一切呼ばず、統計 `escalation_privacy_blocked_count`, `confidential_blocked_count`, `cloud_requests_containing_confidential=0` を記録する。S1_SCORE など S1 が S2 を使わずに確定する判断は本エスカレーション境界の対象外であり、S1 自体の機密取扱いは既存の Stage 2／ローカル閉域契約に従う（クラウド S2 へは送信しない）。
- ログ・マニフェスト・エラー文字列に本文・API キー・エンドポイント資格情報を出さない。評価ハーネスは `ConfidentialCloudEgressCount=0` を安全ゲートとする（`docs/47`）。
- 既存 S1 がクラウド Decider の場合の Stage 2 送信は本節の対象外（従来どおり `local_only` の利用を推奨し、機密保護はローカル閉域構成が前提）。本仕様は少なくとも **クラウド System 2 へのエスカレーションを構造的に遮断**する。

### 2.7 S2 クライアント型 `EscalationClient`・プロンプト・出力契約・失敗時挙動

#### 2.7.1 専用プロトコル `EscalationClient`（Rev.1.1 修正）

現行 `DecisionClient`（`/v1/systemone`・`/v1beta/decisions`）は確率 API 専用であり、構造化 JSON 生成を行えない。したがって `stage3_escalator` は `DecisionClient` を要求せず、**stdlib のみ（`typing.Protocol` / `dataclasses`）の専用プロトコル**を `src/systemone_memory/escalation.py`（新規・外部依存ゼロ）に定義する。

```python
@dataclass(frozen=True)
class EscalationRequest:
    mode: str                     # "keep_only" | "full_archive"
    prompt_version: str           # "paper8-keep-only-v1" | "paper8-s2-escalation-v1"
    state: str                    # クラスタ本文・メタデータ・S1 文脈を含むプロンプト本文
    items: Tuple[Dict[str, Any], ...]  # 対象 entry_id / S1 スコア・関係・保留理由等
    schema_version: str = "1"

@dataclass(frozen=True)
class EscalationResponse:
    payload: Dict[str, Any]       # 検証前の構造化 JSON 辞書（items / decisions 配列）
    raw_text: str = ""
    model_name: str = ""
    latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0

@runtime_checkable
class EscalationClient(Protocol):
    model_name: str
    local_only: bool
    def escalate(self, request: EscalationRequest) -> EscalationResponse: ...
```

- `model_name` は校正指紋 `s2_model` に使う文字列、`local_only` は機密境界判定に使う bool（`True` のときのみローカル閉域とみなす。不明・未申告は `False` 扱い＝クラウドと同じく fail-closed 側）。
- Python API の `stage3_escalator` は `EscalationClient` 実装または callable を受け付け、callable は `wrap_callable_escalator(fn, *, model_name, local_only)` で `CallableEscalator` に包んでから使う。

**2 系統のアダプタ設計**:

1. **生成系 JSON アダプタ（構造化 JSON 生成が可能）**:
   - `gemini_generate`: provider 値 `gemini_generate`。stdlib `urllib.request` で Gemini `generateContent`（`responseMimeType="application/json"`、temperature=0、最大出力 256）を呼び、JSON を `EscalationResponse.payload` にパースする。認証は `MEMORY_ESCALATION_API_KEY`（未設定時は `GEMINI_API_KEY`）。`local_only` はエンドポイントが localhost/127.0.0.1 の場合のみ True。
   - `openai_compat`: provider 値 `openai_compat`。stdlib HTTP で OpenAI 互換 `/chat/completions`（`response_format={"type":"json_object"}`、temperature=0、最大出力 256）を呼ぶ。`MEMORY_ESCALATION_ENDPOINT` / `MODEL` / `API_KEY` を使用。`local_only` はエンドポイントの局所性で判定。
   - **カスタム callable**: `CallableEscalator`。Paper 8 評価ハーネスの Vertex AI ADC `gemini-3.8-flash` クライアント（`google.auth` はハーネス側のみ）も `EscalationClient` を実装（`escalate(request) -> EscalationResponse`, `model_name="gemini-3.8-flash"`, `local_only=False`）として同一インターフェースで接続する。コア 3 パッケージには `google.auth` を入れない。
2. **既存 `DecisionClient` ラッパ `DecisionClientEscalatorAdapter`**:
   - provider 値 `systemone` / `gemini_decision` / `mock` は `DecisionClient`（確率 API）を既存プロバイダから生成し、`DecisionClientEscalatorAdapter(client, *, model_name, local_only)` で `EscalationClient` に適合させる。
   - アダプタは `DecisionClient.decide()` の `noul` / `choice` 応答から、keep_only なら項目ごとの `clear_keep` 確率・確信度を、full_archive なら項目ごとの置換確率・対象候補・確信度を合成して `EscalationResponse.payload`（§2.7.2 の JSON 契約に一致）を返す。確率 API の表現力に依存する互換経路であり、品質上限は生成系 JSON アダプタより低くなりうることを明記する。
   - `mock` は `MockDecisionClient` をラップし、オフライン単体テスト・CI 用に決定論的なスキーマ妥当応答を返す。`systemone` / `gemini_decision` はそれぞれ `MEMORY_ESCALATION_ENDPOINT/MODEL`（未設定時は既存既定）で `DecisionClient` を生成する。`local_only` は既存 `is_local_endpoint(provider, endpoint)` と同一定義で判定する。
- **環境変数 `MEMORY_ESCALATION_PROVIDER` の許容値（確定）**:
  `""`（未設定 = escalator なし）/ `systemone` / `gemini_decision` / `mock` / `gemini_generate` / `openai_compat`。
  `create_escalator_from_env()` は上記以外を `ValueError` とし、`gemini_generate` / `openai_compat` で必須設定（model、endpoint 等）が欠ける場合も `ValueError`。`systemone`/`gemini_decision`/`mock` は `DecisionClientEscalatorAdapter` を返す。カスタム callable は環境変数値ではなく Python API から直接渡す（`.env.example` にその旨をコメント）。
- **呼び出し回数の勘定**: `EscalationClient.escalate` の呼び出し 1 回を `escalation_calls` に加算し、既存 `max_api_calls` 予算に含める（`DecisionClientEscalatorAdapter` 内部の `decide` 呼び出しも 1 回以上消費しうるため、アダプタの実呼び出し回数を stats に記録する）。

#### 2.7.2 プロンプト版・出力検証・失敗時挙動

- **プロンプト版**:
  - Keep-Only: `paper8-keep-only-v1`。入力は対象クラスタの記憶本文・メタデータ（`topic`, `valid_from`, `condition_scope` 等の既存表示範囲）・S1 の保留理由と確率。出力は `decision in {"clear_keep","still_uncertain"}` と `confidence`。**アーカイブの語彙・指示を出力スキーマに含めない**。
  - Full-Archive: `paper8-s2-escalation-v1`。入力は同様にクラスタ本文・S1 の各項目スコア／関係・ルーティング結果。出力は上記 JSON 配列（`decision`, `relation`, `supersedes_target`, `p_replaced`, `confidence`）。`archive_candidate` は「対象が同一クラスタの別項目に置換される確率 `p_replaced`」を返す。モデルには `temperature=0`（固定）、構造化 JSON 出力を要求し、`s2_prompt_sha256` を校正指紋に含める。
- **出力検証**: 必須キー・型・列挙・`id` の一致・`supersedes_target` の同一クラスタ内存在・自己参照禁止・`p_replaced` の有限 `[0,1]` を検証する。1 項目でも不正ならそのクラスタの S2 出力全体を無効化し、全未解決項目を `uncertain`（keep + 保留、アーカイブなし）に倒す（部分採用しない Fail-Closed）。
- **例外**: タイムアウト・HTTP エラー・429・空応答・パース不能はすべて同じ Fail-Closed。製品の自動リトライは行わない（呼び出し側の予算・タイムアウト制御に委ねる）。評価ハーネスの 429 対処は `docs/47` で別途凍結する。

### 2.8 マニフェスト・ストア・統計への追加（監査・Undo 互換）

- `ManifestDecision` の既存フィールド（`entry_id`, `action`, `superseded_by`, `reason`, `relation`, `needs_review`, `hold_reason`, `supersession_score`, `relation_probability`）は意味を維持する。任意追加フィールド案（既存 JSON は未知キー無視、旧リーダー互換）:
  - `escalation_branch`: `"s1" | "s2" | "none"`（既定 `None`）
  - `escalation_decision`: `"clear_keep" | "archive_candidate" | "uncertain" | "not_escalated"`（既定 `None`）
  - `s1_risk_score`: 元の S1 スコア（`r_hyb` と異なる場合の監査用、既定 `None`）
  - `s2_risk_score`: S2 の `r_2`（該当時、既定 `None`）
  - `escalation_cleared`: bool（keep_only/full で `needs_review` を `clear_keep` にした場合 true、既定 False）
- `supersession_score` の意味: `none` / `keep_only` では従来どおり S1 の `r_1`。`full_archive_calibrated` / `full_archive_alpha_split` では校正テンプレート・監査に使う最終スコア `r_hyb`（非適格項目は監査用に `1.0` センチネル、元スコアは `s1_risk_score`/`s2_risk_score` に保持）。`store.apply` / `undo_last_apply` は既存方式どおり `status_before` を丸ごと復元するため、新メタデータ付き適用も 1 コマンド Undo 可能。
- `stats` 追加案: `escalation_mode`, `escalation_calls`, `escalation_cleared_review`, `escalation_archived_s2`, `escalation_blocked_count`, `escalation_errors`, `escalation_budget_exhausted`, `escalation_calibration_scope`, `stage2_policy_mode`, `stage2_batch_policy`, `stage2_max_docs_per_batch`。`stats.conformal` に `calibration_scope`, `escalation_mode`, `scoring_spec_hash`, `n_cal`, `n_min`, `threshold_lambda`, `effective_threshold_lambda`, `admissible`, `calibrated`, `reason` を維持・拡張し、`alpha_split` では `alpha_s1`, `alpha_s2`, `threshold_lambda_s1`, `threshold_lambda_s2`, `n_cal_s1`, `n_cal_s2_held`, `branch2_disabled` を追加する。
- `scoring_spec_hash` の canonical JSON は v0.9 の `compute_scoring_spec_hash` を拡張し、モード別に上記フィールドを決定論的に含める。秘密情報・絶対パス・エンドポイント URL は含めない。

---

## 3. プロダクト同期設計（`AGENTS.md` Release Parity 準拠）

### 3.1 バージョン単一真実源（`v0.10.0`）

- `pyproject.toml`、`src/systemone_pathfinder/__init__.py`、`src/systemone_memory/__init__.py`、`src/systemone_gate/__init__.py` を `0.10.0` に統一する。
- `SERVER_INFO["version"]` を `src/systemone_pathfinder/unified_mcp.py`、`mcp_server.py`、`src/systemone_memory/mcp_server.py`、`src/systemone_gate/mcp_server.py` で `0.10.0` に統一する。
- `src/systemone_pathfinder/capabilities.py` の `triage_safety` / `memory_hygiene` / `visual_search` の version と `tool_boundaries` を v0.10.0 の契約文言へ更新する。
- 4 スキル（`.agents/skills/*/SKILL.md`）の見出し版表記、`README.md`、`README_ja.md`、`docs/USER_MANUAL_ja.md`、`docs/USER_MANUAL_en.md` を `v0.10.0` に同期する。

### 3.2 Python API 変更（`src/systemone_memory/`）

- `curate_memory` 追加引数:
  - `curation_policy_mode: str = "conditional_v010"`（既存の `conditional_v090` / `legacy_v080` も有効）
  - `escalation_mode: str = "none"`
  - `stage3_escalator: Optional[EscalationClient | Callable[..., EscalationResponse]] = None`（v0.10 ハイブリッド用。§2.7 の専用プロトコル `EscalationClient` 実装または callable。既存 legacy `stage3_client: Optional[DecisionClient]` とは別）
  - `strict_privacy: bool = False`
  - `stage2_batch_policy: Optional[str] = None`（`None` はモード既定。v010 は `topic_disjoint`、v090/legacy は `legacy_contiguous`）
  - `alpha_split_s1: Optional[float] = None` / `alpha_split_s2: Optional[float] = None`（研究用 `full_archive_alpha_split` 時のみ。既定は `alpha/2` ずつ）
- バリデーション:
  - `escalation_mode != "none"` は `curation_policy_mode == "conditional_v010"` を要求。`stage3_escalator is None` かつモードが `none` 以外なら設定エラー `ValueError`（どの環境変数／引数が必要か平易に示す）。ただし `strict_privacy=true` で非ローカル S2 をブロックする場合も、クライアント設定自体は要求した上で送信を遮断するのか、未設定エラーにするかを統一する。**本仕様では「モードが `none` 以外なら S2 クライアント設定必須。設定がローカルでない場合に `strict_privacy` が発動して fail-closed 保留」とする**（黙ってローカル扱い・黙ってスキップしない）。
  - `alpha_split_s1 + alpha_split_s2 <= conformal_alpha` を要求。不正は `ValueError`。`calibration_path` の読み込み時は raw `escalation_mode` ではなく **`calibration_scope` 互換表**（§3.5）でリクエストの `escalation_mode` と照合し、非互換・`scoring_spec_hash` 不一致なら L0 Fail-Closed（クラッシュせず保留、理由を `conformal.reason` に `calibration_scope_mismatch` / `scoring_spec_hash_mismatch` と明示）。壊れた JSON・alpha 不一致・スキーマ違反は v0.9 同様 `ValueError`。
- `calibrate_memory_gate` / `extract_review_template` 拡張:
  - `calibration_scope: Optional[str] = None`（`s1_single` / `hybrid_e2e_single` / `hybrid_alpha_split`。省略時は manifest の `stats.escalation_mode` / `conformal.calibration_scope` から決定）。
  - `alpha_s1`, `alpha_s2`, `split_seed: int = 0`（`hybrid_alpha_split` 用）。
  - **入力 manifest の必須情報**: 各候補の `supersession_score`（E2E では `r_hyb`）と `still_valid` ラベル、`scoring_spec_hash`、`calibration_scope`。`alpha_split` では `s1_risk_score`, `s2_risk_score`（無ければ `supersession_score` と分岐情報）, `s1_clear_keep`, `s1_guard`, `s2_archive_candidate` 等の分岐メタデータを manifest/template records に含め、`memory_calibrate` が Cal_1 用 S1 校正 → Cal_2 の H 選択 → S2 校正を再現できるようにする（ラベル記入シートにも分岐情報を保持し、利用者は `still_valid` を埋めるだけ）。
  - `n_cal < n_min(alpha)` / 不成立 / `m_H < n_min(alpha_s2)` は v0.9 と同じ Fail-Closed（ファイルを書かず `samples_needed` / `branch2_disabled` / `reason` を返す）。`apply=True` 時のみ schema v2 を原子的置換で保存。
- 変更しない契約: `schema_version="1"` の記憶ストア JSON 後方互換、`dry_run=true` 既定、`undo_memory` の `status_before` 復元、`purge_memory` の不可逆警告、既存 `legacy_v080` 経路。

### 3.3 CLI 設計（`sys1-memory` / `sys1 memory`）

- `curate` に追加:
  - `--policy-mode {legacy_v080,conditional_v090,conditional_v010}`（既定 `conditional_v010`）
  - `--escalation-mode {none,keep_only,full_archive_calibrated,full_archive_alpha_split}`（既定 `none`）
  - `--strict-privacy`（フラグ、既定 false。環境変数 `MEMORY_ESCALATION_STRICT_PRIVACY` が真なら常に有効）
  - `--stage2-batch-policy {topic_disjoint,single_document,legacy_contiguous}`（既定はモード依存。v010 研究用 ablation 用）
  - `--alpha-s1 FLOAT` / `--alpha-s2 FLOAT`（`full_archive_alpha_split` 用、既定は `alpha/2` ずつ。片方だけ指定した場合は他方を `alpha - 指定値` で補完し範囲検証）
  - 既存の `--calibration`, `--max-archive-risk`, `--json`, `--apply` 等を維持。
- `calibrate` に追加:
  - `--scope {s1_single,hybrid_e2e_single,hybrid_alpha_split}`（省略時 manifest から自動判定、明示不一致は fail-closed または `ValueError`）
  - `--alpha-s1 FLOAT` / `--alpha-s2 FLOAT`（分割スコープ用）
  - `--split-seed INT`（既定 `0`、Paper 8 評価では `20261232`）
  - 既存の `--template-out`, `--labels`, `--records`, `--out`, `--apply`, `--json` を維持。既定は dry-run で、`--apply` 時のみ v2 JSON を保存。
- 人間向け出力は 4 区分（最新版採用／旧版アーカイブ／条件違い両方保持／安全側保留）を維持し、エスカレーションについて平易な 1–2 行を追加する（例: 「追加の確認モデルで保留中の X 件を確認済みにしました（新たにアーカイブしたものはありません）」）。`--json` は MCP と同じフィールドを返す。
- S2 クライアント設定: `MEMORY_ESCALATION_PROVIDER` / `MEMORY_ESCALATION_MODEL` / `MEMORY_ESCALATION_ENDPOINT` / `MEMORY_ESCALATION_API_KEY` / `MEMORY_ESCALATION_STRICT_PRIVACY`（既定 `0`）。`MEMORY_ESCALATION_PROVIDER` の許容値は `systemone` / `gemini_decision` / `mock`（`DecisionClientEscalatorAdapter` 経由）と `gemini_generate` / `openai_compat`（生成系 JSON アダプタ経由）。未設定なら escalator なし。`create_escalator_from_env()` を CLI/MCP で共用し、カスタム callable は Python API から直接渡す（`CallableEscalator`）。秘密値はログ・出力に出さない。`sys1 memory ...` パススルーでも同一動作。

### 3.4 MCP 設計（`curate_memory` / `memory_calibrate`）

#### 3.4.1 `curate_memory`（`src/systemone_memory/mcp_server.py`）

- 追加引数（全プロパティに意味のある `description`、既存の TDQS 6 セクション `Purpose: / Inputs: / Outputs: / Constraints: / Errors: / Example:` を更新）:
  - `curation_policy_mode`: enum に `conditional_v010` を追加、default `conditional_v010`。description に「v0.10 既定は Stage 2 責務純化 + topic_disjoint。v090/legacy は研究・回帰用」。
  - `stage2_batch_policy`: enum `topic_disjoint` / `single_document` / `legacy_contiguous`、default はモード依存（v010 は topic_disjoint）。研究用引数であることを description に明記。
  - `escalation_mode`: enum 4 値、default `none`。`keep_only`（再校正ゼロの保留解消）、`full_archive_calibrated`（要専用校正 JSON）、`full_archive_alpha_split`（研究用対照、要 v2 校正 JSON）を説明。S2 は `stage3_escalator` ではなくサーバー環境変数 `MEMORY_ESCALATION_*` から `create_escalator_from_env()`（`EscalationClient`）で構築する（MCP に API キーやクライアントを晒さない）。
  - `strict_privacy`: boolean、default false。true かつ非ローカル S2 の場合は S2 を呼ばず fail-closed 保留（`hold_reason="strict_privacy_escalation_blocked"`）であること、`confidential` は常にクラウド S2 へ送らないことを description に明記。
- `annotations`: `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: false` を維持し、`openWorldHint` はクラウド S2 を呼びうるため `true` に更新する（ローカル閉域でも保守的に true）。
- `ux_summary`: 既存 4 区分（`✅ 最新版として採用` / `🗄️ 旧版としてアーカイブ` / `🤝 条件が違うため両方保持` / `⚠️ 安全側で保留（要確認）`）を維持。Conformal / FAR / λ / S2 等の専門用語を第一報に出さず、エスカレーション結果を平易な文（「追加の確認モデルで確認待ち X 件を確認済みにしました」「新たに旧版としてアーカイブ: Y 件」等）で示す。`ux_summary` に CLI 専用フラグ `--apply` 等を混ぜない。L0 のときは「確認データがあと X 件必要。`memory_calibrate` で校正 JSON を作成できます」という次の一手を維持する。
- 出力: 既存 `dry_run`, `stats`, `manifest`, `reasons`, `ux_categories`, `next_step_hint`, `applied`, `would_apply_to_store`, `undo_hint` を維持し、`stats` に §2.8 のフィールドを追加。`manifest.decisions` に新メタデータを追加。`next_step_hint` は L0 / keep_only 未校正 / full 校正不足 / strict_privacy ブロック / 予算枯渇で具体的な次の一手（`memory_calibrate`、ローカル S2 設定、保留確認など）を返す。
- 既定 `dry_run=true` 維持。`store_dir` 指定時は `dry_run=false` の明示時のみ書込み、適用後も `undo_memory` で `status_before` 復元。`undo_memory` / `purge_memory` / `memory_manifest` の既存契約を壊さない。

#### 3.4.2 `memory_calibrate`

- 追加引数:
  - `calibration_scope`: enum `s1_single` / `hybrid_e2e_single` / `hybrid_alpha_split`（省略時は manifest から自動判定。指定した description に「S1 単独校正」「E2E 単一校正」「alpha 分割校正（研究用）」）。
  - `alpha_s1`: number（`hybrid_alpha_split` 用、既定 `alpha/2`）、`alpha_s2`: number（既定 `alpha - alpha_s1`）、`split_seed`: integer（既定 `0`）。`alpha_s1 + alpha_s2 <= alpha` を検証。
- 既存の `manifest_path`, `labels`, `labels_path`, `records`, `records_path`, `alpha`, `max_archive_risk`, `export_template`, `out_path`, `dry_run` を維持。`export_template=true` の確認シートには `calibration_scope`, `scoring_spec_hash`, 分岐メタデータ（`s1_risk_score`, `s2_risk_score`, `s1_clear_keep`, `s1_guard`, `s2_archive_candidate` 等）を含め、利用者は `still_valid` だけを記入できる。
- `annotations`: `readOnlyHint:false`, `destructiveHint:false`, `idempotentHint:false`, `openWorldHint:false` を維持（`memory_calibrate` 自体はネットワーク呼び出しなし）。description に `calibration_scope` と `dry_run` 既定 true、`hybrid_alpha_split` は研究用対照、Fail-Closed 条件を明記。
- 出力: 既存フィールドに加え `calibration_scope`, `escalation_mode`, `n_cal`, `n_min_required`, `samples_needed`, `threshold_lambda`, `effective_threshold_lambda`, `safety_floor_clamped`, `alpha_s1`, `alpha_s2`, `n_cal_s1`, `n_cal_s2_held`, `branch2_disabled`, `scope_hash_consistent`, `ux_summary`, `next_step_hint`。`hybrid_alpha_split` 不成立時は `branch2_disabled=true` と平易な理由を返し、S2 分岐なしの安全側案内をする。`dry_run=true` 既定、`dry_run=false` 時のみ v2 JSON を保存。

### 3.5 校正 JSON schema v2 と `scoring_spec_hash`

- v0.9 の `schema_version="1"` 校正ファイルは v0.10 でも `conditional_v090` / `legacy_v080` の互換経路で読み込める（変更しない）。`conditional_v010` の新規校正ファイルは `schema_version="2"` を出力し、`schema_version="1"` を v0.10 新モードで受け取った場合は指紋不一致／スコープ不一致として L0 Fail-Closed にする。

```json
{
  "schema_version": "2",
  "calibration_scope": "s1_single | hybrid_e2e_single | hybrid_alpha_split",
  "escalation_mode": "none | keep_only | full_archive_calibrated | full_archive_alpha_split",
  "alpha": 0.05,
  "scoring_spec_hash": "<SHA-256 of canonical frozen scoring pipeline spec>",
  "records": [
    {
      "id": "<entry id>",
      "risk_score": 0.12,
      "still_valid": true
    }
  ]
}
```

- `hybrid_alpha_split` では上記に加え `alpha_s1`, `alpha_s2`, `routing_floor`, `split_seed`, 各 record の `split`（`cal_1`/`cal_2`）、`s1_risk_score`, `s2_risk_score`, `s1_clear_keep`, `s1_guard`, `s2_archive_candidate` を必須とする（レコードは `s1_single` / `hybrid_e2e_single` と共通スキーマ内の任意フィールドとして追加）。
- **`calibration_scope` 互換表（Rev.1.1 修正）**: 校正 JSON 読み込み時の互換チェックは raw `escalation_mode` フィールドではなく **`calibration_scope`** で行う（JSON の `escalation_mode` は監査用の参考情報であり、`keep_only` が `none` 用 S1 校正を再利用する等の正当な組み合わせを壊さないため）。

| 校正 JSON の `calibration_scope` | 許可するリクエストの `escalation_mode` | 備考 |
| :--- | :--- | :--- |
| `s1_single` | `none` / `keep_only` | S1 単独校正。v0.9 互換の S1 指紋。`none` と `keep_only` の両方で同一ファイルを再利用可 |
| `hybrid_e2e_single` | `full_archive_calibrated` のみ | E2E 単一校正専用 |
| `hybrid_alpha_split` | `full_archive_alpha_split` のみ | alpha 分割校正専用（研究用対照） |
| 上記以外・欠落 | すべて不許可（L0 Fail-Closed） | `schema_version="2"` では `calibration_scope` 必須。`schema_version="1"` は v010 新モードでは非対応（L0 Fail-Closed） |

- 不一致時の `conformal.reason` は `calibration_scope_mismatch`、指紋不一致は `scoring_spec_hash_mismatch` とし、どちらも全候補を `keep + needs_review=true` の L0 保留にして自動アーカイブ 0 件とする。
- `scoring_spec_hash` の対象（canonical JSON, `sort_keys=True`, 秘密情報なし）:

| フィールド群 | `s1_single`（none / keep_only 用） | `hybrid_e2e_single` | `hybrid_alpha_split` |
| :--- | :---: | :---: | :---: |
| `spec_version` | `paper8-v1` | `paper8-v1` | `paper8-v1` |
| `stage2_policy_mode` / `stage2_policy` / `stage2_question` / `stage2_batch_policy` | 必須 | 必須 | 必須 |
| `relation_prompt_version`, `relation_probe_symmetric`, `relation_probe_temporal_mode` | 必須 | 必須 | 必須 |
| `cluster_linkage`, `cluster_sim_threshold`, `max_cluster_size`, `tau_keep_clear`, `anchor_guard` | 必須 | 必須 | 必須 |
| `s1_decider_model`, `score_1` 定義 | 必須 | 必須 | 必須 |
| `calibration_scope` | `s1_single` | `hybrid_e2e_single` | `hybrid_alpha_split` |
| `routing_rule_version`, `tau_route`, `clear_keep` 規則, `eligible` 定義 | 含めない | 必須 | 必須 |
| `s2_model`, `s2_prompt_version`, `s2_prompt_sha256`, `s2_temperature`, `s2_max_output_tokens`, `s2_schema_version` | 含めない | 必須 | 必須 |
| `score_2`, `r_hyb` 分段式 | 含めない | 必須 | 必須（分岐スコア式） |
| `routing_floor`（校正時の `max_archive_risk`） | 含めない | 含めない | 必須 |
| `max_archive_risk`（fit 後の単調クランプ値） | 含めない | 含めない | 上記 `routing_floor` として必須（実行時一致検証） |

- 上記以外（API キー、エンドポイント URL、絶対パス、実プロジェクト ID、タイムスタンプ等）はハッシュに含めない。`keep_only` は `s1_single` の校正ファイルをそのまま再利用するため、v0.9 互換の S1 指紋から S2 関連を増やさない。

### 3.6 `capabilities.py` / `sys1 doctor` / `.env.example`

- `capabilities.py`:
  - `memory_hygiene.version = "0.10.0"`、`default_policy_mode = "conditional_v010"`、`supported_policy_modes = ["legacy_v080","conditional_v090","conditional_v010"]`、`default_escalation_mode = "none"`、`escalation_modes = ["none","keep_only","full_archive_calibrated","full_archive_alpha_split"]`、`escalation_providers = ["systemone","gemini_decision","mock","gemini_generate","openai_compat"]`、`escalation_client_protocol = "EscalationClient.escalate(request) -> EscalationResponse"`、`escalation_custom_callable = true`、`escalation_decision_client_adapter = true`、`stage2_untagged_anchor_disjoint_packing = true`、`calibration_scope_compatibility_via_scope = true`、`stage2_api_error_hold_reason = "stage2_api_error"`、`keep_only_zero_recalibration_guarantee = true`、`full_archive_e2e_calibration = true`、`full_archive_alpha_split = true`、`confidential_cloud_escalation_blocked = true`、`strict_privacy_fail_closed = true`、`stage2_topic_disjoint_batching = true`、`calibration_schema_version = "2"` を追加。既存の `default_max_archive_risk = 0.50`、`memory_calibrate = true` 等は維持。
  - `triage_safety`: `plan_bound_single_use_token = true`, `toctou_checks = true`, `unpreviewed_apply_disabled_default = true` を維持し、`plan_token_atomic_claim = true`、`plan_token_lock = "threading.RLock"`（または同等の説明フィールド）を追加。
  - `tool_boundaries` の 4 文言を v0.10.0 の内容（v010 既定、Hybrid Escalation、機密クラウド S2 遮断、RLock 原子 claim、deny ルールの第 1 防衛線）へ更新する。
- `sys1_cli.py` の `_format_doctor_text`: `Memory Hygiene v0.10.0: policy=conditional_v010 escalation_modes=none|keep_only|full_archive_calibrated|full_archive_alpha_split default_escalation=none escalation_providers=systemone|gemini_decision|mock|gemini_generate|openai_compat s2_privacy=fail_closed confirm_calibrate=2 ...` を出力しつつ、既存の `safety_floor=0.5`・`calibrate=True` 等の情報も保持する。`Triage Safety v0.10.0: plan_token=True ... atomic_claim=True` を表示。
- `.env.example`: ヘッダを v0.10.0 に更新し、新規環境変数のコメント例を追加する（値は空または安全な既定のみ、秘密値・実 IP・個人パスなし）:
  - `MEMORY_ESCALATION_PROVIDER=`（空 = 無効。許容値: `systemone` / `gemini_decision` / `mock` = `DecisionClientEscalatorAdapter`、`gemini_generate` / `openai_compat` = 生成系 JSON アダプタ。カスタム callable は Python API から渡す）
  - `MEMORY_ESCALATION_MODEL=`
  - `MEMORY_ESCALATION_ENDPOINT=`
  - `MEMORY_ESCALATION_API_KEY=`
  - `MEMORY_ESCALATION_STRICT_PRIVACY=0`（1 で非ローカル S2 を全面遮断・fail-closed 保留）
  - コメントで「既定 `escalation_mode=none`、クラウド S2 利用時は機密項目を送信しない／厳格機密はローカル閉域のみ、Paper 8 の Vertex `gemini-3.8-flash` は `EscalationClient` 実装のカスタム callable で接続」を明記。

### 3.7 4 スキル・日英マニュアル・README の同期

- `.agents/skills/memory-hygiene/SKILL.md`: 見出しを `v0.10.0` に更新。`conditional_v010` 既定、Stage 2 責務純化、`escalation_mode` の 3 モード + 研究対照、Keep-Only は「アーカイブを増やさず確認待ちを減らす」、Full-Archive は「専用校正が必要」、機密・strict_privacy はクラウド S2 へ送らず保留、`memory_calibrate` の新スコープ（S1 / E2E / alpha split）を平易な会話例とプレーン表記（生 LaTeX 禁止）で追記。重複見出しなし。
- `.agents/skills/decision-organizer/SKILL.md`: 見出しを `v0.10.0` に更新し、§4.2 のハーネス deny ルール例＋「非敵対的ショートカット抑止の第 1 防衛線であり、エイリアス・`python -c` 迂回・OS 権限分離／スナップショットの境界」を誠実に追記。既存の Plan-Bound / Undo 契約は不変。
- `.agents/skills/ragless-tree-search/SKILL.md` / `decision-gatekeeper/SKILL.md`: 見出し版のみ `v0.10.0` に同期（機能変更なしのため本文契約は不変）。
- `docs/USER_MANUAL_ja.md` / `docs/USER_MANUAL_en.md`:
  - 冒頭版・21 ツール表記・注意書きを v0.10.0 に同期（MCP ツール数 21 は不変、`apply=true` 旧記述が残らないこと、FAQ 末尾が未回答見出しで終わらないこと）。
  - レシピ C に新フラグ（`--policy-mode conditional_v010` 既定、`--escalation-mode`、`--strict-privacy`、`calibrate --scope`）と平易な会話例を追加。
  - レシピ B（MCP の安全な仕訳）付近に §4.2 の deny 設定例を追加し、守れる範囲・守れない範囲を明記。
- `README.md` / `README_ja.md`: v0.10.0 の機能要約（Stage 2 純化、Hybrid Conformal Escalation 3 モード、機密境界、Release Parity Gate）を簡潔に同期。`docs/46`・`docs/47` への相対参照を追加。

### 3.8 `experiments/test_v091_release_parity.py` の拡張項目と品質ゲート

- 既存 Parity Gate に追加する検証:
  1. バージョン単一真実源（v0.10.0）: `pyproject.toml`、3 パッケージ、4 MCP `SERVER_INFO`、`capabilities.py` の 3 セクション、4 スキル見出し、README/日英マニュアル。
  2. `curate_memory` スキーマ: 全 TDQS 6 セクション、`annotations` に `openWorldHint` を含む、全 property に `description`、`curation_policy_mode` の enum に `conditional_v010` があり default が `conditional_v010`、`policy` に旧 default が残らない、`escalation_mode` の enum 4 値と default `none`、`strict_privacy` default `false`、`max_archive_risk` と `memory_calibrate` が description に存在、MCP `ux_summary` に `--apply` が混入しない。
  3. `memory_calibrate` スキーマ: `calibration_scope` enum、`alpha_s1`/`alpha_s2`/`split_seed` の description、default `dry_run=true`、`annotations`、description に E2E/alpha split の Fail-Closed と研究用対照の注記。
  4. `capabilities` / `sys1 doctor`: `memory_hygiene.default_policy_mode == "conditional_v010"`、`escalation_modes` 4 値、`escalation_providers` 5 値、`escalation_client_protocol`、`confidential_cloud_escalation_blocked == true`、`keep_only_zero_recalibration_guarantee == true`、`stage2_untagged_anchor_disjoint_packing == true`、`triage_safety.plan_token_atomic_claim == true`、doctor テキストに `policy=conditional_v010`・`safety_floor=0.5`・`calibrate=True`・`atomic_claim=True`・`escalation_providers=` が含まれる。
  5. `.env.example`: 既存必須キーに加え `MEMORY_ESCALATION_PROVIDER` / `MEMORY_ESCALATION_MODEL` / `MEMORY_ESCALATION_ENDPOINT` / `MEMORY_ESCALATION_API_KEY` / `MEMORY_ESCALATION_STRICT_PRIVACY` が存在し、provider の許容値（`systemone`, `gemini_decision`, `mock`, `gemini_generate`, `openai_compat`）がコメントに列挙され、秘密値・個人パス・実 IP を含まない。
  6. 4 スキル: 生 LaTeX `$...$` なし、重複見出しなし、decision-organizer に `permissions.deny` 例と `Move-Item`・`python -c` の限界説明、memory-hygiene に `conditional_v010`・`escalation_mode`・`strict_privacy`・機密クラウド拒否の記述。
  7. 日英マニュアル: v0.10.0、`memory_calibrate`、`conditional_v010`、`escalation_mode`、`--strict-privacy`、deny 設定例、`python -c` 迂回限界、FAQ の完結。
- 新規・拡張ユニットテスト（Stage P8-1 で実装）:
  - Stage 2: v010 既定・v090/legacy 文言固定・`topic_disjoint` で同一 topic がバッチに混在しない・untagged の `anchor_disjoint` パッキング（confidential・メディア付き・アンカー空は単一文書、通常テキストはアンカー共有文書を同居させない first-fit、bs=10 上限）・呼び出し数上界・Stage 2 API エラー項目が Stage 3/S2 に渡らず `hold_reason="stage2_api_error"` になること・既存バッチ回帰。
  - 数理: Keep-Only で `A_hyb == A_S1`（ランダム入力/プロパティ風）、`scoring_spec_hash` 不変、FAR 保存、E2E 単一校正の `r_hyb` 分段式と非適格センチネル、alpha split の `H` 定義・`AlphaSplit` 不成立 fail-closed、安全床単調性、S1 閾値流用禁止の検出。
  - クライアント型: `EscalationClient` プロトコル（`escalate(request)->EscalationResponse`, `model_name`, `local_only`）、`DecisionClientEscalatorAdapter`（systemone/gemini_decision/mock）、`gemini_generate`/`openai_compat` の設定検証（実 API は呼ばないモック transport）、`CallableEscalator`、`calibration_scope` 互換表（`s1_single` を none/keep_only 両方で許可、E2E/split 専用、不一致 L0 Fail-Closed）。
  - プライバシー: `confidential` のクラウド S2 送信 0（モッククライアント呼び出し記録）、`strict_privacy` で S2 呼び出し 0、機密混在クラスタ全体ブロック、ログに本文・資格情報なし。
  - MCP/CLI/校正: v010 manifest → `memory_calibrate` schema v2 → `curate_memory` L1、E2E/alpha split フロー、`dry_run=true` 非破壊、`undo_memory` で新メタデータ復元、`legacy_v080`/`conditional_v090` 回帰、`strict_privacy` UX、`next_step_hint`。
  - 実行安全: `plan_tokens` 並列競合テスト（§4.1）、`test_v091_release_parity.py` 拡張自体。
- 品質ゲートは `AGENTS.md` の全項目（unittest 全件、pytest、ruff `E9,F`、mypy、外部依存遮断下 unittest、秘密情報・絶対パス・実 IP スキャン CLEAN、build + twine check）を PASS させる。

---

## 4. 同梱する実行安全の小改善（設計確定）

### 4.1 `src/systemone_pathfinder/plan_tokens.py`: `threading.RLock` による原子的 claim 設計

#### 4.1.1 現状認識（v0.9.1 時点）

- v0.9.1 の `plan_tokens.py` は `_STORE_LOCK = threading.Lock()` を設け、`issue_plan_token`・`verify_plan_token` 系・`consume_plan_token`・`reset_plan_token_store` のストアアクセスをインラインで保護している。`consume_plan_token` はデコード・HMAC 検証の後、同一ロック内でストア照合・期限・未消費確認・`consumed_at_epoch` 更新を行っており、単一プロセス内のスレッド競合は既に概ね防がれている。
- 残る改善余地は、①非再入 `Lock` のため将来 `_lookup_and_check` 等のロック取得ヘルパを `consume` から入れ子で呼ぶと自己デッドロックする構造リスク、②ロック内処理が複数関数へ分散し「原子的 claim」の契約が読み取りにくい点である。本仕様は **RLock + 単一 claim ヘルパ**へ整理し、並列競合テストを常設する。

#### 4.1.2 設計

1. ストアロックを `_STORE_LOCK = threading.RLock()` に変更する。`issue_plan_token` / `_prune_store_locked` / `_lookup_and_check_locked` / `consume_plan_token` / `verify_plan_token` / `reset_plan_token_store` はすべて同じ RLock を取得する。RLock により、ロック保持中に同一スレッドが `_prune_store_locked` や `_payload_from_dict` 等の補助関数を呼んでも再入可能（ただし I/O・ネットワーク・ユーザーコールバック・`sleep` はロック内で一切行わない）。
2. 検証と消費の分離:
   - `verify_plan_token(token, now=None)`: 署名・デコード（ロック外）→ RLock 内でストア照合・`token_digest` 照合・`plan_id` 照合・`plan_hash` 照合・期限確認・未消費確認 → payload 返却。ストアの `consumed_at_epoch` は変更しない。期限切れは `TOKEN_EXPIRED`、消費済みは `TOKEN_REUSED`。
   - `consume_plan_token(token, now=None)`: 署名・デコード（ロック外、失敗は `TOKEN_INVALID`/`TOKEN_REQUIRED`）→ RLock を 1 回だけ取得し、**ロック内の単一クリティカルセクション**で再検証（ストア存在、`hmac.compare_digest(record.token_digest, token_digest)`、`plan_id` 一致、`hmac.compare_digest(compute_plan_hash(decoded), record.plan_hash)`、`now_epoch >= expires_at_epoch` なら `TOKEN_EXPIRED`、`consumed_at_epoch is not None` なら `TOKEN_REUSED`）→ 成功時のみ `record.consumed_at_epoch = now_epoch` を書き込み、ロック解放後に payload を返す。
   - 失敗時は `consumed_at_epoch` を変更せず、例外でロックを確実に解放する（`with` 文）。
3. **原子的 claim の意味**: 論理的線形化点は RLock 内の `consumed_at_epoch` 更新。成功するスレッドは最大 1 つであり、敗者は「既に消費済み」なら必ず `TOKEN_REUSED`、期限も同時に過ぎていれば実装順序に従い期限確認を先に行うため `TOKEN_EXPIRED`（時刻引数を固定した競合テストでは全敗者が `TOKEN_REUSED`）。同じトークンで 2 回 `apply_triage_moves` が成功することはない。`issue` 時の `_prune_store_locked` は RLock 内で期限切れ監査レコードを掃除するが、消費済み記録は猶予期間内は残し、リプレイ検出（`TOKEN_REUSED`）を失わない。
4. **スコープの誠実な境界**: この RLock は **単一 Python プロセス内のスレッド間**の競合を防ぐ。マルチプロセス・マルチワーカー（別プロセスの MCP サーバー、gunicorn ワーカー等）ではプロセスごとに `_ISSUED` と秘密鍵が別物になるため、プロセスをまたぐ単回性はこのインメモリ実装では保証しない。マルチワーカー対応が必要な場合は共有ストア（原子的ファイルロック、SQLite トランザクション、CAS 付き KVS 等）への永続化と別契約が必要であり、本仕様では「単一プロセス内 RLock 原子 claim」と明記して過大主張しない。

#### 4.1.3 並列競合テスト（常設・敵対的）

- `experiments/test_pathfinder.py`（または新規 `experiments/test_plan_token_atomic_claim.py`）へ以下を追加:
  1. **同時 consume レース**: `token = issue_plan_token(...)` の後、`threading.Barrier(n)` で n=32 スレッドを同時解放し、全員が `consume_plan_token(token, now=fixed_now)` を呼ぶ。成功はちょうど 1 件、失敗 n-1 件はすべて `PlanTokenError` かつ `code == TOKEN_REUSED`。90 回以上反復（固定シード不要の決定的検証、各反復で新規トークン）して成功数 1・`_ISSUED[nonce].consumed_at_epoch` が単一値であることを確認する。
  2. **verify と consume の競合**: 複数スレッドで `verify_plan_token` と `consume_plan_token` を同時実行し、verify は「未消費なら成功」または「消費後なら `TOKEN_REUSED`」のいずれかであり、例外の取り違えやクラッシュがないこと。タイムアウト（テストハング）を検出するため各 future に制限時間を設ける。
  3. **expiration/issue/prune 競合**: 異なる TTL の多数トークンを並列発行・検証・消費・`reset_plan_token_store` 混在させ、デッドロックせず、他トークンの状態を壊さないこと。
  4. **再入安全性**: RLock 導入後にヘルパがロック保持中に別ヘルパを呼ぶ経路をテスト（または静的検証）し、自己デッドロックしないこと。
  5. **回帰**: 既存の `TOKEN_REQUIRED` / `TOKEN_INVALID` / `TOKEN_EXPIRED` / `TOKEN_REUSED` / `PLAN_MISMATCH` / `TOCTOU_MODIFIED` / `DESTINATION_INVALID` / `UNPREVIEWED_APPLY_DISABLED` の全既存テストが不変で PASS。

### 4.2 ハーネス側 `mv` / `Move-Item` deny ルール例と誠実な境界（日英マニュアル・`decision-organizer/SKILL.md` 追記）

#### 4.2.1 追記する設定スニペット（例）

`docs/USER_MANUAL_ja.md` / `docs/USER_MANUAL_en.md` の Plan-Bound 節、および `.agents/skills/decision-organizer/SKILL.md` の安全ルール節へ、次の趣旨の例を追記する（キー名・マッチ構文は各ハーネスの現行バージョンにより異なるため、導入時に公式ドキュメントで確認する旨を添える）。

Claude Code の `.claude/settings.json`（`permissions.deny` の列挙例）:

```json
{
  "permissions": {
    "deny": [
      "Bash(mv:*)",
      "Bash(mv *)",
      "Bash(Move-Item:*)",
      "Bash(Move-Item *)",
      "Bash(move:*)",
      "Bash(move *)"
    ]
  }
}
```

OpenCode の `opencode.json`（シェル権限の deny 列挙例）:

```json
{
  "permission": {
    "bash": {
      "mv": "deny",
      "mv *": "deny",
      "Move-Item": "deny",
      "Move-Item *": "deny",
      "move": "deny",
      "move *": "deny"
    }
  }
}
```

- 目的: エージェントが非敵対的な近道として `mv` / `Move-Item` を直接実行し、`apply_triage_moves` の指紋・単回トークン・Undo ジャーナルを迂回する事故を減らす**第 1 防衛線**。
- 導入時は既存の許可設定（`ask`/`allow` の並び順・優先規則）を確認し、プロジェクト設定とユーザー設定のどちらに置くかを明記する。シェルコマンドのエイリアスや PowerShell 関数だけでなく、`apply_triage_moves` を呼ぶ経路が通常の承認フローであることを SKILL / マニュアルで再強調する。

#### 4.2.2 誠実な限界説明（必ず併記）

- この deny ルールは **善意のエージェントによるショートカット抑止** には有効だが、**敵対的・巧妙な迂回やプロンプトインジェクションに対するセキュリティ境界ではない**。次の迂回は防げない:
  - シェルエイリアス・関数・ラッパー（`Set-Alias`、`function`、`doskey`、シェル設定ファイルの改変）
  - フルパス実行（`/bin/mv`、`C:\...\mv.exe` 等）、`cmd /c move`、`sh -c 'mv ...'`、PowerShell の別コマンドレットや .NET API
  - `python -c "import shutil; shutil.move(...)"`、スクリプトファイルを書いてからの `python script.py`、その他許可されたインタプリタ／ツール（`git mv` 等を含む）
  - シンボリックリンク・ハードリンク・リダイレクト・アーカイブ展開・エディタや MCP 以外のツール経由のファイル改変
  - ハーネス設定ファイル自体を編集できる場合のルール無効化、別ハーネス・別シェルからの実行
- 物理的な保証（ツール非依存の原状回復・権限逸脱防止）には、**OS 権限分離**（対象ディレクトリをエージェントのシェルから read-only にし、書き込みを MCP サーバープロセスのみに与える）または **ワークスペース事前スナップショット / CoW Undo**（Phase C: Tier 2/3）が必要である。単回トークン契約・RLock・deny ルールを「何でも安全」と説明しない。
- `docs/USER_MANUAL_ja.md` / `en.md` と `decision-organizer/SKILL.md` には、この「第 1 防衛線 / 第 2 防衛線（OS 権限分離・スナップショット）」の区別を、生 LaTeX を使わず平易な表または箇条書きで記載する。

---

## 5. Stage P8-1 実装への引渡しと受入チェック（本セッションでは未実施）

- **実装対象ファイル（予定）**:
  - `src/systemone_memory/conditional.py`: `DEFAULT_POLICY_V010`, `STAGE2_QUESTION_V010`, モード定数, ルーティング・合成スコア・alpha split 補助、指紋計算拡張。
  - `src/systemone_memory/curate.py`: v010 Stage 2 バッチスケジューラ（`topic_disjoint` / `single_document` / `legacy_contiguous`）、モード分岐、`stage3_escalator` 連携、機密・strict_privacy ゲート、統計・マニフェスト拡張。
  - `src/systemone_memory/calibrate.py`: schema v2、`calibration_scope`、E2E 単一校正、alpha split 校正、Fail-Closed メッセージ。
  - `src/systemone_memory/cli.py` / `mcp_server.py`: 新引数・TDQS 6 次元・annotations・4 区分平易 UX・dry_run 既定・next_step_hint・undo 互換。
  - `src/systemone_memory/store.py`: 任意監査メタデータ（既存 JSON 後方互換、Undo 復元）。
  - `src/systemone_pathfinder/capabilities.py` / `sys1_cli.py` / `.env.example`: 能力診断・doctor・設定例。
  - `src/systemone_pathfinder/plan_tokens.py`: `threading.RLock` + 単一 claim ヘルパ（§4.1）。
  - `.agents/skills/*/SKILL.md`（4 スキル）、`docs/USER_MANUAL_{ja,en}.md`、`README{,_ja}.md`、`experiments/test_v091_release_parity.py` 拡張、新規テスト。
- **受入チェック（Stage P8-1 完了条件）**:
  - [ ] §1.2 の `DEFAULT_POLICY_V010` / `STAGE2_QUESTION_V010` 文字列が定数と完全一致し、v090/legacy の既存文言が不変。
  - [ ] `topic_disjoint` の不変条件（同一 topic は 1 バッチに最大 1 件、untagged 単一文書）と呼び出し数上界をテストで検証。
  - [ ] Keep-Only で `A_hyb == A_S1`、`scoring_spec_hash` 不変、既存校正ファイル再利用、`needs_review` のみ変化することをテストで検証。
  - [ ] E2E 単一校正で `r_hyb` 分段式・非適格センチネル `1.0`・安全床クランプ・S1 校正非流用・L0 Fail-Closed・ハッシュ分離をテストで検証。
  - [ ] Alpha split で `alpha_1+alpha_2<=alpha`、`H` 再計算、保留不足時 branch2 Fail-Closed、`routing_floor` 不一致 Fail-Closed をテストで検証。
  - [ ] 機密・strict_privacy でクラウド S2 呼び出しが 0 件（モックで呼び出し記録を検査）かつ保留理由が付与される。
  - [ ] MCP 21 ツールの TDQS / annotations / property descriptions / `dry_run=true` / `ux_summary` に CLI フラグ混入なし / `undo_memory` 復元互換をテストで検証。
  - [ ] `plan_tokens.py` の並列 claim テスト（n=32、成功 1、敗者全員 `TOKEN_REUSED`）がハングせず PASS。
  - [ ] `AGENTS.md` の全品質ゲート PASS、外部依存ゼロ、`schema_version="1"` の記憶ストア後方互換維持。
  - [ ] 4 スキル・日英マニュアル・README に v0.10.0 と deny ルールの誠実な限界説明が反映され、`test_v091_release_parity.py` 拡張が PASS。

---

## 6. 人間承認待ちチェックリスト（Stage P8-0 凍結判断）

以下は本セッションでは決定せず、人間の明示承認を待つ（承認結果は末尾の追記ログに記録する）：

- [ ] **1. Stage 2 文言**: §1.2 の `DEFAULT_POLICY_V010` / `STAGE2_QUESTION_V010` の確定文言でよいか（日本語併記や語句変更を行う場合は生成・校正の指紋が変わるため、実装前に確定する）。
- [ ] **2. バッチ既定**: v0.10.0 の既定を `conditional_v010` + `topic_disjoint` とし、`single_document` を研究用 ablation、`conditional_v090` / `legacy_v080` を再現用に残す方針でよいか。既定切り替えに伴い v0.9 校正ファイルが v010 では L0 Fail-Closed になる（再校正導線を表示）ことを承認するか。
- [ ] **3. エスカレーション既定・API 契約**: 製品既定を `escalation_mode="none"` とし、`keep_only` / `full_archive_calibrated` / `full_archive_alpha_split`（研究用）を明示 opt-in にする方針でよいか。`stage3_escalator` と環境変数 `MEMORY_ESCALATION_*` の名前・必須設定・Fail-Closed 方針を承認するか。
- [ ] **4. 数理仕様**: Proposition 1（Keep-Only 単調保存・再校正ゼロ）、Proposition 2a（E2E 単一校正、`r_hyb` 定義、S1 閾値流用禁止、`max_archive_risk` 事後単調クランプ）、Proposition 2b（`alpha_1+alpha_2<=alpha` 分割校正、`routing_floor` 束縛）の定義を凍結してよいか。
- [ ] **5. 機密境界**: `sensitivity="confidential"` を含むクラスタはクラウド S2 へ一切送らず保留、`strict_privacy=true` では非ローカル S2 を全停止して fail-closed 保留、ローカル閉域 S2 のみ許可、という境界でよいか。
- [ ] **6. 校正 JSON schema v2 / ハッシュ**: §3.5 のフィールド・`scoring_spec_hash` の対象（E2E で S2 モデル・プロンプト・ルーティングを含め、`max_archive_risk` は E2E では除外、alpha split では `routing_floor` として含める）でよいか。
- [ ] **7. 実行安全小改善**: `plan_tokens.py` の `threading.RLock` + 単一 claim ヘルパ + 並列競合テスト（n=32、単一プロセス内保証とマルチプロセス非保証の明記）、および日英マニュアル・`decision-organizer/SKILL.md` の deny ルール例＋迂回限界の追記でよいか。
- [ ] **8. Release Parity 同期範囲**: §3 の CLI/MCP/能力診断/.env/4 スキル/日英マニュアル/README/`test_v091_release_parity.py` 拡張項目を v0.10.0 の必須完了条件として凍結してよいか。
- [ ] **9. 評価プロトコルとの接続**: `docs/47_paper8_eval_prereg.md` の v3 データ設計・条件・仮説・予算 $2.50 を本仕様と一体で承認するか（詳細チェックリストは `docs/47` §8）。

---

## 追記ログ

- **2026-12-19: Stage P8-0 初版作成（凍結案）**。`docs/45` のマスター計画に基づき、Stage 2 責務純化（`DEFAULT_POLICY_V010` / `STAGE2_QUESTION_V010` / `topic_disjoint`）、Hybrid Conformal Escalation の 3 モード + `full_archive_alpha_split`、Proposition 1 / 2a / 2b、機密・strict_privacy 境界、v0.10.0 の Release Parity 同期設計、`plan_tokens.py` の RLock 原子 claim 設計、deny ルール例と限界説明を記載した。本セッションではコード編集・データ生成・API 呼び出し・git 操作は未実施であり、§6 の承認待ちで停止する。
- **2026-12-19: 人間による条件付き承認・Rev.1.1 凍結（2026-12-19）**。人間レビューで提示された 5 点の必須修正を反映して凍結した。修正理由と内容: ①S2 クライアント型の整合: 現行 `DecisionClient` は確率 API 専用で構造化 JSON 生成を行えないため、`stage3_escalator` を stdlib のみの専用プロトコル `EscalationClient`（`escalate(request) -> EscalationResponse`、`model_name` / `local_only` 属性）へ改め、生成系 JSON アダプタ（`gemini_generate` / `openai_compat` / カスタム callable、Paper 8 の Vertex `gemini-3.8-flash` も同一インターフェース）と `DecisionClientEscalatorAdapter`（`systemone` / `gemini_decision` / `mock`）の 2 系統を設計、`MEMORY_ESCALATION_PROVIDER` 許容値・`.env.example`・`capabilities.py` を同期。②`topic_disjoint` の untagged 処理改善: フラットフォルダでの呼び出し爆発を避けるため、通常テキスト（confidential 以外・メディアなし・`anchor_terms` 非空）は既存 stdlib・0 API の `anchor_terms()` によるアンカー非共有貪欲パッキング `anchor_disjoint`（上限 bs=10）へ変更し、confidential・メディア付き・アンカー空は単一文書バッチ維持。③校正互換チェックを raw `escalation_mode` ではなく `calibration_scope` 互換表（`s1_single` は none/keep_only 両方許可、`hybrid_e2e_single` は full_archive_calibrated 専用、`hybrid_alpha_split` は full_archive_alpha_split 専用）へ変更。④Stage 2 API エラー項目に専用 `hold_reason="stage2_api_error"` を付与し、機密ゲート未通過のままクラウド S2 へエスカレーションされないよう Stage 3/S2 対象外（常に保留）に固定。⑤`DEFAULT_POLICY_V010` / `STAGE2_QUESTION_V010` の `"personal chit-chat or unrelated notes"` を `"personal chit-chat or non-business filler"` に変更（`topic_disjoint` バッチでの誤除外リスク回避）。あわせて §1.4.1 の誤字（「州に」→「同一バッチに」）、§2.3.1 の監査フィールド名を §2.8 の `escalation_branch` / `escalation_decision` に統一、テスト拡張項目を更新。Stage P8-1 へ進行する。
- **2026-12-20: Rev.1.2 事後製品修正（v3 評価後・`paper8-routing-v2`）**。Paper 8 v3 ブラインド評価（`paper8-routing-v1`、コミット `adc36e1`）により、≥3 要素クラスタで `clear_keep_S1` を `S1_SCORE`（`r_1 <= tau_route`）より先に評価すると、別項目との `unrelated_or_additive >= 0.65` が真の置換証拠（低リスク `r_1`）を押し潰して 18 件の旧版を取りこぼすことが判明した（`docs/48` §5.3）。v3 の評価数値自体は一切変更せず凍結保持したうえで、製品版 `v0.10.0` の `conditional.py` では `S1_SCORE` / `s1_archive` を `clear_keep_S1` より先に評価するよう修正し、`DEFAULT_ROUTING_RULE_VERSION = "paper8-routing-v2"` へ更新した（旧 `paper8-routing-v1` の E2E/Split 校正ファイルは `scoring_spec_hash` 不一致で L0 Fail-Closed となり安全に分離される。`s1_single` の `none`/`keep_only` 指紋は不変）。
