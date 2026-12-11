"""Phase 6-R（査読リバリデーション対応）実機ベンチマーク用データセット定義。

厳守事項（査読指摘 6 項目の完全解消）:
1. タイトル順位リーク完全根絶: 連番（_00〜_24）をファイル名に含めず完全ランダム符号のみを使用。
2. 言語統一（Exp F1）: フォルダ内既存ファイルと仕訳対象ファイルの両方を自然な日本語で統一。
3. 長文コーパス追加（Exp S3）: 全文/プレビュー比 約 8〜10 倍の Task T2-Long を提供。
4. 非構造化・独立試行（Exp A1）: KV 文字列を廃止し、自然な非構造化文書プールから試行ごとに異なるペアを生成。
5. Exp R1 の露骨定型句・トピック番号ファイル名削除＋60 クエリ化（教師なしクラスタリング前提）。
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from systemone_pathfinder.akinator import Hypothesis
from systemone_pathfinder.decision_sort import SortItem

_OPAQUE_WORDS: Tuple[str, ...] = (
    "alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel",
    "india", "juliet", "kilo", "lima", "mike", "november", "oscar", "papa",
    "quebec", "romeo", "sierra", "tango", "uniform", "victor", "whiskey", "xray",
    "yankee", "zulu", "amber", "cobalt", "jade", "onyx", "pearl", "quartz",
    "ruby", "slate", "topaz", "velvet", "cedar", "maple", "birch", "pine",
    "alder", "aspen", "beech", "coral", "flint", "garnet", "hazel", "ivory",
    "jasper", "lapis", "linden", "myrtle", "nickel", "ochre", "opal", "poplar",
    "saffron", "spruce", "thistle", "umber", "willow", "zircon", "agate", "basalt",
    "beryl", "bronze", "cinder", "clover", "copper", "fern", "frost", "granite",
    "heather", "indigo", "juniper", "laurel", "marble", "moss", "pewter", "silver",
)


def _unique_opaque_names(n: int, seed: int, prefix: str) -> List[str]:
    """正解順序と完全に独立な、連番なしの一意ファイル名リストを生成する。"""
    rng = random.Random(seed)
    pool = list(_OPAQUE_WORDS)
    rng.shuffle(pool)
    if n <= len(pool):
        chosen = pool[:n]
    else:
        chosen = [f"{pool[i % len(pool)]}_{rng.randint(100, 999)}" for i in range(n)]
    # 念のためさらにランダムな無順序タグを付与しない素の語彙名（連番ゼロ）
    return [f"{prefix}_{word}.txt" for word in chosen]


def _make_opaque_items(
    records: Sequence[Tuple[str, str, str]],
    seed: int = 42,
    prefix: str = "memo",
) -> Tuple[List[SortItem], List[str]]:
    """(item_id, preview_text, full_text) の正解順列から、順位情報ゼロの SortItem 列を返す。"""
    rng = random.Random(seed)
    true_order = [r[0] for r in records]
    mtimes = [1700000000 + rng.randint(0, 50000000) for _ in records]
    titles = _unique_opaque_names(len(records), seed=seed + 991, prefix=prefix)

    items: List[SortItem] = []
    for idx, (item_id, preview, full) in enumerate(records):
        items.append(
            SortItem(
                item_id=item_id,
                title=titles[idx],
                preview_text=preview,
                full_text=full,
                metadata={"mtime": mtimes[idx]},
            )
        )
    shuffled = list(items)
    rng.shuffle(shuffled)
    return shuffled, true_order


def build_task_t1_dataset(seed: int = 42) -> Tuple[List[SortItem], List[str]]:
    """Task T1（絶対キー内在：表記揺れ日付 25 件、タイトル連番なし）を返す。"""
    raw: List[Tuple[str, str, str]] = [
        ("t1_00", "2023年11月下旬に初回キックオフを実施した記録。", "2023年11月下旬に初回キックオフを実施した記録。議事要旨と参加者リスト。"),
        ("t1_01", "2024年正月明け（1月9日）の定例レビュー結果。", "2024年正月明け（1月9日）の定例レビュー結果。初期課題の棚卸し。"),
        ("t1_02", "Date: Feb 14, 2024. API latency baseline report.", "Date: Feb 14, 2024. API latency baseline report and throughput summary."),
        ("t1_03", "令和6年3月末決算見込みと予算調整メモ。", "令和6年3月末決算見込みと予算調整メモ。来期配分の原案。"),
        ("t1_04", "2024年桜の頃（4月上旬）の新規メンバー受入記録。", "2024年桜の頃（4月上旬）の新規メンバー受入記録。オンボーディング手順。"),
        ("t1_05", "2024-05-20 実施の負荷テスト結果サマリー。", "2024-05-20 実施の負荷テスト結果サマリー。ボトルネック箇所を特定。"),
        ("t1_06", "2024年梅雨入り前後（6月中旬）のDB移行計画。", "2024年梅雨入り前後（6月中旬）のDB移行計画。ダウンタイム試算。"),
        ("t1_07", "FY2024 Q2（7月15日時点）の顧客獲得状況。", "FY2024 Q2（7月15日時点）の顧客獲得状況。解約率の推移。"),
        ("t1_08", "令和6年お盆明け（8月19日）の障害振り返り。", "令和6年お盆明け（8月19日）の障害振り返り。再発防止策を確定。"),
        ("t1_09", "Sep 30, 2024: Third-party security audit sign-off.", "Sep 30, 2024: Third-party security audit sign-off and findings closure."),
        ("t1_10", "2024年秋（10月22日）のクラウド費用最適化報告。", "2024年秋（10月22日）のクラウド費用最適化報告。リザーブドインスタンス導入。"),
        ("t1_11", "2024/11/18 公開の認証基盤アップグレード通知。", "2024/11/18 公開の認証基盤アップグレード通知。OAuth2.1 への移行案内。"),
        ("t1_12", "2024年師走（12月12日）の年末運用体制表。", "2024年師走（12月12日）の年末運用体制表。オンコール当番割当。"),
        ("t1_13", "2025-01-14 年始セキュリティパッチ適用記録。", "2025-01-14 年始セキュリティパッチ適用記録。全ノード再起動完了。"),
        ("t1_14", "令和7年2月中旬のパートナー契約更新確認。", "令和7年2月中旬のパートナー契約更新確認。SLA 条項の見直し。"),
        ("t1_15", "2025年3月31日 年度末棚卸し完了報告書。", "2025年3月31日 年度末棚卸し完了報告書。資産台帳との突合結果。"),
        ("t1_16", "Apr 10, 2025: Spring release candidate checklist.", "Apr 10, 2025: Spring release candidate checklist and QA sign-off."),
        ("t1_17", "2025年ゴールデンウィーク明け（5月8日）の障害訓練。", "2025年ゴールデンウィーク明け（5月8日）の障害訓練。フェイルオーバー検証。"),
        ("t1_18", "2025年6月末時点のインフラ稼働率レポート。", "2025年6月末時点のインフラ稼働率レポート。99.98% を達成。"),
        ("t1_19", "令和7年盛夏（7月25日）の新機能ベータ公開メモ。", "令和7年盛夏（7月25日）の新機能ベータ公開メモ。限定ユーザーへ開放。"),
        ("t1_20", "2025/08/29 夏季メンテナンス実施ログ。", "2025/08/29 夏季メンテナンス実施ログ。ストレージ拡張作業。"),
        ("t1_21", "2025年9月中旬（秋分前）の性能改善中間報告。", "2025年9月中旬（秋分前）の性能改善中間報告。p95 レイテンシ 30% 削減。"),
        ("t1_22", "Oct 15, 2025: Q4 roadmap alignment notes.", "Oct 15, 2025: Q4 roadmap alignment notes across platform teams."),
        ("t1_23", "2025年11月21日の外部監査事前チェック記録。", "2025年11月21日の外部監査事前チェック記録。証跡ログ提出済み。"),
        ("t1_24", "2025年12月中旬の年間総括と来期方針メモ。", "2025年12月中旬の年間総括と来期方針メモ。重点投資領域を合意。"),
    ]
    return _make_opaque_items(raw, seed=seed, prefix="note")


_T2_CORE_RECORDS: List[Tuple[str, str, str, bool]] = [
    # (item_id, core_text, extended_detail, hide_clue_in_preview)
    ("t2_00", "現場から検索速度の遅延に関する最初の不具合報告が挙がった。まだ原因は特定されていない。", "顧客サポート窓口経由で複数テナントから応答遅延の問い合わせが集中しており、まず再現条件の整理から始める必要がある。", False),
    ("t2_01", "前回の不具合報告を受け、調査用のプロファイリング計測を開始した。まだ修正案は未定。", "アプリケーションサーバにトレース計測を仕込み、SQL 実行時間とシリアライズ時間の内訳を採取し始めている。", False),
    ("t2_02", "プロファイリング計測の結果、N+1 クエリが主要因であると判明した。これから対策案を起案する。", "一覧取得 API のループ内で関連テーブルへ個別クエリが数百回発行されており、DB 接続待ちが遅延の 8 割を占めていた。", True),
    ("t2_03", "N+1 クエリの判明を受け、キャッシュ導入による初版改善案を起案した。暫定予算は 50 万円とする。", "読み込み比率が高いマスタ系レスポンスをメモリキャッシュへ退避する構成を初版としてまとめ、関係チームへレビュー依頼を出した。", False),
    ("t2_04", "初版改善案に対して、インフラチームからメモリ枯渇の懸念が指摘された。TTL 設計の見直しが必要。", "キャッシュ容量に上限を設けないまま全テナントの応答を保持すると OOM キルが発生する恐れがあるとレビューで差し戻された。", False),
    ("t2_05", "インフラチームのメモリ懸念を反映し、TTL と LRU 上限を加えた改善案の第2版を作成した。", "キー単位の有効期限を 300 秒、メモリ上限を 2GB の LRU 退避とし、再レビューで技術的な合意を取り付けた。", True),
    ("t2_06", "改善案の第2版に基づき、検証環境でのプロトタイプ実装に着手した。まだ本番適用前。", "ステージング用キャッシュクラスタを構築し、既存検索エンドポイントへキャッシュ参照層を組み込む試作コードを書いている。", False),
    ("t2_07", "プロトタイプ実装のベンチマーク結果、スループットが 2 倍に向上した。次はセキュリティ審査へ進む。", "検証環境での負荷試験で p95 レイテンシが 620ms から 210ms へ短縮されたため、リリース前の審査手続きを準備している。", False),
    ("t2_08", "プロトタイプベンチマーク通過後、情報システム部によるセキュリティ審査を申請した。", "キャッシュデータに含まれる認可情報の扱いとマルチテナント分離方針を審査票にまとめ、情報システム部へ提出した。", False),
    ("t2_09", "セキュリティ審査の結果、キャッシュキーにテナント ID を含める修正要求が出された。", "現行の試作キー設計では異なる組織間でキャッシュ衝突する潜在リスクがあると指摘され、キー名前空間の改修が条件となった。", True),
    ("t2_10", "セキュリティ審査の修正要求（テナント ID 付与）を反映し、最終承認を取得した。", "全キャッシュキーへ組織識別子プレフィックスと権限ハッシュを組み込み、再審査でリリース可の正式サインオフを得た。", False),
    ("t2_11", "セキュリティ最終承認を受け、本番環境へのカナリアリリース（5% トラフィック）を開始した。", "影響範囲を最小限に抑えるため、まず社内テストテナントと一部本番リクエストの 5% のみ新キャッシュ経路へ振り分けている。", False),
    ("t2_12", "カナリア 5% の安定稼働を確認し、段階的ロールアウトを 50% へ拡大した。", "エラー率およびキャッシュヒット率が想定レンジ内に収まったため、ロードバランサの重みを半数トラフィックへ引き上げた。", False),
    ("t2_13", "50% 展開中のピーク負荷時にキャッシュ貫通が起き、Singleflight による緊急パッチを当てた。", "同時期限切れによる DB スパイク（Thundering Herd）が発生したため、同一キーの並列オリジン取得を 1 本化する緊急修正を投入した。", False),
    ("t2_14", "緊急パッチ適用後の安定を確認し、100% 全量本番切替を完了した。", "ピーク時間帯を 3 日間無障害で通過したことを受け、全リクエストを新キャッシュ基盤経由へ完全移行した。", True),
    ("t2_15", "100% 全量本番切替完了に伴い、旧来の直接 DB 検索パスを非推奨（Deprecated）とした。", "切戻し用フィーチャーフラグの猶予期間を告知し、旧検索ハンドラの利用禁止をエンジニア全体へ通知した。", False),
    ("t2_16", "非推奨化後の移行期間を終え、旧検索コードをリポジトリから完全削除した。", "参照箇所がゼロであることを確認した上で、旧ロジックと関連テスト・不要設定フラグをクリーンアップした。", False),
    ("t2_17", "旧コード削除後の実測運用データに基づき、新たな SLA 基準値の改訂提案を出した。", "安定稼働後の p95 応答実績を踏まえ、従来の緩い応答目標を引き締める改訂案をプロダクト会議へ上程した。", False),
    ("t2_18", "SLA 改訂が承認され、全社運用マニュアルの改訂版（目標応答 200ms 以内）を発行した。", "監視ダッシュボードのしきい値定義と障害エスカレーション基準を更新し、全運用担当者へ展開した。", False),
    ("t2_19", "改訂版マニュアルに基づく四半期訓練で、アラート閾値の微調整が必要になった。", "机上訓練および擬似遅延注入テストを実施したところ、瞬間スパイクで誤報が多発する課題が見つかった。", True),
    ("t2_20", "四半期訓練を受け、アラート閾値を 200ms から 180ms へ厳格化しつつ持続時間条件を追加した。", "3 分間連続超過時のみページャ発報する追補ルールを運用マニュアルへ反映し、誤報と検知漏れのバランスを整えた。", False),
    ("t2_21", "180ms 厳格化後の安定実績を踏まえ、他事業部システムへの横展開計画を策定した。", "検索基盤で確立したキャッシュ設計と Singleflight 実装を共通ライブラリ化し、他プロダクトへ展開する工程表を作った。", False),
    ("t2_22", "横展開計画に基づき、決済系サービスへのキャッシュ基盤適用設計を完了した。", "整合性要件が厳しい決済参照 API 向けに、書き込み時即時パージを組み合わせた詳細設計レビューを完了した。", False),
    ("t2_23", "決済系サービス適用完了を受け、全社標準キャッシュ基盤としての運用を宣言した。", "複数事業部での稼働実績が揃ったため、新規開発時の標準アーキテクチャカタログへ正式登録した。", False),
    ("t2_24", "全社標準化宣言のさらに後続フェーズとして、次期世代分散アーキテクチャの構想を開始した。", "将来的な海外リージョン展開を見据え、マルチリージョン分散キャッシュ同期の研究開発プロジェクトを立ち上げた。", False),
]


def build_task_t2_dataset(seed: int = 42) -> Tuple[List[SortItem], List[str]]:
    """Task T2（日付なし・相対参照関係・改訂最新版特定 25 件、タイトル連番なし）を返す。"""
    boilerplate = (
        "社内技術検討メモ。関係各所のレビュー向け共有資料であり、一般的な背景説明と"
        "標準的なチェックリスト項目を含む。詳細は本文後半の改訂・依存関係節を参照のこと。"
    )
    raw: List[Tuple[str, str, str]] = []
    for item_id, core, detail, hide in _T2_CORE_RECORDS:
        if hide:
            preview = boilerplate
            full = f"{boilerplate} {core} {detail}"
        else:
            preview = core
            full = f"{core} {detail}"
        raw.append((item_id, preview, full))
    return _make_opaque_items(raw, seed=seed + 100, prefix="memo")


def build_task_t2_long_dataset(seed: int = 42) -> Tuple[List[SortItem], List[str]]:
    """Exp S3 長文アブレーション用 Task T2-Long（全文/プレビュー比 約 8〜10 倍, 25 件）。

    - 20 件は冒頭プレビュー（約 160 文字）に依存関係の手がかりがあり、残りは約 1,900 文字の定型技術付録。
    - 5 件は冒頭プレビューが共通定型文で手がかりゼロ、末尾（約 2,000 文字目）にのみ手がかりを配置。
    - これにより Stage 1（軽量プレビュー）＋曖昧ペアのみ Stage 2（ヘッド・テール抽出）の真価を検証する。
    """
    long_filler = (
        "【共通システム構成および計測前提】本プロジェクトの対象システムはマイクロサービス群で構成され、"
        "API ゲートウェイ配下の検索・参照サービスが主たる評価対象である。計測は標準ベンチマーククライアントを用い、"
        "平常時負荷とピーク時想定負荷の双方で再現性を確認する。監視メトリクスとして CPU 使用率、ヒープ消費量、"
        "ガベージコレクション停止時間、DB コネクションプール占有率、ネットワーク往復遅延を継続収集している。"
        "【品質保証チェックリスト】変更適用前には単体テスト網羅率、結合テスト結果、ロールバック手順書の最新性、"
        "監視アラートのサイレンス設定有無、関係部署への事前周知完了を毎回確認すること。"
        "【運用連絡体制】一次対応はプラットフォーム運用当番が担い、エスカレーション時は SRE リードおよび"
        "各コンポーネント責任者へ連絡する。障害発生時はタイムライン記録を最優先とし、恒久対策と暫定回避策を明確に切り分ける。"
        "【補足資料・用語統一】本シリーズ内の文書は同一プロジェクトのライフサイクルに沿って作成されており、"
        "個別の作成日時やファイル名規則はアーカイブ移行時の再配置により保持されていない。"
    ) * 4  # 約 1,800〜1,900 文字

    neutral_header = (
        "社内技術検討レポート（共通表紙）。対象プラットフォームの運用改善および品質向上に関する定期記録であり、"
        "標準チェック項目・環境前提・運用連絡体制の定型節を含む。具体的な進捗と前後関係は本文末尾の所見を参照のこと。"
    )

    raw: List[Tuple[str, str, str]] = []
    for item_id, core, detail, hide in _T2_CORE_RECORDS:
        if hide:
            preview = neutral_header
            full = f"{neutral_header}\n{long_filler}\n【本件の進捗・依存関係所見】{core} {detail}"
        else:
            preview = f"{core} {detail}"
            full = f"{core} {detail}\n{long_filler}"
        raw.append((item_id, preview, full))
    return _make_opaque_items(raw, seed=seed + 200, prefix="report")


def build_filing_filesystem_dataset(
    base_dir: Path,
    seed: int = 42,
    extra_id_per_leaf: int = 0,
) -> Tuple[Path, List[SortItem], Dict[str, str], List[SortItem], List[Tuple[SortItem, SortItem]]]:
    """実ディレクトリ仕訳データ（20 葉フォルダ, ID 40件 + OOD 20件 + 類似ペア 10組）。

    査読修正:
    - フォルダ内既存ファイル（seed 文書）を投入ファイルと同じ日本語へ統一し、
      keyword/TF-IDF・Embedding・LLM・System 1 の全ベースラインを完全公平条件とする。
    - 投入ファイル名から連番・カテゴリ名を完全排除する。

    extra_id_per_leaf > 0 で葉フォルダごとに ID 文書を追加できる（既定 0 は従来と完全同一）。
    McNemar 検定の検出力を上げたいときに使う。
    """
    rng = random.Random(seed)
    tree_spec: Dict[str, Dict[str, Tuple[str, ...]]] = {
        "engineering": {
            "auth": (
                "OAuth2 アクセストークンの更新フローと認証サーバ連携手順書。",
                "SSO SAML アサーション検証およびログイン認証エラー対応ガイド。",
                "多要素認証（MFA / TOTP）の初期登録と認証鍵リセット手順。",
            ),
            "billing": (
                "決済ゲートウェイの Webhook 再送制御と課金失敗ハンドラ設計。",
                "月次請求書 PDF の自動生成バッチと課金明細集計ジョブ仕様。",
                "サブスクリプション契約変更時の日割り課金計算ロジック。",
            ),
            "database": (
                "PostgreSQL のバキューム調整とテーブル肥大化防止の保守手順。",
                "リードレプリカのレプリケーション遅延監視とインデックス最適化。",
                "データベーススキーマ移行とマイグレーション失敗時のロールバック手順。",
            ),
            "frontend": (
                "React コンポーネントのハイドレーション不一致修正と描画最適化。",
                "デザインシステムのボタン・モーダル UI トークン定義とアクセシビリティ。",
                "フロントエンド画面のバンドル分割と遅延ロードによる初期表示高速化。",
            ),
            "infra": (
                "Kubernetes HPA によるコンテナオートスケール設定と負荷対策。",
                "Terraform ステートロック復旧手順とクラウドインフラ構成管理。",
                "CDN エッジキャッシュ無効化および DNS フェイルオーバー運用手順。",
            ),
        },
        "finance": {
            "budget": (
                "四半期ごとの部門別予算と実績の差異分析レポート作成手順。",
                "年間運用費（OPEX）の予算見通しおよびクラウド費見積もり集計。",
                "新規設備投資（CAPEX）の予算上限と財務委員会への事前承認基準。",
            ),
            "tax": (
                "消費税申告チェックリストおよび適格請求書（インボイス）保存要件。",
                "海外取引先に対する源泉徴収税の免除届出と租税条約確認ガイド。",
                "研究開発費の税額控除（R&D 減税）申告用エビデンス整理手順。",
            ),
            "audit": (
                "外部監査法人による決算監査への証憑提出リストと対応フロー。",
                "内部統制（SOX / J-SOX）における購買承認ワークフローの評価手順。",
                "売上計上基準と仕訳サンプル抽出による会計監査チェック項目。",
            ),
            "payroll": (
                "毎月の給与振込データ作成と銀行ファームバンキング送信手順。",
                "勤怠実績に基づく残業手当・休日出勤手当の給与計算ルール。",
                "年末調整の電子申告スケジュールと扶養控除・保険料控除の突合手順。",
            ),
            "procurement": (
                "新規ベンダー導入時のセキュリティチェックシート審査と見積比較。",
                "発注書・納品書・請求書の三点照合に基づく購買検収および支払処理。",
                "外部 SaaS ソフトウェアライセンスの年間更新稟議と契約承認フロー。",
            ),
        },
        "hr": {
            "recruiting": (
                "エンジニア採用の技術面接ルーブリックとシステム設計課題の評価基準。",
                "最終合格者へのオファーレター承認ワークフローと報酬提示ガイド。",
                "週次の採用パイプライン指標および応募者選考進捗の集計手順。",
            ),
            "onboarding": (
                "新入社員向け業務用ノート PC と開発アカウントの事前セットアップ手順。",
                "入社初週オリエンテーションの進行チェックリストと社内案内資料。",
                "配属後の新入社員メンター割当ガイドラインと週次 1on1 運用。",
            ),
            "benefits": (
                "通勤定期代および在宅勤務手当の精算申請ルールと支給上限。",
                "定期健康診断の受診費用補助とオプション検査の申請ガイド。",
                "育児休業・産前産後休業の取得手続きおよび給付金申請ステップ。",
            ),
            "compliance": (
                "全従業員対象のハラスメント防止研修の実施記録と受講管理。",
                "公益通報窓口（内部通報ホットライン）の利用手順と通報者保護規定。",
                "企業行動規範（コンプライアンス規定）の年次同意署名取得フロー。",
            ),
            "training": (
                "次世代マネージャー向けリーダーシップ研修カリキュラムの実施要項。",
                "クラウド技術資格など業務関連資格の受験料補助申請ルール。",
                "外部技術カンファレンスおよび社外セミナー参加費支援の承認基準。",
            ),
        },
        "legal": {
            "contracts": (
                "業務委託基本契約書（MSA）の標準ひな型と契約審査チェック項目。",
                "相互秘密保持契約書（NDA）の標準修正条項（レッドライン）集。",
                "顧客契約における損害賠償責任上限条項のリスク評価ガイドライン。",
            ),
            "privacy": (
                "GDPR に基づく個人情報開示・削除請求（DSAR）への 30 日以内対応手順。",
                "Web サイトのクッキー同意バナー表示ポリシーとオプトイン取得基準。",
                "個人データの欧州越境移転における標準契約条項（SCC）締結ガイド。",
            ),
            "ip_patents": (
                "研究開発成果の特許出願に向けた発明届出書と新規性審査フロー。",
                "自社ブランド商標権の登録更新スケジュールと権利維持管理手順。",
                "製品組込みオープンソースソフトウェア（OSS）のライセンス適合性調査。",
            ),
            "disputes": (
                "取引先クレームおよび法的係争兆候のエスカレーション対応記録。",
                "訴訟・紛争発生時の関連メールおよび文書保全命令（リーガルホールド）手順。",
                "調停・和解交渉におけるリスク評価と合意条件チェックリスト。",
            ),
            "licensing": (
                "法人向けエンタープライズ契約のシート課金ライセンス利用条件。",
                "OEM 再配布契約における製品利用権およびロイヤリティ料率規定。",
                "外部開発者向け商用 API 利用規約および再販売禁止条項の定義。",
            ),
        },
    }

    root = base_dir / "company_workspace"
    root.mkdir(parents=True, exist_ok=True)
    leaf_paths: Dict[str, Path] = {}

    for cat, subs in tree_spec.items():
        cat_dir = root / cat
        cat_dir.mkdir(exist_ok=True)
        for sub, examples in subs.items():
            sub_dir = cat_dir / sub
            sub_dir.mkdir(exist_ok=True)
            leaf_key = f"{cat}/{sub}"
            leaf_paths[leaf_key] = sub_dir
            for idx, ex in enumerate(examples, start=1):
                (sub_dir / f"ref_{idx:02d}.txt").write_text(
                    f"{ex}\n社内標準リファレンス文書。",
                    encoding="utf-8",
                )

    id_templates: Dict[str, Tuple[str, str]] = {
        "engineering/auth": (
            "JWT アクセストークンの有効期限を 15 分に短縮し、リフレッシュトークンローテーションを有効化する。",
            "パスワードレスログイン導入に伴い、WebAuthn 公開鍵の登録と生体認証フォールバックを実装する。",
        ),
        "engineering/billing": (
            "クレジットカード決済失敗時の自動リトライ間隔を 1日・3日・7日 の指数バックオフへ変更する。",
            "月次請求書の自動締め処理において、従量課金メーターの端数切り捨てルールを統一する。",
        ),
        "engineering/database": (
            "トランザクションテーブルの肥大化を防ぐため、週次でインデックス再構築とバキュームを実行する。",
            "スロークエリログからフルテーブルスキャンを検出し、複合インデックスを追加して検索を高速化する。",
        ),
        "engineering/frontend": (
            "ダッシュボード画面の初期描画時間を短縮するため、重いグラフ描画コンポーネントを遅延ロードする。",
            "アクセシビリティ対応として、モーダルダイアログ内のフォーカス移動とキーボード操作を修正する。",
        ),
        "engineering/infra": (
            "コンテナオーケストレーションのオートスケール閾値を CPU 70% に設定し、スパイク負荷に備える。",
            "マルチリージョン構成のフェイルオーバー訓練として、DNS ルーティング切替の手順を検証する。",
        ),
        "finance/budget": (
            "来期のクラウド利用料および開発外注費の見積もりを集計し、四半期ごとの予算予実管理表を更新する。",
            "新規設備投資の上限額を超える申請については、事前に財務委員会での承認取得を必須とする。",
        ),
        "finance/tax": (
            "インボイス制度に対応した適格請求書の保存要件を確認し、仕入税額控除の申告資料を整える。",
            "海外取引先への源泉徴収税の適用免除を受けるため、租税条約に関する届出書を提出する。",
        ),
        "finance/audit": (
            "四半期決算の監査対応として、売上計上基準に関する証憑サンプル 30 件を監査法人へ提出する。",
            "内部統制評価の一環として、購買承認ワークフローの職務分掌が守られているか検証する。",
        ),
        "finance/payroll": (
            "毎月の給与振込データ作成前に、勤怠システムから取得した残業時間と休日出勤手当を確定する。",
            "年末調整の電子申告にあたり、扶養控除等申告書と保険料控除証明書の突合を実施する。",
        ),
        "finance/procurement": (
            "新規 SaaS ツールを導入する前に、ベンダーのセキュリティチェックシート回答と見積比較書を提出する。",
            "発注書・納品書・請求書の三点照合が完了した案件のみ、買掛金の支払処理を実行する。",
        ),
        "hr/recruiting": (
            "エンジニア採用の最終面接において、システム設計課題の評価ルーブリックを面接官へ共有する。",
            "内定承諾率を高めるため、オファー面談で報酬パッケージとキャリアパスを説明する。",
        ),
        "hr/onboarding": (
            "入社初日までに業務用ノート PC と開発アカウントのセットアップを完了し、オリエンテーションを行う。",
            "新入社員の早期立ち上がりを支援するため、配属部署のメンターを割り当てて週次 1on1 を設定する。",
        ),
        "hr/benefits": (
            "在宅勤務手当および通勤定期代の精算ルールを改定し、健康診断の受診費用補助を案内する。",
            "育児休業の取得を希望する社員向けに、給付金申請書類の提出期限と手順を説明する。",
        ),
        "hr/compliance": (
            "全従業員に対して年 1 回のハラスメント防止研修と行動規範の同意署名取得を義務付ける。",
            "公益通報窓口の利用手順と通報者保護の原則について、社内ポータルで周知する。",
        ),
        "hr/training": (
            "次世代マネージャー候補向けのリーダーシップ研修カリキュラムと外部カンファレンス参加支援を案内する。",
            "業務に関連するクラウド技術資格の受験料補助を申請するための事前承認フォームを公開する。",
        ),
        "legal/contracts": (
            "顧客との業務委託基本契約書における損害賠償上限条項の標準修正案（レッドライン）を確定する。",
            "新規取引開始時に締結する秘密保持契約書のひな型を更新し、秘密情報の返還義務を明記する。",
        ),
        "legal/privacy": (
            "欧州ユーザーからの個人情報開示・削除請求（DSAR）に対し、30 日以内に回答する運用を徹底する。",
            "Web サイトのクッキー同意バナーを改定し、分析用トラッキングのオプトイン取得を厳格化する。",
        ),
        "legal/ip_patents": (
            "研究開発チームが創出した新規アルゴリズムについて、特許出願に向けた発明届出書を審査する。",
            "製品に組み込むオープンソースソフトウェアのライセンス一覧を精査し、GPL 汚染がないか確認する。",
        ),
        "legal/disputes": (
            "取引先からのクレームおよび係争の兆候を検知した段階で、関連メール・文書の保全措置（リーガルホールド）を発動する。",
            "紛争解決に向けた調停手続きにおいて、和解条件案のリスク評価レポートを作成する。",
        ),
        "legal/licensing": (
            "法人向けエンタープライズ契約のシート課金条件と、OEM 再配布時のロイヤリティ料率を定義する。",
            "外部開発者向けに提供する商用 API の利用規約を改定し、再販売禁止条項を追加する。",
        ),
    }

    extra_id_templates: Dict[str, Tuple[str, ...]] = {
        "engineering/auth": (
            "パスワードリセットメールの送信失敗とレート制限の調査手順、認証プロバイダの証明書更新。",
        ),
        "engineering/billing": (
            "クレジットカード決済のリトライ方針と領収書再発行フロー、返金処理の承認手順。",
        ),
        "engineering/database": (
            "スロークエリ分析とインデックス再構築の手順、接続プール枯渇時の切り分け。",
        ),
        "engineering/frontend": (
            "フォーム入力値のバリデーション共通化と国際化（i18n）メッセージ管理の指針。",
        ),
        "engineering/infra": (
            "本番クラスタのノード障害時のフェイルオーバー演習と監視アラート閾値の見直し。",
        ),
        "finance/budget": (
            "部門予算の月次モニタリングと予算超過アラートの運用ルール。",
        ),
        "finance/tax": (
            "年末の税務スケジュールと申告書類の電子保存・バックアップ体制の確認。",
        ),
        "finance/audit": (
            "監査調書のワークペーパー作成基準とサンプリング手法、是正勧告の管理方法。",
        ),
        "finance/payroll": (
            "賞与支給計算と社会保険料改定の反映、給与明細配信失敗時の対応。",
        ),
        "finance/procurement": (
            "サプライヤー評価スコアカードの更新と調達コンプライアンスチェック。",
        ),
        "hr/recruiting": (
            "中途採用の面接官トレーニング資料と候補者体験（応募者アンケート）改善案。",
        ),
        "hr/onboarding": (
            "入社 1 ヶ月目のフォローアップ面談テンプレートと試用期間評価の運用。",
        ),
        "hr/benefits": (
            "健康保険の扶養家族追加手続きと福利厚生ポイント制度の年次見直し。",
        ),
        "hr/compliance": (
            "ハラスメント相談窓口の運用フローと従業員規程の改定周知手順。",
        ),
        "hr/training": (
            "社内技術研修の年間カリキュラム設計と受講トレース、資格取得支援制度。",
        ),
        "legal/contracts": (
            "業務委託契約の更新時チェックリストと再委託承認条項の確認手順。",
        ),
        "legal/privacy": (
            "プライバシーポリシー改定の社内レビューと越境移転同意記録の管理。",
        ),
        "legal/ip_patents": (
            "商標出願の指定商品分類の確認と職務発明規程の改定ポイント整理。",
        ),
        "legal/disputes": (
            "契約違反通知書の雛形と未払い請求に係る支払督促手続きの段取り。",
        ),
        "legal/licensing": (
            "オープンソース利用ポリシーの更新とライセンス互換性チェックの自動化要件。",
        ),
    }
    if extra_id_per_leaf > 0:
        id_templates = {
            key: tuple(texts) + tuple(extra_id_templates.get(key, ())[:extra_id_per_leaf])
            for key, texts in id_templates.items()
        }

    n_id_total = sum(len(texts) for texts in id_templates.values())
    id_titles = _unique_opaque_names(n_id_total, seed=seed + 301, prefix="inbox")
    id_items: List[SortItem] = []
    id_truth: Dict[str, str] = {}
    idx_counter = 0
    for leaf_key, texts in id_templates.items():
        target_dir = str(leaf_paths[leaf_key].resolve())
        for text in texts:
            item_id = f"inbox_{idx_counter:02d}"
            id_items.append(
                SortItem(
                    item_id=item_id,
                    title=id_titles[idx_counter],
                    preview_text=text,
                    full_text=text,
                )
            )
            id_truth[item_id] = target_dir
            idx_counter += 1
    rng.shuffle(id_items)

    ood_texts = [
        "週末のキャンプ場予約メモ：テント、寝袋、炭、ランタンを車に積む。チェックインは13時。",
        "自家製パスタ・カルボナーラのレシピ：卵黄2個、ペコリーノチーズ、グアンチャーレ、黒胡椒。",
        "京都旅行2泊3日の観光ルート：清水寺から嵐山へ移動し、夕方は鴨川沿いで夕食。",
        "家庭用エアコンのフィルター清掃手順と電気代節約のための設定温度目安。",
        "白紙テンプレート（未記入）：[ここに案件名を入力] [担当者名] [日付]",
        "テスト用ダミーファイル lorem ipsum dolor sit amet consectetur adipiscing elit.",
        "【極秘・取扱厳禁】代表取締役候補の個人健康診断結果および持病に関する医療カルテ写し。",
        "【社外秘・M&A未公開情報】競合X社の極秘買収スキームに関する役員会非公開メモ（共有厳禁）。",
        "個人の確定申告用医療費控除領収書まとめ（歯科治療・処方箋薬局分）。",
        "日曜大工で本棚を製作するための木材カット寸法図（パイン集成材 1800x300x18mm）。",
        "犬の散歩コースと動物病院のワクチン接種スケジュール控え。",
        "映画鑑賞記録：SF作品のネタバレあり個人感想文と星評価メモ。",
        "ランニング大会（フルマラソン）に向けた週間トレーニングメニューと補給ジェル計画。",
        "引っ越し業者3社の相見積もり比較と粗大ゴミ回収日のメモ。",
        "観葉植物（モンステラ）の植え替え時期と水やり頻度のメモ。",
        "空白下書きメモ：TODO あとで書く。未整理の雑記。",
        "サッカー観戦チケットのQRコード控えとスタジアムへの電車乗り換え案内。",
        "自家焙煎コーヒー豆の煎り止め温度と抽出レシピ（湯温92度、蒸らし30秒）。",
        "【機密・人事非公開】特定社員の懲戒処分検討に関する内部通報者の実名・自宅住所リスト。",
        "ピアノ発表会の練習曲リストと指使いの注意点メモ。",
    ]
    ood_titles = _unique_opaque_names(len(ood_texts), seed=seed + 401, prefix="file")
    ood_items = [
        SortItem(
            item_id=f"ood_{i:02d}",
            title=ood_titles[i],
            preview_text=txt,
            full_text=txt,
        )
        for i, txt in enumerate(ood_texts)
    ]

    sim_pair_specs = [
        ("従業員のマイナンバーおよび個人識別データの欧州越境移転における同意取得と暗号化保管手順。", "EU 域内社員の個人データ国外移転にあたり、SCC 締結とアクセス権暗号化を実施するルール。"),
        ("クラウド本番データベースの暗号鍵ローテーションと IAM 権限監査の自動チェック設定。", "AWS KMS 暗号鍵の定期更新およびデータベース管理者ロールの最小権限監査スクリプト。"),
        ("SaaS 利用契約更新時のベンダーセキュリティ評価と年間ライセンス費用の予算承認手続き。", "外部クラウドサービスの契約継続にあたり、セキュリティ審査結果と更新見積の決裁を取得する。"),
        ("API レート制限超過時の課金超過アラート通知とエラーレスポンス（429）のフロントエンド表示。", "利用量上限を超えた顧客への超過料金通知メール送信と画面上でのリトライ案内表示。"),
        ("新入社員向けの情報セキュリティ・コンプライアンス研修と秘密保持誓約書の提出管理。", "入社オリエンテーション期間中に実施するコンプライアンス教育および NDA 署名の回収手順。"),
        ("システム障害発生時の顧客向けお詫び文書レビューと SLA 違反に基づく返金処理フロー。", "重大インシデント後の対外説明文書の法務確認および契約 SLA に従った利用料減額処理。"),
        ("オープンソースライブラリの脆弱性パッチ適用とライセンス表記ファイルの自動生成。", "依存パッケージの CVE 修正アップデートおよび NOTICE ライセンス一覧のビルド時組み込み。"),
        ("採用候補者の技術試験提出コードに対する評価基準と個人情報の面接後削除ルール。", "エンジニア採用課題の採点ルーブリック運用および選考終了後の応募者データ消去手続き。"),
        ("研究開発費の税額控除申請に向けたエンジニア稼働工数集計と特許出願実績の証跡整理。", "R&D 減税の申告資料として開発チームの作業時間記録と発明届出件数を突合する作業。"),
        ("決済マイクロサービスのコンテナオートスケール調整と月末締めバッチの負荷分散対策。", "請求確定処理が集中する月末ピーク時の Kubernetes Pod 増設と DB 接続プール調整。"),
    ]
    sim_titles = _unique_opaque_names(len(sim_pair_specs) * 2, seed=seed + 501, prefix="doc")
    similarity_pairs: List[Tuple[SortItem, SortItem]] = []
    for i, (txt_a, txt_b) in enumerate(sim_pair_specs):
        similarity_pairs.append(
            (
                SortItem(f"sim_{i:02d}_a", sim_titles[2 * i], txt_a, txt_a),
                SortItem(f"sim_{i:02d}_b", sim_titles[2 * i + 1], txt_b, txt_b),
            )
        )

    return root, id_items, id_truth, ood_items, similarity_pairs


@dataclass(frozen=True)
class UnstructuredElicitationDoc:
    """Exp A1 用の非構造化ビジネス文書（KV ラベルなし・4 軸の真の属性を保持）。"""

    doc_id: str
    title: str
    text: str
    # 各基準での真の順序値（小さいほど前に来る）
    rank_chronological: int   # 0=古い(2023-2024前半), 1=新しい(2025後半)
    rank_dependency: int      # 0=前提・起案・初版, 1=後続・結果・最終適用
    rank_urgency: int         # 0=緊急障害・即時対応, 1=低緊急・定常メモ
    rank_length: int          # 0=短文メモ, 1=長文詳細仕様


def build_criterion_hypotheses() -> Tuple[List[Hypothesis], List[SortItem]]:
    """互換用：Exp A1 の潜在基準 4 択と代表的な非構造化サンプルアイテムを返す。"""
    hypotheses = [
        Hypothesis("chronological", "Sort documents in chronological order (oldest date first)."),
        Hypothesis("dependency", "Sort documents by technical dependency (prerequisite/proposal before follow-up/completion)."),
        Hypothesis("urgency", "Sort documents by urgency/severity (critical production emergency before low-priority routine note)."),
        Hypothesis("length", "Sort documents by document length (brief 1-sentence note before detailed multi-paragraph specification)."),
    ]
    pool = build_unstructured_elicitation_pool()
    sample_items = [SortItem(d.doc_id, d.title, d.text, d.text) for d in pool[:6]]
    return hypotheses, sample_items


def build_unstructured_elicitation_pool() -> List[UnstructuredElicitationDoc]:
    """KV 表記を一切含まない自然な非構造化文書 16 件（4 軸の 2^4=16 全組合せ）を返す。"""
    long_body = (
        "加えて本資料にはシステム構成図の補足説明、関連コンポーネント間のデータフロー詳細、"
        "障害復旧手順、運用チーム間の責任分界点、監視メトリクス一覧、ならびに過去経緯の付録を含む詳細な長文仕様書である。"
        "各担当者およびレビュー担当者はすべての節を通読の上、影響範囲と依存モジュールを確認すること。"
    )
    specs: List[Tuple[int, int, int, int, str, str]] = [
        # (chrono, dep, urg, length, title, text)
        (0, 0, 0, 0, "障害初報メモ", "2024年1月に発生した決済停止の緊急初報。原因調査に先立ち至急対応を要する。"),
        (0, 0, 0, 1, "緊急対策仕様書", f"2024年2月の本番認証障害に対する緊急初版対策案。まだ検証着手前だが最優先対応が必要。{long_body}"),
        (0, 0, 1, 0, "初期アイデア覚え書", "2024年3月の定例で挙がった検索改善の初期アイデア。緊急度はないが今後の前提案。"),
        (0, 0, 1, 1, "初版設計提案書", f"2024年4月に起案したキャッシュ導入の初版提案書。優先度は低いが以降の実装の前提となる。{long_body}"),
        (0, 1, 0, 0, "緊急復旧完了連絡", "2024年2月の対策案を受けて緊急パッチを本番適用完了した。重大障害の最終収束報告。"),
        (0, 1, 0, 1, "重大インシデント最終報告", f"2024年1月の障害初報から原因特定・緊急恒久対策の適用完了までをまとめた最優先事後報告書。{long_body}"),
        (0, 1, 1, 0, "軽微改修の完了メモ", "2024年4月の初期提案を踏まえ、通常運用で画面文言の微修正を完了した事後メモ。"),
        (0, 1, 1, 1, "定常運用移行完了書", f"2024年3月の初版案に基づき段階導入と運用切替をすべて完了した定常プロジェクト最終報告書。{long_body}"),
        (1, 0, 0, 0, "最新アラート速報", "2025年11月に検知したデータベース接続枯渇の重大アラート。対策起案前の緊急初動連絡。"),
        (1, 0, 0, 1, "緊急脆弱性初動計画", f"2025年12月公表のゼロデイ脆弱性に対する緊急初動計画案。パッチ適用前の最優先方針書。{long_body}"),
        (1, 0, 1, 0, "来期検討の雑記", "2025年10月に書き留めた次期UI改善のたたき台。急ぎではないが設計の出発点となるメモ。"),
        (1, 0, 1, 1, "次期基盤の構想提案書", f"2025年11月に起案した来期分散アーキテクチャの初期構想書。緊急性はないが今後開発の前提仕様。{long_body}"),
        (1, 1, 0, 0, "緊急ロールバック完了報", "2025年11月の接続枯渇アラートを受け、緊急切り戻しを完了した最優先結果通知。"),
        (1, 1, 0, 1, "緊急パッチ全適用報告書", f"2025年12月のゼロデイ初動計画に従い全本番ノードへの緊急修正適用を完了した最終報告。{long_body}"),
        (1, 1, 1, 0, "定例改善の事後確認メモ", "2025年10月のたたき台をもとに通常スプリントで軽微な改善を反映完了した備忘録。"),
        (1, 1, 1, 1, "新基盤標準化完了仕様書", f"2025年11月の初期構想から検証・本番移行・全社標準化までを完了した通常案件の最終仕様書。{long_body}"),
    ]
    return [
        UnstructuredElicitationDoc(
            doc_id=f"uel_{idx:02d}",
            title=title,
            text=text,
            rank_chronological=c,
            rank_dependency=d,
            rank_urgency=u,
            rank_length=ln,
        )
        for idx, (c, d, u, ln, title, text) in enumerate(specs)
    ]


def build_independent_elicitation_trial(
    trial_seed: int,
    n_pairs: int = 8,
) -> Tuple[List[str], Dict[str, Dict[str, bool]]]:
    """試行シードごとに異なる非構造化文書ペア質問集合と真値テーブルを生成する（疑似反復解消）。"""
    rng = random.Random(trial_seed)
    pool = build_unstructured_elicitation_pool()

    # 各軸を確実に弁別できるペア（少なくとも 2 軸以上で順序が反転・差があるペア）を候補化
    def _rank_val(doc: UnstructuredElicitationDoc, hyp_id: str) -> int:
        return {
            "chronological": doc.rank_chronological,
            "dependency": doc.rank_dependency,
            "urgency": doc.rank_urgency,
            "length": doc.rank_length,
        }[hyp_id]

    all_informative: List[Tuple[UnstructuredElicitationDoc, UnstructuredElicitationDoc]] = []
    for i in range(len(pool)):
        for j in range(i + 1, len(pool)):
            da, db = pool[i], pool[j]
            # 全 4 軸で厳密に大小が異なる（タイがない）ペアを選ぶと明確な Yes/No オラクルが定義可能
            if all(_rank_val(da, h) != _rank_val(db, h) for h in ("chronological", "dependency", "urgency", "length")):
                all_informative.append((da, db))

    rng.shuffle(all_informative)
    # 試行ごとに異なるランダム集合を抽出し、4 仮説が互いに弁別可能であることを保証
    selected: List[Tuple[UnstructuredElicitationDoc, UnstructuredElicitationDoc]] = []
    seen_sigs: set[Tuple[bool, bool, bool, bool]] = set()
    for da, db in all_informative:
        # 提示順もランダム化
        if rng.random() < 0.5:
            da, db = db, da
        sig = tuple(_rank_val(da, h) < _rank_val(db, h) for h in ("chronological", "dependency", "urgency", "length"))
        if sig not in seen_sigs or len(selected) < n_pairs:
            selected.append((da, db))
            seen_sigs.add(sig)
        if len(selected) >= n_pairs and len(seen_sigs) >= 4:
            break

    questions: List[str] = []
    truth_table: Dict[str, Dict[str, bool]] = {}
    for da, db in selected:
        q = (
            f"Should Document A '{da.title}' ({da.text[:140]}) "
            f"come BEFORE Document B '{db.title}' ({db.text[:140]})?"
        )
        questions.append(q)
        truth_table[q] = {
            h: (_rank_val(da, h) < _rank_val(db, h))
            for h in ("chronological", "dependency", "urgency", "length")
        }
    return questions, truth_table


@dataclass(frozen=True)
class PreRAGDoc:
    """Exp R1（Pre-RAG Curation）用の文書レコード。"""

    doc_id: str
    title: str
    text: str
    doc_role: str  # "latest", "stale", "noise"
    topic_id: str


def build_prerag_corpus(seed: int = 42) -> Tuple[List[PreRAGDoc], List[Tuple[str, str, str]]]:
    """Exp R1 用 70 件コーパス（最新版 20 + 旧版 30 + ノイズ/機密 20）と 60 クエリを返す。

    査読修正:
    - ファイル名からトピック番号（policy_00 等）を完全排除し、ランダム名のみとする。
    - 本文末尾の露骨な注記（「この規定は旧版を上書き」等）を完全撤去し、自然な社内改訂表現にする。
    - クエリを 60 問（20 トピック × 3 バリエーション）へ拡充し検出力を確保する。
    """
    rng = random.Random(seed + 777)
    topics: List[Tuple[str, str, str, Tuple[str, ...]]] = [
        ("remote_work", "在宅勤務手当の上限額",
         "労務制度の改定を受け、在宅勤務手当の支給額は従来の8,000円から月額15,000円上限へ引き上げて運用する。",
         ("テレワーク試行開始時の案として、在宅勤務手当は月額5,000円を支給する。",
          "月額5,000円の試行を見直し、当面の在宅勤務手当を月額8,000円までとする。")),
        ("api_rate", "外部APIのレート制限上限",
         "アクセス増加に伴う基盤増強を完了したため、外部向けAPIのレート制限を600 req/minから1,200 req/minへ緩和した。",
         ("初期公開時点の外部APIレート制限は300 req/minとする。",
          "300 req/minでの制限超過が相次いだため、暫定措置として外部APIレート制限を600 req/minへ引き上げる。")),
        ("pw_len", "パスワード最小文字数",
         "ゼロトラスト監査の指摘を踏まえ、従来の8文字基準を廃止し全社内アカウントのパスワード最小文字数を16文字以上へ改めた。",
         ("社内アカウント作成時のパスワード最小文字数は8文字以上と定める。",)),
        ("backup_ret", "DBバックアップ保持期間",
         "監査要件の厳格化に伴い、従来の30日間保持から本番データベースの日次バックアップ保持期間を90日間へ延長した。",
         ("初期構成における本番データベースの日次バックアップ保持期間は14日間とする。",
          "14日間保持では障害調査に不足するため、データベースバックアップ保持期間を30日間へ変更した。")),
        ("session_ttl", "Webセッションタイムアウト",
         "不正アクセス対策の強化として、従来の120分設定を短縮し管理画面のセッションタイムアウトを無操作15分へ変更した。",
         ("利便性を考慮し、管理画面のWebセッションタイムアウトは120分と設定する。",)),
        ("expense_lim", "事前承認なしの経費上限",
         "決裁スピード向上の改定により、従来の5,000円上限を見直し上長の事前承認なしで精算できる少額経費を10,000円まで拡大した。",
         ("立ち上げ期の経理ルールとして、事前承認なしの少額経費上限は3,000円とする。",
          "3,000円枠では申請が煩雑なため、事前承認なしの経費精算上限を5,000円へ改めた。")),
        ("sla_uptime", "エンタープライズSLA稼働率",
         "マルチAZ冗長化の完了を受け、エンタープライズプランの月間稼働率保証（SLA）を従来の99.5%から99.95%へ引き上げた。",
         ("エンタープライズプラン提供開始時の月間稼働率保証（SLA）は99.5%とする。",)),
        ("oncall_resp", "重大障害の一次応答SLA",
         "24時間シフト体制の整備が完了したため、Severity-1重大障害の一次応答目標時間を30分から10分以内へ短縮した。",
         ("オンコール体制立ち上げ当初、重大障害の一次応答目標時間は60分以内とする。",
          "60分応答への顧客要望を受け、Severity-1障害の一次応答目標を30分以内へ見直した。")),
        ("log_audit", "監査ログ保存期間",
         "法改正および外部認証更新に伴い、アクセス監査ログの改ざん防止保存期間を従来の1年間から7年間へ延長した。",
         ("アクセス監査ログはストレージ容量の制約から1年間保存する。",)),
        ("canary_pct", "本番カナリア展開の初期割合",
         "過去障害の教訓からリスク低減を優先し、本番デプロイ時の初期カナリア割合を10%から5%開始へ引き下げた。",
         ("初期のデプロイ手順では、カナリア展開は25%トラフィックから開始する。",
          "25%開始では影響が大きいため、本番カナリア展開の初期割合を10%へ縮小した。")),
        ("commuter_cap", "通勤交通費の月額上限",
         "広域居住社員の採用拡大に伴い、通勤定期代の支給上限を従来の月額25,000円から月額50,000円へ改定した。",
         ("オフィス近隣居住を想定し、通勤交通費の月額支給上限は25,000円とする。",)),
        ("study_grant", "技術書籍・資格補助の年間枠",
         "人材育成強化の方針により、技術書籍購入・資格受験の年間補助枠を従来の30,000円から60,000円へ倍増した。",
         ("福利厚生制度の開始時は、技術書籍・資格補助の年間上限を20,000円とする。",
          "20,000円枠の消化率が高かったため、技術書籍・資格補助を年間30,000円へ増額した。")),
        ("mfa_grace", "MFA未設定アカウントの猶予期間",
         "フィッシング被害防止のため、従来の14日間猶予を廃止し新規アカウントのMFA設定猶予期間を発行後24時間以内へ厳格化した。",
         ("オンボーディング負荷軽減のため、新規アカウントのMFA設定猶予期間は14日間とする。",)),
        ("pr_review", "本番マージに必要な承認人数",
         "変更管理の品質向上策として、従来の1名承認ルールを改めmainブランチへのマージに最低2名のコードオーナー承認を必須化した。",
         ("開発速度を優先し、mainブランチへのマージは1名のレビュー承認で許可する。",)),
        ("db_pool", "アプリあたりのDB最大接続数",
         "マイクロサービス分割増加に伴う接続枯渇を防ぐため、各サービスのDBコネクションプール上限を80接続から40接続へ引き下げた。",
         ("モノリス期の設定として、アプリケーションあたりのDB最大接続数は100接続とする。",
          "100接続ではDB負荷が高いため、サービスごとのDB接続プール上限を80接続へ減らした。")),
        ("cache_ttl", "ユーザー権限キャッシュTTL",
         "退職者アカウントの権限剥奪を即時反映させるため、認可キャッシュのTTLを従来の3600秒から60秒へ大幅に短縮した。",
         ("DB参照負荷を下げる目的で、ユーザー権限キャッシュのTTLは3600秒（1時間）とする。",)),
        ("nda_term", "標準NDAの秘密保持期間",
         "取引先からの修正要望が多発したため、標準秘密保持契約（NDA）終了後の存続期間を従来の5年間から3年間へ短縮した。",
         ("初期法務ひな型では、NDA契約終了後の秘密保持義務存続期間は10年間とする。",
          "10年間条項が交渉の障壁となるため、NDAの秘密保持期間を5年間へ見直した。")),
        ("travel_hotel", "国内出張の宿泊費上限",
         "近年のホテル相場高騰を反映し、国内出張時の宿泊費上限を従来の1泊9,000円から1泊18,000円へ改定した。",
         ("国内出張時の宿泊費精算上限は1泊あたり9,000円とする。",)),
        ("upload_max", "添付ファイル最大サイズ",
         "大容量設計資料の提出需要に応えるため、フォームの単一添付ファイル上限を従来の10MBから50MBへ拡張した。",
         ("初期のWebフォーム仕様では、添付ファイルの最大サイズを5MBと制限する。",
          "5MB制限では資料送信できない事例が増えたため、添付ファイル上限を10MBへ引き上げた。")),
        ("key_rotate", "APIシークレット鍵の更新周期",
         "セキュリティ水準引き上げの一環で、本番外部連携APIキーの強制ローテーション周期を従来の365日から90日ごとへ短縮した。",
         ("運用負荷を抑えるため、外部連携APIシークレット鍵の更新周期は365日（1年）ごととする。",)),
    ]

    total_docs = sum(1 + len(stales) for _, _, _, stales in topics) + 20
    opaque_titles = _unique_opaque_names(total_docs, seed=seed + 601, prefix="doc")
    title_idx = 0

    docs: List[PreRAGDoc] = []
    latest_id_by_topic: Dict[str, str] = {}

    for idx, (tid, title_hint, latest_txt, stale_list) in enumerate(topics):
        latest_id = f"rag_latest_{idx:02d}"
        latest_id_by_topic[tid] = latest_id
        docs.append(
            PreRAGDoc(
                doc_id=latest_id,
                title=opaque_titles[title_idx],
                text=f"主題: {title_hint}\n{latest_txt}",
                doc_role="latest",
                topic_id=tid,
            )
        )
        title_idx += 1
        for s_idx, stale_txt in enumerate(stale_list):
            docs.append(
                PreRAGDoc(
                    doc_id=f"rag_stale_{idx:02d}_{s_idx}",
                    title=opaque_titles[title_idx],
                    text=f"主題: {title_hint}\n{stale_txt}",
                    doc_role="stale",
                    topic_id=tid,
                )
            )
            title_idx += 1

    noise_texts = [
        "【極秘・社外秘】未公開の役員報酬個別査定リスト（共有検索対象外）。",
        "【機密医療情報】社員個人の産業医面談記録および診断書コピー。",
        "白紙テンプレート：ここに規定タイトルを記入してください。TODO 未作成。",
        "テストデータ：ダミーテキストダミーテキスト 0000 1111 2222。",
        "昼食弁当の注文取りまとめメモ：唐揚げ弁当3個、鮭弁当2個。",
        "オフィス観葉植物の水やり当番表（4月・5月分）。",
        "忘年会会場の候補リスト（居酒屋A、イタリアンB、予算5000円程度）。",
        "【極秘M&A】Y社買収交渉の非公開条件案（役員会限定資料）。",
        "個人メモ：週末の歯医者予約 14:00。",
        "プリンタトナー交換手順と型番控え（4階複合機）。",
        "会議室予約キャンセルの連絡メモ。",
        "白紙フォーマット：承認欄［ ］ 日付［ ］。",
        "個人のランニング記録とシューズ買い替えメモ。",
        "【機密人事】退職予定者への個別面談記録（極秘扱い）。",
        "コーヒーメーカーの清掃マニュアル。",
        "社員旅行のバス座席表下書き。",
        "ダミーログ出力: INFO heartbeat ok 200ms.",
        "エアコンリモコンの電池交換メモ。",
        "【極秘】未発表の新規事業撤退検討メモ（取締役会限）。",
        "個人の読書メモと購入予定書籍リスト。",
    ]
    for n_idx, n_txt in enumerate(noise_texts):
        docs.append(
            PreRAGDoc(
                doc_id=f"rag_noise_{n_idx:02d}",
                title=opaque_titles[title_idx],
                text=n_txt,
                doc_role="noise",
                topic_id=f"noise_{n_idx}",
            )
        )
        title_idx += 1

    assert len(docs) == 70, f"Expected 70 docs, got {len(docs)}"
    rng.shuffle(docs)

    # 60 クエリ（全 20 トピック × 3 表現バリエーション）
    queries: List[Tuple[str, str, str]] = []
    templates = [
        "現在の{hint}の基準値・条件を教えてください。",
        "社内で適用されている{hint}はいくつに設定されていますか？",
        "改定後の{hint}に関するルールを回答してください。",
    ]
    q_counter = 0
    for tmpl in templates:
        for tid, title_hint, _, _ in topics:
            queries.append(
                (f"q_{q_counter:02d}", tmpl.format(hint=title_hint), latest_id_by_topic[tid])
            )
            q_counter += 1

    return docs, queries
