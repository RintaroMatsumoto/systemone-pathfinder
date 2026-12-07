# 完全再検証・実行手順計画書（Rev.4：エージェント実行用ランブック）

作成日: 2026-12-07  
対象プロジェクト: `systemone-pathfinder`（デシジョンモデル応用研究）  
位置づけ: 本ドキュメントは、**軽量モデル（Hydrogen 等）でも一切迷わず・手戻りなく・安全に完遂できるよう設計された実行手順書（Runbook）** である。各 Phase の手順・ファイル単位の仕様・検証コマンド・完了条件（DoD）を厳密に定義する。

---

## 0. 絶対に守るべき前提・制約（Guardrails）

実行担当エージェントは、すべての Phase を通じて以下を厳守すること：

1. **シェル・Python 環境**:
   - OS は Windows、シェルは Windows PowerShell 5.1。`&&` / `||` は使わず `;` と `$LASTEXITCODE` チェックを使う。
   - Python コマンドは `python` ではなく **`py`** を使用する（Python 3.13.12）。
2. **外部依存ゼロの維持**:
   - `src/systemone_pathfinder/` および `experiments/` はすべて **Python 標準ライブラリのみ** で実装し、`pip install` で外部ライブラリを追加しない。
3. **シークレット保護と公開禁止**:
   - API キー（`GEMINI_API_KEY` 等）をコード・JSON・JSONL・ドキュメントへ **絶対に書き込まない**。実行時は PowerShell 環境変数 `$env:GEMINI_API_KEY` または `.gitignore` 済みの `.env` のみを使用する。
   - 各 Phase 完了時のコミット前に、必ず機密スキャン（`SECRET_SCAN_CLEAN`）を実行する。
   - **`git push`・Zenodo 公開・Reddit / dev.to / Zenn 投稿は本計画内では実行しない**（ローカル `git commit` までで止める）。
4. **数値の一次ソース突合**:
   - 論文・レポート・記事に記載するすべての数値は、必ず生成された `experiments/revalidation_summary.json` から直接読み取って転記すること（推測・暗算禁止）。
5. **費用対効果の報告方針（ノイズ防止）**:
   - **主軸指標（価格改定に依存しない不変指標）**:
     1. 精度: `Recall@1`, `Recall@3` [Clopper-Pearson 95% CI]
     2. 較正: ホップ別 `ECE`（10ビン）, `Brier Score`
     3. 計算量・トークン: 総 `input_tokens`, 総 `output_tokens`（System 1 は構造的 `0`）, `api_calls`, `parse_failures`, レイテンシ（mean / p50 / p95）
     4. 損益分岐クエリ数（Break-even Query Count）: $Q^* = \frac{T_{\text{build}}}{T_{\text{sys1}} - T_{\text{rag}}}$
     5. 統計検定: 二値指標は **McNemar 正確検定**、連続指標は **Wilcoxon 符号順位検定**
   - **参考値（脚注・1 列のみ）**: 2026年12月時点の推定 API 費用（\$/1k queries）。論文の主主張や定理の軸には置かない。

---

## 1. 全体比較アーキテクチャと検証マトリクス（Exp 0 〜 Exp 5）

### 1.1 ツール本体と実験コードの役割分離
- **パッケージ本体（`src/systemone_pathfinder/`）**: **ネイティブ System 1 デシジョンモデル専用** に一本化。
  - 対応プロバイダは 3 種のみ: `systemone`（ローカル/AWS `Strands Decider v2`・`Laya`・クラウド `Jev`）、`gemini`（Google `gemini-decision-1` `/v1beta/decisions`）、`mock`（テスト専用）。
  - 汎用 LLM 近似だった `openai_compat`・`bedrock` は本体から削除する。
- **実験専用ベースライン（`experiments/llm_baseline_client.py`）**:
  - 先行研究（LATTICE / PageIndex 型の汎用生成 LLM 評価器）の統制比較用として、`gemini-3.5-flash-lite`（`/v1beta/models/gemini-3.5-flash-lite:generateContent` + JSON 出力）を `experiments/` 配下にのみ配置する。

### 1.2 検証マトリクス（7 つの査読リスクを全網羅）

