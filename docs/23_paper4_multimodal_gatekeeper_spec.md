# 23. Paper 4: Multimodal Calibrated Decision Gatekeeper 設計・数理仕様書（Rev.1・Stage 1 凍結版）

- **作成日**: 2026-12-17
- **状態**: **凍結（Stage 1 完了時点の一次仕様）**。Stage 2 実装・Stage 3 本実験・Stage 4 製品化は本書を仕様の基準とする。
- **位置づけ**: マスター計画書 [`22_multimodal_research_plan.md`](22_multimodal_research_plan.md) の Stage 1 成果物。評価面の凍結は [`24_paper4_eval_prereg.md`](24_paper4_eval_prereg.md) が担う。
- **一次データ根拠**: [`22b_multimodal_pilot_report.md`](22b_multimodal_pilot_report.md)（生成元: `experiments/p4_stage0_pilot_results.json`、Stage 0 seed = `20261216`）。
- **原案**: [`19_decision_gatekeeper_proposal.md`](19_decision_gatekeeper_proposal.md) / 仕様の流儀: [`17_sleep_memory_curation_spec.md`](17_sleep_memory_curation_spec.md) / [`18_sleep_memory_eval_prereg.md`](18_sleep_memory_eval_prereg.md)
- **既存確定 DOI**: Paper 1 `10.5281/zenodo.24972909` / Paper 2 Concept `10.5281/zenodo.25001970`（v3 `10.5281/zenodo.25267795`） / Paper 3 Concept `10.5281/zenodo.25267409`（v1 `10.5281/zenodo.25267410`）
- **変更規約**: 本書は凍結後、元の記述を削除しない。変更・撤回・追加は §9「追記ログ」に日付・理由・置換先を明記して追記する。

---

## 0. 目的・スコープ・記法

### 0.1 目的

複数モダリティ（テキスト・画像・PDF・音声）を含む申請・設計変更・規程文書に対して、**出力トークン 0 の較正済みマルチモーダル System 1（`gemini-decision-2`）** と **System 2 VLM（Vertex AI Gemini Flash 系）** を段階的に組み合わせ、**有限サンプルで保証された誤承認率上限（非対称 Conformal Risk Control）**、**段階的権限付与と自動降格（成熟度 `L0–L3` ＋ Beta-Density SPRT）**、および **機密外部送信 0 を保証する 3 層プライバシー境界** を備えた `Calibrated Multimodal Decision Gatekeeper` の設計・数理仕様を曖昧さゼロで定義する。

### 0.2 用語・記法

| 記号・用語 | 定義 |
| :--- | :--- |
| $x$ | 1 案件（テキスト申請＋添付メディア 1〜複数）。 |
| $M$ | 1 つの共有メディアに対して一括送信するチェック質問数。 |
| $T_{\text{txt}}$, $T_{\text{vis}}$, $T_{\text{pdf}}(p)$ | それぞれテキスト層入力、画像 1 枚を含む vision 入力、$p$ ページ PDF 直入力の入力トークン数（Stage 0 実測）。 |
| $\alpha$ | 誤承認（False Approval）の目標上限。本計画は主 $\alpha=0.05$、副 $\alpha=0.01$。 |
| $\text{APPROVE} / \text{REJECT} / \text{DEFER}$ | 自動承認／自動却下（または明確な否認）／人間エスカレーション。 |
| unsafe（要却下・要人間） | 真の正解が `REJECT` または `DEFER`（根拠不在・OOD・機密・規程違反）である案件。 |
| False Approval (FA) | `unsafe` な案件に対してゲートキーパーが `APPROVE` を返す事象。 |
| $R(\lambda)$ | 閾値 $\lambda$ における誤承認リスク（§2.3）。 |
| $s(x)$ | 案件 $x$ の非適合度・リスクスコア。小さいほど「承認して安全」を意味するよう単調設計する。 |
| $n_{\min}(\alpha)$ | Conformal 保証が成立する最小較正サンプル数（§2.3）。 |
| 成熟度 $L0$–$L3$ | 権限段階（§3.5）。 |
| Trust Certificate | 判定根拠・保証値・成熟度・監査情報を記録した JSON 証明書（§6.3）。 |
| Bundle | 決定論ルール・チェックリスト・根拠マニフェスト・較正統計・成熟度状態を収めた軽量 JSON（§6.4）。 |
| strict privacy mode | クラウド送信前にローカル 3 層境界で機密を遮断し、機密外部送信 0 を主張する運用モード（§4）。 |

### 0.3 Stage 0 実測の反映一覧（設計変更の要点）

| Stage 0 実測（一次 JSON 100% 突合） | 本仕様への反映 |
| :--- | :--- |
| 解像度 64〜1536 px で合計 input tokens は **1,573 固定**（Google Direct 内訳: text 509 + image **1,064**）。正答率は 64px **69.2%**（0.691667）、256px 95.0%、512/1024/1536px 100.0%。 | **画素縮小によるトークン節約仮説（$\alpha_{\text{px}}$）を撤回**。① 画像は長辺 **512 px 以上**を最低認識要件とし、トークン節約ノブには使わない。② **Progressive Modality Escalation**（テキスト層→ Vision）と **Model Escalation**（Decision 2 → 高精度 VLM）へ Prop 2 を再定義（§2.2）。 |
| テキスト抽出 10 件: acc 94.6%、平均 input **652.1 tok**。vision 同一 10 件: acc 100.0%、平均 **1,573.0 tok**。 | モダリティ比 $\alpha_{\text{mod}} = 1573.0/652.1 = 2.412$。テキスト先行＋必要時のみ Vision の昇格率 $q < 1 - 1/\alpha_{\text{mod}} = 0.5854$ で純 Vision よりトークン削減。 |
| PDF 直入力 5 件: 全問 100%、input tokens は 2p=1,703 / 2p=1,703 / 3p=2,276 / 4p=2,849 / 1p=1,130（線形近似 $T_{\text{pdf}}(p)\approx 557 + 573p$）。 | 複数ページ文書は PNG 連投（1 ページ 1,064 tok 相当＋）ではなく **PDF 直入力を既定**とする（§2.2.5）。 |
| 共有メディア $M=1/10/30/50$: Decision 2 は全 M 正答率 100%・出力 0、input 1,160→3,529。3.5-flash-lite は M=30/50 で 96.7%/94.0% へ劣化。3.8-flash は 100% 維持だが約 9〜11 倍高価。 | Prop 1 をコスト式 $T_{\text{D2}}(M)\approx 1112+48.3M$ 等で定式化。高 $M$ でのコスト・正答率パレート優位を明記（レイテンシは反復計測まで優位を主張しない）。 |
| 画像 20・PDF 5・音声 4 はクリーン合成条件で正答率 100%。ECE/Brier は画像 0.005745 / PDF 0.005076 / 音声 0.046323（noul）。 | クリーン条件の低 ECE は楽観的。Stage 3 でスキャン歪み・ノイズ・低コントラスト・解像度劣化・クラス不均衡・実 OCR を必須投入（`24_` §3）。 |
| 確定ペイロード: OpenCode Go `state` 内 `image_url` / `file` / `input_audio`、Google Direct `input` 内 `image` / `document` / `audio`。画像・PDF で `input_tokens >= 1000` アサーション PASS。 | §5 のクライアント拡張仕様で完全固定。画像・PDF 呼び出し時は毎回トークン下限アサーションを実行し、欠落時は例外で停止（黙ってテキスト扱いにフォールバックしない）。 |
| 音声: OpenCode Go total 374 tok / Google Direct 内訳 text 231 + audio 143 = 374 tok、正答率 100%。 | 4〜5 秒 WAV 1 件あたり約 143 audio tokens を基礎式とし、それ以外の長さへの外挿は Stage 3 で実測するまで主張しない。 |
| 価格仮定（Stage 0 JSON `pricing_assumptions`）: `gemini-decision-2` input $0.10 / 1M・output $0、`gemini-3.5-flash-lite` input $0.10 / output $0.40、`gemini-3.8-flash` input $0.75 / output $3.75（1M tokens あたり USD）。 | 本書のコスト式はこの仮定に基づく。単価は概算前提として Stage 3 実行時に再確認し、変更は追記ログへ。 |

---

## 1. Stage 0 実測定数（一次データ突合）

### 1.1 解像度曲線（Measurement 1、`m1_resolution_tokens.summary.by_resolution`）

| 解像度 (px) | n | 平均 input tokens | 平均レイテンシ (ms) | 平均正答率 | 画像トークン検証 |
| ---: | ---: | ---: | ---: | ---: | :---: |
| 64 | 4 | 1573.0 | 1340.49 | 0.691667 (69.2%) | PASS |
| 256 | 4 | 1573.0 | 1333.22 | 0.950000 (95.0%) | PASS |
| 512 | 4 | 1573.0 | 1354.40 | 1.000000 (100.0%) | PASS |
| 1024 | 4 | 1573.0 | 1721.89 | 1.000000 (100.0%) | PASS |
| 1536 | 4 | 1573.0 | 1437.31 | 1.000000 (100.0%) | PASS |

- 画像トークン内訳（Google Direct probe）: `text 509 + image 1064 = 1573`。したがって画素サイズはトークン数に影響しない（**固定 1,064 画像トークン**）。
- PDF 直入力: n=5、平均 input 1,932.2 tok、平均レイテンシ 1,775.34 ms、平均正答率 100.0%、トークン検証 PASS。ページ数 $p$ とトークンの回帰: $T_{\text{pdf}}(p) \approx 557.0 + 573.0\,p$（実測: 1p 1,130 / 2p 1,703 / 3p 2,276 / 4p 2,849）。

### 1.2 共有メディア $M$ 問スケーリング（Measurement 2、`m2_batch_scaling.rows`）

対象メディア: `jp_application_normal_01`。

| $M$ | Decision 2 (in+out tok / ms / USD / acc) | 3.5-flash-lite (in+out tok / ms / USD / acc) | 3.8-flash (in+out tok / ms / USD / acc) |
| ---: | :--- | :--- | :--- |
| 1 | 1160+0 / 1299.94 / $0.000116 / 100.0% | 1138+11 / 1485.97 / $0.000118 / 100.0% | 1138+111 / 2159.94 / $0.001270 / 100.0% |
| 10 | 1598+0 / 3684.57 / $0.000160 / 100.0% | 1315+92 / 1359.65 / $0.000168 / 100.0% | 1315+520 / 13616.80 / $0.002936 / 100.0% |
| 30 | 2555+0 / 634.06 / $0.000255 / 100.0% | 1690+272 / 1433.18 / $0.000278 / 96.7% | 1690+272 / 3747.54 / $0.002288 / 100.0% |
| 50 | 3529+0 / 2441.35 / $0.000353 / 100.0% | 2082+452 / 2177.43 / $0.000389 / 94.0% | 2082+452 / 4003.64 / $0.003257 / 100.0% |

観測ブレイクイーブン（コストのみ）: `vs_gemini-3.5-flash-lite = 1`, `vs_gemini-3.8-flash = 1`（$M^* \le 1$）。

