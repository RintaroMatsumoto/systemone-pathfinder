---
title: "画像を縮小してもトークンは減らなかった: 較正済みマルチモーダル承認ゲート（Paper 4）で分かった「効く仕組み」と「正直な負け」"
emoji: "🛡️"
type: "tech"
topics: ["AI", "LLM", "マルチモーダル", "Python", "エージェント"]
published: true
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

添付画像・PDF・音声を含む申請書や設計変更を AI に審査させるとき、「安い視覚判定モデルで前段をさばき、怪しい案件だけ高精度 VLM にエスカレーションしつつ、誤承認率（FAR）を数理的に抑えられるか？」を事前登録プロトコルで検証した記録（Paper 4）です。

うまくいった仕組みだけでなく、**パイロット段階で撤回した仮説**や、**本実験で有意差がつかなかった（あるいは負けた）条件**、**破綻境界**まで一次データのまままとめます。

## 最初に撤回した仮説: 画像を小さくしてもトークンは減らない

当初は「まず低解像度サムネイル（64〜256 px）で安く判定し、必要な案件だけ高解像度へ上げる（Progressive Resolution）」ことで入力トークンを削れると考えていました。

Stage 0 パイロット（合成メディア 29 件・70 コール）で `gemini-decision-2`（出力トークン 0 のマルチモーダル System 1 判定モデル）を実測したところ、結果は真逆でした。

| 解像度（長辺） | 入力トークン数（合計） | 内訳（Google Direct 実測） | 正答率 |
| :--- | ---: | :--- | ---: |
| 64 px | **1,573** | text 509 + image **1,064** | 69.2% |
| 256 px | **1,573** | text 509 + image **1,064** | 95.0% |
| 512 px / 1,024 px / 1,536 px | **1,573** | text 509 + image **1,064** | **100.0%** |

画像は解像度にかかわらず **1,064 トークン固定** で、縮小してもトークンは 1 つも減らず、精度だけが 69.2% まで落ちます。そこで画素縮小の節約仮説はそのまま撤回し、次のように設計を切り戻しました。

- **512 px 以上**を視覚認識の最低解像度下限にする（未満は Layer 1 で `DEFER`）
- 複数ページ文書は PNG（1,064 tok/枚）ではなく **PDF 直入力（約 573 tok/頁）** を既定にする
- テキスト層と視覚のコスト比（652 tok vs 1,573 tok, $\alpha_{\text{mod}} = 2.412$）から、**テキスト前段→曖昧・押印/図表案件のみ視覚昇格**（昇格率 $q < 0.585$ で確実に節約）へ再定義する
- **共有メディアへの $M$ 問一括バッチ**: 同じ 1 枚の画像に $M=50$ 問のチェックリストを投げたとき、`gemini-decision-2` は出力 0 トークン・正答率 **100%**（概算 0.000353 USD）を維持した一方、安価 VLM（`gemini-3.5-flash-lite`）は $M=30/50$ で **96.7% / 94.0%** に低下し、高精度 VLM（`gemini-3.8-flash`）は 100% だが約 9.2 倍高価（0.003256 USD）でした。高 $M$ バッチでは判定モデルがコスト・精度でパレート優位になります

## 作ったもの: 4 層承認ゲートと Trust Certificate（`sys1-gate`）

Python 3.10+ 標準ライブラリのみで動く独立パッケージ `src/systemone_gate/` と CLI / 4 ツール MCP サーバー（`sys1-gate`）を実装しました。

1. **Layer 1（決定論ガード・0 ms・0 USD）**: 必須項目欠損、SHA-256 重複/機密ブロックリスト、512 px 未満の遮断。単独では決して `APPROVE` しない
2. **Layer 1.5（較正済みマルチモーダル System 1）**: `gemini-decision-2` がチェックリスト全問の失敗確率を一括返却し、リスクスコア $s(x) = \max_j p_j^{\text{fail}}(x)$ と OOD フラグを算出（画像/PDF 呼出し時は `input_tokens >= 1000` を強制検証）
3. **Layer 2（高精度 VLM エスカレーション）**: OOD・曖昧帯・高リスク・理由生成が必要な案件だけ Vertex `gemini-3.8-flash` へ昇格（パース失敗時は `DEFER` に fail-closed）
4. **Layer 3（非対称 Conformal Risk Control ＋ 成熟度 L0–L3 ＋ 自動降格）**:
   - 較正データ $n \ge n_{\min}(\alpha) = \lceil 1/\alpha \rceil - 1$（$\alpha=0.05$ で 19 件、$\alpha=0.01$ で 99 件）から有限サンプルで $\Pr(Y=1 \wedge \text{APPROVE}) \le \alpha$ を満たす閾値 $\hat\lambda$ を算出。標本不足は昇格拒否
   - 抜き打ち監査ストリームに Beta-Density / Bernoulli SPRT を常時走らせ、規程改定ドリフトを検知したら即座に **L2/L3 → L1 Shadow（自動承認停止）** へ降格
   - 全判定に **Trust Certificate（信頼カルテ JSON）** を付与し、`strict_privacy` モードではローカル OCR＋ローカル 2B（`strands-decider-e2b`、画像は直投げせずテキストのみ）で遮断、不通時は fail-closed で外部送信 0 を守る

