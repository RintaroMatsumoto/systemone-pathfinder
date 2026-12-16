# 19. 次回研究テーマ提案書：信頼度保証つき段階的承認ゲートキーパー（Calibrated Decision Gatekeeper）

- 作成日: 2026-12-14
- 位置づけ: デシジョンモデル応用研究（`systemone-pathfinder`）における **次期研究テーマ（Paper 4 候補 / Track 4）**
- 既存研究との接続:
  - Paper 1（[paper/main.tex](../paper/main.tex)）: デシジョン探索・Beta-Density SPRT・Transition Bisect
  - Paper 2（[paper/paper2_sort_filing_prerag.tex](../paper/paper2_sort_filing_prerag.tex)）: Decision Sort（HodgeRank / `CurlRatio`）・二層 Open-Set 仕訳・Active Criterion Elicitation・Zero-Manifest Pre-RAG Curation（ハイブリッド・`symmetric_eval`）
  - Paper 3 進行中（[17_sleep_memory_curation_spec.md](17_sleep_memory_curation_spec.md) / [18_sleep_memory_eval_prereg.md](18_sleep_memory_eval_prereg.md)）: 睡眠型記憶キュレーション（双時間 `valid_from/valid_to`・監査可能マニフェスト・Undo）

本ドキュメントは、「何を判断してほしいか」を受け取り、膨大な社内資料から判断に必要な最新根拠を高速抽出した上で、統計的に保証された信頼度数値とともに `APPROVE / REJECT / DEFER` を返し、実運用のフィードバックと自動降格機構を通じて段階的に承認権限を獲得する **Calibrated Decision Gatekeeper** の着想経緯、背景、設計思想、および実験検証指針をまとめた引き継ぎ提案書です。

---

## 1. 着想の経緯

本テーマは、別プロジェクト（AI 駆動開発エンジンの製品化）のゼロベース再設計における構造的な議論から着想されました。

1. **従来アプローチ（汎用コア＋カスタムチューン型）の限界**:
   既存の AI 駆動開発基盤やワークフローエンジンは、コード生成やツール連携といった「実行側」を汎用コアに載せ、案件ごとにプロファイルやルールを手動チューニングする機械的アプローチをとっています。しかし、実行側（Claude Code、Aider、各種エージェント等）は外部エコシステムが高速に進化し続けるため、自前で実行基盤を抱え込むほど構成が重く脆くなります。
2. **真のボトルネックの発見（人間の承認ゲート）**:
   実行側の自律ループをどれだけ高速化しても、要所に「人間の承認ゲート」が残る限り人間がボトルネックになり、高速ループは成立しません。かといって従来の手法のまま承認ゲートを外すと、文脈のズレや重大な誤承認が怖くて現場は安心して任せられません。現場への AI 導入が PoC 止まりになる根本原因もここにあります。
3. **発散思考（インキュベーション概念）から本質への引き算**:
   検討の初期段階では、「機械のカスタムチューン」から脱却するために「受精 → 胎動（高速内部ループ） → 出産 → 段階的教育」という生物学的メタファー（インキュベーションシステム）を足場にして、「信頼そのものを時間をかけて育て、権限を段階的に委譲する」構造を導き出しました。
   その後、実装・研究に向けて不要な大風呂敷や重い実行インフラ（Docker サンドボックス、Git Worktree、独自コード生成機、独自チャット UI 等）を徹底的に引き算した結果、目的は次の 1 点に集約されました。
   - **「何を判断してほしいかを受け取り、膨大な社内資料から判断に必要な根拠（RAG / コンテキスト）を高速収集し、信頼度を数値で証明しながら段階的に承認権限を獲得・縮小できる『ゲートキーパー』を構築すること」**
