# 21. LongMemEval（oracle・knowledge-update）条件比較

- 作成: 2026-12-15
- データ: LongMemEval oracle（knowledge-update 78 問のうち offset 10 以降の 68 問を保留テストスライスとして使用）
- ハーネス: `experiments/longmemeval_harness.py`（比較: `experiments/compare_longmemeval_conditions.py`）
- 生データ: `experiments/longmemeval_68_*.json`

## 1. 比較表（同一 68 問）

| 条件 | 最新根拠保持 [95% CI] | 根拠保持 | 削減率 | QA 正答（生 / UNKNOWN除外） | 平均 API 呼出 |
| :--- | ---: | ---: | ---: | ---: | ---: |
| キーワードルール | 1.000 [0.947, 1.000] | 0.500 | 0.500 | 0.632 / 0.529 | 2.00 |
| ローカル e2b（しきい値 0.4） | 0.706 [0.583, 0.810] | 0.463 | 0.537 | 0.500 / 0.397 | 1.47 |
| ハイブリッド uncertain_only | 0.574 [0.448, 0.693] | 0.463 | 0.537 | 0.324（審判修正後） | 1.91 |
| ハイブリッド always | 0.559 [0.433, 0.679] | 0.463 | 0.537 | 未実施 | 1.94 |
| クラウド単独（gemini-decision-1, 0.4） | 0.412 [0.294, 0.538] | 0.397 | 0.603 | 0.382 / 0.294 | 1.37 |

ハイブリッド = ローカル Stage 2/3 ＋ 上位モデル（クラウド）への Stage 3 エスカレーション。
`always` は全 Stage 3 クラスタ、`uncertain_only` は曖昧ペア・高い CurlRatio・僅差のときだけエスカレーションする。

## 2. 検定（質問単位の McNemar 正確検定）

| 比較 | 最新根拠保持 | QA 正答（生 / UNKNOWN除外） |
| :--- | ---: | ---: |
| ローカル vs ハイブリッド uncertain_only | 0.706 vs 0.574, **p = 0.035**（ローカル優位・12/3） | 生 0.500 vs 0.324† / 除外 0.397 vs 0.324, p = 0.267（9/4） |
| ローカル vs ハイブリッド always | 0.706 vs 0.559, **p = 0.021**（ローカル優位・13/3） | 未実施 |
| ローカル vs クラウド | 0.706 vs 0.412, **p = 3.6×10⁻⁵**（ローカル優位・22/2） | 生 0.500 vs 0.382, p = 0.077 / 除外 0.397 vs 0.294, p = 0.119（11/4） |
| ルール vs ローカル | 1.000 vs 0.706, **p = 1.9×10⁻⁶**（ルール優位・20/0） | 生 0.632 vs 0.500, **p = 0.022** / 除外 0.529 vs 0.397, **p = 0.012**（10/1） |
| ルール vs クラウド | 1.000 vs 0.412, **p = 1.8×10⁻¹²**（ルール優位・40/0） | 生 0.632 vs 0.382, **p = 4.9×10⁻⁴** / 除外 0.529 vs 0.294, **p = 8.6×10⁻⁴**（19/3） |

† ハイブリッド uncertain_only の QA は審判プロンプト修正後に実行したため、生値同士（p = 0.012）ではなく UNKNOWN 除外列（0.397 vs 0.324, p = 0.267）が公平な比較になる。一方、最新根拠保持率は審判非依存であり、エスカレーションによる有意な悪化（uncertain_only: p = 0.035 / always: p = 0.021）が統計的に確認された。

## 3. 所見

1. **エスカレーションは精度を上げず、むしろ下げる。** 根拠保持と削減率は Stage 2（ローカル）が決めるため
   変わらないが、最新版保持は 0.706 → 0.57 に低下する。上位モデルは「どちらが新しいか」を
   より積極的に――かつ誤って――判定する。
2. これは MemoryAgentBench の所見（内容だけでは新旧を判定できない）と一致する。
   到着順・`valid_from` を Stage 3 に渡さない限り、モデルを強くしても解決しない。
3. **主因は Stage 2 の誤棄却**のまま: 根拠保持は全条件で約 0.46（2 セッションのうち 1 つ）。
4. `uncertain_only` は `always` とほぼ同じコスト（エスカレーションしたクラスタ 0.441 vs 0.471）で
   精度も同等（0.574 vs 0.559、差はノイズの範囲）。
5. QA は LLM 審判の UNKNOWN 誤判定があるため、保守的な「UNKNOWN 除外」列も併記する。
   ハイブリッド uncertain_only の QA は 0.324（審判プロンプト修正後の実行なので「UNKNOWN 除外」列と比較:
   ローカル 0.397、ルール 0.529、クラウド 0.294）。ハイブリッド always の QA は未実施。

