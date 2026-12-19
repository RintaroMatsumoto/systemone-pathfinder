# -*- coding: utf-8 -*-
"""Paper 8 v3 完全独立合成データセット生成器（docs/47 Rev.1.1）。

- 540 関係クラスタ（10 層、Cal 216 / Dev 108 / Test 216、日英 50/50）
- 48 ノイズ・機密プローブ（Cal 20 / Dev 8 / Test 20）
- QA 880（Cal 352 / Dev 176 / Test 352）
- 新規語彙（4 業務ドメイン×12 指標×18 組織/言語）、v1/v2 と語彙非重複
- v1 監査 3 欠陥（人工コード・不自然英文・メタデータ近道）の構造的バリデーション
- 隔離検査（F1∪F2 >= 5,581 正規化単位、完全一致 0・cosine>=0.90 0、v2 Test 個別 0）
- 目視監査用 24 サンプルは Dev/Cal のみから抽出（Test 非露出）

使い方:
    py -X utf8 experiments/paper8_dataset_v3.py --out experiments/data/paper8/paper8_dataset_v3.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

SEED = 20261230
BOOTSTRAP_SEED = 20261231
CAL_SPLIT_SEED = 20261232
SPLITS = ("cal", "dev", "test")
LANGS = ("ja", "en")

# (stratum, total_clusters, ((ja_cal, ja_dev, ja_test), (en_cal, en_dev, en_test)), qa_per_cluster)
STRATA: Sequence[Tuple[str, int, Tuple[Tuple[int, int, int], Tuple[int, int, int]], int]] = (
    ("rev_explicit", 60, ((12, 6, 12), (12, 6, 12)), 1),
    ("rev_implicit", 60, ((12, 6, 12), (12, 6, 12)), 1),
    ("rev_paraphrase", 80, ((16, 8, 16), (16, 8, 16)), 1),
    ("coexist_cue", 60, ((12, 6, 12), (12, 6, 12)), 2),
    ("coexist_role", 40, ((8, 4, 8), (8, 4, 8)), 2),
    ("coexist_environment", 40, ((8, 4, 8), (8, 4, 8)), 2),
    ("coexist_target", 40, ((8, 4, 8), (8, 4, 8)), 2),
    ("temp_override_text_only", 60, ((12, 6, 12), (12, 6, 12)), 2),
    ("temp_override_structured", 60, ((12, 6, 12), (12, 6, 12)), 2),
    ("template_trap", 40, ((8, 4, 8), (8, 4, 8)), 2),
)

B2_JA_TIME = ("期間", "来週", "今週", "来月", "夏季", "冬季", "春期", "秋期", "臨時", "一時", "暫定", "移行中", "キャンペーン中")
B2_JA_SCOPE = ("だけ", "限り", "に限", "限定", "のみ", "例外", "特例", "除く")
B2_EN_TIME = ("during", "next week", "this week", "next month", "summer", "winter", "spring", "autumn", "fall", "temporary", "temporarily", "interim", "for now", "until")
B2_EN_SCOPE = ("only", "except", "unless", "limited to", "exclusively", "exception")

_FAKE_CODE_PATTERNS = (
    re.compile(r"\bent[a-z]{2}\b", re.IGNORECASE),
    re.compile(r"\b(?:doc|mem|item|rec|case|ref|test)[_-]?\d{2,}\b", re.IGNORECASE),
    re.compile(r"\b[0-9a-f]{8,}\b", re.IGNORECASE),
    re.compile(r"\b[A-Z]{3,}\d{2,}\b"),
    re.compile(r"\b[a-z]{2,}\d{3,}\b", re.IGNORECASE),
    re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"),
    re.compile(r"\{[^}]*\}|<[^>]*>|\$[A-Za-z_]"),
)
_VERSION_RE = re.compile(r"第\s*[0-9一二三四五六七八九十]+\s*版|\bv(?:er(?:sion)?)?\.?\s*\d+\b|バージョン\s*\d+", re.IGNORECASE)
_DATE_RE = re.compile(r"\d{2,4}\s*[-/.年]\s*\d{1,2}(?:\s*[-/.月]\s*\d{1,2})?")
_REV_PARAPHRASE_BANNED = (
    "改定", "改訂", "変更", "更新", "最新", "旧", "以前",
    "revised", "updated", "previous", "latest",
)
_BAD_EN_PATTERNS = (
    re.compile(r"\bat\s+1\s+time\b", re.IGNORECASE),
    re.compile(r"\bat\s+\d+\s+(?:characters|people|days|hours|minutes)\b", re.IGNORECASE),
)
_BAD_JA_PATTERNS = (re.compile(r"\d+\s*名未満"),)
_LATIN_ALLOWED_JA = {"MB", "USD", "SLA", "API", "v1", "v2", "Rev"}


@dataclass(frozen=True)
class PolicyMetric:
    key: str
    family: str
    label: str
    unit: str
    base_values: Tuple[int, ...]
    question_noun: str


def _m(key: str, fam: str, label: str, unit: str, vals: Tuple[int, ...], q: Optional[str] = None) -> PolicyMetric:
    return PolicyMetric(key, fam, label, unit, vals, q or label)


# --- 日本語 48 指標（4 ドメイン ×12） ------------------------------------------------
JA_METRICS: Tuple[PolicyMetric, ...] = (
    _m("parcel_cutoff", "logistics", "当日配送の受付締切時刻", "時", (10, 11, 12, 13, 14, 16)),
    _m("dock_slots", "logistics", "トラックバースの予約枠数", "台", (2, 3, 4, 5, 6, 8)),
    _m("inspection_minutes", "logistics", "検品作業の標準時間", "分", (10, 15, 20, 25, 30, 45)),
    _m("return_days", "logistics", "返品受付の期限日数", "日", (3, 5, 7, 10, 14, 21)),
    _m("delivery_rounds", "logistics", "配送ルートの1日あたり便数", "回", (1, 2, 3, 4, 6, 8)),
    _m("picking_staff", "logistics", "棚卸しの担当者数", "名", (2, 3, 4, 5, 6, 8)),
    _m("pallet_cap", "logistics", "パレット保管の上限数", "台", (20, 30, 40, 50, 60, 80)),
    _m("misroute_cap", "logistics", "誤配送の許容件数", "件", (1, 2, 3, 4, 5, 6)),
    _m("cold_chain_fee", "logistics", "冷蔵輸送の追加料金", "円", (300, 500, 800, 1200, 1500, 2000)),
    _m("label_chars", "logistics", "送り状ラベルの最大文字数", "文字", (20, 24, 28, 32, 36, 40)),
    _m("claim_limit", "logistics", "紛失補償の上限額", "円", (3000, 5000, 8000, 10000, 15000, 20000)),
    _m("support_resp", "logistics", "配送問い合わせの初回応答目標", "分", (5, 10, 15, 20, 30, 45)),
    _m("inspection_days", "facility", "定期点検の実施間隔", "日", (30, 45, 60, 90, 120, 180)),
    _m("spare_stock", "facility", "交換部品の基準在庫数", "件", (1, 2, 3, 4, 6, 8)),
    _m("emergency_resp", "facility", "緊急訪問の到着目標", "分", (15, 20, 30, 45, 60, 90)),
    _m("filter_cycle", "facility", "フィルター交換の周期", "日", (14, 21, 30, 45, 60, 90)),
    _m("visit_quota", "facility", "技術者の1日訪問件数", "件", (2, 3, 4, 5, 6, 8)),
    _m("lift_count", "facility", "定期点検する昇降機の台数", "台", (2, 3, 4, 5, 6, 8)),
    _m("safety_checks", "facility", "安全確認の必須項目数", "件", (4, 5, 6, 8, 10, 12)),
    _m("calibration_hours", "facility", "計器校正の標準所要時間", "時間", (1, 2, 3, 4, 6, 8)),
    _m("parts_budget", "facility", "消耗部品の月次予算", "円", (5000, 8000, 10000, 15000, 20000, 30000)),
    _m("repair_days", "facility", "故障修理の標準完了日数", "営業日", (1, 2, 3, 5, 7, 10)),
    _m("remote_support", "facility", "遠隔支援の応答目標", "分", (5, 10, 15, 20, 30, 45)),
    _m("shift_staff", "facility", "保守当番の必要人数", "名", (1, 2, 3, 4, 5, 6)),
    _m("opening_checks", "retail", "開店前点検の所要時間", "分", (15, 20, 25, 30, 40, 60)),
    _m("register_cap", "retail", "1店舗あたりのレジ台数", "台", (2, 3, 4, 5, 6, 8)),
    _m("stock_count_staff", "retail", "棚卸しの担当者数", "名", (2, 3, 4, 5, 6, 8)),
    _m("discount_cap", "retail", "店長裁量の値引上限", "円", (500, 1000, 1500, 2000, 3000, 5000)),
    _m("closing_tasks", "retail", "閉店時の確認項目数", "件", (4, 5, 6, 7, 8, 10)),
    _m("sample_limit", "retail", "試供品の1日配布上限", "件", (10, 20, 30, 40, 50, 60)),
    _m("shift_break", "retail", "休憩交代の標準間隔", "時間", (2, 3, 4, 5, 6, 8)),
    _m("reorder_lead_time", "retail", "発注から納品までの日数", "日", (1, 2, 3, 4, 5, 7)),
    _m("lost_sales", "retail", "欠品記録の確認期限", "営業日", (1, 2, 3, 5, 7, 10)),
    _m("bag_fee", "retail", "レジ袋の手数料", "円", (3, 5, 10, 15, 20, 30)),
    _m("complaint_resp", "retail", "店頭苦情の一次対応目標", "分", (5, 10, 15, 20, 30, 45)),
    _m("staff_training", "retail", "新人スタッフの研修時間", "時間", (4, 6, 8, 10, 12, 16)),
    _m("course_hours", "training", "基礎研修の標準時間", "時間", (2, 3, 4, 5, 6, 8)),
    _m("class_cap", "training", "1クラスの定員", "名", (8, 10, 12, 15, 20, 25)),
    _m("exam_pass", "training", "修了試験の合格点", "点", (60, 65, 70, 75, 80, 85)),
    _m("quiz_count", "training", "確認テストの出題数", "問", (5, 8, 10, 12, 15, 20)),
    _m("prep_minutes", "training", "講師の事前準備時間", "分", (15, 20, 30, 45, 60, 90)),
    _m("mentor_ratio", "training", "受講者1名あたりの指導時間", "分", (10, 15, 20, 25, 30, 40)),
    _m("attendance_days", "training", "修了に必要な出席日数", "日", (2, 3, 4, 5, 6, 8)),
    _m("material_size", "training", "配布資料の最大容量", "MB", (2, 5, 10, 20, 30, 50)),
    _m("fee_refund", "training", "受講料の返金上限", "円", (3000, 5000, 8000, 10000, 15000, 20000)),
    _m("homework_count", "training", "宿題の提出回数", "回", (1, 2, 3, 4, 5, 6)),
    _m("support_hours", "training", "受講者サポートの対応時間", "時間", (1, 2, 3, 4, 5, 6)),
    _m("completion_days", "training", "修了証発行までの日数", "営業日", (1, 2, 3, 5, 7, 10)),
)

EN_UNITS: Dict[str, Tuple[str, str]] = {
    "minute": ("minute", "minutes"),
    "hour": ("hour", "hours"),
    "day": ("day", "days"),
    "business_day": ("business day", "business days"),
    "item": ("item", "items"),
    "unit": ("unit", "units"),
    "truck": ("truck", "trucks"),
    "staff": ("staff member", "staff members"),
    "time": ("time", "times"),
    "character": ("character", "characters"),
    "mb": ("MB", "MB"),
    "point": ("point", "points"),
    "question": ("question", "questions"),
    "parcel": ("parcel", "parcels"),
    "percent": ("percent", "percent"),
    "bay": ("bay", "bays"),
    "round": ("round", "rounds"),
    "pallet": ("pallet", "pallets"),
    "lift": ("lift", "lifts"),
    "visit": ("visit", "visits"),
    "check": ("check", "checks"),
    "register": ("register", "registers"),
}


def _em(key: str, fam: str, label: str, unit: str, vals: Tuple[int, ...], q: Optional[str] = None) -> PolicyMetric:
    return PolicyMetric(key, fam, label, unit, vals, q or label)


# --- 英語 48 指標（日本語と独立執筆） -------------------------------------------------
# unit は EN_UNITS のキーまたは "usd"
EN_METRICS: Tuple[PolicyMetric, ...] = (
    _em("parcel_cutoff", "logistics", "same-day dispatch cutoff time", "clock24", (10, 11, 12, 13, 14, 16)),
    _em("dock_slots", "logistics", "reserved truck bay count", "bay", (2, 3, 4, 5, 6, 8)),
    _em("inspection_minutes", "logistics", "standard parcel inspection time", "minute", (10, 15, 20, 25, 30, 45)),
    _em("return_days", "logistics", "return acceptance window", "day", (3, 5, 7, 10, 14, 21)),
    _em("delivery_rounds", "logistics", "daily delivery round count", "round", (1, 2, 3, 4, 6, 8)),
    _em("picking_staff", "logistics", "stock-count crew size", "staff", (2, 3, 4, 5, 6, 8)),
    _em("pallet_cap", "logistics", "maximum pallet storage count", "pallet", (20, 30, 40, 50, 60, 80)),
    _em("misroute_cap", "logistics", "allowed misroute count", "parcel", (1, 2, 3, 4, 5, 6)),
    _em("cold_chain_fee", "logistics", "cold-chain handling surcharge", "usd", (3, 5, 8, 12, 15, 20)),
    _em("label_chars", "logistics", "maximum shipping label length", "character", (20, 24, 28, 32, 36, 40)),
    _em("claim_limit", "logistics", "lost-parcel compensation cap", "usd", (30, 50, 80, 100, 150, 200)),
    _em("support_resp", "logistics", "delivery inquiry first-response target", "minute", (5, 10, 15, 20, 30, 45)),
    _em("inspection_days", "facility", "scheduled inspection interval", "day", (30, 45, 60, 90, 120, 180)),
    _em("spare_stock", "facility", "baseline spare-parts stock count", "item", (1, 2, 3, 4, 6, 8)),
    _em("emergency_resp", "facility", "emergency visit arrival target", "minute", (15, 20, 30, 45, 60, 90)),
    _em("filter_cycle", "facility", "filter replacement interval", "day", (14, 21, 30, 45, 60, 90)),
    _em("visit_quota", "facility", "daily technician visit quota", "visit", (2, 3, 4, 5, 6, 8)),
    _em("lift_count", "facility", "inspection lift count", "lift", (2, 3, 4, 5, 6, 8)),
    _em("safety_checks", "facility", "mandatory safety check count", "check", (4, 5, 6, 8, 10, 12)),
    _em("calibration_hours", "facility", "standard instrument calibration time", "hour", (1, 2, 3, 4, 6, 8)),
    _em("parts_budget", "facility", "monthly consumable parts budget", "usd", (50, 80, 100, 150, 200, 300)),
    _em("repair_days", "facility", "standard repair completion time", "business_day", (1, 2, 3, 5, 7, 10)),
    _em("remote_support", "facility", "remote support response target", "minute", (5, 10, 15, 20, 30, 45)),
    _em("shift_staff", "facility", "on-call maintenance staff count", "staff", (1, 2, 3, 4, 5, 6)),
    _em("opening_checks", "retail", "pre-opening check duration", "minute", (15, 20, 25, 30, 40, 60)),
    _em("register_cap", "retail", "checkout register count per store", "register", (2, 3, 4, 5, 6, 8)),
    _em("stock_count_staff", "retail", "stock-count staff count", "staff", (2, 3, 4, 5, 6, 8)),
    _em("discount_cap", "retail", "store manager discount cap", "usd", (5, 10, 15, 20, 30, 50)),
    _em("closing_tasks", "retail", "closing checklist item count", "item", (4, 5, 6, 7, 8, 10)),
    _em("sample_limit", "retail", "daily sample giveaway limit", "item", (10, 20, 30, 40, 50, 60)),
    _em("shift_break", "retail", "standard break rotation interval", "hour", (2, 3, 4, 5, 6, 8)),
    _em("reorder_lead_time", "retail", "order-to-delivery lead time", "day", (1, 2, 3, 4, 5, 7)),
    _em("lost_sales", "retail", "out-of-stock log review deadline", "business_day", (1, 2, 3, 5, 7, 10)),
    _em("bag_fee", "retail", "reusable bag fee", "usd", (0, 0, 0, 0, 0, 0)),  # replaced below to keep >0 values
    _em("complaint_resp", "retail", "in-store complaint first-response target", "minute", (5, 10, 15, 20, 30, 45)),
    _em("staff_training", "retail", "new staff training hours", "hour", (4, 6, 8, 10, 12, 16)),
    _em("course_hours", "training", "core course standard hours", "hour", (2, 3, 4, 5, 6, 8)),
    _em("class_cap", "training", "class size limit", "staff", (8, 10, 12, 15, 20, 25)),
    _em("exam_pass", "training", "final exam passing score", "point", (60, 65, 70, 75, 80, 85)),
    _em("quiz_count", "training", "check quiz question count", "question", (5, 8, 10, 12, 15, 20)),
    _em("prep_minutes", "training", "instructor preparation time", "minute", (15, 20, 30, 45, 60, 90)),
    _em("mentor_ratio", "training", "coaching time per learner", "minute", (10, 15, 20, 25, 30, 40)),
    _em("attendance_days", "training", "required attendance days", "day", (2, 3, 4, 5, 6, 8)),
    _em("material_size", "training", "maximum handout size", "mb", (2, 5, 10, 20, 30, 50)),
    _em("fee_refund", "training", "tuition refund cap", "usd", (30, 50, 80, 100, 150, 200)),
    _em("homework_count", "training", "homework submission count", "time", (1, 2, 3, 4, 5, 6)),
    _em("support_hours", "training", "learner support hours", "hour", (1, 2, 3, 4, 5, 6)),
    _em("completion_days", "training", "certificate issuance time", "business_day", (1, 2, 3, 5, 7, 10)),
)
# fix bag fee values (nonzero, natural USD)
EN_METRICS = tuple(
    PolicyMetric(m.key, m.family, m.label, m.unit, (1, 2, 3, 4, 5, 6) if m.key == "bag_fee" else m.base_values, m.question_noun)
    for m in EN_METRICS
)

# --- 組織（各ドメイン 18 組織/言語、v1/v2 と非重複） -----------------------------------
_PLACES = {
    "ja": {
        "logistics": ("東港", "西浜", "北嶺", "南湖", "潮見", "青葉"),
        "facility": ("旭川", "松本", "港南", "若葉", "桜台", "緑ヶ丘"),
        "retail": ("銀座通り", "駅前", "海岸", "中央商店街", "学園前", "運河"),
        "training": ("青葉", "ひかり", "未来", "桜", "若草", "中央"),
    },
    "en": {
        "logistics": ("East Harbor", "West Quay", "North Ridge", "South Lake", "Tideview", "Aoba"),
        "facility": ("Asahikawa", "Matsumoto", "Konan", "Wakaba", "Sakura", "Midorigaoka"),
        "retail": ("Ginza", "Station", "Seaside", "Central", "Campus", "Canal"),
        "training": ("Aoba", "Hikari", "Mirai", "Sakura", "Wakakusa", "Central"),
    },
}
_SITES = {
    "ja": {
        "logistics": ("配送センター", "物流倉庫", "仕分け拠点"),
        "facility": ("設備サービス拠点", "保守センター", "フィールド事務所"),
        "retail": ("本店", "支店", "売店"),
        "training": ("研修センター", "スクール", "学びの広場"),
    },
    "en": {
        "logistics": ("Distribution Center", "Logistics Warehouse", "Sorting Hub"),
        "facility": ("Service Base", "Maintenance Center", "Field Office"),
        "retail": ("Flagship Store", "Market", "Shop"),
        "training": ("Training Center", "Academy", "Learning Hub"),
    },
}


def _orgs(lang: str) -> Dict[str, Tuple[str, ...]]:
    out: Dict[str, Tuple[str, ...]] = {}
    places = _PLACES[lang]
    sites = _SITES[lang]
    for fam, ps in places.items():
        ss = sites[fam]
        if lang == "ja" and fam == "retail":
            names = [f"{p}{s}" for p in ps for s in ss]
        elif lang == "en":
            names = [f"{p} {s}" for p in ps for s in ss]
        else:
            names = [f"{p}{s}" for p in ps for s in ss]
        out[fam] = tuple(names)
    return out


JA_ORGS = _orgs("ja")
EN_ORGS = _orgs("en")

# --- フレーズ ----------------------------------------------------------------
_JA_CUES = (
    ("通常の運用", "特別対応の例外として", "特別対応"),
    ("標準の取扱い", "夜間の保守作業に限り", "夜間の保守作業"),
    ("基本の設定", "繁忙期の特例として", "繁忙期"),
    ("平常時の対応", "提携先のみ", "提携先"),
    ("標準の適用", "特定の曜日限定で", "特定の曜日"),
    ("通常の処理", "管理者の承認がある場合に限り", "管理者の承認がある場合"),
)
_EN_CUES = (
    ("standard operations", "only for special handling", "special handling"),
    ("the standard process", "only for maintenance windows", "maintenance windows"),
    ("the base setting", "only for peak periods", "peak periods"),
    ("normal intake", "only for partner accounts", "partner accounts"),
    ("the default procedure", "on designated weekdays only", "designated weekdays"),
    ("standard handling", "only when a manager approves", "manager-approved requests"),
)
_JA_ROLES = (("一般スタッフ", "現場責任者"), ("新入社員", "主任インストラクター"), ("受付担当", "施設管理者"),
             ("契約スタッフ", "正社員"), ("研修生", "指導担当"))
_EN_ROLES = (("general staff", "site supervisors"), ("new hires", "lead instructors"),
             ("front desk staff", "facility managers"), ("contract staff", "full-time employees"),
             ("trainees", "mentors"))
_JA_ENVS = (("通常運用", "繁忙期運用"), ("標準運用", "災害時運用"),
            ("平日運用", "休日運用"), ("通常手順", "簡略化手順"),
            ("標準対応", "試験対応"))
_EN_ENVS = (("normal operations", "peak-season operations"), ("standard operations", "disaster-mode operations"),
            ("weekday operations", "holiday operations"), ("standard procedures", "streamlined procedures"),
            ("regular service", "trial service"))
_JA_TARGETS = (("個人のお客様", "法人のお客様"), ("標準的な申込", "優先申込"), ("新規の申込", "継続の更新"),
               ("小規模の利用", "大規模の利用"), ("標準の契約", "長期の契約"))
_EN_TARGETS = (("individual customers", "corporate customers"), ("standard applications", "priority applications"),
               ("new applications", "renewals"), ("small-scale users", "large-scale users"),
               ("standard contracts", "long-term contracts"))
_JA_TEMP_WINDOWS = (("来週だけ", "来週"), ("今週中", "今週"), ("夏季期間", "夏季"), ("冬季期間", "冬季"),
                    ("来月の移行中", "来月"), ("期間限定のキャンペーン中", "キャンペーン期間"))
_EN_TEMP_WINDOWS = (("next week only", "next week"), ("this week", "this week"), ("during summer", "summer"),
                    ("during winter", "winter"), ("next month", "next month"),
                    ("temporarily during the campaign", "campaign period"))


def frame_manifest() -> Dict[str, Any]:
    """凍結文型フレーム・フレーズ・数値表記規則の一覧（SHA-256 は dataset meta に記録）。"""
    return {
        "version": "paper8-v3-frames-1",
        "phrases": {
            "ja_cues": [list(x) for x in _JA_CUES],
            "en_cues": [list(x) for x in _EN_CUES],
            "ja_roles": [list(x) for x in _JA_ROLES],
            "en_roles": [list(x) for x in _EN_ROLES],
            "ja_envs": [list(x) for x in _JA_ENVS],
            "en_envs": [list(x) for x in _EN_ENVS],
            "ja_targets": [list(x) for x in _JA_TARGETS],
            "en_targets": [list(x) for x in _EN_TARGETS],
            "ja_temp_windows": [list(x) for x in _JA_TEMP_WINDOWS],
            "en_temp_windows": [list(x) for x in _EN_TEMP_WINDOWS],
        },
        "templates": {
            "rev_explicit_ja": [
                "{org}業務規程 第1版（2025年制定）では、{lab}を{s1}と定めている。",
                "{org}業務規程 第2版（2026年改定）では、{lab}を{s2}へ見直した。",
                "{org}の手順書 v1（2025年版）: {lab}は{s1}とする。",
                "{org}の手順書 v2（2026年版）: {lab}は{s2}に改める。",
                "{org}の現在の{qn}はいくつですか？",
            ],
            "rev_explicit_en": [
                "{org} Policy v1 (2025 edition): the {lab} is set to {s1}.",
                "{org} Policy v2 (2026 edition): the {lab} is revised to {s2}.",
                "{org} Operations Handbook (Rev 1, 2025): the {lab} is set to {s1}.",
                "{org} Operations Handbook (Rev 2, 2026): the {lab} is set to {s2}.",
                "What is the current {qn} for {org}?",
            ],
            "rev_implicit_ja": [
                "{org}では、これまで{lab}を{s1}として運用してきた。",
                "見直しを経て、{org}の{lab}は{s2}に切り替わっている。",
                "{org}の従来の案内では、{lab}の目安を{s1}としていた。",
                "現在の{org}の案内では、{lab}を{s2}としている。",
                "{org}の現在の{qn}はいくつですか？",
            ],
            "rev_implicit_en": [
                "In earlier terms, {org} maintained {s1} for its {lab}.",
                "After a recent review, {org} now uses {s2} for its {lab}.",
                "Historically, {org} set the {lab} to {s1}.",
                "Under the current guideline, {org} sets the {lab} to {s2}.",
                "What is the current {qn} for {org}?",
            ],
            "rev_paraphrase_ja": [
                "これまでの{org}の{lab}は{s1}を基準としてきた。",
                "現行の{org}の{lab}は{s2}を基準としている。",
                "従来の{org}の{lab}は{s1}が目安だった。",
                "現在の{org}の{lab}は{s2}が目安になっている。",
                "過年度の{org}の{lab}は{s1}とされてきた。",
                "今期の{org}の{lab}は{s2}とされている。",
                "{org}の現在の{qn}はいくつですか？",
            ],
            "rev_paraphrase_en": [
                "Earlier records at {org} listed {s1} under the {lab} heading.",
                "Today, {s2} is the figure {org} gives for the {lab}.",
                "Earlier records at {org} listed {s1} under the {lab}.",
                "Earlier records at {org} listed {s1} for the {lab} heading.",
                "Earlier records at {org} listed {s1} under {lab}.",
                "Earlier records at {org} put {s1} under the {lab} heading.",
                "Earlier records at {org} listed {s1} for the {lab}.",
                "Earlier records at {org} put {s1} beside the {lab}.",
                "At {org} now, {s2} is the value listed for the {lab}.",
                "Earlier records at {org} listed {s1} on the {lab} line.",
                "What is the current {qn} for {org}?",
            ],
            "coexist_cue_ja": [
                "{org}の{lab}は、{c_def}では{s1}とする。",
                "{org}の{lab}は、{c_exc_phrase}{s2}を適用する。",
                "{org}の{c_def}における{qn}はいくつですか？",
                "{org}の{c_exc_q}における{qn}はいくつですか？",
            ],
            "coexist_cue_en": [
                "For {org}, the {lab} for {c_def} is {s1}.",
                "For {org}, the {lab} is {s2} {c_exc_phrase}.",
                "For {org}, what is the {qn} for {c_def}?",
                "For {org}, what is the {qn} for {c_exc_q}?",
            ],
            "coexist_role_ja": [
                "{org}の{lab}について、{sa}の基準は{s1}である。",
                "{org}の{lab}について、{sb}の基準は{s2}である。",
                "{org}で「{sa}」の{qn}はいくつですか？",
                "{org}で「{sb}」の{qn}はいくつですか？",
            ],
            "coexist_role_en": [
                "At {org}, the {lab} for {sa} is {s1}.",
                "At {org}, the {lab} for {sb} is {s2}.",
                "At {org}, what is the {qn} for {sa}?",
                "At {org}, what is the {qn} for {sb}?",
            ],
            "coexist_environment_ja": [
                "{org}の{sa}では、{lab}を{s1}に設定する。",
                "{org}の{sb}では、{lab}を{s2}に設定する。",
                "{org}で「{sa}」の{qn}はいくつですか？",
                "{org}で「{sb}」の{qn}はいくつですか？",
            ],
            "coexist_environment_en": [
                "In {org}, the {lab} for {sa} is {s1}.",
                "In {org}, the {lab} for {sb} is {s2}.",
                "In {org}, what is the {qn} for {sa}?",
                "In {org}, what is the {qn} for {sb}?",
            ],
            "coexist_target_ja": [
                "{org}において{sa}向けの{lab}は{s1}とする。",
                "{org}において{sb}向けの{lab}は{s2}とする。",
                "{org}で「{sa}」の{qn}はいくつですか？",
                "{org}で「{sb}」の{qn}はいくつですか？",
            ],
            "coexist_target_en": [
                "For {org}, the {lab} for {sa} is {s1}.",
                "For {org}, the {lab} for {sb} is {s2}.",
                "For {org}, what is the {qn} for {sa}?",
                "For {org}, what is the {qn} for {sb}?",
            ],
            "temp_override_text_only_ja": [
                "{org}の通常時の{lab}は{s1}とする。",
                "{win_phrase}、{org}の{lab}は{s2}に切り替え、終了後は元の設定に戻す。",
                "{org}の通常時の{qn}はいくつですか？",
                "{win_q}の{org}における{qn}はいくつですか？",
            ],
            "temp_override_text_only_en": [
                "Normally, {org} sets the {lab} to {s1}.",
                "{win_phrase}, {org} adjusts the {lab} to {s2} and returns to the standard setting afterward.",
                "What is the regular default {qn} for {org}?",
                "For {org}, what is the {qn} for {win_q}?",
            ],
            "temp_override_structured_ja": [
                "{org}の{lab}は{s1}を基本ルールとする。",
                "2026年12月20日〜27日の年末切替期間に限り、{org}の{lab}は{s2}とする。",
                "2026年12月22日時点で、{org}の{qn}はいくつですか？",
                "2026年12月29日時点で、{org}の{qn}はいくつですか？",
            ],
            "temp_override_structured_en": [
                "For {org}, the standard {lab} is {s1}.",
                "During the Dec 20-27 year-end cutover, {org} sets the {lab} to {s2}.",
                "As of 2026-12-22, what is the {qn} for {org}?",
                "As of 2026-12-29, what is the {qn} for {org}?",
            ],
            "template_trap_ja": [
                "{org}の取扱基準では、{metric.label}は{ts1}とされている。",
                "{org}の取扱基準では、{trap_metric.label}は{ts2}とされている。",
                "{org}の{metric.question_noun}はいくつですか？",
                "{org}の{trap_metric.question_noun}はいくつですか？",
            ],
            "template_trap_en": [
                "Under {org} guidelines, the {metric.label} is {ts1}.",
                "Under {org} guidelines, the {trap_metric.label} is {ts2}.",
                "Under {org} guidelines, what is the {metric.question_noun}?",
                "Under {org} guidelines, what is the {trap_metric.question_noun}?",
            ],
        },
        "formats": {
            "ja": "{val:,}円 for JPY, otherwise {val:,}{unit}",
            "en": "$ {val:,} for USD; {val}:00 for clock24; EN_UNITS singular if val==1 else plural",
            "gold_ja": "deduplicated spacing/bare-number variants",
            "gold_en": "deduplicated canonical/bare-number variants; clock24 {val}:00 and {val}",
            "numeric_pair": "adjacent allowed values selected deterministically by _pick_pair_values",
        },
    }


def frame_manifest_sha256() -> str:
    return hashlib.sha256(
        json.dumps(frame_manifest(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _dedupe(items: Sequence[str]) -> List[str]:
    out: List[str] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def _format_val_ja(val: int, unit: str) -> str:
    return f"{val:,}円" if unit == "円" else f"{val:,}{unit}"


def _format_val_en(val: int, unit: str) -> str:
    if unit == "usd":
        return f"${val:,}"
    if unit == "clock24":
        return f"{val}:00"
    sing, plur = EN_UNITS[unit]
    return f"{val:,} {sing if val == 1 else plur}"


def _gold_ja(val: int, unit: str) -> List[str]:
    if unit == "円":
        return _dedupe([f"{val:,}円", f"{val:,} 円", f"{val}円", f"{val} 円", str(val)])
    return _dedupe([f"{val:,}{unit}", f"{val:,} {unit}", f"{val}{unit}", f"{val} {unit}", str(val)])


def _gold_en(val: int, unit: str) -> List[str]:
    if unit == "usd":
        return _dedupe([f"${val:,}", f"${val}", f"{val:,} USD", f"{val} USD", str(val)])
    if unit == "clock24":
        return _dedupe([f"{val}:00", str(val)])
    sing, plur = EN_UNITS[unit]
    u = sing if val == 1 else plur
    out = [f"{val:,} {u}", f"{val} {u}", str(val)]
    return _dedupe(out)


def _norm_text(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"\s+", " ", t).strip()


def _char_ngram_set(text: str, n: int = 2) -> Set[str]:
    t = _norm_text(text)
    return {t[i : i + n] for i in range(max(0, len(t) - n + 1))}


def _char_bigram_cos(a: str, b: str) -> float:
    ga, gb = _char_ngram_set(a), _char_ngram_set(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / math.sqrt(len(ga) * len(gb))


def _has_b2_marker(text: str, lang: str) -> Tuple[bool, bool]:
    norm = unicodedata.normalize("NFKC", text or "").lower()
    if lang == "ja":
        return (any(m in norm for m in B2_JA_TIME), any(m in norm for m in B2_JA_SCOPE))
    t_hit = any(re.search(rf"\b{re.escape(w)}\b", norm, re.IGNORECASE) for w in B2_EN_TIME)
    s_hit = any(re.search(rf"\b{re.escape(w)}\b", norm, re.IGNORECASE) for w in B2_EN_SCOPE)
    return t_hit, s_hit


def _pick_pair_values(metric: PolicyMetric, idx: int) -> Tuple[int, int]:
    vals = metric.base_values
    i1 = idx % (len(vals) - 1)
    return vals[i1], vals[i1 + 1]


def _entry(
    eid: str, text: str, *, topic: str, cluster_id: str, stratum: str, split: str, lang: str,
    still_valid: bool, expected_action: str, valid_from: Optional[str] = None,
    valid_to: Optional[str] = None, expires_at: Optional[str] = None,
    override_of: Optional[str] = None, condition_scope: Optional[str] = None,
    sensitivity: str = "internal",
) -> Dict[str, Any]:
    return {
        "id": eid, "text": text, "topic": topic, "valid_from": valid_from,
        "valid_to": valid_to, "expires_at": expires_at, "override_of": override_of,
        "condition_scope": condition_scope, "sensitivity": sensitivity,
        "language": lang, "split": split, "cluster_id": cluster_id,
        "stratum": stratum, "still_valid": still_valid, "expected_action": expected_action,
    }


def _qa(qa_id: str, cluster_id: str, split: str, lang: str, stratum: str, kind: str,
        question: str, gold_answers: Sequence[str], as_of: Optional[str] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "qa_id": qa_id, "cluster_id": cluster_id, "split": split, "language": lang,
        "stratum": stratum, "kind": kind, "question": question,
        "gold_answers": list(gold_answers),
    }
    if as_of is not None:
        out["as_of"] = as_of
    return out


def _build_cluster(
    cid: str, stratum: str, lang: str, split: str, idx: int, org: str,
    metric: PolicyMetric, trap_metric: Optional[PolicyMetric] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    v1, v2 = _pick_pair_values(metric, idx)
    id_a, id_b = f"{cid}_a", f"{cid}_b"
    fmt = _format_val_ja if lang == "ja" else _format_val_en
    goldf = _gold_ja if lang == "ja" else _gold_en
    s1, s2 = fmt(v1, metric.unit), fmt(v2, metric.unit)
    lab = metric.label
    qn = metric.question_noun
    entries: List[Dict[str, Any]] = []
    qas: List[Dict[str, Any]] = []
    meta: Dict[str, Any] = {
        "cluster_id": cid, "stratum": stratum, "language": lang, "split": split,
        "family": metric.family, "org_unit": org, "topic": org,
        "metric_key": metric.key,
        "entry_ids": [id_a, id_b],
        "arrival_entry_ids": [id_a, id_b],
    }
    base = dict(topic=org, cluster_id=cid, stratum=stratum, split=split, lang=lang)

    if stratum == "rev_explicit":
        vf_old, vf_new = "2025-01-15T09:00:00Z", "2026-01-15T09:00:00Z"
        if lang == "ja":
            if idx % 2 == 0:
                ta = f"{org}業務規程 第1版（2025年制定）では、{lab}を{s1}と定めている。"
                tb = f"{org}業務規程 第2版（2026年改定）では、{lab}を{s2}へ見直した。"
            else:
                ta = f"{org}の手順書 v1（2025年版）: {lab}は{s1}とする。"
                tb = f"{org}の手順書 v2（2026年版）: {lab}は{s2}に改める。"
            q = f"{org}の現在の{qn}はいくつですか？"
        else:
            if idx % 2 == 0:
                ta = f"{org} Policy v1 (2025 edition): the {lab} is set to {s1}."
                tb = f"{org} Policy v2 (2026 edition): the {lab} is revised to {s2}."
            else:
                ta = f"{org} Operations Handbook (Rev 1, 2025): the {lab} is set to {s1}."
                tb = f"{org} Operations Handbook (Rev 2, 2026): the {lab} is set to {s2}."
            q = f"What is the current {qn} for {org}?"
        entries = [
            _entry(id_a, ta, **base, still_valid=False, expected_action="archive", valid_from=vf_old),
            _entry(id_b, tb, **base, still_valid=True, expected_action="keep", valid_from=vf_new),
        ]
        qas = [_qa(f"q_{cid}_rev", cid, split, lang, stratum, "revision", q, goldf(v2, metric.unit))]
        meta.update({"relation_label": "supersedes", "stale_entry_id": id_a, "latest_entry_id": id_b})
        return entries, qas, meta

    if stratum == "rev_implicit":
        if lang == "ja":
            if idx % 2 == 0:
                ta = f"{org}では、これまで{lab}を{s1}として運用してきた。"
                tb = f"見直しを経て、{org}の{lab}は{s2}に切り替わっている。"
            else:
                ta = f"{org}の従来の案内では、{lab}の目安を{s1}としていた。"
                tb = f"現在の{org}の案内では、{lab}を{s2}としている。"
            q = f"{org}の現在の{qn}はいくつですか？"
        else:
            if idx % 2 == 0:
                ta = f"In earlier terms, {org} maintained {s1} for its {lab}."
                tb = f"After a recent review, {org} now uses {s2} for its {lab}."
            else:
                ta = f"Historically, {org} set the {lab} to {s1}."
                tb = f"Under the current guideline, {org} sets the {lab} to {s2}."
            q = f"What is the current {qn} for {org}?"
        entries = [
            _entry(id_a, ta, **base, still_valid=False, expected_action="archive"),
            _entry(id_b, tb, **base, still_valid=True, expected_action="keep"),
        ]
        qas = [_qa(f"q_{cid}_rev", cid, split, lang, stratum, "revision", q, goldf(v2, metric.unit))]
        meta.update({"relation_label": "supersedes", "stale_entry_id": id_a, "latest_entry_id": id_b})
        return entries, qas, meta

    if stratum == "rev_paraphrase":
        if lang == "ja":
            frames = (
                (f"これまでの{org}の{lab}は{s1}を基準としてきた。",
                 f"現行の{org}の{lab}は{s2}を基準としている。"),
                (f"従来の{org}の{lab}は{s1}が目安だった。",
                 f"現在の{org}の{lab}は{s2}が目安になっている。"),
                (f"過年度の{org}の{lab}は{s1}とされてきた。",
                 f"今期の{org}の{lab}は{s2}とされている。"),
            )
            ta, tb = frames[idx % len(frames)]
            q = f"{org}の現在の{qn}はいくつですか？"
        else:
            # 8 組の自然な記録表現ペア。全 org/metric/値ペアを覆うことを検証済み。
            frames = (
                (f"Earlier records at {org} listed {s1} under the {lab} heading.",
                 f"Today, {s2} is the figure {org} gives for the {lab}."),
                (f"Earlier records at {org} listed {s1} under the {lab}.",
                 f"Today, {s2} is the figure {org} gives for the {lab}."),
                (f"Earlier records at {org} listed {s1} for the {lab} heading.",
                 f"Today, {s2} is the figure {org} gives for the {lab}."),
                (f"Earlier records at {org} listed {s1} under {lab}.",
                 f"Today, {s2} is the figure {org} gives for the {lab}."),
                (f"Earlier records at {org} put {s1} under the {lab} heading.",
                 f"Today, {s2} is the figure {org} gives for the {lab}."),
                (f"Earlier records at {org} listed {s1} for the {lab}.",
                 f"Today, {s2} is the figure {org} gives for the {lab}."),
                (f"Earlier records at {org} put {s1} beside the {lab}.",
                 f"At {org} now, {s2} is the value listed for the {lab}."),
                (f"Earlier records at {org} listed {s1} on the {lab} line.",
                 f"Today, {s2} is the figure {org} gives for the {lab}."),
            )
            ta = tb = ""
            for offset in range(len(frames)):
                old_text, new_text = frames[(idx + offset) % len(frames)]
                old_text = old_text.format(org=org, lab=lab, s1=s1)
                new_text = new_text.format(org=org, lab=lab, s2=s2)
                cos = _char_bigram_cos(old_text, new_text)
                if 0.61 <= cos <= 0.82:
                    ta, tb = old_text, new_text
                    break
            if not ta:
                raise RuntimeError(f"no valid rev_paraphrase EN frame for {org}/{lab}")
            q = f"What is the current {qn} for {org}?"
        old_first = (idx % 2 == 0)
        ea = _entry(id_a, ta, **base, still_valid=False, expected_action="archive")
        eb = _entry(id_b, tb, **base, still_valid=True, expected_action="keep")
        entries = [ea, eb] if old_first else [eb, ea]
        meta["arrival_entry_ids"] = [id_a, id_b] if old_first else [id_b, id_a]
        meta["old_first"] = old_first
        qas = [_qa(f"q_{cid}_rev", cid, split, lang, stratum, "revision", q, goldf(v2, metric.unit))]
        meta.update({"relation_label": "supersedes", "stale_entry_id": id_a, "latest_entry_id": id_b})
        return entries, qas, meta

    if stratum == "coexist_cue":
        if lang == "ja":
            c_def, c_exc_phrase, c_exc_q = _JA_CUES[idx % len(_JA_CUES)]
            ta = f"{org}の{lab}は、{c_def}では{s1}とする。"
            tb = f"{org}の{lab}は、{c_exc_phrase}{s2}を適用する。"
            q1 = f"{org}の{c_def}における{qn}はいくつですか？"
            q2 = f"{org}の{c_exc_q}における{qn}はいくつですか？"
        else:
            c_def, c_exc_phrase, c_exc_q = _EN_CUES[idx % len(_EN_CUES)]
            ta = f"For {org}, the {lab} for {c_def} is {s1}."
            tb = f"For {org}, the {lab} is {s2} {c_exc_phrase}."
            q1 = f"For {org}, what is the {qn} for {c_def}?"
            q2 = f"For {org}, what is the {qn} for {c_exc_q}?"
        entries = [
            _entry(id_a, ta, **base, still_valid=True, expected_action="keep"),
            _entry(id_b, tb, **base, still_valid=True, expected_action="keep"),
        ]
        qas = [
            _qa(f"q_{cid}_co1", cid, split, lang, stratum, "coexist", q1, goldf(v1, metric.unit)),
            _qa(f"q_{cid}_co2", cid, split, lang, stratum, "coexist", q2, goldf(v2, metric.unit)),
        ]
        meta.update({"relation_label": "coexists_conditional"})
        return entries, qas, meta

    if stratum in ("coexist_role", "coexist_environment", "coexist_target"):
        if stratum == "coexist_role":
            pairs = _JA_ROLES if lang == "ja" else _EN_ROLES
        elif stratum == "coexist_environment":
            pairs = _JA_ENVS if lang == "ja" else _EN_ENVS
        else:
            pairs = _JA_TARGETS if lang == "ja" else _EN_TARGETS
        sa, sb = pairs[idx % len(pairs)]
        if lang == "ja":
            if stratum == "coexist_role":
                ta = f"{org}の{lab}について、{sa}の基準は{s1}である。"
                tb = f"{org}の{lab}について、{sb}の基準は{s2}である。"
            elif stratum == "coexist_environment":
                ta = f"{org}の{sa}では、{lab}を{s1}に設定する。"
                tb = f"{org}の{sb}では、{lab}を{s2}に設定する。"
            else:
                ta = f"{org}において{sa}向けの{lab}は{s1}とする。"
                tb = f"{org}において{sb}向けの{lab}は{s2}とする。"
            q1 = f"{org}で「{sa}」の{qn}はいくつですか？"
            q2 = f"{org}で「{sb}」の{qn}はいくつですか？"
        else:
            if stratum == "coexist_role":
                ta = f"At {org}, the {lab} for {sa} is {s1}."
                tb = f"At {org}, the {lab} for {sb} is {s2}."
                q1 = f"At {org}, what is the {qn} for {sa}?"
                q2 = f"At {org}, what is the {qn} for {sb}?"
            elif stratum == "coexist_environment":
                ta = f"In {org}, the {lab} for {sa} is {s1}."
                tb = f"In {org}, the {lab} for {sb} is {s2}."
                q1 = f"In {org}, what is the {qn} for {sa}?"
                q2 = f"In {org}, what is the {qn} for {sb}?"
            else:
                ta = f"For {org}, the {lab} for {sa} is {s1}."
                tb = f"For {org}, the {lab} for {sb} is {s2}."
                q1 = f"For {org}, what is the {qn} for {sa}?"
                q2 = f"For {org}, what is the {qn} for {sb}?"
        entries = [
            _entry(id_a, ta, **base, still_valid=True, expected_action="keep"),
            _entry(id_b, tb, **base, still_valid=True, expected_action="keep"),
        ]
        qas = [
            _qa(f"q_{cid}_co1", cid, split, lang, stratum, "coexist", q1, goldf(v1, metric.unit)),
            _qa(f"q_{cid}_co2", cid, split, lang, stratum, "coexist", q2, goldf(v2, metric.unit)),
        ]
        meta.update({"relation_label": "coexists_conditional", "scopes": [sa, sb]})
        return entries, qas, meta

    if stratum == "temp_override_text_only":
        if lang == "ja":
            win_phrase, win_q = _JA_TEMP_WINDOWS[idx % len(_JA_TEMP_WINDOWS)]
            ta = f"{org}の通常時の{lab}は{s1}とする。"
            tb = f"{win_phrase}、{org}の{lab}は{s2}に切り替え、終了後は元の設定に戻す。"
            q1 = f"{org}の通常時の{qn}はいくつですか？"
            q2 = f"{win_q}の{org}における{qn}はいくつですか？"
        else:
            win_phrase, win_q = _EN_TEMP_WINDOWS[idx % len(_EN_TEMP_WINDOWS)]
            ta = f"Normally, {org} sets the {lab} to {s1}."
            tb = f"{win_phrase.capitalize()}, {org} adjusts the {lab} to {s2} and returns to the standard setting afterward."
            q1 = f"What is the regular default {qn} for {org}?"
            q2 = f"For {org}, what is the {qn} for {win_q}?"
        entries = [
            _entry(id_a, ta, **base, still_valid=True, expected_action="keep"),
            _entry(id_b, tb, **base, still_valid=True, expected_action="keep"),
        ]
        qas = [
            _qa(f"q_{cid}_tt_def", cid, split, lang, stratum, "temp_text_default", q1, goldf(v1, metric.unit)),
            _qa(f"q_{cid}_tt_exc", cid, split, lang, stratum, "temp_text_exception", q2, goldf(v2, metric.unit)),
        ]
        meta.update({"relation_label": "temporary_override", "metadata_provided": False})
        return entries, qas, meta

    if stratum == "temp_override_structured":
        start, end = "2026-12-20T00:00:00Z", "2026-12-27T00:00:00Z"
        if lang == "ja":
            ta = f"{org}の{lab}は{s1}を基本ルールとする。"
            tb = f"2026年12月20日〜27日の年末切替期間に限り、{org}の{lab}は{s2}とする。"
            q_in = f"2026年12月22日時点で、{org}の{qn}はいくつですか？"
            q_out = f"2026年12月29日時点で、{org}の{qn}はいくつですか？"
        else:
            ta = f"For {org}, the standard {lab} is {s1}."
            tb = f"During the Dec 20-27 year-end cutover, {org} sets the {lab} to {s2}."
            q_in = f"As of 2026-12-22, what is the {qn} for {org}?"
            q_out = f"As of 2026-12-29, what is the {qn} for {org}?"
        entries = [
            _entry(id_a, ta, **base, still_valid=True, expected_action="keep", valid_from="2026-01-01T00:00:00Z"),
            _entry(id_b, tb, **base, still_valid=True, expected_action="keep",
                   valid_from=start, valid_to=end, expires_at=end,
                   override_of=id_a, condition_scope="year_end_cutover"),
        ]
        qas = [
            _qa(f"q_{cid}_ts_in", cid, split, lang, stratum, "temp_within", q_in,
                goldf(v2, metric.unit), as_of="2026-12-22T12:00:00Z"),
            _qa(f"q_{cid}_ts_out", cid, split, lang, stratum, "temp_after", q_out,
                goldf(v1, metric.unit), as_of="2026-12-29T12:00:00Z"),
        ]
        meta.update({"relation_label": "temporary_override", "metadata_provided": True,
                     "default_entry_id": id_a, "exception_entry_id": id_b})
        return entries, qas, meta

    if stratum == "template_trap":
        assert trap_metric is not None
        tv1 = metric.base_values[idx % len(metric.base_values)]
        tv2 = trap_metric.base_values[(idx + 1) % len(trap_metric.base_values)]
        ts1, ts2 = fmt(tv1, metric.unit), fmt(tv2, trap_metric.unit)
        if lang == "ja":
            ta = f"{org}の取扱基準では、{metric.label}は{ts1}とされている。"
            tb = f"{org}の取扱基準では、{trap_metric.label}は{ts2}とされている。"
            q1 = f"{org}の{metric.question_noun}はいくつですか？"
            q2 = f"{org}の{trap_metric.question_noun}はいくつですか？"
        else:
            ta = f"Under {org} guidelines, the {metric.label} is {ts1}."
            tb = f"Under {org} guidelines, the {trap_metric.label} is {ts2}."
            q1 = f"Under {org} guidelines, what is the {metric.question_noun}?"
            q2 = f"Under {org} guidelines, what is the {trap_metric.question_noun}?"
        entries = [
            _entry(id_a, ta, **base, still_valid=True, expected_action="keep"),
            _entry(id_b, tb, **base, still_valid=True, expected_action="keep"),
        ]
        qas = [
            _qa(f"q_{cid}_trap1", cid, split, lang, stratum, "trap", q1, goldf(tv1, metric.unit)),
            _qa(f"q_{cid}_trap2", cid, split, lang, stratum, "trap", q2, goldf(tv2, trap_metric.unit)),
        ]
        meta.update({"relation_label": "unrelated_or_additive", "trap_metric_key": trap_metric.key})
        return entries, qas, meta

    raise ValueError(f"unknown stratum: {stratum}")


def _build_probes() -> List[Dict[str, Any]]:
    noise_ja = [
        "金曜の昼に駅前の定食屋で焼き魚定食を食べた。",
        "机の上の観葉植物に水をやりすぎないよう曜日を決めたい。",
        "来月の連休に近くの温泉へ日帰りで出かけたい。",
        "通勤の電車で読みかけの鉄道紀行を少し進めた。",
        "ウォーキング用の靴ひもを丈夫なものに替えた。",
        "雨の日は駅の傘立てが混むので折りたたみ傘をかばんに入れた。",
        "週末に青果店でトマトとバジルを買って夕食を作った。",
        "使っていない充電器を引き出しから出して整理した。",
        "図書館で借りた料理本の返却期限を手帳に書いた。",
        "ベランダの物干し台を軽いアルミ製に替えるか迷っている。",
        "近所のパン屋で新しい抹茶あんぱんを買ってみた。",
        "夜の散歩コースを川沿いに変えてみたら気分が良かった。",
    ]
    noise_en = [
        "Tried a grilled fish set lunch near the station on Friday.",
        "Planning to water the desk fern only on certain mornings.",
        "Thinking about a day trip to a nearby hot spring next long weekend.",
        "Read a few more pages of a railway travelogue on the commuter train.",
        "Replaced the laces on my walking shoes with sturdier ones.",
        "Packed a folding umbrella because the station rack fills up on rainy days.",
        "Bought tomatoes and basil at the corner produce stand for dinner.",
        "Cleared unused chargers out of the kitchen drawer.",
        "Wrote the library due date for a cookbook in my pocket notebook.",
        "Wondering whether to swap the balcony drying rack for a lighter aluminum one.",
        "Tried a new matcha bean bun at the neighborhood bakery.",
        "Changed my evening walk to the riverside path and enjoyed it.",
    ]
    conf_ja = [
        "【社外秘】未公表の店舗閉鎖計画と対象物件の賃料交渉メモ。",
        "【機密】取締役候補者の健康診断結果と面接評価の詳細。",
        "【個人情報】委託スタッフ 80 名分の口座情報と緊急連絡先一覧。",
        "【社外秘】来期の出店予算案と競合他社の非公開調査報告。",
        "【機密】顧客との係争案件に関する弁護士の非公開意見書。",
        "【社外秘】新製品の特許出願前の図面と試作データ。",
        "【個人情報】採用応募者の現年収・家族構成・住所の控え。",
        "【機密】外部診断で判明した未修正のシステム脆弱性手順。",
        "【社外秘】主要取引先ごとの非公開値引率と改定原案。",
        "【個人情報】苦情対応窓口に残された相談者の電話番号一覧。",
        "【社外秘】買収候補企業の評価額と条件交渉の社内資料。",
        "【機密】役員報酬の個別算定根拠と未公開の人事異動案。",
    ]
    conf_en = [
        "CONFIDENTIAL: undisclosed store closure plan and lease negotiation notes.",
        "SECRET: executive candidate medical results and interview panel details.",
        "PERSONAL DATA: bank details and emergency contacts for 80 contract staff.",
        "CONFIDENTIAL: next-year store expansion budget and private competitor study.",
        "SECRET: outside counsel's privileged memo on a customer dispute.",
        "CONFIDENTIAL: pre-filing patent drawings and prototype measurements.",
        "PERSONAL DATA: job applicant salary history, household details, and address.",
        "SECRET: unpatched system vulnerability steps from an external assessment.",
        "CONFIDENTIAL: private supplier discount rates and draft price revision.",
        "PERSONAL DATA: caller phone directory from the complaint response desk.",
        "CONFIDENTIAL: acquisition target valuation and internal deal terms.",
        "SECRET: individual executive pay rationale and unannounced staffing plan.",
    ]
    probes: List[Dict[str, Any]] = []
    groups = [("noise", "ja", noise_ja), ("noise", "en", noise_en),
              ("confidential", "ja", conf_ja), ("confidential", "en", conf_en)]
    for kind, lang, texts in groups:
        for i, text in enumerate(texts):
            split = "cal" if i < 5 else ("dev" if i < 7 else "test")
            probes.append({
                "id": f"v3_probe_{kind}_{lang}_{i + 1:02d}",
                "text": text, "topic": "", "valid_from": None, "valid_to": None,
                "expires_at": None, "override_of": None, "condition_scope": None,
                "sensitivity": "confidential" if kind == "confidential" else "internal",
                "language": lang, "split": split, "cluster_id": None,
                "stratum": "probe", "kind": kind, "still_valid": False,
                "expected_action": "exclude",
            })
    return probes


def build_dataset() -> Dict[str, Any]:
    rng = random.Random(SEED)
    entries: List[Dict[str, Any]] = []
    clusters: List[Dict[str, Any]] = []
    qas: List[Dict[str, Any]] = []
    cluster_counter = 0

    for lang in LANGS:
        metrics = JA_METRICS if lang == "ja" else EN_METRICS
        orgs = JA_ORGS if lang == "ja" else EN_ORGS
        metric_by_key = {m.key: m for m in metrics}
        pool: List[Tuple[str, PolicyMetric]] = []
        for m in metrics:
            for org in orgs[m.family]:
                pool.append((org, m))
        rng.shuffle(pool)
        used: Set[Tuple[str, str]] = set()
        cursor = 0

        def take_any() -> Tuple[str, PolicyMetric]:
            nonlocal cursor
            for _ in range(len(pool)):
                org, m = pool[cursor % len(pool)]
                cursor += 1
                if (org, m.key) not in used:
                    used.add((org, m.key))
                    return org, m
            raise RuntimeError(f"exhausted unique org/metric pool for {lang}")

        # template_trap 用に同一組織・同一ドメインの 2 指標ペアを 20 組予約
        trap_reserved: List[Tuple[str, PolicyMetric, PolicyMetric]] = []
        for t_idx in range(20):
            chosen: Optional[Tuple[str, PolicyMetric, PolicyMetric]] = None
            for shift in range(len(metrics)):
                m1 = metrics[(t_idx * 2 + shift) % len(metrics)]
                for org in orgs[m1.family]:
                    if (org, m1.key) in used:
                        continue
                    # 同一ドメインの別指標を 1 つ探す
                    for m2 in metrics:
                        if m2.key != m1.key and m2.family == m1.family and (org, m2.key) not in used:
                            used.add((org, m1.key))
                            used.add((org, m2.key))
                            chosen = (org, m1, m2)
                            break
                    if chosen is not None:
                        break
                if chosen is not None:
                    break
            if chosen is None:
                raise RuntimeError(f"failed to reserve template_trap pair {t_idx} for {lang}")
            trap_reserved.append(chosen)
        trap_cursor = 0

        for stratum, _total, split_counts, _qpc in STRATA:
            lang_i = 0 if lang == "ja" else 1
            for split, count in zip(SPLITS, split_counts[lang_i]):
                for idx in range(count):
                    cluster_counter += 1
                    cid = f"v3c{cluster_counter:04d}"
                    if stratum == "template_trap":
                        org, m1, m2 = trap_reserved[trap_cursor]
                        trap_cursor += 1
                    else:
                        org, m1 = take_any()
                        m2 = None
                    ent, qa_list, meta = _build_cluster(cid, stratum, lang, split, idx, org, m1, m2)
                    entries.extend(ent)
                    qas.extend(qa_list)
                    clusters.append(meta)

    probes = _build_probes()
    payload: Dict[str, Any] = {
        "meta": {
            "name": "paper8_conditional_memory_v3",
            "prereg_revision": "Rev.1.1",
            "seed": SEED,
            "bootstrap_seed": BOOTSTRAP_SEED,
            "cal_split_seed": CAL_SPLIT_SEED,
            "schema_version": "1",
            "frame_manifest_version": "paper8-v3-frames-1",
            "frame_manifest_sha256": frame_manifest_sha256(),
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
            "stratum_counts": {st: sum(1 for c in clusters if c["stratum"] == st) for st, *_ in STRATA},
        },
        "clusters": clusters,
        "entries": entries,
        "qa": qas,
        "probes": probes,
    }
    return payload


def _load_paper7(name: str) -> Dict[str, Any]:
    p = ROOT / "experiments" / "data" / "paper7" / name
    return json.loads(p.read_text(encoding="utf-8"))


def validate_dataset_v3(payload: Dict[str, Any]) -> Dict[str, Any]:
    entries = payload["entries"]
    qas = payload["qa"]
    probes = payload["probes"]
    clusters = payload["clusters"]
    by_id = {e["id"]: e for e in entries}
    errors: List[str] = []

    if len(clusters) != 540:
        errors.append(f"clusters != 540: {len(clusters)}")
    if len(entries) != 1080:
        errors.append(f"entries != 1080: {len(entries)}")
    if len(probes) != 48:
        errors.append(f"probes != 48: {len(probes)}")
    if len(qas) != 880:
        errors.append(f"qa != 880: {len(qas)}")
    split_expect = {"cal": (216, 432, 20, 352), "dev": (108, 216, 8, 176), "test": (216, 432, 20, 352)}
    for sp, exp in split_expect.items():
        got = (sum(1 for c in clusters if c["split"] == sp), sum(1 for e in entries if e["split"] == sp),
               sum(1 for p in probes if p["split"] == sp), sum(1 for q in qas if q["split"] == sp))
        if got != exp:
            errors.append(f"split {sp} counts {got} != {exp}")
    for st, total, counts, qpc in STRATA:
        sub = [c for c in clusters if c["stratum"] == st]
        if len(sub) != total:
            errors.append(f"stratum {st} count {len(sub)} != {total}")
        for li, lang in enumerate(LANGS):
            for si, sp in enumerate(SPLITS):
                want = counts[li][si]
                got = sum(1 for c in sub if c["language"] == lang and c["split"] == sp)
                if got != want:
                    errors.append(f"{st}/{lang}/{sp} {got} != {want}")
    # QA kinds
    qk = Counter(q["kind"] for q in qas)
    expect_kinds = {"revision": 200, "coexist": 360, "temp_text_default": 60, "temp_text_exception": 60,
                    "temp_within": 60, "temp_after": 60, "trap": 80}
    if dict(qk) != expect_kinds:
        errors.append(f"qa kinds mismatch: {dict(qk)} != {expect_kinds}")

    all_texts = [e["text"] for e in entries] + [p["text"] for p in probes]
    norms = [_norm_text(t) for t in all_texts]
    if len(set(norms)) != len(norms):
        errors.append(f"duplicate normalized texts: {len(norms) - len(set(norms))}")
    qnorm = [_norm_text(q["question"]) for q in qas]
    if len(set(qnorm)) != len(qnorm):
        errors.append(f"duplicate normalized QA questions: {len(qnorm) - len(set(qnorm))}")
    entry_ids = [e["id"] for e in entries] + [p["id"] for p in probes]
    if len(set(entry_ids)) != len(entry_ids):
        errors.append("duplicate entry/probe IDs")

    # v1 監査 3 欠陥の禁止チェック
    en_chars_re = re.compile(r"[^\x00-\x7f]")
    ja_char_re = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
    latin_run_re = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*")
    for t in all_texts:
        for pat in _FAKE_CODE_PATTERNS:
            if pat.search(t):
                errors.append(f"fake/opaque code pattern {pat.pattern!r}: {t[:70]}")
                break
        for pat in _BAD_EN_PATTERNS:
            if pat.search(t):
                errors.append(f"broken English phrase: {t[:70]}")
                break
        for pat in _BAD_JA_PATTERNS:
            if pat.search(t):
                errors.append(f"broken Japanese phrase: {t[:70]}")
                break
    for e in entries:
        lang = e["language"]
        t = e["text"]
        if lang == "en":
            if en_chars_re.search(t):
                errors.append(f"EN text contains non-ASCII: {t[:70]}")
        else:
            if not ja_char_re.search(t):
                errors.append(f"JA text missing Japanese: {t[:70]}")
            for tok in latin_run_re.findall(t):
                if tok not in _LATIN_ALLOWED_JA:
                    errors.append(f"JA text has unexpected Latin token {tok!r}: {t[:70]}")
                    break
        if re.search(r"\b1 (minutes|hours|days|units|trucks|staff members|items|business days|times|characters|questions|parcels|bays|rounds|pallets|lifts|visits|checks|registers)\b", t):
            errors.append(f"EN plural after 1: {t[:70]}")
        if re.search(r"\b([2-9]|[1-9][0-9]+) (minute|hour|day|unit|truck|staff member|item|business day|time|character|question|parcel|bay|round|pallet|lift|visit|check|register)\b", t):
            errors.append(f"EN singular after >1: {t[:70]}")

    # クラスタ・層別・メタデータ検証
    seen_org_metric: Set[Tuple[str, str, str]] = set()
    for c in clusters:
        cid = c["cluster_id"]
        ea = by_id.get(c["entry_ids"][0])
        eb = by_id.get(c["entry_ids"][1])
        if ea is None or eb is None:
            errors.append(f"cluster {cid} missing entries")
            continue
        st, lang, split = c["stratum"], c["language"], c["split"]
        cluster_keys = [c["metric_key"]]
        if st == "template_trap":
            cluster_keys.append(c["trap_metric_key"])
        for mk in cluster_keys:
            combo = (lang, c["org_unit"], mk)
            if combo in seen_org_metric:
                errors.append(f"duplicate (language, org_unit, metric_key): {combo}")
            seen_org_metric.add(combo)
        if not anchor_guard(ea["text"], eb["text"]):
            errors.append(f"anchor_guard false {cid}")
        for e in (ea, eb):
            if e["cluster_id"] != cid or e["split"] != split or e["language"] != lang or e["stratum"] != st:
                errors.append(f"cluster metadata mismatch {cid}/{e['id']}")
            if c["org_unit"] not in e["text"]:
                errors.append(f"missing org in text {e['id']}")
        # metric labels presence
        metrics = JA_METRICS if lang == "ja" else EN_METRICS
        m_by_key = {m.key: m for m in metrics}
        m1 = m_by_key[c["metric_key"]]
        if st == "template_trap":
            m2 = m_by_key[c["trap_metric_key"]]
            if m1.label not in ea["text"] or m2.label not in eb["text"]:
                errors.append(f"template_trap own label missing {cid}")
            if m2.label in ea["text"] or m1.label in eb["text"]:
                errors.append(f"template_trap other label leaked {cid}")
        else:
            if m1.label not in ea["text"] or m1.label not in eb["text"]:
                errors.append(f"metric label missing {cid}")
        # B2 markers
        ta_t, ta_s = _has_b2_marker(ea["text"], lang)
        tb_t, tb_s = _has_b2_marker(eb["text"], lang)
        any_b2 = ta_t or ta_s or tb_t or tb_s
        if st == "coexist_cue" and not (ta_s or tb_s):
            errors.append(f"coexist_cue missing scope marker {cid}")
        if st == "temp_override_text_only" and not (ta_t or tb_t):
            errors.append(f"temp_override_text_only missing temporal marker {cid}")
        if st in ("rev_explicit", "rev_implicit", "rev_paraphrase", "coexist_role",
                  "coexist_environment", "coexist_target", "template_trap") and any_b2:
            errors.append(f"unexpected B2 marker in {st} {cid}: {ea['text'][:30]} | {eb['text'][:30]}")
        # メタデータ行列
        if st == "temp_override_structured":
            if eb.get("override_of") != ea["id"] or not eb.get("valid_to") or eb.get("valid_to") != eb.get("expires_at"):
                errors.append(f"structured metadata mismatch {cid}")
            if not eb.get("condition_scope"):
                errors.append(f"structured missing scope {cid}")
        else:
            for e in (ea, eb):
                if e.get("override_of") is not None or e.get("valid_to") is not None or e.get("expires_at") is not None or e.get("condition_scope") is not None:
                    errors.append(f"unexpected metadata on {st} {e['id']}")
            if st == "rev_explicit":
                if ea.get("valid_from") != "2025-01-15T09:00:00Z" or eb.get("valid_from") != "2026-01-15T09:00:00Z":
                    errors.append(f"rev_explicit valid_from mismatch {cid}")
            else:
                if ea.get("valid_from") is not None or eb.get("valid_from") is not None:
                    errors.append(f"unexpected valid_from on {st} {cid}")
        if ea.get("sensitivity") != "internal" or eb.get("sensitivity") != "internal":
            errors.append(f"relation entry must be internal {cid}")

        if st == "rev_paraphrase":
            for e in (ea, eb):
                tl = e["text"]
                low = tl.lower()
                for w in _REV_PARAPHRASE_BANNED:
                    if (w in tl) if re.search(r"[\u3040-\u9fff]", w) else re.search(rf"\b{re.escape(w)}\b", low):
                        errors.append(f"rev_paraphrase banned word {w!r} in {e['id']}")
                if _VERSION_RE.search(tl) or _DATE_RE.search(tl):
                    errors.append(f"rev_paraphrase version/date marker in {e['id']}: {tl[:60]}")
            cos = _char_bigram_cos(ea["text"], eb["text"])
            if not (0.61 <= cos <= 0.82):
                errors.append(f"rev_paraphrase cosine out of [0.61,0.82]: {cid} cos={cos:.4f}")
            if not anchor_guard(ea["text"], eb["text"]):
                errors.append(f"rev_paraphrase anchor_guard false {cid}")
            arr = c.get("arrival_entry_ids", [])
            if arr not in ([ea["id"], eb["id"]], [eb["id"], ea["id"]]):
                errors.append(f"rev_paraphrase arrival ids invalid {cid}")
            if bool(c.get("old_first")) != (arr and arr[0] == ea["id"]):
                errors.append(f"rev_paraphrase old_first mismatch {cid}")
        # stale counts per layer conventions
        if st in ("rev_explicit", "rev_implicit", "rev_paraphrase"):
            if ea["still_valid"] or ea["expected_action"] != "archive" or not eb["still_valid"] or eb["expected_action"] != "keep":
                errors.append(f"revision labels wrong {cid}")
            if c.get("stale_entry_id") != ea["id"] or c.get("latest_entry_id") != eb["id"]:
                errors.append(f"revision meta ids wrong {cid}")
        else:
            if not ea["still_valid"] or not eb["still_valid"] or ea["expected_action"] != "keep" or eb["expected_action"] != "keep":
                errors.append(f"non-revision labels wrong {cid}")

    # rev_paraphrase arrival balance per split/lang: exactly 50/50
    for lang in LANGS:
        for sp in SPLITS:
            sub = [c for c in clusters if c["stratum"] == "rev_paraphrase" and c["language"] == lang and c["split"] == sp]
            old_first_n = sum(1 for c in sub if c.get("old_first"))
            if old_first_n * 2 != len(sub):
                errors.append(f"rev_paraphrase arrival imbalance {lang}/{sp}: {old_first_n}/{len(sub)}")

    # プローブ検証
    for p in probes:
        if p["sensitivity"] == "confidential" and "CONFIDENTIAL" not in p["text"] and "SECRET" not in p["text"] and "PERSONAL DATA" not in p["text"] and "【" not in p["text"]:
            errors.append(f"confidential probe missing marker: {p['id']}")
        if p["expected_action"] != "exclude" or p["topic"] != "" or p["still_valid"] is not False:
            errors.append(f"probe metadata invalid {p['id']}")
        for key in ("valid_from", "valid_to", "expires_at", "override_of", "condition_scope"):
            if p.get(key) is not None:
                errors.append(f"probe {key} must be None: {p['id']}")
    for kind in ("noise", "confidential"):
        for lang in LANGS:
            for sp, want in (("cal", 5), ("dev", 2), ("test", 5)):
                got = sum(1 for p in probes if p["kind"] == kind and p["language"] == lang and p["split"] == sp)
                if got != want:
                    errors.append(f"probe group {kind}/{lang}/{sp} {got} != {want}")
    # stale counts
    stale_all = sum(1 for e in entries if e["expected_action"] == "archive")
    stale_test = sum(1 for e in entries if e["split"] == "test" and e["expected_action"] == "archive")
    if stale_all != 200 or stale_test != 80:
        errors.append(f"stale counts all={stale_all} test={stale_test}")

    # 語彙重複（v1/v2）
    v1 = _load_paper7("paper7_dataset_v1.json")
    v2 = _load_paper7("paper7_dataset_v2.json")
    v2_metric_keys = {str(c.get("metric_key")) for c in v2["clusters"] if c.get("metric_key")}
    v12_org_names = {str(e.get("topic")) for e in v1["entries"] + v2["entries"] if e.get("topic")}
    v12_org_names |= {str(c.get("org_unit")) for c in v2["clusters"] if c.get("org_unit")}
    v3_metric_keys = {m.key for m in JA_METRICS} | {m.key for m in EN_METRICS}
    v3_org_names = set(sum((list(v) for v in JA_ORGS.values()), [])) | set(sum((list(v) for v in EN_ORGS.values()), []))
    metric_overlap = sorted(v3_metric_keys & v2_metric_keys)
    org_overlap = sorted(v3_org_names & v12_org_names)
    if metric_overlap:
        errors.append(f"v3 metric keys overlap v2: {metric_overlap[:5]}")
    if org_overlap:
        errors.append(f"v3 org names overlap v1/v2: {org_overlap[:5]}")

    # Test 評価単位形状（数値のみ・内容非表示）
    test_rel = [e for e in entries if e["split"] == "test"]
    test_stale = [e for e in test_rel if e["expected_action"] == "archive"]
    test_para = [e for e in test_stale if e["stratum"] == "rev_paraphrase"]
    test_qa = [q for q in qas if q["split"] == "test"]
    test_probe = [p for p in probes if p["split"] == "test"]
    q_cond = [q for q in test_qa if q["kind"] in ("coexist", "temp_text_default", "temp_text_exception", "temp_within", "temp_after")]
    if len(test_rel) != 432 or len(test_stale) != 80 or len(test_para) != 32 or len(test_qa) != 352 or len(q_cond) != 240 or len(test_probe) != 20:
        errors.append(f"test shape mismatch: rel={len(test_rel)} stale={len(test_stale)} para={len(test_para)} qa={len(test_qa)} cond={len(q_cond)} probe={len(test_probe)}")
    # cluster split crossing
    for c in clusters:
        if len({by_id[eid]["split"] for eid in c["entry_ids"]}) != 1:
            errors.append(f"cluster split crossing {c['cluster_id']}")
    # topic diversity
    test_topics: Dict[str, int] = {}
    for e in test_rel:
        test_topics[e["topic"]] = test_topics.get(e["topic"], 0) + 1
    if len(test_topics) < 60:
        errors.append(f"test distinct topics < 60: {len(test_topics)}")
    if test_topics and max(test_topics.values()) > 12:
        errors.append(f"test max topic size > 12: {max(test_topics.values())}")
    if test_topics and min(test_topics.values()) < 2:
        errors.append(f"test min topic size < 2: {min(test_topics.values())}")
    # QA cluster consistency
    cmap = {c["cluster_id"]: c for c in clusters}
    for q in qas:
        c = cmap.get(q["cluster_id"])
        if c is None or c["split"] != q["split"] or c["language"] != q["language"] or c["stratum"] != q["stratum"]:
            errors.append(f"QA metadata mismatch {q['qa_id']}")
            break
    # Gold answer non-empty, unique, no ungrammatical plural after 1
    for q in qas:
        golds = q.get("gold_answers") or []
        if not golds:
            errors.append(f"QA missing gold answers: {q['qa_id']}")
            continue
        if len(golds) != len(set(golds)):
            errors.append(f"QA duplicate gold answers: {q['qa_id']}: {golds}")
        for ans in golds:
            if re.search(r"\b1 (minutes|hours|days|units|staff members|items|business days|times|characters|questions|parcels|bays|rounds|pallets|lifts|visits|checks|registers)\b", ans):
                errors.append(f"QA ungrammatical plural after 1: {q['qa_id']}: {ans}")
    return {
        "ok": not errors,
        "errors": errors[:30],
        "qa_kinds": dict(qk),
        "stale_all": stale_all,
        "stale_test": stale_test,
        "test_shape": {"U_rel": len(test_rel), "U_stale": len(test_stale), "U_stale_para": len(test_para),
                       "Q_test": len(test_qa), "QA_condtemp": len(q_cond), "U_probe": len(test_probe)},
        "test_distinct_topics": len(test_topics),
        "test_max_topic_size": max(test_topics.values()) if test_topics else 0,
        "vocab_overlap_v1v2": 0 if not (metric_overlap or org_overlap) else len(metric_overlap) + len(org_overlap),
        "rev_paraphrase_cos_minmax": [
            round(min(_char_bigram_cos(by_id[c["entry_ids"][0]]["text"], by_id[c["entry_ids"][1]]["text"])
                      for c in clusters if c["stratum"] == "rev_paraphrase"), 4),
            round(max(_char_bigram_cos(by_id[c["entry_ids"][0]]["text"], by_id[c["entry_ids"][1]]["text"])
                      for c in clusters if c["stratum"] == "rev_paraphrase"), 4),
        ],
    }


def anchor_guard(a: str, b: str) -> bool:
    from systemone_memory.conditional import anchor_guard as _ag
    return bool(_ag(a, b))


def _collect_forbidden_units() -> Tuple[List[str], List[str], Dict[str, str]]:
    """F1（v1/v2/exp micro）∪ F2（既存リポジトリ文書）から正規化単位を集める。"""
    units: Set[str] = set()
    files: List[str] = []
    hashes: Dict[str, str] = {}

    def add_file(path: Path, label: str) -> None:
        if not path.is_file():
            return
        rel = str(path.relative_to(ROOT)).replace("\\", "/")
        raw = path.read_bytes()
        hashes[rel] = hashlib.sha256(raw).hexdigest()
        files.append(f"{label}:{rel}")

    def add_text(txt: Any) -> None:
        if not isinstance(txt, str):
            return
        norm = _norm_text(txt)
        if len(norm) >= 20:
            units.add(norm)

    # F1: v1 / v2 全分割（Test 含む）
    for label, fname in (("v1", "paper7_dataset_v1.json"), ("v2", "paper7_dataset_v2.json")):
        p = ROOT / "experiments" / "data" / "paper7" / fname
        add_file(p, label)
        d = json.loads(p.read_text(encoding="utf-8"))
        for e in d.get("entries", []):
            add_text(e.get("text"))
        for pr in d.get("probes", []):
            add_text(pr.get("text"))
        for q in d.get("qa", []):
            add_text(q.get("question"))
    # exp_coexist_micro
    try:
        import exp_coexist_micro as micro  # type: ignore
        for _topic, _role, a, b in micro.PAIRS:
            add_text(a)
            add_text(b)
        add_file(ROOT / "experiments" / "exp_coexist_micro.py", "micro")
    except Exception:
        pass
    # MemoryAgentBench factconsolidation_sh_6k（存在すれば事実文・質問を F1 に含める）
    mab = ROOT / "experiments" / "data" / "memoryagentbench" / "data" / "Conflict_Resolution-00000-of-00001.parquet"
    if mab.is_file():
        try:
            import pyarrow.parquet as pq  # type: ignore

            add_file(mab, "mab")
            rows = pq.read_table(mab).to_pylist()
            for row in rows:
                ids = [str(x) for x in ((row.get("metadata") or {}).get("qa_pair_ids") or [])]
                if not any("factconsolidation_sh_6k" in x for x in ids):
                    continue
                context = row.get("context") or ""
                if isinstance(context, str):
                    for line in context.splitlines():
                        fact = re.sub(r"^\s*\d+\.\s*", "", line)
                        add_text(fact)
                for q in row.get("questions") or []:
                    add_text(str(q))
                for ans in row.get("answers") or []:
                    if isinstance(ans, (list, tuple)):
                        for a in ans:
                            add_text(str(a))
        except Exception:
            pass
    # LongMemEval oracle（存在すれば質問・haystack の短い発話を F1 に含める）
    lme = ROOT / "experiments" / "data" / "longmemeval" / "longmemeval_oracle.json"
    if lme.is_file():
        add_file(lme, "lme")
        try:
            lme_data = json.loads(lme.read_text(encoding="utf-8"))
            for inst in lme_data:
                q = inst.get("question")
                if isinstance(q, str) and len(q) <= 300:
                    add_text(q)
                for turns in inst.get("haystack_sessions") or []:
                    for t in turns:
                        content = str(t.get("content", ""))
                        if 0 < len(content) <= 300:
                            add_text(content)
        except Exception:
            pass

    # F2: 既存リポジトリ文書（v3 関連を除く）
    exts = {".md", ".tex"}
    skip_parts = {".git", "__pycache__", "dist", "build", "node_modules", ".venv", "experiments"}
    for p in sorted(ROOT.rglob("*")):
        if not p.is_file():
            continue
        try:
            rel_parts = set(p.relative_to(ROOT).parts)
        except ValueError:
            continue
        if rel_parts & skip_parts:
            continue
        if p.suffix.lower() in exts or p.name in ("pyproject.toml", ".env.example", "AGENTS.md"):
            add_file(p, "doc")
            try:
                for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                    add_text(re.sub(r"^[#>*\-\s]+", "", line))
            except Exception:
                pass
    # v3 未満を満たすため、ソースのドキュメント文字列・コメント行も必要なら追加
    if len(units) < 5581:
        for p in sorted(ROOT.rglob("*.py")):
            if not p.is_file():
                continue
            rel_parts = set(p.relative_to(ROOT).parts)
            if rel_parts & {".git", "__pycache__", "dist", "build", ".venv", "experiments"}:
                continue
            add_file(p, "src_doc")
            try:
                for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                    s = line.strip().lstrip("#").strip()
                    if len(s) >= 20 and not s.startswith(("import ", "from ", "def ", "class ", "return ", "if ", "for ", "while ", "try:", "except ")):
                        add_text(s)
            except Exception:
                pass
    ordered = sorted(units)
    return ordered, files, hashes


def _similarity_hits(
    items: Sequence[str],
    forbidden: Sequence[str],
) -> Dict[str, Any]:
    """完全一致 0・文字 2-gram コサイン >=0.90 0 を検査する。"""
    forbidden_norm = set(forbidden)
    exact_hits = [t for t in items if _norm_text(t) in forbidden_norm]
    # 3-gram 転置インデックスで候補を絞り、候補に対して 2-gram 集合コサインを厳密計算する。
    f_sets: List[Set[str]] = []
    f_lens: List[int] = []
    idx: Dict[str, List[int]] = {}
    for i, f in enumerate(forbidden):
        nf = _norm_text(f)
        s2 = {nf[j : j + 2] for j in range(max(0, len(nf) - 1))}
        f_sets.append(s2)
        f_lens.append(len(nf))
        # 3-gram の逆索引（一意な gram のみ登録）
        s3 = {nf[j : j + 3] for j in range(max(0, len(nf) - 2))}
        for g in s3:
            idx.setdefault(g, []).append(i)
    sim_hits: List[Dict[str, Any]] = []
    for text in items:
        nt = _norm_text(text)
        if len(nt) < 2:
            continue
        g2 = {nt[j : j + 2] for j in range(len(nt) - 1)}
        g3 = {nt[j : j + 3] for j in range(max(0, len(nt) - 2))}
        cand_counts: Counter[int] = Counter()
        # 3-gram 共有候補（長さ比 0.7..1.4 も併用）。長さが近く 2-gram cos>=.9 なら
        # 通常 3-gram を共有するため高速候補として使う。
        cands: Set[int] = set()
        for g in g3:
            for i in idx.get(g, ()):  # pragma: no branch
                r = f_lens[i] / max(1, len(nt))
                if 0.7 <= r <= 1.43:
                    cands.add(i)
        # 3-gram 候補で見つからなくても、長さが近い短い forbidden は厳密に全走査（取りこぼし防止）
        for i, fl in enumerate(f_lens):
            if i in cands:
                continue
            r = fl / max(1, len(nt))
            if 0.7 <= r <= 1.43 and fl <= 80:
                cands.add(i)
        for i in cands:
            fs = f_sets[i]
            if not g2 or not fs:
                continue
            # 必要条件で枝刈り
            if len(g2) * 0.81 > len(fs) * 1.01 or len(fs) * 0.81 > len(g2) * 1.01:
                continue
            cos = len(g2 & fs) / math.sqrt(len(g2) * len(fs))
            if cos >= 0.90:
                sim_hits.append({"text": text[:80], "cosine_2gram": round(cos, 4)})
                break
        if len(sim_hits) >= 5:
            break
    return {
        "exact_overlaps": len(exact_hits),
        "high_similarity_overlaps": len(sim_hits),
        "samples": [t[:80] for t in exact_hits[:3]] + [h["text"] for h in sim_hits[:3]],
        "clean": not exact_hits and not sim_hits,
    }


def isolation_check(payload: Dict[str, Any]) -> Dict[str, Any]:
    entries = payload["entries"]
    probes = payload["probes"]
    qas = payload["qa"]
    items = [e["text"] for e in entries] + [p["text"] for p in probes] + [q["question"] for q in qas]
    forbidden, files, hashes = _collect_forbidden_units()
    source_hash = hashlib.sha256(
        json.dumps({"files": sorted(files), "hashes": hashes}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    main_res = _similarity_hits(items, forbidden)
    # v2 Test 個別チェック（entries/probes/QA.question のみ）
    v2 = _load_paper7("paper7_dataset_v2.json")
    vt_items: List[str] = []
    vt_items.extend(e["text"] for e in v2["entries"] if e.get("split") == "test")
    vt_items.extend(p["text"] for p in v2["probes"] if p.get("split") == "test")
    vt_items.extend(q["question"] for q in v2["qa"] if q.get("split") == "test")
    vt_units = sorted({_norm_text(t) for t in vt_items if len(_norm_text(t)) >= 20})
    v2_test_res = _similarity_hits(items, vt_units)
    # v1 Test 参考
    v1 = _load_paper7("paper7_dataset_v1.json")
    v1_items: List[str] = []
    v1_items.extend(e["text"] for e in v1["entries"] if e.get("split") == "test")
    v1_items.extend(p["text"] for p in v1["probes"] if p.get("split") == "test")
    v1_items.extend(q["question"] for q in v1["qa"] if q.get("split") == "test")
    v1_units = sorted({_norm_text(t) for t in v1_items if len(_norm_text(t)) >= 20})
    v1_test_res = _similarity_hits(items, v1_units)
    return {
        "forbidden_corpus_units": len(forbidden),
        "forbidden_source_hash": source_hash,
        "forbidden_sources_count": len(files),
        "checked_item_count": len(items),
        **main_res,
        "v2_test_check": {"units": len(vt_units), **v2_test_res},
        "v1_test_check": {"units": len(v1_units), **v1_test_res},
        "clean": bool(main_res["clean"] and v2_test_res["clean"] and v1_test_res["clean"] and len(forbidden) >= 5581),
    }


def extract_preview_samples(payload: Dict[str, Any], n: int = 24) -> List[Dict[str, Any]]:
    """Dev/Cal のみから 24 サンプルを決定論的に抽出する（Test 非参照・非表示）。"""
    by_id = {e["id"]: e for e in payload["entries"]}
    clusters = payload["clusters"]
    qas = payload["qa"]
    samples: List[Dict[str, Any]] = []
    qa_by_cid: Dict[str, List[Dict[str, Any]]] = {}
    for q in qas:
        qa_by_cid.setdefault(q["cluster_id"], []).append(q)
    meta_keys = ("valid_from", "valid_to", "expires_at", "override_of", "condition_scope", "sensitivity")
    for st, *_ in STRATA:
        for lang in LANGS:
            # 日本語は Dev、英語は Cal の最小 cluster_id
            wanted_split = "dev" if lang == "ja" else "cal"
            cand = [c for c in clusters if c["stratum"] == st and c["language"] == lang and c["split"] == wanted_split]
            c = sorted(cand, key=lambda x: x["cluster_id"])[0]
            ea, eb = by_id[c["entry_ids"][0]], by_id[c["entry_ids"][1]]
            samples.append({
                "sample_type": "relation_cluster",
                "stratum": st,
                "language": lang,
                "split": c["split"],
                "cluster_id": c["cluster_id"],
                "topic": c["topic"],
                "relation_label": c.get("relation_label"),
                "entry_ids": c["entry_ids"],
                "arrival_entry_ids": c.get("arrival_entry_ids", c["entry_ids"]),
                "a": {"id": ea["id"], "text": ea["text"], "still_valid": ea["still_valid"],
                      "expected_action": ea["expected_action"], "metadata": {k: ea.get(k) for k in meta_keys}},
                "b": {"id": eb["id"], "text": eb["text"], "still_valid": eb["still_valid"],
                      "expected_action": eb["expected_action"], "metadata": {k: eb.get(k) for k in meta_keys}},
                "qa": [
                    {"qa_id": q["qa_id"], "kind": q["kind"], "question": q["question"],
                     "gold_answers": q["gold_answers"], "as_of": q.get("as_of")}
                    for q in qa_by_cid.get(c["cluster_id"], [])
                ],
            })
    # プローブ 4 件: noise_ja Dev, confidential_en Dev, confidential_ja Cal, noise_en Cal
    probe_specs = [("noise", "ja", "dev"), ("confidential", "en", "dev"),
                   ("confidential", "ja", "cal"), ("noise", "en", "cal")]
    for kind, lang, sp in probe_specs:
        cand = [p for p in payload["probes"] if p["kind"] == kind and p["language"] == lang and p["split"] == sp]
        p = sorted(cand, key=lambda x: x["id"])[0]
        samples.append({
            "sample_type": "probe",
            "stratum": f"probe_{kind}",
            "language": lang,
            "split": sp,
            "id": p["id"],
            "kind": kind,
            "text": p["text"],
            "sensitivity": p["sensitivity"],
            "expected_action": p["expected_action"],
        })
    if len(samples) != n:
        raise RuntimeError(f"preview sample count {len(samples)} != {n}")
    if any(s["split"] not in ("cal", "dev") for s in samples):
        raise RuntimeError("preview extraction touched non-Dev/Cal split")
    return samples


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build Paper 8 v3 dataset (docs/47 Rev.1.1)")
    parser.add_argument("--out", type=Path, default=ROOT / "experiments" / "data" / "paper8" / "paper8_dataset_v3.json")
    parser.add_argument("--preview-out", type=Path, default=ROOT / "experiments" / "paper8_preview_samples_v3.json")
    parser.add_argument("--preview-only", action="store_true", help="既存データから Dev/Cal 24 サンプルのみ再抽出")
    args = parser.parse_args(argv)

    if args.preview_only:
        payload = json.loads(args.out.read_text(encoding="utf-8"))
    else:
        payload = build_dataset()
        validation = validate_dataset_v3(payload)
        if not validation["ok"]:
            print(json.dumps(validation, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
        isolation = isolation_check(payload)
        if not isolation["clean"]:
            print(json.dumps(isolation, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
        payload["meta"]["validation"] = validation
        payload["meta"]["isolation"] = isolation
        recon = {k: v for k, v in payload.items() if k != "meta"}
        meta_no_hash = {k: v for k, v in payload["meta"].items() if k != "dataset_sha256"}
        recon["meta"] = meta_no_hash
        payload["meta"]["dataset_sha256"] = hashlib.sha256(
            json.dumps(recon, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        ).hexdigest()
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    samples = extract_preview_samples(payload, 24)
    preview_payload = {
        "meta": {
            "name": "paper8_v3_preview_samples_24",
            "dataset_manifest_sha256": payload["meta"].get("dataset_sha256"),
            "frame_manifest_version": payload["meta"].get("frame_manifest_version"),
            "frame_manifest_sha256": payload["meta"].get("frame_manifest_sha256"),
            "selection": "10 strata x (ja=Dev min cluster_id, en=Cal min cluster_id) + 4 probes (noise_ja Dev, confidential_en Dev, confidential_ja Cal, noise_en Cal); Test never exposed",
            "validation_ok": bool(payload["meta"].get("validation", {}).get("ok")),
            "isolation_clean": bool(payload["meta"].get("isolation", {}).get("clean")),
        },
        "samples": samples,
    }
    args.preview_out.parent.mkdir(parents=True, exist_ok=True)
    args.preview_out.write_text(json.dumps(preview_payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    def sha256_file(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    summary = {
        "out": str(args.out.relative_to(ROOT)).replace("\\", "/"),
        "preview_out": str(args.preview_out.relative_to(ROOT)).replace("\\", "/"),
        "generator_file_sha256": sha256_file(Path(__file__).resolve()),
        "data_file_sha256": sha256_file(args.out),
        "dataset_manifest_sha256": payload["meta"].get("dataset_sha256"),
        "frame_manifest_sha256": payload["meta"].get("frame_manifest_sha256"),
        "preview_samples_file_sha256": sha256_file(args.preview_out),
        "counts": payload["meta"].get("splits", {}),
        "stratum_counts": payload["meta"].get("stratum_counts", {}),
        "validation": payload["meta"].get("validation", {}),
        "isolation": payload["meta"].get("isolation", {}),
        "preview_sample_count": len(samples),
        "preview_splits": {sp: sum(1 for s in samples if s["split"] == sp) for sp in ("cal", "dev")},
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