4. **デシジョンモデル応用研究への合流**:
   この目的は独立した新規大構想としてゼロから立ち上げるよりも、`systemone-pathfinder` で蓄積した Paper 1〜3 の数学的資産（探索・最新版厳選・機密ローカル隔離・基準特定・矛盾検知・Beta-SPRT・睡眠型記憶整理）をそのまま土台として統合する、**デシジョンモデル応用研究の集大成（Paper 4 候補）** として位置づけるのが最も自然かつ強固であると結論づけました。

---

## 2. 背景と先行研究の空白（2025–2026 年時点）

### 2.1 「全部人間が承認する」は遅いだけでなく安全でもない

従来の企業導入では、安全策としてすべての AI 出力に人間承認を挟む Blanket HITL が採用されてきました。しかし 2025–2026 年の実運用調査により、高頻度の承認要求は **Approval Fatigue（承認疲れ）** を引き起こし、開発者・運用者の最大 93% が中身を精査せず反射的に Approve を押す（Rubber-Stamping）現象が報告されています。加えて、人間は機械の推奨案を過信しやすい **Automation Bias** があるため、無差別な HITL は速度を落とすうえに実質的な検証も機能しない「安全の幻想（Security Illusion）」に陥ります。

EU AI Act 第 14 条（意味のある人間監視）や OWASP LLM06（Excessive Autonomy）の観点からも、人間への割り込みを「本当に判断が難しい少数の境界・高リスク案件」に絞り込んで初めて意味のある監視が成立します。

### 2.2 先行研究の現在地と未解決の空白

| 研究・実務領域 | 2025–2026 年の到達点 | 残された空白（本研究の貢献対象） |
| :--- | :--- | :--- |
| **選択的予測・棄却**（Conformal Prediction × Learning to Defer: SCoRE, SCOPE/SAGE, Training-Free Deferral 等） | 「LLM の自己申告自信度は機能しない」がコンセンサス。適合予測により有限サンプルで誤承認率を $\alpha$ 以下に抑える枠組みが確立しつつある。 | 判定器に与える社内根拠データの「旧版汚染・ノイズ・機密混入」を扱っていない。また生成 LLM（System 2）依存の遅延・コストが大きい。 |
| **獲得自律性・信頼校正**（Graduated / Earned Autonomy, AWS AgentCore, ARE 等） | Shadow Mode での Regret（後悔コスト）計測、段階的権限解放、および分布変化や異常検知時の **自動降格（Automatic Contraction）** が設計原則化。 | 軽量な逐次検定トリガーによる自動降格と、変化点特定までを一貫した数理モデルとして統合した軽量 OSS が不足している。 |
| **動的 LLM-as-a-Judge**（Netflix 型ライフサイクル, RART: Reasoning-Aligned Rubric Tuning） | 人間の赤入れ結論だけでなく「理由（Rationale）」からルーブリックを進化させ、Cohen's Kappa で継続監視する手法が登場。 | 更新された基準や事例記憶の版管理（双時間 `valid_from/valid_to`）、過去ログ間の自己矛盾検知、監査・Undo の枠組みが弱い。 |
| **既存 HITL 配管ツール**（HumanLayer, MCP Gateways 等） | Slack / PR / MCP での一時停止・再開、Blast Radius 表示、静的ルール（Read 許可 / Write 人間）による制御盤が普及。 | 主軸は「人間へ届ける配管」であり、社内資料から最新根拠を収集して信頼度を数値証明し、段階的に育つ判定エンジン本体が空席である。 |

---

## 3. 既存資産（Paper 1〜3）との接続マップ

本テーマでは車輪の再発明を行わず、`systemone-pathfinder`（Paper 1〜2）および進行中の睡眠型記憶キュレーション（Paper 3）の成果をそのままゲートキーパーの各器官として接続します。

