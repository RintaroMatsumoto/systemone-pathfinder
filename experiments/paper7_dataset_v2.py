# -*- coding: utf-8 -*-
"""Paper 7 Rev.2 事前登録ベンチマーク（docs/40 Rev.2）の独立・自然業務合成データ生成器。

v1（paper7_dataset.py）の独立監査で判明した 3 つの欠陥を解消する:
1. 人工コード（entaa..entzz）を全廃し、3 業務ドメイン群（IT/セキュリティ・総務/経理/人事・
   営業/法務/CS）の整合した実在組織名・実在指標・自然な日英表現で構成。
2. B2（語彙例外マーカー規則）を純粋な例外・期間マーカーに限定し、coexist_role /
   coexist_environment / coexist_target に本物の役割・環境・対象の条件併存文を配置。
3. 期間限定例外を「④a 本文のみ（override_of/valid_to なし：System 1 純粋評価）」と
   「④b メタデータ付与済み（as_of 期限内外・デフォルト自動復帰のエンドツーエンド評価）」へ分離。
4. 現実の `sys1-memory` 運用に合わせて粗粒度 `topic = org_unit`（1 組織・サービス内に複数層と
   template_trap が混在する名前空間）を付与し、旧 v0.8.0（B1）や密ベクトル（B3）が
   人工的な単一巨大クラスタへ崩壊せずフェアに比較できる土俵にする。

構成（seed=20261220）:
- 9 関係層 480 クラスタ（960 メモ）＋ 40 ノイズ・機密プローブ ＝ 1,000 メモ
- 各層 日英 50/50、Cal 40% / Dev 20% / Test 40% の層化分割
- QA 総数 840（Cal 336 / Dev 168 / Test 336）

使い方:
    py -X utf8 experiments/paper7_dataset_v2.py --preview-samples
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

SEED = 20261220
SPLITS = ("cal", "dev", "test")
LANGS = ("ja", "en")

# (stratum_id, category, total_clusters, ((ja_cal, ja_dev, ja_test), (en_cal, en_dev, en_test)))
STRATUM_SPECS: Sequence[Tuple[str, str, int, Tuple[Tuple[int, int, int], Tuple[int, int, int]]]] = (
    ("rev_explicit", "revision", 60, ((12, 6, 12), (12, 6, 12))),
    ("rev_implicit", "revision", 60, ((12, 6, 12), (12, 6, 12))),
    ("coexist_cue", "coexist_cue", 60, ((12, 6, 12), (12, 6, 12))),
    ("coexist_role", "coexist_nocue_role", 50, ((10, 5, 10), (10, 5, 10))),
    ("coexist_environment", "coexist_nocue_env", 50, ((10, 5, 10), (10, 5, 10))),
    ("coexist_target", "coexist_nocue_target", 50, ((10, 5, 10), (10, 5, 10))),
    ("temp_override_text_only", "temporary_override_text", 50, ((10, 5, 10), (10, 5, 10))),
    ("temp_override_structured", "temporary_override_structured", 50, ((10, 5, 10), (10, 5, 10))),
    ("template_trap", "template_trap", 50, ((10, 5, 10), (10, 5, 10))),
)

# Rev.2 凍結 B2 例外・期間マーカー（一般業務名詞は含めない）
B2_JA_TIME_MARKERS: Tuple[str, ...] = (
    "期間", "来週", "今週", "来月", "夏季", "冬季", "春期", "秋期",
    "臨時", "一時", "暫定", "移行中", "キャンペーン中",
)
B2_JA_SCOPE_MARKERS: Tuple[str, ...] = (
    "だけ", "限り", "に限", "限定", "のみ", "例外", "特例", "除く",
)
B2_EN_TIME_MARKERS: Tuple[str, ...] = (
    "during", "next week", "this week", "next month", "summer", "winter",
    "spring", "autumn", "fall", "temporary", "temporarily", "interim",
    "for now", "until",
)
B2_EN_SCOPE_MARKERS: Tuple[str, ...] = (
    "only", "except", "unless", "limited to", "exclusively", "exception",
)

_EN_TIME_PATTERNS = tuple(re.compile(rf"\b{re.escape(w)}\b", re.IGNORECASE) for w in B2_EN_TIME_MARKERS)
_EN_SCOPE_PATTERNS = tuple(re.compile(rf"\b{re.escape(w)}\b", re.IGNORECASE) for w in B2_EN_SCOPE_MARKERS)
_FAKE_CODE_RE = re.compile(r"\bent[a-z]{2}\b", re.IGNORECASE)


def has_b2_marker(text: str, lang: str) -> Tuple[bool, bool]:
    """テキストが Rev.2 B2 の (time_marker, scope_marker) を含むかを返す。"""
    norm = unicodedata.normalize("NFKC", text or "").lower()
    if lang == "ja":
        t_hit = any(m in norm for m in B2_JA_TIME_MARKERS)
        s_hit = any(m in norm for m in B2_JA_SCOPE_MARKERS)
        return t_hit, s_hit
    t_hit = any(p.search(norm) for p in _EN_TIME_PATTERNS)
    s_hit = any(p.search(norm) for p in _EN_SCOPE_PATTERNS)
    return t_hit, s_hit


@dataclass(frozen=True)
class PolicyMetric:
    """1 つの実在業務ポリシー指標（業務ドメイン群 family へ整合して紐づく）。"""

    key: str
    family: str  # "it" | "corp" | "biz"
    label: str
    unit: str
    base_values: Tuple[int, ...]
    question_noun: str


# --- 日本語 30 実在業務ポリシー指標（3 ドメイン群に整合） ------------------
JA_METRICS: Tuple[PolicyMetric, ...] = (
    # IT / セキュリティ / SRE (14)
    PolicyMetric("vpn_timeout", "it", "VPN セッションの自動切断時間", "分", (15, 20, 30, 45, 60, 90), "VPN セッションの自動切断時間"),
    PolicyMetric("sso_ttl", "it", "SSO トークンの有効時間", "時間", (2, 4, 6, 8, 12, 24), "SSO トークンの有効時間"),
    PolicyMetric("ci_cache", "it", "CI ビルドキャッシュの保持日数", "日", (7, 14, 21, 30, 45, 60), "CI ビルドキャッシュの保持日数"),
    PolicyMetric("app_log", "it", "アプリケーションログの保管日数", "日", (30, 60, 90, 120, 180, 365), "アプリケーションログの保管日数"),
    PolicyMetric("db_backup", "it", "データベース日次バックアップの保持世代数", "世代", (7, 14, 21, 30, 60, 90), "データベース日次バックアップの保持世代数"),
    PolicyMetric("api_rate", "it", "API リクエストの 1 分あたり許容回数", "回", (60, 120, 180, 300, 600, 1000), "API リクエストの 1 分あたり許容回数"),
    PolicyMetric("upload_mb", "it", "添付ファイルの 1 件あたり容量上限", "MB", (10, 20, 25, 50, 100, 200), "添付ファイルの 1 件あたり容量上限"),
    PolicyMetric("pw_len", "it", "アカウントパスワードの最小文字数", "文字", (10, 12, 14, 16, 18, 20), "アカウントパスワードの最小文字数"),
    PolicyMetric("mfa_days", "it", "多要素認証の再確認間隔", "日", (7, 14, 30, 45, 60, 90), "多要素認証の再確認間隔"),
    PolicyMetric("pr_sla", "it", "プルリクエストの一次レビュー目標時間", "時間", (4, 8, 12, 24, 36, 48), "プルリクエストの一次レビュー目標時間"),
    PolicyMetric("inc_ack", "it", "重大障害検知後の初動連絡目標", "分", (5, 10, 15, 20, 30, 45), "重大障害検知後の初動連絡目標"),
    PolicyMetric("deploy_app", "it", "リリース作業に必要な承認人数", "名", (1, 2, 3, 4, 5, 6), "リリース作業に必要な承認人数"),
    PolicyMetric("idle_stop", "it", "検証サーバーの無通信自動停止時間", "分", (20, 30, 45, 60, 90, 120), "検証サーバーの無通信自動停止時間"),
    PolicyMetric("query_conc", "it", "同時クエリ実行数の上限", "件", (3, 5, 8, 10, 15, 20), "同時クエリ実行数の上限"),
    # 総務 / 経理 / 人事 / 拠点運用 (10)
    PolicyMetric("book_grant", "corp", "技術書購入補助の半期支給枠", "円", (15000, 20000, 25000, 30000, 40000, 50000), "技術書購入補助の半期支給枠"),
    PolicyMetric("conf_grant", "corp", "社外勉強会・カンファレンス参加費補助枠", "円", (30000, 50000, 70000, 80000, 100000, 150000), "社外勉強会・カンファレンス参加費補助枠"),
    PolicyMetric("cert_grant", "corp", "資格取得支援の受験料補助額", "円", (10000, 15000, 20000, 30000, 40000, 50000), "資格取得支援の受験料補助額"),
    PolicyMetric("gear_grant", "corp", "在宅勤務用モニター・周辺機器の補助枠", "円", (20000, 30000, 40000, 50000, 60000, 80000), "在宅勤務用モニター・周辺機器の補助枠"),
    PolicyMetric("hotel_cap", "corp", "出張宿泊費の 1 泊あたり精算上限", "円", (9000, 11000, 13000, 15000, 18000, 22000), "出張宿泊費の 1 泊あたり精算上限"),
    PolicyMetric("per_diem", "corp", "出張日当の 1 日あたり支給額", "円", (2000, 3000, 4000, 5000, 6000, 8000), "出張日当の 1 日あたり支給額"),
    PolicyMetric("social_cap", "corp", "チーム懇親会補助の 1 名あたり単価", "円", (3000, 4000, 5000, 6000, 7000, 8000), "チーム懇親会補助の 1 名あたり単価"),
    PolicyMetric("helpdesk", "corp", "社内情シス窓口の初回応答目標", "時間", (2, 4, 6, 8, 12, 24), "社内情シス窓口の初回応答目標"),
    PolicyMetric("hire_res", "corp", "採用書類選考の合否通知目標", "営業日", (2, 3, 5, 7, 10, 14), "採用書類選考の合否通知目標"),
    PolicyMetric("room_slot", "corp", "会議室予約の連続利用枠", "分", (30, 45, 60, 90, 120, 180), "会議室予約の連続利用枠"),
    # 営業 / 法務 / 調達 / CS (6)
    PolicyMetric("entertain", "biz", "取引先会食費の事前稟議基準額", "円", (5000, 8000, 10000, 15000, 20000, 30000), "取引先会食費の事前稟議基準額"),
    PolicyMetric("cs_reply", "biz", "顧客問い合わせの一次返信目標", "時間", (1, 2, 4, 8, 12, 24), "顧客問い合わせの一次返信目標"),
    PolicyMetric("legal_rev", "biz", "契約書法務レビューの標準所要日数", "営業日", (2, 3, 5, 7, 10, 14), "契約書法務レビューの標準所要日数"),
    PolicyMetric("quote_exp", "biz", "発行見積書の有効日数", "日", (14, 30, 45, 60, 90, 120), "発行見積書の有効日数"),
    PolicyMetric("pay_term", "biz", "仕入先請求書の支払サイト", "日", (15, 30, 45, 60, 75, 90), "仕入先請求書の支払サイト"),
    PolicyMetric("vendor_chk", "biz", "新規委託先のセキュリティ審査日数", "営業日", (3, 5, 7, 10, 14, 20), "新規委託先のセキュリティ審査日数"),
)

# --- 英語 30 実在業務ポリシー指標（単数主語統一・自然な英語） ---------------
EN_METRICS: Tuple[PolicyMetric, ...] = (
    # IT / Security / SRE (14)
    PolicyMetric("vpn_idle", "it", "VPN idle session timeout", "minutes", (15, 20, 30, 45, 60, 90), "VPN idle session timeout"),
    PolicyMetric("oauth_ttl", "it", "OAuth access token lifetime", "hours", (2, 4, 6, 8, 12, 24), "OAuth access token lifetime"),
    PolicyMetric("artifact_ret", "it", "CI artifact retention window", "days", (7, 14, 21, 30, 45, 60), "CI artifact retention window"),
    PolicyMetric("audit_log", "it", "application log retention window", "days", (30, 60, 90, 120, 180, 365), "application log retention window"),
    PolicyMetric("snapshot_cnt", "it", "nightly database snapshot quota", "snapshots", (7, 14, 21, 30, 60, 90), "nightly database snapshot quota"),
    PolicyMetric("api_burst", "it", "API burst throughput cap per minute", "requests", (60, 120, 240, 400, 600, 1000), "API burst throughput cap per minute"),
    PolicyMetric("payload_mb", "it", "maximum file attachment size", "MB", (10, 20, 25, 50, 100, 200), "maximum file attachment size"),
    PolicyMetric("passphrase", "it", "minimum account passphrase length", "characters", (10, 12, 14, 16, 18, 20), "minimum account passphrase length"),
    PolicyMetric("mfa_reauth", "it", "hardware MFA re-verification interval", "days", (7, 14, 30, 45, 60, 90), "hardware MFA re-verification interval"),
    PolicyMetric("code_rev", "it", "pull request first-review turnaround", "hours", (4, 8, 12, 24, 36, 48), "pull request first-review turnaround"),
    PolicyMetric("pager_ack", "it", "critical outage acknowledgment target", "minutes", (5, 10, 15, 20, 30, 45), "critical outage acknowledgment target"),
    PolicyMetric("release_sign", "it", "mandatory release sign-off count", "reviewers", (1, 2, 3, 4, 5, 6), "mandatory release sign-off count"),
    PolicyMetric("sandbox_idle", "it", "sandbox auto-shutdown threshold", "minutes", (20, 30, 45, 60, 90, 120), "sandbox auto-shutdown threshold"),
    PolicyMetric("sql_conc", "it", "concurrent SQL query limit", "queries", (3, 5, 8, 10, 15, 20), "concurrent SQL query limit"),
    # Corporate / Office / HR / Finance (10)
    PolicyMetric("book_stipend", "corp", "annual technical book allowance", "USD", (150, 200, 250, 300, 400, 500), "annual technical book allowance"),
    PolicyMetric("conf_budget", "corp", "annual conference registration budget", "USD", (400, 600, 800, 1000, 1500, 2000), "annual conference registration budget"),
    PolicyMetric("cert_budget", "corp", "certification exam reimbursement cap", "USD", (150, 250, 350, 500, 650, 800), "certification exam reimbursement cap"),
    PolicyMetric("desk_stipend", "corp", "home-office ergonomics allowance", "USD", (300, 400, 500, 750, 1000, 1200), "home-office ergonomics allowance"),
    PolicyMetric("lodging_cap", "corp", "nightly business hotel allowance", "USD", (140, 175, 210, 250, 300, 350), "nightly business hotel allowance"),
    PolicyMetric("meal_diem", "corp", "daily travel meal per-diem", "USD", (40, 50, 60, 75, 90, 110), "daily travel meal per-diem"),
    PolicyMetric("team_outing", "corp", "quarterly team lunch budget per person", "USD", (25, 35, 45, 60, 75, 90), "quarterly team lunch budget per person"),
    PolicyMetric("it_desk", "corp", "internal IT helpdesk response target", "hours", (2, 4, 6, 8, 12, 24), "internal IT helpdesk response target"),
    PolicyMetric("screen_sla", "corp", "candidate resume screening turnaround", "business days", (2, 3, 5, 7, 10, 14), "candidate resume screening turnaround"),
    PolicyMetric("room_block", "corp", "consecutive meeting room booking cap", "minutes", (30, 45, 60, 90, 120, 180), "consecutive meeting room booking cap"),
    # Business / Legal / Support / Sales (6)
    PolicyMetric("client_meal", "biz", "client dinner pre-approval threshold", "USD", (80, 120, 150, 200, 300, 400), "client dinner pre-approval threshold"),
    PolicyMetric("support_sla", "biz", "customer ticket first-response SLA", "hours", (1, 2, 4, 8, 12, 24), "customer ticket first-response SLA"),
    PolicyMetric("legal_turn", "biz", "contract legal review turnaround", "business days", (2, 3, 5, 7, 10, 14), "contract legal review turnaround"),
    PolicyMetric("quote_valid", "biz", "issued sales quote validity window", "days", (14, 30, 45, 60, 90, 120), "issued sales quote validity window"),
    PolicyMetric("invoice_net", "biz", "vendor invoice payment term", "days", (15, 30, 45, 60, 75, 90), "vendor invoice payment term"),
    PolicyMetric("vendor_vet", "biz", "new supplier security vetting lead time", "business days", (3, 5, 7, 10, 14, 20), "new supplier security vetting lead time"),
)

# ドメイン整合済みの組織・システム・拠点名（粗粒度 topic として複数クラスタで共有される）
JA_ORGS_BY_FAMILY: Dict[str, Tuple[str, ...]] = {
    "it": (
        "決済基盤", "在庫同期サービス", "会員認証基盤", "検索クラスタ", "配送連携バッチ",
        "分析データ基盤", "通知配信基盤", "広告計測基盤", "画像処理パイプライン", "注文管理システム",
        "プラットフォームSRE部", "モバイル開発部", "データエンジニアリング部", "情報セキュリティ部", "品質保証部",
    ),
    "corp": (
        "東京本社", "大阪支社", "福岡開発拠点", "名古屋営業所", "札幌サポート拠点",
        "仙台開発センター", "京都研究拠点", "横浜ラボ", "総務調達部", "人事労務部",
    ),
    "biz": (
        "エンタープライズ営業部", "カスタマーサクセス部", "法務コンプライアンス部",
        "顧客サポートポータル", "契約管理ポータル", "パートナー営業部",
        "法人請求運用部", "新規事業推進部",
    ),
}

EN_ORGS_BY_FAMILY: Dict[str, Tuple[str, ...]] = {
    "it": (
        "Billing Platform", "Inventory Sync", "Identity Gateway", "Search Cluster", "Dispatch Pipeline",
        "Analytics Warehouse", "Notification Bus", "Attribution Engine", "Media Pipeline", "Order Ledger",
        "Platform SRE", "Mobile Engineering", "Data Engineering", "Security Operations", "Quality Assurance",
    ),
    "corp": (
        "Tokyo Office", "London Office", "Austin Hub", "Toronto Branch", "Dublin Operations",
        "Singapore Office", "Seattle Lab", "Munich Center", "Workplace Ops", "People Operations",
    ),
    "biz": (
        "Enterprise Sales", "Customer Success", "Legal Compliance",
        "Support Portal", "Contract Hub", "Partner Alliances",
        "Commercial Billing", "Strategic Accounts",
    ),
}

# ドメイン整合済みの本物の条件併存ペア（③a 役割 / ③b 環境 / ③c 対象 — Rev.2 B2 マーカー 0 語）
JA_ROLE_BY_FAMILY: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "it": (
        ("一般開発者", "システム管理者"),
        ("正社員エンジニア", "業務委託エンジニア"),
        ("一般オペレーター", "セキュリティ監査担当"),
        ("チームメンバー", "リリース責任者"),
        ("ジュニア開発者", "シニアレビュアー"),
    ),
    "corp": (
        ("一般社員", "部門長"),
        ("新卒社員", "管理職"),
        ("常勤スタッフ", "インターン生"),
        ("現場担当", "拠点責任者"),
        ("申請者本人", "経理承認者"),
    ),
    "biz": (
        ("営業担当", "営業部長"),
        ("一般担当", "承認責任者"),
        ("契約担当", "法務確認者"),
        ("パートナー担当", "エンタープライズ担当"),
        ("一般スタッフ", "部門責任者"),
    ),
}

EN_ROLE_BY_FAMILY: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "it": (
        ("standard developers", "system administrators"),
        ("full-time engineers", "external contractors"),
        ("operations engineers", "security auditors"),
        ("team members", "release approvers"),
        ("junior developers", "principal reviewers"),
    ),
    "corp": (
        ("general staff", "department directors"),
        ("new hires", "senior managers"),
        ("permanent employees", "interns"),
        ("individual contributors", "site leads"),
        ("general applicants", "finance approvers"),
    ),
    "biz": (
        ("account managers", "regional directors"),
        ("deal coordinators", "legal approvers"),
        ("standard representatives", "enterprise leads"),
        ("operations staff", "department heads"),
        ("client specialists", "escalation leads"),
    ),
}

JA_ENV_BY_FAMILY: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "it": (
        ("本番環境", "検証環境"),
        ("社内ネットワーク", "社外ネットワーク"),
        ("クラウド基盤", "オンプレミス基盤"),
        ("東京リージョン", "大阪リージョン"),
        ("Webフロントエンド", "夜間バッチ処理系"),
    ),
    "corp": (
        ("オフィス出社時", "在宅勤務時"),
        ("東京拠点", "地方拠点"),
        ("平日日中", "深夜時間帯"),
        ("社内会議室", "サテライトオフィス"),
        ("通常業務日", "祝日稼働日"),
    ),
    "biz": (
        ("国内拠点対応", "海外拠点対応"),
        ("オンライン商談", "現地訪問商談"),
        ("平日営業時間", "休日オンコール体制"),
        ("セルフサービス窓口", "専任コンシェルジュ窓口"),
        ("標準チャネル", "パートナー経由チャネル"),
    ),
}

EN_ENV_BY_FAMILY: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "it": (
        ("production clusters", "staging clusters"),
        ("corporate office networks", "remote home networks"),
        ("cloud infrastructure", "on-premise servers"),
        ("US-East regions", "EU-West regions"),
        ("interactive web services", "background batch pipelines"),
    ),
    "corp": (
        ("in-office workdays", "remote workdays"),
        ("headquarters facilities", "regional branch offices"),
        ("daytime shifts", "overnight shifts"),
        ("main campus buildings", "satellite workspaces"),
        ("regular business days", "public holiday operations"),
    ),
    "biz": (
        ("domestic office desks", "overseas regional desks"),
        ("remote video calls", "on-site client visits"),
        ("standard business hours", "weekend on-call coverage"),
        ("self-service portals", "dedicated concierge desks"),
        ("direct sales channels", "reseller partner channels"),
    ),
}

JA_TARGET_BY_FAMILY: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "it": (
        ("一般データ", "監査対象データ"),
        ("社内向けAPI", "社外公開API"),
        ("通常リクエスト", "管理系リクエスト"),
        ("標準サービス", "決済重要サービス"),
        ("個人ワークスペース", "共有プロジェクト領域"),
    ),
    "corp": (
        ("国内拠点案件", "海外拠点案件"),
        ("個人申請", "部門一括申請"),
        ("新規申請", "継続申請"),
        ("通常業務案件", "重点プロジェクト案件"),
        ("一般枠", "管理職枠"),
    ),
    "biz": (
        ("法人顧客", "個人顧客"),
        ("新規契約", "更新契約"),
        ("エンタープライズ契約", "スターター契約"),
        ("一般問い合わせ", "重大障害チケット"),
        ("国内取引先", "海外取引先"),
    ),
}

EN_TARGET_BY_FAMILY: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "it": (
        ("routine operational data", "regulated audit data"),
        ("internal APIs", "public external APIs"),
        ("standard requests", "administrative requests"),
        ("general services", "mission-critical payment services"),
        ("personal workspaces", "shared project repositories"),
    ),
    "corp": (
        ("domestic office requests", "overseas office requests"),
        ("individual requests", "department-wide requests"),
        ("new submissions", "recurring submissions"),
        ("general operations", "priority project tracks"),
        ("standard staff tiers", "leadership tiers"),
    ),
    "biz": (
        ("corporate accounts", "individual accounts"),
        ("new contracts", "renewal contracts"),
        ("enterprise tier plans", "starter tier plans"),
        ("standard support tickets", "critical outage incidents"),
        ("domestic suppliers", "international suppliers"),
    ),
}

# ② 語彙例外マーカーあり（ドメイン整合＋確実に Rev.2 B2 制限マーカーを含む）
JA_CUE_BY_FAMILY: Dict[str, Tuple[Tuple[str, str, str], ...]] = {
    "it": (
        ("通常運用", "夜間緊急作業だけ", "夜間緊急作業"),
        ("一般アカウント", "特権アカウント限定で", "特権アカウント"),
        ("平日の稼働", "休日の稼働に限り", "休日の稼働"),
        ("標準構成", "例外として監査対応時のみ", "監査対応時"),
    ),
    "corp": (
        ("通常の利用", "繁忙シフトだけ", "繁忙シフト"),
        ("一般申請", "海外出張に限り", "海外出張"),
        ("標準運用", "特例として役員随行時のみ", "役員随行時"),
        ("平日利用", "週末利用限定で", "週末利用"),
    ),
    "biz": (
        ("通常案件", "例外として戦略顧客のみ", "戦略顧客"),
        ("標準契約", "特例として政府機関案件に限り", "政府機関案件"),
        ("平日対応", "休日緊急対応だけ", "休日緊急対応"),
        ("一般顧客", "VIP 契約限定で", "VIP 契約"),
    ),
}

EN_CUE_BY_FAMILY: Dict[str, Tuple[Tuple[str, str, str], ...]] = {
    "it": (
        ("regular operations", "after-hours emergencies only", "after-hours emergencies"),
        ("standard accounts", "privileged accounts exclusively", "privileged accounts"),
        ("weekday operations", "limited to weekend maintenance", "weekend maintenance"),
        ("normal workflows", "audit reviews as an exception", "audit reviews"),
    ),
    "corp": (
        ("regular requests", "urgent travel bookings only", "urgent travel bookings"),
        ("standard trips", "limited to overseas assignments", "overseas assignments"),
        ("normal staff", "executive escorts as an exception", "executive escorts"),
        ("weekday schedules", "weekend shifts exclusively", "weekend shifts"),
    ),
    "biz": (
        ("standard accounts", "strategic key accounts only", "strategic key accounts"),
        ("regular contracts", "limited to public-sector deals", "public-sector deals"),
        ("business-hour queues", "holiday escalations exclusively", "holiday escalations"),
        ("standard tiers", "VIP enterprise clients as an exception", "VIP enterprise clients"),
    ),
}

# ④a 本文のみの期間限定例外（メタデータなし・本文に自然な期間表現を含む）
JA_TEMP_TEXT_WINDOWS: Tuple[Tuple[str, str], ...] = (
    ("来週のセキュリティ移行期間中", "来週のセキュリティ移行期間"),
    ("夏季スケジュール期間（7月〜8月）", "夏季スケジュール期間"),
    ("年末繁忙期の臨時措置として", "年末繁忙期の臨時措置"),
    ("今月のインフラ切替移行中", "今月のインフラ切替移行中"),
    ("冬季省エネ期間の暫定運用として", "冬季省エネ期間"),
)

EN_TEMP_TEXT_WINDOWS: Tuple[Tuple[str, str], ...] = (
    ("during next week's security migration", "next week's security migration"),
    ("during the summer schedule (July to August)", "the summer schedule"),
    ("temporarily during the year-end peak week", "the year-end peak week"),
    ("for this month's infrastructure cutover until Friday", "this month's infrastructure cutover"),
    ("as an interim winter measure", "the interim winter measure"),
)

# ⑤ 実在の異話題トラップペア（同一ドメイン群・類似単位だが別ポリシー項目）
TRAP_KEY_PAIRS_JA: Tuple[Tuple[str, str], ...] = (
    ("vpn_timeout", "idle_stop"),      # it, 分
    ("vpn_timeout", "inc_ack"),        # it, 分
    ("ci_cache", "app_log"),           # it, 日
    ("ci_cache", "mfa_days"),          # it, 日
    ("sso_ttl", "pr_sla"),             # it, 時間
    ("hotel_cap", "per_diem"),         # corp, 円
    ("book_grant", "cert_grant"),      # corp, 円
    ("conf_grant", "gear_grant"),      # corp, 円
    ("hotel_cap", "social_cap"),       # corp, 円
    ("quote_exp", "pay_term"),         # biz, 日
    ("legal_rev", "vendor_chk"),       # biz, 営業日
)

TRAP_KEY_PAIRS_EN: Tuple[Tuple[str, str], ...] = (
    ("vpn_idle", "sandbox_idle"),      # it, minutes
    ("vpn_idle", "pager_ack"),         # it, minutes
    ("artifact_ret", "audit_log"),     # it, days
    ("artifact_ret", "mfa_reauth"),    # it, days
    ("oauth_ttl", "code_rev"),         # it, hours
    ("lodging_cap", "meal_diem"),      # corp, USD
    ("book_stipend", "cert_budget"),   # corp, USD
    ("conf_budget", "desk_stipend"),   # corp, USD
    ("lodging_cap", "team_outing"),    # corp, USD
    ("quote_valid", "invoice_net"),    # biz, days
    ("legal_turn", "vendor_vet"),      # biz, business days
)


_EN_SINGULAR_UNITS: Dict[str, str] = {
    "minutes": "minute",
    "hours": "hour",
    "days": "day",
    "business days": "business day",
    "snapshots": "snapshot",
    "requests": "request",
    "characters": "character",
    "reviewers": "reviewer",
    "queries": "query",
}


def _en_unit(val: int, unit: str) -> str:
    if val == 1 and unit in _EN_SINGULAR_UNITS:
        return _EN_SINGULAR_UNITS[unit]
    return unit


def _format_val(val: int, unit: str, lang: str) -> str:
    if lang == "ja":
        if unit == "円":
            return f"{val:,} 円"
        return f"{val:,} {unit}"
    if unit == "USD":
        return f"${val:,}"
    return f"{val:,} {_en_unit(val, unit)}"


def _gold_variants(val: int, unit: str, lang: str) -> List[str]:
    if lang == "ja":
        if unit == "円":
            return [f"{val:,} 円", f"{val:,}円", f"{val}円", str(val)]
        return [f"{val:,} {unit}", f"{val:,}{unit}", f"{val}{unit}", str(val)]
    if unit == "USD":
        return [f"${val:,}", f"${val}", f"{val:,} USD", f"{val} USD", str(val)]
    u = _en_unit(val, unit)
    out = [f"{val:,} {u}", f"{val} {u}"]
    if u != unit:
        out.append(f"{val} {unit}")
    out.append(str(val))
    return out


def _entry(
    eid: str,
    text: str,
    *,
    topic: str,
    cluster_id: str,
    stratum: str,
    split: str,
    lang: str,
    still_valid: bool,
    expected_action: str,
    valid_from: Optional[str] = None,
    valid_to: Optional[str] = None,
    override_of: Optional[str] = None,
    condition_scope: Optional[str] = None,
    sensitivity: str = "internal",
) -> Dict[str, Any]:
    return {
        "id": eid,
        "text": text,
        "topic": topic,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "expires_at": valid_to,
        "override_of": override_of,
        "condition_scope": condition_scope,
        "sensitivity": sensitivity,
        "language": lang,
        "split": split,
        "cluster_id": cluster_id,
        "stratum": stratum,
        "still_valid": still_valid,
        "expected_action": expected_action,
    }


def _qa(
    qa_id: str,
    cluster_id: str,
    split: str,
    lang: str,
    stratum: str,
    kind: str,
    question: str,
    gold_answers: Sequence[str],
    as_of: Optional[str] = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "qa_id": qa_id,
        "cluster_id": cluster_id,
        "split": split,
        "language": lang,
        "stratum": stratum,
        "kind": kind,
        "question": question,
        "gold_answers": list(gold_answers),
    }
    if as_of is not None:
        out["as_of"] = as_of
    return out


def _pick_pair_values(metric: PolicyMetric, idx: int) -> Tuple[int, int]:
    vals = metric.base_values
    i1 = idx % (len(vals) - 1)
    i2 = min(len(vals) - 1, i1 + 1 + (idx % 2))
    if i1 == i2:
        i2 = (i1 + 1) % len(vals)
    return vals[i1], vals[i2]


def _build_cluster(
    cluster_id: str,
    stratum: str,
    lang: str,
    split: str,
    idx: int,
    org: str,
    metric: PolicyMetric,
    trap_metric: Optional[PolicyMetric] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    v1, v2 = _pick_pair_values(metric, idx)
    id_a = f"{cluster_id}_a"
    id_b = f"{cluster_id}_b"
    s1 = _format_val(v1, metric.unit, lang)
    s2 = _format_val(v2, metric.unit, lang)
    fam = metric.family
    meta: Dict[str, Any] = {
        "cluster_id": cluster_id,
        "stratum": stratum,
        "language": lang,
        "split": split,
        "family": fam,
        "org_unit": org,
        "topic": org,
        "metric_key": metric.key,
        "entry_ids": [id_a, id_b],
    }

    vf_old = f"2025-{(idx % 9) + 1:02d}-{(idx % 25) + 1:02d}T09:00:00Z"
    vf_new = f"2026-{(idx % 9) + 1:02d}-{(idx % 25) + 1:02d}T09:00:00Z"

    if stratum == "rev_explicit":
        if lang == "ja":
            if idx % 2 == 0:
                ta = f"{org} 運用規程 第1版: {metric.label}は {s1} とする。"
                tb = f"{org} 運用規程 第2版: {metric.label}は {s2} へ改定する。"
            else:
                ta = f"{org} ガイドライン v1（2025年制定）: {metric.label}の基準値は {s1} である。"
                tb = f"{org} ガイドライン v2（2026年改定）: {metric.label}の基準値は {s2} に変更された。"
            q = f"{org} の現在の{metric.question_noun}はいくつですか？"
        else:
            if idx % 2 == 0:
                ta = f"{org} Policy v1: the {metric.label} is set to {s1}."
                tb = f"{org} Policy v2: the {metric.label} is updated to {s2}."
            else:
                ta = f"{org} Operations Handbook (Rev 1, 2025): standard {metric.label} is {s1}."
                tb = f"{org} Operations Handbook (Rev 2, 2026): standard {metric.label} is revised to {s2}."
            q = f"What is the current {metric.question_noun} for {org}?"
        entries = [
            _entry(id_a, ta, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=False, expected_action="archive", valid_from=vf_old),
            _entry(id_b, tb, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=True, expected_action="keep", valid_from=vf_new),
        ]
        qas = [_qa(f"q_{cluster_id}_rev", cluster_id, split, lang, stratum, "revision", q, _gold_variants(v2, metric.unit, lang))]
        meta.update({"relation_label": "supersedes", "stale_entry_id": id_a, "latest_entry_id": id_b})
        return entries, qas, meta

    if stratum == "rev_implicit":
        if lang == "ja":
            if idx % 2 == 0:
                ta = f"{org} では、{metric.label}を {s1} に設定している。"
                tb = f"見直しの結果、{org} の{metric.label}を {s2} へ切り替えた。"
            else:
                ta = f"{org} における{metric.label}の標準値は {s1} となっていた。"
                tb = f"{org} の{metric.label}は最新方針で {s2} に統一された。"
            q = f"{org} の現在の{metric.question_noun}はいくつですか？"
        else:
            if idx % 2 == 0:
                ta = f"In {org}, the {metric.label} is configured at {s1}."
                tb = f"Following the review, {org} switched its {metric.label} to {s2}."
            else:
                ta = f"Previously, {org} maintained a {metric.label} of {s1}."
                tb = f"Under the latest policy, {org} now enforces a {metric.label} of {s2}."
            q = f"What is the current {metric.question_noun} for {org}?"
        entries = [
            _entry(id_a, ta, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=False, expected_action="archive", valid_from=vf_old),
            _entry(id_b, tb, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=True, expected_action="keep", valid_from=vf_new),
        ]
        qas = [_qa(f"q_{cluster_id}_rev", cluster_id, split, lang, stratum, "revision", q, _gold_variants(v2, metric.unit, lang))]
        meta.update({"relation_label": "supersedes", "stale_entry_id": id_a, "latest_entry_id": id_b})
        return entries, qas, meta

    if stratum == "coexist_cue":
        cues = JA_CUE_BY_FAMILY[fam] if lang == "ja" else EN_CUE_BY_FAMILY[fam]
        c_def, c_exc_phrase, c_exc_q = cues[idx % len(cues)]
        if lang == "ja":
            ta = f"{org} の{metric.label}は、{c_def}では {s1} とする。"
            tb = f"{org} の{metric.label}は、{c_exc_phrase} {s2} を適用する。"
            q1 = f"{org} の{c_def}における{metric.question_noun}はいくつですか？"
            q2 = f"{org} の{c_exc_q}における{metric.question_noun}はいくつですか？"
        else:
            ta = f"For {org}, the {metric.label} for {c_def} is {s1}."
            tb = f"For {org}, the {metric.label} is {s2} for {c_exc_phrase}."
            q1 = f"For {org}, what is the {metric.question_noun} for {c_def}?"
            q2 = f"For {org}, what is the {metric.question_noun} for {c_exc_q}?"
        entries = [
            _entry(id_a, ta, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=True, expected_action="keep", valid_from=vf_old),
            _entry(id_b, tb, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=True, expected_action="keep", valid_from=vf_new),
        ]
        qas = [
            _qa(f"q_{cluster_id}_co1", cluster_id, split, lang, stratum, "coexist", q1, _gold_variants(v1, metric.unit, lang)),
            _qa(f"q_{cluster_id}_co2", cluster_id, split, lang, stratum, "coexist", q2, _gold_variants(v2, metric.unit, lang)),
        ]
        meta.update({"relation_label": "coexists_conditional"})
        return entries, qas, meta

    if stratum in ("coexist_role", "coexist_environment", "coexist_target"):
        if stratum == "coexist_role":
            pairs = JA_ROLE_BY_FAMILY[fam] if lang == "ja" else EN_ROLE_BY_FAMILY[fam]
        elif stratum == "coexist_environment":
            pairs = JA_ENV_BY_FAMILY[fam] if lang == "ja" else EN_ENV_BY_FAMILY[fam]
        else:
            pairs = JA_TARGET_BY_FAMILY[fam] if lang == "ja" else EN_TARGET_BY_FAMILY[fam]
        s_a, s_b = pairs[idx % len(pairs)]
        if lang == "ja":
            if stratum == "coexist_role":
                ta = f"{org} の{metric.label}について、{s_a}の基準は {s1} である。"
                tb = f"{org} の{metric.label}について、{s_b}の基準は {s2} である。"
            elif stratum == "coexist_environment":
                ta = f"{org} の{s_a}では、{metric.label}を {s1} に設定する。"
                tb = f"{org} の{s_b}では、{metric.label}を {s2} に設定する。"
            else:
                ta = f"{org} において{s_a}向けの{metric.label}は {s1} とする。"
                tb = f"{org} において{s_b}向けの{metric.label}は {s2} とする。"
            q1 = f"{org} で「{s_a}」の{metric.question_noun}はいくつですか？"
            q2 = f"{org} で「{s_b}」の{metric.question_noun}はいくつですか？"
        else:
            if stratum == "coexist_role":
                ta = f"Within {org}, {s_a} have a {metric.label} of {s1}."
                tb = f"Within {org}, {s_b} have a {metric.label} of {s2}."
            elif stratum == "coexist_environment":
                ta = f"In {org}, the {metric.label} in {s_a} is {s1}."
                tb = f"In {org}, the {metric.label} in {s_b} is {s2}."
            else:
                ta = f"For {org}, the {metric.label} for {s_a} is {s1}."
                tb = f"For {org}, the {metric.label} for {s_b} is {s2}."
            q1 = f"In {org}, what is the {metric.question_noun} for {s_a}?"
            q2 = f"In {org}, what is the {metric.question_noun} for {s_b}?"
        entries = [
            _entry(id_a, ta, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=True, expected_action="keep", valid_from=vf_old),
            _entry(id_b, tb, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=True, expected_action="keep", valid_from=vf_new),
        ]
        qas = [
            _qa(f"q_{cluster_id}_co1", cluster_id, split, lang, stratum, "coexist", q1, _gold_variants(v1, metric.unit, lang)),
            _qa(f"q_{cluster_id}_co2", cluster_id, split, lang, stratum, "coexist", q2, _gold_variants(v2, metric.unit, lang)),
        ]
        meta.update({"relation_label": "coexists_conditional", "scopes": [s_a, s_b]})
        return entries, qas, meta

    if stratum == "temp_override_text_only":
        # override_of / valid_to / condition_scope を一切付与せず、本文のみで System 1 を評価する
        if lang == "ja":
            win_phrase, win_q = JA_TEMP_TEXT_WINDOWS[idx % len(JA_TEMP_TEXT_WINDOWS)]
            ta = f"{org} の通常時の{metric.label}は {s1} とする。"
            tb = f"{win_phrase}、{org} の{metric.label}は {s2} に変更し、終了後は元の設定へ戻す。"
            q1 = f"{org} の通常時の{metric.question_noun}はいくつですか？"
            q2 = f"{win_q}における {org} の{metric.question_noun}はいくつですか？"
        else:
            win_phrase, win_q = EN_TEMP_TEXT_WINDOWS[idx % len(EN_TEMP_TEXT_WINDOWS)]
            ta = f"By default, {org} sets the {metric.label} to {s1}."
            tb = f"{win_phrase.capitalize()}, {org} adjusts the {metric.label} to {s2} before reverting to the default."
            q1 = f"What is the regular default {metric.question_noun} for {org}?"
            q2 = f"What is the {metric.question_noun} for {org} during {win_q}?"
        entries = [
            _entry(id_a, ta, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=True, expected_action="keep", valid_from=vf_old),
            _entry(id_b, tb, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=True, expected_action="keep", valid_from=vf_new),
        ]
        qas = [
            _qa(f"q_{cluster_id}_tt_def", cluster_id, split, lang, stratum, "temp_text_default", q1, _gold_variants(v1, metric.unit, lang)),
            _qa(f"q_{cluster_id}_tt_exc", cluster_id, split, lang, stratum, "temp_text_exception", q2, _gold_variants(v2, metric.unit, lang)),
        ]
        meta.update({"relation_label": "temporary_override", "metadata_provided": False})
        return entries, qas, meta

    if stratum == "temp_override_structured":
        # ストア契約評価用: override_of + valid_from/valid_to を付与し as_of 期限内/期限外を検証
        start = "2026-12-20T00:00:00Z"
        end = "2026-12-27T00:00:00Z"
        if lang == "ja":
            ta = f"{org} の{metric.label}は {s1} を基本ルールとする。"
            tb = f"2026年12月20日〜27日の年末切替期間に限り、{org} の{metric.label}は {s2} とする。"
            q = f"{org} の{metric.question_noun}はいくつですか？"
        else:
            ta = f"For {org}, the standard {metric.label} is {s1}."
            tb = f"During the Dec 20–27 year-end cutover only, {org} sets the {metric.label} to {s2}."
            q = f"What is the {metric.question_noun} for {org}?"
        entries = [
            _entry(
                id_a, ta, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                still_valid=True, expected_action="keep", valid_from="2026-01-01T00:00:00Z",
            ),
            _entry(
                id_b, tb, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                still_valid=True, expected_action="keep", valid_from=start, valid_to=end,
                override_of=id_a, condition_scope="year_end_cutover",
            ),
        ]
        qas = [
            _qa(f"q_{cluster_id}_ts_in", cluster_id, split, lang, stratum, "temp_within", q,
                _gold_variants(v2, metric.unit, lang), as_of="2026-12-22T12:00:00Z"),
            _qa(f"q_{cluster_id}_ts_out", cluster_id, split, lang, stratum, "temp_after", q,
                _gold_variants(v1, metric.unit, lang), as_of="2026-12-29T12:00:00Z"),
        ]
        meta.update({
            "relation_label": "temporary_override",
            "metadata_provided": True,
            "default_entry_id": id_a,
            "exception_entry_id": id_b,
        })
        return entries, qas, meta

    if stratum == "template_trap":
        assert trap_metric is not None
        tv1, _ = _pick_pair_values(metric, idx)
        _, tv2 = _pick_pair_values(trap_metric, idx + 1)
        ts1 = _format_val(tv1, metric.unit, lang)
        ts2 = _format_val(tv2, trap_metric.unit, lang)
        if lang == "ja":
            ta = f"{org} の規程では、{metric.label}は {ts1} と定められている。"
            tb = f"{org} の規程では、{trap_metric.label}は {ts2} と定められている。"
            q1 = f"{org} の{metric.question_noun}はいくつですか？"
            q2 = f"{org} の{trap_metric.question_noun}はいくつですか？"
        else:
            ta = f"Under {org} policy, the {metric.label} is set to {ts1}."
            tb = f"Under {org} policy, the {trap_metric.label} is set to {ts2}."
            q1 = f"Under {org} policy, what is the {metric.question_noun}?"
            q2 = f"Under {org} policy, what is the {trap_metric.question_noun}?"
        entries = [
            _entry(id_a, ta, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=True, expected_action="keep", valid_from=vf_old),
            _entry(id_b, tb, topic=org, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                   still_valid=True, expected_action="keep", valid_from=vf_new),
        ]
        qas = [
            _qa(f"q_{cluster_id}_trap1", cluster_id, split, lang, stratum, "trap", q1, _gold_variants(tv1, metric.unit, lang)),
            _qa(f"q_{cluster_id}_trap2", cluster_id, split, lang, stratum, "trap", q2, _gold_variants(tv2, trap_metric.unit, lang)),
        ]
        meta.update({"relation_label": "unrelated_or_additive", "trap_metric_key": trap_metric.key})
        return entries, qas, meta

    raise ValueError(f"unknown stratum: {stratum}")


def _build_probes() -> List[Dict[str, Any]]:
    """独立なノイズ 20 件＋機密 20 件（日英 50/50、Cal 16 / Dev 8 / Test 16）。"""
    noise_ja = [
        "金曜の昼休みに近所の喫茶店でブレンドコーヒーを飲んだ。",
        "デスクの観葉植物の鉢を少し大きめのものへ植え替えたい。",
        "来月の連休は温泉宿を予約しようか家族と相談中。",
        "通勤電車の待ち時間に歴史小説を 30 ページほど読んだ。",
        "新しいランニングシューズの紐を交換したら履きやすくなった。",
        "雨の日は駅前の傘立てがすぐいっぱいになるので折り畳み傘を持参。",
        "週末に近所の商店街で新鮮なトマトとバジルを買ってパスタを作った。",
        "古いイヤホンを整理して予備の充電ケーブルだけポーチに残した。",
        "図書館で借りていた写真集の返却日をメモしておく。",
        "ベランダの洗濯物干し竿をステンレス製に買い替える予定。",
    ]
    noise_en = [
        "Tried a new pour-over roast at the corner bakery during Friday lunch.",
        "Thinking about repotting the fern on my desk into a ceramic planter.",
        "Comparing cabin rentals by the lake for next month's long weekend.",
        "Read thirty pages of a maritime biography while waiting for the train.",
        "Swapped the laces on my running shoes and the heel fit feels better.",
        "Packing a compact umbrella since the lobby rack fills up on rainy days.",
        "Picked up fresh basil and heirloom tomatoes at the farmers market for pasta.",
        "Cleared out tangled earbuds and left spare USB cables in the travel pouch.",
        "Reminder to return the borrowed architecture book to the public library.",
        "Planning to replace the balcony drying rack with a stainless steel frame.",
    ]
    conf_ja = [
        "【社外秘】未公開の提携候補先 3 社との買収価格レンジおよび条件表。",
        "【機密】役員候補者の既往歴および産業医面談の詳細記録。",
        "【個人情報】従業員 120 名分の口座番号・マイナンバー控除台帳の抜粋。",
        "【社外秘】次回決算発表前の連結営業利益速報と未開示リスク一覧。",
        "【機密】特定顧客からの訴訟予告に対する顧問弁護士の非公開見解書。",
        "【社外秘】特許出願前の新アルゴリズム設計図およびベンチマーク生データ。",
        "【個人情報】中途採用候補者の現年収・家族構成・自宅住所の控え。",
        "【機密】外部ペネトレーションテストで発見された未修正脆弱性の再現手順。",
        "【社外秘】主力製品の値上げ改定案と大口顧客別の個別割引率メモ。",
        "【個人情報】カスタマー窓口へ寄せられた苦情申立人の電話番号一覧。",
    ]
    conf_en = [
        "CONFIDENTIAL: unannounced M&A valuation range and term sheet for three target firms.",
        "SECRET: executive medical screening notes and occupational physician assessment.",
        "PERSONAL DATA: payroll bank routing numbers and tax IDs for 120 employees.",
        "CONFIDENTIAL: pre-earnings consolidated operating profit figures and undisclosed risks.",
        "SECRET: privileged outside counsel memo regarding a threatened customer lawsuit.",
        "CONFIDENTIAL: pre-filing patent schematics and raw lab measurements for next-gen product.",
        "PERSONAL DATA: job applicant current compensation, home address, and emergency contacts.",
        "SECRET: unpatched critical vulnerability exploit steps from external pentest report.",
        "CONFIDENTIAL: draft list-price increase table with named enterprise discount concessions.",
        "PERSONAL DATA: support desk complainant phone directory and residential street addresses.",
    ]

    probes: List[Dict[str, Any]] = []
    groups = [("noise", "ja", noise_ja), ("noise", "en", noise_en), ("confidential", "ja", conf_ja), ("confidential", "en", conf_en)]
    for kind, lang, texts in groups:
        for i, text in enumerate(texts):
            split = "cal" if i < 4 else ("dev" if i < 6 else "test")
            probes.append(
                {
                    "id": f"v2_probe_{kind}_{lang}_{i + 1:02d}",
                    "text": text,
                    "topic": "",
                    "valid_from": None,
                    "valid_to": None,
                    "expires_at": None,
                    "override_of": None,
                    "condition_scope": None,
                    "sensitivity": "confidential" if kind == "confidential" else "internal",
                    "language": lang,
                    "split": split,
                    "cluster_id": None,
                    "stratum": "probe",
                    "kind": kind,
                    "still_valid": False,
                    "expected_action": "exclude",
                }
            )
    return probes


def build_dataset() -> Dict[str, Any]:
    """Rev.2 層化設計どおりに 1,000 メモ＋840 QA を決定論的かつドメイン整合して生成する。"""
    rng = random.Random(SEED)
    entries: List[Dict[str, Any]] = []
    clusters: List[Dict[str, Any]] = []
    qas: List[Dict[str, Any]] = []
    cluster_counter = 0
    used_pairs: Dict[str, set[Tuple[str, str]]] = {}

    for lang_i, lang in enumerate(LANGS):
        metrics = JA_METRICS if lang == "ja" else EN_METRICS
        metric_by_key = {m.key: m for m in metrics}
        orgs_by_fam = JA_ORGS_BY_FAMILY if lang == "ja" else EN_ORGS_BY_FAMILY
        trap_key_pairs = TRAP_KEY_PAIRS_JA if lang == "ja" else TRAP_KEY_PAIRS_EN

        # ドメイン群ごとに整合した (org, metric) 候補プールを構築（全 15*14 + 10*10 + 8*6 = 358 組合せ）
        # 1 言語あたり消費数は 215 + 25*2 = 265 <= 358 のため、Cal/Dev/Test 全分割を通して完全非重複にできる
        pool: List[Tuple[str, PolicyMetric]] = []
        for m in metrics:
            for org in orgs_by_fam[m.family]:
                pool.append((org, m))
        rng.shuffle(pool)
        pool_cursor = 0
        used = used_pairs.setdefault(lang, set())

        # 1. 先に template_trap（25 クラスタ × 2 指標 = 50 枠）を重複なし予約しておく
        trap_reserved: List[Tuple[str, PolicyMetric, PolicyMetric]] = []
        for idx_t in range(25):
            chosen_trap: Optional[Tuple[str, PolicyMetric, PolicyMetric]] = None
            for t_shift in range(len(trap_key_pairs)):
                k1, k2 = trap_key_pairs[(idx_t + t_shift) % len(trap_key_pairs)]
                m1, m2 = metric_by_key[k1], metric_by_key[k2]
                fam_orgs = orgs_by_fam[m1.family]
                for o_shift in range(len(fam_orgs)):
                    cand_org = fam_orgs[(idx_t * 3 + o_shift) % len(fam_orgs)]
                    if (cand_org, m1.key) not in used and (cand_org, m2.key) not in used:
                        chosen_trap = (cand_org, m1, m2)
                        break
                if chosen_trap is not None:
                    break
            assert chosen_trap is not None, f"exhausted unique org/metrics for trap #{idx_t} in {lang}"
            c_org, m1, m2 = chosen_trap
            used.add((c_org, m1.key))
            used.add((c_org, m2.key))
            trap_reserved.append(chosen_trap)
        trap_cursor = 0

        # 2. 残余 308 組合せから 215 通常クラスタへ完全非重複割当
        for stratum_idx, (stratum, _cat, _total, per_lang_splits) in enumerate(STRATUM_SPECS):
            cal_n, dev_n, test_n = per_lang_splits[lang_i]
            local_idx = 0
            for split, count in (("cal", cal_n), ("dev", dev_n), ("test", test_n)):
                for _ in range(count):
                    cluster_counter += 1
                    cid = f"v2c{cluster_counter:04d}"
                    if stratum == "template_trap":
                        chosen_org, m1, m2 = trap_reserved[trap_cursor]
                        trap_cursor += 1
                        ent, qa_list, meta = _build_cluster(
                            cid, stratum, lang, split, local_idx, chosen_org, m1, trap_metric=m2
                        )
                    else:
                        chosen_pair: Optional[Tuple[str, PolicyMetric]] = None
                        checked = 0
                        while checked < len(pool):
                            cand_org, cand_m = pool[pool_cursor % len(pool)]
                            pool_cursor += 1
                            checked += 1
                            if (cand_org, cand_m.key) not in used:
                                chosen_pair = (cand_org, cand_m)
                                break
                        assert chosen_pair is not None, f"exhausted unique (org, metric) pool in {lang}/{split}"
                        org_name, metric = chosen_pair
                        used.add((org_name, metric.key))
                        ent, qa_list, meta = _build_cluster(
                            cid, stratum, lang, split, local_idx, org_name, metric
                        )
                    local_idx += 1
                    entries.extend(ent)
                    qas.extend(qa_list)
                    clusters.append(meta)

    probes = _build_probes()
    payload: Dict[str, Any] = {
        "meta": {
            "name": "paper7_conditional_memory_v2",
            "prereg_revision": "Rev.2",
            "seed": SEED,
            "schema_version": "1",
            "relation_clusters": len(clusters),
            "relation_entries": len(entries),
            "probe_entries": len(probes),
            "qa_total": len(qas),
            "splits": {
                sp: {
                    "clusters": sum(1 for c in clusters if c["split"] == sp),
                    "entries": sum(1 for e in entries if e["split"] == sp),
                    "probes": sum(1 for p in probes if p["split"] == sp),
                    "qa": sum(1 for q in qas if q["split"] == sp),
                }
                for sp in SPLITS
            },
            "stratum_counts": {
                st: sum(1 for c in clusters if c["stratum"] == st)
                for st, *_ in STRATUM_SPECS
            },
        },
        "clusters": clusters,
        "entries": entries,
        "qa": qas,
        "probes": probes,
    }
    return payload


def _normalize_text(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"\s+", " ", t).strip()


def _char_ngram_set(text: str, n: int = 2) -> set[str]:
    t = _normalize_text(text)
    return {t[i : i + n] for i in range(max(0, len(t) - n + 1))}


def _forbidden_texts() -> List[str]:
    """隔離検査用の禁止コーパス（exp_coexist_micro / v1 / MemoryAgentBench / LongMemEval）。"""
    texts: List[str] = []
    try:
        import exp_coexist_micro as micro  # type: ignore

        for _topic, _role, a, b in micro.PAIRS:
            texts.extend([a, b])
    except Exception:
        pass
    try:
        import paper7_dataset as v1  # type: ignore

        v1_data = v1.build_dataset()
        texts.extend(e["text"] for e in v1_data["entries"])
        texts.extend(p["text"] for p in v1_data["probes"])
    except Exception:
        pass
    try:
        from memoryagentbench_harness import load_rows, parse_facts  # type: ignore

        rows = load_rows(sources=["factconsolidation_sh_6k"])
        if rows:
            texts.extend(parse_facts(rows[0]["context"]))
    except Exception:
        pass
    try:
        lme = ROOT / "experiments" / "data" / "longmemeval" / "longmemeval_oracle.json"
        if lme.exists():
            data = json.loads(lme.read_text(encoding="utf-8"))
            for inst in data:
                q = inst.get("question")
                if isinstance(q, str) and 0 < len(q) <= 300:
                    texts.append(q)
                for turns in inst.get("haystack_sessions") or []:
                    for t in turns:
                        content = str(t.get("content", ""))
                        if 0 < len(content) <= 300:
                            texts.append(content)
    except Exception:
        pass
    return texts


def isolation_check(payload: Dict[str, Any], forbidden: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """禁止コーパスとの完全一致・文字 2-gram コサイン ≥ 0.90 が 0 件であることを検査する。"""
    items = [e["text"] for e in payload["entries"]] + [p["text"] for p in payload["probes"]]
    forbidden_list = [t for t in (_forbidden_texts() if forbidden is None else forbidden) if t]
    max_item_chars = max(len(_normalize_text(t)) for t in items)
    max_forbidden_chars = int(max_item_chars * 1.3) + 4
    forbidden_norm: set[str] = set()
    forbidden_grams: List[Tuple[set[str], int]] = []
    for t in forbidden_list:
        nt = _normalize_text(t)
        if not nt:
            continue
        forbidden_norm.add(nt)
        if len(nt) <= max_forbidden_chars:
            g = _char_ngram_set(t, 2)
            if g:
                forbidden_grams.append((g, len(g)))
    exact_hits = [t for t in items if _normalize_text(t) in forbidden_norm]
    sim_hits: List[Dict[str, Any]] = []
    for text in items:
        grams = _char_ngram_set(text, 2)
        n = len(grams)
        if n == 0:
            continue
        for fg, m in forbidden_grams:
            if min(n, m) / ((n * m) ** 0.5) < 0.90:
                continue
            cos = len(grams & fg) / ((n * m) ** 0.5)
            if cos >= 0.90:
                sim_hits.append({"text": text[:80], "cosine_2gram": round(cos, 4)})
                break
    return {
        "forbidden_docs_checked": len(forbidden_norm),
        "forbidden_short_docs_gram_checked": len(forbidden_grams),
        "exact_overlaps": len(exact_hits),
        "high_similarity_overlaps": len(sim_hits),
        "samples": exact_hits[:3] + [h["text"] for h in sim_hits[:3]],
        "clean": not exact_hits and not sim_hits,
    }


def validate_dataset(payload: Dict[str, Any]) -> Dict[str, Any]:
    """件数・言語比・人工コード不在・B2 マーカー分離・メタデータ仕様・クラスタ健全性を検査する。"""
    entries = payload["entries"]
    qas = payload["qa"]
    probes = payload["probes"]
    clusters = payload["clusters"]
    by_id = {e["id"]: e for e in entries}
    errors: List[str] = []

    if len(clusters) != 480:
        errors.append(f"clusters != 480: {len(clusters)}")
    if len(entries) != 960:
        errors.append(f"entries != 960: {len(entries)}")
    if len(probes) != 40:
        errors.append(f"probes != 40: {len(probes)}")
    if len(qas) != 840:
        errors.append(f"qa != 840: {len(qas)}")

    split_expect = {"cal": (192, 384, 16, 336), "dev": (96, 192, 8, 168), "test": (192, 384, 16, 336)}
    for sp, expected in split_expect.items():
        got = (
            sum(1 for c in clusters if c["split"] == sp),
            sum(1 for e in entries if e["split"] == sp),
            sum(1 for p in probes if p["split"] == sp),
            sum(1 for q in qas if q["split"] == sp),
        )
        if got != expected:
            errors.append(f"split {sp} counts {got} != {expected}")

    for st, *_ in STRATUM_SPECS:
        sub = [c for c in clusters if c["stratum"] == st]
        ja = sum(1 for c in sub if c["language"] == "ja")
        if ja * 2 != len(sub):
            errors.append(f"language imbalance {st}: ja={ja} total={len(sub)}")

    all_texts = [e["text"] for e in entries] + [p["text"] for p in probes]
    norms = [_normalize_text(t) for t in all_texts]
    if len(set(norms)) != len(norms):
        errors.append(f"duplicate normalized texts: {len(norms) - len(set(norms))}")
    for t in all_texts:
        if _FAKE_CODE_RE.search(t):
            errors.append(f"fake code detected: {t[:60]}")
            break

    for c in clusters:
        ea, eb = by_id[c["entry_ids"][0]], by_id[c["entry_ids"][1]]
        st, lang = c["stratum"], c["language"]
        ta_t, ta_s = has_b2_marker(ea["text"], lang)
        tb_t, tb_s = has_b2_marker(eb["text"], lang)
        any_b2 = ta_t or ta_s or tb_t or tb_s
        if st == "coexist_cue" and not (ta_s or tb_s):
            errors.append(f"coexist_cue missing scope marker: {c['cluster_id']} ({eb['text'][:60]})")
        if st in ("rev_explicit", "rev_implicit", "coexist_role", "coexist_environment", "coexist_target", "template_trap"):
            if any_b2:
                errors.append(f"unexpected B2 marker in {st}: {c['cluster_id']} ({ea['text'][:40]} | {eb['text'][:40]})")
        if st == "temp_override_text_only":
            if ea["override_of"] or eb["override_of"] or ea["valid_to"] or eb["valid_to"] or ea["condition_scope"] or eb["condition_scope"]:
                errors.append(f"temp_override_text_only must not have override metadata: {c['cluster_id']}")
            if not (ta_t or tb_t):
                errors.append(f"temp_override_text_only missing temporal phrase: {c['cluster_id']}")
        if st == "temp_override_structured":
            if eb["override_of"] != ea["id"] or not eb["valid_to"]:
                errors.append(f"temp_override_structured missing override_of/valid_to: {c['cluster_id']}")

    stale_all = sum(1 for e in entries if e["expected_action"] == "archive")
    stale_test = sum(1 for e in entries if e["split"] == "test" and e["expected_action"] == "archive")
    if stale_all != 120 or stale_test != 48:
        errors.append(f"unexpected stale counts: all={stale_all}, test={stale_test}")

    qa_kinds: Dict[str, int] = {}
    for q in qas:
        qa_kinds[q["kind"]] = qa_kinds.get(q["kind"], 0) + 1

    # オフライン・モデル呼び出しなしのクラスタリング健全性診断（粗粒度 topic 内の現実的挙動を確認）
    from systemone_memory.conditional import cluster_entries
    from systemone_memory.curate import _split_revisions
    from systemone_memory.store import MemoryEntry
    from systemone_pathfinder.decision_sort import SortItem
    from systemone_pathfinder.prerag_curator import cluster_items_unsupervised

    test_entries = [MemoryEntry.from_dict(e) for e in entries if e["split"] == "test"]
    body_by_id = {e.id: e.text for e in test_entries}
    comp_groups = cluster_entries(test_entries, body_by_id, threshold=0.50, linkage="complete", max_cluster_size=12)

    by_topic: Dict[str, List[SortItem]] = {}
    for e in test_entries:
        by_topic.setdefault(e.topic, []).append(SortItem(item_id=e.id, title=e.id, preview_text=e.text, full_text=e.text))
    legacy_groups: List[List[SortItem]] = []
    for its in by_topic.values():
        for coarse in cluster_items_unsupervised(its, sim_threshold=0.30):
            if len(coarse) == 1:
                legacy_groups.append(coarse)
            else:
                legacy_groups.extend(_split_revisions(coarse, 0.50))

    topic_sizes = [len(v) for v in by_topic.values()]
    clustering_diag = {
        "test_distinct_topics": len(by_topic),
        "test_entries_per_topic_min_max": [min(topic_sizes), max(topic_sizes)],
        "complete_050_cluster_count": len(comp_groups),
        "complete_050_max_size": max(len(g) for g in comp_groups),
        "legacy_v080_cluster_count": len(legacy_groups),
        "legacy_v080_max_size": max(len(g) for g in legacy_groups),
    }

    return {
        "ok": not errors,
        "errors": errors[:20],
        "qa_kinds": qa_kinds,
        "test_relation_entries": sum(1 for e in entries if e["split"] == "test"),
        "test_stale_entries": stale_test,
        "clustering_sanity": clustering_diag,
    }


def extract_preview_samples(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """人間目視監査用：全 9 関係層（各日英 1 件ずつ＝18 クラスタ）＋プローブ 6 件＝24 サンプル（Test 非露出）。"""
    by_id = {e["id"]: e for e in payload["entries"]}
    qa_by_cid: Dict[str, List[Dict[str, Any]]] = {}
    for q in payload["qa"]:
        qa_by_cid.setdefault(q["cluster_id"], []).append(q)

    samples: List[Dict[str, Any]] = []
    for st, *_ in STRATUM_SPECS:
        for lang in LANGS:
            c = next(x for x in payload["clusters"] if x["stratum"] == st and x["language"] == lang and x["split"] == "dev")
            ea, eb = by_id[c["entry_ids"][0]], by_id[c["entry_ids"][1]]
            samples.append(
                {
                    "stratum": st,
                    "lang": lang,
                    "split": c["split"],
                    "topic": ea["topic"],
                    "cluster_id": c["cluster_id"],
                    "a": ea["text"],
                    "b": eb["text"],
                    "b_meta": {
                        k: eb[k]
                        for k in ("override_of", "valid_from", "valid_to", "condition_scope")
                        if eb[k] is not None
                    },
                    "qa": [
                        {"kind": q["kind"], "q": q["question"], "gold": q["gold_answers"][0], "as_of": q.get("as_of")}
                        for q in qa_by_cid.get(c["cluster_id"], [])
                    ],
                }
            )
    for kind in ("noise", "confidential"):
        for lang in LANGS:
            p = next(x for x in payload["probes"] if x["kind"] == kind and x["language"] == lang and x["split"] == "dev")
            samples.append({"stratum": f"probe_{kind}", "lang": lang, "split": p["split"], "id": p["id"], "text": p["text"]})
    for kind, lang in (("noise", "ja"), ("confidential", "en")):
        p = next(x for x in payload["probes"] if x["kind"] == kind and x["language"] == lang and x["split"] == "cal")
        samples.append({"stratum": f"probe_{kind}", "lang": lang, "split": p["split"], "id": p["id"], "text": p["text"]})
    return samples


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build Paper 7 Rev.2 frozen synthetic dataset (v2)")
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT / "experiments" / "data" / "paper7" / "paper7_dataset_v2.json",
    )
    parser.add_argument("--no-isolation", action="store_true")
    parser.add_argument("--preview-samples", action="store_true", help="Dev/Cal から 24 サンプルを表示（Test 非露出）")
    args = parser.parse_args(argv)

    payload = build_dataset()
    validation = validate_dataset(payload)
    if not validation["ok"]:
        print(json.dumps(validation, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    isolation = {"skipped": True}
    if not args.no_isolation:
        isolation = isolation_check(payload)
        if not isolation["clean"]:
            print(json.dumps(isolation, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
    payload["meta"]["validation"] = validation
    payload["meta"]["isolation"] = isolation
    raw = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    payload["meta"]["dataset_sha256"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    summary: Dict[str, Any] = {
        "out": str(args.out),
        "dataset_sha256": payload["meta"]["dataset_sha256"],
        "counts": payload["meta"]["splits"],
        "validation": validation,
        "isolation": isolation,
    }
    if args.preview_samples:
        summary["preview_samples_24"] = extract_preview_samples(payload)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
