# System 1 Pathfinder v0.4.0（日本語ガイド）

[English README](README.md) | [論文1 (Zenodo DOI: 10.5281/zenodo.24972909)](https://doi.org/10.5281/zenodo.24972909) | [論文2 (Zenodo DOI: 10.5281/zenodo.25001970)](https://doi.org/10.5281/zenodo.25001970) | [やさしいマニュアル＆用語解説](docs/USER_MANUAL_ja.md)

こんにちは。System 1 Pathfinder の日本語ガイドへようこそ。

このツールは、ひとことで言うと「**下ごしらえなしで、散らかったフォルダを何とかする道具箱**」です。専用のデータベースを作ったり、ファイルにタグを付けたり、そういう面倒な準備を一切せずに、こんなことができます。

- フォルダの中から目的のファイルを探す
- タイトルがデタラメなメモを、本文の中身で並べ替える
- ゴミや機密を混ぜずに、フォルダへ仕分ける
- RAG データベースに入れる前にお掃除する

しかも Python の標準ライブラリだけで動きます。追加インストールはゼロです。コマンドラインからも、MCP サーバーとして AI エージェントからも使えます。

これは、文章を長々と書く代わりに「どれくらい当てはまりそうか」という確率だけをパッと返す AI、**System 1 デシジョンモデル**（ローカルの `Strands Decider v2` / `Laya`、クラウドの `Jev` / Google `gemini-decision-1`）を道案内に使っています。

---

## v0.4.0 でできる 4 つのこと

```mermaid
flowchart LR
    A["社内文書群"] --> B["Stage 0: 空・完全重複を除外"]
    B --> C["Stage 2: 機密・ノイズ判定（ローカル System 1）"]
    C --> D["教師なし改訂クラスタリング"]
    D --> E["Stage 3: 最新版判定（HodgeRank + SPRT）"]
    E --> F["クリーンな RAG マニフェスト"]
    E -. "必要なときだけ" .-> G["上位モデル（任意）"]
```

| やりたいこと | コマンド / MCP ツール | うれしいポイント |
| :--- | :--- | :--- |
| 🔍 初見のフォルダや履歴から探す | `sys1-find tree` / `bisect`<br>MCP: `search_tree`, `bisect_history` | Vector DB を作らずにそのまま探索。見つからない探し物は統計ブレーキ（SPRT）で 90.8% 早く見切れる。 |
| 📋 日付なしメモを本文で並べる | `sys1-sort`（`--wizard` 付き）<br>MCP: `sort_documents`, `suggest_criterion_questions` | タイトルも更新日時もデタラメでも、本文の前後関係で整列。2 択に 2〜3 回答えるだけで方針も自動特定。 |
| 📁 ゴミを混ぜずにフォルダ仕訳 | `sys1-triage` / `sys1-find undo`<br>MCP: `triage_files`, `apply_triage_moves`, `undo_triage` | 個人メモや機密文書は既存フォルダへ押し込まない（誤配置 0%）。最初は動かさないプレビュー＋ワンコマンド復元。 |
| 🧹 RAG DB 構築前のお掃除 | `sys1-curate`<br>MCP: `curate_for_rag` | `企画書_最終.docx` と `企画書_最終_修正.docx` だらけの資料から真の最新版だけを厳選。旧版汚染は 65%→5%、DB サイズは 71% 削減（元ファイルは消しません）。 |

---

## かんたんクイックスタート

まずは AI なしの `--provider mock` で、動きを眺めてみるのがおすすめです。必要なのは **Python 3.10 以上** だけ（`numpy` などの追加パッケージは不要です）。

```bash
# PyPI から（パッケージ名: `systemone-pathfinder`）
pip install systemone-pathfinder
cp .env.example .env

# インストールせずに試す場合（uv / pipx）
uvx --from systemone-pathfinder sys1-find health --provider mock
pipx run --spec systemone-pathfinder sys1-find health --provider mock

# 1. 接続チェック
sys1-find health --provider mock

# 2. フォルダの中身を自然文で探索（デシジョン検索）
sys1-find tree --provider mock --root "." --query "Beta-density SPRT"

# 3. タイトルがバラバラなメモ群を本文で並び替え（デシジョンソート）
sys1-sort --dir ./docs --criterion "入門から応用へ" --provider mock

# 4. 未整理フォルダの仕訳プレビュー（デフォルトは Dry-run：まだ 1 ファイルも動かしません）
sys1-triage --inbox ./downloads --target ./workspace --provider mock
# 気に入ったら --apply で安全に移動、やり直したくなったら一発で元通り
sys1-find undo

# 5. RAG DB を作る前のお掃除（最新版厳選＋旧版・ゴミ除外のマニフェスト出力）
sys1-curate --dir ./docs --recursive --out-manifest ./rag_manifest.json --provider mock
```

> 実際の AI（`gemini-decision-1` やローカルの `Strands Decider v2`）のつなぎ方、MCP の登録手順、英語の略語のやさしい解説は、**[やさしいユーザーマニュアル](docs/USER_MANUAL_ja.md)** にまとめてあります。

---

## ちょっとだけ用語解説（初めての方へ）

- **System 1（システムワン）モデル**: 文章を書き始める前に「Yes か No かの確率」だけを直感的に返す高速な AI です。じっくり文章を書く ChatGPT や Gemini などの通常の LLM は **System 2** と呼びます。人間の「直感」と「熟考」にたとえると分かりやすいです。
- **RAG（ラグ）**: 社内資料を専用の検索データベース（Vector DB）に入れておき、AI が回答するときに参照する仕組み。図書館にたとえるなら、司書さんが本棚から関連する本を持ってきてくれるイメージです。ゴミや古い版が混ざると、AI が古い情報で平気で嘘をつく（**Stale-Document Poisoning：旧版汚染**）のが現場の悩みどころ。
- **Dry-run（ドライラン）＆ Undo（アンドゥ）**: いきなりファイルを動かさず、まず「こう動かしますよ」という下見だけ見せてくれるのが Dry-run。動かした後でも 1 コマンドで元の場所に戻せるのが Undo です。引っ越しで「見積もり→本番」を分けるのと一緒ですね。
- **Open-Set（オープンセット）判定**: 決められたフォルダのどれにも当てはまらないファイル（ゴミ・個人メモ・機密など）を見抜いて、無理やりどこかに押し込まずに弾ける能力のこと。「どこにも入れない箱」を用意しておくイメージです。

---

## いつ RAG を使って、いつこれを使えばいい？

検証実験の結果、得意・不得意の境界線もはっきり見えてきました。

- すぐ変わるフォルダや、一時的な調べ物 → DB を作らず **`sys1-find`**（RAG レス直接探索）
- 全社で何度も検索する資料 → RAG DB を作る前に **`sys1-curate`** で旧版とゴミを掃除してから投入
- 明示的な西暦日付が入っている大量の並べ替え → 素直に汎用 LLM で日付抽出（Extract-then-Sort）する方が速くて正確
- 日付がなく、本文を読まないと前後が分からないメモ群 → **`sys1-sort`** の独壇場

---

## 公開ドキュメント・論文・読み物記事

- **初心者向けガイド**: [docs/USER_MANUAL_ja.md](docs/USER_MANUAL_ja.md)（セットアップ・MCP・やさしい用語解説）
- **読み物記事（公開済み: Zenn / dev.to / Note）**:
  - 第 1 弾（検索編）: [articles/systemone-pathfinder.md](articles/systemone-pathfinder.md)
  - 第 2 弾（ソート・仕訳・RAG お掃除編）: [articles/decision-sort-filing-prerag.md](articles/decision-sort-filing-prerag.md)
  - 第 3 弾（v0.4.0 リリース編）: [articles/v040_release_story.md](articles/v040_release_story.md)
  - 英語版: [articles-en/](articles-en/)
- **学術論文（LaTeX・数学的定式化と全実験データ）**:
  - Paper 1（木探索・二分探索・SPRT）: [paper/main.tex](paper/main.tex)
  - Paper 2（デシジョンソート・Open-Set 仕訳・基準特定・Pre-RAG）: [paper/paper2_sort_filing_prerag.tex](paper/paper2_sort_filing_prerag.tex)
- **一次ベンチマークレポート**: [docs/04_benchmark_report.md](docs/04_benchmark_report.md) | [docs/11_phase5_6_benchmark_report.md](docs/11_phase5_6_benchmark_report.md)
