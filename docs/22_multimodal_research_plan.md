# 22. マルチモーダル デシジョンモデル応用研究 実験計画書（Paper 4 主軸・Paper 4–6 連作設計）

- **作成日**: 2026-12-16
- **位置づけ**: `systemone-pathfinder` / `systemone-memory`（Paper 1–3, Zenodo DOI 確定済み）に続く次期連作研究のマスター計画書
- **前段資産（公開・DOI 確定済み）**:
  - **Paper 1**（探索・Beta-Density SPRT・Transition Bisect）: [paper/main.tex](../paper/main.tex) / DOI `10.5281/zenodo.24972909`
  - **Paper 2**（Decision Sort・Open-Set 仕訳・基準特定・Pre-RAG・ハイブリッド）: [paper/paper2_sort_filing_prerag.tex](../paper/paper2_sort_filing_prerag.tex) / Concept DOI `10.5281/zenodo.25001970`（最新 v3: `10.5281/zenodo.25267795`）
  - **Paper 3**（睡眠型記憶キュレーション・削除意味論・時間メタデータ境界）: [paper/paper3_sleep_memory.tex](../paper/paper3_sleep_memory.tex) / Concept DOI `10.5281/zenodo.25267409`（v1: `10.5281/zenodo.25267410`）
  - **Paper 4 原案メモ**: [19_decision_gatekeeper_proposal.md](19_decision_gatekeeper_proposal.md)

---

## 0. 背景と研究転換点

非自己回帰・出力トークンゼロの校正済み判定モデル（System 1 Decision Model）に、**テキスト・画像・音声・動画・PDF の全 5 モダリティ対応（最大 256K コンテキスト、1 リクエスト最大 1,000 問の一括確率評価、出力トークン \$0）** を備えた `gemini-decision-2` が登場した。

従来のテキスト前提パイプラインでは、添付 PDF・領収書・設計図・UI スクリーンショット・音声録音・操作動画といった実務データに対し、外部 OCR や文字起こし（ASR）を挟む必要があり、レイアウト・図表・押印・視覚異常の情報が欠落していた。本計画では、**全 5 モダリティ対応の視覚・マルチモーダル System 1（`gemini-decision-2`）** と **同じく全 5 モダリティ対応の System 2（Vertex AI Gemini Flash 系）** を組み合わせ、同一の生メディア入力上で交絡のないハイブリッド構造と失敗境界を確立する。

---

## 1. 論文のお作法に沿った 3 連作ロードマップ（Paper 4 → 5 → 6）

Paper 2 の反省（「複数テーマの詰め込み過多」）を踏まえ、**1 論文＝1 つの明確な問い・1 つの数理コア・厳密な事前登録・正直な失敗境界** の原則を徹底し、以下の 3 本に分割して積み上げる。

| 論文 | 主題（1 本＝1 貢献） | 役割・先行論文との接続 | 主な数理・実験の核 |
| :--- | :--- | :--- | :--- |
| **Paper 4（本計画の主軸・最優先）** | **Calibrated Multimodal Decision Gatekeeper**<br>（添付画像・PDF つき申請／設計変更審査ゲート） | Paper 1–3 の全資産（Pre-RAG・HodgeRank・Beta-SPRT・睡眠記憶）を統合しつつ、マルチモーダル System 1 → System 2 構造・視覚校正・解像度経済性を最初に確立する（ブルーオーシャン） | ① Progressive Resolution ブレイクイーブン（$\alpha_{\text{px}} > (1-q)^{-1}$）＋共有メディア $M$ 問一括効率<br>② 非対称 Conformal Risk Control（$\text{FAR} \le \alpha$ 有限サンプル保証）<br>③ 根拠クレンジングの因果効果＋Beta-SPRT 自動降格<br>④ 4 条件比較＋ローカル機密前段（3 層プライバシー境界） |
| **Paper 5（Paper 4 基盤を転用）** | **Vectorless Visual Document Search & Pre-RAG Curation**<br>（スキャン PDF・図表・スクショのインデックスレス探索・仕訳・視覚 Pre-RAG） | Paper 4 で確定したマルチモーダル `DecisionClient`・視覚 ECE・解像度/トークン曲線をそのまま転用し、Paper 1/2 の探索・Open-Set 仕訳・Pre-RAG を視覚領域へ拡張する | 視覚 `Pathfinder`・視覚 Beta-SPRT・視覚 Open-Set 仕訳・`gemini-embedding-2` 系マルチモーダル RAG との $Q^*_{\text{vis}}$ 比較 |
| **Paper 6（時系列・動的メディア）** | **Multimodal Sleep-Time Memory for Computer-Use & Video Streams**<br>（PC 操作スクショ記憶整理・会議音声/動画キーフレームトリアージ） | Paper 4（視覚ゲート・校正）＋ Paper 5（視覚 Pre-RAG）の上に時系列・動画・音声ストリームの睡眠記憶整理を積む | 視覚重複除外・画面状態変化点の `transition` Bisect・会議区間トリアージ・削除伝播 |

