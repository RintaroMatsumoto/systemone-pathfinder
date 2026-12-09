# 次期研究テーマ計画書：デシジョンソート ＆ デシジョン仕訳（Rev.2）

作成日: 2026-12-09（Rev.2：査読耐性強化・Akinator 統合・2層分離改訂版）  
対象プロジェクト: デシジョンモデル応用研究  
関連ドキュメント:  
- 前作計画・調査: [01_research_plan.md](01_research_plan.md) | [02_market_and_gap_survey.md](02_market_and_gap_survey.md) | [03_algorithm_catalog.md](03_algorithm_catalog.md)  
- 前作数理・実証: [04_benchmark_report.md](04_benchmark_report.md) | [06_formal_verification_plan.md](06_formal_verification_plan.md)  
- **次期詳細検証・実装ガイド（検証担当向け）**: [10_verification_and_implementation_guide.md](10_verification_and_implementation_guide.md)

---

## 1. ビジョンと核心仮説：「データ」も「ルール」も下ごしらえゼロへ

前作（`System 1 Pathfinder`）は、Vector DB や事前インデックスを作らずに較正済み System 1 デシジョンモデルの確率 $p \in [0, 1]$ で階層木や時系列履歴を探索する **「デシジョン検索」** を確立した（命題 1〜4・Exp 0〜6）。

次期フェーズでは、このパラダイムを **「デシジョンソート（Decision Sort）」** と **「デシジョン仕訳（Decision Filing / Triage）」** へ拡張する。ここで検索との決定的な違いは、**「同じデータ群であっても、ユーザーのニーズ次第で正解の並び順・フォルダ構成が複数存在する（基準の多義性・暗黙性）」** 点にある。

### 核心となる仮説
1. **データ側の下ごしらえゼロ**: タイトルが曖昧・未整形、更新日時（`mtime`）が信頼不能、あるいは本文を読まなければ順序や帰属が決まらない非構造化ファイル群に対し、事前のキー抽出・タグ付け・Vector DB 構築なしで直接ソート・階層仕訳ができる。
2. **ルール（基準）側の下ごしらえゼロ**: 検索と異なり多義的なユーザーニーズ（何を基準にどう並べ・分けたいか）を、事前に長文プロンプトや分類ルールとして書かせるのではなく、既存の **`AkinatorSearcher`（情報利得最大化）** を用いて「実ファイルの具体例ペアを 2〜3 回選ぶだけ」で特定・アンカー化できる。
3. **破綻境界の数理的明示**: すべてを万能と主張せず、System 1 単体で成立する領域と破綻する境界（HodgeRank の非推移性 Curl 閾値、Extract-then-Sort $O(N)$ との勝敗境界、Folder View 不透明率 $\rho$、Open-Set 棄却境界、対 Embedding 損益分岐点 $N^*$）を厳密に定式化・実証する。

---

## 2. アーキテクチャ基本原則：論文検証層と UI/UX 層の完全分離

研究の数学的厳密性と、実用ツールの使いやすさを混在させると双方の品質が崩れる。疎結合設計に基づき、全体を明確な **2 層アーキテクチャ** に分離する。

```mermaid
flowchart TB
    subgraph L2["Layer 2: 実用プロダクト・UI/UX 層 (CLI / MCP / GUI)"]
        UI1["2択具体例ウィザード (基準入力)"]
        UI2["Dry-run 差分プレビュー & 迷いハイライト"]
        UI3["1クリック修正フィードバック & Undo ログ"]
    end

    subgraph CONTRACT["疎結合インターフェース契約 (JSON / Dataclass)"]
        IF["ElicitationPrompt / SortPlan / FilingPlan / ClarificationRequest"]
    end

    subgraph L1["Layer 1: 論文・数理検証層 (Core Algorithm & Oracle Benchmark)"]
        C1["CriterionElicitor (Akinator拡張)"]
        C2["DecisionSorter (Multi-Pivot + HodgeRank)"]
        C3["DecisionFiler (FolderView + 二層Open-Set仕訳)"]
        OR["仮想オラクル oracle_fn (人間非依存・固定シード再現)"]
    end

    L2 <--> CONTRACT
    CONTRACT <--> L1
    OR -.->|"論文実験時のみ接続"| C1
    OR -.->|"Active Tie-Break 検証"| C2
```

