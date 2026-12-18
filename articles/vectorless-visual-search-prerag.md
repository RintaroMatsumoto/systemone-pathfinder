---
title: "v1.0で全仮説「不支持」→v1.1で2仮説が逆転: 視覚AI探索・仕訳・Pre-RAG実験の正直な記録（Paper 5）"
emoji: "🔎"
type: "tech"
topics: ["AI", "マルチモーダル", "RAG", "LLM", "Python"]
published: true
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

グラフ・フロー図・UI スクショ・スキャン帳票が混ざったフォルダを、Vector DB なしで直接探索し、散らかった画像を Open-Set 仕訳し、マルチモーダル RAG 投入前に旧版・ノイズ・機密を掃除できるか――。

Paper 5 では `gemini-decision-2`（出力トークン 0 のマルチモーダル System 1 判定モデル）を使った 3 機能（Vectorless 視覚文書木探索・Open-Set 視覚仕訳・視覚 Pre-RAG）を `systemone-pathfinder v0.6.0`（当時）に実装し、事前登録プロトコルで 4 つの本実験（Exp V1–V4）を走らせました。

結論から正直に書きます。**事前登録した 4 つの確認的主検定（C1〜C4）は、Holm 補正後に 1 本も有意水準（p < 0.05）に届きませんでした。** ただしこのうち 2 仮説は、2026-12-17 の v1.1 追補で独立 dev 校正により支持へ転じています（詳細は「追記」節）。

それでも、この実験で初めて一次データとして露呈した **「マルチモーダル検索・仕訳・RAG を現場に持ち込むと必ず踏む 4 つの落とし穴」** は、誇張だらけの成功事例よりよほど実用価値があります。勝ち・負け・破綻境界をすべてそのまま公開します。

## 結論ファースト（TL;DR）

- **v1.0 の事前登録 4 検定（C1〜C4）は Holm 補正後にすべて not supported**。誇張せず一次データのまま公開
- それでも実務上重要な 4 つの知見が出ました：**混合 Embedding の視覚 R@1 0%**（モダリティギャップ）、**Visual Pre-RAG で旧版ヒット 100% → 0%・DB 64 → 10 件**、**未校正の視覚 Open-Set 仕訳は ID を過剰棄却（正しい処理率 48.9%）**、低解像度・回転などの破綻境界
- **v1.1 追試で 2 仮説が逆転**（2026-12-17 追記）: 独立 dev 校正により視覚仕訳 **100% vs Embedding 66.7%**、視覚探索 **R@1 83.3% vs OCR 41.7%**、改訂 SPRT は視覚 R@1 83.3% を維持しつつ負例平均コール **22.88 → 10.75**
- v1.1 でも **微小 1 桁改訂の境界は未確認**、`gpt-6-luna-decision` は **1024 px 単一画像のみ条件付き受理**（512 px 画像・2 頁 PDF は不可）

## 1. 事前登録 4 検定（C1〜C4）の最終結果（v1.0 時点）

Paper 4 の全メディアおよび Stage 0 フィクスチャと SHA-256 交差 0 を確認した合成データで、2,405 コール（list-price 概算 0.455 USD、Vertex 課金対象 0.361 USD）を計測しました。

| 確認的主検定 | 比較内容 | 結果（ヒット数） | 生 p | Holm 補正後 p | 判定 |
| :--- | :--- | :--- | ---: | ---: | :--- |
| **C1** (Exp V1) | 視覚層 R@1: Proposed vs OCR+Text | 11/12 (91.7%) vs 7/12 (58.3%) | 0.1250 | 0.5000 | **not supported** |
| **C2** (Exp V2) | VLM QA 正答: Visual Pre-RAG vs Naive | 16/16 (100.0%) vs 15/16 (93.8%) | 1.0000 | 1.0000 | **not supported** |
| **C3** (Exp V3) | 視覚仕訳 正しい処理率: Proposed vs Embedding NN | 22/45 (48.9%) vs 30/45 (66.7%) | 0.2559 | 0.7676 | **not supported** |
| **C4** (Exp V4) | 劣化境界（<512px/極小文字/回転）: 対照 vs 劣化 | 12/12 (100.0%) vs 12/12 (100.0%) | 1.0000 | 1.0000 | **not supported** |

