# System 1 Pathfinder v0.9.0（日本語ガイド）

[English README](README.md) | [論文1 (DOI: 10.5281/zenodo.24972909)](https://doi.org/10.5281/zenodo.24972909) | [論文2 (DOI: 10.5281/zenodo.25001970)](https://doi.org/10.5281/zenodo.25001970) | [論文3 (DOI: 10.5281/zenodo.25267409)](https://doi.org/10.5281/zenodo.25267409) | [論文4 (DOI: 10.5281/zenodo.25314795)](https://doi.org/10.5281/zenodo.25314795) | [論文5 (DOI: 10.5281/zenodo.25317402)](https://doi.org/10.5281/zenodo.25317402) | [論文6 (DOI: 10.5281/zenodo.25331938)](https://doi.org/10.5281/zenodo.25331938) | [論文7 (DOI: 10.5281/zenodo.25409766)](https://doi.org/10.5281/zenodo.25409766) | [マニュアル＆用語解説](docs/USER_MANUAL_ja.md)

**System 1 Pathfinder** は、Vector DB やタグ付けといった下ごしらえなしに、手元の散らかったフォルダを「探す・並べる・仕分ける・RAG 用に整える」ための Python ライブラリ／CLI／MCP サーバーです。

文章を長々と生成する代わりに、「どれくらい当てはまりそうか」という確率だけを返す **System 1 デシジョンモデル**（ローカルの `Strands Decider v2` / `Laya`、クラウドの `Jev` / Google `gemini-decision-1`）を道案内に使っています。外部依存はゼロで、Python 3.10 以上の標準ライブラリだけで動きます。

---

## できること（v0.9.0・統合 20 ツール MCP `sys1 mcp` / 条件付き睡眠記憶キュレーション / 全書込み Dry-run＋Undo 統一 / Plan-Bound 単回トークン）

```mermaid
flowchart LR
    A["社内文書群"] --> B["Stage 0: 空・完全重複を除外"]
    B --> C["Stage 2: 機密・ノイズ判定（ローカル System 1）"]
    C --> D["教師なし改訂クラスタリング"]
    D --> E["Stage 3: 最新版判定（HodgeRank + SPRT）"]
    E --> F["クリーンな RAG マニフェスト"]
    E -. "必要なときだけ" .-> G["上位モデル（任意）"]
```

| やりたいこと | コマンド / MCP ツール | ポイント |
| :--- | :--- | :--- |
| 初見のフォルダや履歴から探す | `sys1-find tree` / `bisect`<br>MCP: `search_tree`, `bisect_history` | Vector DB を作らずに探索。見つからない探し物は統計ブレーキ（SPRT）で 90.8% 早く見切れる。 |
| 日付なしメモを本文で並べる | `sys1-sort`（`--wizard` 付き）<br>MCP: `sort_documents`, `suggest_criterion_questions` | タイトルや更新日時が不揃いでも、本文の前後関係で整列。2 択に 2〜3 回答えるだけで方針も特定。 |
| ゴミを混ぜずにフォルダ仕訳 | `sys1-triage` / `sys1-find undo`<br>MCP: `triage_files`, `apply_triage_moves`, `undo_triage` | 個人メモや機密文書は既存フォルダへ押し込まない（誤配置 0%）。最初は動かさないプレビュー＋ワンコマンド復元。v0.8.1 の MCP プレビューは `plan_token` / `plan_hash` を発行し、承認後の `apply_triage_moves(moves, plan_token=...)` は指紋照合（差し替え・TOCTOU・リプレイ防止）と部分集合適用に対応。`apply=true` の一括適用は既定で拒否（`SYS1_ALLOW_UNPREVIEWED_APPLY=1` の明示オプトイン時のみ）。 |
| RAG DB 構築前のお掃除 | `sys1-curate`<br>MCP: `curate_for_rag` | `企画書_最終.docx` と `企画書_最終_修正.docx` だらけの資料から真の最新版だけを厳選。旧版汚染は 65%→5%、DB サイズは 71% 削減（元ファイルは削除しません）。 |
| エージェント記憶の条件付き睡眠整理（v0.9.0） | `sys1-memory`<br>MCP: `curate_memory`, `memory_manifest`, `undo_memory`, `purge_memory` | 長期運用で溜まった記憶の重複・ノイズ・機密をローカル除外し、条件併存・期間限定例外を System 1 関係 probe＋校正済み非対称 Conformal Selective Archiving で区別して非破壊マニフェスト＋Undo で整理（未校正 L0 は安全側保留・4 区分 UX）。`store_dir` / `--store` 指定時も既定 Dry-run プレビューに統一し、マルチモーダル記憶（`include_media="auto"\|"true"\|"false"`）や `derived_from` DAG 完全削除 `purge_memory` を安全に運用可能。 |
| 添付画像・PDF の承認ゲート（v0.8.0） | `sys1-gate`<br>MCP: `gate_init_bundle`, `gate_evaluate`, `gate_calibrate`, `gate_teach`, `gate_trust_report`, `gate_undo` | バンドル不要の **L0 お試しチェック**（`--criteria`＋`--attach receipt.jpg`）、自然文からの署名済みバンドル生成（`gate_init_bundle`）、実績ラベル＋赤入れ根拠からの Conformal 校正・L2 自動承認昇格（`gate_calibrate`）、Trust Certificate、fail-closed 機密境界、SPRT 自動降格（規程改定後の誤承認 80→28）を一気通貫で提供。 |
| 画像・PDF も含めた探索・仕訳・Pre-RAG（v0.8.0） | CLI (`--include-media auto`) / MCP (`include_media="auto"`): `search_tree`, `sort_documents`, `triage_files`, `curate_for_rag` | マルチモーダル Decider（`gemini-decision-2` 等）なら PNG（長辺 512 px 以上）/PDF をネイティブ処理。視覚仕訳は Paper 5 v1.1 校正閾値（`0.95/0.05`）、視覚 SPRT は葉限定モードへ自動適用。テキスト専用 Decider では `skipped_media` を明示して安全にフォールバック（[docs/30b_paper5_v11_benchmark_report.md](docs/30b_paper5_v11_benchmark_report.md)）。 |

---

## クイックスタート

まずは AI なしの `--provider mock` で、動きを確かめてみてください。必要なのは **Python 3.10 以上**だけです（`numpy` などの追加パッケージは不要です）。

```bash
# PyPI から（パッケージ名: `systemone-pathfinder`）
pip install systemone-pathfinder
cp .env.example .env

# インストールせずに試す場合（uv / pipx）
uvx --from systemone-pathfinder sys1-find health --provider mock
pipx run --spec systemone-pathfinder sys1-find health --provider mock

# 1. 能力診断・4 象限チェック・接続確認
sys1 doctor --provider mock --caller-modalities text,image,pdf
sys1-find health --provider mock

# 2. フォルダの中身を自然文で探索（デシジョン検索）
sys1-find tree --provider mock --root "." --query "Beta-density SPRT"

# 3. タイトルが不揃いなメモ群を本文で並び替え（デシジョンソート）
sys1-sort --dir ./docs --criterion "入門から応用へ" --provider mock

# 4. 未整理フォルダの仕訳プレビュー（既定は Dry-run：まだ 1 ファイルも動かしません）
sys1-triage --inbox ./downloads --target ./workspace --provider mock
# 納得したら --apply で移動、やり直したくなったら一発で元通り
sys1-find undo

# MCP では triage_files(apply=false) の plan_token を確認後に apply_triage_moves へ渡す
# （apply_triage_moves は単回トークン・指紋・TOCTOU 検証付き。triage_files(apply=true) は既定拒否）

# 5. RAG DB を作る前のお掃除（最新版厳選＋旧版・ゴミ除外のマニフェスト出力）
sys1-curate --dir ./docs --recursive --out-manifest ./rag_manifest.json --provider mock
```

> 実際のモデル（`gemini-decision-1` やローカルの `Strands Decider v2`）の接続方法、MCP の登録手順、略語の解説は、[ユーザーマニュアル](docs/USER_MANUAL_ja.md) にまとめてあります。

### 条件付き記憶キュレーションの会話例と正直な制約（v0.9.0）

- **会話例**: ユーザー「溜まった記憶を整理して」→ エージェントは `sys1_capabilities` でローカル閉域かを確認し、`curate_memory(directory=..., dry_run=true)` を実行。**最新版として採用 / 旧版としてアーカイブ / 条件が違うため両方保持 / 安全側で保留（要確認）**の 4 区分件数を提示します。
- **未校正のとき**: 「まだ自動の旧版判定は行いません。消さずに残して確認待ちにしました。確認データがあと X 件必要です（現在 n / 必要 19 件）」と伝え、勝手に `legacy_v080` に切り替えません。
- **校正済みのとき**: 保留（要確認）項目をユーザーに確認してから `dry_run=false` / `--apply` で適用し、`undo_memory` / `sys1-memory undo` を案内します。
- **正直な制約**: 保証は校正データと評価単位が交換可能という仮定の下での周辺（marginal）的な誤アーカイブ率 ≤ α に限られ、条件別・カテゴリ別・分布シフト後の安全や「100% 安全」は保証しません。校正済みでも既定の安全床 `max_archive_risk=0.50`（実効閾値 `min(λ, 0.50)`）により、置換確率 50% 未満の記憶は自動アーカイブせず `hold_review`（`safety_floor_exceeded`）へ倒します。機密の外部送信ゼロには `decider.local_only == true` のローカル判定モデルが必要です。校正ファイルなし・校正サンプルが `n_min(α)` 未満（既定 α=0.05 で 19 件）・指紋不一致・不成立は自動アーカイブを行わず全候補を安全側保留にします。`hold_review` は人間確認の省略を意味しません。詳細は [ユーザーマニュアル](docs/USER_MANUAL_ja.md)、[SKILL.md](.agents/skills/memory-hygiene/SKILL.md)、[仕様書](docs/39_paper7_conditional_memory_spec.md) を参照。

---

## 用語ミニ解説

- **System 1 モデル**: 文章を書き始める前に「Yes か No かの確率」だけを返す高速な AI です。じっくり文章を書く ChatGPT や Gemini などの通常の LLM は **System 2** と呼びます。人間の「直感」と「熟考」の違いに近いです。
- **RAG**: 社内資料を検索データベース（Vector DB）に入れておき、AI が回答するときに参照する仕組みです。図書館の司書さんが関連する本を持ってきてくれるイメージです。ゴミや古い版が混ざると、AI が古い情報で平気で間違える（**旧版汚染**）のが現場の悩みどころでした。
- **Dry-run / Undo**: いきなりファイルを動かさず、まず「こう動かします」という下見だけ見せるのが Dry-run。動かした後でも 1 コマンドで元に戻せるのが Undo です。引っ越しの「見積もり→本番」に似ています。
- **Open-Set 判定**: 決められたフォルダのどれにも当てはまらないファイル（ゴミ・個人メモ・機密など）を見抜いて、無理にどこかへ押し込まず弾く能力です。「どこにも入れない箱」を用意しておくイメージです。

---

## 使い分けの目安

検証実験の結果から、得意・不得意の境界線が見えてきました。

- **すぐ変わるフォルダ・一時的な調べ物** → DB を作らず `sys1-find`（RAG レス直接探索）
- **全社で何度も検索する資料** → RAG DB を作る前に `sys1-curate` で旧版とゴミを掃除してから投入
- **明示的な西暦日付が入っている大量の並べ替え** → 素直に汎用 LLM で日付抽出（Extract-then-Sort）する方が速くて正確
- **日付がなく、本文を読まないと前後が分からないメモ群** → `sys1-sort` の得意分野

---

## ドキュメント・論文・記事

- **ユーザーマニュアル**: [docs/USER_MANUAL_ja.md](docs/USER_MANUAL_ja.md)（セットアップ・MCP・用語解説）
- **読み物記事（公開済み: Zenn / dev.to / Note）**:
  - 第 1 弾（検索編）: [articles/systemone-pathfinder.md](articles/systemone-pathfinder.md)
  - 第 2 弾（ソート・仕訳・RAG お掃除編）: [articles/decision-sort-filing-prerag.md](articles/decision-sort-filing-prerag.md)
  - 第 3 弾（v0.4.0 リリース編）: [articles/v040_release_story.md](articles/v040_release_story.md)
  - 第 4 弾（記憶の睡眠整理編）: [articles/memory-hygiene.md](articles/memory-hygiene.md)
  - 第 5 弾（マルチモーダル承認ゲート編）: [articles/multimodal-decision-gatekeeper.md](articles/multimodal-decision-gatekeeper.md)
  - 第 6 弾（視覚探索・視覚仕訳・視覚 Pre-RAG 編）: [articles/vectorless-visual-search-prerag.md](articles/vectorless-visual-search-prerag.md)
  - 第 7 弾（Computer-Use スクショ記憶＆動画トリアージ編）: [articles/multimodal-sleep-memory-computer-use.md](articles/multimodal-sleep-memory-computer-use.md)
  - 第 8 弾（条件付き記憶整理＆Plan-Bound 単回チケット編、v0.9.0）: [articles/conditional-memory-and-safe-triage.md](articles/conditional-memory-and-safe-triage.md)
  - 英語版: [articles-en/](articles-en/)
- **学術論文（LaTeX・数学的定式化と全実験データ）**:
  - Paper 1（木探索・二分探索・SPRT）: [paper/main.tex](paper/main.tex) | [DOI: 10.5281/zenodo.24972909](https://doi.org/10.5281/zenodo.24972909)
  - Paper 2（デシジョンソート・Open-Set 仕訳・基準特定・Pre-RAG）: [paper/paper2_sort_filing_prerag.tex](paper/paper2_sort_filing_prerag.tex) | [Concept DOI: 10.5281/zenodo.25001970](https://doi.org/10.5281/zenodo.25001970)
  - Paper 3（睡眠型記憶キュレーション）: [paper/paper3_sleep_memory.tex](paper/paper3_sleep_memory.tex) | [Concept DOI: 10.5281/zenodo.25267409](https://doi.org/10.5281/zenodo.25267409)
  - Paper 4（校正済みマルチモーダル承認ゲート）: [paper/paper4_multimodal_gatekeeper.tex](paper/paper4_multimodal_gatekeeper.tex) | [Concept DOI: 10.5281/zenodo.25314795](https://doi.org/10.5281/zenodo.25314795) ([v1.0: 25314796](https://doi.org/10.5281/zenodo.25314796))
  - Paper 5（Vectorless 視覚文書探索・視覚仕訳・マルチモーダル Pre-RAG）: [paper/paper5_visual_search_prerag.tex](paper/paper5_visual_search_prerag.tex) | [Concept DOI: 10.5281/zenodo.25317402](https://doi.org/10.5281/zenodo.25317402) ([v1.1: 25331879](https://doi.org/10.5281/zenodo.25331879))
  - Paper 6（Computer-Use エージェントと動画のマルチモーダル睡眠記憶キュレーション、v0.7.0）: [paper/paper6_multimodal_sleep_memory.tex](paper/paper6_multimodal_sleep_memory.tex) | [PDF](paper/paper6_multimodal_sleep_memory.pdf) | [Concept DOI: 10.5281/zenodo.25331938](https://doi.org/10.5281/zenodo.25331938) ([v1.0: 25331939](https://doi.org/10.5281/zenodo.25331939)) | [ベンチマークレポート](docs/35_paper6_benchmark_report.md)
  - Paper 7（条件付き睡眠記憶キュレーション＆非対称 Conformal Selective Archiving、v0.9.0）: [paper/paper7_conditional_memory.tex](paper/paper7_conditional_memory.tex) | [PDF](paper/paper7_conditional_memory.pdf) | [Concept DOI: 10.5281/zenodo.25409766](https://doi.org/10.5281/zenodo.25409766) ([v1.0: 25409767](https://doi.org/10.5281/zenodo.25409767)) | [Rev.2 盲検ベンチマークレポート](docs/43_paper7_v2_benchmark_report.md) | [仕様書](docs/39_paper7_conditional_memory_spec.md) | [事前登録](docs/40_paper7_eval_prereg.md)（v1 隔離監査ログ: [docs/41](docs/41_paper7_benchmark_report.md) / [docs/42](docs/42_paper7_primary_local_report.md)）
- **一次ベンチマークレポート**: [docs/04_benchmark_report.md](docs/04_benchmark_report.md) | [docs/11_phase5_6_benchmark_report.md](docs/11_phase5_6_benchmark_report.md) | [docs/21_longmemeval_condition_comparison.md](docs/21_longmemeval_condition_comparison.md) | [docs/25_paper4_benchmark_report.md](docs/25_paper4_benchmark_report.md) | [docs/30_paper5_benchmark_report.md](docs/30_paper5_benchmark_report.md) | [docs/30b_paper5_v11_benchmark_report.md](docs/30b_paper5_v11_benchmark_report.md) | [docs/35_paper6_benchmark_report.md](docs/35_paper6_benchmark_report.md) | [docs/43_paper7_v2_benchmark_report.md](docs/43_paper7_v2_benchmark_report.md)