## 本実験（N=200）の結果: 正直な勝ちと負け

Stage 0 とは SHA-256 交差 0 の新規合成データ 200 件（較正 100 / テスト 100、6 クラス不均衡、PNG/1–4p PDF/WAV、clean/mild/hard 劣化＋512 px 未満 30 件）で事前登録済みの 4 条件＋アブレーションを走らせました。

### 1. Exp G1（静的審査・test N=100）: 点推定では勝てなかった

| 条件（$\alpha=0.05$） | FAR [95% CI] | Coverage | SADR | Accuracy | $\kappa$ | ECE |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| OCR + Text Decision | 4.0% [1.1%, 9.9%] | 88.0% | 80.0% | 92.0% | 0.833 | 0.2023 |
| Embedding RAG + VLM | 4.0% [1.1%, 9.9%] | 87.0% | 79.0% | 91.0% | 0.813 | 0.0636 |
| VLM Direct (No Gate) | 4.0% [1.1%, 9.9%] | 88.0% | 80.0% | 92.0% | 0.833 | 0.0591 |
| **Proposed Hybrid** | **4.0% [1.1%, 9.9%]** | **83.0%** | **77.0%** | **89.0%** | **0.854** | **0.0716** |
| A1: Conformal なし（生閾値） | 4.0% [1.1%, 9.9%] | 85.0% | 79.0% | 91.0% | 0.873 | 0.0716 |
| A2: Naive RAG（未クレンジング） | 4.0% [1.1%, 9.9%] | 83.0% | 76.0% | 88.0% | 0.833 | 0.1163 |

正直に書きます。**静的ベンチマークの点推定では、提案手法は VLM Direct や OCR+Text に勝っていません。**

- 確認的主検定 C1（vs VLM Direct の SADR）は $p = 0.375$、C2（vs OCR+Text の精度）も $p = 0.375$ で有意差なし（点推定は提案側がやや低い）
- Conformal 補正を外した生閾値 A1 の方が精度 91% / SADR 79% とわずかに上。有限サンプル保証のために較正側で保守的にマージンを取るコスト（coverage 低下）がそのまま見えました
- また test $N=100$ では 4/100 でも Clopper–Pearson 95% 上界が 9.9% になるため、テスト点推定だけでは $\alpha=0.05$ を経験証明できず、保証の根拠は較正側の Conformal 契約にあります

### 2. Exp G2（根拠クレンジング＆機密境界）: クレンジング差は出ず、fail-closed の重みが出た

- **根拠クレンジング（Prop 4 不支持）**: Naive RAG ではテスト案件の 97%（$\pi=0.97$）に旧版・ノイズ・機密の汚染根拠が混入しましたが、誤承認率は Naive / Curated とも 4.0%（C3 $p=1.0$）。本データのチェックリストが検索スニペットの汚染に鈍感だったため、因果下界仮説 H3 は不支持でした
- **3 層プライバシー境界**: 実行環境からローカル `e2b` が不通だったため、`strict_privacy` モードは設計どおり **fail-closed** となり、テスト・機密プローブ 40 件とも外部送信 **0 件**（全件ローカル DEFER、coverage 0%）を守りました。一方、比較のためローカル OCR マーカーのみで通す診断アーム（テスト `confidential_ood` の DEFER にはマニフェストラベルを使用した参考値）を測ると、OCR が可視マーカーを見落とした **プローブ 20/40 件（PNG 全件）が外部へ漏洩見込み** となりました。「ローカル審判が落ちたら止める」以外の選択肢がないことがはっきり出ました

### 3. Exp G3（規程改定ドリフト＆自動降格）: 明確な勝ちと、変化点特定の失敗

160 件の連続ストリームの途中で規程を改定し（$\tau^*=80$）、25% を抜き打ち監査に回した結果です。