---

## 2. 確定した研究スタック（全 5 モダリティ一致・交絡ゼロ）

| 役割 | 採用モデル | 対応モダリティ | 選定理由 |
| :--- | :--- | :--- | :--- |
| **System 1（マルチモーダル判定）** | `gemini-decision-2`（OpenCode Go `/v1/systemone` 互換経路、および第三者再現用の Google 公式 `/v1beta/decisions` 経路を同一抽象で切替） | text, image, audio, video, PDF | 出力トークン 0、最大 1,000 問一括確率評価、単価 \$0.10 / 1M input |
| **System 2（マルチモーダル LLM）** | Vertex AI `gemini-3.5-flash-lite`（最安基準・Paper 1–3 連続）および `gemini-3.8-flash`（上位 Flash 比較） | text, image, audio, video, PDF | **全 5 モダリティ完全一致**により、PDF 画像化や外部 ASR 等の前処理交絡を排除して「Decision 構造 vs 生成 LLM 構造」を純粋比較できる |
| **Embedding 対抗馬** | `gemini-embedding-2` | text, image, audio, video, PDF | マルチモーダル Dense RAG + VLM 対抗ベースライン用 |
| **ローカル前段（プライバシー隔離）** | M1 ローカル `strands-decider-e2b`（＋必要に応じ軽量ローカル OCR/決定論ルール） | text（＋ローカル前処理） | クラウド送信前の機密・PII 隔離（3 層プライバシー境界のアブレーション用） |
| **クロスモデル対照（任意・外部妥当性）** | `gpt-6-luna-decision`（OpenAI Decisions API）/ 非 Google 系 Omni LLM | text, image（＋audio/video） | Google ファミリ固有のバイアスではないことの確認用 |

> [!IMPORTANT]
> **プライバシー設計の誠実性ルール**: クラウド API（`gemini-decision-2`・Vertex Gemini）へ画像・PDF を送る経路では「機密外部送信 0」を主張してはならない。機密ゼロ送信を主張するアームは、必ず **ローカル前段ゲート（Layer 1 決定論ルール＋ローカル 2B / ローカル OCR）がクラウド送信前に機密を 100% 遮断する 3 層構成** として分離定義・実測する。

---

## 3. Paper 4 の 5 段階実行プロトコル（論文のお作法）

Paper 1–3 と同様に、**探索的パイロットと本実験のデータを厳密に分離**し、事前登録の凍結前に本実験データへ一切触れない。

```mermaid
flowchart LR
    S0["Stage 0: 探索的パイロット<br/>(20–30 枚合成メディア<br/>解像度・バッチ・ECE 実測)"] --> Gate{"Go / Pivot 判定"}
    Gate --> S1["Stage 1: 仕様書 & 事前登録凍結<br/>(docs/23, docs/24)"]
    S1 --> S2["Stage 2: コア実装 + 合成検証 Exp G0<br/>(API コスト $0・全数理命題証明)"]
    S2 --> S3["Stage 3: 本実験 Exp G1–G4<br/>(独立データ・4 条件 + プライバシー境界)"]
    S3 --> S4["Stage 4: Paper 4 執筆・PDF・<br/>sys1-gate CLI/MCP・Zenodo"]
```

---

### 3.1 Stage 0: 探索的パイロット（技術スパイク・半日〜1 日）

**目的**: 本設計を凍結する前に、`gemini-decision-2` と Vertex Gemini のマルチモーダル物理特性（トークン課金曲線・バッチ効率・解像度限界・視覚校正・PDF/音声ペイロード形式）を実測し、推測を排除する。

**データ設計（パイロット専用・本実験へ流用禁止）**:
- Python で決定論的に自動生成した **合成マルチモーダルデータ 24–30 件**（著作権・個人情報ゼロ、100% 再現可能）：
  - **合成画像（PNG, 16–20 枚）**: 日本語・英語の申請書 / 領収書 / 数値表 / UI スクリーンショット（正常、金額不一致・不備、旧版スタンプ付き、機密マーク付き・OOD、小フォント極細文字の 5 カテゴリ）
  - **合成 PDF（4–6 件）**: 単ページおよび複数ページ（2–4 ページ）の規程・見積書 PDF（旧版と改訂版を含む）
  - **合成音声（WAV, 4 件）**: 単純な音声信号・合成読み上げ音声（承認／却下／機密キーワード有無）

