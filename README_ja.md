# System 1 Pathfinder v0.8.0（日本語ガイド）

[English README](README.md) | [論文1 (DOI: 10.5281/zenodo.24972909)](https://doi.org/10.5281/zenodo.24972909) | [論文2 (DOI: 10.5281/zenodo.25001970)](https://doi.org/10.5281/zenodo.25001970) | [論文3 (DOI: 10.5281/zenodo.25267409)](https://doi.org/10.5281/zenodo.25267409) | [論文4 (DOI: 10.5281/zenodo.25314795)](https://doi.org/10.5281/zenodo.25314795) | [論文5 (DOI: 10.5281/zenodo.25317402)](https://doi.org/10.5281/zenodo.25317402) | [論文6 (DOI: 10.5281/zenodo.25331938)](https://doi.org/10.5281/zenodo.25331938) | [マニュアル＆用語解説](docs/USER_MANUAL_ja.md)

**System 1 Pathfinder** は、Vector DB やタグ付けといった下ごしらえなしに、手元の散らかったフォルダを「探す・並べる・仕分ける・RAG 用に整える」ための Python ライブラリ／CLI／MCP サーバーです。

文章を長々と生成する代わりに、「どれくらい当てはまりそうか」という確率だけを返す **System 1 デシジョンモデル**（ローカルの `Strands Decider v2` / `Laya`、クラウドの `Jev` / Google `gemini-decision-1`）を道案内に使っています。外部依存はゼロで、Python 3.10 以上の標準ライブラリだけで動きます。

---

## できること（v0.8.0・統合 20 ツール MCP `sys1 mcp` / Gatekeeper 自然文オンボーディング・校正昇格 / 全書込み Dry-run＋Undo 統一）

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
| ゴミを混ぜずにフォルダ仕訳 | `sys1-triage` / `sys1-find undo`<br>MCP: `triage_files`, `apply_triage_moves`, `undo_triage` | 個人メモや機密文書は既存フォルダへ押し込まない（誤配置 0%）。最初は動かさないプレビュー＋ワンコマンド復元。 |
| RAG DB 構築前のお掃除 | `sys1-curate`<br>MCP: `curate_for_rag` | `企画書_最終.docx` と `企画書_最終_修正.docx` だらけの資料から真の最新版だけを厳選。旧版汚染は 65%→5%、DB サイズは 71% 削減（元ファイルは削除しません）。 |
| エージェント記憶の睡眠整理（v0.8.0） | `sys1-memory`<br>MCP: `curate_memory`, `memory_manifest`, `undo_memory`, `purge_memory` | 長期運用で溜まった記憶の重複・ノイズ・機密をローカル除外し、最新版を非破壊マニフェスト＋Undo で整理。`store_dir` / `--store` 指定時も既定 Dry-run プレビューに統一し、マルチモーダル記憶（`include_media="auto"\|"true"\|"false"`）や `derived_from` DAG 完全削除 `purge_memory` を安全に運用可能。 |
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

# 5. RAG DB を作る前のお掃除（最新版厳選＋旧版・ゴミ除外のマニフェスト出力）
sys1-curate --dir ./docs --recursive --out-manifest ./rag_manifest.json --provider mock
```

> 実際のモデル（`gemini-decision-1` やローカルの `Strands Decider v2`）の接続方法、MCP の登録手順、略語の解説は、[ユーザーマニュアル](docs/USER_MANUAL_ja.md) にまとめてあります。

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
  - 英語版: [articles-en/](articles-en/)
- **学術論文（LaTeX・数学的定式化と全実験データ）**:
  - Paper 1（木探索・二分探索・SPRT）: [paper/main.tex](paper/main.tex) | [DOI: 10.5281/zenodo.24972909](https://doi.org/10.5281/zenodo.24972909)
  - Paper 2（デシジョンソート・Open-Set 仕訳・基準特定・Pre-RAG）: [paper/paper2_sort_filing_prerag.tex](paper/paper2_sort_filing_prerag.tex) | [Concept DOI: 10.5281/zenodo.25001970](https://doi.org/10.5281/zenodo.25001970)
  - Paper 3（睡眠型記憶キュレーション）: [paper/paper3_sleep_memory.tex](paper/paper3_sleep_memory.tex) | [Concept DOI: 10.5281/zenodo.25267409](https://doi.org/10.5281/zenodo.25267409)
  - Paper 4（校正済みマルチモーダル承認ゲート）: [paper/paper4_multimodal_gatekeeper.tex](paper/paper4_multimodal_gatekeeper.tex) | [Concept DOI: 10.5281/zenodo.25314795](https://doi.org/10.5281/zenodo.25314795) ([v1.0: 25314796](https://doi.org/10.5281/zenodo.25314796))
  - Paper 5（Vectorless 視覚文書探索・視覚仕訳・マルチモーダル Pre-RAG）: [paper/paper5_visual_search_prerag.tex](paper/paper5_visual_search_prerag.tex) | [Concept DOI: 10.5281/zenodo.25317402](https://doi.org/10.5281/zenodo.25317402) ([v1.1: 25331879](https://doi.org/10.5281/zenodo.25331879))
  - Paper 6（Computer-Use エージェントと動画のマルチモーダル睡眠記憶キュレーション、v0.7.0）: [paper/paper6_multimodal_sleep_memory.tex](paper/paper6_multimodal_sleep_memory.tex) | [PDF](paper/paper6_multimodal_sleep_memory.pdf) | [Concept DOI: 10.5281/zenodo.25331938](https://doi.org/10.5281/zenodo.25331938) ([v1.0: 25331939](https://doi.org/10.5281/zenodo.25331939)) | [ベンチマークレポート](docs/35_paper6_benchmark_report.md)
- **一次ベンチマークレポート**: [docs/04_benchmark_report.md](docs/04_benchmark_report.md) | [docs/11_phase5_6_benchmark_report.md](docs/11_phase5_6_benchmark_report.md) | [docs/21_longmemeval_condition_comparison.md](docs/21_longmemeval_condition_comparison.md) | [docs/25_paper4_benchmark_report.md](docs/25_paper4_benchmark_report.md) | [docs/30_paper5_benchmark_report.md](docs/30_paper5_benchmark_report.md) | [docs/30b_paper5_v11_benchmark_report.md](docs/30b_paper5_v11_benchmark_report.md) | [docs/35_paper6_benchmark_report.md](docs/35_paper6_benchmark_report.md)