| Exp | 検証内容 | 比較モデル・条件 | スケール | 出力ログ |
| :--- | :--- | :--- | :--- | :--- |
| **Exp 0** | 制御合成検証（命題 1〜4） | 合成オラクル（既存実施済み） | $H_1$–$H_5$（1,800+ 試行） | `synthetic_verification_results.json`（既存維持） |
| **Exp 1** | **評価器単体の較正・速度・トークン比較** | ① `gemini-3.5-flash-lite` (汎用LLM)<br>② `gemini-decision-1` (クラウドS1)<br>③ `strands-decider-e2b` (ローカルS1) | 200 判定（分岐選択 100＋葉十分性 100） | `revalidation_logs/exp1_calibration.jsonl` |
| **Exp 2** | **大規模公開木探索（Python 3.13 標準ライブラリ 505 ファイル）** | ① 非 AI (`Grep`, `SQLite FTS5`, `TF-IDF`)<br>② 汎用 LLM (`gemini-3.5-flash-lite`, Cond.A)<br>③ クラウド S1 (`gemini-decision-1`, Cond.A `m=12,n=10` & Cond.B Native `m=255`)<br>④ ローカル S1 (`strands-decider-e2b`, Cond.A 参考) | **$N = 100$ 問**（語彙一致 35＋意図言い換え 35［ファイル/ディレクトリ名禁止］＋負例 30）× **2 View（View A: 生先頭1行［高$\rho$］ / View B: AST構造要約［低$\rho$］）** | `revalidation_logs/exp2_tree.jsonl` |
| **Exp 3** | **Beta SPRT 感度パレート検証** | SPRT なし vs 保守 (`0.35/0.55`) vs 積極 (`0.20/0.75`) | Exp 2 の `gemini-decision-1` (View B, Cond.B) 正例 70＋負例 30 問 | `revalidation_logs/exp3_sprt.jsonl` |
| **Exp 4** | **順序履歴の自然言語 `bisect` 比較** | `gemini-3.5-flash-lite` vs `gemini-decision-1` vs `strands-decider-e2b` | 公開合成リリース履歴 $N \in \{32, 64, 128\}$ × 各 15 ランダム変化点（計 45 試行） | `revalidation_logs/exp4_bisect.jsonl` |
| **Exp 5** | **`noul` 並列バッチ文脈依存性の実測（命題 2 補足）** | `gemini-decision-1` vs `strands-decider-e2b` | 30 候補（10×3 バッチ）× 5 ランダムシャッフル × 5 クエリ | `revalidation_logs/exp5_batch_context.jsonl` |

> **時間短縮ルール（Exp 2 の現実的スコープ）**:
> - `gemini-decision-1`（Cond.B Native 255 択）は 1 問約 2〜3 秒のため、**View A 全 100 問＋View B 全 100 問** を完全実施する。
> - `gemini-decision-1`（Cond.A `m=12, n=10`）と `gemini-3.5-flash-lite`（Cond.A）はルート 179 分岐で 18 calls/問となるため、**View B（低 $\rho$）の層別 60 問（語彙 20＋意図 20＋負例 20）** を完全ペア比較し、さらに `gemini-3.5-flash-lite` の Cond.B（179 択 1 リクエスト渡し）も同 60 問で比較して「大規模分岐での汎用 LLM の破綻 vs System 1 の安定性」を対比する。
> - ローカル `strands-decider-e2b` は View B の同 60 問（M1 が稼働中の場合）を参考値として計測する。
> - 非 AI ベースライン（`Grep` / `FTS5` / `TF-IDF`）はミリ秒単位で終わるため、全 100 問（正例 70 問）を完全実施する。

---

## 2. Phase A：パッケージ整理（ネイティブ System 1 専用化＋AST アダプタ＋MCP E2E）

### A-1. ファイル別編集仕様

1. **`src/systemone_pathfinder/client.py`**:
   - `SystemOneResponse` に後方互換の任意フィールドを追加：
     ```python
     @dataclass(frozen=True)
     class SystemOneResponse:
         answers: Dict[str, Dict[str, Any]]
         latency_ms: float
         input_tokens: int = 0
         output_tokens: int = 0
     ```
2. **`src/systemone_pathfinder/config.py`**:
   - `ProviderName = Literal["systemone", "gemini", "mock"]` に絞る。
   - `PathfinderConfig` から `aws_region` を削除。
   - `default_endpoint` / `default_model` / `api_key` 解決から `openai_compat` と `bedrock` を削除。
