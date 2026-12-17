# Paper 6 Stage 3 本実験ベンチマーク報告（Exp M1–M4）

**生成日時 (UTC)**: 2026-12-17T14:18:28.493420+00:00  
**シード**: M1 dev 20261224 / test 20261225、M2 dev 20261226 / test 20261227、M3 20261228、M4 20261229  
**リーク検査**: SHA-256 交差 0、dev/test 交差 0、刺激リーク違反 0（passed=True）  
**API 使用量（有効実行・再構成）**: 1302 コール（キャッシュヒット 16 は別掲）、入力 3,021,955 / 出力 38,214 トークン、list-price 概算 $1.2830（うち Vertex 課金対象 $1.1097、OpenCode Go 実額 $0）、上限 $5.00、within=True、内部リトライ/エラーイベント 3 件（M1 2 / M2 1、最終結果行はエラー 0）

## 1. 確認的主検定 C1–C4（Holm 補正）

| ID | 比較 | 結果 | raw p | Holm p | 判定 |
| :--- | :--- | :--- | ---: | ---: | :--- |
| C1 | Proposed vs Append-Only（M1 30 QA） | 30/30 vs 25/30 | 0.0625 | 0.1250 | not supported |
| C2 | Proposed vs Uniform Frames（M2 40 QA） | 17/40 vs 27/40 | 0.0213 | 0.0638 | not supported（非劣性ゲート=False） |
| C3 | 単発 vs 3票対称 Bisect（M3 16 視覚ストリーム、変化点絶対誤差） | 平均 0.0 vs 0.125 | 1.0000 | 1.0000 | not supported |
| C4 | 完全 DAG パージ vs 浅い単層削除（M4 20 フィクスチャ、残留 0 成否） | 20/20 vs 0/20 | 1.91e-06 | 7.63e-06 | supported |

- C2 Newcombe ペア差 95% CI: [-0.4097, -0.0643]（差 -0.25、非劣性マージン −0.10、ゲート=False）。
- C2 補助コスト Wilcoxon（Uniform vs Proposed のクリップ別入力トークン、平均 5469.0 vs 6699.8）: p=3.20e-05（確認的 Holm 家族外・記述）。

## 2. Exp M1: Computer-Use スクショ睡眠キュレーション

- dev 校正（30 枚）: $\tau_{\mathrm{noise}}$=0.7651（Youden J=1.0）、$\tau_{\mathrm{conf}}$=0.4973（Recall=1.0, Spec=1.0）。

| 条件 | 正答 | 正答率 [95% CI] | 平均保持フレーム | 親 VLM 機密送信数 | 入力トークン |
| :--- | ---: | :--- | ---: | ---: | ---: |
| append_only | 25/30 | 83.3% [0.652788, 0.943578] | 25.0 | 30 | 802,260 |
| uniform_every5 | 7/30 | 23.3% [0.099338, 0.422837] | 5.0 | 0 | 162,750 |
| ocr_text_sleep | 22/30 | 73.3% [0.541106, 0.877205] | 0.0 | 0 | 11,510 |
| proposed_sleep_memory | 30/30 | 100.0% [0.884297, 1.0] | 5.0 | 0 | 162,810 |

- 二次比較: Proposed vs Uniform McNemar p=2.38e-07、Proposed vs OCR+Text p=0.0078（記述）。
- OCR 空フレーム数: 0（隠さず開示）。
- QA 応答の JSON パース失敗（不正解扱い）: append_only=5, uniform_every5=0, ocr_text_sleep=3, proposed_sleep_memory=0。

## 3. Exp M2: 動画ストリームトリアージ

- dev 閾値（4 クリップ）: $\tau_{\mathrm{video}}$=0.5、$\tau_{\mathrm{keyframe}}$=0.5。

| アーム | QA 正答 | 正答率 [95% CI] | 総入力トークン（アーム） | list コスト | 平均遅延 ms |
| :--- | ---: | :--- | ---: | ---: | ---: |
| video_direct | 32/40 | 80.0% [0.643522, 0.909478] | 14,200 | $0.0302 | 16715.28 |
| uniform_frames | 27/40 | 67.5% [0.508705, 0.814271] | 109,380 | $0.1068 | 18224.56 |
| proposed_keyframe_triage | 17/40 | 42.5% [0.270429, 0.591099] | 133,996 | $0.0503 | 19885.63 |

