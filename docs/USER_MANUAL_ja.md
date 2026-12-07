# ユーザーマニュアル — System 1 Pathfinder (`sys1-find`)

**System 1 Pathfinder（システムワン・パスファインダー）** は、事前のデータベース構築やインデックス作成を行わずに、フォルダの中身や過去の履歴から目的の情報を探し出すためのツールです。

> [!IMPORTANT]
> **最初に知っておいてほしい大前提**
> - **このツールは、裏側で必ず AI（デシジョンモデル）を呼び出します。**
> - クイックスタートにある `--provider mock` は、AI なしでプログラムの動作だけを確認する**テスト用のダミー**です（意味の理解や正確な探索はできません）。
> - 実際に使うときは、ローカルまたはクラウドの AI へ数回〜十数回の通信（軽量モデルや高速なクラウド API なら 1 秒前後〜数秒程度）が発生します。
> - そのため、**「キーワード検索（`grep` や `SQLite FTS5`）だけで見つかるもの」は、最初からそちらを使った方が 1,000 倍以上速い**です。このツールは「人間の言葉の意味でフォルダや変更履歴をたどりたいとき」に使ってください。

---

## 1. すでに RAG がある環境と競合しないの？

結論から言うと、**システム的にもデータ的にも競合しませんが、「使い分け」は大事です。**

- **データやシステムは一切干渉しません**:
  このツールは既存のデータベース（Vector DB や SQLite）を作ったり書き換えたりせず、ファイルを読み取るだけです。既存の RAG 環境と同じマシンに入れても壊れることはありません。
- **AI エージェント（MCP）に両方入れたときの「役割の住み分け」**:
  もしお使いの環境にすでに Vector + FTS5 などの本格的な RAG がある場合、検索対象によって次のように使い分けると喧嘩せずに最高の効果が出ます。

| 探したい対象 | どちらを使うべき？ | 理由 |
| :--- | :--- | :--- |
| **すでに RAG に登録済みの文書・会話ログ** | **既存の RAG を優先** | 構築済みの RAG の方が圧倒的に速く（数十〜数百 ms）、チャットログのようにフォルダ名から中身が読めないデータにも強いため。 |
| **RAG に未登録の初見フォルダ・コードベース** | **`sys1-find tree`** | 30 分かけてインデックスを作らなくても、その場で今あるディレクトリ構造をたどって探せるため。 |
| **Git のコミット履歴・CHANGELOG・日報の変化点** | **`sys1-find bisect`** | 通常の RAG が苦手な「どの時点から状況が変わったか」を、順序を活かして $O(\log N)$ で特定できるため（最もおすすめの使い方）。 |

---

## 2. インストール方法

必要なのは **Python 3.10 以上** だけです（追加の外部ライブラリは一切不要です）。

```bash
git clone https://github.com/RintaroMatsumoto/systemone-pathfinder.git
cd systemone-pathfinder
pip install -e .
```

※ **Amazon（AWS Bedrock）** を使う場合だけ、次のコマンドで `aws` オプションを追加してください。

```bash
pip install -e ".[aws]"
```

---

## 3. API と接続先の具体的な設定手順

設定はすべて、プロジェクトのフォルダ直下に置く **`.env` ファイル** に書きます（またはターミナルの環境変数に設定します）。

まず、ひな形をコピーして `.env` ファイルを作ります。

```bash
cp .env.example .env
```

次に、使いたい AI に合わせて **以下の 5 パターンのどれか 1 つ** を `.env` にそのまま書き込んでください。

