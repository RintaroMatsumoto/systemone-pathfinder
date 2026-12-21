# System 1 Pathfinder v0.10.1（日本語ガイド）

[English README](README.md) | [論文1 (DOI: 10.5281/zenodo.24972909)](https://doi.org/10.5281/zenodo.24972909) | [論文2 (DOI: 10.5281/zenodo.25001970)](https://doi.org/10.5281/zenodo.25001970) | [論文3 (DOI: 10.5281/zenodo.25267409)](https://doi.org/10.5281/zenodo.25267409) | [論文4 (DOI: 10.5281/zenodo.25314795)](https://doi.org/10.5281/zenodo.25314795) | [論文5 (DOI: 10.5281/zenodo.25317402)](https://doi.org/10.5281/zenodo.25317402) | [論文6 (DOI: 10.5281/zenodo.25331938)](https://doi.org/10.5281/zenodo.25331938) | [論文7 (DOI: 10.5281/zenodo.25409766)](https://doi.org/10.5281/zenodo.25409766) | [論文8 (DOI: 10.5281/zenodo.25439386)](https://doi.org/10.5281/zenodo.25439386) | [マニュアル＆用語解説](docs/USER_MANUAL_ja.md)

**System 1 Pathfinder** は、Vector DB やタグ付けといった下ごしらえなしに、手元の散らかったフォルダを「探す・並べる・仕分ける・RAG 用に整える」ための Python ライブラリ／CLI／MCP サーバーです。

文章を長々と生成する代わりに、「どれくらい当てはまりそうか」という確率だけを返す **System 1 デシジョンモデル**（ローカルの `Strands Decider v2` / `Laya`、クラウドの `Jev` / Google `gemini-decision-1`）を道案内に使っています。外部依存はゼロで、Python 3.10 以上の標準ライブラリだけで動きます。

---

## できること（v0.10.1・統一 CLI `sys1` / 統合 21 ツール MCP `sys1 mcp` / プロトコル強化＋条件付き記憶＋Hybrid Escalation＋校正 / Plan-Bound 単回トークン）

```mermaid
flowchart LR
    A["社内文書・記憶群"] --> B["Stage 0: 空・完全重複を除外"]
    B --> C["Stage 2: 機密・ノイズ判定（ローカル System 1）"]
    C --> D["アンカーガード付き完全連結クラスタリング"]
    D --> E["Stage 3: 関係判定＋安全床付き Conformal ゲート"]
    E --> F["クリーンなマニフェスト（Dry-run＋Undo）"]
```

| やりたいこと | 統一 CLI / MCP ツール | ひとこと要点 |
| :--- | :--- | :--- |
| **初見フォルダ・履歴から探す** | `sys1 find tree` / `bisect`<br>MCP: `search_tree`, `bisect_history` | Vector DB なしで直接探索（PNG/PDF 視覚葉対応）。見つからない探し物は SPRT で 90.8% 高速見切り。 |
| **日付なしメモを本文で並べる** | `sys1 sort`（`--wizard` 付き）<br>MCP: `sort_documents`, `suggest_criterion_questions` | タイトルや更新日時が不揃いでも本文の前後関係で整列。2 択 2〜3 問で方針特定。 |
| **ゴミを混ぜず安全にフォルダ仕訳** | `sys1 triage` / `sys1 undo`<br>MCP: `triage_files`, `apply_triage_moves`, `undo_triage` | Open-Set 誤配置 0%＋既定 Dry-run＋1 発 Undo。MCP は単回 `plan_token`＋TOCTOU 検証で差し替え・再利用を防止（`apply=true` 既定無効）。 |
| **RAG DB 構築前のお掃除** | `sys1 curate`<br>MCP: `curate_for_rag` | 旧版・ゴミ・機密を非破壊で分離。旧版汚染 65%→5%、DB サイズ 71% 削減。 |
| **エージェント長期記憶の条件付き整理** | `sys1 memory curate` / `calibrate` / `undo` / `purge`<br>MCP: `curate_memory`, `memory_calibrate`, `memory_manifest`, `undo_memory`, `purge_memory` | v0.10.0 既定 `conditional_v010` で Stage 2 を純化し topic-disjoint / anchor-disjoint バッチ化。任意の Hybrid Conformal Escalation（既定 `none`、`keep_only` はアーカイブ増ゼロで確認待ち削減、`full_archive_calibrated` は E2E 専用再校正、研究用 `full_archive_alpha_split`）を `EscalationClient` で接続。schema v2 校正、機密クラウド S2 遮断・`strict_privacy` fail-closed、安全床 `0.50`、DAG 完全削除 `purge` 搭載。詳細: [仕様書](docs/46_paper8_hybrid_conformal_spec.md) / [事前登録](docs/47_paper8_eval_prereg.md)。 |
| **添付画像・PDF の承認ゲート** | `sys1 gate evaluate` / `init` / `calibrate` / `teach` / `undo`<br>MCP: `gate_*`（6 ツール） | 自然文だけで L0 お試し → SHA-256 バンドル化 → 実績校正で L2 昇格。Trust Certificate・fail-closed 機密境界付き。 |
| **能力・4 象限・安全状態の一括診断** | `sys1 doctor`<br>MCP: `sys1_capabilities` | テキスト専用／マルチモーダル、ローカル閉域、安全床・単回トークン状態を 1 コマンドで診断。 |

> 既存の個別コマンド（`sys1-find` / `sys1-sort` / `sys1-triage` / `sys1-curate` / `sys1-memory` / `sys1-gate`）も 100% 後方互換でそのまま使えます。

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

# 1. 能力診断・4 象限・安全契約チェック
sys1 doctor --provider mock --caller-modalities text,image,pdf

# 2. フォルダ探索・本文ソート・安全なフォルダ仕訳（既定 Dry-run → --apply → 1 発 undo）
sys1 find tree --provider mock --root "." --query "Beta-density SPRT"
sys1 sort --dir ./docs --criterion "入門から応用へ" --provider mock
sys1 triage --inbox ./downloads --target ./workspace --provider mock
sys1 undo

# 3. RAG 前のお掃除 & 条件付き記憶整理（L0 プレビュー → 確認シート校正 → 適用）
sys1 curate --dir ./docs --recursive --out-manifest ./rag_manifest.json --provider mock
sys1 memory curate --dir ./memory --out-manifest ./mem_manifest.json
sys1 memory calibrate --manifest ./mem_manifest.json --template-out ./review_labels.json
sys1 mcp --profiles all
```

> 実際のモデル（`gemini-decision-1` やローカルの `Strands Decider v2`）の接続方法、MCP の登録手順、略語の解説は、[ユーザーマニュアル](docs/USER_MANUAL_ja.md) にまとめてあります。

### 条件付き記憶キュレーションの会話例と正直な制約（v0.10.0）

- **会話例**: ユーザー「溜まった記憶を整理して」→ エージェントは `sys1_capabilities` でローカル閉域かを確認し、`curate_memory(directory=..., dry_run=true)` を実行。**最新版として採用 / 旧版としてアーカイブ / 条件が違うため両方保持 / 安全側で保留（要確認）**の 4 区分件数を提示します。
- **未校正のとき**: 「まだ自動の旧版判定は行いません。消さずに残して確認待ちにしました。確認データがあと X 件必要です（現在 n / 必要 19 件）」と伝え、勝手に `legacy_v080` に切り替えません。
- **校正済みのとき**: 保留（要確認）項目をユーザーに確認してから `dry_run=false` / `--apply` で適用し、`undo_memory` / `sys1-memory undo` を案内します。
- **正直な制約**: 保証は校正データと評価単位が交換可能という仮定の下での周辺（marginal）的な誤アーカイブ率 ≤ α に限られ、条件別・カテゴリ別・分布シフト後の安全や「100% 安全」は保証しません。校正済みでも既定の安全床 `max_archive_risk=0.50`（実効閾値 `min(λ, 0.50)`）により、置換確率 50% 未満の記憶は自動アーカイブせず `hold_review`（`safety_floor_exceeded`）へ倒します。機密の外部送信ゼロには `decider.local_only == true` のローカル判定モデルが必要です。校正ファイルなし・校正サンプルが `n_min(α)` 未満（既定 α=0.05 で 19 件）・指紋不一致・`calibration_scope` 不一致・不成立は自動アーカイブを行わず全候補を安全側保留にします。`hold_review` は人間確認の省略を意味しません。v0.10.0 では Stage 2 API エラー項目は `stage2_api_error` として常に保留し S2 へ送らず、機密を含むクラスタはクラウド S2 へ送らず保留、`strict_privacy` では非ローカル S2 を全面停止して fail-closed 保留にします。`keep_only` はアーカイブを増やさず確認待ちだけを減らし、旧版の新規回収は行いません。詳細は [ユーザーマニュアル](docs/USER_MANUAL_ja.md)、[SKILL.md](.agents/skills/memory-hygiene/SKILL.md)、[v0.10.0 仕様書](docs/46_paper8_hybrid_conformal_spec.md)、[Paper 8 事前登録](docs/47_paper8_eval_prereg.md)、[旧仕様書](docs/39_paper7_conditional_memory_spec.md) を参照。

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
  - 第 9 弾（Hybrid Conformal Escalation＆目隠し v3 検証編、v0.10.0）: [articles/hybrid-conformal-memory-escalation.md](articles/hybrid-conformal-memory-escalation.md)
  - 英語版: [articles-en/](articles-en/)
- **学術論文（LaTeX・数学的定式化と全実験データ）**:
  - Paper 1（木探索・二分探索・SPRT）: [paper/main.tex](paper/main.tex) | [DOI: 10.5281/zenodo.24972909](https://doi.org/10.5281/zenodo.24972909)
  - Paper 2（デシジョンソート・Open-Set 仕訳・基準特定・Pre-RAG）: [paper/paper2_sort_filing_prerag.tex](paper/paper2_sort_filing_prerag.tex) | [Concept DOI: 10.5281/zenodo.25001970](https://doi.org/10.5281/zenodo.25001970)
  - Paper 3（睡眠型記憶キュレーション）: [paper/paper3_sleep_memory.tex](paper/paper3_sleep_memory.tex) | [Concept DOI: 10.5281/zenodo.25267409](https://doi.org/10.5281/zenodo.25267409)
  - Paper 4（校正済みマルチモーダル承認ゲート）: [paper/paper4_multimodal_gatekeeper.tex](paper/paper4_multimodal_gatekeeper.tex) | [Concept DOI: 10.5281/zenodo.25314795](https://doi.org/10.5281/zenodo.25314795) ([v1.0: 25314796](https://doi.org/10.5281/zenodo.25314796))
  - Paper 5（Vectorless 視覚文書探索・視覚仕訳・マルチモーダル Pre-RAG）: [paper/paper5_visual_search_prerag.tex](paper/paper5_visual_search_prerag.tex) | [Concept DOI: 10.5281/zenodo.25317402](https://doi.org/10.5281/zenodo.25317402) ([v1.1: 25331879](https://doi.org/10.5281/zenodo.25331879))
  - Paper 6（Computer-Use エージェントと動画のマルチモーダル睡眠記憶キュレーション、v0.7.0）: [paper/paper6_multimodal_sleep_memory.tex](paper/paper6_multimodal_sleep_memory.tex) | [PDF](paper/paper6_multimodal_sleep_memory.pdf) | [Concept DOI: 10.5281/zenodo.25331938](https://doi.org/10.5281/zenodo.25331938) ([v1.0: 25331939](https://doi.org/10.5281/zenodo.25331939)) | [ベンチマークレポート](docs/35_paper6_benchmark_report.md)
  - Paper 7（条件付き睡眠記憶キュレーション＆非対称 Conformal Selective Archiving、v0.9.0）: [paper/paper7_conditional_memory.tex](paper/paper7_conditional_memory.tex) | [PDF](paper/paper7_conditional_memory.pdf) | [Concept DOI: 10.5281/zenodo.25409766](https://doi.org/10.5281/zenodo.25409766) ([v1.0: 25409767](https://doi.org/10.5281/zenodo.25409767)) | [Rev.2 盲検ベンチマークレポート](docs/43_paper7_v2_benchmark_report.md) | [仕様書](docs/39_paper7_conditional_memory_spec.md) | [事前登録](docs/40_paper7_eval_prereg.md)（v1 隔離監査ログ: [docs/41](docs/41_paper7_benchmark_report.md) / [docs/42](docs/42_paper7_primary_local_report.md)）
  - Paper 8（Keep-Only vs. Full-Archive Hybrid Conformal Escalation・Stage 2 純化、v0.10.0）: [paper/paper8_hybrid_conformal.tex](paper/paper8_hybrid_conformal.tex) | [PDF](paper/paper8_hybrid_conformal.pdf) | [Concept DOI: 10.5281/zenodo.25439386](https://doi.org/10.5281/zenodo.25439386) ([v1.0: 25439387](https://doi.org/10.5281/zenodo.25439387)) | [盲検 v3 ベンチマークレポート](docs/48_paper8_benchmark_report.md) | [仕様書](docs/46_paper8_hybrid_conformal_spec.md) | [事前登録](docs/47_paper8_eval_prereg.md)
- **一次ベンチマークレポート**: [docs/04_benchmark_report.md](docs/04_benchmark_report.md) | [docs/11_phase5_6_benchmark_report.md](docs/11_phase5_6_benchmark_report.md) | [docs/21_longmemeval_condition_comparison.md](docs/21_longmemeval_condition_comparison.md) | [docs/25_paper4_benchmark_report.md](docs/25_paper4_benchmark_report.md) | [docs/30_paper5_benchmark_report.md](docs/30_paper5_benchmark_report.md) | [docs/30b_paper5_v11_benchmark_report.md](docs/30b_paper5_v11_benchmark_report.md) | [docs/35_paper6_benchmark_report.md](docs/35_paper6_benchmark_report.md) | [docs/43_paper7_v2_benchmark_report.md](docs/43_paper7_v2_benchmark_report.md) | [docs/48_paper8_benchmark_report.md](docs/48_paper8_benchmark_report.md)
