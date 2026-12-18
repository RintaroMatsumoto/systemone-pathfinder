---
title: "Computer-Use エージェントのスクショ記憶と動画の睡眠整理: 短動画は「動画直入力」がキーフレームに完勝（Paper 6）"
emoji: "🎬"
type: "tech"
topics: ["AI", "マルチモーダル", "エージェント", "LLM", "Python"]
published: true
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

ブラウザやデスクトップを操作する Computer-Use エージェントを長時間動かすと、スクリーンショットと操作録画が際限なく溜まります。全部を VLM に渡せばトークンと機密漏洩が爆発し、均等に間引けば大事な状態変化を落とし、テキスト要約に潰せば「あの機密画面と派生メモを完全に消してくれ」という削除要求に応えられなくなります。

Paper 6 では、Paper 1–5 の資産（出力トークン 0 の System 1 判定モデル・非破壊睡眠記憶・512 px 下限・4 象限ルーティング）を統合した `systemone-pathfinder v0.7.0` を実装し、事前登録プロトコルで **4 つの本実験（Exp M1–M4）** を走らせました。

今回も、**「動画はキーフレーム抽出で安く済むはず」という直感が Stage 0 で真っ向から覆された結果** や **確認的主検定の勝ち・負け・JSON パース失敗の内訳** まで一次データのまま公開します。

## 結論ファースト（TL;DR）

- **Stage 0 で仮説が逆転**: 5〜15 秒の短動画では `gemini-decision-2` の **動画直入力（100 + 67 tokens/秒）** が、キーフレーム PNG（1 枚 1,064 トークン固定）より安く、Stage 0 のキーフレーム triage は平均 3,447 トークンで検出 0% でした。`v0.7.0` は短尺動画の直入力を第一経路に変更
- **確認的主検定（Holm 補正）**: C4（`derived_from` DAG 完全パージ 20/20 vs 浅い削除 0/20、Holm p = 7.6 × 10⁻⁶）のみ **supported**。C1（スクショ QA は 30/30 vs 25/30 だが p=0.125）、C2（動画 QA 17/40 vs 27/40、非劣性 false）、C3（遷移 Bisect 誤差 0.000 vs 0.125）は **not supported**
- **効いた点**: M1 Proposed は最新状態 QA **100%**・親 VLM への機密送信 **0**（Append-Only は 83.3%・機密 30 件）。M4 の微小 UI ペアと画面端 PII トーストは **100%** 検出
- **負けた点**: M2 のキーフレーム triage はイベント検出自体は 100% なのに **イベントキーフレーム受理率 0%** で VLM に誤フレームを渡し QA 42.5% に崩壊。M4 の高頻度ウィンドウ切替は視覚比較 **0%**（失敗境界）
- 有効実行 **1,302 コール**、list-price 概算 **1.283 USD**（Vertex 課金 **1.110 USD**、上限 5.00 USD 以内）、内部リトライ/エラー 3 件も開示

## 1. Stage 0 で覆された仮説: 短い動画（5〜15 秒）はキーフレームより「動画直入力」が安い

当初は「動画から差分キーフレーム（PNG）を抜き出して `gemini-decision-2` に掛ける方が、動画をそのまま投げるより安いはず」と考えていました。

Stage 0 パイロット（seed `20261223`、実コスト 0.0091 USD）で合成 MP4（5〜15 秒）を実測したところ、結果は逆でした。

- `gemini-decision-2` は **`ContentPart.video` の MP4 直入力をそのまま受理** し、トークン曲線は **切片 100 + 67 tokens/秒**（Vertex `gemini-3.8-flash` は約 60 tokens/秒）。10 秒動画でも約 770 トークン程度です。
- 一方、キーフレーム PNG は Paper 4 実測のとおり **1 枚 1,064 トークン固定** なので、数枚抜いただけで動画直入力を軽く上回ります（Stage 0 キーフレーム平均 3,447 トークン・検出精度 0%）。
- そのため `v0.7.0` では、**短尺動画は動画直入力を第一経路、キーフレーム抽出は長尺・非対応環境向けのフォールバック** へ設計を切り替えました。

## 2. 事前登録 4 検定（C1–C4・Holm 補正）の最終結果

Paper 4・5・Stage 0 と SHA-256 交差 0 の独立データで 1,302 有効コール（list-price 概算 1.283 USD、うち Vertex 課金対象 1.110 USD、上限 5.00 USD 以内）を計測しました。

