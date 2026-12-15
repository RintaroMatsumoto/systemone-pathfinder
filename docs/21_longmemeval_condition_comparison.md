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
| ハイブリッド uncertain_only | 0.574 | 0.463 | 0.537 | 0.324 | 1.91 |
| ハイブリッド always | 0.559 | 0.463 | 0.537 | 未実施 | 1.94 |
| クラウド単独（gemini-decision-1, 0.4） | 0.412 [0.294, 0.538] | 0.397 | 0.603 | 0.382 / 0.294 | 1.37 |

ハイブリッド = ローカル Stage 2/3 ＋ 上位モデル（クラウド）への Stage 3 エスカレーション。
`always` は全 Stage 3 クラスタ、`uncertain_only` は曖昧ペア・高い CurlRatio・僅差のときだけエスカレーションする。

## 2. 検定（質問単位の McNemar 正確検定）

| 比較 | 最新根拠保持 | QA 正答 |
| :--- | ---: | ---: |
| ローカル vs クラウド | 0.706 vs 0.412, **p = 3.6×10⁻⁵**（ローカル優位） | 0.500 vs 0.382, p = 0.077 |
| ルール vs クラウド | 1.000 vs 0.412, **p = 1.8×10⁻¹²** | 0.632 vs 0.382, **p = 4.9×10⁻⁴** |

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

## 4. 再現

```powershell
# ローカル判定＋クラウドエスカレーション（.env の DECIDER_ENDPOINT がローカル判定サーバーを指すこと）
py experiments/longmemeval_harness.py --provider systemone --stage3-provider gemini `
  --escalation-mode uncertain_only --limit 68 --offset 10 --keep-threshold 0.4 `
  --out experiments/longmemeval_68_hybrid_uncertain.json

# 条件間のペア比較
py experiments/compare_longmemeval_conditions.py experiments/longmemeval_68_systemone.json experiments/longmemeval_68_gemini_qa_offset10.json
```
