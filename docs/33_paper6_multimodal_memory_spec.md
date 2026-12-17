# Paper 6 設計・数理仕様書 Rev.1（凍結）: Multimodal Sleep-Time Memory Curation for Computer-Use Agents and Video Streams

**作成日**: 2026-12-17  
**対象バージョン**: `systemone-pathfinder v0.7.0`（`src/systemone_memory/` マルチモーダル記憶拡張・`derived_from` DAG purge・堅牢化 `transition` Bisect；Layer 1 は stdlib のみ）  
**関連文書**: `docs/32_paper6_computer_use_video_memory_plan.md`（計画）、`docs/34_paper6_eval_prereg.md`（事前登録）、`docs/32b_paper6_pilot_report.md`（Stage 0 実測）

---

## 1. Stage 0 実測（固定 seed 20261223・予算 $0.20 以内）

| 測定 | 実測結果 |
| :--- | :--- |
| 動画直入力（`ContentPart.video`） | OpenCode Go `gemini-decision-2`・Google Direct `gemini-decision-2`・Vertex `gemini-3.8-flash` の **3 チャネルすべてで受理**。正答 3/3（Vertex）、decision2 確率 0.96–0.98 |
| 動画トークン曲線 $T_{\text{vid}}(D)$ | decision2（OpenCode/Google 共通）: $T=100+67D$（$R^2=1.000$、5/10/15 秒で 435/770/1105）。Vertex `gemini-3.8-flash`: $T_{\text{in}}=55+60D$（$R^2=1.000$、355/655/955） |
| 決定論的キーフレーム（差分閾値 6.0） | 各動画 3 枚・計 9 枚（800×520 px、決定フレーム含む）。Decision2 による 3 画像一括トリアージは平均 3,447 入力トークンで決定フレーム検出 **0/3**、キーフレーム推奨=**false**（正直な負け結果） |
| GUI スクショ確率分布（28 枚・5 カテゴリ） | noise 平均: settings 0.034 / error 0.170 / idle-spinner **0.950** / popup **0.750** / confidential 0.175。confidential 平均: settings 0.031 / error 0.030 / idle 0.026 / popup 0.028 / confidential_toast **0.420**。分離中点閾値: noise **0.4718**（max_neg 0.2922 / min_pos 0.6513）、confidential **0.0826**（max_neg 0.0380 / min_pos 0.1272） |
| 状態遷移ペア比較（8 組） | 正答 8/8、平均 $P(\text{changed})=0.9974$ |
| 微小 UI 刺激リーク検査（5 組） | OLD/NEW/v1/v2/revised/updated/旧/新 の違反 **0 件** |
| コスト | 48 コール、入力 69,290 / 出力 245 トークン、概算 **$0.0091**（上限 $0.20 内、エラー 0） |
| SHA-256 リーク検査 | Paper 4/5（Stage 0・v1.0・v1.1）全メディアとの交差 **0** |

> **Stage 0 からの重要な撤回・再定義（誠実な申し送り）**: 固定 1 画像 ≒ 1,064 トークン（Paper 4 実測）のため、短時間動画（5〜15 秒）では **動画直入力（435〜1,105 トークン）の方が複数キーフレーム画像よりはるかに安い**。加えて今回の Decision2 一括キーフレーム判定は検出 0/3 だった。したがって「キーフレーム抽出が常に動画直入力より優る」とは主張せず、動画直入力を主経路、キーフレームを非対応チャネル・長時間動画・フレーム単位操作向けの補助経路とする。

---

## 2. 形式命題（数理仕様）

### Prop. 1: マルチモーダル睡眠圧縮と鮮度保存

画面ストリーム $N$ フレームに対し、完全重複率 $\pi_{\text{dup}}$、ノイズ/スピナー率 $\pi_{\text{noise}}$、機密映り込み率 $\pi_{\text{conf}}$、上書き旧状態率 $\pi_{\text{sup}}$ とし、各除去率を $\rho_k$ とする。睡眠キュレーション後の正味フレーム数は
$$N_{\text{keep}} = N\left(1 - \pi_{\text{dup}}\rho_{\text{dup}} - \pi_{\text{noise}}\rho_{\text{noise}} - \pi_{\text{conf}}\rho_{\text{conf}} - \pi_{\text{sup}}\rho_{\text{sup}}\right),$$
入力トークン削減率は $\Delta T/T = 1 - N_{\text{keep}}/N$（画像 1 枚 $T_{\text{img}}\approx1{,}064$ 固定のため、フレーム数削減率とトークン削減率は一致する）。鮮度保存率は最新状態フレームが `keep_latest` に残る確率 $F=\Pr(\text{latest state retained})$ で測り、次を満たす必要がある:
$$F \ge 1-\varepsilon,\qquad \mathrm{QA}_{\text{curated}} \ge \mathrm{QA}_{\text{append-only}}-\delta_{\text{tol}}.$$