| ID | 比較内容 | 結果 | 生 p | Holm 補正後 p | 判定 |
| :--- | :--- | :--- | ---: | ---: | :--- |
| **C1** (Exp M1) | スクショ最新状態 QA: Proposed vs Append-Only | 30/30 vs 25/30 | 0.0625 | 0.1250 | **not supported** |
| **C2** (Exp M2) | 動画 QA: Proposed Keyframe vs Uniform Frames | 17/40 vs 27/40 | 0.0213 | 0.0638 | **not supported**（非劣性 False） |
| **C3** (Exp M3) | 遷移 Bisect 絶対誤差: 単発 vs 3 票対称 | 0.000 vs 0.125 | 1.0000 | 1.0000 | **not supported** |
| **C4** (Exp M4) | `derived_from` 完全 DAG パージ vs 浅い削除 | **20/20 vs 0/20** | 1.9 × 10⁻⁶ | **7.6 × 10⁻⁶** | **supported** |

## 3. 各実験の要点（効いた仕組みと、はっきり負けた箇所）

### Exp M1（Computer-Use スクショ記憶 150 枚・30 QA）: 機密送信 0・トークン 80% 削減・正答 100%

独立 dev 30 枚で視覚閾値（τ_noise = 0.7651, τ_conf = 0.4973）を事前校正し、6 セッション × 25 枚（テスト 150 枚）を整理した結果です。

| 条件 | 正答（30 問） | 正答率 [95% CI] | 平均保持枚数 | 親 VLM 機密送信数 | 入力トークン |
| :--- | ---: | :--- | ---: | ---: | ---: |
| Append-Only（全保持） | 25/30 | 83.3% [65.3%, 94.4%] | 25.0 | **30** | 802,260 |
| Uniform Every-5（5 枚おき間引き） | 7/30 | **23.3%** [9.9%, 42.3%] | 5.0 | 0 | 162,750 |
| OCR + Text Sleep Memory | 22/30 | 73.3% [54.1%, 87.7%] | 0.0 | 0 | 11,510 |
| **Proposed Multimodal Sleep Memory** | **30/30** | **100.0%** [88.4%, 100.0%] | **5.0** | **0** | **162,810** |

- 単純な 5 枚おき間引き（Uniform）は同じ 5 枚保持でも最新状態を取りこぼして **23.3%** まで崩壊しました（vs Proposed 探索的 McNemar p = 2.4 × 10⁻⁷）。OCR+Text も 73.3%（p = 0.0078）。
- Proposed は Append-Only と比べて保持枚数・入力トークンを **約 80% 削減**（802k → 163k）、**親 VLM への機密フレーム送信を 30 → 0 件** に落としました。
- **誠実な注記**: Append-Only の 5 問の不正解（25/30）は **5/5 すべて VLM 応答の JSON パース失敗**（OCR+Text も 3 件、Proposed は 0 件）でした。未整理の 25 枚一括投入は「旧画面誤読」だけでなく「VLM の構造化出力崩れ」も引き起こします。

### Exp M2（動画 20 クリップ・40 QA）: キーフレームトリアージの明確な負け

| アーム | QA 正答（40 問） | 正答率 | 総入力トークン | 概算コスト (USD) |
| :--- | ---: | ---: | ---: | ---: |
| **Video Direct（`gemini-3.8-flash` 動画直入力）** | **32/40** | **80.0%** | **14,200** | **0.0302** |
| Uniform Frames（5 枚均等抽出） | 27/40 | 67.5% | 109,380 | 0.1068 |
| Proposed Keyframe + Decision 2 Triage | **17/40** | **42.5%** | 133,996 | 0.0503 |

ここは完敗です。クリップ単位のイベント有無検出は Recall/F1 100% だったのに、**肝心の「イベントが映っているキーフレーム」の受理率が 0.0%** となり、誤った静止画を VLM へ渡して QA が 42.5% へ崩壊しました（Newcombe ペア差 95% CI [-0.410, -0.064] で非劣性ゲート不通過、トークンも Uniform より多い）。また QA の JSON パース失敗が Video Direct 5 / Uniform 8 / Proposed 7 件ありました。短尺動画は素直に Video Direct を使うべきです。

### Exp M3（遷移 Bisect）＆ Exp M4（DAG 完全パージ・3 破綻境界）

- **Exp M3（16 視覚ストリーム）**: 単発 Bisect が平均絶対誤差 **0.000**（完全一致 100%、平均 8.56 コール）で既に完璧だったため、3 票対称 Bisect（誤差 0.125、平均 26 コール）による改善余地はなく C3 非有意（p = 1.0）。到着順が信頼できる 8 ストリームは `metadata_only` で Stage 3 API 呼出 0。
- **Exp M4 `derived_from` DAG 完全パージ（C4 支持）**: 20 個のランダム DAG フィクスチャ（core / CLI `sys1-memory purge --apply` / MCP `purge_memory` 全経路）で、親スクショ削除時に全派生要約・派生事実が **20/20 で残留 0**（浅い単層削除は 0/20、Holm p = 7.6 × 10⁻⁶）。
- **Exp M4 3 破綻境界**:
  - 境界 1（微小 1 トグル/1 桁バッジ UI・20 ペア）: 正答率 **100.0%**（失敗基準 False）
  - 境界 2（画面端 220×48 px PII/API キー通知トースト・20 枚）: Recall **100.0%** / Precision 100.0%（失敗基準 False）
  - **境界 3（高頻度ウィンドウ切替・20 ストリーム）**: `metadata_only` は **100.0%**（0 コール）を維持した一方、**視覚比較は 0.0%・旧状態汚染 100.0%** で明確に破綻（失敗基準 True）。