| ゲートキーパーの機能 | 再利用する既存資産 | 役割と期待効果 |
| :--- | :--- | :--- |
| **根拠資料の収集・クレンジング** | Paper 2 `PreRAGCurator`（ハイブリッド）＋ Paper 1 `Pathfinder` | 散らかった社内資料からゴミ・旧版汚染（65% → 5%）を排除し、機密文書をクラウドへ 1 件も送らずに最新規程・過去事例だけを収集する。 |
| **初期判断基準の言語化** | Paper 2 `CriterionElicitor`（Akinator 型情報利得最大化） | 担当者に詳細な承認ルールを書かせず、境界事例ペアを 2〜3 問選ぶだけで暗黙の基準とアンカー事例を抽出する。 |
| **基準・過去履歴の矛盾検知** | Paper 2 `HodgeRank`（`CurlRatio`・高残差エッジ） | 過去承認ログや改訂ルールに潜む自己矛盾（似た案件で判定が割れている箇所）を定量検出し、人間へピンポイント確認する。 |
| **高速一次判定・未知（OOD）棄却** | Paper 2 二層 Open-Set ＋ Calibrated System 1 ＋ `symmetric_eval` | 出力トークン 0・ローカル 2B 優先で高速スクリーニングし、想定外（OOD）案件を誤配置 0% 水準で弾いて上位熟考または `DEFER` へ回す。 |
| **赤入れ・基準改訂の睡眠整理** | Paper 3 `Sleep-Time Memory Curation`（`docs/17_`） | 稼働中に溜まった判断事例・赤入れ理由・規程改訂を睡眠時間に棚卸しし、双時間（`valid_from/valid_to`）・`supersedes`・`derived_from`・Undo ジャーナルで監査可能に更新する。 |
| **ドリフト検知と自動降格** | Paper 1 `Beta-Density SPRT` ＋ `transition` Bisect | 抜き打ち監査や実運用ログの確率ストリームから分布ズレ・誤承認スパイクを統計的に早期検知して即座に自動降格し、変化点も $O(\log N)$ で特定する。 |

---

## 4. 設計思想とアーキテクチャ

### 4.1 基本設計原則

1. **実行側と通知配管を切り離す（純粋な決定機）**:
   ゲートキーパーは「対象ペイロードと文脈」を受け取り、`APPROVE / REJECT / DEFER`、統計的リスク境界、根拠（出典 ID）、および影響範囲（Blast Radius）を返す純粋な判定エンジンに徹します。コード生成機、実行サンドボックス、独自 Slack UI 等は外部ツール（GitHub PR、MCP Gateway、HumanLayer 等）へ委譲します。
2. **2 層アーキテクチャの厳格な分離（Paper 2・3 と同一流儀）**:
   - **Layer 1（数理・アルゴリズム検証層）**: Python 3.10+ 標準ライブラリ中心、外部依存ゼロ。仮想オラクル `oracle_fn` 注入により固定シードで 100% 再現可能とし、副作用を持たせない。
   - **Layer 2（実務運用・UX 層）**: Shadow 運用、信頼カルテ（Trust Certificate）出力、Blast Radius と迷い根拠の要約提示、一言理由つき赤入れ UI/CLI、Dry-run / Undo ジャーナル、MCP ツール公開。
3. **LLM の自己申告自信度を信用しない**:
   「自信度 0.9」といった生成モデルの自己申告値は棄却判定に使わず、決定論ルール、較正済み System 1 確率、複数評価間の不一致度、および過去の人間突合データ（Calibration Set）に基づく **非対称 Conformal Prediction**（誤承認 False Approval に極めて重いペナルティを課す適合予測）でリスクを制御します。
4. **双方向の成熟度管理（昇格と自動降格）**:
   成熟度ステージ（`L0 初期検証` → `L1 Shadow 運用` → `L2 限定自動承認` → `L3 境界内自律`）は一方通行にしません。実績により `FAR <= alpha` かつ一致率（Cohen's Kappa）を満たした領域だけ昇格を許可し、逆に抜き打ち監査での重大誤承認や分布変化を Beta-SPRT が検知した瞬間に人手を待たず `L1/L2` へ **自動降格（Automatic Contraction）** します。