### Prop. 2: 動画スクリーニング＋VLM エスカレーションのコスト優位条件

動画直入力トークンは Stage 0 実測より $T_{\text{vid}}(D)=a_v+b_vD$（decision2: $a_v=100,b_v=67$；Vertex: $a_v=55,b_v=60$）。常に VLM で全編処理するコストを $C_{\text{VLM}}$、System 1 動画スクリーニング（出力 0 トークン）のコストを $C_{\text{scr}}$、VLM 精査へ昇格する割合を $q_{\text{seg}}$ とすると、2 段階トリアージが全編 VLM より安価である条件は
$$C_{\text{scr}} + q_{\text{seg}} C_{\text{VLM}} < C_{\text{VLM}}
\iff q_{\text{seg}} < q^*_{\text{vid}} := 1 - \frac{C_{\text{scr}}}{C_{\text{VLM}}}.$$
キーフレーム画像 $K$ 枚のコストは $T_{\text{kf}}(K)\approx a_k + K\,T_{\text{img}}$ であり、動画直入力と比べた損益分岐は $T_{\text{vid}}(D) > a_k + K T_{\text{img}}$、すなわち
$$D > D^*_{\text{kf}}(K) = \frac{a_k + K T_{\text{img}} - a_v}{b_v}.$$
decision2 の Stage 0 実測（$T_{\text{img}}\approx1{,}064$, $a_v=100$, $b_v=67$、3 枚一括キーフレーム実測 3,447 tokens より $a_k\approx255$）で $K=1$ でも $D^*\approx18.2$ 秒、$K=3$ で $D^*\approx50.0$ 秒となり、15 秒以下の短い操作録画では動画直入力がキーフレームより安い。したがって v0.7.0 は「短い録画は動画直入力、非対応・長時間・フレーム操作はキーフレーム」を既定の使い分けとする。

### Prop. 3: 到着順ストリームと視覚状態比較の分離契約

追記型操作ストリーム（到着順 $1,\dots,n$ が状態遷移順と一致し、タイムスタンプまたは到着番号が信頼できる）では、Stage 3 の最新状態特定に追加 API コールは不要であり、
$$\mathrm{Cost}(\text{metadata\_only}) = 0 \text{ (Stage 3 API calls)} \le \mathrm{Cost}(\text{visual sorting}).$$
一方、順序が逆転・欠損したアーカイブではメタデータ順序と真の状態順が乖離するため、順序破損確率 $p_{\text{perm}}$ と視覚判定精度 $r_{\text{vis}}>0.5$ に対し、視覚対称比較（A→B と B→A の両順で確認）が有効になる条件は
$$p_{\text{perm}} > \frac{1-r_{\text{vis}}}{2r_{\text{vis}}-1}.$$
境界は Stage 3 Exp M3 で到着順・逆順・乱順ストリームを比較して実測する。

### Prop. 4: `derived_from` DAG 削除伝播の不変条件

記憶エントリ集合 $V$ と、派生辺 $u\to v$（$u\in v.\text{derived\_from}$ のとき $u$ は $v$ の親）の DAG を考える。任意のソース $u\in V$ を物理削除したとき、$u$ から到達可能な子孫集合
$$\mathrm{Desc}(u)=\{v\in V:\ u\leadsto^{+} v\}$$
の全ノード（要約・抽出事実・監査キャッシュ等）を同一トランザクションで物理削除する。不変条件は
$$\mathrm{Remain}(u)=\lvert\mathrm{Desc}(u)\cap \mathrm{store}_{\text{after}}\rvert = 0,\qquad V_{\text{other}} = V\setminus(\{u\}\cup\mathrm{Desc}(u)) \text{ は不変}.$$
`dry_run=true` では削除計画のみ返し、`apply=true`（CLI `--apply` / MCP `dry_run=false`）でのみ物理削除する。物理削除は復元不能である旨を必ず応答に含める。

---

## 3. `v0.7.0` 後方互換インターフェース契約

### 3.1 `src/systemone_memory/`（stdlib のみ）

- `MemoryEntry` に任意フィールドを後方互換追加（既定値付き）:
  - `media_ref: Optional[str] = None`, `media_sha256: str = ""`, `media_kind: str = ""`, `frame_index: Optional[int] = None`
  - `content_parts: Tuple[ContentPart, ...] = ()`（実行時添付用・JSON 非保存、既存 `to_dict()` を壊さない）
  - `to_dict()/from_dict()` はメディアメタデータを保存し、旧 JSON も読込可能。