- **SPRT 自動降格（H4 支持）**: 降格なしでは改定後に **80 件** すべて誤承認されたのに対し、Beta-Density / Bernoulli SPRT による自動降格は改定後の誤承認を **28 件** まで圧縮しました（McNemar $p = 4.4\times 10^{-16}$、Holm 補正 $1.8\times 10^{-15}$、検知遅延 28 件、最終成熟度 L1）
- **`transition` Bisect（負の結果）**: 合成オラクルの Exp G0 では正確に $\tau^*=80$ を特定できた $O(\log N)$ 二分探索が、実モデルのノイズの乗った G3 応答では **$\hat\tau = 54$（誤差 26、16 クエリ、信頼度 0.011）** と失敗しました。ノイズの大きい VLM 判定に対するそのままの適用は境界外です

### 4. Exp G4（破綻境界）・クロスベンダー・レイテンシ・運用監査

- **破綻境界 3 点**: 根拠不在 30 件は **0/30 自動承認・30 件全 DEFER・オラクル呼出 0 回**。小サンプル掃引は $n < n_{\min}$ をすべて拒否（$\alpha=0.01, n=50$ で fail-closed）。20 件ごとの高頻度シフトでは **6/6 区間すべてで $\alpha$ を超過** し交換可能性の崩壊を確認（なお segment 0 の `shift=0` 時点でも凍結 G1 閾値と合成 G4 分布の不一致により FAR 0.40 でした）
- **クロスベンダー（探索的, test n=30）**: OpenCode Go 上の `gpt-6-luna-decision` は精度 **93.3%** / FAR **6.67%** で、内部基準 `gemini-decision-2` と同一成績・行動一致率 **93.3%**。単一ベンダー固有の挙動ではない感触を得ました（小標本のため同等性の証明ではない）
- **反復レイテンシ（20 件 × 5 回 = n=100/層、エラー 0）**: Decision 2 中央値 **1,662 ms** (IQR 1,010) vs Vertex `gemini-3.8-flash` **3,831 ms** (IQR 1,983) vs `gemini-embedding-2` **521 ms** (IQR 164)
- **透明な実行監査**: 初回実行はクライアントの HTTP `User-Agent` 欠落により OpenCode Go が 967 件すべて HTTP 403 で弾かれ無効化しました。修正後の有効集計は **1,807 コール・概算 list-price 1.11 USD（エラー 0）**、無効分を含む累計 Vertex 概算は 3.10 USD としてレポート・論文に全開示しています

## 最小の使い方（`sys1-gate` CLI / MCP）

書き込み系（`shadow` / `teach` / `sleep`）はすべて **既定 dry-run** で、`--apply` を付けたときだけジャーナル付きで書き込み、`undo` で巻き戻せます。

```powershell
# 1 案件を評価して Trust Certificate 付き JSON を返す（読み取り専用）
sys1-gate evaluate --bundle ./bundle.json --request ./request.json --answers ./answers.json --json

# バンドルの較正・成熟度・根拠サマリを確認
sys1-gate trust-report --bundle ./bundle.json --json

# 人間の一言理由付き赤入れ（既定 dry-run、--apply で記録、undo で巻戻し）
sys1-gate teach --store ./store --text "押印必須" --rationale "押印なしは否認" --source reviewer-1 --json
sys1-gate teach --store ./store --text "押印必須" --rationale "押印なしは否認" --source reviewer-1 --apply --json
sys1-gate undo --store ./store --json

# 4 ツール MCP サーバー（gate_evaluate / gate_teach / gate_trust_report / gate_undo）
sys1-gate mcp
```

## まとめ

マルチモーダル承認ゲートは「魔法のように精度を上げる銀の弾丸」ではありませんでした。静的テストの点推定では VLM 直接呼出しにわずかに譲り、根拠クレンジングの差も本データでは観測できず、実モデルでの `transition` Bisect も崩れました。

一方で、**高 $M$ バッチのコスト・精度パレート優位**、**根拠不在・較正不足・ローカル不通に対する徹底した fail-closed**、そして **規程改定ドリフト発生時に誤承認を 80 → 28 へ止める SPRT 自動降格** は、プロンプトラッパーには作れない実運用上の安全弁として明確に機能しました。次は、このマルチモーダル基盤をそのまま転用した **Paper 5（Vectorless Visual Document Search）** へ進みます。

---

- GitHub（実装・全実験 JSON・再現手順）: https://github.com/RintaroMatsumoto/systemone-pathfinder
- Paper 4 プレプリント（Zenodo DOI）: https://doi.org/10.5281/zenodo.25314796（コンセプト DOI: https://doi.org/10.5281/zenodo.25314795）
- 関連論文コンセプト DOI: Paper 1 https://doi.org/10.5281/zenodo.24972909 / Paper 2 https://doi.org/10.5281/zenodo.25001970 / Paper 3 https://doi.org/10.5281/zenodo.25267409