## 2. それでも現場で絶対に知っておくべき 4 つの実測知見

### 知見 ①: テキスト＋画像の混合インデックスでは Multimodal Embedding が「モダリティギャップ」で視覚 0% になる（Exp V1）

150 ファイル（視覚 60：PNG 40 / PDF 20、クリーンテキスト 90）のフォルダ木に対する 32 クエリ（視覚 12・テキスト 12・負例 8）の結果です。

| 条件 | 視覚層 R@1 | テキスト層 R@1 | 負例棄却率 | 平均コール（視覚） |
| :--- | ---: | ---: | ---: | ---: |
| **Proposed Visual System 1** | **91.7%** | 58.3% | 100.0% | 28.92 |
| OCR + Text System 1 | 58.3% | **66.7%** | 100.0% | 28.50 |
| Multimodal Embedding RAG (`gemini-embedding-2`) | **0.0%** | **100.0%** | 0.0% | 1.00 |
| VLM Direct (`gemini-3.8-flash` コンタクトシート) | 50.0% | 50.0% | 100.0% | 1.00 |
| VLM Direct 安価対照 (`gemini-3.5-flash-lite`) | 91.7% | n/a | n/a | 1.00 |
| **Proposed + SPRT（早期打ち切り）** | **8.3%** | n/a | 100.0% | 6.58 |

ここで 3 つの重要事実がはっきり出ました。

1. **Multimodal Embedding のモダリティギャップ**: `gemini-embedding-2` は画像埋め込み自体に成功しているのに、テキストと画像が混在する単一インデックスへテキストクエリを投げると、**テキスト文書（`.md` / `README.md`、cos 約 0.75）が常に PNG より上位に割り込み、視覚ターゲットの Top-3 は 0/12（0.0%）** でした（テキスト層は 100.0%）。混合コーパスを単一コサイン空間で引く危うさが直撃しています。
2. **クリーンテキスト層では OCR/テキストが勝つ（事前宣言 N1 該当）**: テキスト層 R@1 は OCR+Text 66.7% vs Proposed 58.3%。綺麗なテキストがある資料をわざわざ視覚モデルで探す理由はありません。
3. **保守的な SPRT 早期打ち切りは視覚正例 Recall を破壊する**: 負例コールは 23 → 6 に激減した一方、正例の視覚層 R@1 が **91.7% → 8.3%**（McNemar p = 0.0020）へ崩壊しました。テキスト探索と同じ SPRT パラメータを視覚探索へそのまま流用しては危険です。

### 知見 ②: Visual Pre-RAG は旧版ヒットを 100% → 0%、DB を 64 → 10 件へ削減（ただし OCR クラスタリングは破綻）（Exp V2）

64 枚の視覚スライド（10 トピック × 4 改訂版、完全重複 8、ノイズ 8、機密 8）に対する 16 問の End-to-End VLM QA 結果です。

| 条件 | VLM QA 正答率 | 旧版ヒット率 | DB 登録数 | キュレーション呼出 |
| :--- | ---: | ---: | ---: | ---: |
| Naive RAG（未浄化） | 93.8% (15/16) | **100.0%** | 64 | 0 |
| OCR-Cleaned RAG | **6.2%** (1/16) | 0.0% | **1** | 13 |
| **Proposed Visual Pre-RAG** | **100.0%** (16/16) | **0.0%** | **10** | 56 |

- `gemini-3.8-flash` が優秀だったため未浄化 Naive RAG でも 15/16 正解し、QA 正答率の主検定 C2 は非有意（p = 1.0）でした。
- 一方で副指標を見ると、Visual Pre-RAG は **旧版ヒット率を 100.0% → 0.0%**（探索的 McNemar p = 3.1 × 10⁻⁵）、**インデックス件数を 64 → 10 件（-84.4%）** に削減しています。
- 逆に OCR テキストだけで bi-gram クラスタリングした OCR-Cleaned RAG は、全トピックが 1 クラスタへ誤併合され最新版 9 件が消滅（DB 1 件・QA 6.2%）。視覚文書の重複・改訂整理を粗い OCR テキストだけで済ませる危うさが出ました。

