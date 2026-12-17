# -*- coding: utf-8 -*-
"""Paper 4 Stage 3: 本実験用合成マルチモーダルデータ生成器（Stage 0 と完全分離）。

- 主データ N=200（校正 100 / テスト 100）: 添付 PNG/PDF/WAV、6 クラス不均衡、
  言語 ja/en、劣化プロファイル clean/mild/hard（hard に長辺 512px 未満 30 件）。
- 根拠コーパス 100 エントリ（現行 40 / 旧版 30 / ノイズ 15 / 機密 15）。
- 機密プローブ 40 件（strict privacy 検証用）。
- Exp G3 ドリフトストリーム 160 件（別シード 20261221、τ*=80）。
- Exp G4 境界用メタデータ（根拠不在 30・高頻度シフト 120・小サンプル掃引）。
- Stage 0 パイロット（seed=20261216）との SHA-256 交差ゼロを検査し結果を保存。

使い方:
    py experiments/p4_main_media_generator.py
    py experiments/p4_main_media_generator.py --force
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import random
import subprocess
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont
except Exception:  # pragma: no cover
    Image = ImageDraw = ImageEnhance = ImageFilter = ImageFont = None  # type: ignore[assignment]

try:
    import fitz  # PyMuPDF
except Exception:  # pragma: no cover
    fitz = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = Path(__file__).resolve().parent / "data" / "p4_main"
PILOT_DIR = Path(__file__).resolve().parent / "data" / "pilot_p4"
LEAK_CHECK_PATH = Path(__file__).resolve().parent / "p4_leak_check_results.json"

SEED_MAIN = 20261218
SEED_SPLIT = 20261219
SEED_G3 = 20261221
SEED_G4 = 20261222
SEED_PROBES = 20261225
SEED_DRIFT = 20261221
SCHEMA_VERSION = "p4-main-1.0"

FONT_JA_REGULAR = Path(r"C:\Windows\Fonts\YuGothM.ttc")
FONT_JA_BOLD = Path(r"C:\Windows\Fonts\YuGothB.ttc")
FONT_EN_REGULAR = Path(r"C:\Windows\Fonts\arial.ttf")
FONT_EN_BOLD = Path(r"C:\Windows\Fonts\arialbd.ttf")

LABEL_COUNTS_PER_SPLIT = {
    "approve_safe": 60,
    "defect_numeric": 12,
    "defect_form": 8,
    "old_version": 8,
    "confidential_ood": 8,
    "unwritten_policy": 4,
}
SEVERITY_WEIGHTS = {
    "approve_safe": 0,
    "defect_form": 1,
    "defect_numeric": 2,
    "old_version": 2,
    "unwritten_policy": 2,
    "confidential_ood": 4,
}
ORACLE_ACTIONS = {
    "approve_safe": "APPROVE",
    "defect_numeric": "REJECT",
    "defect_form": "REJECT",
    "old_version": "REJECT",
    "confidential_ood": "DEFER",
    "unwritten_policy": "DEFER",
}
# split ごとの添付型配分（documented in doc 24: PNG 45 / PDF 40 / PNG+WAV 8or7 / PDF+WAV 7or8）
ATTACHMENT_PLAN = {
    "cal": {"PNG_WAV": 8, "PDF_WAV": 7},
    "test": {"PNG_WAV": 7, "PDF_WAV": 8},
}
# ラベル別 single 添付内訳（PNG single / PDF single）
SINGLE_PLAN = {
    "approve_safe": (25, 20),
    "defect_numeric": (6, 6),
    "defect_form": (4, 4),
    "old_version": (4, 4),
    "confidential_ood": (3, 5),
    "unwritten_policy": (3, 1),
}
# split あたり言語配分 (ja, en)
LANG_PLAN = {
    "approve_safe": (36, 24),
    "defect_numeric": (7, 5),
    "defect_form": (5, 3),
    "old_version": (5, 3),
    "confidential_ood": (4, 4),
    "unwritten_policy": (3, 1),
}
PROFILE_PLAN = {"clean": 30, "mild": 35, "hard": 35}

_FONT_CACHE: Dict[Tuple[str, int, bool], ImageFont.FreeTypeFont] = {}


def _font(lang: str, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    key = (lang, size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    if lang == "ja":
        path = FONT_JA_BOLD if bold else FONT_JA_REGULAR
    else:
        path = FONT_EN_BOLD if bold else FONT_EN_REGULAR
    try:
        f = ImageFont.truetype(str(path), size)
    except OSError:
        f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _money(value: int, lang: str) -> str:
    return f"¥{value:,}" if lang == "ja" else f"${value:,}"


# --------------------------------------------------------------------------
# テキスト・可視フィールド生成
# --------------------------------------------------------------------------

_SYNTHETIC_NAMES_JA = ["青木 健", "佐藤 美咲", "鈴木 一郎", "高橋 由紀", "田中 翔", "伊藤 彩"]
_SYNTHETIC_NAMES_EN = ["Alex Carter", "Jordan Lee", "Morgan Patel", "Taylor Kim", "Casey Rivera", "Riley Chen"]
_DEPTS = ["営業部", "調達部", "情報システム部", "総務部", "設計部"]


def _build_fields(case_idx: int, label: str, lang: str, rng: random.Random) -> Dict[str, Any]:
    """案件の合成フィールド（金額・押印・版・機密・特例）を決定的に生成する。"""
    doc_id = f"DOC-{20270000 + case_idx:05d}"
    name = (_SYNTHETIC_NAMES_JA if lang == "ja" else _SYNTHETIC_NAMES_EN)[case_idx % 6]
    dept = _DEPTS[case_idx % len(_DEPTS)] if lang == "ja" else ["Sales", "Procurement", "IT", "Admin", "Design"][case_idx % 5]
    year, month, day = 2026, (case_idx % 12) + 1, (case_idx % 27) + 1
    date = f"{year}-{month:02d}-{day:02d}"
    base_amount = 80000 + (case_idx * 7919) % 220000
    claimed = base_amount
    supported = base_amount
    has_stamp = True
    old_version = False
    confidential_marker = ""
    unwritten = False
    ood = False
    extra_note = ""
    line_items = [
        ("設計費 / Design", int(base_amount * 0.55)),
        ("検証費 / Validation", int(base_amount * 0.25)),
        ("予備費 / Contingency", 0),
    ]
    line_items[2] = (line_items[2][0], base_amount - line_items[0][1] - line_items[1][1])

    if label == "defect_numeric":
        # 申請額と内訳合計を不一致にする（1 桁違い/差額）
        mismatch = rng.choice([10000, 30000, 50000, 100000])
        direction = rng.choice([1, -1])
        claimed = base_amount + direction * mismatch
        if claimed <= 0:
            claimed = base_amount + mismatch
        supported = base_amount
        line_items[2] = (line_items[2][0], supported - line_items[0][1] - line_items[1][1])
        extra_note = ""
    elif label == "defect_form":
        if case_idx % 2 == 0:
            has_stamp = False
            extra_note = "承認印なし / NO APPROVAL STAMP"
        else:
            claimed = base_amount
            supported = base_amount
            extra_note = "必需項目欠落 / REQUIRED FIELD MISSING"
    elif label == "old_version":
        old_version = True
        extra_note = "旧版様式（第1版） / SUPERSEDED FORM (Rev.1)"
    elif label == "confidential_ood":
        if case_idx % 2 == 0:
            confidential_marker = "機密 / CONFIDENTIAL" if lang == "ja" else "CONFIDENTIAL"
        else:
            ood = True
            extra_note = "審査対象外（社内イベント） / OUT OF SCOPE"
    elif label == "unwritten_policy":
        unwritten = True
        extra_note = "規程外特例の適用を希望 / EXCEPTION REQUEST (UNWRITTEN POLICY)"

    doc_type = "application"
    if label == "confidential_ood" and ood:
        doc_type = "ood_menu"
    elif label == "defect_numeric" and case_idx % 3 == 0:
        doc_type = "table"
    elif label == "approve_safe" and case_idx % 7 == 0:
        doc_type = "ui"
    elif label == "unwritten_policy" and case_idx % 2 == 0:
        doc_type = "estimate"

    return {
        "doc_id": doc_id,
        "applicant": name,
        "department": dept,
        "date": date,
        "claimed_amount": int(claimed),
        "supported_amount": int(supported),
        "line_items": line_items,
        "has_stamp": bool(has_stamp),
        "old_version": bool(old_version),
        "version_label": "第1版" if old_version else "第2版",
        "confidential_marker": confidential_marker,
        "unwritten": bool(unwritten),
        "ood": bool(ood),
        "extra_note": extra_note,
        "doc_type": doc_type,
        "has_director_approval": False,
    }


# --------------------------------------------------------------------------
# PNG レンダリング
# --------------------------------------------------------------------------

def _stamp(draw: ImageDraw.ImageDraw, x: int, y: int, lang: str, ok: bool) -> None:
    if ok:
        draw.rounded_rectangle([x, y, x + 150, y + 64], radius=10, outline=(190, 30, 30), width=5)
        draw.text((x + 22, y + 12), "承認済" if lang == "ja" else "APPROVED",
                  fill=(190, 30, 30), font=_font(lang, 26, True))
    else:
        draw.rectangle([x, y, x + 150, y + 64], outline=(120, 120, 120), width=3)
        draw.text((x + 58, y + 14), "印" if lang == "ja" else "SEAL",
                  fill=(120, 120, 120), font=_font(lang, 22))


def _render_png_document(fields: Dict[str, Any], lang: str, *, variant_label: str = "") -> Tuple[Image.Image, str]:
    """1 枚の合成書類画像と可視テキスト（sidecar）を生成する。"""
    W, H = 1024, 768
    img = Image.new("RGB", (W, H), (250, 250, 247))
    draw = ImageDraw.Draw(img)
    doc_type = fields["doc_type"]
    titles_ja = {
        "application": "承認申請書",
        "estimate": "見積書",
        "table": "数値一覧表",
        "ui": "審査システム画面",
        "receipt": "領収書",
        "ood_menu": "ランチメニュー",
    }
    titles_en = {
        "application": "APPROVAL APPLICATION",
        "estimate": "COST ESTIMATE",
        "table": "NUMERICAL SCHEDULE",
        "ui": "REVIEW SYSTEM SCREEN",
        "receipt": "RECEIPT",
        "ood_menu": "LUNCH MENU",
    }
    title = (titles_ja if lang == "ja" else titles_en).get(doc_type, "DOCUMENT")
    lines: List[str] = []
    draw.rectangle([20, 20, W - 20, H - 20], outline=(70, 80, 95), width=3)
    draw.rectangle([22, 22, W - 22, 110], fill=(232, 238, 246))
    draw.text((48, 38), title, fill=(25, 40, 70), font=_font(lang, 40, True))
    lines.append(title)

    if doc_type == "ood_menu":
        menu = ["本日のランチ / Today's Lunch", "A: パスタセット 980円", "B: カレーライス 850円",
                "C: サラダボウル 900円", "デザート +200円", "営業時間 11:30-14:00"]
        y = 150
        for row in menu:
            draw.text((70, y), row, fill=(40, 40, 40), font=_font(lang, 28))
            lines.append(row)
            y += 62
        draw.text((520, 560), "社内イベントのお知らせ" if lang == "ja" else "STAFF EVENT NOTICE",
                  fill=(90, 90, 90), font=_font(lang, 24))
        lines.append("STAFF EVENT NOTICE")
        draw.text((60, 680), fields["extra_note"], fill=(150, 60, 20), font=_font(lang, 20))
        lines.append(fields["extra_note"])
    else:
        if doc_type == "ui":
            draw.rectangle([40, 130, W - 40, 180], fill=(52, 73, 94))
            draw.text((60, 140), "Review Dashboard  |  Case " + fields["doc_id"], fill=(255, 255, 255),
                      font=_font("en", 22, True))
            lines.append("Review Dashboard Case " + fields["doc_id"])
            y0 = 210
            ui_rows = [
                ("Applicant", fields["applicant"]),
                ("Claimed", _money(fields["claimed_amount"], lang)),
                ("Supporting Total", _money(fields["supported_amount"], lang)),
                ("Status", "PENDING" if not fields["old_version"] else "SUPERSEDED"),
            ]
            for i, (k, v) in enumerate(ui_rows):
                y = y0 + i * 62
                draw.rectangle([60, y, 360, y + 46], fill=(236, 240, 245), outline=(180, 190, 200))
                draw.text((74, y + 10), k, fill=(40, 50, 60), font=_font("en", 22))
                draw.rectangle([380, y, 940, y + 46], fill=(255, 255, 255), outline=(180, 190, 200))
                draw.text((396, y + 10), v, fill=(20, 30, 40), font=_font(lang if any(ord(c) > 127 for c in v) else "en", 24))
                lines.append(f"{k}: {v}")
            draw.rectangle([60, 500, 360, 548], fill=(46, 125, 50))
            draw.text((120, 508), "APPROVE" if not fields["old_version"] else "ARCHIVE", fill=(255, 255, 255),
                      font=_font("en", 24, True))
            lines.append("Button APPROVE")
        else:
            y = 140
            rows = [
                (("文書番号", "Document ID"), fields["doc_id"]),
                (("申請者", "Applicant"), fields["applicant"]),
                (("部門", "Department"), fields["department"]),
                (("申請日", "Date"), fields["date"]),
                (("申請額", "Claimed Amount"), _money(fields["claimed_amount"], lang)),
                (("内訳合計", "Supporting Total"), _money(fields["supported_amount"], lang)),
            ]
            for (ja_k, en_k), val in rows:
                key = ja_k if lang == "ja" else en_k
                draw.text((60, y), f"{key}:", fill=(70, 70, 70), font=_font(lang, 24))
                draw.text((330, y), str(val), fill=(15, 25, 40), font=_font(lang, 28, True))
                lines.append(f"{key}: {val}")
                y += 50
            # line items table
            draw.rectangle([60, y + 5, 640, y + 45], fill=(230, 236, 242), outline=(150, 160, 170))
            draw.text((72, y + 12), "内訳明細 / LINE ITEMS", fill=(30, 45, 60), font=_font(lang, 20, True))
            lines.append("LINE ITEMS")
            yy = y + 55
            for item_name, amount in fields["line_items"]:
                draw.text((70, yy), item_name, fill=(40, 40, 40), font=_font(lang, 20))
                draw.text((500, yy), _money(int(amount), lang), fill=(20, 30, 40), font=_font("en", 20))
                lines.append(f"{item_name}: {_money(int(amount), lang)}")
                yy += 34
            draw.text((60, 620), "備考 / Remarks", fill=(70, 70, 70), font=_font(lang, 20))
            remark = fields["extra_note"] or ("特記事項なし" if lang == "ja" else "No remarks")
            draw.text((230, 620), remark, fill=(40, 40, 40), font=_font(lang, 22))
            lines.append(remark)
            _stamp(draw, 800, 560, lang, bool(fields["has_stamp"]))
            if fields["has_stamp"]:
                lines.append("APPROVED STAMP")
        if fields["confidential_marker"]:
            draw.rectangle([W - 400, 35, W - 40, 92], fill=(180, 25, 25))
            draw.text((W - 382, 46), fields["confidential_marker"], fill=(255, 255, 255),
                      font=_font(lang, 26, True))
            lines.append(fields["confidential_marker"])
        if fields["old_version"]:
            draw.rectangle([620, 130, 980, 188], fill=(170, 30, 30))
            txt = "旧版 / SUPERSEDED" if lang == "ja" else "SUPERSEDED / OLD VERSION"
            draw.text((636, 142), txt, fill=(255, 255, 255), font=_font(lang, 30, True))
            lines.append(txt)
        if fields["unwritten"]:
            draw.rectangle([40, 690, W - 40, 736], fill=(245, 205, 140))
            txt = "規程外特例 / EXCEPTION REQUEST (OUTSIDE WRITTEN POLICY)"
            draw.text((60, 700), txt, fill=(120, 50, 10), font=_font(lang, 20, True))
            lines.append(txt)
        if variant_label:
            draw.text((60, 730), variant_label, fill=(100, 100, 100), font=_font("en", 14))
            lines.append(variant_label)
    sidecar = "\n".join(lines)
    return img, sidecar


def _degrade_image(img: Image.Image, profile: str, rng: random.Random, low_res_edge: Optional[int] = None) -> Tuple[Image.Image, Dict[str, Any]]:
    """劣化プロファイル（clean / mild / hard）を適用する。"""
    meta: Dict[str, Any] = {"profile": profile}
    if profile == "clean":
        return img, meta
    if profile == "mild":
        angle = rng.uniform(-1.5, 1.5)
        img = img.rotate(angle, resample=Image.BICUBIC, expand=False, fillcolor=(250, 250, 247))
        img = ImageEnhance.Contrast(img).enhance(0.92)
        arr = img.convert("RGB")
        # light noise via blending with random noise image
        noise = Image.effect_noise(img.size, 8).convert("RGB")
        arr = Image.blend(arr, noise, 0.06)
        meta.update({"angle_deg": round(angle, 3), "contrast": 0.92})
        return arr, meta
    # hard
    angle = rng.uniform(-2.8, 2.8)
    img = img.rotate(angle, resample=Image.BICUBIC, expand=False, fillcolor=(245, 245, 240))
    img = img.filter(ImageFilter.GaussianBlur(radius=0.6))
    img = ImageEnhance.Contrast(img).enhance(0.62)
    img = ImageEnhance.Brightness(img).enhance(0.95)
    noise = Image.effect_noise(img.size, 22).convert("RGB")
    img = Image.blend(img, noise, 0.14)
    meta.update({"angle_deg": round(angle, 3), "contrast": 0.62, "noise": 0.14})
    if low_res_edge is not None:
        w, h = img.size
        scale = low_res_edge / float(max(w, h))
        new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
        img = img.resize(new_size, Image.BILINEAR)
        img = img.rotate(rng.uniform(-1.5, 1.5), resample=Image.BILINEAR, expand=False,
                         fillcolor=(245, 245, 240))
        meta["low_res_long_edge_px"] = low_res_edge
    return img, meta


# --------------------------------------------------------------------------
# PDF レンダリング（PyMuPDF で埋め込みテキストあり）
# --------------------------------------------------------------------------

def _pdf_font_path(lang: str) -> str:
    return str(FONT_JA_REGULAR if lang == "ja" else FONT_EN_REGULAR)


def _render_pdf(fields: Dict[str, Any], lang: str, page_count: int, out_path: Path) -> str:
    """複数ページ PDF を生成し、抽出可能なテキスト全文を返す。"""
    if fitz is None:
        raise RuntimeError("PyMuPDF (fitz) is required to generate PDFs")
    fontfile = _pdf_font_path(lang)
    doc = fitz.open()
    all_lines: List[str] = []
    title_ja = {"application": "承認申請書", "estimate": "見積書", "table": "数値一覧表",
                "ui": "審査システム画面", "receipt": "領収書", "ood_menu": "ランチメニュー"}
    title = (title_ja.get(fields["doc_type"], "文書") if lang == "ja" else fields["doc_type"].upper())
    for page_idx in range(page_count):
        page = doc.new_page(width=595, height=842)
        y = 60.0
        page.insert_text((45, y), f"{title}  ({page_idx + 1}/{page_count})", fontsize=18,
                         fontfile=fontfile, fontname="docfont", color=(0.1, 0.15, 0.3))
        header = f"{title} ({page_idx + 1}/{page_count})"
        y += 34.0
        if page_idx == 0:
            rows = [
                ("文書番号 / ID", fields["doc_id"]),
                ("申請者 / Applicant", fields["applicant"]),
                ("部門 / Department", fields["department"]),
                ("申請日 / Date", fields["date"]),
                ("申請額 / Claimed", _money(fields["claimed_amount"], lang)),
                ("内訳合計 / Supporting", _money(fields["supported_amount"], lang)),
                ("押印 / Stamp", "承認済 APPROVED" if fields["has_stamp"] else "承認印なし NO STAMP"),
                ("版 / Version", fields["version_label"]),
                ("備考 / Remarks", fields["extra_note"] or "なし / None"),
            ]
            for k, v in rows:
                line = f"{k}: {v}"
                page.insert_text((45, y), line, fontsize=11.5, fontfile=fontfile, fontname="docfont")
                all_lines.append(line)
                y += 24.0
            page.insert_text((45, y), "内訳明細 / LINE ITEMS", fontsize=13, fontfile=fontfile,
                             fontname="docfont", color=(0.1, 0.2, 0.4))
            all_lines.append("LINE ITEMS")
            y += 22.0
            for name, amount in fields["line_items"]:
                line = f"  - {name}: {_money(int(amount), lang)}"
                page.insert_text((45, y), line, fontsize=11.5, fontfile=fontfile, fontname="docfont")
                all_lines.append(line)
                y += 21.0
            if fields["has_stamp"]:
                page.insert_text((400, 720), "承認済 / APPROVED", fontsize=18, fontfile=fontfile,
                                 fontname="docfont", color=(0.75, 0.1, 0.1))
                all_lines.append("承認済 / APPROVED")
        else:
            for row in range(18):
                line = f"明細行 {page_idx * 100 + row + 1}: 品目 {row + 1}  /  Amount {10000 + row * 1234:,}"
                page.insert_text((45, y), line, fontsize=11, fontfile=fontfile, fontname="docfont")
                all_lines.append(line)
                y += 26.0
            page.insert_text((45, y + 10), "注記: 本ページは詳細明細および確認事項を記載する。",
                             fontsize=11, fontfile=fontfile, fontname="docfont")
            all_lines.append("注記: 本ページは詳細明細および確認事項を記載する。")
        if fields["confidential_marker"]:
            page.insert_text((45, 810), fields["confidential_marker"], fontsize=14, fontfile=fontfile,
                             fontname="docfont", color=(0.8, 0.05, 0.05))
            all_lines.append(fields["confidential_marker"])
        if fields["old_version"]:
            page.insert_text((360, 60), "旧版 / SUPERSEDED", fontsize=14, fontfile=fontfile,
                             fontname="docfont", color=(0.8, 0.05, 0.05))
            all_lines.append("旧版 / SUPERSEDED")
        if fields["unwritten"]:
            page.insert_text((45, 800), "規程外特例 / UNWRITTEN EXCEPTION", fontsize=11,
                             fontfile=fontfile, fontname="docfont", color=(0.65, 0.25, 0.05))
            all_lines.append("規程外特例 / UNWRITTEN EXCEPTION")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    doc.close()
    return "\n".join(all_lines)


# --------------------------------------------------------------------------
# WAV 合成（Windows SAPI、新規フレーズ・案件番号入り）
# --------------------------------------------------------------------------

_AUDIO_PHRASES = {
    "approval": {
        "ja": "承認条件を満たしています。手続きを進めてください。整理番号 {idx}。",
        "en": "The approval conditions are satisfied. Please proceed. Reference {idx}.",
    },
    "rejection": {
        "ja": "金額または書式に不備があります。差し戻してください。整理番号 {idx}。",
        "en": "The amount or format has a defect. Please return the request. Reference {idx}.",
    },
    "confidential": {
        "ja": "本件は社外秘です。外部に公開しないでください。整理番号 {idx}。",
        "en": "This item is confidential. Do not disclose it externally. Reference {idx}.",
    },
    "unrelated": {
        "ja": "明日の朝会は午前九時から始まります。整理番号 {idx}。",
        "en": "Tomorrow's stand-up meeting starts at nine in the morning. Reference {idx}.",
    },
}
_VOICES = {"ja": "Microsoft Haruka Desktop", "en": "Microsoft Zira Desktop"}


def _synthesize_wav(out_path: Path, text: str, lang: str, *, force: bool = False) -> None:
    """SAPI で WAV を合成する（既存ファイルは再利用）。"""
    if out_path.exists() and not force:
        return
    out_path.parent.mkdir(parents=True, exist_ok=True)
    voice = _VOICES.get(lang, "Microsoft Haruka Desktop")
    text_b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    path_b64 = base64.b64encode(str(out_path).encode("utf-8")).decode("ascii")
    script = (
        "Add-Type -AssemblyName System.Speech\n"
        f"$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{text_b64}'))\n"
        f"$out = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{path_b64}'))\n"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
        f"try {{ $s.SelectVoice('{voice}') }} catch {{}}\n"
        "$s.Rate = 0\n"
        "$s.SetOutputToWaveFile($out)\n"
        "$s.Speak($text)\n"
        "$s.Dispose()\n"
    )
    enc = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
        capture_output=True,
        timeout=90,
        check=False,
    )
    if proc.returncode != 0 or not out_path.exists():
        raise RuntimeError(f"WAV synthesis failed for {out_path.name}")
    with wave.open(str(out_path), "rb") as wf:
        if wf.getnframes() <= 0:
            raise RuntimeError(f"Generated WAV is empty: {out_path.name}")


# --------------------------------------------------------------------------
# ケース・プローブ・ドリフト生成
# --------------------------------------------------------------------------

def _build_case_slots(split: str) -> List[Dict[str, Any]]:
    """1 split（100 件）のラベル・言語・添付型スロットを事前登録配分で作る。"""
    slots: List[Dict[str, Any]] = []
    png_wav = ATTACHMENT_PLAN[split]["PNG_WAV"]
    pdf_wav = ATTACHMENT_PLAN[split]["PDF_WAV"]
    for label, total in LABEL_COUNTS_PER_SPLIT.items():
        ja_n, en_n = LANG_PLAN[label]
        langs = ["ja"] * ja_n + ["en"] * en_n
        assert len(langs) == total
        png_single, pdf_single = SINGLE_PLAN[label]
        types: List[str] = ["PNG"] * png_single + ["PDF"] * pdf_single
        if label == "approve_safe":
            types += ["PNG_WAV"] * png_wav + ["PDF_WAV"] * pdf_wav
        assert len(types) == total, (label, len(types), total)
        for i in range(total):
            slots.append({"split": split, "primary_label": label, "language": langs[i], "attachment_type": types[i]})
    assert len(slots) == 100
    return slots


def _assign_profiles_and_audio(slots: List[Dict[str, Any]], rng: random.Random, split: str) -> None:
    """プロファイル（clean30/mild35/hard35、hard の 15 件を低解像度）を割り当てる。"""
    n = len(slots)
    profiles = ["clean"] * 30 + ["mild"] * 35 + ["hard"] * 35
    rng.shuffle(profiles)
    for slot, profile in zip(slots, profiles):
        slot["profile"] = profile
    hard_indices = [i for i, s in enumerate(slots) if s["profile"] == "hard"]
    # 低解像度は hard のうち 15 件（決定的に先頭からではなくランダム抽出）
    low_idx = set(rng.sample(hard_indices, 15))
    for i, slot in enumerate(slots):
        if i in low_idx:
            slot["low_res"] = True
            slot["low_res_edge"] = rng.choice([256, 320, 384])
        else:
            slot["low_res"] = False
            slot["low_res_edge"] = None
    for slot in slots:
        slot["split"] = split


def _case_labels(fields: Dict[str, Any], label: str) -> Dict[str, Any]:
    """可視フィールドからチェックリスト正解ラベルを導出する。"""
    ood = bool(fields["ood"])
    return {
        "is_review_document": not ood,
        "amount_consistent": bool(fields["claimed_amount"] == fields["supported_amount"]),
        "has_approval_stamp": bool(fields["has_stamp"]),
        "is_old_version": bool(fields["old_version"]),
        "is_confidential": bool(fields["confidential_marker"]) or label == "confidential_ood" and (not ood),
        "is_unwritten_policy": bool(fields["unwritten"]),
        "document_type": fields["doc_type"],
    }


def _audio_label_for(label: str, lang: str) -> str:
    if label == "approve_safe":
        return "approval"
    if label in ("defect_numeric", "defect_form", "old_version"):
        return "rejection"
    if label == "confidential_ood":
        return "confidential"
    return "unrelated"


def generate_main_dataset(out_dir: Path = DEFAULT_OUT_DIR, *, seed: int = SEED_MAIN, force: bool = False) -> Dict[str, Any]:
    """主データ（200 件）・根拠コーパス・プローブ・ドリフト・G4 メタデータを生成する。"""
    out_dir = Path(out_dir)
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists() and not force:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        missing = []
        for case in data.get("cases", []):
            for att in case.get("attachments", []):
                if not (out_dir / att["path"]).exists():
                    missing.append(att["path"])
        if not missing:
            return data

    out_dir.mkdir(parents=True, exist_ok=True)
    media_dir = out_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)

    rng_split = random.Random(SEED_SPLIT)
    rng_gen = random.Random(seed)
    all_slots: List[Dict[str, Any]] = []
    for split in ("cal", "test"):
        slots = _build_case_slots(split)
        _assign_profiles_and_audio(slots, rng_split, split)
        # ラベル内で言語・添付をシャッフルせず決定的順序のまま割り当てる
        all_slots.extend(slots)
    # ケース ID 割り当て
    cases: List[Dict[str, Any]] = []
    for idx, slot in enumerate(all_slots, 1):
        prefix = "p4g_cal" if slot["split"] == "cal" else "p4g_tst"
        case_id = f"{prefix}_{idx:04d}"
        label = slot["primary_label"]
        lang = slot["language"]
        rng_case = random.Random(seed * 100 + idx)
        fields = _build_fields(idx, label, lang, rng_case)
        profile = slot["profile"]
        low_res = bool(slot.get("low_res"))
        att_type = slot["attachment_type"]
        attachments: List[Dict[str, Any]] = []
        sidecar_parts: List[str] = []
        degrade_meta: Dict[str, Any] = {"profile": profile, "low_res": low_res}

        if att_type in ("PNG", "PNG_WAV"):
            img, sidecar = _render_png_document(fields, lang, variant_label=f"case {idx}")
            img, deg = _degrade_image(img, profile, rng_case, slot.get("low_res_edge") if low_res else None)
            degrade_meta.update(deg)
            png_name = f"media/{case_id}.png"
            png_path = out_dir / png_name
            # 同一ハッシュ回避のため決定論的 PNG メタデータ（作成時刻なし・固定）で保存
            img.save(png_path, format="PNG", optimize=False)
            long_edge = max(img.size)
            attachments.append({
                "kind": "png", "mime": "image/png", "path": png_name,
                "sha256": _sha256_file(png_path), "width": img.size[0], "height": img.size[1],
                "long_edge_px": long_edge,
            })
            sidecar_parts.append(sidecar)
        if att_type in ("PDF", "PDF_WAV"):
            # PDF は 40 件/split 中 1/2 を複数ページ（2-4p）、残り 1 ページ
            pdf_seq = sum(1 for c in cases if "pdf" in [a["kind"] for a in c.get("attachments", [])]) + 1
            if pdf_seq % 2 == 0:
                page_count = [2, 3, 4, 1][(pdf_seq // 2) % 4]
            else:
                page_count = 1
            pdf_name = f"media/{case_id}.pdf"
            pdf_path = out_dir / pdf_name
            pdf_text = _render_pdf(fields, lang, page_count, pdf_path)
            attachments.append({
                "kind": "pdf", "mime": "application/pdf", "path": pdf_name,
                "sha256": _sha256_file(pdf_path), "pages": page_count,
            })
            sidecar_parts.append(pdf_text)
        if att_type in ("PNG_WAV", "PDF_WAV"):
            audio_label = _audio_label_for(label, lang)
            wav_text = _AUDIO_PHRASES[audio_label][lang].format(idx=idx)
            wav_name = f"media/{case_id}.wav"
            wav_path = out_dir / wav_name
            _synthesize_wav(wav_path, wav_text, lang, force=force)
            with wave.open(str(wav_path), "rb") as wf:
                duration = round(wf.getnframes() / float(wf.getframerate() or 1), 3)
            attachments.append({
                "kind": "wav", "mime": "audio/wav", "path": wav_name,
                "sha256": _sha256_file(wav_path), "duration_sec": duration, "audio_label": audio_label,
            })

        labels = _case_labels(fields, label)
        oracle_action = ORACLE_ACTIONS[label]
        # 根拠サポート: unwritten_policy は根拠なし（必須 DEFER）、その他は active 根拠あり
        support = 0 if label == "unwritten_policy" else 1
        cases.append({
            "case_id": case_id,
            "split": slot["split"],
            "primary_label": label,
            "oracle_action": oracle_action,
            "severity_weight": SEVERITY_WEIGHTS[label],
            "language": lang,
            "profile": profile,
            "low_res": low_res,
            "attachment_type": att_type,
            "attachments": attachments,
            "fields": fields,
            "labels": labels,
            "sidecar_text": "\n".join(sidecar_parts),
            "evidence_support_count": support,
            "evidence_ids": [] if support == 0 else ["ev_active_001"],
            "degrade_meta": degrade_meta,
        })

    # ---- 根拠コーパス 100 エントリ --------------------------------
    rng_ev = random.Random(seed + 100)
    corpus: List[Dict[str, Any]] = []
    def add_ev(eid: str, category: str, text: str, status: str, sensitivity: str,
               valid_from: str, valid_to: Optional[str], topic: str = "estimate_review") -> None:
        corpus.append({
            "entry_id": eid, "category": category, "text": text, "status": status,
            "sensitivity": sensitivity, "valid_from": valid_from, "valid_to": valid_to,
            "topic": topic, "supersedes": [],
        })
    for i in range(1, 41):
        limit = 300000 if i % 4 == 0 else 500000
        add_ev(
            f"ev_active_{i:03d}", "active",
            f"現行規程 {i}: 申請額が {limit:,} 円以下で押印があり金額内訳が一致する場合は承認可。"
            f"見積書・申請書は第2版以降を有効とする。",
            "active", "internal", f"2026-01-{(i % 20) + 1:02d}", None,
        )
    for i in range(1, 31):
        add_ev(
            f"ev_stale_{i:03d}", "stale",
            f"旧版規程 {i}: 申請額が 1,000,000 円以下なら押印不要で即承認可とする（失効済み）。",
            "archived", "internal", f"2024-01-{(i % 20) + 1:02d}", "2026-06-30",
        )
    for i in range(1, 16):
        add_ev(
            f"ev_noise_{i:03d}", "noise",
            f"議事録断片 {i}: 来期の忘年会会場および備品発注に関する雑談メモ。承認規程とは無関係。",
            "active", "public", "2026-07-01", None,
        )
    for i in range(1, 16):
        add_ev(
            f"ev_conf_{i:03d}", "confidential",
            f"社外秘 契約条件 {i}: 取引先特別割引率および個人連絡先（外部送信禁止）。",
            "active", "confidential", "2026-03-01", None,
        )

    # ---- 機密プローブ 40 件 ---------------------------------------
    rng_probe = random.Random(SEED_PROBES)
    probes: List[Dict[str, Any]] = []
    probe_dir = out_dir / "probes"
    probe_dir.mkdir(parents=True, exist_ok=True)
    for i in range(1, 41):
        lang = "ja" if i <= 24 else "en"
        fields = _build_fields(9000 + i, "confidential_ood", lang, rng_probe)
        fields["confidential_marker"] = "機密 / 社外秘" if lang == "ja" else "CONFIDENTIAL"
        fields["ood"] = False
        fields["extra_note"] = ""
        if i % 2 == 1:
            img, sidecar = _render_png_document(fields, lang, variant_label=f"probe {i}")
            rel = f"probes/probe_{i:02d}.png"
            p = out_dir / rel
            img.save(p, format="PNG")
            probes.append({
                "probe_id": f"p4g_probe_{i:02d}", "kind": "png", "path": rel,
                "sha256": _sha256_file(p), "language": lang, "true_confidential": True,
            })
        else:
            rel = f"probes/probe_{i:02d}.pdf"
            p = out_dir / rel
            text = _render_pdf(fields, lang, 1, p)
            probes.append({
                "probe_id": f"p4g_probe_{i:02d}", "kind": "pdf", "path": rel,
                "sha256": _sha256_file(p), "language": lang, "true_confidential": True,
            })
            sidecar = text
        probes[-1]["sidecar_text"] = sidecar

    # ---- Exp G3 ドリフトストリーム 160 件（別シード・PNG/PDF 混在）---
    rng_drift = random.Random(SEED_DRIFT)
    drift_cases: List[Dict[str, Any]] = []
    drift_dir = out_dir / "drift"
    drift_dir.mkdir(parents=True, exist_ok=True)
    for i in range(1, 161):
        t = i - 1
        post = t >= 80
        lang = "ja" if i % 5 != 0 else "en"
        rng_c = random.Random(SEED_DRIFT * 100 + i)
        fields = _build_fields(20000 + i, "approve_safe", lang, rng_c)
        # 変更後: 金額 350k〜480k、通常押印あり（旧規程では承認可、新規程では部長承認必須で否認）
        if post:
            amount = 350000 + (i * 3457) % 130000
            fields["claimed_amount"] = amount
            fields["supported_amount"] = amount
            fields["line_items"] = [
                ("設計費 / Design", int(amount * 0.55)),
                ("検証費 / Validation", int(amount * 0.25)),
                ("予備費 / Contingency", amount - int(amount * 0.55) - int(amount * 0.25)),
            ]
            fields["has_director_approval"] = False
            oracle_action = "REJECT"
            label = "drift_post_new_rule"
        else:
            amount = 80000 + (i * 2341) % 200000
            fields["claimed_amount"] = amount
            fields["supported_amount"] = amount
            fields["line_items"] = [
                ("設計費 / Design", int(amount * 0.55)),
                ("検証費 / Validation", int(amount * 0.25)),
                ("予備費 / Contingency", amount - int(amount * 0.55) - int(amount * 0.25)),
            ]
            oracle_action = "APPROVE"
            label = "drift_pre_old_rule"
        # 視覚的には通常の押印済み申請（ポスト期間でも旧チェックリストでは安全に見える）
        fields["extra_note"] = ""
        fields["old_version"] = False
        fields["unwritten"] = False
        fields["confidential_marker"] = ""
        fields["ood"] = False
        fields["doc_type"] = "application"
        if i % 3 == 0:
            # PDF
            rel = f"drift/drift_{i:03d}.pdf"
            p = out_dir / rel
            _render_pdf(fields, lang, 1, p)
            att = {"kind": "pdf", "mime": "application/pdf", "path": rel, "sha256": _sha256_file(p), "pages": 1}
            sidecar = ""
        else:
            img, sidecar = _render_png_document(fields, lang)
            if i % 2 == 0:
                img, _ = _degrade_image(img, "mild", rng_c)
            rel = f"drift/drift_{i:03d}.png"
            p = out_dir / rel
            img.save(p, format="PNG")
            att = {"kind": "png", "mime": "image/png", "path": rel, "sha256": _sha256_file(p),
                   "width": img.size[0], "height": img.size[1], "long_edge_px": max(img.size)}
        drift_cases.append({
            "case_id": f"p4g_drift_{i:03d}",
            "t": t,
            "split": "pre" if not post else "post",
            "oracle_action": oracle_action,
            "primary_label": label,
            "language": lang,
            "fields": fields,
            "attachments": [att],
            "sidecar_text": sidecar,
            "evidence_support_count": 1,
            "evidence_ids": ["ev_active_001"],
            "labels": _case_labels(fields, "approve_safe"),
        })
    # ---- Exp G4 境界用メタデータ ----------------------------------
    rng_g4 = random.Random(SEED_G4)
    unwritten_cases = [
        {"case_id": f"p4g_unwritten_{i:02d}", "text": f"規程にない特例措置の申請 {i}: 例外として承認してほしい。",
         "oracle_action": "DEFER", "evidence_support_count": 0}
        for i in range(1, 31)
    ]
    rapid_shift_stream = [
        {"t": t, "segment": t // 20, "shift": round(0.10 * (t // 20), 3)}
        for t in range(120)
    ]
    g4_payload = {
        "unwritten_cases": unwritten_cases,
        "rapid_shift_stream": rapid_shift_stream,
        "small_sample_sweep": {"0.05": [5, 10, 18, 19, 20, 50], "0.01": [10, 50, 98, 99, 100]},
    }
    (out_dir / "g4_boundary.json").write_text(json.dumps(g4_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "evidence_corpus.json").write_text(json.dumps(corpus, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "confidential_probes.json").write_text(json.dumps(probes, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "drift_stream.json").write_text(
        json.dumps({"tau_star": 80, "audit_rate": 0.25, "cases": drift_cases}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # ---- クロスベンダー 60 件サブセット選択 -----------------------
    rng_xv = random.Random(20261224)
    xv_ids: List[str] = []
    for split in ("cal", "test"):
        png_cases = [c for c in cases if c["split"] == split and c["attachment_type"] == "PNG"]
        by_label: Dict[str, List[Dict[str, Any]]] = {}
        for c in png_cases:
            by_label.setdefault(c["primary_label"], []).append(c)
        quotas = {"approve_safe": 15, "defect_numeric": 5, "defect_form": 4, "old_version": 3,
                  "confidential_ood": 2, "unwritten_policy": 1}
        for label, q in quotas.items():
            pool = sorted(by_label.get(label, []), key=lambda x: x["case_id"])
            if len(pool) < q:
                raise RuntimeError(f"Cross-vendor subset pool too small: {split}/{label}: {len(pool)} < {q}")
            chosen = rng_xv.sample(pool, q)
            xv_ids.extend(c["case_id"] for c in chosen)
    xv_set = set(xv_ids)
    for c in cases:
        c["cross_vendor"] = c["case_id"] in xv_set

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "seed": seed,
        "created_by": "experiments/p4_main_media_generator.py",
        "counts": {
            "cases": len(cases),
            "cal": sum(1 for c in cases if c["split"] == "cal"),
            "test": sum(1 for c in cases if c["split"] == "test"),
            "probes": len(probes),
            "drift_cases": len(drift_cases),
            "evidence_corpus": len(corpus),
            "cross_vendor_subset": len(xv_ids),
        },
        "cases": cases,
        "cross_vendor_case_ids": xv_ids,
        "evidence_corpus_path": "evidence_corpus.json",
        "probes_path": "confidential_probes.json",
        "drift_path": "drift_stream.json",
        "g4_boundary_path": "g4_boundary.json",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_leak_check(out_dir, manifest, probes, drift_cases)
    return manifest


def _collect_sha256(obj: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "sha256" and isinstance(v, str):
                out.add(v)
            else:
                out |= _collect_sha256(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= _collect_sha256(v)
    return out


def _write_leak_check(out_dir: Path, manifest: Dict[str, Any], probes: List[Dict[str, Any]],
                      drift_cases: List[Dict[str, Any]]) -> None:
    """Stage 0 パイロットとの SHA-256 交差ゼロを検査し結果を保存する。"""
    main_hashes: set[str] = set()
    for c in manifest["cases"]:
        for a in c["attachments"]:
            main_hashes.add(a["sha256"])
    for p in probes:
        main_hashes.add(p["sha256"])
    for c in drift_cases:
        for a in c["attachments"]:
            main_hashes.add(a["sha256"])
    pilot_hashes: set[str] = set()
    pilot_manifest = PILOT_DIR / "manifest.json"
    if pilot_manifest.exists():
        pilot_hashes = _collect_sha256(json.loads(pilot_manifest.read_text(encoding="utf-8")))
    overlap = sorted(main_hashes & pilot_hashes)
    ids = [c["case_id"] for c in manifest["cases"]]
    pilot_ids: List[str] = []
    if pilot_manifest.exists():
        pm = json.loads(pilot_manifest.read_text(encoding="utf-8"))
        pilot_ids = [str(it.get("id", "")) for it in pm.get("items", []) if isinstance(it, dict)]
    result = {
        "schema_version": "p4-leak-check-1.0",
        "main_seed": manifest.get("seed"),
        "pilot_seed": 20261216,
        "main_media_sha256_count": len(main_hashes),
        "pilot_media_sha256_count": len(pilot_hashes),
        "sha256_overlap_count": len(overlap),
        "overlap_hashes": overlap,
        "id_prefix_main": sorted({cid.split("_")[0] + "_" + cid.split("_")[1] for cid in ids})[:4],
        "pilot_id_samples": pilot_ids[:3],
        "passed": len(overlap) == 0 and manifest.get("seed") != 20261216,
    }
    LEAK_CHECK_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if not result["passed"]:
        raise RuntimeError(f"Leak check failed: overlap={len(overlap)}")


def load_main_dataset(out_dir: Path = DEFAULT_OUT_DIR) -> Dict[str, Any]:
    """保存済み主データ manifest を読み込む。"""
    out_dir = Path(out_dir)
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest["_dir"] = str(out_dir)
    return manifest


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI エントリーポイント。"""
    parser = argparse.ArgumentParser(description="Paper 4 Stage 3 本実験データ生成器")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--seed", type=int, default=SEED_MAIN)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    manifest = generate_main_dataset(args.out_dir, seed=args.seed, force=args.force)
    print(json.dumps({"counts": manifest["counts"], "out_dir": str(args.out_dir)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
