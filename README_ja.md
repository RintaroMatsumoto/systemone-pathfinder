# System 1 Pathfinder（日本語ガイド）

[English README](README.md) | [Zenodo Preprint (DOI: 10.5281/zenodo.24972909)](https://doi.org/10.5281/zenodo.24972909) | [ユーザーマニュアル・用語解説 (日本語)](docs/USER_MANUAL_ja.md) | [User Manual (English)](docs/USER_MANUAL_en.md)

**System 1 Pathfinder（システムワン・パスファインダー）** は、事前のデータベース（Vector DB）や目次インデックスを一切作らずに、手元のフォルダや変更履歴から目的の情報を探し出すための **外部依存ゼロ・Python ライブラリ／CLI（`sys1-find`）／MCP サーバー** です。

文章を生成する代わりに「どれくらい関係がありそうか」という確率だけを素早く返す **ネイティブ System 1 デシジョンモデル**（ローカルの `Strands Decider v2` / `Laya`、クラウドの `Jev` / Google `gemini-decision-1`）を道案内に使います。

---

## 採用している 4 つのアルゴリズム

1. **統一尺度 RAG レス階層木探索（`Pathfinder`）**
   - 確率 $p$ を $-\log(p)$ のコストに変換し、可能性の高いフォルダから優先的に探索します。外れのファイルに当たったら自動で引き返し（バックトラック）、12 件超のフォルダでは 10 問並列 `noul` バッチ＋親単位グローバル正規化で尺度ズレを防ぎます。
2. **Burnashev-Zigangirov 型ベイズ二分探索（`ProbabilisticBinarySearch`）**
   - リリース履歴や作業日報、Git のコミット履歴から変化点を $O(\log N)$ で見つける **自然言語版 `git bisect`** です。同じ箇所を二度評価しないため、決定論的モデルでも偽収束しません。
3. **Beta 密度比 SPRT 早期打ち切り（`SPRTMonitor`）**
   - 存在しない情報を延々と探し続けないための統計的ブレーキです。連続確率に対して尤度比恒等式を厳密に満たす Beta 分布の密度比で判定します。
4. **情報利得最大化・アキネーター型探索（`AkinatorSearcher`）**
   - 複数の仮説候補を最も効率よく絞り込める質問を順番に選びます。

---

## かんたんクイックスタート

```bash
pip install -e .
cp .env.example .env

# 1. 接続確認（まずは AI なしの mock で試せます）
sys1-find health --provider mock --json

# 2. フォルダの中身を自然文で探索
sys1-find tree --provider mock --root "." --query "Beta-density SPRT" --json

# 3. Git のコミット履歴から変化点を特定（自然言語版 git bisect）
sys1-find bisect --provider mock --git-log --repo "." --query "Beta SPRT" --json
```

詳しい使い方・3 プロバイダ（`systemone` / `gemini` / `mock`）の切り替え・MCP 設定・**わかりやすい用語解説（英語の略語の読み方つき）** は、**[ユーザーマニュアル (docs/USER_MANUAL_ja.md)](docs/USER_MANUAL_ja.md)** をご覧ください。

---

## ドキュメント一覧

- [docs/USER_MANUAL_ja.md](docs/USER_MANUAL_ja.md) : **ユーザーマニュアル＆用語解説（日本語・やさしい解説）**
- [docs/USER_MANUAL_en.md](docs/USER_MANUAL_en.md) : User Manual (English)
- [docs/01_research_plan.md](docs/01_research_plan.md) : 研究計画・ロードマップ
- [docs/02_market_and_gap_survey.md](docs/02_market_and_gap_survey.md) : 先行事例・空白地帯の網羅調査
- [docs/03_algorithm_catalog.md](docs/03_algorithm_catalog.md) : 応用アルゴリズム設計書
- [docs/04_benchmark_report.md](docs/04_benchmark_report.md) : 完全再検証ベンチマーク結果（Exp 0〜6：語彙・Dense/Hybrid RAG vs 汎用LLM vs System 1＋匿名化アブレーション）
- [docs/05_publication_drafts.md](docs/05_publication_drafts.md) : Reddit / Zenn 発信ドラフト
- [docs/06_formal_verification_plan.md](docs/06_formal_verification_plan.md) : 数理命題（命題 1〜4）と検証計画
- [docs/07_publishing_playbook.md](docs/07_publishing_playbook.md) : GitHub / Zenodo / Zenn / Reddit 公開手順書
- [paper/main.tex](paper/main.tex) : 技術論文（LaTeX / Zenodo & arXiv 用）