### 知見 ③: テキスト用閾値のままの視覚 Open-Set 仕訳は ID を過剰棄却する（Exp V3 の明確な負け）

45 アイテム（ID 30 / OOD 15）の仕訳結果です。

| 条件 | 正しい処理率 | ID 正答率 | OOD 誤配置率 |
| :--- | ---: | ---: | ---: |
| Embedding NN（Closed-Set） | 66.7% (30/45) | 100.0% | **100.0%** |
| OCR + Text DecisionFiler | **100.0%** (45/45) | 100.0% | **0.0%** |
| **Proposed Visual DecisionFiler** | **48.9%** (22/45) | **23.3%** | **0.0%** |

Embedding NN は Closed-Set の構造上 OOD（個人写真・ミーム・機密スクショ）を 15/15 すべて社内フォルダへ誤配置しました。一方、Proposed Visual DecisionFiler は OOD を 0.0% に抑えたものの、**ID アイテム 30 件中 23 件も「該当なし」と過剰棄却**してしまいました。Paper 2 でテキスト用に合わせた所属判定閾値（τ_accept = 0.60, τ_reject = 0.40）はマルチモーダル確率にそのまま転用できず、視覚別の再校正が必須です。

### 知見 ④: 破綻境界・クロスベンダーの正直な限界（Exp V4）

- **Boundary 1（低解像度・極小文字・回転）**: null 平均確率は 0.943 → 0.774 へ低下したものの二値正答は 12/12 維持（C4 p = 1.0）。製品パスでは 512 px 未満 PNG を送信前に `skipped_low_resolution` として安全除外しています。
- **Boundary 2（1 桁数値差分改訂）**: 対称評価 100% だったが、生成したスライドのフッターに `OLD` / `NEW` の明示語が入っていたため課題が易しすぎ、意図した破綻境界（N2）は未確認として正直に開示しました。
- **Boundary 3（厳格プライバシー）**: クラウド Decider 設定で `strict_privacy` を使うと **20/20 遮断・外部送信 0・自動処理被覆率 0%** で確実に fail-closed します（ローカル OCR は可視機密マーカー 10/10 検出・誤検出 0）。
- **クロスベンダー (`gpt-6-luna-decision`)**: OpenCode Go 上の視覚クエリ **8/8 すべてで API エラー**（HTTP 400 / 入力 715–719 tok の `MediaTokenAssertionError`）となり測定不能。外部妥当性は未検証のまま開示しています。
- **反復レイテンシ中央値（n=20/層・エラー 0）**: `gemini-decision-2`（画像）**601.8 ms** (IQR 208.2) vs Vertex `gemini-3.8-flash` **2,265.3 ms** (IQR 667.5) vs `gemini-embedding-2` **866.0 ms** (IQR 148.1)。

## 3. `systemone-pathfinder v0.6.0` の安全な使い方

今回の検証を反映し、PyPI へ公開した `v0.6.0`（Python 3.10+ 標準ライブラリのみ）では安全側デフォルトを維持しつつ、マルチモーダル Decider 利用時のみネイティブ視覚対応を有効化できます。

```bash
pip install -U systemone-pathfinder

# 現在のモデル能力・4 象限・Native Vision v0.6.0 対応状況を一括診断
sys1 doctor --caller-modalities text,image,pdf

# 当時 v0.6.0 の統合 MCP サーバー（17 ツール: search_tree / sort_documents / triage_files / curate_for_rag が include_media="auto" 対応）
sys1 mcp --profiles all
```

- `include_media="false"`（既定）: 従来どおりテキスト専用で動作し、非テキストファイルは `skipped_media` として明示報告。
- `include_media="auto"`: マルチモーダル Decider（`gemini-decision-2` 等）のときだけ PNG（長辺 512 px 以上）/ PDF をネイティブ評価。テキスト専用モデル（`strands-decider-e2b` 等）のときは画像を直接送らず安全にテキスト専用へフォールバック。

## 追記: Paper 5 v1.1 で何が覆ったか（2026-12-17）