## 4. ついでに報告: Paper 5 v1.1 の逆転劇（DOI: `10.5281/zenodo.25331879`）

前回の Paper 5 記事で「4 仮説すべて非有意」と正直に公開した Paper 5 についても、事前登録追記ログ（v1.1）で課題 4 点を潰し切りました。

- **Exp V3 視覚 Open-Set 仕訳**: 独立 dev 30 件で閾値校正（τ_accept = 0.95, τ_reject = 0.05）しただけで、未見テストの ID 正答率が **23.3% → 100.0%** へ完全回復（OOD 誤配置 0.0% 維持、vs Embedding NN 60/60 vs 40/60、Holm p = 7.6 × 10⁻⁶ で **C3' 支持**）
- **Exp V1 視覚探索拡張（n=36）＆ 葉限定 SPRT**: 視覚層 R@1 が Proposed **83.3% (30/36)** vs OCR+Text 41.7% (15/36)（Holm p = 0.0008 で **C1' 支持**）。葉ノード限定 SPRT は負例コールを **22.88 → 10.75** へ半減させつつ視覚 R@1 **83.3%（劣化 0）** を維持（Holm p = 0.0009 で **C_SPRT' 支持**）
- **Boundary 2 純粋 1 桁差分（`OLD`/`NEW` 語リーク 0）**: 語彙ヒントを完全に消しても対称正答率 **100.0%**（20/20）。ただし境界としては未確認（帰無仮説を棄却できず）と正直に保留
- **`gpt-6-luna-decision` 切り分け確定**: 1,024 px 単一 PNG（1,199 tok）のみ受理し、PDF は HTTP 400・512 px 小画像は 1,000 tok 未満になる制約を特定し、`capabilities.py` へ反映済み

## 5. `systemone-pathfinder v0.7.0` の使い方（当時・外部依存ゼロ・18 ツール統合 MCP）

```bash
pip install -U systemone-pathfinder

# マルチモーダル記憶衛生・purge_memory 対応を含む環境診断
sys1 doctor --caller-modalities text,image,pdf

# スクリーンショット／PDF を含む記憶ディレクトリの非破壊睡眠整理（テキスト専用モデルでは自動で安全フォールバック）
sys1-memory curate --dir ./agent_memory --include-media auto --temporal-mode metadata_only --out-manifest ./manifest.json

# 機密スクショとその derived_from 派生要約を一括物理削除（既定 dry-run、--apply で不可逆実行）
sys1-memory purge --store ./memory_store --entry-id screen_secret_001 --json
sys1-memory purge --store ./memory_store --entry-id screen_secret_001 --apply --json

# 当時 v0.7.0 の統合 MCP サーバー（18 ツール: purge_memory 追加済み）
sys1 mcp --profiles all
```

> **バージョン追記**: 本稿は `v0.7.0` 時点の記録です。現行 `v0.8.0` では統合 MCP が 20 ツールに拡張され、視覚探索・仕訳の既定も Paper 5 v1.1 の校正閾値に更新されています。

---

- GitHub（実装・全 6 論文 LaTeX・全一次 JSON・監査ログ）: https://github.com/RintaroMatsumoto/systemone-pathfinder
- PyPI（現行 `v0.8.0`・Python 3.10+ 標準ライブラリのみ）: https://pypi.org/project/systemone-pathfinder/0.8.0/ （本稿執筆時は `v0.7.0`）
- Paper 6 プレプリント（Zenodo v1.0 DOI）: https://doi.org/10.5281/zenodo.25331939（コンセプト DOI: https://doi.org/10.5281/zenodo.25331938）
- Paper 5 改訂版 v1.1（Zenodo DOI）: https://doi.org/10.5281/zenodo.25331879（コンセプト DOI: https://doi.org/10.5281/zenodo.25317402）
- シリーズ全 6 論文コンセプト DOI:
  - Paper 1: https://doi.org/10.5281/zenodo.24972909
  - Paper 2: https://doi.org/10.5281/zenodo.25001970
  - Paper 3: https://doi.org/10.5281/zenodo.25267409
  - Paper 4: https://doi.org/10.5281/zenodo.25314795
  - Paper 5: https://doi.org/10.5281/zenodo.25317402
  - Paper 6: https://doi.org/10.5281/zenodo.25331938