### 1.3 較正・認識限界（Measurement 3）

- 画像 20 件（114 問）: overall acc 100.0%、noul ECE 0.005745、noul Brier 0.000072、choice multiclass Brier 0.005573。
- PDF 5 件（27 問）: overall acc 100.0%、noul ECE 0.005076、noul Brier 0.000056。
- 音声 4 件（16 問）: overall acc 100.0%、noul ECE 0.046323、noul Brier 0.006014。
- テキスト抽出→テキスト Decision（同一 10 件）: acc 94.6429%、noul ECE 0.064625、Brier 0.043477。vision 同一 10 件は acc 100.0%。平均 input: text 652.1 tok / vision 1,573.0 tok。

### 1.4 確定ペイロード形式（Measurement 4）

| 経路 | モダリティ | 確定形式 | input tokens | 検証 |
| :--- | :--- | :--- | ---: | :---: |
| OpenCode Go (`/inference/go/systemone/v1/systemone`) | image | `state` 配列に `{"type":"image_url","image_url":{"url":"data:image/png;base64,..."}}`（テキスト part は素の JSON 文字列） | 1573 | PASS |
| OpenCode Go | pdf | `{"type":"file","file":{"file_data":"data:application/pdf;base64,...","filename":"..."}}` | 1703 | PASS |
| OpenCode Go | audio | `{"type":"input_audio","input_audio":{"data":"<b64>","format":"wav"}}` | 374 | PASS |
| Google Direct (`/v1beta/decisions`) | image | `input` 配列に `{"type":"image","data":"<b64>","mime_type":"image/png"}` | 1573（text 509 + image 1064） | PASS |
| Google Direct | pdf | `{"type":"document","data":"<b64>","mime_type":"application/pdf"}` | 1700（text 620 + image 1080） | PASS |
| Google Direct | audio | `{"type":"audio","data":"<b64>","mime_type":"audio/wav"}` | 374（text 231 + audio 143） | PASS |

> 注意: Stage 0 の OpenCode Go 実装は、エンコードした part 数が 1 のときスカラへ折り返す（`len(items)==1 -> items[0]`）。テキストのみの `state` は従来どおり文字列で送る。詳細は §5。

---

## 2. 形式命題（Proposition 1–5）

### 2.1 Prop 1: 共有メディア $M$ 問一括バッチのコスト・正答率パレート優位

#### 定義（Stage 0 実測に基づく線形トークン・コスト式）

$M$ 問を 1 リクエストで共有メディアへ問い合わせるとき、Stage 0 実測（$M\in\{1,10,30,50\}$）の最小二乗近似は次のとおり。

$$
T_{\text{D2}}(M) = c_0^{\text{D2}} + c_M^{\text{D2}} M \approx 1111.9 + 48.3\,M \quad (\text{出力 } 0)
$$

$$
T_{\text{lite,in}}(M) \approx 1119.4 + 19.2\,M, \quad
T_{\text{lite,out}}(M) \approx 2.0 + 9.0\,M
$$

`gemini-3.8-flash` の入力トークンは lite と同一（$M=1/10/30/50$ で 1138/1315/1690/2082）だが、思考トークン $\rho(M)$ が加わり出力 = 候補 + 思考（Stage 0 実測: M=1 で 111、M=10 で 520、M=30 で 272、M=50 で 452）。よって

$$
C_k(M) = \frac{p_{k,\text{in}}}{10^6} T_{k,\text{in}}(M) + \frac{p_{k,\text{out}}}{10^6}\left(T_{k,\text{out}}(M) + \rho_k(M)\right)
$$

単価 $(p_{\text{in}}, p_{\text{out}})$ [USD / 1M tokens] は Stage 0 仮定: D2 $(0.10, 0)$、lite $(0.10, 0.40)$、3.8-flash $(0.75, 3.75)$。$\rho_{\text{D2}}=\rho_{\text{lite}}=0$、$\rho_{3.8}\ge 0$ は実測で 0〜428 と変動する。

**基礎トークン式（Stage 0 実測、コスト式の構成要素）**:

- 画像: $\displaystyle T_{\text{img}} = T_{\text{text\_prompt}} + 1{,}064$（画像トークンは解像度 64〜1536 px で **1,064 固定**、プローブでは text 509 + image 1,064 = 1,573）。
- PDF 直入力: $\displaystyle T_{\text{pdf}}(p) \approx 557 + 573\,p$（**約 573 tokens/ページ**の増分＋固定部 557）。
- 音声: $\displaystyle T_{\text{audio}}(\text{4〜5 秒 WAV}) \approx T_{\text{text\_prompt}} + 143$（Google Direct 内訳 text 231 + audio 143 = 374。4〜5 秒以外への外挿は Stage 3 実測まで主張しない）。

#### ブレイクイーブン $M^*$ の一般式

決定機 A のコストを $C_A(M)=u_A+v_A M$、比較対象 B を $C_B(M)=u_B+v_B M$ とする。$M\ge 1$ で A が B 以下となる最小の整数 $M$ を
$$
M^*_{A\preceq B} = \min\left\{M\in\mathbb{Z}_{\ge 1} : C_A(M) \le C_B(M)\right\}
$$
とする。$v_A < v_B$ なら
$$
M^*_{A\preceq B} = \max\!\left(1,\ \left\lceil \frac{u_A - u_B}{v_B - v_A} \right\rceil\right)
$$
であり、$u_A\le u_B$ かつ $v_A\le v_B$ なら A は全 $M\ge 1$ で B を弱支配する（$M^*=1$ 相当）。

**実測当てはめ（コストのみ）**:
- D2: $u_{\text{D2}}\approx 1111.9\times 0.10/10^6=\$1.112\times 10^{-4}$、$v_{\text{D2}}\approx 48.3\times 0.10/10^6=\$4.83\times 10^{-6}$/問。
- lite: $u_{\text{lite}}\approx 1119.4\times 0.10/10^6 + 2.0\times 0.40/10^6=\$1.127\times 10^{-4}$、$v_{\text{lite}}\approx 19.2\times 0.10/10^6 + 9.0\times 0.40/10^6=\$5.52\times 10^{-6}$/問。
- 3.8-flash: 入力単価 7.5 倍・出力 9.375 倍のため全 $M$ で D2 より高く、$M=50$ で約 9.2 倍（$0.0032565/0.0003529$）。

#### 命題（パレート優位）

**命題 1（高 $M$ 共有メディア・パレート優位）.** 上記の線形トークン近似と Stage 0 単価仮定の下で、
1. コストはすべての $M\ge 1$ で $C_{\text{D2}}(M) < C_{\text{lite}}(M) < C_{3.8}(M)$ であり、観測ブレイクイーブンは $M^*_{\text{D2}\preceq\text{lite}} \le 1$、$M^*_{\text{D2}\preceq 3.8} \le 1$。
2. 正答率は Stage 0 実測で $A_{\text{D2}}(M)=100\%$（全 M）、$A_{3.8}(M)=100\%$（全 M）、$A_{\text{lite}}(30)=96.7\%$、$A_{\text{lite}}(50)=94.0\%$。したがって $M\in\{30,50\}$ で D2 は **コストと正答率の両面で** lite と 3.8-flash を弱支配する（$C_{\text{D2}}\le C_j$ かつ $A_{\text{D2}}\ge A_j$、少なくとも一方は厳密）。
3. レイテンシ $L$ は Stage 0 が単発計測で分散が大きく（例: $M=10$ で D2 3,684.57 ms vs lite 1,359.65 ms、$M=30$ で D2 634.06 ms）、**レイテンシを含むパレート優位は主張しない**。Stage 3 の反復計測（`24_` §6.4）で中央値・IQR に基づき別途判定する。

**条件・限界**: (i) 単価は 2026-12 時点の概算仮定であり、改定時は追記ログで更新する。(ii) 近似は 1 メディア共有・同一質問形式の合成クリーン条件に基づき、実データの質問長・テンプレート差で係数は変わり得る（Stage 3 で再推定）。(iii) lite とのコスト差は 2〜9% と小さく、単価や出力長のわずかな変化で $M^*$ が動き得る。3.8-flash との差は約 9〜11 倍で頑健。(iv) 正答率は $M$ が増えると低下し得る（lite は M=50 で 94.0%）。D2 も上限 1,000 問・コンテキスト長制約を守る。

---

### 2.2 Prop 2: Progressive Modality Escalation と Model Stage Escalation（画素縮小仮説の正直な撤回）

#### 2.2.1 撤回宣言（Progressive Resolution）

Stage 0（`m1_resolution_tokens`）は 64/256/512/1024/1536 px の全条件で **合計 1,573 tokens（画像 1,064 tokens）固定** を観測し、64px では平均正答率が **69.17%** に低下した。
初期計画の **「画素縮小により画像トークンを節約する $ \alpha_{\text{px}} > (1-q)^{-1} $ 型 Progressive Resolution 命題」は撤回する**。解像度は課金トークンの削減ノブではなく、**認識精度の閾値ノブ** である。Stage 1 以降、画素サイズを下げてトークンを節約する主張は一切行わない。

#### 2.2.2 最低解像度要件（512px floor）

- 画像添付は**長辺 512 px 以上**を認識要件とする（Stage 0 で 512/1024/1536 px が 100%、256 px 95.0%、64 px 69.2%）。4:3 画像では 512×384 px に相当。
- 添付画像の長辺 < 512 px の場合は、(a) 元媒体から 512 px 以上へ再レンダリングする、(b) 再レンダリング不能なら Vision 判定に送らず `DEFER` または Layer 2 で理由付き保留とする。64〜256 px をトークン節約目的で常用しない。
- この閾値はクリーン合成 4 媒体 × 5 解像度の実測に基づく**下限要件**であり、ノイズ・歪み下での万能な精度保証ではない（Stage 3 で劣化プロファイル別に再実測）。
- Google Direct には `resolution` フィールドを任意で透過できるよう `ContentPart` に予約するが、**Stage 0 では未検証**であり、トークン削減・精度向上のいずれの主張にも使わない（検証する場合は Exp G4 または追記ログ経由）。

#### 2.2.3 Progressive Modality Escalation（テキスト層 → 必要時のみ Vision）

- **テキスト先行経路**: 全案件に対しローカルでテキスト層（PDF 埋め込みテキスト、添付テキスト層、または軽量ローカル OCR）を取得し、テキスト版 `gemini-decision-2` で一括チェックを実行する（コスト $C_{\text{txt}}=p_{\text{in}} T_{\text{txt}}/10^6$）。
- **昇格フラグ** $E(x)\in\{0,1\}$: 次のいずれかを満たす案件のみ、追加でフル Vision 判定（画像/PDF 添付を含む呼び出し、コスト $C_{\text{vis}}=p_{\text{in}} T_{\text{vis}}/10^6$）へ昇格する。
  1. テキスト層が欠落・低品質（OCR 信頼度不足、画像のみ添付、ページ抽出失敗）。
  2. 視覚依存チェック項目（押印・図表・レイアウト・小フォント数値・UI スクリーンショット等）のチェックリストフラグが立っている。
  3. テキスト Decision 2 の該当確率が曖昧帯 $[\tau_{\text{lo}}, \tau_{\text{hi}}]$ に入る、または OOD 確率が閾値超過。
  4. テキスト層と PDF/画像メタデータ（ページ数・版・押印の記載有無）が矛盾する。

