---
name: ragless-tree-search
description: >-
  Search unindexed local directories, documentation trees, or ordered release/git histories
  without building a Vector DB or RAG index, using a System 1 decision model (/v1/systemone).
  Use when exploring large or unfamiliar workspaces where grep misses semantic intent.
---

# RAG-less Tree Search (System 1 Pathfinder)

インデックスや Vector DB を事前構築せず、System 1 デシジョンモデル（`Strands Decider` / `Jev` 互換 `/v1/systemone`）と統一尺度の $-\log(p)$ 累積コスト経路探索を用いて、ローカルディレクトリや順序履歴を探索するためのスキル。

## 前提条件

- Python 3.10+（外部依存なし、標準ライブラリのみ）
- `.env` に `DECIDER_ENDPOINT`（例: `http://127.0.0.1:18001`）と `DECIDER_MODEL` が設定されていること
- ライブエンドポイントが停止している場合は `--mode mock` で構造検証が可能

## 使い方

### 1. 階層ディレクトリ・ドキュメント木の経路探索
自然文や意図ベースのクエリで目的ファイルを探す場合：

```bash
py experiments/run_poc.py --mode live --root "<探索対象ルート>" --query "<自然文クエリ>" --scoring-mode normalized --verbose
```

- `--scoring-mode normalized`（既定）では、分岐数 $B = 1$（遷移確率 1.0）、$2 \le B \le 12$（`choice`）、$B > 12$（10問並列 `noul` 収集後に親ノード全体でグローバル温度正規化）のすべてで「和 = 1 の遷移確率」尺度を統一維持する。
- マルチターゲット探索や全階層独立評価を行いたい場合は `--scoring-mode noul_independent` を指定する。
- 葉ノード到達時に `noul` 十分性判定を行い、`DECIDER_STOP_THRESHOLD`（既定 `0.75`）未満なら Min-Heap により自動バックトラックする。キュー上限は `--beam-width` で指定可能。

### 2. 単調な順序履歴のベイズ二分探索（Burnashev-Zigangirov 型）
バージョン履歴やデプロイログなど、前後関係の手がかりがある全順序データに対して：
- `systemone_pathfinder.binary_bayes.ProbabilisticBinarySearch` を利用する。
- 未評価ピボットのみを選択（重複評価禁止）し、`is_here` (`noul`) による直接特定と `before/after` 二値方向比較による Burnashev-Zigangirov 更新を 1リクエスト並列評価で行う。

### 3. 統計的早期打ち切り（Beta 密度比 SPRT）
存在しない情報に対する探索の空回りを防ぐ場合は `systemone_pathfinder.sprt.SPRTMonitor`（`mode="beta_density"`）を `Pathfinder(..., sprt_monitor=...)` へ接続する。`SPRTStatus.ACCEPT_H0`（帰無仮説 $H_0$＝負例採択）到達時点で統計的に探索を早期打ち切りする。
