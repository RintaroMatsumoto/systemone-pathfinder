# ユーザーマニュアル — System 1 Pathfinder (`sys1-find`)

**System 1 Pathfinder（システムワン・パスファインダー）** は、事前のデータベース構築やインデックス作成を行わずに、フォルダの中身や過去の履歴から目的の情報を探し出すためのツールです。

文章を長く生成するのではなく、**「どれくらい関係がありそうか」という確率だけを一瞬で返す AI（デシジョンモデル）** を道案内に使い、ローカル環境でもクラウド環境でも同じ手順で動かせるように設計されています。

---

## 1. このツールが採用している 4 つのアルゴリズム（仕組み）

専門的な数式を知らなくても大丈夫です。内部では次の 4 つの賢い探し方を組み合わせています。

1. **道に迷っても戻れる「RAG レス階層木探索」（`Pathfinder`）**
   - フォルダや見出しのツリーを上から順番にたどり、AI が「関係ありそう」と答えた枝から優先的に調べていきます。
   - **ポイント**: たとえ途中のフォルダ名に騙されてハズレのファイルを開いてしまっても、「中身が質問に答えていない」と分かれば自動的に引き返し（バックトラック）、次に可能性の高い別のフォルダを調べ直します。
   - フォルダ内のファイル数が 12 個を超えた場合は、10 個ずつまとめて並列に評価したあと、親フォルダ全体で確率の足並みを揃える工夫（グローバル正規化）が入っています。

2. **順番に並んだ履歴から一瞬で犯人を見つける「ベイズ二分探索」（`ProbabilisticBinarySearch`）**
   - リリース履歴・作業日報・Git の変更履歴など、時系列やバージョン順に並んだデータから「いつ変化が起きたか」を半分ずつ絞り込んで探します（感覚としては **自然言語でできる `git bisect`** です）。
   - **ポイント**: たとえ AI が途中で 1 回方向を間違えても、候補を完全に切り捨てず確率を少しずつ調整して回復できます。同じ場所を何度も聞き直して自信過剰になるバグも防いでいます。

3. **無駄な空回りを止める「統計的ブレーキ（Beta 密度比 SPRT）」（`SPRTMonitor`）**
   - そもそもフォルダの中に答えが存在しないとき、全ファイルを延々と探し続けると時間も API 料金も無駄になります。
   - このブレーキは、探している途中の「手応えのなさ」を統計的に積み上げて、「この調子ならここには答えが無いな」と判断した時点で安全に探索を切り上げます。

4. **最小の質問で絞り込む「アキネーター型探索」（`AkinatorSearcher`）**
   - 原因や候補がいくつかあるとき、「どの質問を聞けば一番一気に候補が半分以下に減るか（情報利得）」を計算し、最も効率の良い質問から順番に選んでくれます。

---

## 2. インストール方法

必要なのは **Python 3.10 以上** だけです（追加の外部ライブラリは一切不要です）。

```bash
git clone https://github.com/RintaroMatsumoto/systemone-pathfinder.git
cd systemone-pathfinder
pip install -e .
```

もし **Amazon（AWS Bedrock）** を使いたい場合だけ、次のコマンドでオプションを追加してください。

```bash
pip install -e ".[aws]"
```

---

## 3. 接続先（ローカル／クラウド AI）の設定方法

まず設定ファイルのひな形をコピーします。

```bash
cp .env.example .env
```

あとは `.env` の中の `DECIDER_PROVIDER` を書き換えるだけで、手元のパソコンの AI でも、Google や Amazon などのクラウド AI でも自由に切り替えられます。

| `DECIDER_PROVIDER` の値 | どんなときに使う？ | 設定する主な項目 |
| :--- | :--- | :--- |
| **`systemone`** *(初期設定)* | 手元の **Strands Decider v2 / Laya** や、クラウドの **Jev** を使うとき | `DECIDER_ENDPOINT`（URL）、`DECIDER_MODEL` |
| **`gemini`** | **Google Gemini** の API を使うとき | `GEMINI_API_KEY`、`DECIDER_MODEL`（例: `gemini-2.5-flash`） |
| **`openai_compat`** | **OpenAI / Ollama / vLLM / OpenRouter** を使うとき | `DECIDER_ENDPOINT`、`DECIDER_MODEL`、`OPENAI_API_KEY` |
| **`bedrock`** | **Amazon AWS Bedrock** を使うとき | `AWS_REGION`、`DECIDER_MODEL` |
| **`mock`** | AI なしで動作確認・テストだけをしたいとき | 設定不要（そのまま動きます） |