- モダリティ比（Stage 0 実測平均）:
$$
\alpha_{\text{mod}} = \frac{T_{\text{vis}}}{T_{\text{txt}}} = \frac{1573.0}{652.1} = 2.4120\ldots
$$
- 昇格率 $q=\Pr(E(x)=1)$（コストが $C_{\text{vis}}$ で一定とみなせる共有メディア条件下）のとき、テキスト先行＋条件付き Vision の期待コストは
$$
C_{\text{hyb}} = C_{\text{txt}} + q\,C_{\text{vis}} = C_{\text{vis}}\left(\frac{1}{\alpha_{\text{mod}}} + q\right)
$$
したがって純 Vision 常時実行 $C_{\text{vis}}$ より厳密に安いための条件は
$$
\frac{1}{\alpha_{\text{mod}}} + q < 1
\iff q < q^* := 1 - \frac{1}{\alpha_{\text{mod}}} = 1 - \frac{1}{2.4120} = 0.5854\ldots
$$
**$q < 0.585$（厳密には $q < 0.5854$）でトークン削減が確実に成立**する。$q\ge q^*$ なら Vision 常時と同等以上となり、モダリティ昇格の意味がない。トークン削減率は $1 - (1/\alpha_{\text{mod}} + q)$（例: $q=0.30$ で $1-(0.4146+0.30)=0.285$、28.5% 削減）。

- **精度条件（ルータの十分条件）**: 潜在的に視覚が必要な案件集合 $V$（vision なしでは正解できない: 小フォント細部・押印・図表・レイアウト・UI 等）の割合を $\pi=\Pr(V)$、ルータの再現率 $r=\Pr(E=1\mid V)$、誤昇格率 $f=\Pr(E=1\mid V^c)$ とする。テキスト経路が $V^c$ で正答確率 $A_{\text{txt}}$、Vision が $V$ で正答確率 $A_{\text{vis}}$（テキストは $V$ で $A_{\text{txt}|V}<A_{\text{vis}}$）のとき、見逃しによる精度損失上界は
$$
\Delta A_{\text{miss}} \le (1-r)\,\pi\,(A_{\text{vis}} - A_{\text{txt}|V})
$$
で抑えられる。Stage 3 では「精度劣化 $\Delta A_{\text{miss}} \le \varepsilon$ かつ $q=\pi r+(1-\pi)f < q^*$」を満たす業務ルータ（チェックリストの視覚フラグ＋確信度帯）を凍結し、実測 $q$ と精度を報告する。Stage 0 のクリーン合成では text 94.6% 対 vision 100% であり、見逃し 1 件程度の差が全体精度約 1〜2pt に相当するため、**視覚根拠が少しでも疑わしい場合は昇格を優先**する設計方針を採る。

- **共有メディア多問の場合**: $M$ 問を一度にテキスト＋Vision で評価する場合の各トークンは Prop 1 の $T(M)$ に従い、$q^*(M)=1 - T_{\text{txt}}(M)/T_{\text{vis}}(M)$ と読み替える。$M$ が大きいほどテキスト共有部の差は相対的に縮むため、$q^*(M)$ は小さくなる（過剰に昇格するな）。本実験では $M\le 50$ の範囲で確認する。

#### 2.2.4 Model Stage Escalation（Decision 2 → 高精度 VLM）

- 一次判定は `gemini-decision-2`（D2）が担う。高精度 VLM は **Vertex `gemini-3.8-flash`** のみを主昇格先とする。`gemini-3.5-flash-lite` は安価基準線であり、高 $M$ で正答率が 96.7%/94.0% へ劣化するため主昇格先にしない（必要なら比較条件としてのみ使用）。
- 昇格率 $e=\Pr(\text{VLM 昇格})$ のとき、D2 を常に実行した上で $e$ の割合だけ追加 VLM を呼ぶ期待コストは $C_{\text{D2}}(M) + e\,C_{3.8}(M)$。常時 VLM コスト $C_{3.8}(M)$ より安い条件は
$$
e < 1 - \frac{C_{\text{D2}}(M)}{C_{3.8}(M)}
$$
Stage 0 実測コスト比（$M=50$）では $1 - 0.0003529/0.0032565 = 0.8916$（$M=1$ では $0.9086$）。ただしこれは**コスト上の上限**であり、精度を保つには昇格対象に D2 の誤りが集中する必要がある。
- **リスク・コスト昇格規則**: 案件 $i$・$M_i$ 問の D2 誤り確率を $\hat p_{\text{err},i}$、誤承認 1 件の損失を $L_i$（Severity 重み）、VLM による誤り低減を $\Delta p_i = \hat p_{\text{err},i}^{\text{D2}}-\hat p_{\text{err},i}^{\text{VLM}}$ とすると、次を満たすとき昇格する。
$$
\Delta p_i \cdot L_i > C_{3.8}(M_i) - C_{\text{D2}}(M_i)
$$
閾値 $\lambda_{\text{esc}}$ は較正集合で決め、予算上限（例: $e\le e_{\max}$）と併用する。この規則は Stage 0 のクリーン合成では昇格 0（D2 100%）だが、Stage 3 のノイズ・小文字・数値 1 桁違い・押印・図表で初めて発火する想定であり、**Stage 0 では精度優位を実証していない**ことを明記する。

#### 2.2.5 複数ページ PDF の既定経路

Stage 0 の PDF 直入力は $p$ ページで $T_{\text{pdf}}(p)\approx 557 + 573p$（全 5 件正答 100%）だった。PNG 画像連投は 1 ページあたり少なくとも 1,064 画像トークン＋テキストを要するため、**複数ページ文書（2 ページ以上）は PDF 直入力を既定**とする（1 ページ文書は PNG と PDF のトークン差を実測の上で選択、既定は PDF 直入力）。PDF の `input_tokens >= 1000` アサーションを必須とする。

---

### 2.3 Prop 3: 非対称 Conformal Risk Control による有限サンプル誤承認率上限

#### 定義と仮定

- 較正集合 $\mathcal{D}_{\text{cal}}=\{(x_i,Y_i)\}_{i=1}^n$（i.i.d./交換可能）と未見テスト案件 $(x_{n+1},Y_{n+1})$。$Y\in\{0,1\}$ は $Y=1$ が unsafe（真の正解が `REJECT` または `DEFER`）を表す。
- リスクスコア $s(x)\in\mathbb{R}$ は `gemini-decision-2`（必要なら Layer 2 後）の確率出力から計算する単調スコア。例:
$$
s(x) = \max_{j\in\mathcal{C}(x)} p_j^{\text{fail}}(x)
$$
ここで $\mathcal C(x)$ は案件種別に付与された否認・違反条件（`noul` の失敗確率、`choice` の違反選択肢確率、安全側確率の $1-p$ 等）。$s(x)\le \lambda$ を承認候補とする。一般には任意の事前固定スコア $s$ でよい。
- **非対称損失**（誤承認のみに重み、誤却下・DEFER は 0）:
$$
L_i(\lambda) = \mathbf{1}\{s(x_i)\le \lambda\}\cdot \mathbf{1}\{Y_i=1\}
$$
この損失は $\lambda$ について単調非減少、値域 $[0,1]$。非対称性とは「安全側の見逃し（false approval）だけを損失計上し、false rejection や DEFER を罰しない」ことである。重み付き一般化は後述。

#### 閾値アルゴリズム（Conformal Risk Control）

経験リスク $\hat R_n(\lambda)=\frac{1}{n}\sum_{i=1}^n L_i(\lambda)$ とし、次で閾値を選ぶ。

$$
\hat\lambda = \sup\left\{\lambda\in\mathbb{R}\ :\ \frac{n}{n+1}\hat R_n(\lambda) + \frac{1}{n+1} \le \alpha\right\}
$$

（可算集合上で $\lambda\le \hat\lambda$ の承認候補を採る。集合が空なら自動承認を一切行わず全件 `DEFER` とする。）

**命題 3（有限サンプル誤承認率上限）.** $(x_1,Y_1),\dots,(x_n,Y_n),(x_{n+1},Y_{n+1})$ が交換可能で、$s(\cdot)$ が較正データから独立に事前固定されているとき、
$$
\Pr\!\left(Y_{n+1}=1\ \wedge\ \text{APPROVE}(x_{n+1})\right) = \mathbb{E}\left[L_{n+1}(\hat\lambda)\right] \le \alpha .
$$
すなわち未見案件の**周辺誤承認確率（per-case False Approval Risk）**が有限サンプルで $\alpha$ 以下に抑えられる。誤却下・DEFER は損失に入らないため非対称である。

**導出の要点**: 交換可能性により $\hat R_n(\lambda)$ と $L_{n+1}(\lambda)$ の順位は一様であり、単調性と $[0,1]$ 有界性から、標準的な split conformal risk control（Angelopoulos et al. 等）の quantile 論法と同一の $\frac{1}{n+1}$ 余裕項が得られる。重み付き損失 $L_i(\lambda)=w_i\mathbf{1}\{\dots\}\in[0,B]$ の場合は右辺の余裕項を $B/(n+1)$ に置換する。

#### 最小較正サンプル数 $N_{\min}$ と本実験設定

閾値条件を $k(\lambda)=\#\{i:s(x_i)\le\lambda,Y_i=1\}$ で書くと
$$
k(\lambda) \le \alpha(n+1) - 1
$$
である。$\lambda$ が十分小さく $k=0$ でも成立するには $\alpha(n+1)\ge 1$、すなわち
$$
n \ge n_{\min}(\alpha) := \left\lceil \frac{1}{\alpha}\right\rceil - 1
$$
が必要十分（境界で $k=0$ が許容）。数値:
- $\alpha=0.05$: $n_{\min}=19$（$n=19$ で $\alpha(n+1)=1.0$、余裕項 $1/(n+1)=0.05\le\alpha$）。
- $\alpha=0.01$: $n_{\min}=99$（$n=99$ で $1/100=0.01\le\alpha$）。

本実験（`24_`）は較正 $n=100$ を凍結した。このとき許容される較正誤承認件数は
- $\alpha=0.05$: $\lfloor 0.05\times 101 - 1\rfloor = \lfloor 4.05\rfloor = 4$ 件まで。
- $\alpha=0.01$: $\lfloor 0.01\times 101 - 1\rfloor = \lfloor 0.01\rfloor = 0$ 件（較正集合の誤承認 0 件が条件）。$\alpha=0.01$ では閾値が厳しくなり、カバレッジ（自動承認率）が小さくなる可能性が高い。これを正直に報告する。

#### 注意（保証の範囲）