3. **`src/systemone_pathfinder/providers.py`**:
   - `OpenAICompatibleDecisionClient`, `BedrockDecisionClient`, `_build_structured_decision_prompt`, `_parse_json_answers` を削除。
   - `GeminiDecisionClient` のみ残し、以下を強化する：
     - HTTP 429 / 503 に対する指数バックオフリトライ（最大 4 回: 2s, 4s, 8s, 16s）。
     - レスポンスの `usage.total_input_tokens` / `usage.total_output_tokens` を `SystemOneResponse(answers=..., latency_ms=..., input_tokens=..., output_tokens=...)` に格納して返す。
   - `create_client(cfg)` は `mock`, `systemone`, `gemini` の 3 値のみ扱う。
4. **`src/systemone_pathfinder/tree_search.py`**:
   - `AstSummaryTreeAdapter(FileSystemTreeAdapter)` を新規追加：
     - `is_leaf=True` かつ `path.suffix.lower() == ".py"` のとき、`ast.parse` で先頭から ① モジュール docstring の最初の 1 行、② トップレベル `class` / `def` / `async def` 名を先頭 3 つまでオンデマンド抽出し、`f"File {path.name}: {doc_line} [symbols: {', '.join(syms)}]"` を返す（`SyntaxError` や `OSError` 時は `super()._summarize_path` へフォールバック）。
     - ディレクトリノード（`is_leaf=False`）の場合も、直下 `.py` の先頭 5 ファイル名（既存同様）または `__init__.py` のモジュール docstring 先頭 1 行を含める。
     - **事前インデックス構築は一切行わない（構築時間 0 ms）**。
   - `SearchResult` に `total_input_tokens: int = 0`, `total_output_tokens: int = 0` を追加し、`Pathfinder.search` 内で各 API 呼び出しのトークン数を累積加算する。
5. **`src/systemone_pathfinder/cli.py`, `__init__.py`, `pyproject.toml`, `.env.example`, `README.md`, `README_ja.md`, `docs/USER_MANUAL_ja.md`, `docs/USER_MANUAL_en.md`**:
   - `openai_compat` / `bedrock` / `[project.optional-dependencies] aws` の記述を削除し、ネイティブ System 1 専用（`systemone` / `gemini` / `mock`）に統一する。
   - `__init__.py` の `__all__` へ `AstSummaryTreeAdapter` を追加し、`BedrockDecisionClient`・`OpenAICompatibleDecisionClient` を削除。
6. **`experiments/test_pathfinder.py`**:
   - `TestProvidersCliAndMcp` を 3 プロバイダ仕様に更新。
   - **`test_ast_summary_tree_adapter`**: `.py` ファイルから docstring とクラス/関数名が正しく抽出されること、構文エラー `.py` でクラッシュせずフォールバックすることを確認。
   - **`test_mcp_stdio_subprocess_e2e`**: `subprocess.run(["py", "-m", "systemone_pathfinder.cli", "mcp", "--provider", "mock"], input=...)` で `initialize` → `tools/list` → `tools/call (health_check)` の 3 行 JSON-RPC を実プロセスへ流し込み、標準出力から 3 行の正常 JSON-RPC レスポンスが返ることを検証。

### A-2. Phase A 完了チェック（実行コマンド）
```powershell
py -m pip install --no-build-isolation --no-deps -e .; if ($LASTEXITCODE -ne 0) { exit 1 }
py -m unittest discover -s experiments -p "test_*.py" -v; if ($LASTEXITCODE -ne 0) { exit 1 }
git add -A
$tracked = git ls-files
$hits = Select-String -Path $tracked -Pattern ('Gold' + 'Rush|100\.' + '112\.|AQ\.Ab' + '8RN')
if ($hits) { $hits | Format-Table -AutoSize; exit 1 } else { Write-Output 'SECRET_SCAN_CLEAN' }
git commit -m "Phase A: Streamline to native System 1 providers, add AstSummaryTreeAdapter and MCP stdio E2E test"
```

---

## 3. Phase B：実験基盤の実装（先行研究 LLM クライアント＋100問セット＋統合スイート）

