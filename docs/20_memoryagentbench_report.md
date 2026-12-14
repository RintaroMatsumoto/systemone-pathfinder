# 20. MemoryAgentBench（Conflict Resolution / FactConsolidation）評価レポート

- 作成: 2026-12-14
- 位置づけ: [18_sleep_memory_eval_prereg.md](18_sleep_memory_eval_prereg.md) の副次評価（変更事実の多段）
- ハーネス: `experiments/memoryagentbench_harness.py`（回帰テスト: `experiments/test_memoryagentbench_harness.py`）
- 生データ: `experiments/mab_rule_all.json` / `experiments/mab_gemini_sh_6k.json`

## 1. 目的

知識更新を含む長い文脈で、睡眠型記憶キュレーションが「答えを含む最新の事実」を残せるかを測る。
LongMemEval が会話ログなのに対し、こちらは番号付きの事実リストで、同じ関係について古い値と新しい値が
混在する（Conflict Resolution）。

## 2. データ

- `ai-hyz/MemoryAgentBench`（Hugging Face・公開）の `Conflict_Resolution` parquet を使用。
- 8 条件 = `factconsolidation_{sh,mh}` × `{6k, 32k, 64k, 262k}`。各条件 100 問。
- `sh` と `mh` は同一文脈で質問のみ異なる（`context_sha` で確認済み）。
- データは `experiments/data/memoryagentbench/` に置き、リポジトリには含めない（`.gitignore` 済み）。

## 3. 方法

- **1 事実 = 1 記憶エントリ**。`topic` は事実文の主語キー（最初の動詞より前）とし、
  クラスタリングを話題内に限定して O(n²) を避ける（262k 条件は 18,332 事実）。
- 条件:
  - `none`: 追記型（キュレーションなし）
  - `rule`: LEDGER 風キーワードルール（モデル呼び出しなし）
  - `gemini`: 判定モデル `gemini-decision-1`（クラウド）
  - ローカル e2b は本セッションでは判定サーバーが起動していないため未実行。
- 指標:
  - **最新根拠保持率**: 正解文字列を含む最後の事実が `keep` された割合（近似・後述の限界あり）
  - any 根拠保持率 / stale（古い版）保持率 / 削減率 / API 呼び出し数 / 実行時間
  - 95% CI は Clopper-Pearson 正確区間

## 4. 結果

### 4.1 キーワードルール条件（全 8 条件・決定的）

| 条件 | 事実数 | 保持 | 削減率 | 最新根拠保持 [95% CI] | any 根拠保持 | 古い版保持 | 呼び出し |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| sh_6k | 455 | 296 | 0.349 | 0.980 [0.930, 0.998] | 1.000 | 0.623 | 248 |
| mh_6k | 455 | 296 | 0.349 | 0.950 [0.887, 0.984] | 0.980 | 0.648 | 248 |
| sh_32k | 2,310 | 1,471 | 0.363 | 0.910 [0.836, 0.958] | 0.990 | 0.578 | 1,319 |
| mh_32k | 2,310 | 1,471 | 0.363 | 0.900 [0.824, 0.951] | 0.940 | 0.639 | 1,319 |
| sh_64k | 4,580 | 2,856 | 0.376 | 0.980 [0.930, 0.998] | 0.990 | 0.615 | 2,757 |
| mh_64k | 4,580 | 2,856 | 0.376 | 0.950 [0.887, 0.984] | 0.980 | 0.641 | 2,757 |
| sh_262k | 18,332 | 10,744 | 0.414 | 0.940 [0.874, 0.978] | 0.990 | 0.535 | 25,611 |
| mh_262k | 18,332 | 10,744 | 0.414 | 0.860 [0.776, 0.921] | 0.880 | 0.684 | 25,611 |

### 4.2 判定モデル条件（`gemini-decision-1`）

| 条件 | 事実数 | 保持 | 削減率 | 最新根拠保持 [95% CI] | any 根拠保持 | 呼び出し | 実行時間 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| sh_6k（temp 既定） | 455 | 296 | 0.349 | 0.520 [0.418, 0.621] | 0.930 | 247 | 125 s |

- 32k 以降の判定モデル条件は、同一ペイロードの QPS 制限（HTTP 429）で実行が中断した（未完了）。
- 追記型（`none`）は定義上すべて残るため、最新根拠保持 = 1.000・削減率 = 0。

## 5. 考察

1. **判定モデルは「内容だけ」では新旧を決められない。** 事実リストには版番号や日付がなく、
   並び順だけが新しい/古いを表す。DecisionSorter は到着順を受け取らないため、0.520 はほぼ機会水準
   （2 択なら 0.5）と解釈できる。
2. **ルール条件の高さは「賢さ」ではなく同点時の安定性。** ルールは比較に明確な差がなければ同点を返し、
   安定ソートが入力順（= 到着順）を保つ。結果として 0.86〜0.98 と高い。
3. **したがって、上位モデルへのエスカレーションでは解決しない。** これは能力の不足ではなく
   情報（到着順・`valid_from`）の欠落であり、Stage 3 に順序情報を渡すのが自然な対策になる。
4. **根拠特定の限界**: 正解文字列は無関係な事実にも多数現れる（6k で 100 問中 77 問が複数ヒット）。
   最新根拠保持率の絶対値は参考値であり、条件間の比較のみ意味を持つ。
   QA（残存記憶から回答を生成し正解文字列の包含で採点）を主指標とするのが望ましいが、
   API レート制限のため本レポートでは未実施。

## 6. 再現

```powershell
# データ取得（初回のみ）
py -c "from huggingface_hub import hf_hub_download; hf_hub_download('ai-hyz/MemoryAgentBench', 'data/Conflict_Resolution-00000-of-00001.parquet', repo_type='dataset', local_dir='experiments/data/memoryagentbench')"

# ルール条件（全 8 条件）
py experiments/memoryagentbench_harness.py --provider rule --out experiments/mab_rule_all.json

# 判定モデル条件（.env の DECIDER_* をクラウドに向けた上で）
py experiments/memoryagentbench_harness.py --provider gemini --sources factconsolidation_sh_6k --out experiments/mab_gemini_sh_6k.json
```

## 7. 残課題

- 32k/64k/262k の判定モデル条件（QPS 制限のため中断。`DECIDER_MIN_INTERVAL_SEC` を上げて再試行）
- ローカル e2b 条件（判定サーバー起動後）
- QA の実行（レート制限が空いたタイミングで）