5. **軽量・監査可能な個体バンドル**:
   出力されるゲートキーパーの実体は重いコンテナやファインチューニング済み重みではなく、決定論ルール・構造化ルーブリック・根拠マニフェスト・適合予測キャリブレーション統計を収めた軽量なテキストバンドル（JSON / YAML）とし、Git による差分監査と即時ロールバックを可能にします。

### 4.2 処理フローと 4 層ハイブリッド判定構造

```mermaid
flowchart TD
    Req["判定リクエスト<br/>(何を判断してほしいか + 対象ペイロード)"] --> Ctx["根拠収集層<br/>(PreRAGCurator / Pathfinder: 最新規程・事例を抽出)"]
    Ctx --> L1

    subgraph GK["Calibrated Decision Gatekeeper (軽量バンドル)"]
        L1{"Layer 1: 決定論ガード<br/>(絶対地雷ルール / 0ms・コスト0)"}
        L1 -- "違反・絶対禁止" --> R1["即 REJECT / 即 DEFER"]
        L1 -- "通過" --> L15

        L15{"Layer 1.5: Calibrated System 1<br/>(ローカル2B + symmetric_eval + Open-Set OOD)"}
        L15 -- "明確な OOD / 境界" --> L2["Layer 2: System 2 熟考<br/>(構造化ルーブリック + 根拠照合 + 根拠文生成)"]
        L15 -- "高確信 ID" --> L3
        L2 --> L3

        L3{"Layer 3: 非対称 Conformal 較正<br/>+ 成熟度ゲート (L0〜L3)"}
        L3 -- "FAR <= alpha 保証<br/>かつ許可範囲" --> Auto["自動決裁: APPROVE / REJECT"]
        L3 -- "保証不能 / 権限外" --> Defer["人間へ DEFER<br/>(Blast Radius + 根拠 + 迷い点)"]
    end

    Defer --> Human["人間の判断 + 一言理由 (Rationale)"]
    Auto -. "Shadow 突合 / 抜打ち監査" .-> Drift{"Beta-SPRT ドリフト監視"}
    Drift -- "異常・誤承認検知" --> Demote["自動降格 (Automatic Contraction)<br/>即座に L1/L2 へ縮小"]

    Human --> Store["体験ログ (SQLite / ファイル)"]
    Drift --> Store

    subgraph Sleep["睡眠再キュレーション (Paper 3 接続・非同期)"]
        Store --> Curate["睡眠型記憶キュレーション<br/>(双時間更新・HodgeRank 矛盾検知・Undo 付)"]
        Curate --> Update["RART ルーブリック更新 + 定型地雷の L1 蒸留<br/>+ キャリブレーション再計算 + 回帰テスト全通過確認"]
    end

    Update --> GK
```

### 4.3 スコープ管理と段階的実装計画（ガードレール）

Paper 3（`M-00`）と同様に、スコープ膨張を防ぐため Rev.1 の境界を明確に区切ります。

- **Step 1（MVP / 静的ゲートキーパー）**:
  判定テーマと対象を受け取り、`PreRAGCurator` / `Pathfinder` で社内資料から最新根拠を収集 → Layer 1 / 1.5 / 2 のハイブリッド判定 ＋ 非対称 Conformal 較正による `APPROVE / REJECT / DEFER` と根拠・信頼度数値の出力。
- **Step 2（Paper 4 本丸 / 動的信頼校正）**:
  Shadow 突合エンジン、信頼カルテ（Trust Certificate）生成、理由つき赤入れ（RART）の Paper 3 睡眠記憶キュレーション連携、定型地雷の L1 蒸留、および Beta-SPRT による自動降格（Automatic Contraction）。
- **Out-of-Scope（Rev.1 から意図的に外すもの）**:
  - LLM パラメータのファインチューニング（LoRA / RLHF）
  - 本番稼働中のリアルタイム自己書き換え（必ずオフライン睡眠サイクル＋回帰テスト経由）
  - コード生成機・実行サンドボックス・独自チャット/承認 UI
  - 複数顧客・複数案件を跨ぐ横断転移学習（まずは単一組織・単一ゲートでの厳密な証明に集中）

