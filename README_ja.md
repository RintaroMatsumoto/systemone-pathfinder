# System 1 Pathfinder v0.4.0（日本語ガイド）

[English README](README.md) | [論文1 (Zenodo DOI: 10.5281/zenodo.24972909)](https://doi.org/10.5281/zenodo.24972909) | [論文2 (Zenodo DOI: 10.5281/zenodo.25001970)](https://doi.org/10.5281/zenodo.25001970) | [やさしいマニュアル＆用語解説](docs/USER_MANUAL_ja.md)

**System 1 Pathfinder（システムワン・パスファインダー）** は、事前のデータベース（Vector DB）やタグ付けといった **「面倒な下ごしらえ」を一切せずに**、手元の散らかったフォルダを **探す・並べる・仕分ける・RAG DB 用にお掃除する** ための、**外部依存ゼロ・Python ライブラリ／CLI／MCP サーバー** です。

文章を長々と書く代わりに「どれくらい当てはまりそうか」という確率だけをパッと返す **System 1 デシジョンモデル**（ローカルの `Strands Decider v2` / `Laya`、クラウドの `Jev` / Google `gemini-decision-1`）を道案内に使います。

---

## v0.4.0 でできる 4 つのこと（ぜんぶ下ごしらえゼロ！）

```mermaid
flowchart LR
    A["社内文書群"] --> B["Stage 0: 空・完全重複を除外"]
    B --> C["Stage 2: 機密・ノイズ判定（ローカル System 1）"]
    C --> D["教師なし改訂クラスタリング"]
    D --> E["Stage 3: 最新版判定（HodgeRank + SPRT）"]
    E --> F["クリーンな RAG マニフェスト"]
    E -. "必要なときだけ" .-> G["上位モデル（任意）"]
```

| やりたいこと | 使うコマンド / MCP ツール | うれしいポイント |
| :--- | :--- | :--- |
| 🔍 **初見フォルダ・履歴から探す** | `sys1-find tree` / `bisect`<br>MCP: `search_tree`, `bisect_history` | Vector DB を作らずそのまま探索。ない探し物は統計ブレーキ（SPRT）で 90.8% 早く見切る。 |
| 📋 **日付なしのメモを本文で並べる** | `sys1-sort`（`--wizard` 付き）<br>MCP: `sort_documents`, `suggest_criterion_questions` | タイトルや更新日時がデタラメでも本文の前後関係で整列。**2 択に 2〜3 回答えるだけ**で方針も自動特定！ |
| 📁 **ゴミを混ぜずにフォルダ仕訳** | `sys1-triage` / `sys1-find undo`<br>MCP: `triage_files`, `apply_triage_moves`, `undo_triage` | 個人メモや機密文書は既存フォルダへ絶対に押し込まない（誤配置 **0%**）。**最初は動かさないプレビュー表示＋ワンコマンド復元**で安心！ |
| 🧹 **RAG DB 構築前のお掃除** | `sys1-curate`<br>MCP: `curate_for_rag` | `企画書_最終.docx` / `企画書_最終_修正.docx` だらけの社内資料から**真の最新版**だけを厳選し、旧版汚染を 65%→5% へ激減・DB サイズを **71% 削減**（元ファイルは削除しません）。 |

---

## かんたんクイックスタート（まずは AI なしの `--provider mock` で体験）

必要なのは **Python 3.10 以上** だけ（`numpy` などの追加パッケージは一切不要です）。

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

# 4. 未整理フォルダの仕訳プレビュー（デフォルト Dry-run：まだ 1 ファイルも動かしません！）
sys1-triage --inbox ./downloads --target ./workspace --provider mock
# 気に入ったら --apply で安全移動、やり直したくなったら ↓ 一発で元通り！
sys1-find undo

# 5. RAG DB を作る前のお掃除（最新版厳選＋旧版・ゴミ除外マニフェスト出力）
sys1-curate --dir ./docs --recursive --out-manifest ./rag_manifest.json --provider mock
```

> 実際の AI（`gemini-decision-1` やローカル `Strands Decider v2`）のつなぎ方、MCP の登録手順、そして **英語の略語や専門用語のやさしい解説** は **[やさしいユーザーマニュアル (docs/USER_MANUAL_ja.md)](docs/USER_MANUAL_ja.md)** をご覧ください。

---

## ちょっとだけ用語解説（初めて読む方へ）

* **System 1（システムワン）モデル**: 文章を書き始める前に「Yes か No かの確率」だけを直感的に返してくれる高速 AI です（じっくり文章を書く ChatGPT や Gemini などの通常 LLM は **System 2** と呼びます）。
* **RAG（ラグ）**: 社内資料を専用の検索データベース（Vector DB）に入れておき、AI が回答するときに参照する仕組みのこと。ゴミや古い版が混ざると AI が古い情報で嘘をつく（**Stale-Document Poisoning：旧版汚染**）のが現場の悩みです。
* **Dry-run（ドライラン）＆ Undo（アンドゥ）**: いきなりファイルを動かさず、まず「こう動かしますよ」という下見だけ見せてくれる安全な仕組みが Dry-run。動かした後でも 1 コマンドで元の場所へ戻せるのが Undo です。
* **Open-Set（オープンセット）判定**: 「用意されたフォルダの**どれにも当てはまらないファイル（ゴミ・個人メモ・機密など）**」を見抜いて、無理やりどこかに押し込まず安全に弾く能力のことです。

---

## いつ RAG を使って、いつこれを使えばいい？（使い分けの目安）

検証実験の結果、得意・不得意の境界線もはっきり見えました：

* **すぐ変わるフォルダ・スポット調査** → DB を作らず **`sys1-find`**（RAG レス直接探索）
* **全社で何度も検索する資料** → RAG DB を作る前に **`sys1-curate`** で旧版とゴミを掃除してから投入
* **明示的な西暦日付が入っているだけの大量ソート** → 素直に汎用 LLM で日付抽出（Extract-then-Sort）の方が高速＆正確
* **日付がなくて本文を読まないと前後が分からないメモ群** → **`sys1-sort`** の独壇場

---

## 公開ドキュメント・論文・読み物記事

* **初心者向けガイド**: [docs/USER_MANUAL_ja.md](docs/USER_MANUAL_ja.md)（セットアップ・MCP・やさしい用語解説）
* **読み物記事（公開済み: Zenn / dev.to / Note）**:
  * 第 1 弾（検索編）: [articles/systemone-pathfinder.md](articles/systemone-pathfinder.md)
  * 第 2 弾（ソート・仕訳・RAG お掃除編）: [articles/decision-sort-filing-prerag.md](articles/decision-sort-filing-prerag.md)
  * 第 3 弾（v0.4.0 リリース編）: [articles/v040_release_story.md](articles/v040_release_story.md)
  * 英語版: [articles-en/](articles-en/)
* **学術論文（LaTeX・数学的定式化と全実験データ）**:
  * Paper 1（木探索・二分探索・SPRT）: [paper/main.tex](paper/main.tex)
  * Paper 2（デシジョンソート・Open-Set 仕訳・基準特定・Pre-RAG）: [paper/paper2_sort_filing_prerag.tex](paper/paper2_sort_filing_prerag.tex)
* **一次ベンチマークレポート**: [docs/04_benchmark_report.md](docs/04_benchmark_report.md) | [docs/11_phase5_6_benchmark_report.md](docs/11_phase5_6_benchmark_report.md)