### B-1. `experiments/llm_baseline_client.py`（新規作成・実験専用）
- クラス `GeminiGenerativeBaselineClient`（`DecisionClient` プロトコル準拠）を実装：
  - エンドポイント: `POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`（既定 `model="gemini-3.5-flash-lite"`、ヘッダ `x-goog-api-key`）。
  - `generationConfig`: `{"temperature": 0.0, "responseMimeType": "application/json"}`。
  - プロンプトで各質問の確率 JSON（`choice` は `{"probabilities": {...}}`、`noul` は `{"noul": float}`）を要求し、正規化パース。
  - JSON パース失敗時は `self.parse_failures += 1` をカウントし、一様分布 / `0.5` にフォールバックしてクラッシュを防ぐ。
  - `usageMetadata.promptTokenCount` と `usageMetadata.candidatesTokenCount` を `SystemOneResponse.input_tokens` / `output_tokens` へ格納。
  - HTTP 429 / 503 に対する指数バックオフリトライ（2s→4s→8s→16s）を内蔵。

### B-2. `experiments/stdlib_queries_100.py`（新規作成）
- Python 3.13 標準ライブラリ（`STDLIB_SKIP_DIRS` 除外の 505 `.py` ファイル）を対象とした 100 問を定義：
  - `LEXICAL_CASES`: 35 問 `(query_id, query, expected_rel_path)` — 技術用語・標準名を含む自然なクエリ。
  - `SEMANTIC_CASES`: 35 問 `(query_id, query, expected_rel_path)` — **禁止語バリデーション付き**（クエリを小文字化したとき、正解ファイルの `Path(expected).stem`［`__init__` 除く］および親ディレクトリ名［長さ 3 文字以上］が単語境界で出現しないこと）。
  - `NEGATIVE_CASES`: 30 問 `(query_id, query)` — Python 標準ライブラリに存在しない外部領域（GPU/CUDA, Kubernetes, React, PostgreSQL MVCC, WebGL, BLE, Bitcoin, Kafka, TensorRT, SwiftUI, Redis Raft, Terraform, GraphQL, gRPC protobuf compiler, Spark RDD, Prometheus PromQL, Nginx reverse proxy, Docker overlayfs, OAuth2 SAML IdP, Elasticsearch Lucene, Unreal Engine shaders, ROS2 SLAM, Stripe payment webhook, FFmpeg H.265 codec, OpenCV SIFT, PyTorch autograd, Solidity EVM, Git LFS server, Memcached slab allocator, Envoy sidecar proxy）。
- バリデーション関数 `validate_dataset(stdlib_root: Path) -> None` を実装し、全 70 正解ファイルの実在と `SEMANTIC_CASES` の禁止語ゼロを `assert` チェックする。
  - **単体確認コマンド**: `py experiments/stdlib_queries_100.py` が終了コード 0 で `OK: 35 lexical + 35 semantic + 30 negative = 100 queries validated` を出力すること。

### B-3. `experiments/revalidation_suite.py`（新規作成）
- CLI インターフェース:
  ```powershell
  py experiments/revalidation_suite.py --exp exp1
  py experiments/revalidation_suite.py --exp exp5
  py experiments/revalidation_suite.py --exp exp4
  py experiments/revalidation_suite.py --exp exp2 --models baselines,gemini_s1_native
  py experiments/revalidation_suite.py --exp exp2 --models gemini_s1_condA,gemini_llm_condA,gemini_llm_native
  py experiments/revalidation_suite.py --exp exp2 --models local_s1_condA
  py experiments/revalidation_suite.py --exp exp3
  py experiments/revalidation_suite.py --exp summarize
  ```
- **レジューム仕様（必須）**:
  - ログ保存先: `experiments/revalidation_logs/`（自動作成）。
  - 各行は JSON オブジェクトで一意キー `run_key`（例: `f"{exp}:{model}:{condition}:{view}:{query_id}"`）を持つ。
  - 実行開始時に既存 JSONL を読み込んで完了済み `run_key` 集合を作り、完了済みの試行は API を呼ばずにスキップする。
  - 1 試行ごとに `flush()` でディスクへ即時書き出し、標準出力へ進捗を表示する。