**必須測定 4 項目**:
1. **解像度 vs 画像トークン曲線＆正答率**
   - 同一の合成申請書・表・UI 画像を `64px / 256px / 512px / 1024px / 1536px` および PDF 直入力で送信し、`input_tokens`（モダリティ別）・レイテンシ・正答率を計測。
   - **注目点**: 事前疎通で 32×32 PNG でも `1,089 image tokens` 消費する挙動を観測済み。解像度スケールでトークン数が段階変化するか固定タイル課金かを確定し、Progressive Resolution（$\alpha_{\text{px}} > (1-q)^{-1}$）が成立する条件（例: サムネイルグリッド結合 vs 個別ページ vs PDF ページ範囲指定）を見極める。
2. **共有メディアへの一括バッチ効率（$M$ 問スケーリング）**
   - 1 枚の添付資料に対して $M \in \{1, 10, 30, 50\}$ 問のチェック項目を `gemini-decision-2` へ 1 リクエスト一括送信 vs Vertex `gemini-3.5-flash-lite`（および `gemini-3.8-flash`）の構造化 JSON 出力で、**総入力/出力トークン・推定コスト（\$）・レイテンシ・正答率**を比較。
   - ここで「$M$ が何問以上なら Decision 2 が VLM 直接呼び出しをコスト・速度で上回るか（$M^*$ ブレイクイーブン）」を実測する。
3. **視覚・PDF・音声の校正（ECE / Brier）と認識限界**
   - `gemini-decision-2` の返却確率に対する ECE・Brier Score・信頼度ダイアグラムを算出し、テキスト版（Paper 1–3）と傾向を比較。
   - 日本語の小さな文字・数値の 1 桁違い・表の列ズレ・押印の有無など、Decision 2 単体で崩れる領域を特定（＝VLM へエスカレーションすべき境界の実測根拠）。
4. **PDF / 音声ペイロード形式の確定**
   - OpenCode Go `/v1/systemone` 経路と Google 公式 `/v1beta/decisions` 経路の双方で、画像・PDF・音声が確実にメディアとしてエンコードされる（テキスト扱いへフォールバックされない）JSON スキーマをトークン数と正答率で検証・固定する。

**成果物**:
- `experiments/exp_p4_stage0_pilot.py`（および `experiments/pilot_media_generator.py`）
- `experiments/p4_stage0_pilot_results.json`
- `docs/22b_multimodal_pilot_report.md`（Go / Pivot 判定と Stage 1 設計への反映事項）

**Go / Pivot ゲート基準**:
- **Go**: `gemini-decision-2` が画像・PDF の基本判別（種類・OOD・明確な不備）で高正答率かつ低コスト（共有メディアバッチで VLM 直接より高速/安価）を示し、確率出力が Conformal 校正の非適合度スコアとして機能する。
- **Pivot（境界特化）**: もし小文字・細部数値の正答率が低い場合でも失敗ではない。「粗いスクリーニング・OOD 棄却・ページ選択は Decision 2、細部照合・数値検証・理由生成は VLM」という **役割分担の最適境界** として Stage 1 仕様へ織り込む。

---

### 3.2 Stage 1: 数理仕様書 ＆ 評価事前登録書の凍結

パイロット完了後、本実験コードを書く前に以下 2 文書を凍結する。