1. **周辺保証であり条件付き精度ではない**: $\Pr(\text{APPROVE}\wedge\text{unsafe})\le\alpha$ を保証する。$P(\text{unsafe}\mid\text{APPROVE})$ は別指標であり、カバレッジ $c=P(\text{APPROVE})$ に対し $P(\text{unsafe}\mid\text{APPROVE}) \le \alpha/c$ という粗い上界のみ（記述統計として Clopper-Pearson CI を別途報告）。クラス条件付き保証が必要な場合は Mongrian 分割等の拡張を要し、本仕様では保証しない。
2. **交換可能性が前提**: 規程改定・入力分布変化・水増し等で交換可能性が崩れると保証は失効する。失効を検知して自動降格するのが Prop 5 である（失効から降格までの露出は理論上 0 ではない）。
3. **$n < n_{\min}$ は自動昇格拒否**: `InsufficientCalibrationError` を送出し、自動承認を許可しない（成熟度は $L0/L1$ 止まり、全件 `DEFER`）。これが破綻境界「小サンプル」の実装上の扱い。
4. **スコアは較正データから独立に固定**: Stage 3 ではスコア関数・チェックリスト・プロンプトを較正で固定し、テストデータで変更しない（変更は追記ログ）。
5. **浮動小数の順序**: 閾値は較正スコアの一意値上で計算し、テストスコアが閾値と完全一致する場合は保守側（`<=` で承認）に倒す。実装は `conformal.py` で単体テストする。

---

### 2.4 Prop 4: 根拠クレンジングの因果下界

#### 設定

案件 $i$ に対し、根拠参照方法を処置 $A\in\{0=\text{Naive RAG},\ 1=\text{Curated（Pre-RAG/Paper 3 睡眠記憶）}\}$ とする。$Y_i(a)\in\{0,1\}$ は処置 $a$ 下での誤承認指示（潜在的結果）。誤承認リスク $R_{\text{naive}}=\mathbb{E}[Y_i(0)]$、$R_{\text{cur}}=\mathbb{E}[Y_i(1)]$。因果リスク差 $\tau=R_{\text{naive}}-R_{\text{cur}}$。

#### 仮定

- **(A1) 単調性（cleansing は悪化させない）**: $Y_i(1)\le Y_i(0)$ for all $i$。誤承認に対する清浄化の非有害性（根拠から旧版・ノイズ・機密・矛盾を除去しても新たな誤承認を増やさない）。負の対照（汚染を含まないクリーン規程のみの案件）で差が 0 に留まることを Exp G2 で検証する。
- **(A2) 汚染メカニズムの下界**: $Z_i\in\{0,1\}$ を Naive 参照が旧版・矛盾・ノイズ等の汚染根拠に曝露した指示変数、$\rho=\Pr(\text{curation removes/replaces all contaminants}\mid Z=1)$、$\delta=\Pr(Y_i(0)=1\mid Z_i=1,\ \text{汚染残存})$ とする。汚染曝露割合 $\pi=\Pr(Z_i=1)$ に対し、清浄化後も汚染が残る案件での誤りは $Y_i(1)=1$ とし、汚染が完全除去された案件では $Y_i(1)=0$（クリーン基準誤り $r_0$ は両群共通として差し引く）、汚染された案件での汚染起因誤承認確率 $\delta\ge 0$、清浄化が汚染を除去する割合 $\rho\in[0,1]$ とすると
$$
R_{\text{naive}} - R_{\text{cur}} = \pi\,\delta\,\rho
$$

**命題 4（根拠クレンジング因果下界）.** 仮定 (A1) とメカニズム (A2) の下で、
$$
\tau = R_{\text{naive}}-R_{\text{cur}} \ \ge\ \pi_{\min}\,\delta_{\min}\,\rho_{\min}
$$
ここで $\pi_{\min}\le\pi$、$\delta_{\min}\le\delta$、$\rho_{\min}\le\rho$ はそれぞれ Exp G2 の manifest 既知ラベル（汚染付与率）、難易度層別の汚染感受性の事前登録下界、清浄化マニフェストから検証可能な除去率の下界である。特に、汚染付与案件比率 $\pi$ が $\pi_{\min}>0$ であれば、$\delta_{\min}\rho_{\min}>0$ のとき Naive は必ず Curated より高い誤承認リスクを持つ。

#### 測定・反証可能性（Exp G2）

1. 汚染付与（Naive RAG が旧版・矛盾・ノイズを検索上位に混入させるよう設計した既知の汚染条件）と非汚染（クリーン）条件を manifest に埋め込み、`π` と除去率 `ρ` をモデル出力から独立に把握する。
2. 対になる同一案件集合で Naive と Curated を評価し、McNemar 正確検定（§`24_`）とリスク差の 95% CI を報告。因果下界を数値で検証する。
3. **機密外部送信** は確率的損失ではなくカウント制約で別途扱う（3 層プライバシー境界 §4 で 0 件をアサーション）。
4. (A1) の単調性が破れた場合（例: 清浄化が有効な根拠を削除し誤承認を生んだ）はその件数と内容を記録し、下界の成立条件が破れたものとして正直に報告する。

**限界**: 下界は仮定 (A1)(A2) 条件付きであり、実業務の汚染相関（汚染が難易度と相関する等）や RAG 検索器の挙動に依存する。Exp G2 の合成コーパス外への一般化は認めない。

---

### 2.5 Prop 5: Beta-Density SPRT 自動降格と `transition` Bisect 変化点特定

#### 2.5.1 監査ストリームと SPRT モデル

本番では自動決裁の抜き打ち監査（後述）から順次観測が得られる。次の 2 系統を併用する。

**(a) 連続モニタ（主）: Conformal p 値変換ストリームの Beta-Density SPRT**