---

## 5. 実験・検証の指針

Paper 1・2 および Paper 3 事前登録（[18_sleep_memory_eval_prereg.md](18_sleep_memory_eval_prereg.md)）の流儀に従い、**仮説の事前登録、固定シード合成検証、リーク排除の実機比較、および失敗境界（Failure Boundaries）の誠実な明示**を徹底します。

### 5.1 核心リサーチクエスチョン（RQ）

- **RQ1（安全性とボトルネック解消のトレードオフ）**:
  非対称 Conformal Risk Control と Calibrated System 1 を組み合わせることで、誤承認率（False Approval Rate: FAR）を目標上限 $\alpha$（例: 1%〜5%）以下に統計的に抑え込みながら、人間の承認負荷（自律カバー率: Autonomous Coverage）をどこまで削減できるか。
- **RQ2（根拠資料クレンジングの寄与）**:
  旧版規程・ノイズ・機密文書が混在する生コーパスを入力とした場合、`PreRAGCurator` による事前厳選（ハイブリッド）は、生 RAG 参照ゲートキーパーと比べて誤承認率と機密外部送信数をどれだけ低減できるか。
- **RQ3（段階的教育と睡眠キュレーションの学習効率）**:
  ラベルのみのフィードバックと比較して、「一言理由（RART）＋ Paper 3 睡眠記憶キュレーション（旧基準の双時間無効化・`CurlRatio` 矛盾検出）＋ L1 蒸留」は、目標カバー率到達までの人間割り込み回数と推論コストをどれだけ削減できるか。
- **RQ4（ドリフト耐性と自動降格の限界）**:
  運用途中で承認基準（社内規程改定）や入力傾向が変化した際、Beta-SPRT による自動降格と `transition` Bisect は何件以内で異常を捕捉して誤承認被害を止められるか。また、どの条件で本手法は破綻するか。

### 5.2 検証の 2 段階プロトコル

1. **Phase A: 固定シード合成検証（Exp G0 / API コスト \$0）**
   - 真の承認基準 $c^*(t)$（時刻 $t$ で規程改定ドリフトを発生させる）を持つ仮想オラクル `oracle_fn` と、正常・境界・絶対地雷・OOD・矛盾履歴を含む合成ストリームを生成。
   - 非対称 Conformal Prediction の有限サンプル誤差保証、Beta-SPRT 自動降格の検知遅延と誤報率、および `CurlRatio` による矛盾基準の検出精度を決定論的に検証する。
2. **Phase B: リーク排除・公平ベースライン実機実験（Exp G1〜G4）**
   - **主実証ドメイン候補（着手時に 1 つを主軸として確定）**:
     1. 社内規約・過去レビュー履歴に基づく **PR / 設計変更承認ゲート**
     2. 改訂版・旧版が混在する社内規程に基づく **稟議・ドキュメント審査ゲート**
     3. セキュリティポリシーに基づく **AI エージェントのツール実行権限承認ゲート**
     - ※ `PreRAGCurator`（社内資料からの最新根拠収集）の強みまで一気通貫で評価するには、**①または②（規程の改訂・旧版混在が自然に発生する業務・開発審査）** が最も説得力が高い。
   - **公平な比較ベースライン（最低 5 条件）**:
     1. `Static LLM Judge`: 固定プロンプトの生成 LLM（自己申告自信度で閾値判定）
     2. `Naive RAG + LLM Judge`: 未整理の生コーパス RAG を参照する生成 LLM 判定器
     3. `Small Local LLM JSON`: ローカル小型 LLM（3B〜8B 級）の構造化 JSON 判定（System 1 との精度・速度・コスト正面比較）
     4. `Label-only Gatekeeper`: 赤入れの OK/NG ラベルのみ反映（RART・睡眠キュレーション・L1 蒸留なし）
     5. `Proposed (Calibrated Decision Gatekeeper)`: 提案手法（Pre-RAG 根拠収集 ＋ 4 層ハイブリッド ＋ 非対称 Conformal 較正 ＋ 睡眠記憶更新 ＋ Beta-SPRT 自動降格）
   - **事前登録する主要評価指標**:
     - 安全性: **False Approval Rate (FAR)**、**Regret per Defect**（誤承認 1 件あたりに重み付けした期待損害）、**機密外部送信件数**
     - 効率性: **Autonomous Coverage**（自動決裁できた割合）、**Human Query Count**（目標到達までの必要赤入れ数）、レイテンシ、出力トークン数、推定 API コスト
     - 整合性・耐性: **Cohen's Kappa**（人間オラクルとの一致度）、**OOD Deferral Recall**（未知案件を確実に `DEFER` できた率）、**Drift Detection Delay**（基準変化から自動降格までの件数）
   - **統計手法と再現性**:
     - 固定シード、アイテム単位 McNemar 検定、Wilcoxon 符号順位検定、95% 信頼区間を実験コード作成前に事前登録書として凍結する。
     - 実験用の応答キャッシュ層を実装し、キャリブレーション閾値やアブレーション条件の比較を低コストかつ完全再現可能にする。