1. **`docs/23_paper4_multimodal_gatekeeper_spec.md`（設計・数理仕様書）**
   - **5 つの形式命題（仮案・Stage 0 の実測で微調整）**:
     - Prop 1: 共有メディア $M$ 問バッチにおける Decision 2 vs VLM 直接のコスト・レイテンシブレイクイーブン（$M^*$）
     - Prop 2: 視覚版 Progressive Resolution / Escalation のブレイクイーブン（$\alpha_{\text{vis}} > (1-q)^{-1}$）
     - Prop 3: 非対称 Conformal Risk Control による有限サンプル誤承認率上限保証（$\Pr(\text{False Approval}) \le \alpha$）
     - Prop 4: 根拠クレンジング（Pre-RAG / Paper 3 睡眠記憶）の誤承認リスク低減下界
     - Prop 5: Beta-Density SPRT による規程改定ドリフトの逐次検知と自動降格（Automatic Contraction）＋ `transition` Bisect による変化点特定
   - **4 層ハイブリッドアーキテクチャ ＋ プライバシー境界**:
     - Layer 1: 決定論ガード（絶対禁止ルール・形式不備・SHA-256 重複・ローカル機密タグ遮断、0 ms）
     - Layer 1.5: 校正済みマルチモーダル System 1（`gemini-decision-2` による一括チェック・OOD 棄却・最新版根拠照合；プライバシー優先モード時はローカル 2B/OCR 前段を挟む）
     - Layer 2: マルチモーダル System 2 熟考（Vertex Gemini Flash による細部照合・条件付き承認・一言理由 Rationale 生成；曖昧・高リスク・細部数値のみ）
     - Layer 3: 非対称 Conformal 校正 ＋ 成熟度ゲート（`L0 → L1 Shadow → L2 限定自動決裁 → L3 境界内自律`、および抜き打ち監査での Beta-SPRT 自動降格）
     - 非同期睡眠層: Paper 3 `systemone_memory` 接続（人間の赤入れ理由 RART・規程改訂の双時間更新・`CurlRatio` 矛盾検知・Undo ジャーナル）
   - **クライアント拡張仕様**: `DecisionClient.decide(state, questions)` の `state` を `str | Sequence[ContentPart]` に後方互換拡張（既存 143 テスト 100% 維持、Layer 1 外部依存ゼロ）。
   - **パッケージ構成**: `src/systemone_gate/`（独立パッケージ、CLI `sys1-gate`、MCP 3–4 ツール、Git 管理可能な軽量バンドル JSON スキーマ）。

2. **`docs/24_paper4_eval_prereg.md`（評価事前登録書・追記ログ制）**
   - **RQ1（安全性 vs 負荷削減）**: 非対称 Conformal × 視覚 Decision 2 → VLM ハイブリッドは、$\text{FAR} \le \alpha$（例: $\alpha \in \{0.01, 0.05\}$）を満たしつつ、人間の承認負荷（Autonomous Coverage）をどれだけ削減できるか。
   - **RQ2（モダリティ・コスト経済性）**: OCR 経由テキスト方式および VLM 直接呼び出し・マルチモーダル Embedding RAG に対して、正答率・コスト・レイテンシでどこが勝ち、どこが負けるか。
   - **RQ3（根拠クレンジングと睡眠更新の寄与）**: 旧版規程が混在する生コーパス参照 vs Paper 2/3 キュレーション済み根拠参照で、誤承認率と機密外部送信数がどう変わるか。
   - **RQ4（ドリフト耐性と破綻境界）**: 運用途中で規程改定が起きた際、Beta-SPRT 自動降格は何件以内で誤承認スパイクを止められるか。根拠不在・高頻度シフト・小サンプル（$N < N_{\min}$）の 3 境界で意図通り `DEFER` / 昇格拒否に倒れるか。
   - **比較条件（同一入力・同一チェックリスト・固定シード）**:
     1. `OCR + Text Decision`: テキスト抽出 → テキスト版判定（視覚・レイアウト欠落の基準線）
     2. `Multimodal Embedding RAG + VLM`: `gemini-embedding-2` 検索 ＋ Vertex Gemini 判定（既存マルチモーダル RAG 対抗馬）
     3. `VLM Direct (No Gate)`: Vertex Gemini へ全件直接投入（自己申告自信度しきい値）
     4. `Proposed (Multimodal Calibrated Gatekeeper)`: Layer 1 → `gemini-decision-2` → 必要時 Vertex Gemini → 非対称 Conformal ＋ 睡眠記憶 ＋ Beta-SPRT
     5. `Ablations`: (a) Conformal なし（生確率しきい値）、(b) 根拠クレンジングなし（Naive RAG）、(c) ローカル前段プライバシー 3 層モード（機密 0 送信検証）
   - **主指標**: False Approval Rate (FAR)、Autonomous Coverage、Regret per Defect、総コスト（\$）＆トークン、レイテンシ、機密外部送信数
   - **副指標**: Cohen's Kappa、OOD Deferral Recall、ECE / Brier、Drift Detection Delay（件数）、人間赤入れ回数
   - **統計**: アイテム単位 McNemar 正確検定、Wilcoxon 符号順位検定、Clopper-Pearson 95% CI、主仮説外の探索比較は Holm 補正併記

---

### 3.3 Stage 2: マルチモーダル基盤実装 ＋ Layer 1 コア ＋ 合成証明 Exp G0（\$0）