## 4. Stage 3 時間メタデータ連携の検証（2026-12-16 追補・同一 68 問・ローカル e2b）

`valid_from`（セッション日時）と入力到着順 `[Arrival #N]` を Stage 3 へ連携する 4 モードを、ローカル e2b（`keep_threshold = 0.4`）で比較した。生データ: `experiments/longmemeval_68_systemone_temporal_{prompt,prior1,meta,meta_qa}.json`。

| Stage 3 モード（ローカル e2b, 0.4） | 最新根拠保持 [95% CI] | 根拠保持 | 削減率 | QA 正答（審判修正後 / -UNK） | 平均 API 呼出 | 対 `content_only` McNemar（最新根拠） |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| `content_only`（従来） | 0.706 [0.583, 0.810] | 0.463 | 0.537 | 0.500 / 0.397 | 1.47 | — |
| `prompt`（日時・到着順をプロンプト提示） | **0.882 [0.781, 0.948]** | 0.463 | 0.537 | **0.456‡** | 1.47 | **p = 4.9×10⁻⁴**（12 勝 0 敗） |
| `prompt_prior (w=1.0)`（提示＋ログオッズ事前） | **0.882 [0.781, 0.948]** | 0.463 | 0.537 | **0.456‡** | 1.47 | **p = 4.9×10⁻⁴**（12 勝 0 敗） |
| `metadata_only`（日時・到着順で決定論ソート） | **0.882 [0.781, 0.948]** | 0.463 | 0.537 | **0.456 [0.335, 0.581]** | **1.00** | **p = 4.9×10⁻⁴**（12 勝 0 敗） |

‡ `prompt` / `prompt_prior` / `metadata_only` の 3 モードは全 68 問の残存記憶 ID 集合（`kept_ids`）が 100% 完全一致（差分 0 問）のため、`metadata_only` で実行した Vertex 68 問 QA（審判プロンプト修正後、`UNKNOWN` 誤正解 0 件、31/68 = 0.456）が 3 モード共通の QA 値となる。

- **Stage 3 誤りの完全解消**: `prompt` / `prompt_prior` / `metadata_only` の 3 モードは 68 問すべてで完全一致（0 勝 0 敗）し、従来 Stage 3 で取り違えていた 12 問を 1 問も退行させることなく全回復した（p = 4.9×10⁻⁴）。残る 8 問（11.8%）はすべて Stage 2 の誤棄却である。
- **QA 正答（UNKNOWN 除外・審判修正後でのペア McNemar 検定）**: ローカル e2b + 時間連携（**0.456**）は、クラウド単独（0.294, **p = 0.019**, 15 勝 4 敗）および同じ修正後審判で測ったハイブリッド `uncertain_only`（0.324, **p = 0.022**, 11 勝 2 敗）を有意に上回った。従来のローカル `content_only`（0.397）に対しても +5.9pt 改善（p = 0.344, 7 勝 3 敗）し、ルール条件（0.529）との差も非有意水準（p = 0.0625, 0 勝 5 敗）まで縮まった。
- **反証テスト（到着順逆転・`experiments/stage3_temporal_reversal_e2b*.json`）**: 本文に明示的な版番号（`第1版〜第3版`）がある 8 トピックを逆順（`v3→v2→v1`）で投入した場合、ローカル e2b は `content_only + symmetric=True` で **8/8（100%）** を達成する一方、`symmetric=False` は位置バイアスにより 3/8（37.5%）、`prompt` は 2B モデルが `[Arrival #N]` に引きずられ 2/8（25.0%）、`prompt_prior` / `metadata_only` は 0/8（0.0%）となった。したがって **追記ストリーム（時刻・到着順が信頼できるログ）では `metadata_only`（API 0 発）または `prompt`、順序が破損した移行コーパスでは `content_only + symmetric_eval=True`** と明確に使い分けるのが最適解となる。

## 5. 再現

```powershell
# ローカル判定＋クラウドエスカレーション（.env の DECIDER_ENDPOINT がローカル判定サーバーを指すこと）
py experiments/longmemeval_harness.py --provider systemone --stage3-provider gemini `
  --escalation-mode uncertain_only --limit 68 --offset 10 --keep-threshold 0.4 `
  --out experiments/longmemeval_68_hybrid_uncertain.json

# 条件間のペア比較
py experiments/compare_longmemeval_conditions.py experiments/longmemeval_68_systemone.json experiments/longmemeval_68_gemini_qa_offset10.json
```