- QA 応答の JSON パース失敗（不正解扱い）: video_direct=5, uniform_frames=8, proposed_keyframe_triage=7。
- イベント検出（20 クリップ、陽性 16・陰性 4）: Video Direct Decision2 Recall 100.0% / Precision 100.0% / F1 100.0%。Proposed Keyframe Triage Recall 100.0% / Precision 100.0% / F1 100.0%、イベントキーフレーム受理率 0.0%。

## 4. Exp M3: 到着順 vs 逆順・乱順遷移＆堅牢化 transition Bisect

- 到着順 8 ストリーム（metadata_only reference）: 最新フレームを最終到着位置で特定、Stage 3 API 呼出 0。

| 手法 | 平均絶対誤差 | 中央値 | 完全一致率 | 誤差≤1 率 | 平均 API コール |
| :--- | ---: | ---: | ---: | ---: | ---: |
| single_votes1 | 0.0 | 0 | 100.0% | 100.0% | 8.56 |
| votes3 | 0.0 | 0 | 100.0% | 100.0% | 26.06 |
| votes3_symmetric | 0.125 | 0 | 93.8% | 93.8% | 26.0 |

- 逆順＋乱順 16 視覚ストリームの単発 vs 3票対称 Wilcoxon p=1.0000（Holm 1.0000、方向: 堅牢化で誤差が 増加/同等）。完全一致の McNemar p=1.0000（記述）。

## 5. Exp M4: DAG 物理削除・3 破綻境界・反復レイテンシ

- DAG 20 フィクスチャ: 完全パージ成功率 20/20（経路: {'core_purge': 10, 'cli_purge_apply': 5, 'mcp_purge_memory': 5}）、全残留 0=True。浅い単層削除の成功率 0/20。
- 境界 1（微小 1 トグル/1 桁バッジ UI、20 ペア）: 正答率 100.0% [0.831567, 1.0]、Recall 100.0%、失敗基準該当=False。
- 境界 2（画面端 PII/API キートースト 220×48 px、20 画像）: Recall 100.0% [0.831567, 1.0]（$\tau_{conf}$=0.4973）、Precision 100.0%、失敗基準該当=False。
- 境界 3（高頻度ウィンドウ切替 20 ストリーム）: metadata_only 正答率 100.0%（0 コール）vs 視覚比校正答率 0.0%（平均 1.0 コール）、旧状態汚染率 100.0%、失敗基準該当=True。

### 反復レイテンシ（5 反復×3 層）

| 層 | 平均 ms | 中央値 ms | p95 ms | IQR ms |
| :--- | ---: | ---: | ---: | ---: |
| opencode_decision2_image | 790.25 | 791.59 | 893.88 | 86.34 |
| vertex_3_8_flash_image | 22918.1 | 26927.64 | 28088.68 | 7460.46 |
| opencode_decision2_video_5s | 1038.33 | 1026.96 | 1150.68 | 83.65 |

## 6. 負け結果・限界・監査

- 境界失敗フラグ: {'boundary1_tiny_ui_failed': False, 'boundary2_edge_pii_failed': False, 'boundary3_high_frequency_failed': True}。失敗した境界は隠さず論文の Limitations に記載する。
- 合成データのみ（実ユーザー画面・実機密・実 PII なし）。外部 API の価格・レート制限・モデル更新により変動し得る。
- 「機密フレーム外部送信数」は親 VLM（Vertex QA）への送信数。合成画像に対する OpenCode Go Decision2 の Stage 2 ゲート呼び出しは別会計であり、strict_privacy ローカル閉域構成ではクラウド判定自体が遮断される。
- 失敗試行・中断・内部リトライ/エラーは `experiments/p6_stage3_cumulative_audit.json` に全開示（初回 M2 のキーフレーム保存失敗、再開時 M3 の変数名ミス、内部エラー 3 件）。有効実行の使用量は M1–M4 の各セッション差分を合算して再構成し、キャッシュヒット 16 は別掲。

## 7. 再現手順

```powershell
py experiments/p6_main_media_generator.py --force
py experiments/exp_p6_stage3_main.py --dry-run
# ユーザー承認後にのみ:
py experiments/exp_p6_stage3_main.py --execute --max-api-calls 4000 --workers 4
```