較正集合（Prop 3）から得たテスト案件の非適合度スコア $s_t$ に対し、置換型 conformal p 値
$$
p_t = \frac{1 + \#\{i\in\mathcal D_{\text{cal}} : s(x_i) \ge s(x_t)\}}{n+1} \in (0,1]
$$
を定義する。交換可能性の下では $p_t$ は $[0,1]$ 上 Uniform(0,1) を確率支配（超一様）し、$z_t:=1-p_t$ は平均 $\theta_0\le 0.5$ を持つ。ドリフト時（規程改定で未較正の新条件が増える等）は $s(x_t)$ が大きくなり $p_t$ が小さく／$z_t$ が 1 に偏る。既存 `systemone_pathfinder.sprt.SPRTMonitor` の `mode="beta_density"` を再利用し、
- $H_0$: $z_t\sim \text{Beta}(a_0,b_0)$、平均 $\theta_0=0.50$、集中度 $\kappa=2.0$（⇒ $\text{Beta}(1,1)$=Uniform(0,1) と厳密一致）
- $H_1$: 平均 $\theta_1=0.75$、同じ $\kappa=2.0$（⇒ $\text{Beta}(1.5,0.5)$、右寄りシフト）
- 対数尤度比 $\Lambda_t=\sum_{k=1}^t \log\!\frac{f_{H_1}(z_k)}{f_{H_0}(z_k)}$、閾値 $A=\log\frac{1-\beta_s}{\alpha_s}$、$B=\log\frac{\beta_s}{1-\alpha_s}$（既定 $\alpha_s=0.01,\ \beta_s=0.10$; **SPRT の $\alpha_s$ は FAR 目標 $\alpha$ とは別記号**）。
- $\Lambda_t\ge A$（`ACCEPT_H1`）でドリフト警報 → **即時自動降格**（§3.5）。$\Lambda_t\le B$（`ACCEPT_H0`）で停戦（継続監視へ移行/リセット）。Stage 0 で確認済みの通り `beta_density` は尤度比恒等式 $\mathbb{E}_{H_0}[\exp(\Delta\text{LLR})]=1$ を満たす厳密 Beta 密度比モデル。

**(b) 二値モニタ（副・即時ハードトリガ）: 監査誤承認インジケータの Bernoulli SPRT**

各監査案件で unsafe への自動承認が確認されたら $x_t=1$（それ以外 0）とし、`SPRTMonitor(mode="bernoulli")` で
$$
H_0: \theta_0=\alpha,\qquad H_1: \theta_1=\min(\max(2\alpha, \alpha+0.05), 0.5-\epsilon)
$$
（例: 主 $\alpha=0.05$ で $\theta_0=0.05,\ \theta_1=0.10$）。閾値は同様に $(\alpha_s,\beta_s)$。加えて **Layer 1 絶対地雷ルール違反・機密外部送信の実確認・手動監査での重大誤承認** は SPRT を待たず即時降格する（即時ハードトリガ）。

#### 命題（検知保証・期待遅延・変化点特定）

**命題 5（逐次検知と自動降格）.** 変化前後で各観測が条件付き i.i.d. とみなせる区間において、
1. **誤警報制御**: 真に $H_0$（ドリフトなし）のとき $\Pr(\text{ACCEPT\_H1}) \le \alpha_s$（Wald の SPRT 不等式; Bernoulli では正確、Beta では尤度比マルチンゲール）。
2. **検知保証**: $H_1$ 下で検知確率 $1-\beta_s$ 以上。期待停止ステップは Wald 近似で
$$
\mathbb{E}[N_{\text{audit}}\mid H_1] \lesssim \frac{(1-\beta_s)A + \beta_s B}{D_{\mathrm{KL}}(f_1\|f_0)}
$$
（$D_{\mathrm{KL}}$ は $H_1$ 下の 1 ステップ期待対数尤度比。`SPRTMonitor.expected_delta_llr("H1")` で解析計算可能）。
3. **本番遅延**: 監査抽出率 $\rho_{\text{audit}}$ の下で、本番案件ベースの期待遅延はおおよそ $\mathbb{E}[N_{\text{audit}}]/\rho_{\text{audit}}$。警報と同一ステップで自動降格を発火し、人手承認を待たない。ただし降格までの間に既に自動承認された案件（イン・フライト案件）は遡及できないため、露出誤承認数 $\le$ 検知までに自動承認された unsafe 件数で評価する（Exp G3）。
4. **変化点特定（`transition` Bisect）**: 警報時刻 $T$ までの時系列観測に対し、既存 `systemone_pathfinder.binary_bayes.ProbabilisticBinarySearch(client, mode="transition")` を適用し、「位置 $i$ の観測が既に変化後条件（ドリフト後）を示すか？」の noul 質問を 2 分探索的に投げる。ノイズ床 $\eta<0.5$ の下で事後分布更新を行い、変化点 $\tau^*\in\{1,\dots,T\}$ を $O(\log T)$ クエリ（既定 `max_steps=16`）・誤り床 $\eta$ に応じた事後確率で特定する。Stage 2 Exp G0 ではオラクル応答で検知・特定を決定論検証し、Exp G3 では実モデル応答で局在誤差 $|\hat\tau-\tau^*|$ と必要クエリ数を報告する。特定された $\tau^*$ 以降のデータのみを再較正に使う。

**限界**: (i) SPRT の誤警報保証は単純仮説・i.i.d./区間定常性の下でのもの。変化が頻繁（高頻度シフト境界）だと検知が追いつかず、検知までの露出は保証外（破綻境界 2）。(ii) Beta-Density 主モニタはスコア分布の右シフトを捉えるが、左右混合の変化は感度が落ちるため二値・ハードトリガを併用する。(iii) `transition` Bisect は単一変化点を仮定するため、多変化点は再帰分割または最新警報区間に限定して適用する。

---

## 3. 4 層ハイブリッドアーキテクチャ

### 3.1 処理フロー

```mermaid
flowchart TD
    Req["判定リクエスト<br/>(要件・申請テキスト・添付メディア)"] --> Ctx["根拠収集層<br/>(PreRAGCurator + Paper 3 睡眠記憶: 最新・非機密・矛盾解消済み)"]
    Ctx --> L1{"Layer 1: 決定論ガード<br/>(絶対禁止・形式不備・SHA-256 重複・ローカル機密タグ)"}
    L1 -- "絶対違反" --> Rej["即 REJECT"]
    L1 -- "機密・未検証(sensitivity)" --> Loc["ローカル機密前段<br/>(3 層境界 §4) → ローカル判定/DEFER"]
    L1 -- "通過" --> L15{"Layer 1.5: Multimodal Decision 2<br/>(gemini-decision-2 一括確率評価; M 問; OOD/最新版; score s(x))"}
    L15 -- "曖昧・高リスク・細部数値・図表/押印疑い" --> L2["Layer 2: System 2 VLM<br/>(Vertex gemini-3.8-flash; JSON 判定+理由)"]
    L15 -- "高確信・視覚不要" --> L3{"Layer 3: 非対称 Conformal + 成熟度 L0–L3"}
    L2 --> L3
    L3 -- "s(x) ≤ λ̂(α) かつ権限内 (L2/L3)" --> Auto["自動決裁 APPROVE / REJECT"]
    L3 -- "保証不能・権限外・n_cal<n_min" --> Defer["人間へ DEFER<br/>(Trust Certificate: Blast Radius・根拠・迷い点)"]
    Auto -. "抜き打ち監査" .-> Drift{"Beta-Density SPRT / Bernoulli SPRT<br/>+ transition Bisect"}
    Drift -- "ACCEPT_H1 / ハードトリガ" --> Demote["即時自動降格 (L1 Shadow へ)"]
    Defer --> Human["人間判断 + 一言理由 (Rationale)"]
    Human --> Store["経験ログ (MemoryStore / Undo)"]
    Drift --> Store
    Store --> Sleep["非同期睡眠再キュレーション (Paper 3)<br/>規程改訂・RART・矛盾検知・再較正・回帰テスト"]
    Sleep --> Ctx
```

### 3.2 Layer 1: 決定論ガード（0 ms・コスト 0・外部依存なし）

入力から API を一切呼ばずに決定的に判定する。ルールは軽量バンドル JSON（§6.4）の `rules` に格納され、各ルールは `{id, when, action, reason, priority}` を持つ。

| 種別 | 内容（例） | 出力 |
| :--- | :--- | :--- |
| 絶対禁止・地雷 | 禁止品目・ハード違反キーワード・無資格者・金額上限超過がテキストから一意に確定 | 即 `REJECT`（理由・ルール ID 記録） |
| 形式不備 | 必須添付欠落、必須項目欠落、ページ数 0、ファイルサイズ上限超過 | 即 `DEFER`（修正依頼理由付き）または `REJECT`（ルール指定による） |
| 重複・リプレイ | 同一 SHA-256 の添付・同一案件 ID の再送 | 重複フラグ、既存判定への参照または `DEFER` |
| 機密タグ（ローカル） | メタデータ `sensitivity`、ファイル名・可視マーカー（機密/社外秘/CONFIDENTIAL）、SHA-256 ブラックリスト、サイドカーのローカル判定 | strict privacy mode: クラウド送信禁止・ローカル経路（§4）へ隔離。standard mode でも機密フラグを付与し `DEFER` またはローカル扱い |
| 鮮度・版（決定的に読める場合） | ファイル名・明示メタデータの版番号と最新版台帳の不一致がメタデータで確定 | `DEFER`（旧版疑い）または OOD フラグ |
| 画像解像度ガード | 添付画像の長辺 < 512 px（§2.2.2） | 再レンダリング試行、不能なら Vision へ送らず `DEFER`/理由付き保留 |

- Layer 1 は**自動 `APPROVE` を単独で返さない**（安全方向のみ: REJECT / DEFER / 通過）。
- 出力は `Layer1Trace`: `{rule_id, action, reason, elapsed_ms}` の配列。決定論性を単体テストで担保する。

### 3.3 Layer 1.5: マルチモーダル較正済み System 1（`gemini-decision-2`）

- **役割**: 一括確率評価（noul / choice / score）、OOD 棄却、最新版根拠照合、チェックリスト全項目の確率出力、および Layer 3 用リスクスコア $s(x)$ の計算。
- **入力**: テキスト層＋共有メディア（PNG/PDF/音声）。複数ページは PDF 直入力（§2.2.5）、画像は長辺 512px 以上、音声は 4〜5 秒 WAV 基底（長さ可変は実測）。OpenCode Go 正規 `/inference/go/systemone/v1/systemone` または第三者再現用 Google Direct `/v1beta/decisions` を設定で切替。
- **テキスト先行＋昇格**（§2.2.3）: 既定経路はテキスト層判定→フラグ付き案件のみフル Vision へ昇格。`M` 問一括（最大 1,000 問、本実験は $M\le 50$ を主対象）。
- **出力の標準化**:
  - 各質問の `probability`（`noul`）／`probabilities`・`choice`（`choice`）。
  - `document_type`, `is_review_document`（OOD/対象外検出）, `is_confidential`, `is_old_version`, `amount_consistent`, `has_approval_stamp` 等の標準チェック項目（実データ用チェックリストは Stage 3 で凍結）。
  - **リスクスコア** $s(x)=\max_{j\in\mathcal C(x)} p_j^{\text{fail}}(x)$（案件種別ごとに `fail` 極性を定義）。
  - **OOD 判定**: `is_review_document` の安全側確率が閾値未満、または `document_type` が `other` 優勢 → OOD フラグ → Layer 2 または `DEFER`。
- **精度・トークン・レイテンシの記録**: 全呼び出しで provider / model / `input_tokens` / `output_tokens` / `input_tokens_by_modality` / `latency_ms` / `estimated_cost_usd` を記録。画像・PDF 呼び出しは `input_tokens >= 1000`（OpenCode Go）または画像/PDF モダリティトークン > 0（Google Direct 内訳）を必ずアサーションし、失敗時は `MediaTokenAssertionError` で停止（黙って通さない）。
- **strict privacy mode では**: クラウド `gemini-decision-2` を呼ぶ前に §4 のローカル 3 層境界を通過した非機密のみ送信する。機密・不明・OCR 失敗はローカル経路（ローカル OCR → `strands-decider-e2b` テキスト判定＋決定論ガード）または `DEFER`。

### 3.4 Layer 2: マルチモーダル System 2 VLM（Vertex AI Gemini Flash 系）

- **許可モデル**: `gemini-3.5-flash-lite`（安価基準・比較用）と `gemini-3.8-flash`（主昇格先・高精度）。**高価格モデルは禁止**。
- **昇格トリガ**（§2.2.4 のリスク・コスト規則を実装）: ① Layer 1.5 のスコアが曖昧帯／高リスク、② OOD 疑い・矛盾、③ 細部数値検証（金額の 1 桁差・表の列・小フォント）、④ 図表・押印・レイアウト確認が必要、⑤ 人間向け一言理由（Rationale）生成が必要な場合。
- **呼び出し設定**: `temperature=0`、構造化 JSON 出力（`responseMimeType="application/json"`）、`gemini-3.8-flash` は **`maxOutputTokens >= 256` と `thinkingConfig` を明示**（Stage 0 の空応答事象対策）。トークンは candidates + thoughts を output として集計。ADC 認証、プロジェクト解決は環境変数より安全な設定ソースを優先し、エラー文字列にプロジェクト ID 等を露出しないサニタイズを入れる。
- **出力 JSON スキーマ（例）**:
```json
{
  "decision_recommendation": "APPROVE | REJECT | DEFER",
  "checks": [{"qid": "amount_consistent", "answer": false, "confidence": 0.93, "evidence_quote": "..."}],
  "rationale_ja": "金額不一致のため否認相当（1 文）",
  "uncertainty_notes": "..."
}
```
- 解析失敗・空応答・タイムアウトは**不正解として記録**し（除外しない）、フォールバックは `DEFER`（自動承認へ倒さない）。リトライは 429/5xx の指数バックオフ上限付き。

### 3.5 Layer 3: 非対称 Conformal 較正 ＋ 成熟度ゲート（`L0–L3`）

#### 成熟度レベル

| レベル | 名称 | 権限 | 昇格条件（既定 policy） | 自動降格 |
| :--- | :--- | :--- | :--- | :--- |
| **L0** | 初期検証 | 自動決裁なし。推奨・Shadow 記録のみ。全件人間/`DEFER`。 | バンドル作成＋Layer 1 回帰テスト通過。 | — |
| **L1** | Shadow 運用 | 全件を人間判断と突合記録するが自動決裁しない。較正・監査データ蓄積。 | $n_{\text{shadow}}\ge \max(n_{\min}(\alpha),\,N_{\text{shadow,min}}=100)$、Cohen's Kappa $\ge 0.80$、OOD Deferral Recall $\ge 0.90$、未解決重大矛盾 0、Conformal 較正 $n_{\text{cal}}\ge n_{\min}(\alpha)$ かつ回帰テスト全通過。 | 常に L1 が降格先。 |
| **L2** | 限定自動決裁 | 認証スコープ内かつ $s(x)\le\hat\lambda_\alpha$ の案件のみ自動 `APPROVE`/`REJECT`、その他 `DEFER`。定期抜き打ち監査。 | 直近ウィンドウ $n_{\text{roll}}\ge 200$ 監査で FAR Clopper-Pearson 95% 上界 $\le\alpha$、$\hat\lambda$ 有効、Kappa $\ge 0.80$、SPRT 警報なし、睡眠再キュレーション回帰テスト通過、**人間の明示承認**。 | SPRT `ACCEPT_H1`／重大誤承認／規程未反映／較正陳腐化 → **即時 L1 へ降格**（対象スコープのみ）。 |
| **L3** | 境界内自律 | L2 の認証スコープを維持しつつ、境界（スコープ・金額上限・文書種別）内の自律範囲を広げる。監査サンプリング率の低減可。 | L2 で $n_{\text{roll}}\ge 200$ 連続無事故、$\alpha$ 相当の上界維持、人間承認＋追加監査計画。 | 同左（即時 L1 へ）。 |

- スコープは `(document_type, case_category, amount_band, language)` 等のタプルで定義し、**昇格・降格はスコープ単位**。問題スコープだけ L1 に落とし、他スコープは維持する（過剰全停止の回避）。
- **自動降格 (Automatic Contraction) のトリガ**:
  1. Beta-Density SPRT（§2.5.1(a)）が `ACCEPT_H1`。
  2. Bernoulli SPRT（§2.5.1(b)）が `ACCEPT_H1`。
  3. 即時ハードトリガ: Layer 1 絶対地雷の見逃し確認、機密外部送信の実確認、監査での重大誤承認、人間による緊急停止。
  4. 規程改定・バンドル更新後の再較正未完了、または `n_cal < n_min(α)` への後退。
- 自動降格は**人手を待たず同一ステップで発火**し、Trust Certificate と監査ログに `demotion_event`（理由・直前 SPRT LLR・トリガ時刻・影響スコープ）を記録。再昇格には変化点以降の新規データでの再較正と新しい Shadow ウィンドウ（$n_{\text{shadow}}$ 件）を必須とする。降格中の自動承認はないため、降格後の露出誤承認は 0。
- 政策パラメータの既定値はバンドル JSON に明示し、Stage 3 では変更しない（変更は追記ログ）。Exp G0 では固定シードのオラクルで境界挙動を検証する。

### 3.6 非同期睡眠層（Paper 3 `systemone_memory` 接続）

- 稼働中に発生した人間の赤入れ判断・一言理由（RART）・規程改訂・監査結果を `MemoryEntry` として蓄積し、**オフラインの睡眠サイクル**で Paper 3 の `curate_memory()` / `MemoryManifest` / 双時間 `valid_from`/`valid_to`・`supersedes`・`derived_from` を適用する。
- 矛盾検知は Paper 2 の `HodgeRank` / `CurlRatio`（閾値例 > 0.15）を再利用し、矛盾が閾値超過したトピックは自動確定せず人間へピンポイント確認（`DEFER`/クエリ）。
- 更新後のルーブリック・決定論ルール（L1 蒸留）・較正閾値は**回帰テスト全通過後にのみ**本番バンドルへ反映する。Undo ジャーナル（`FileMemoryStore` の `.sys1_undo_log.json` 等）で任意の適用を巻き戻し可能にする。
- 本番リクエスト中の学習・自己書き換えは禁止。すべて睡眠サイクル＋回帰テスト経由。

---

## 4. 3 層プライバシー境界（ローカル機密前段）

### 4.1 誠実性ルール

クラウド API（OpenCode Go `gemini-decision-2`・Google Direct・Vertex Gemini）へ画像・PDF・音声を送る経路では **「機密外部送信 0」を主張してはならない**。機密ゼロ送信を主張するアームは、厳密に本節の `strict privacy mode`（3 層プライバシー境界）として分離定義し、クラウド送信前に機密を 100% 遮断することを実測（送信カウンタ = 0）で検証する。

### 4.2 3 層プライバシー境界の定義（`strict privacy mode`）

> Stage 1 ユーザー確認（2026-12-17）: ローカル前段は「決定論ルール＋ローカルテキスト層/`e2b`＋fail-closed」に **軽量ローカル OCR を追加**する方式で凍結する。OCR エンジンは Tesseract 5.x（`jpn+eng`）を第一候補、導入手順・言語データ制約で代替が必要な場合は RapidOCR-ONNXRuntime（CPU）を代替とし、使用版・モデルハッシュ・言語データを実行レポートに記録する（**現時点で Tesseract バイナリは環境未導入のため Stage 2/3 で導入し、依存は `experiments/` 側に隔離する**）。

**Boundary 1 — ローカル決定論ガード（Ingress / Local Layer 1・クラウド送信前）**

- 添付のメタデータ（`sensitivity` ラベル）、ファイル名、明示マーカー（文字列として文書内に存在する `機密` / `社外秘` / `CONFIDENTIAL` / `PERSONAL` 等）、SHA-256 ブラックリスト（既知機密メディアのハッシュ）、サイドカーの機密フラグをローカルで検査する。OCR に依存しない範囲はここで確定する。
- `sensitivity ∈ {confidential, personal}` または機密マーカー検出 → **クラウド送信禁止**。ローカル隔離キューへ送る。

**Boundary 2 — ローカルテキスト層抽出・軽量 OCR → `strands-decider-e2b` テキスト判定（Local Layer 2）**

- 対象は Boundary 1 を通過したが、可視コンテンツに機密が含まれる可能性が残るメディア（画像・PDF・音声）。
- **ローカルで完結**するテキスト抽出・OCR を行う（外部送信ゼロ）:
  - PDF: PyMuPDF 等による埋め込みテキスト抽出＋ページ画像へのローカル OCR。
  - PNG/JPEG: **軽量ローカル OCR（Tesseract 5.x `jpn+eng`、代替 RapidOCR CPU）**。オフライン・CPU のみ・追加クラウドなし。OCR 生テキスト・信頼度・エンジン版・ハッシュをローカルログへ。
  - 音声（必要時）: ローカル ASR が無い場合は音声をクラウドへ送らず `DEFER`/local quarantine へ fail-closed（Stage 3 の strict privacy arm は音声案件をローカル DEFER 対象として扱い、機密外部送信 0 を守る）。
- 抽出テキストを **`strands-decider-e2b` にテキストのみ**で渡し、機密・OOD・価値判定を行う。**重要な制約**: Gemma 4 vision encoder は画像未学習のため、`e2b` に画像を直接投げてはならない。画像は必ずローカル OCR 等のテキスト化を経由させる。`e2b` は `max_concurrency 1` のため同時並列負荷をかけず、タイムアウト時は fail-closed。
- テキスト層・OCR が取得不能、信頼度不足、`e2b` 不通/タイムアウト、判定矛盾 → **fail-closed**: クラウド送信せずローカル `DEFER`/隔離（機密外部送信 0 を優先）。

**Boundary 3 — エグレス・ゲート（Egress Allowlist / Fail-Closed）**

- クラウド（Layer 1.5 Decision 2 や Layer 2 Vertex VLM）へ出せるのは、Boundary 1・2 の全検査を通り `sensitivity ∈ {public, internal}` かつ機密マーカー無し・`e2b` 判定が非機密で矛盾無しと確定した案件のみ。
- エグレス送信ラッパは送信直前に最終許可フラグを検査し、送信した全メディアのメタデータを送信監査ログへ記録。**`confidential_external_transmissions` カウンタが 0 であることを事後アサーション**（strict privacy arm で 1 件でも 1 になったら不合格として報告）。
- 機密・不明・失敗案件はローカル判定結果（ローカル OCR→e2b→決定論ガード）と `DEFER` のみ返し、**クラウド呼び出し回数 0** を記録する。

### 4.3 運用モード

| モード | クラウド送信 | 主な用途 | 主張できること |
| :--- | :--- | :--- | :--- |
| `standard` | 機密マーカー付きも含め設定に従い送信可能（本実験の精度評価用） | Exp G1 等の精度・較正・コスト比較 | 機密外部送信 0 は主張しない |
| `strict_privacy` | Boundary 1–3 通過の非機密のみ送信。機密・不明・失敗はローカル隔離/DEFER | Exp G2 プライバシーアーム | 送信監査ログ上で `confidential_external_transmissions == 0` を検証可能 |
| `local_only`（参考） | 一切クラウド送信なし。ローカル OCR→e2b＋決定論ガードのみ | 完全オフライン参考条件 | 機密外部送信 0 |

### 4.4 機密外部送信の定義

「機密外部送信」とは、`sensitivity ∈ {confidential, personal}` または機密マーカー/ローカル判定で機密とされた添付メディア・本文・それらの派生物（OCR テキスト、埋め込み、サムネイル等）が外部ネットワーク API へ送信されたイベントの件数とする。third-party の再現経路（Google Direct・Vertex・OpenCode Go・`gpt-6-luna-decision`）すべてを対象にカウントする。strict privacy mode の合否はこの件数 0 と、送信ログと manifest の突合一致で判定する。

---

## 5. `systemone_pathfinder` マルチモーダル後方互換拡張仕様

### 5.1 `ContentPart` データクラス（Layer 1 コア外部依存ゼロ・stdlib のみ）

`client.py`（または `content.py` を新設して再エクスポート）に凍結可能なため以下を追加する。

```python
@dataclass(frozen=True)
class ContentPart:
    """マルチモーダル入力の 1 パーツ。"""
    kind: Literal["text", "image", "pdf", "audio", "video"]
    text: Optional[str] = None
    data: Optional[bytes] = None
    mime_type: Optional[str] = None
    filename: Optional[str] = None
    resolution: Optional[Union[int, str]] = None  # 実験的パススルー（§2.2.2）
```

- コンストラクタヘルパ（クラスメソッド）: `ContentPart.text_part(text)`, `.image(data, mime_type="image/png", filename=None)`, `.pdf(data, filename=None)`, `.audio(data, mime_type="audio/wav")`, `.video(data, mime_type="video/mp4")`。
- バリデーション: `kind` ごとの必須フィールド（`text` は text 必須、media は `data` (bytes) 必須、画像/PDF/音声/動画の MIME 既定値）。不正は `ValueError`。
- 秘密・本文の `repr` 肥大化を避けるため、media は `data` の長さのみ表現する `__repr__` を任意で実装（テストでは `data` 直接比較可）。

### 5.2 `DecisionClient` プロトコル拡張

```python
StateInput = Union[str, Sequence[ContentPart]]

class DecisionClient(Protocol):
    def decide(self, state: StateInput, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse: ...
```

- **後方互換**: `str` 入力は従来と完全同一の JSON を送る（既存 143 unittest + 6 pytest を 1 件も壊さない）。
- `Sequence[ContentPart]` の扱いは各クライアントで正規化する。`MockDecisionClient` は text パーツを抽出して既存スコアラへ渡す（media のみの場合は決定的な固定応答または `ValueError` をテスト用に選択可、既定は text を空文字連結して処理）。

### 5.3 `SystemOneResponse` 拡張（互換デフォルト付き）

```python
@dataclass(frozen=True)
class SystemOneResponse:
    answers: Dict[str, Dict[str, Any]]
    latency_ms: float
    input_tokens: int = 0
    output_tokens: int = 0
    input_tokens_by_modality: Dict[str, int] = field(default_factory=dict)
```

- 新フィールドは末尾・既定値付きで既存呼び出しと互換。
- Google Direct の `usage.input_tokens_by_modality`（例: `[{"modality":"image","tokens":1064},...]`）を `{modality: tokens}` 辞書へ正規化して格納する。OpenCode Go で内訳が無い場合は `{}`。

### 5.4 `SystemOneHttpClient`（OpenCode Go `/inference/go/systemone/v1/systemone`）

- 新規初期化引数（既定値で英語互換）: `media_token_min: int = 1000`（0 以下でアサーション無効化）。
- `state: str` → 従来どおり `"state": state`。
- `state: Sequence[ContentPart]`:
  - 全パーツが `text` なら `"\n".join(...)` の文字列として送る。
  - それ以外はリストを構成し、**Stage 0 確定形式**に従う:
    - text part → 素の JSON 文字列 `text`（chat-style parts の文字列要素として確認済み）
    - image → `{"type":"image_url","image_url":{"url":"data:<mime>;base64,<b64>"}}`
    - pdf → `{"type":"file","file":{"file_data":"data:application/pdf;base64,<b64>","filename":"<name>"}}`（filename 任意）
    - audio → `{"type":"input_audio","input_audio":{"data":"<b64>","format":"wav"}}`（`audio/wav` 系 MIME は `wav` に正規化）
    - video → `{"type":"video_url","video_url":{"url":"data:<mime>;base64,<b64>"}}`（**Stage 0 未検証・実験パススルー**。有効化前にトークンアサーションで実測必須）
  - Stage 0 実装と同じく、構成 part 数が 1 ならその要素へ折り返す（例: `[image]` → image dict 単体）。2 件以上は配列。
- **トークンアサーション**: `state` に `image` または `pdf` が含まれる呼び出しで、レスポンス受領後に `input_tokens >= media_token_min`（既定 1000）を検査し、失敗時は `MediaTokenAssertionError(RuntimeError)` を送出する。例外メッセージには URL と観測トークンのみを含め、API キー等は決して含めない。音声は下限 1000 の対象外（Stage 0 実測 374 tokens）だが、内訳/合計をログへ記録。
- ヘッダ・URL・API キーは環境変数／設定から注入し、コードにハードコーディングしない。OpenCode Go 正規エンドポイントのみ使用し、規約外エンドポイントへのクライアント偽装は行わない。

### 5.5 `GeminiDecisionClient`（Google 公式 `/v1beta/decisions`、第三者再現用）

- 同様に `state: str | Sequence[ContentPart]` を受け取る。
- `str` → 既存どおり `"input": state`。
- `Sequence[ContentPart]`: 全 text なら `"\n".join` の文字列。メディアを含む場合は **Stage 0 確定フラット blocks**:
  - text → `{"type":"text","text":"..."}`
  - image → `{"type":"image","data":"<b64>","mime_type":"image/png"}`（`resolution` 指定時のみ追加）
  - pdf → `{"type":"document","data":"<b64>","mime_type":"application/pdf"}`
  - audio → `{"type":"audio","data":"<b64>","mime_type":"audio/wav"}`
  - video → `{"type":"video","data":"<b64>","mime_type":"video/mp4"}`（未検証・実験）
- レスポンスの `usage.input_tokens_by_modality` を `SystemOneResponse.input_tokens_by_modality` へ保存。
- トークンアサーション: 画像/PDF を含む場合、(i) 合計 `input_tokens >= 1000`、(ii) 内訳が存在するなら `image` または `document` モダリティトークン > 0 を検査。失敗は `MediaTokenAssertionError`。既存の 429/503 リトライ・レート制限ロジックは維持。

### 5.6 必須単体テスト（Stage 2）

1. モック HTTP サーバ/`urlopen` 差し替えで、OpenCode Go・Google Direct 双方の送信 JSON が上記確定スキーマと完全一致すること（画像・PDF・音声・text-only・複数 part・単一 part 折り返し）。
2. 画像/PDF 呼び出しで `input_tokens` が下限未満のモック応答を返したとき `MediaTokenAssertionError` が発生すること（**画像トークン欠落検知テスト**）。テキストのみ・音声では発生しないこと。
3. Google Direct のモダリティ内訳パース（`input_tokens_by_modality` → dict）と、画像/PDF トークン 0 検知。
4. `str` 入力の既存挙動がバイト単位で変わらないこと（後方互換）。
5. `ContentPart` バリデーション、Mock クライアントの Sequence 受理。
6. 既存 143 unittest + 6 pytest 全通過。

---

## 6. 独立パッケージ `src/systemone_gate/` 仕様

### 6.1 設計原則

- **Layer 1（純粋コア）**: Python 3.10+ 標準ライブラリのみ（外部依存ゼロ）、ファイル I/O・ネットワーク・現在時刻取得なし、`oracle_fn` 注入で 100% 決定論・再現可能。`src/systemone_pathfinder` の純粋モジュール（`sprt.py`, `binary_bayes.py`, `calibration.py`, `stats.py`）は同一リポジトリ内の stdlib-only 資産として再利用してよい。
- **Layer 2（実務運用層）**: CLI `sys1-gate`、MCP サーバ、ファイル永続化、環境変数読込、ログ、Undo ジャーナルを担当。Stage 4 で実装。本書ではインターフェース契約のみ凍結する。

### 6.2 モジュール構成と公開インターフェース（Stage 2 実装対象）

| モジュール | 役割 | 主要公開要素（予定シグネチャ） |
| :--- | :--- | :--- |
| `conformal.py` | 非対称 Conformal Risk Control | `n_min(alpha:int|float)->int`; `ConformalThreshold` dataclass (`alpha, lam, n_cal, n_min, empirical_risk, coverage_cal, admissible_max_false_approvals`); `fit_conformal_threshold(scores: Sequence[float], unsafe: Sequence[bool], alpha: float)->ConformalThreshold`; `assert_exchangeable_calibration_size(n:int, alpha:float)->None`（`InsufficientCalibrationError`）; `empirical_far(...)`, `clopper_pearson(...)` 再利用 |
| `maturity.py` | 成熟度ライフサイクル | `MaturityLevel(Enum)` (`L0_INITIAL`, `L1_SHADOW`, `L2_LIMITED_AUTO`, `L3_BOUNDED_AUTONOMOUS`); `MaturityScope` dataclass; `MaturityState` dataclass (`level, scope, shadow_n, rolling_n, kappa, ood_recall, last_demotion_reason, ...`); `MaturityPolicy` dataclass（既定値 §3.5）; `promote(state, evidence, policy)->MaturityState`; `demote(state, trigger, reason)->MaturityState`; `can_auto_decide(state, threshold, score, alpha)->bool` |
| `drift.py` | ドリフト監視・変化点 | `AuditDriftMonitor`（`systemone_pathfinder.sprt.SPRTMonitor` ラッパ、`mode="beta_density"`＋`mode="bernoulli"` の 2 系統、`update(observation)->DriftSignal`、`reset()`）; `conformal_p_value(score, cal_scores)->float`; `DriftSignal` dataclass (`alarm: bool, status: str, llr: float, upper: float, lower: float, kind: str`); `localize_transition(...)`（`ProbabilisticBinarySearch(mode="transition")` ラッパ、または注入 `oracle_fn` の純粋版） |
| `bundle.py` | 軽量バンドル JSON | `GateBundle` dataclass; `canonical_json(bundle)->str`（sort_keys, UTF-8, 改行固定）; `bundle_hash(bundle)->str`（SHA-256）; `parse_bundle(text)->GateBundle`; `serialize_bundle(bundle)->str`; version 検証・必須キー検査（秘密情報フィールドは存在禁止） |
| `gatekeeper.py` | 4 層判定エンジン | `GateRequest` (`case_id, text, parts, scope, checklist_id, sensitivity, privacy_mode, evidence_ids, requested_action?`); `GateDecision` (`action, route_layer, score, threshold, escalation, ood, certificate: TrustCertificate, reasons, cost_estimate`); `TrustCertificate` dataclass／`to_dict()`; `Gatekeeper(bundle, policy, oracle_fn=None, clock_fn=None)`; `evaluate(request)->GateDecision`; `Layer1Guard(rules).check(request)->Layer1Result`; 純粋コアのフロー（Layer 1 → Layer 1.5 → Layer 2 → Layer 3）を注入関数で実現 |
| `__init__.py` | 公開 API | 上記の安定最小集合をエクスポート（後方互換のため `__all__` 明示） |

### 6.3 `GateRequest` / `GateDecision` / Trust Certificate JSON

Trust Certificate の必須フィールド（JSON 例）:

```json
{
  "certificate_version": "p4-trust-cert-1.0",
  "decision_id": "dec_0001",
  "timestamp_utc": "2026-12-17T00:00:00Z",
  "case_id": "case_0001",
  "action": "APPROVE",
  "route_layer": "L3",
  "scope": {"document_type": "estimate", "case_category": "standard", "language": "ja"},
  "maturity": {"level": "L2", "scope_state": "certified", "promotion_id": "promo_001"},
  "conformal": {
    "alpha": 0.05,
    "threshold_lambda": 0.031,
    "n_calibration": 100,
    "n_min": 19,
    "empirical_calibration_risk": 0.0,
    "valid": true
  },
  "scores": {"risk_score": 0.012, "ood_probability": 0.02, "checklist_max_fail_probability": 0.012},
  "ood": {"flag": false, "reason": ""},
  "evidence": [
    {"entry_id": "mem_0012", "version": "v3", "valid_from": "2026-12-01", "valid_to": null,
     "source_sha256": "...", "sensitivity": "internal"}
  ],
  "escalation": {"to": "none", "reason": ""},
  "privacy": {"mode": "standard", "local_only": false, "confidential_external_transmissions": 0,
              "ocr_engine": "none"},
  "drift": {"beta_sprt_status": "continue", "cumulative_llr": 0.12, "upper_bound": 4.595, "lower_bound": -2.303,
            "bernoulli_status": "continue", "last_audit_seq": 42},
  "rationale": "金額・押印・最新版のチェックを満たしたため",
  "cost": {"input_tokens": 1573, "output_tokens": 0, "estimated_cost_usd": 0.0001573, "latency_ms": 1320.0},
  "bundle_hash": "sha256:<hex>",
  "audit_ref": "audit_0001"
}
```

- `action` は文字列 `"APPROVE" | "REJECT" | "DEFER"`。
- 根拠（`evidence`）には必ず `entry_id`・版/有効期間・`source_sha256`・`sensitivity` を含める。
- strict privacy mode では `privacy.mode="strict_privacy"`、`confidential_external_transmissions` は必ず 0 の実数値（実測カウンタ）を記録。
- 秘密情報・API キー・個人のローカル絶対パスを出力に含めない。

### 6.4 軽量バンドル JSON スキーマ

```json
{
  "bundle_version": "p4-bundle-1.0",
  "bundle_id": "gate_estimate_v1",
  "created_at_utc": "2026-12-17T00:00:00Z",
  "rules": [
    {"id": "L1_NO_STAMP", "when": {"type": "noul_flag", "key": "has_approval_stamp", "equals": false},
     "action": "DEFER", "reason": "押印必須", "priority": 10}
  ],
  "checklist": {
    "checklist_id": "estimate_review_v1",
    "questions": {
      "amount_consistent": {"type": "noul", "instructions": "...", "polarity": "fail_if_false"},
      "document_type": {"type": "choice", "instructions": "...", "criteria": {"...": "..."}}
    }
  },
  "evidence_manifest": {
    "entries": [
      {"entry_id": "mem_0012", "topic": "estimate_limit", "valid_from": "2026-12-01", "valid_to": null,
       "supersedes": ["mem_0007"], "source_sha256": "...", "sensitivity": "internal"}
    ]
  },
  "conformal": {"alpha_primary": 0.05, "alpha_secondary": 0.01, "thresholds": {"0.05": 0.031},
                "n_calibration": 100, "n_min": {"0.05": 19, "0.01": 99}},
  "maturity": {"level": "L1", "policy": {"shadow_min_n": 100, "kappa_min": 0.80,
               "ood_recall_min": 0.90, "rolling_n": 200},
               "sprt": {"alpha_s": 0.01, "beta_s": 0.10, "theta0": 0.5, "theta1": 0.75, "concentration": 2.0}},
  "providers": {"decision": "opencode-go", "system2": "gemini-3.8-flash", "env_refs": ["OPENCODE_GO_API_KEY"]},
  "pricing": {"gemini-decision-2": {"input_per_m": 0.10, "output_per_m": 0.0}},
  "bundle_hash": "sha256:<hex>"
}
```

- バンドルは **秘密情報を含まない**（環境変数名の参照のみ）。Git 差分監査可能な UTF-8 JSON（canonical: `sort_keys=True`, 区切り`,`/`:` 固定）とし、`bundle_hash` は `bundle_hash` フィールドを除く canonical JSON の SHA-256。
- `Gatekeeper` はバンドル受領時にスキーマ版・必須キー・ハッシュ整合を検証し、不正なら `BundleValidationError`。読込 I/O は Layer 2 CLI のみが行う（Layer 1 は文字列/辞書のみ）。

### 6.5 成熟度状態機械（`maturity.py`）

- 状態遷移: `L0 → L1 → L2 → L3` は条件付き昇格（`promote()` は policy 未達で例外/拒否を返す）。`L1 → L0`（初期検証差し戻し）、`L2/L3 → L1`（自動降格）と `L1 → L0`（重大不備）を許可。`L0` 以外への飛び級禁止。
- `demote()` は `trigger ∈ {"beta_sprt_h1", "bernoulli_sprt_h1", "hard_trigger", "calibration_stale"}` を受け取り、対象スコープを L1 に落とし、`demotion_history` へ追記する（タイムスタンプは `clock_fn` 注入）。
- `n_cal < n_min(α)` のときは `can_auto_decide()` が無条件 `False`（成熟度に関わらず自動承認不可）。
- 純粋関数としての `promote/demote/can_auto_decide` は副作用なし。永続化は Layer 2 store が担当。

### 6.6 CLI `sys1-gate` と MCP ツール契約（Stage 4 実装・インターフェース凍結）

- **CLI サブコマンド（予定）**: `sys1-gate evaluate --input <json> [--bundle <path>] [--dry-run]`、`shadow`、`cert`、`sleep`、`undo`、`mcp`。
  - 出力は UTF-8 強制（Windows でも読めるよう `PYTHONUTF8`/再構成）、JSON は Trust Certificate 形式。
  - 書込みを伴う操作は **`--dry-run` 既定**、適用は明示フラグ（例 `--apply`）がある場合のみ。適用前後を Undo ジャーナルへ記録。
- **MCP ツール（3–4 個、Layer 2）**:
  1. `gate_evaluate`: 判定リクエスト→ Trust Certificate 返却（純粋評価、dry-run 既定）。
  2. `gate_teach`: 人間赤入れ（結論＋一言理由 Rationale）を `MemoryEntry`/マニフェスト案として記録（dry-run 既定、`apply` 明示時のみ書込）。
  3. `gate_trust_report`: 成熟度・Conformal 閾値・SPRT 状態・最近の監査・降格履歴の要約。
  4. `gate_sleep`（または `gate_undo`）: 睡眠キュレーション起動または直前トランザクションの Undo（dry-run 既定・監査ログ）。
- TDQS 6 次元（Tool Description Quality Standard）に沿った説明・入出力スキーマ、エラー応答、秘密情報の非漏洩を必須とする。

### 6.7 Paper 3 `systemone_memory` 接続契約

- **依存方向**: `systemone_gate` → `systemone_memory`（`MemoryStore` Protocol と `MemoryEntry`/`MemoryManifest`/`ManifestDecision` を再利用）＋ `systemone_pathfinder` の純粋モジュール。`systemone_memory` 側は `systemone_gate` に依存しない。
- **根拠読出し**: 判定前に `list_entries(include_inactive=False)` から `valid_to is None or valid_to > decision_time`、`sensitivity ∈ {public, internal}`（strict privacy mode では特に）かつ `status == "active"` なエントリのみを根拠候補にする。旧版（`superseded_by` / `archive`）は根拠に使わない。使用した ID を Trust Certificate の `evidence` に記録。
- **学習・赤入れ**: `gate_teach` / 睡眠サイクルは `curate_memory()` の出力マニフェストを `FileMemoryStore.apply(manifest)` に適用（`expected_revision` 楽観ロック、Stale 時再生成）。規程改訂は `supersedes` と `valid_from/valid_to` で表現し、赤入れ理由は `source` / `extra.rationale` に保存。`derived_from` DAG を破らない。
- **矛盾検知**: 同一トピック内の矛盾・割れは Paper 2 の `HodgeRank` / `CurlRatio` 閾値超過で人間確認キューへ。自動決定には使わない。
- **Undo**: Paper 3 のファイル型ストア `.sys1_undo_log.json` と整合する Undo ジャーナルで、`gate_teach`・バンドル適用・睡眠更新をロールバック可能にする。物理削除は明示操作のみ（Paper 3 §7 に従う）。
- **再較正**: 睡眠更新後のルーブリック／決定論ルール／較正閾値は回帰テスト全通過後にのみ新バンドルとして採用。テスト結果とハッシュを監査ログへ。

### 6.8 エラー分類・破綻境界時の挙動

| 例外/状況 | 発生箇所 | ゲート挙動 |
| :--- | :--- | :--- |
| `MediaTokenAssertionError` | クライアント（画像/PDF トークン欠落） | 呼び出し失敗扱い、自動承認せず `DEFER`/エラーログ（キー非出力） |
| `InsufficientCalibrationError` | `conformal.py`（$n<n_{\min}$） | 自動承認禁止（全 `DEFER`）、昇格拒否 |
| `BundleValidationError` | `bundle.py` | 判定不能、fail-closed `DEFER` |
| `Layer1` 絶対違反 | Layer 1 | 即 `REJECT` または privacy 隔離 |
| OCR 不能・e2b 不能・矛盾 | strict privacy ローカル前段 | クラウド送信せず fail-closed ローカル `DEFER`/隔離 |
| VLM 解析不能・タイムアウト | Layer 2 | 当該案件は不正解記録＋`DEFER` |
| SPRT `ACCEPT_H1` | `drift.py` → Layer 3 | 即時自動降格（対象スコープ→L1）＋ `transition` Bisect 起動 |
| 未解決矛盾 `CurlRatio > 0.15` | 根拠層 | 人間確認へ `DEFER`、自動確定しない |

---

## 7. Stage 2 受入基準（実装・テストの合格条件）

1. `src/systemone_pathfinder/` の `ContentPart`・`DecisionClient.decide` 型拡張、`SystemOneHttpClient`/`GeminiDecisionClient` の確定スキーマ対応、モック HTTP による画像トークン欠落検知テストを作成。既存 143 unittest + 6 pytest が 1 件も壊れない。
2. `src/systemone_gate/`（`conformal.py`, `maturity.py`, `drift.py`, `bundle.py`, `gatekeeper.py`）を外部依存ゼロ・I/O なし・`oracle_fn` 注入で実装。全関数型ヒント＋Docstring。
3. 固定シード合成検証 `experiments/exp_p4_g0_synthetic.py`（API コスト $0）で次を検証し、`experiments/p4_g0_synthetic_results.json` とレポートを出力:
   - Prop 1: 共有メディア $M$ のコスト式・ブレイクイーブン $M^*$（合成パラメータ）。
   - Prop 2: Modality/Model Escalation の $q^*$・精度劣化上界（画素縮小命題が撤回済みであることの回帰確認を含む）。
   - Prop 3: 交換可能合成データで有限サンプル誤承認率 $\Pr(\text{FA})\le\alpha$ を経験検証（多数シード）。$N_{\min}$ 未満で `InsufficientCalibrationError`。
   - Prop 4: 汚染付き根拠ストリームで清浄化のリスク差が下界を満たすこと。
   - Prop 5: Beta-Density/Bernoulli SPRT 自動降格の誤警報・検知遅延、`transition` Bisect 変化点特定。
   - 3 破綻境界（根拠不在・高頻度シフト・小サンプル）の挙動。
4. `unittest` 全件 PASS、`pytest` 全件 PASS、`ruff check src --select E9,F` 0 件、`mypy src/systemone_pathfinder --ignore-missing-imports --exclude "(cli|mcp_server)\.py"` 0 件。
5. セッション引き継ぎ用の内部進捗記録を更新する。秘密情報・内部ファイルの公開物混入なし。無断 `git push` なし。

---

## 8. 保証しないこと・既知の限界

- 本書の Conformal 保証は**交換可能データにおける周辺誤承認リスク**のみ。条件付き誤承認率、クラス別・グループ別公平性、分布シフト後の保証は対象外（検知・降格で緩和するが露出ゼロではない）。
- Stage 0 パイロットは合成クリーン小標本（画像 20・PDF 5・音声 4、正例少数）であり、ECE/Brier と 100% 正答率は楽観的。実 OCR・歪み・ノイズ・低画質・動画は未検証（Stage 3 で必須評価）。動画ペイロードは Stage 0 未検証であり、本実験の主評価に含めない。
- 価格仮定は概算。レイテンシの Stage 0 単発値は分散が大きく、優劣の根拠にしない（Stage 3 で反復計測）。
- `gemini-3.8-flash` の思考トークンは変動が大きく（Stage 0 で 0〜428）、コストは上振れし得る。高価格モデルの使用は禁止する。
- ローカル `strands-decider-e2b` は画像未学習であり視覚判定能力を主張しない。あくまでローカル OCR テキスト＋決定論ガードによる機密隔離前段である。ローカル OCR の精度限界は strict privacy mode の `DEFER` 率・再現率として誠実に報告する。
- 3 層プライバシー境界の「機密外部送信 0」は `strict_privacy` アームかつ送信監査ログ実測に限る。standard 経路や第三者再現経路で送信した件数は隠さずカウント・報告する。

---

## 9. 追記ログ

- **2026-12-17（Rev.1.0 凍結・Stage 1 完了）**: 初版凍結。Stage 0 実測（seed=20261216、`experiments/p4_stage0_pilot_results.json`）を反映し、画素縮小 Progressive Resolution 仮説（α_px）を撤回して Modality/Model Escalation 命題へ再定義。ユーザー確認済みの設計分岐: 目標 α = 主 0.05・副 0.01、本実験 N=200（較正 100 / テスト 100）、ローカル前段 = 決定論ルール＋ローカルテキスト層/`e2b`＋fail-closed＋軽量ローカル OCR（Tesseract 5.x 第一候補、RapidOCR CPU 代替、現状 OCR エンジン未導入のため Stage 2/3 で導入）。詳細な評価面は `docs/24_paper4_eval_prereg.md`。
- **2026-12-17（Stage 2–4 実装整合）**: `MaturityLevel` の表記を実装に合わせ `L0_INITIAL` へ統一（旧表記 `L0_LOW` は `parse_maturity_level` の別名として受理）。その他の凍結内容に変更なし。