### パターン①：Google Gemini Decisions API (`gemini-decision-1`) を使う場合（クラウドで一番手軽・ネイティブ System 1）
1. [Google AI Studio](https://aistudio.google.com/) で API キーを発行します。
2. `.env` を次のように書き換えます（出力トークン 0・較正済み確率を直接返却）：
   ```ini
   DECIDER_PROVIDER=gemini
   DECIDER_MODEL=gemini-decision-1
   GEMINI_API_KEY=AIzaSyここにあなたのAPIキーを貼る
   ```
3. 次のコマンドで設定が読み込めているか確認します：
   ```bash
   sys1-find health --json
   ```

### パターン②：OpenAI / Ollama（ローカル LLM）/ OpenRouter を使う場合
- **OpenAI を使う場合**: OpenAI のダッシュボードでキーを発行し、`.env` に書きます。
  ```ini
  DECIDER_PROVIDER=openai_compat
  DECIDER_ENDPOINT=https://api.openai.com/v1
  DECIDER_MODEL=gpt-4o-mini
  OPENAI_API_KEY=sk-ここにあなたのAPIキーを貼る
  ```
- **手元の Ollama（完全無料ローカル）を使う場合**: Ollama を起動した状態で `.env` に書きます（API キーは空で OK）。
  ```ini
  DECIDER_PROVIDER=openai_compat
  DECIDER_ENDPOINT=http://127.0.0.1:11434/v1
  DECIDER_MODEL=qwen2.5:7b
  OPENAI_API_KEY=
  ```

### パターン③：ローカルの Strands Decider v2 / Laya を使う場合（一番高精度・本来の構成）
1. 別のターミナル等で `strands-decider serve` 等を起動し、`/v1/systemone` を待ち受けます（例: ポート `8001`）。
2. `.env` にその URL とモデル名を書きます：
   ```ini
   DECIDER_PROVIDER=systemone
   DECIDER_ENDPOINT=http://127.0.0.1:8001
   DECIDER_MODEL=strands-decider-e2b
   DECIDER_API_KEY=
   ```

### パターン④：クラウド版 Jev（`/v1/systemone`）を使う場合
Jev で取得したエンドポイント URL と API キーを `.env` に書きます：
```ini
DECIDER_PROVIDER=systemone
DECIDER_ENDPOINT=https://api.jev.ai
DECIDER_MODEL=jev-v1
DECIDER_API_KEY=ここにJevのAPIキーを貼る
```

### パターン⑤：Amazon AWS Bedrock を使う場合
1. `pip install -e ".[aws]"` を実行し、`aws configure`（または `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` の環境変数）で AWS 認証を通しておきます。
2. `.env` にリージョンとモデル ID を書きます：
   ```ini
   DECIDER_PROVIDER=bedrock
   DECIDER_MODEL=anthropic.claude-3-5-haiku-20241022-v1:0
   AWS_REGION=us-east-1
   ```

> [!TIP]
> **コマンド実行時に一時的に切り替えることもできます**
> `.env` を書き換えずに、例えば `--provider gemini --model gemini-decision-1` のようにコマンド引数で上書きすることも可能です（API キーだけは環境変数または `.env` に設定しておいてください）。

---

## 4. 採用している 4 つのアルゴリズム（仕組み）

1. **道に迷っても戻れる「RAG レス階層木探索」（`Pathfinder`）**
   - フォルダや見出しのツリーを上から順番にたどり、AI が「関係ありそう」と答えた枝から優先的に調べていきます。
   - たとえ途中のフォルダ名に騙されてハズレのファイルを開いても、「中身が質問に答えていない」と分かれば自動的に引き返し（バックトラック）、次に可能性の高い別のフォルダを調べ直します。
   - フォルダ内のファイル数が 12 個を超えた場合は、10 個ずつまとめて並列評価したあと、親フォルダ全体で確率の足並みを揃えます（グローバル正規化）。

2. **順番に並んだ履歴から一瞬で犯人を見つける「ベイズ二分探索」（`ProbabilisticBinarySearch`）**
   - リリース履歴・作業日報・Git の変更履歴など、時系列やバージョン順に並んだデータから「いつ変化が起きたか」を半分ずつ絞り込んで探します（**自然言語でできる `git bisect`**）。
   - たとえ AI が途中で 1 回方向を間違えても回復でき、同じ場所を二度聞き直して自信過剰になるバグも防いでいます。

3. **無駄な空回りを止める「統計的ブレーキ（Beta 密度比 SPRT）」（`SPRTMonitor`）**
   - そもそもフォルダの中に答えが存在しないとき、探している途中の「手応えのなさ」を統計的に積み上げて、「この調子ならここには答えが無いな」と判断した時点で探索を早期打ち切りします。

4. **最小の質問で絞り込む「アキネーター型探索」（`AkinatorSearcher`）**
   - 複数の原因候補があるとき、「どの質問を聞けば一番一気に候補が減るか（情報利得）」を計算し、最も効率の良い質問から順番に選びます。

---

## 5. ユーザーとしての使い方（3 パターン）

### パターン A：コマンドラインから直接使う（`sys1-find`）

1. **接続確認**（`.env` の設定で AI に繋がるかチェック）：
   ```bash
   sys1-find health --json
   ```
2. **未インデックスのフォルダから目的のファイルを自然文で探す**：
   ```bash
   sys1-find tree --root ./調べたいフォルダ --query "エラー時のリトライ処理はどこ？" --json
   ```
   - 存在しない可能性が高いものを早く諦めたいときは `--sprt` を付けます。
   - 候補を 3 つまで見たいときは `--top-k 3` を付けます。
3. **Git の履歴や Markdown の変更履歴から「変化点」を探す**：
   ```bash
   # 直近 50 件の Git コミットから、ある機能が入ったコミットを特定
   sys1-find bisect --git-log --repo ./調べたいリポジトリ --max-commits 50 --query "キャッシュ処理を非同期化したコミット" --json

   # CHANGELOG.md のような見出し付きログから特定の出来事を探す
   sys1-find bisect --file CHANGELOG.md --query "処理速度が 200ms 以下になったバージョン" --json
   ```

### パターン B：AI コーディングエージェントから使う（MCP サーバー）

Claude Code、Cursor、OpenCode、Antigravity などの MCP 設定ファイルに次のブロックを追加します。
※ 使いたいプロバイダの環境変数（`DECIDER_PROVIDER` や API キー）を `env` の中に書いてください。

```json
{
  "mcpServers": {
    "systemone-pathfinder": {
      "command": "sys1-find",
      "args": ["mcp"],
      "env": {
        "DECIDER_PROVIDER": "gemini",
        "DECIDER_MODEL": "gemini-decision-1",
        "GEMINI_API_KEY": "ここにAPIキー"
      }
    }
  }
}
```

既存の RAG ツールと併用する場合は、エージェントへの指示（ルール）に **「索引済みの記憶検索は既存 RAG を使い、未索引フォルダの探索と Git/履歴の変化点特定には `systemone-pathfinder` を使う」** と書いておくと競合しません。

### パターン C：Python のプログラムに組み込んで使う

```python
from systemone_pathfinder import (
    FileSystemTreeAdapter,
    Pathfinder,
    ProbabilisticBinarySearch,
    SPRTMonitor,
    create_client,
    load_config,
)

cfg = load_config()
client = create_client(cfg)

finder = Pathfinder(
    client=client,
    adapter=FileSystemTreeAdapter("."),
    sprt_monitor=SPRTMonitor(theta0=0.35, theta1=0.55),
)
result = finder.search("較正ドリフトの補正はどこ？", root_id=".")

pbs = ProbabilisticBinarySearch(client=client)
b_res = pbs.search("遅延が劇的に下がったリリース", items=release_notes, labels=versions)
```

---

## 6. わかりやすく詳しい用語解説（英語の略語の読み方つき）

### AI・検索まわりの用語

| 略語・用語 | 読み方（カタカナ） | わかりやすい解説 |
| :--- | :--- | :--- |
| **System 1** | システムワン | 人間の「直感的な素早い判断」になぞらえた呼び方。文章を考え込まずに「Yes か No かの確率」だけをパッと返すタイプの AI モデルを指します（じっくり考える文章生成 AI は **System 2** と呼びます）。 |
| **LLM** | エルエルエム | *Large Language Model*（大規模言語モデル）の略。ChatGPT や Gemini のような、文章を理解・生成する AI のことです。 |
| **RAG** | ラグ | *Retrieval-Augmented Generation*（検索拡張生成）の略。AI に質問するとき、まず社内文書などを検索して参考資料を見つけ、その資料を AI に読ませてから回答を作らせる仕組みです。 |
| **Vector DB** | ベクターディービー | *Vector Database* の略。文章の意味を数値の配列（ベクトル）に変換して保存しておき、意味が近い文章を高速に探せる専用のデータベースです。事前準備に時間とメモリがかかります。 |
| **RAG レス** | ラグレス | 上記のような Vector DB や事前インデックス（目次データ）を一切作らず、今あるフォルダやファイルをそのまま直接たどって探すアプローチのことです。 |
| **RLCD** | アールエルシーディー | *Reinforcement Learning for Calibrated Decisions* などの文脈で使われる学習手法。「AI が返す確率が、実際の正解率とズレないように（例えば『80% 自信がある』と言ったら本当に 10 回中 8 回当たるように）」調整する技術です。 |

### アルゴリズム・数学まわりの用語

| 略語・用語 | 読み方（カタカナ） | わかりやすい解説 |
| :--- | :--- | :--- |
| **Min-Heap** | ミンヒープ | 「一番小さい数字をすぐに取り出せる」便利なデータ構造（優先度付きキュー）です。コストが低い＝一番有望そうなフォルダから順番に取り出して調べるために使います。 |
| **DAG** | ダグ | *Directed Acyclic Graph*（有向非巡回グラフ）の略。一方向につながっていて、ぐるぐる同じ場所を回り続けないネットワーク構造のことです。フォルダの親子関係も広い意味でこれに含まれます。 |
| **SPRT** | エスピイアールティ | *Sequential Probability Ratio Test*（逐次確率比検定：ちくじかくりつひけんてい）の略。データを 1 個ずつ見ながら「これは当たりか？ハズレか？」を統計的に判定し、確信が持てた瞬間に途中で打ち切る賢いテスト方法です。 |
| **LLR** | エルエルアール | *Log-Likelihood Ratio*（対数尤度比：たいすうゆうどひ）の略。「当たりっぽさ」と「ハズレっぽさ」の比率を対数（log）で表したスコアです。プラスなら当たり寄り、マイナスならハズレ寄りになります。 |
| **Beta 密度比** | ベータみつどひ | 0 から 1 までの連続した確率（例：`0.02` や `0.87`）を、確率論のルール（Beta 分布）に沿って正しく比較するための計算式です。これを使うと SPRT の統計的な保証が崩れなくなります。 |
| **ECE** | イーシーイー | *Expected Calibration Error*（期待較正誤差：きたいこうせいごさ）の略。AI の「自信度（例：確率 90%）」と「実際の正解率（例：実は 60% しか当たっていない）」がどれくらいズレているかを測る数値で、0 に近いほど優秀です。 |
| **Brier Score** | ブライア・スコア | AI が出した予測確率の正確さを測る採点方法です。0 に近いほど「自信の持ち方と結果がピッタリ合っている」ことを意味します。 |
| **i.i.d.** | アイアイディー | *Independent and Identically Distributed*（独立同分布）の略。「毎回のテスト結果が前の結果に引きずられず、同じ条件からランダムに出ている」という統計学の前提条件のことです。 |
| **git bisect** | ギット・バイセクト | プログラムの開発履歴（Git）の中で「どの変更からバグが入ったか」を、履歴の真ん中を順番にチェックして素早く見つける機能のことです。 |

### 開発・システム連携まわりの用語

| 略語・用語 | 読み方（カタカナ） | わかりやすい解説 |
| :--- | :--- | :--- |
| **CLI** | シーエルアイ | *Command Line Interface* の略。画面のボタンをクリックするのではなく、黒い画面（ターミナル）に文字のコマンド（例：`sys1-find`）を打ち込んで操作する仕組みです。 |
| **API** | エーピーアイ | *Application Programming Interface* の略。プログラム同士が会話するための窓口（ルール）のことです。 |
| **MCP** | エムシーピー | *Model Context Protocol* の略。Claude Code や Cursor などの AI エージェントに、外部の便利な道具（検索機能など）を簡単に接続するための共通ルールです。 |
| **JSON** | ジェイソン | *JavaScript Object Notation* の略。人間にもプログラムにも読みやすい、データ交換用のテキスト形式（`{"key": "value"}` のような形）です。 |
| **JSON-RPC** | ジェイソン・アールピーシー | JSON を使って「この機能を実行して」「結果を返して」とやり取りする通信ルールのことです。MCP の裏側で使われています。 |
| **stdio** | スタンダード・アイオー / エスティディアイオー | *Standard Input/Output*（標準入出力）の略。ネットワーク経由ではなく、パソコン内部でプログラム同士が直接文字のデータをやり取りする一番シンプルで高速な方法です。 |
| **VRAM** | ブイラム | *Video RAM* の略。グラフィックボード（GPU）に載っている専用の高速なメモリのことです。ローカルで AI を動かすときはこの容量が重要になります。 |
| **bf16** | ビーエフじゅうろく | *Brain Floating Point 16* の略。AI の計算を少し軽量化して、メモリ（VRAM）を節約しながら速く動かすための数値形式です。 |
| **CI** | シーアイ | *Continuous Integration*（継続的インテグレーション）の略。プログラムを変更するたびに、自動でテストを実行して壊れていないか見張ってくれる仕組み（GitHub Actions など）です。 |
| **DOI** | ディーオーアイ | *Digital Object Identifier* の略。論文や研究データに付けられる「インターネット上の永久住所（識別番号）」のことです。URL が変わっても、DOI があればずっと論文にたどり着けます。 |

---

## 7. よくある質問（困ったときは）

- **`sys1-find` コマンドが見つからないと言われます**
  Python のスクリプトフォルダにパスが通っていない可能性があります。代わりに `py -m systemone_pathfinder.cli`（または `python -m systemone_pathfinder.cli`）で同じように実行できます。
- **「`API request failed`」などのエラーが出ます**
  `.env` ファイルが **今コマンドを実行しているフォルダ（カレントディレクトリ）** にあるか確認してください。別のフォルダから `sys1-find` を実行する場合は、環境変数として設定しておくとどこからでも読み込まれます。
- **フォルダ探索で、存在するはずのファイルが見つかりません（`--sprt` 使用時）**
  SPRT は「ハズレが続く」と探索を打ち切るブレーキです。確実に引き返したい場合は `--sprt` を外して実行してみてください。