- **各サブコマンドの厳密仕様**:
  - `exp1`: 固定シード `seed=2026` で 505 ファイルから ① 葉十分性 100 件（正例 50＋負例 50）、② 分岐選択 100 件（サイズ 6〜10 の子集合に正解 1 件＋無関係ランダム）を抽出し、3 モデル（`gemini-decision-1`, `gemini-3.5-flash-lite`, M1 稼働時は `strands-decider-e2b`）で評価。各判定の `(prob, label, latency_ms, input_tokens, output_tokens, parse_failed)` を記録。
  - `exp5`: 固定シードで 5 クエリ×30 候補（正解 1＋無関係 29）を 10×3 バッチで 5 回シャッフルし、`gemini-decision-1` と `strands-decider-e2b` の各候補 `noul` 確率を記録。
  - `exp4`: $N \in \{32, 64, 128\}$ の公開合成リリース履歴（`v0.1.0`〜`v0.N.0`、変化点でレイテンシが 1800ms→180ms に急落し説明文が変化）上で、固定シードで各 15 ランダム変化点（計 45 試行）を生成し、3 モデルで `ProbabilisticBinarySearch(error_floor=0.08, stop_confidence=0.80, max_steps=16)` を実行。
  - `exp2`:
    - `baselines`: `Grep` / `SQLite FTS5` / `TF-IDF` を全 70 正例（Lexical 35＋Semantic 35）で実行し、構築時間 `build_ms` と各クエリの `search_ms`, `r1`, `r3` を記録。
    - `gemini_s1_native`: `gemini-decision-1`（`choice_batch_size=255`, `stop_threshold=0.70`, `max_expansions=8`, `max_depth=4`）を **View A 全 100 問＋View B 全 100 問** で実行。
    - `gemini_s1_condA`: `gemini-decision-1`（`choice_batch_size=12`, `noul_batch_size=10`）を **View B の層別 60 問（Lexical 先頭 20＋Semantic 先頭 20＋Negative 先頭 20）** で実行。
    - `gemini_llm_condA`: `gemini-3.5-flash-lite`（`choice_batch_size=12`, `noul_batch_size=10`）を同 View B 60 問で実行。
    - `gemini_llm_native`: `gemini-3.5-flash-lite`（`choice_batch_size=255`）を同 View B 60 問で実行（大規模分岐を汎用 LLM にそのまま渡したときの破綻・遅延・トークンを計測）。
    - `local_s1_condA`: M1 が疎通できる場合のみ、`strands-decider-e2b`（`choice_batch_size=12`, `noul_batch_size=10`）を同 View B 60 問で実行。
  - `exp3`: `gemini-decision-1`（View B, `choice_batch_size=255`）で全 100 問（正例 70＋負例 30）に対し、① 保守的 Beta SPRT (`theta0=0.35, theta1=0.55`)、② 積極的 Beta SPRT (`theta0=0.20, theta1=0.75`) を実行（SPRT なしは `exp2` の `gemini_s1_native` View B 全 100 問結果をそのまま対照群として使用）。
  - `summarize`: 全 JSONL を読み込み、以下を厳密計算して `experiments/revalidation_summary.json` へ出力：
    - Exp 1: モデル別の ECE (10ビン), Brier Score, p50/p95/mean レイテンシ, 合計・平均 `input_tokens` / `output_tokens`, `parse_failures`, 参考費用（2026年12月単価注記付き）。
    - Exp 2: 全モデル×View×層別（All / Lexical / Semantic）の R@1 / R@3 [Clopper-Pearson 95% CI], 平均展開数・葉チェック数・API 呼出数・トークン数・検索遅延 [Bootstrap 95% CI], ペア間の **McNemar 正確検定 $p$ 値** および **Wilcoxon 符号順位検定 $p$ 値**, 損益分岐クエリ数 $Q^* = \frac{T_{\text{build}}}{\max(T_{\text{sys1}} - T_{\text{rag}}, 10^{-6})}$。
    - Exp 3: SPRT 3 水準の 正例 R@1, 正例誤打ち切り率 (FRR), 負例早期打ち切り率, 負例平均 API 呼出数・削減率 (%), 負例偽陽性率, Wilcoxon $p$ 値。
    - Exp 4: $N \in \{32, 64, 128\}$ × 3 モデルの Exact Match 率, 平均ステップ数 (vs $\log_2 N$), 重複ピボット違反数, 平均レイテンシ, 総トークン数, McNemar / Wilcoxon $p$ 値。
    - Exp 5: 候補ごとの確率標準偏差平均 $\bar{\sigma}_{\text{ctx}}$ と、シャッフルペア間の平均 Kendall's $\tau$。

### B-4. Phase B 完了チェック
```powershell
py experiments/stdlib_queries_100.py; if ($LASTEXITCODE -ne 0) { exit 1 }
py -m py_compile experiments/llm_baseline_client.py experiments/revalidation_suite.py; if ($LASTEXITCODE -ne 0) { exit 1 }
```