- `src/systemone_pathfinder/` に `ContentPart`（text / image / pdf / audio / video）とマルチモーダル対応クライアント（`SystemOneHttpClient` の OpenAI 互換 `image_url` / `file` 形式＋`GeminiDecisionClient` のフラット形式）を後方互換で追加。
- `src/systemone_gate/` の Layer 1 純粋コア（`conformal.py`, `gatekeeper.py`, `maturity.py`, `bundle.py`, `drift.py`）を Python 3.10+ 標準ライブラリのみで実装（`oracle_fn` 注入で 100% 再現可能）。
- **Exp G0（\$0・固定シード合成検証）**:
  - 仮想オラクルと途中ドリフト入りストリームで、Prop 1–5 の全数理主張と 3 つの破綻境界（根拠不在・交換可能性崩壊・小サンプル）をコスト \$0 で検証・ユニットテスト化。

---

### 3.4 Stage 3: 本実験（Exp G1–G4・リーク排除）

パイロットとは別シード・別テンプレートで生成した **リーク排除評価データセット（添付 PDF/画像つき稟議・設計変更審査、目標 100–200 案件＋旧版規程/機密/OOD/途中規程改定）** で以下を実行：
- **Exp G1（静的マルチモーダル審査）**: 4 比較条件の FAR / Coverage / コスト / レイテンシ / 校正比較
- **Exp G2（根拠クレンジング因果検証）**: Naive RAG 参照 vs Pre-RAG/Paper 3 キュレーション参照、およびローカル前段 3 層モードでの機密外部送信 0 検証
- **Exp G3（動的ドリフトと Beta-SPRT 自動降格）**: 運用途中で承認規程を改定し、自動降格の発動遅延・誤承認抑制・`transition` Bisect 変化点特定・睡眠再校正を実測
- **Exp G4（破綻境界の定量化）**: 根拠不在案件・高頻度規程変更・極小キャリブレーション集合での限界挙動を正直に測定

---

### 3.5 Stage 4: 製品化（`sys1-gate`）＆ Paper 4 執筆・公開

- **Layer 2 製品化**: `sys1-gate` CLI（`evaluate`, `shadow`, `cert`, `sleep`, `undo`, `mcp`）、3–4 ツール MCP サーバー（TDQS 準拠・Dry-run 既定・Undo ジャーナル）、`.agents/skills/decision-gatekeeper/SKILL.md`。
- **Paper 4 執筆**: `paper/paper4_multimodal_gatekeeper.tex` → TinyTeX で PDF ビルド（Warning/Overfull 0 確認）→ 一次 JSON と全数値 100% 突合 → ユーザー承認後に Zenodo 公開（DOI 確定）・解説記事（日英）。

---

## 4. 既知の技術的落とし穴と必須ガードレール

1. **OpenCode Go の画像スキーマ罠**: OpenCode Go `/inference/go/systemone/v1/systemone` では `{"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}` が正規。Google Direct の `{"type": "image", "data": ..., "mime_type": ...}` を OpenCode Go へ送ると画像が無視され低トークン・誤判定になる。**必ず `input_tokens` が画像トークン分（1,000+）計上されていることをアサーション検証する。**
2. **Vertex Gemini 3.8 の思考トークン制御**: `gemini-3.8-flash` は `maxOutputTokens` が小さすぎると `thoughtSignature` だけで枠を使い切り空応答になる。`maxOutputTokens >= 256` と `thinkingConfig` を明示設定する。
3. **OpenCode Go の規約遵守**: `/zen/go/v1/chat/completions` 等のセッション必須エンドポイントに対し、クライアント偽装（User-Agent スプーフィング等）は厳禁。正規利用可能なエンドポイント（OpenCode Go `/inference/go/systemone/v1/systemone`、Vertex AI、Google 公式 API）のみを使用する。
4. **コスト・無限ループガード**: すべての実機実験スクリプトは `--dry-run` と `max_api_calls` 上限・429 指数バックオフ上限を持ち、本実験実行前に必ず推定コール数・トークン・所要時間・概算金額を提示してユーザー承認を得る。
5. **設定の外部化と秘密保護**: API キーやローカルパスはコードにハードコーディングせず環境変数 / `.env` で管理する。`docs/internal_*`、`.env`、API キーは絶対に公開コミットへ含めない。
6. **統計的誠実性と後方互換**: 事前登録にない指標の後出しや都合の良い除外を禁止し、負けた条件もそのまま論文へ書く。既存テスト（`unittest` 143 件 + `pytest` 6 件）と CI（`ruff --select E9,F` + `mypy`）の全件通過を常に維持する。