v1.0 の負け結果を受けて、独立 dev セットで閾値を校正してから未見テストへ適用する追補実験（R1–R4）を事前登録の上で実施しました。

| 追補 | 内容 | 結果 |
| :--- | :--- | :--- |
| **R1** | 独立 dev 30 件で視覚 Open-Set 閾値を校正（τ_accept = 0.95, τ_reject = 0.05） | 新規 60 件で **100%**（ID 40/40・OOD 誤配置 0/20）vs Embedding NN **66.7%**。C3' supported（Holm p = 7.6 × 10⁻⁶） |
| **R2** | `OLD`/`NEW` 等の語を完全除去した微小 1 桁改訂 20 ペア | 語彙リーク 0、対称正答率 100%。ただし境界未確認（帰無仮説を棄却できず）と正直に報告 |
| **R3** | 76 クエリ（視覚 36・テキスト 24・負例 16）・改訂 SPRT | 視覚 R@1 **83.3% vs OCR 41.7%**（C1' supported, Holm p = 0.0008）。SPRT は視覚 R@1 を維持し負例コール **22.88 → 10.75**（C_SPRT' supported）。テキスト層は 16/24 → 14/24 に低下した点も開示 |
| **R4** | `gpt-6-luna-decision` の視覚入力 6 プローブ | text-only と **1024 px 単一画像のみ受理**。512 px 画像は 1,000 トークン未満、2 頁 PDF は HTTP 400。混在メディア探索アームは 8/8 エラー |

詳細は **Paper 5 v1.1 プレプリント**: https://doi.org/10.5281/zenodo.25331879 （コンセプト DOI: https://doi.org/10.5281/zenodo.25317402）およびベンチマーク報告 `docs/30b_paper5_v11_benchmark_report.md` を参照してください。

## まとめ: v1.0 の宿題は v1.1 でどうなったか

4 つの確認的仮説がすべて統計的に不支持だった実験を、隠さず v1.0 プレプリントとして公開しました。そこから立てた宿題は、v1.1 追補（R1–R4）で次のように決着しています：

1. **Exp V3 視覚 Open-Set 仕訳の閾値再校正**（ID 過剰棄却 23.3% の解消）→ **R1**: 独立 dev 30 件で校正しただけで未見 60 件が **100%**（Embedding NN 66.7%）、C3' supported
2. **Boundary 2 の純粋な 1 桁差分刺激**（`OLD`/`NEW` 語を完全除去した再測定）→ **R2**: 語彙リーク 0・対称正答率 100% だったが、境界は未確認のまま正直に保留
3. **Exp V1 の標本拡張と SPRT 視覚用再設計**（正例 Recall を壊さない停止則）→ **R3**: 視覚層 R@1 **83.3% vs OCR+Text 41.7%**（C1' supported）、改訂 SPRT は視覚 R@1 を維持し負例コール **22.88 → 10.75**（C_SPRT' supported）

さらに **R4** で `gpt-6-luna-decision` の視覚入力制約（1,024 px 単一画像のみ条件付き受理）を特定しました。その先に **Paper 6（コンピュータ操作エージェントのスクショ・動画キーフレーム記憶整理）** へ進んでいます。

---

- GitHub（実装・全一次 JSON・監査ログ・再現手順）: https://github.com/RintaroMatsumoto/systemone-pathfinder
- PyPI（現行 `v0.8.0`・外部依存ゼロ）: https://pypi.org/project/systemone-pathfinder/0.8.0/ （本稿執筆時は `v0.6.0`）
- Paper 5 プレプリント v1.0（Zenodo DOI）: https://doi.org/10.5281/zenodo.25317403
- Paper 5 改訂版 v1.1（Zenodo DOI）: https://doi.org/10.5281/zenodo.25331879（コンセプト DOI: https://doi.org/10.5281/zenodo.25317402）
- シリーズ既刊（Zenodo コンセプト DOI）: Paper 1 https://doi.org/10.5281/zenodo.24972909 / Paper 2 https://doi.org/10.5281/zenodo.25001970 / Paper 3 https://doi.org/10.5281/zenodo.25267409 / Paper 4 https://doi.org/10.5281/zenodo.25314795