---

## 4. Phase C：実機計測の段階的実行手順

実行前に必ず環境変数 `$env:GEMINI_API_KEY` がセットされていること（未設定ならユーザーへ確認し、直書きしないこと）と、M1 ローカルエンドポイントの疎通を確認する。

```powershell
# 0. 疎通確認（APIキーは事前にユーザーのシェル環境変数または .env に設定）
py -m systemone_pathfinder.cli health --provider gemini --json
py -m systemone_pathfinder.cli health --provider systemone --json

# 1. 軽量実験から順に実行（各コマンドは途中で落ちても再実行で自動レジューム）
py experiments/revalidation_suite.py --exp exp1
py experiments/revalidation_suite.py --exp exp5
py experiments/revalidation_suite.py --exp exp4

# 2. 大規模公開木探索（Exp 2）をブロック単位で実行
py experiments/revalidation_suite.py --exp exp2 --models baselines,gemini_s1_native
py experiments/revalidation_suite.py --exp exp2 --models gemini_llm_native,gemini_s1_condA,gemini_llm_condA
# M1 ローカルが稼働中なら追加実行（オフラインならスキップ可）
py experiments/revalidation_suite.py --exp exp2 --models local_s1_condA

# 3. Beta SPRT 感度パレート検証（Exp 3）
py experiments/revalidation_suite.py --exp exp3

# 4. 全集計＆統計検定の確定出力
py experiments/revalidation_suite.py --exp summarize
```

### Phase C 完了時のサニティーチェック（必須確認）
- `experiments/revalidation_summary.json` が生成されており、`null` や `NaN` が含まれないこと。
- Exp 1 で `gemini-decision-1` の `total_output_tokens == 0` が確認できること。
- Exp 4 で全モデル・全 45 試行の `duplicate_pivot_violations == 0` であること。
- Exp 2 で非 AI ベースライン 70 問、`gemini_s1_native` View A/B 各 100 問、Cond.A/LLM ペア 60 問の件数が欠損ゼロであること。

---

## 5. Phase D：論文・全ドキュメント刷新と最終検証

`experiments/revalidation_summary.json` の数値だけを一次ソースとして、以下を一貫更新する：

1. **`paper/main.tex`**:
   - Abstract・Section 5（Exp 0 合成検証）・Section 6（新 Exp 1〜5 実測表：ECE/Brier/トークン表、505 ファイル View A vs View B & Lexical vs Semantic 比較表、SPRT パレート表、$N=32/64/128$ `bisect` 比較表、$Q^*$ 損益分岐考察、バッチシャッフル $\tau$）を全面更新。
2. **`docs/04_benchmark_report.md`**:
   - Exp 1〜5 の全結果表・統計検定 $p$ 値・$Q^*$ 損益分岐点・参考コスト列を反映。
3. **`docs/05_publication_drafts.md`**（Reddit `r/LocalLLaMA` 投稿最終稿）および **`articles/systemone-pathfinder.md`**（Zenn 日本語記事）、**`articles-en/systemone-pathfinder-en.md`**（dev.to 英語記事）:
   - 「汎用 LLM（`gemini-3.5-flash-lite`）vs System 1（`gemini-decision-1`）vs 非 AI 検索（FTS5 / Grep / TF-IDF）」の最新実測値へ全面差し替え。
4. **`README.md` / `README_ja.md` / `scripts/publish_to_zenodo.py`**:
   - ハイライト数値を最新化し、`scripts/publish_to_zenodo.py` の `DEFAULT_FILES` に `experiments/revalidation_summary.json` を追加。

### Phase D 最終完了チェック（実行コマンド）
```powershell
py -m unittest discover -s experiments -p "test_*.py" -v; if ($LASTEXITCODE -ne 0) { exit 1 }
py scripts/publish_to_zenodo.py --dry-run; if ($LASTEXITCODE -ne 0) { exit 1 }
git add -A
$tracked = git ls-files
$hits = Select-String -Path $tracked -Pattern ('Gold' + 'Rush|100\.' + '112\.|AQ\.Ab' + '8RN')
if ($hits) { $hits | Format-Table -AutoSize; exit 1 } else { Write-Output 'SECRET_SCAN_CLEAN' }
git commit -m "Complete full revalidation (Exp 1-5: Non-AI vs Gemini LLM vs Gemini Decision 1) and update paper/docs"
```