- `load_directory_entries(..., include_media="auto"|"true"|"false" = "false", capabilities=None, min_image_long_edge_px=512)`:
  - 画像/PDF を `MemoryEntry` として読み込み `media_ref/media_sha256/media_kind/frame_index` と `content_parts` を設定。512 px 未満 PNG はスキップし `skipped_media`/`skipped_low_resolution` 報告。
  - テキスト専用 Decider（`ModelCapabilities.is_multimodal == False`）で `include_media="auto"` のときはメディアを読み込まず安全にフォールバック。
- `curate_memory(..., include_media="auto"|"true"|"false" = "false", capabilities=None)`:
  - Stage 0: テキスト SHA-256 ＋ メディア SHA-256 完全重複 ＋ **連続同一フレーム圧縮**（同一 media_sha256/frame_index の連続重複を 1 件に圧縮）。
  - Stage 2: 価値・機密ゲート。視覚添付エントリは `DecisionClient.decide` へ画像/PDF の `ContentPart` を添付してネイティブ評価（テキスト専用モデル時は `skipped_media` を返しテキストのみ処理）。
  - Stage 3: 状態クラスタ内の最新版特定。視覚エントリは改訂クラスタ（`topic`/`session` または正規化タイトル/`frame_index`）で並べ、`DecisionSorter` へメディア添付または到着順メタデータ（`metadata_only`）で並ぶ。
  - 返却 `MemoryCurationResult.stats` に `media_loaded`, `skipped_media`, `skipped_low_resolution`, `compressed_continuous_frames` 等を追加。
- `FileMemoryStore.delete(entry_id, physical=True)` を `derived_from` DAG 全子孫へ伝播（既存実装を検証・拡張し、トランザクション journal の `physical_delete` レコードに `affected` を保存し `recover()` が削除を完了できること）。
- 新 API `purge(store, entry_id, dry_run=True)` ＋ CLI `sys1-memory purge --store <dir> --entry-id <id> [--dry-run|--apply] [--json]` ＋ MCP `purge_memory(store_dir, entry_id, dry_run=true)`:
  - `dry_run=true`（既定）: 対象子孫一覧・件数・警告のみ返しファイルを変更しない。
  - `apply=true` / `--apply` / `dry_run=false`: 物理削除を実行し、`deleted_ids`, `remaining_descendants=0`, `irreversible=true` を返す。
- `unified_mcp.py` の `memory` プロファイルに `purge_memory` を統合し、`sys1 doctor` にマルチモーダル記憶衛生と purge 対応を表示する。

### 3.2 `src/systemone_pathfinder/binary_bayes.py`（堅牢化 transition Bisect）

- `ProbabilisticBinarySearch` / `search()` / 関連ヘルパに後方互換引数 `reprobe_votes: int = 1`, `symmetric_confirm: bool = False` を追加。
  - `reprobe_votes=1` は従来と完全同一動作（100% 後方互換）。
  - `reprobe_votes=3` 等では各 pivot の `noul` 確率を複数回再確認し、多数決（または中央値確率）でノイズを低減する。
  - `symmetric_confirm=True` では反転確認（前後を入れ替えた対称質問）を加え、矛盾時に再確認する。
- CLI/MCP の `bisect_history` 等からは省略可能オプションとして公開（既存呼び出しは不変）。

---

## 4. Stage 2 受入基準

1. 既存 263 `unittest` ＋ 6 `pytest` が 1 件も壊れない。
2. `experiments/test_p6_stage2_memory.py` が次を網羅:
   - `MemoryEntry` メディアフィールドの後方互換既定値と JSON roundtrip。
   - `load_directory_entries` の `include_media="auto"/"true"/"false"`、テキスト専用フォールバック、512 px 未満除外。
   - `curate_memory` のメディア重複・連続同一フレーム圧縮、視覚 ContentPart 伝播、テキスト専用モデル時の安全フォールバック。
   - `purge` / `FileMemoryStore.delete(physical=True)` の DAG 全子孫削除と `remaining=0`、`dry_run` 非破壊性、非子孫の不変性。
   - `sys1-memory purge` CLI と MCP `purge_memory`、`unified_mcp` の memory プロファイル登録、`sys1 doctor` の記憶衛生表示。
   - 堅牢化 `transition` Bisect の `reprobe_votes=1` 互換と `reprobe_votes=3` ノイズ耐性改善。
3. Exp M0 合成証明（`experiments/exp_p6_m0_synthetic.py`、API $0）が Prop 1–4・DAG 不変条件・3 破綻境界を PASS し、`experiments/p6_m0_synthetic_results.json` と `docs/32c_p6_m0_synthetic_report.md` を出力。
4. `ruff check src scripts --select E9,F` 0 件、`mypy` 全 3 パッケージ 0 件、外部依存ゼロ。