---

## 4. ユーザーとしての使い方（3 パターン）

### パターン A：コマンドラインから直接使う（`sys1-find`）

インストールすると、どのフォルダからでも `sys1-find` コマンドが使えるようになります。

1. **AI と通信できるかチェックする**
   ```bash
   sys1-find health --json
   ```
   まずは動作確認だけしたい場合は `--provider mock` を付けます：
   ```bash
   sys1-find health --provider mock --json
   ```

2. **フォルダの中から目的のファイルを自然文で探す**
   ```bash
   sys1-find tree --root ./調べたいフォルダ --query "エラー時のリトライ処理はどこ？" --json
   ```
   - 見つからないときに早く諦めたい場合は `--sprt` を付けます。
   - 候補を 3 つまで見たい場合は `--top-k 3` を付けます。

3. **Git の履歴や Markdown の変更履歴から「変化点」を探す**
   ```bash
   # 直近 50 件の Git コミットから、ある機能が入ったコミットを特定
   sys1-find bisect --git-log --repo ./調べたいリポジトリ --max-commits 50 --query "キャッシュ処理を非同期化したコミット" --json

   # CHANGELOG.md のような見出し付きログから特定の出来事を探す
   sys1-find bisect --file CHANGELOG.md --query "処理速度が 200ms 以下になったバージョン" --json
   ```

---

### パターン B：AI コーディングエージェントから使う（MCP サーバー）

Claude Code、Cursor、OpenCode、Antigravity などの AI ツールをお使いの場合、設定ファイルに次の数行を追加するだけで、AI エージェントが自動で `search_tree` や `bisect_history` を使えるようになります。

```json
{
  "mcpServers": {
    "systemone-pathfinder": {
      "command": "sys1-find",
      "args": ["mcp"],
      "env": {
        "DECIDER_PROVIDER": "systemone",
        "DECIDER_ENDPOINT": "http://127.0.0.1:8001",
        "DECIDER_MODEL": "strands-decider-e2b"
      }
    }
  }
}
```

---

### パターン C：Python のプログラムに組み込んで使う

ご自身の Python スクリプトの中からライブラリとして呼び出すこともできます。

```python
from systemone_pathfinder import (
    FileSystemTreeAdapter,
    Pathfinder,
    ProbabilisticBinarySearch,
    SPRTMonitor,
    create_client,
    load_config,
)

# .env の設定を読み込んで AI クライアントを作成
cfg = load_config()
client = create_client(cfg)

# 1. 階層木探索（保守的な SPRT ブレーキ付き）
finder = Pathfinder(
    client=client,
    adapter=FileSystemTreeAdapter("."),
    sprt_monitor=SPRTMonitor(theta0=0.35, theta1=0.55),
)
result = finder.search("較正ドリフトの補正はどこ？", root_id=".")

# 2. 順序データのベイズ二分探索
pbs = ProbabilisticBinarySearch(client=client)
b_res = pbs.search("遅延が劇的に下がったリリース", items=release_notes, labels=versions)
```

---

## 5. わかりやすく詳しい用語解説（英語の略語の読み方つき）

ドキュメントやコードの中に出てくる専門用語と英語の略語を、読み方と一緒にまとめました。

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

## 6. よくある質問（困ったときは）

- **`sys1-find` コマンドが見つからないと言われます**
  Python のスクリプトフォルダにパスが通っていない可能性があります。代わりに `py -m systemone_pathfinder.cli`（または `python -m systemone_pathfinder.cli`）で同じように実行できます。
- **フォルダ探索で、存在するはずのファイルが見つかりません（`--sprt` 使用時）**
  SPRT の設定（`theta0` と `theta1`）が厳しすぎると、最初の 1〜2 個のハズレファイルを見ただけで「ここには答えがない」と早合点してしまうことがあります。CLI では保守的な設定（`0.35 / 0.55`）にしていますが、確実に引き返したい場合は `--sprt` を外して実行してみてください。