| 層 | 目的 | 人間（ユーザー）の扱い | 出力・評価対象 |
| :--- | :--- | :--- | :--- |
| **Layer 1: 論文・数理検証層** | 数学的有効性と破綻境界の客観的証明（再現性 100%） | 潜在的な真の基準 $c^*$ を持つ **仮想オラクル `oracle_fn`** として抽象化（被験者実験を分離） | 合成検証（固定シード）＋実データ検証、Kendall's $\tau$、CurlRatio、OOD Recall、McNemar/Wilcoxon 検定 |
| **Layer 2: 実用・UI/UX 層** | 技術知識なしでも安全・直感的に使える体験の提供 | 実ユーザーとの対話（数式・Curl・LLR 等の内部値は一切非表示） | 2 択カード選択、Dry-run 移動/整列差分、低確信アイテムのハイライト、トランザクション Undo |

---

## 3. 先行研究の整理と空白地帯（Rev.2）

### 3.1 デシジョンソート（Semantic Sorting）

| 先行研究 / 手法 | 方式 | 限界・前提 | 本研究の空白地帯（独自貢献） |
| :--- | :--- | :--- | :--- |
| **PRP** (Qin et al.) | 汎用 LLM ペア比較＋Heapsort 等 | 生成ベースで高遅延・高コスト・離散勝敗 | **出力トークン 0・連続確率 $p_{ij}$** を直接利用 |
| **LOTUS** ([arXiv:2407.11418](https://arxiv.org/abs/2407.11418)) / **Palimpzest** | 宣言的 `sem_sort` / `sem_topk`＋Embedding プロキシ | 事前プロキシ依存・基準は静的に固定 | 事前プロキシ不要＋**Multi-Pivot 並列化**（深さ $\log_{K+1} N$） |
| **Transitive Batched Sort** ([arXiv:2611.32073](https://arxiv.org/abs/2611.32073)) / **LLM Sorting Survey** (Ryoma Sato, 2026) | 離散勝敗の DAG＋到達可能性インデックスで非推移性対策 | 離散出力前提・基準は事前固定（Static Specification） | **連続 HodgeRank による非推移性（CurlRatio）の定量検出**＋**相対順序必須タスクでの対 Extract-then-Sort 境界証明**＋**Akinator 基準特定** |

### 3.2 デシジョン仕訳（Zero-shot File / Folder Organization）

| 先行研究 / OSS | 方式 | 限界・前提 | 本研究の空白地帯（独自貢献） |
| :--- | :--- | :--- | :--- |
| **`llama-fs`** / **`Local-File-Organizer`** / **`run-llama/file-organizer`** | 全ファイルを LLM で要約生成＋フォルダ JSON 一括生成 | 全件テキスト生成が重く、既存の深い体系の維持・未知棄却が弱い | 要約生成なしの **オンデマンド `FolderView B` 階層ルーティング** |
| **System 1 単発 `choice` 分類**（既存技術記事等） | 浅い固定フォルダ数個への `choice` 振り分け | 深い階層・不透明フォルダ名・未知カテゴリ（Open-Set）に非対応 | **相対ルーティング × 絶対 `noul`＋Beta SPRT の二層 Open-Set 仕訳**＋**対 Embedding セントロイド分類の損益分岐点 $N^*$** |

### 3.3 RAG DB 構築・データキュレーション（Pre-RAG Curation）の先行研究

| 先行研究 / ツール | 方式・知見 | 限界・前提 | 本研究の空白地帯（独自貢献） |
| :--- | :--- | :--- | :--- |
| **Stale-Document Poisoning** (2026) / **VersionRAG** (2025) | 旧版混入で RAG 回答の **30%〜75%** が誤りへ反転、標準 RAG 精度は 58〜64% へ低下。バージョン系列グラフ＋メタデータフィルタを提案 | **明示的なバージョン番号・有効期限・CMS 履歴（Data Contract）が付与済みである前提** | **メタデータ・`mtime` 崩壊済みの生社内ファイル群**に対し、本文ベースのデシジョンソートで「真の最新版」を自動推定（Zero-Manifest） |
| **RAMDocs / MADAM-RAG** (Wang et al., 2025, [arXiv:2504.13079](https://arxiv.org/abs/2504.13079)) / **`rag-jev`** | 矛盾・ノイズに対し **検索後（Post-Retrieval）** に複数 LLM 討論や System 1 リランクを実行 | DB 自体は汚染されたまま毎回推論コストを消費 | **Pre-Retrieval（構築時 Ingestion）へのシフトレフト**。DB 登録前にゴミ・機密・旧版を断つ |
| **LlamaIndex (`MetadataExtractor`)** / **Unstructured** / **RAGFlow** | Ingestion 時に生成 LLM で要約・タグ抽出。バイト重複排除（SHA-256 / MinHash）は約 24% 削減止まり | 生成 LLM による大量 Ingestion はトークン課金・遅延が爆発。表層重複では意味的旧版を排除不能 | **決定論ファースト × 親文書単位の System 1 並列判定（出力トークン 0）＋小クラスタ局所ソート** |

---

## 3.5 統合キラー応用：Zero-Manifest Pre-RAG Curation と $Q^*$ 統一戦略

前作（[04_benchmark_report.md](docs/04_benchmark_report.md)）で導出した対 Dense RAG 損益分岐クエリ数 $Q^* = 1,077$ と本フェーズを統合すると、**「RAG-less vs RAG」の二項対立を超えた一貫ライフサイクル戦略**が完成する。

- **動的・低頻度コーパス（検索頻度 $Q < Q^*$）**: Vector DB を作らず **`System 1 Pathfinder`（RAG-less 直接探索）** で解く。
- **全社共有・高頻度コーパス（検索頻度 $Q > Q^*$）**: RAG DB を構築する価値がある。その構築フェーズ（Pre-RAG ETL）に手元の 3 技術を「決定論ファースト」で組み込み、**汚染ゼロ・高純度な RAG DB** を低コスト構築する。

| パイプライン段 | 担当手法 | 役割（RAG 汚染防止・効率化） |
| :--- | :--- | :--- |
| **Stage 0（0ms 決定論）** | 拡張子・サイズ・SHA-256 完全一致除外 | 明白なゴミとバイト完全重複をコスト 0 で事前除去 |
| **Stage 1（デシジョン探索）** | `Pathfinder` ＋ `SPRTMonitor` | 重い PDF/OCR パースや Embedding 実行**前**に、価値あるディレクトリ枝だけを選別クロール（ゴミ枝を枝刈り） |
| **Stage 2（デシジョン仕訳）** | 親文書単位の並列 `noul`/`choice` ＋ Open-Set 棄却 | チャンク単位ではなく**親文書単位**で価値判定・機密除外・メタデータ（部署/種別/対象）を出力トークン 0 で一括付与し子チャンクへ継承 |
| **Stage 3（デシジョンソート）** | MinHash 等による小クラスタ（2〜10 件）＋ HodgeRank | `企画書_最終.docx` / `企画書_最終_修正.docx` 等の改訂クラスタ内で本文ベースに **真の最新版（Canonical Version）** を特定。旧版は物理削除せず監査用に `is_active=False` / `superseded_by` タグで検索除外 |

---

## 4. 前作実測データ（Exp 0〜6）から導いた 5 つの必須改善方針

Rev.1 案に対する批判的検証の結果、前作（[04_benchmark_report.md](docs/04_benchmark_report.md)）の一次データが示す限界を回避するため、以下の 5 点を設計の必須要件とする。

1. **逐次二分挿入の廃止 → Multi-Pivot 並列分割 ＆ 連続 HodgeRank へ転換**
   - 根拠: System 1 の 1 RTT は `285ms〜467ms`。$N=100$ の逐次二分挿入は 500 回超の直列 RTT と序盤ミスの誤差連鎖で破綻する。
   - 対策: $K$ 個のアンカーに対する 1 リクエスト並列 `noul` で深さを $\log_{K+1} N$ へ圧縮する **Multi-Pivot 並列分割** と、スパース比較グラフから連続確率 $p_{ij}$ を最尤復元する **HodgeRank / Bradley-Terry** を採用する。HodgeRank の **CurlRatio** により非推移性の破綻を自動検知する。
2. **仮想敵「Extract-then-Sort（$O(N)$）」の導入とタスク 2 分離**
   - 根拠: 「表記揺れ日付」だけなら軽量 LLM で $O(N)$ 日付抽出→通常ソートの方が速く推移律も壊れない。
   - 対策: **Task T1（絶対キー内在タスク）** と **Task T2（日付なし参照前後関係・前提→応用依存順などの相対順序必須タスク）** を分離し、Extract-then-Sort を公式ベースラインに据えて勝敗境界を証明する。
3. **前作 Exp 5（単項 Kendall's $\tau = 0.4255$）の壁と CoT 欠如への対処**
   - 根拠: Exp 5 で単項 `noul` バッチの順位分解能の限界が実証済み。また System 1 は CoT を持たないため多段演繹には弱い。
   - 対策: 単項 Pointwise の限界を相対比較で突破する比較軸を組み、曖昧ペア（$p \in [0.35, 0.65]$）のみ **段階的コンテキスト読み込み（Progressive Context）** を行い、さらに高 Curl・多段推論境界を明示（オプションで System 2 エスカレーション比較）する。
4. **前作 Exp 1（`strands-e2b` 葉 ECE `0.1638`）と Exp 6（匿名化 $\rho$）の仕訳への反映**
   - 根拠: 既存フォルダ名（`misc/`, `docs/`）は検索以上に不透明（高 $\rho$）であり、`normalized` 確率単体では居場所のないファイルも「マシなハズレ」に強制配置される（命題 2 と同根）。
   - 対策: 検索の AST 要約（View B）に相当する **0ms オンデマンド `FolderView B`（配下ファイル名＋代表見出し）** を導入し、**相対ルーティング（`normalized`）** と **絶対帰属検証（`noul`＋温度補正＋Beta SPRT による Open-Set 棄却）** を二層分離する。連続仕訳のドリフト防止に動的キャッシュ更新を組み込む。
5. **前作 4 つ目のアルゴリズム `AkinatorSearcher` によるユーザーニーズ特定統合**
   - 根拠: ソート・仕訳の基準は多義的かつ暗黙的。
   - 対策: 実ファイルの境界ペアを質問候補として既存の `AkinatorSearcher` へ接続し、最小質問回数（オラクル呼出数）で潜在基準を特定。実行中の高 Curl ペア・Open-Set 棄却群への 1 問フィードバック（Active Clarification）までを一貫モデル化する。

---

## 5. 研究ロードマップ（Phase 5〜7）

| フェーズ | 対象層 | 実施内容 | 主な成果物 |
| :--- | :---: | :--- | :--- |
| **Phase 5: 制御合成検証（API \$0）** | Layer 1 | 外部依存ゼロ・固定シードで Core モジュールを実装し、**Exp S0（ソート並列性＆Curl検知）・Exp F0（Open-Set 棄却＆匿名化 FolderView）・Exp A0（Akinator 基準特定）** の仮説を検証。 | `src/systemone_pathfinder/{decision_sort,decision_filing,criterion_elicitor}.py`、`experiments/exp_phase5_synthetic.py` |
| **Phase 6: 実データ・実機ベンチマーク** | Layer 1 | `gemini-decision-1`・`strands-decider-e2b`・汎用 LLM（Extract-then-Sort / Pairwise）・Embedding セントロイド分類を同一条件で計測（**Exp S1〜S3, F1〜F2, A1**）。統計検定・損益分岐 $N^*$ を算出。さらに Core 完了後の拡張実験として、汚染コーパスに対する **Exp R1（Naive RAG vs Decision-Curated RAG の旧版誤引用率・R@1・Embedding 削減率）** を検証。 | `experiments/exp_phase6_{sort,filing}_real.py`、`experiments/exp_phase6_prerag_e2e.py`、ベンチマーク結果レポート（`docs/11_phase5_6_benchmark_report.md`） |
| **Phase 7: UI/UX・実用統合** | Layer 2 | 検証済み Core エンジンの上に、Dry-run 差分・2 択基準ウィザード・Undo ログを備えた CLI（`sys1-sort` / `sys1-triage`）および MCP ツールを実装。 | CLI / MCP 拡張、ユーザーマニュアル更新 |

---

## 6. 次に行うべきこと・残された課題・将来の拡張計画

### 次に行うべきこと（直近アクション）
1. **[10_verification_and_implementation_guide.md](10_verification_and_implementation_guide.md)** に従い、まず **Phase 5（Core 実装＋固定シード合成検証 Exp S0 / F0 / A0）** を外部依存ゼロで完走させる。
2. Phase 5 の全合格ゲートを通過した段階で、Phase 6 の実機ベンチマーク（Task T1/T2 実データ・実ディレクトリ Open-Set 仕訳）を実行する。

### 残された課題
- **長文スニペット抽出の最適化**: 数千行の議事録・ログから、事前インデックスなしで「時系列や依存関係の核心がある箇所」を Stage 2 でどう切り出すか（先頭・中間・末尾サンプリング vs 見出し・日付語彙アンカー近傍抽出）。
- **ローカル小型モデル（`strands-decider-e2b`）の過信補正**: Exp 1 で露呈した絶対 `noul` の未較正（ECE `0.1638`）に対し、Open-Set 棄却で必要な温度スケーリング係数 $T$ の校正データ設計。

### 将来の拡張計画
- **動的クラスタリング（Mode B：ゼロからのフォルダ体系生成）**: Open-Set 棄却された未分類ファイル群が一定数溜まった際に、ペア類似度グラフのコミュニティ検出（stdlib 実装の Label Propagation 等）で新フォルダ候補を自動提案する拡張。
- **Paper 2（独立論文）化**: Phase 5〜6 の結果をもとに、「Interactive Schema-less Decision Sorting & Open-Set Filing with Calibrated System 1 Models」として Zenodo / arXiv 向け論文を執筆する。
