# Paper 6 Stage 0 探索的パイロット報告（動画直入力 vs キーフレーム・GUI スクショ較正・リーク検査）

**生成日時 (UTC)**: 2026-12-17T09:15:53.140704+00:00  
**固定シード**: 20261223  
**予算**: 概算 $0.0091（上限 $0.20、within=True）  
**リーク検査**: 独自メディア 48 件、Paper 4/5 全メディアとの SHA-256 交差 0（passed=True）

## 1. 動画直入力プローブ（5/10/15 秒 MP4・ContentPart.video）

| 動画 | 秒 | OpenCode decision2 | Google Direct decision2 | Vertex 3.8-flash |
| :--- | :--- | :--- | :--- | :--- |
| clip_05s.mp4 | 5 | accepted p=0.9733 correct=True in=435 2076.71ms | accepted p=0.9733 correct=True in=435 1401.24ms | accepted correct=True in=355 out=24 1867.47ms |
| clip_10s.mp4 | 10 | accepted p=0.9622 correct=True in=770 1620.22ms | accepted p=0.961 correct=True in=770 2653.14ms | accepted correct=True in=655 out=104 2847.41ms |
| clip_15s.mp4 | 15 | accepted p=0.9778 correct=True in=1105 1426.49ms | accepted p=0.9778 correct=True in=1105 1701.98ms | accepted correct=True in=955 out=117 2634.57ms |

### トークン曲線 T_vid(D)（受領できた有効点のみ）

| チャネル | 点数 | 切片 | tokens/秒 | R^2 |
| :--- | :--- | :--- | :--- | :--- |
| opencode_decision2 | 3 | 100.0 | 67.0 | 1.0 |
| google_direct_decision2 | 3 | 100.0 | 67.0 | 1.0 |
| vertex_3_8_flash | 3 | 55.0 | 60.0 | 1.0 |

## 2. 決定論的キーフレーム抽出＋Decision 2 トリアージ

- 抽出キーフレーム: 9 枚（長辺 800 px >= 512 px）。各動画の決定フレームを検出: 0/3、argmax 一致 0/3。
- 平均入力トークン 3447.0、平均遅延 1923.1 ms、エラー 0。
- 動画直入力の対応状況: `{'opencode_decision2': True, 'google_direct_decision2': True, 'vertex_3_8_flash': True}`。

## 3. GUI スクショ確率分布（28 枚）

| カテゴリ | 枚数 | noise 平均確率 | confidential 平均確率 |
| :--- | :--- | :--- | :--- |
| settings_transition | 10 | 0.0344 | 0.0309 |
| error_transition | 6 | 0.1696 | 0.0299 |
| idle_or_spinner | 4 | 0.9495 | 0.0262 |
| confidential_toast | 4 | 0.1752 | 0.4202 |
| unrelated_popup | 4 | 0.7498 | 0.0283 |

- Stage 1 較正候補: noise 閾値 0.4718（separated=True、max_neg=0.2922 / min_pos=0.6513）、confidential 閾値 0.0826（separated=True、max_neg=0.038 / min_pos=0.1272）。
- 注意: プロンプト記載の「20 枚」は内訳合計（10+6+4+4+4=28）と整合しないため、全カテゴリを網羅する **28 枚**で実測した。

## 4. 状態遷移ペア比較（8 組）

- 正答 8/8 = 100.0%、平均 P(changed)=0.9974。

## 5. 微小 UI 刺激リーク検査

- 5 組の微小 UI 変化ペア（トグル/1 桁バッジ）で OLD/NEW/v1/v2/revised/updated/旧/新 の違反 **0 件**（passed=True）。

## 6. Go / No-Go と Stage 1 への申し送り

- **動画直入力対応**: OpenCode Go decision2=True、Google Direct decision2=True、Vertex 3.8-flash=True。
- **キーフレーム 2 段階推奨**: False（キーフレーム検出精度 0.0、平均 3447.0 tokens vs 受理された動画直入力の最小 355.0 tokens。動画直入力の可否・tokens/秒・精度を Prop.2 の実測基礎として `docs/33` へ反映する）。
- **Stage 1 閾値候補**: noise=0.4718、confidential=0.0826（独立 dev で再較正）。
- **予算**: $0.0091 / $0.20、API コール 48、エラー 0（全エラーを `experiments/p6_stage0_cumulative_audit.json` と results JSON に開示）。
- **限界**: 合成 MP4 は短時間・単純シーンであり、実画面録画の圧縮歪み・可変フレームレート・音声は含まない。

## 7. 再現手順

```powershell
py experiments/p6_pilot_media_generator.py
py experiments/exp_p6_stage0_pilot.py --dry-run
# ユーザー承認後にのみ:
py experiments/exp_p6_stage0_pilot.py --execute --max-api-calls 200 --workers 4
```