### 5.3 正直に検証すべき想定破綻境界（Failure Boundaries）

本研究でも「万能」を主張せず、以下の破綻境界を意図的に実験系へ組み込んで定量化します。

1. **根拠不在領域（Unwritten Policy）**: 社内資料のどこにも判断基準が書かれていない暗黙の政治的・例外判断では自動承認できない。この領域で「無理に承認せず確実に `DEFER` へ落とせるか」が限界線となる。
2. **高頻度な基準変動（Exchangeability 崩壊）**: Conformal Prediction の誤差保証はデータの交換可能性（あるいは緩やかなシフト）に依存する。承認基準が数件おきに激変する現場では較正集合が追従できず、カバー率が低下する下限を明示する。
3. **極小サンプル領域（$N < N_{\min}$）**: 統計的に $\text{FAR} \le \alpha$ を証明するには最小限の Shadow 突合サンプル数 $N_{\min}$（例: $\alpha = 0.05$ なら最低数十件規模の無事故実績）が必要になる。年間数件しか発生しない稀少決裁は自動昇格の対象外であることを数理的に明記する。

---

## 6. 次期着手時の進め方（引き継ぎチェックリスト）

現在進行中の Track 3（Sleep-Time Memory Curation: [17_sleep_memory_curation_spec.md](17_sleep_memory_curation_spec.md) / [18_sleep_memory_eval_prereg.md](18_sleep_memory_eval_prereg.md)）の成果を最大限に活かすため、本テーマ着手時は以下の順で進めることを推奨します。

1. **主実証ドメインの確定**: 上記 3 候補（PR・設計変更承認 / 社内規程ベースの稟議審査 / エージェントツール実行承認）から主実験データセットを 1 つ決定する。
2. **数理仕様と事前登録の凍結**: `docs/20_decision_gatekeeper_spec.md`（非対称 Conformal スコア定義・L1 蒸留条件・Beta-SPRT 自動降格条件・`MemoryStore` 接続契約）および評価事前登録書を作成する。
3. **Step 1（静的ゲートキーパー）の最小実装と Phase A 合成検証**: 外部依存ゼロの Python コアで Exp G0 を走らせ、数理的保証と破綻境界をコストゼロで確認してから実機ベンチマーク（Exp G1〜G4）へ進む。
4. **既存ツールへの疎結合接続**: Layer 2 として `sys1-gate` CLI および MCP ツール（`gate_evaluate`, `gate_teach`, `gate_trust_report` 等）を公開し、既存のコーディングエージェントや承認配管（GitHub Actions / MCP Gateway / HumanLayer 等）へ頭脳として挿せる形に仕上げる。
