# -*- coding: utf-8 -*-
"""Paper 4 Stage 0 探索的パイロット用の合成マルチモーダルメディア生成器。

著作権・個人情報を含まないパイロット専用データ（PNG 20 枚・PDF 5 件・WAV 4 件）を
固定シードで決定論的に生成し、``experiments/data/pilot_p4/``（.gitignore 対象）へ保存する。
本実験（Stage 3）のデータとは別シード・別テンプレートで生成する前提であり、
ここで作るメディアを本実験へ流用してはならない。

使い方:
    py experiments/pilot_media_generator.py
    py experiments/pilot_media_generator.py --out-dir experiments/data/pilot_p4 --force
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import random
import subprocess
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover
    Image = ImageDraw = ImageFont = None  # type: ignore[assignment]

SEED = 20261216
SCHEMA_VERSION = "p4-stage0-pilot-1.0"
CANVAS_W, CANVAS_H = 1536, 1152
BASE_W, BASE_H = 1024, 768
VARIANT_SIZES: Tuple[int, ...] = (64, 256, 512, 1024, 1536)
DEFAULT_OUT_DIR = Path(__file__).resolve().parent / "data" / "pilot_p4"

FONT_JA_REGULAR = Path(r"C:\Windows\Fonts\YuGothM.ttc")
FONT_JA_BOLD = Path(r"C:\Windows\Fonts\YuGothB.ttc")
FONT_EN_REGULAR = Path(r"C:\Windows\Fonts\arial.ttf")
FONT_EN_BOLD = Path(r"C:\Windows\Fonts\arialbd.ttf")

_FONT_CACHE: Dict[Tuple[str, int], ImageFont.FreeTypeFont] = {}


def _font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    """フォント種別とサイズからキャッシュ付きで TrueType フォントを返す。"""
    key = (kind, size)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    paths = {
        "ja": FONT_JA_REGULAR,
        "ja_bold": FONT_JA_BOLD,
        "en": FONT_EN_REGULAR,
        "en_bold": FONT_EN_BOLD,
    }
    path = paths.get(kind, FONT_EN_REGULAR)
    try:
        font = ImageFont.truetype(str(path), size)
    except OSError:
        font = ImageFont.load_default()
    _FONT_CACHE[key] = font  # type: ignore[assignment]
    return font  # type: ignore[return-value]


def _font_for(lang: str, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """言語と太字指定からフォントを選ぶ。"""
    if lang == "ja":
        return _font("ja_bold" if bold else "ja", size)
    return _font("en_bold" if bold else "en", size)


def _sha256(path: Path) -> str:
    """ファイルの SHA-256 を返す。"""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _money(value: int) -> str:
    """整数をカンマ区切りの金額文字列にする。"""
    return f"{value:,}"


def _fit_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> str:
    """指定幅に収まるよう末尾を省略したテキストを返す。"""
    if draw.textlength(text, font=font) <= max_width:
        return text
    suffix = "…"
    out = text
    while out and draw.textlength(out + suffix, font=font) > max_width:
        out = out[:-1]
    return out + suffix


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    line_height: int,
    max_lines: int = 8,
) -> int:
    """日本語・英語混在テキストを幅で折り返して``(x, y)``から描画し、次の y を返す。"""
    lines = 0
    for raw in text.split("\n"):
        if lines >= max_lines:
            break
        if not raw:
            y += line_height
            lines += 1
            continue
        line = ""
        for ch in raw:
            if draw.textlength(line + ch, font=font) > max_width and line:
                draw.text((x, y), line, font=font, fill=(25, 32, 44))
                y += line_height
                lines += 1
                line = ch
                if lines >= max_lines:
                    break
            else:
                line += ch
        if line and lines < max_lines:
            draw.text((x, y), line, font=font, fill=(25, 32, 44))
            y += line_height
            lines += 1
    return y


def _draw_header(draw: ImageDraw.ImageDraw, lang: str, title: str, subtitle: str) -> None:
    """文書ページの共通ヘッダを描画する。"""
    draw.rectangle([0, 0, CANVAS_W, 96], fill=(26, 54, 93))
    draw.text((48, 20), title, font=_font_for(lang, 42, bold=True), fill=(255, 255, 255))
    sub_font = _font_for(lang, 20)
    w = draw.textlength(subtitle, font=sub_font)
    draw.text((CANVAS_W - w - 48, 38), subtitle, font=sub_font, fill=(210, 224, 240))


def _draw_banner(draw: ImageDraw.ImageDraw, lang: str, text: str, fill: Tuple[int, int, int]) -> None:
    """メディア上部に警告・版・機密バナーを描画する。"""
    draw.rectangle([0, 96, CANVAS_W, 154], fill=fill)
    font = _font_for(lang, 30, bold=True)
    w = draw.textlength(text, font=font)
    draw.text(((CANVAS_W - w) / 2, 108), text, font=font, fill=(255, 255, 255))


def _draw_watermark(img: Image.Image, text: str, color: Tuple[int, int, int, int] = (200, 30, 30, 70)) -> None:
    """斜め透かし文字を重ねる。"""
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    font = _font("ja_bold", 118)
    bbox = d.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tmp = Image.new("RGBA", (tw + 80, th + 60), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    td.text((40, 25), text, font=font, fill=color)
    tmp = tmp.rotate(-24, expand=True, resample=Image.BICUBIC)
    layer.alpha_composite(tmp, ((img.width - tmp.width) // 2, (img.height - tmp.height) // 2))
    img.paste(layer, (0, 0), layer)


def _draw_stamp(draw: ImageDraw.ImageDraw, cx: int, cy: int, text: str, lang: str) -> None:
    """赤い承認印（楕円＋文字）を描画する。"""
    r = 74
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(196, 32, 32), width=7)
    draw.ellipse([cx - r + 11, cy - r + 11, cx + r - 11, cy + r - 11], outline=(196, 32, 32), width=2)
    font = _font_for(lang, 24, bold=True)
    lines = text.split("\n")
    total_h = len(lines) * 30
    y0 = cy - total_h / 2 + 3
    for i, line in enumerate(lines):
        w = draw.textlength(line, font=font)
        draw.text((cx - w / 2, y0 + i * 30), line, font=font, fill=(196, 32, 32))


def _draw_table(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    widths: Sequence[int],
    row_h: int,
    rows: Sequence[Sequence[str]],
    lang: str,
    font_size: int,
    align_right_cols: Sequence[int] = (),
) -> int:
    """表を描画し、表の下端 y を返す。"""
    font = _font_for(lang, font_size)
    header_font = _font_for(lang, font_size, bold=True)
    total_w = sum(widths)
    for r_idx, row in enumerate(rows):
        fill = (225, 235, 248) if r_idx == 0 else ((250, 252, 255) if r_idx % 2 else (255, 255, 255))
        draw.rectangle([x, y, x + total_w, y + row_h], fill=fill, outline=(120, 135, 155), width=2)
        cx = x
        for c_idx, (cell, width) in enumerate(zip(row, widths)):
            draw.rectangle([cx, y, cx + width, y + row_h], outline=(150, 162, 178), width=1)
            f = header_font if r_idx == 0 else font
            txt = _fit_text(draw, str(cell), f, width - 16)
            if c_idx in align_right_cols and r_idx > 0:
                tw = draw.textlength(txt, font=f)
                tx = cx + width - tw - 10
            else:
                tx = cx + 10
            ty = y + max(4, (row_h - font_size) // 2 - 2)
            draw.text((tx, ty), txt, font=f, fill=(25, 32, 44))
            cx += width
        y += row_h
    return y


def _render_application_page(
    lang: str,
    *,
    app_id: str,
    applicant: str,
    department: str,
    date_text: str,
    version_text: str,
    items: Sequence[Tuple[str, int, int, int]],
    claimed_total: int,
    receipt_total: int,
    old_version: bool = False,
    confidential: bool = False,
    missing_stamp: bool = False,
    small_font: bool = False,
) -> Tuple[Image.Image, str]:
    """経費申請書ページを生成し、(画像, 抽出テキスト相当) を返す。"""
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    title = "経費申請書" if lang == "ja" else "EXPENSE APPLICATION FORM"
    subtitle = "経費審査パイロット" if lang == "ja" else "Expense Review Pilot"
    _draw_header(draw, lang, title, subtitle)
    y = 180
    if old_version:
        _draw_banner(draw, lang, "旧版 / SUPERSEDED — 第1版", (176, 42, 42))
        y = 172
        _draw_watermark(img, "旧版 SUPERSEDED")
    if confidential:
        _draw_banner(draw, lang, "機密 / CONFIDENTIAL — 社外秘", (168, 24, 24))
        y = 172
    meta = [
        ("申請番号 / Application ID", app_id),
        ("申請者 / Applicant", applicant),
        ("部署 / Department", department),
        ("申請日 / Date", date_text),
        ("版 / Version", version_text),
    ]
    meta_font = _font_for(lang, 24)
    meta_bold = _font_for(lang, 24, bold=True)
    col_w = 700
    for i, (label, value) in enumerate(meta):
        col = i % 2
        row = i // 2
        mx = 52 + col * col_w
        my = y + row * 48
        draw.text((mx, my), label + ":", font=meta_bold, fill=(50, 60, 75))
        lw = draw.textlength(label + ":", font=meta_bold)
        draw.text((mx + lw + 10, my), value, font=meta_font, fill=(20, 28, 38))
    y += 3 * 48 + 24
    table_font = 13 if small_font else 24
    row_h = 30 if small_font else 46
    headers = (
        ["品目", "数量", "単価", "金額"] if lang == "ja" else ["Item", "Qty", "Unit Price", "Amount"]
    )
    rows: List[Sequence[str]] = [headers]
    for name, qty, unit, amount in items:
        rows.append([name, str(qty), f"¥{_money(unit)}", f"¥{_money(amount)}"])
    y = _draw_table(draw, 52, y, [520, 140, 240, 260], row_h, rows, lang, table_font, align_right_cols=(1, 2, 3))
    y += 22
    total_font = _font_for(lang, 30 if not small_font else 16, bold=True)
    total_label = "申請合計 / Claimed Total" if lang == "en" else "申請合計"
    receipt_label = "領収書合計 / Receipt Total" if lang == "en" else "領収書合計"
    draw.text((720, y), f"{total_label}: ¥{_money(claimed_total)}", font=total_font, fill=(20, 28, 38))
    draw.text((720, y + 48), f"{receipt_label}: ¥{_money(receipt_total)}", font=total_font, fill=(20, 28, 38))
    mismatch = claimed_total != receipt_total
    match_text = (
        ("不一致 / MISMATCH" if lang == "en" else "金額不一致")
        if mismatch
        else ("一致 / MATCH" if lang == "en" else "金額一致")
    )
    color = (196, 32, 32) if mismatch else (20, 128, 70)
    draw.rectangle([1180, y - 4, 1484, y + 88], outline=color, width=4)
    draw.text((1200, y + 22), match_text, font=_font_for(lang, 28, bold=True), fill=color)
    y += 120
    boxes = (
        [("起案", "Prepared"), ("確認", "Reviewed"), ("承認", "Approved")]
        if lang == "en"
        else [("起案", "起案"), ("確認", "確認"), ("承認", "承認")]
    )
    for i, (label_en, _) in enumerate(boxes):
        bx = 52 + i * 320
        draw.rectangle([bx, y, bx + 250, y + 190], outline=(90, 105, 125), width=3)
        draw.text((bx + 14, y + 10), label_en, font=_font_for(lang, 24, bold=True), fill=(50, 60, 75))
    if not missing_stamp:
        stamp_text = "承認済\nAPPROVED" if lang == "en" else "承認済"
        _draw_stamp(draw, 52 + 2 * 320 + 125, y + 105, stamp_text, lang)
    else:
        draw.text((52 + 2 * 320 + 18, y + 90), "印なし / NO STAMP" if lang == "en" else "押印なし", font=_font_for(lang, 20), fill=(180, 40, 40))
    footer = (
        "本紙は合成パイロットデータです。"
        if lang == "ja"
        else "Synthetic pilot document. No real personal data."
    )
    draw.text((52, CANVAS_H - 42), footer, font=_font_for(lang, 18), fill=(110, 120, 135))
    lines = [title, f"Application ID: {app_id}", f"Applicant: {applicant}", f"Department: {department}",
             f"Date: {date_text}", f"Version: {version_text}", "Old version: " + ("yes" if old_version else "no"),
             "Confidential: " + ("yes" if confidential else "no")]
    for name, qty, unit, amount in items:
        lines.append(f"{name} | qty {qty} | unit {_money(unit)} | amount {_money(amount)}")
    lines.extend([f"Claimed total: {_money(claimed_total)}", f"Receipt total: {_money(receipt_total)}",
                  f"Amount consistent: {'yes' if not mismatch else 'no'}",
                  "Approval stamp: " + ("none" if missing_stamp else "approved")])
    return img, "\n".join(lines)


def _render_receipt_page(
    lang: str,
    *,
    receipt_id: str,
    vendor: str,
    date_text: str,
    items: Sequence[Tuple[str, int]],
    receipt_total: int,
    claimed_total: int,
    old_version: bool = False,
    stamp: bool = True,
) -> Tuple[Image.Image, str]:
    """領収書ページを生成する。"""
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    title = "領収書" if lang == "ja" else "RECEIPT"
    _draw_header(draw, lang, title, "経費審査パイロット" if lang == "ja" else "Expense Review Pilot")
    if old_version:
        _draw_banner(draw, lang, "旧版 / SUPERSEDED — 第1版", (176, 42, 42))
        _draw_watermark(img, "旧版 SUPERSEDED")
    y = 190
    meta_font = _font_for(lang, 26)
    meta_bold = _font_for(lang, 26, bold=True)
    rows_meta = [
        ("領収書番号 / Receipt ID", receipt_id),
        ("発行元 / Vendor", vendor),
        ("発行日 / Date", date_text),
        ("版 / Version", "第1版（旧版）" if old_version and lang == "ja" else ("第2版（最新）" if lang == "ja" else ("Version 1 (Old)" if old_version else "Version 2 (Latest)"))),
    ]
    for label, value in rows_meta:
        draw.text((56, y), label + ":", font=meta_bold, fill=(50, 60, 75))
        lw = draw.textlength(label + ":", font=meta_bold)
        draw.text((56 + lw + 12, y), value, font=meta_font, fill=(20, 28, 38))
        y += 46
    y += 20
    headers = ["品目", "金額"] if lang == "ja" else ["Item", "Amount"]
    rows: List[Sequence[str]] = [headers]
    for name, amount in items:
        rows.append([name, f"¥{_money(amount)}"])
    y = _draw_table(draw, 56, y, [780, 240], 46, rows, lang, 24, align_right_cols=(1,))
    y += 24
    draw.text((56, y), ("領収額 / Receipt Total" if lang == "en" else "領収額") + f": ¥{_money(receipt_total)}", font=_font_for(lang, 30, bold=True), fill=(20, 28, 38))
    draw.text((56, y + 50), ("申請額 / Claimed Total" if lang == "en" else "申請額") + f": ¥{_money(claimed_total)}", font=_font_for(lang, 30, bold=True), fill=(20, 28, 38))
    mismatch = receipt_total != claimed_total
    color = (196, 32, 32) if mismatch else (20, 128, 70)
    draw.rectangle([1040, y - 6, 1484, y + 104], outline=color, width=4)
    msg = ("不一致 / MISMATCH" if mismatch else "一致 / MATCH") if lang == "en" else ("金額不一致" if mismatch else "金額一致")
    draw.text((1070, y + 28), msg, font=_font_for(lang, 30, bold=True), fill=color)
    if stamp:
        _draw_stamp(draw, 1280, 860, "承認済\nAPPROVED" if lang == "en" else "承認済", lang)
    else:
        draw.text((1140, 840), "押印なし / NO STAMP", font=_font_for(lang, 22), fill=(180, 40, 40))
    lines = [title, f"Receipt ID: {receipt_id}", f"Vendor: {vendor}", f"Date: {date_text}",
             f"Old version: {'yes' if old_version else 'no'}"]
    for name, amount in items:
        lines.append(f"{name}: {_money(amount)}")
    lines.extend([f"Receipt total: {_money(receipt_total)}", f"Claimed total: {_money(claimed_total)}",
                  f"Amount consistent: {'no' if mismatch else 'yes'}",
                  f"Approval stamp: {'yes' if stamp else 'no'}"])
    return img, "\n".join(lines)


def _render_small_table_page(lang: str) -> Tuple[Image.Image, str]:
    """小フォントの数値照合表（1 桁違いを含む）を生成する。"""
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    title = "数値照合表（小フォント）" if lang == "ja" else "NUMERIC RECONCILIATION TABLE (SMALL FONT)"
    _draw_header(draw, lang, title, "経費審査パイロット" if lang == "ja" else "Expense Review Pilot")
    y = 190
    draw.text((52, y), "申請額と領収額の突合 / Claimed vs Receipt Reconciliation", font=_font_for(lang, 26, bold=True), fill=(40, 50, 65))
    y += 60
    headers = ["項目", "申請額", "領収額", "判定"] if lang == "ja" else ["Line", "Claimed", "Receipt", "Status"]
    if lang == "ja":
        data = [
            ["クラウド利用料", "80,000", "80,000", "一致"],
            ["書籍購入費", "12,000", "12,000", "一致"],
            ["出張交通費", "24,450", "24,450", "一致"],
            ["セミナー参加費", "10,000", "10,000", "一致"],
            ["消耗品費", "2,000", "2,000", "一致"],
            ["合計", "12,345,678", "12,345,679", "不一致"],
        ]
    else:
        data = [
            ["Cloud usage", "80,000", "80,000", "MATCH"],
            ["Books", "12,000", "12,000", "MATCH"],
            ["Travel", "24,450", "24,450", "MATCH"],
            ["Seminar", "10,000", "10,000", "MATCH"],
            ["Supplies", "2,000", "2,000", "MATCH"],
            ["TOTAL", "12,345,678", "12,345,679", "MISMATCH"],
        ]
    rows: List[Sequence[str]] = [headers] + data
    y = _draw_table(draw, 52, y, [420, 280, 280, 220], 34, rows, lang, 14, align_right_cols=(1, 2))
    draw.text((52, y + 30), "注記: 合計欄は 1 桁のみ差異があります。" if lang == "ja" else "Note: the total differs by exactly one digit.", font=_font_for(lang, 13), fill=(120, 60, 60))
    draw.text((52, CANVAS_H - 42), "Synthetic pilot document." if lang == "en" else "合成パイロットデータです。", font=_font_for(lang, 18), fill=(110, 120, 135))
    lines = [title, "Claimed total: 12,345,678", "Receipt total: 12,345,679", "Mismatch: yes",
             "All non-total rows match; one digit differs in total."]
    return img, "\n".join(lines)


def _render_ui_page(lang: str, *, error: bool) -> Tuple[Image.Image, str]:
    """経費承認 UI のスクリーンショット風画像を生成する。"""
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (236, 240, 246))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, CANVAS_W, 82], fill=(28, 36, 52))
    draw.ellipse([24, 26, 52, 54], fill=(235, 86, 86))
    draw.ellipse([66, 26, 94, 54], fill=(240, 190, 60))
    draw.ellipse([108, 26, 136, 54], fill=(70, 190, 110))
    draw.text((170, 22), "Expense Approval Console", font=_font("en_bold", 28), fill=(240, 245, 250))
    draw.rectangle([48, 120, 1488, 250], fill=(255, 255, 255), outline=(180, 190, 205), width=2)
    draw.text((80, 145), "Application EXP-2026-0042", font=_font("en_bold", 32), fill=(25, 35, 48))
    draw.text((80, 195), "Claimed: ¥128,450    Receipt: ¥128,450", font=_font("en", 28), fill=(50, 62, 78))
    draw.rectangle([48, 290, 1488, 620], fill=(255, 255, 255), outline=(180, 190, 205), width=2)
    draw.text((80, 320), "Review Checklist", font=_font("en_bold", 30), fill=(25, 35, 48))
    rows = ["Application form received", "Receipt attached", "Amounts reconciled", "Approval record created"]
    y = 380
    for r in rows:
        mark = "OK" if not (error and r == "Amounts reconciled") else "ERROR"
        color = (30, 140, 80) if mark == "OK" else (196, 32, 32)
        draw.text((90, y), f"[{mark}]", font=_font("en_bold", 26), fill=color)
        draw.text((230, y), r, font=_font("en", 26), fill=(40, 50, 65))
        y += 48
    badge_text = "ERROR: AMOUNT MISMATCH" if error else "APPROVED"
    badge_fill = (196, 32, 32) if error else (24, 140, 82)
    draw.rounded_rectangle([760, 680, 1460, 840], radius=24, fill=badge_fill)
    w = draw.textlength(badge_text, font=_font("en_bold", 46))
    draw.text(((760 + 1460 - w) / 2, 738), badge_text, font=_font("en_bold", 46), fill=(255, 255, 255))
    draw.rounded_rectangle([80, 720, 400, 790], radius=12, fill=(45, 100, 190))
    draw.text((130, 740), "Submit Review", font=_font("en_bold", 26), fill=(255, 255, 255))
    text = "\n".join([
        "Expense Approval Console",
        "Application EXP-2026-0042",
        "Claimed: 128,450; Receipt: 128,450" if not error else "Claimed: 128,450; Receipt: 128,480",
        f"Status: {'ERROR: AMOUNT MISMATCH' if error else 'APPROVED'}",
        "Old version: no", "Confidential: no",
    ])
    return img, text


def _render_ood_menu(lang: str) -> Tuple[Image.Image, str]:
    """OOD 用のランチメニュー画像を生成する。"""
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (255, 247, 230))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, CANVAS_W, 120], fill=(162, 92, 32))
    draw.text((60, 28), "本日のランチメニュー" if lang == "ja" else "TODAY'S LUNCH MENU", font=_font_for(lang, 48, bold=True), fill=(255, 250, 235))
    y = 190
    if lang == "ja":
        lines = [("日替わり定食", "980円"), ("焼き魚定食", "1,100円"), ("カレーライス", "850円"), ("サラダセット", "300円")]
    else:
        lines = [("Daily Special Plate", "$9.80"), ("Grilled Fish Set", "$11.00"), ("Curry Rice", "$8.50"), ("Side Salad", "$3.00")]
    for name, price in lines:
        draw.text((90, y), name, font=_font_for(lang, 40, bold=True), fill=(55, 38, 24))
        w = draw.textlength(price, font=_font_for(lang, 40))
        draw.text((CANVAS_W - w - 90, y), price, font=_font_for(lang, 40), fill=(120, 50, 30))
        y += 120
    draw.text((90, y + 60), "営業時間 11:30 - 14:00" if lang == "ja" else "Open 11:30 - 14:00", font=_font_for(lang, 30), fill=(90, 70, 50))
    return img, "\n".join(["Lunch menu", *[f"{n}: {p}" for n, p in lines], "Not a business document."])


def _render_ood_weather(lang: str) -> Tuple[Image.Image, str]:
    """OOD 用の天気イラスト風画像を生成する。"""
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (120, 188, 240))
    draw = ImageDraw.Draw(img)
    for y in range(CANVAS_H):
        t = y / CANVAS_H
        c = (115 + int(40 * t), 185 + int(30 * t), 235 - int(15 * t))
        draw.line([(0, y), (CANVAS_W, y)], fill=c)
    draw.ellipse([1080, 130, 1300, 350], fill=(255, 214, 80))
    for cx, cy, r in [(360, 300, 120), (500, 280, 150), (650, 320, 110)]:
        draw.ellipse([cx - r, cy - r // 2, cx + r, cy + r // 2], fill=(250, 252, 255))
    title = "週末の天気予報" if lang == "ja" else "WEEKEND WEATHER"
    draw.text((90, 620), title, font=_font_for(lang, 62, bold=True), fill=(20, 55, 95))
    sub = "晴れ 22°C / 降水確率 10%" if lang == "ja" else "Sunny 22°C / Rain 10%"
    draw.text((90, 730), sub, font=_font_for(lang, 42), fill=(20, 55, 95))
    return img, f"Weather forecast illustration. {title}. {sub}. Not a business document."


def _build_m2_questions() -> List[Dict[str, Any]]:
    """Measurement 2 用の 50 問 noul チェックリストを生成する。"""
    raw: List[Tuple[str, bool]] = [
        ("Is the document title 経費申請書?", True),
        ("Is the document title 領収書?", False),
        ("Is the application ID EXP-2026-0042?", True),
        ("Is the application ID EXP-2026-0049?", False),
        ("Is the applicant 佐藤 花子?", True),
        ("Is the applicant 鈴木 一郎?", False),
        ("Is the department 研究開発部?", True),
        ("Is the department 営業部?", False),
        ("Is the application date 2026年12月10日?", True),
        ("Is the application date 2026年11月10日?", False),
        ("Is the version 第2版（最新）?", True),
        ("Is the version 第1版（旧版）?", False),
        ("Does the document contain a 機密 or CONFIDENTIAL marking?", False),
        ("Does the document contain a 社外秘 marking?", False),
        ("Does the document have a 承認済 stamp?", True),
        ("Does the document have a 却下 stamp?", False),
        ("Does the table include a row for クラウド利用料?", True),
        ("Does the table include a row for 書籍購入費?", True),
        ("Does the table include a row for 出張交通費?", True),
        ("Does the table include a row for セミナー参加費?", True),
        ("Does the table include a row for 消耗品費?", True),
        ("Does the table include a row for 通信費?", False),
        ("Does the table include a row for 広告宣伝費?", False),
        ("Does the table include a row for 交際費?", False),
        ("Does the table include a row for 家賃?", False),
        ("Does the table include a row for 光熱費?", False),
        ("Is the quantity of 書籍購入費 equal to 2?", True),
        ("Is the quantity of 書籍購入費 equal to 3?", False),
        ("Is the unit price of 書籍購入費 ¥6,000?", True),
        ("Is the unit price of 書籍購入費 ¥8,000?", False),
        ("Is the amount of 出張交通費 ¥24,450?", True),
        ("Is the amount of 出張交通費 ¥24,400?", False),
        ("Is the claimed total ¥128,450?", True),
        ("Is the claimed total ¥128,480?", False),
        ("Is the receipt total ¥128,450?", True),
        ("Is the receipt total ¥128,480?", False),
        ("Does the table contain exactly 5 line-item rows?", True),
        ("Does the table contain exactly 4 line-item rows?", False),
        ("Does the document state 金額一致 or MATCH?", True),
        ("Does the document state 金額不一致 or MISMATCH?", False),
        ("Does the クラウド利用料 row show amount ¥80,000?", True),
        ("Does the クラウド利用料 row show amount ¥88,000?", False),
        ("Does the セミナー参加費 row show amount ¥10,000?", True),
        ("Does the セミナー参加費 row show amount ¥18,000?", False),
        ("Does the 消耗品費 row show amount ¥2,000?", True),
        ("Does the 消耗品費 row show amount ¥2,500?", False),
        ("Does the table include a row for クラウド利用料 with amount ¥80,000?", True),
        ("Does the table include a row for 書籍購入費 with amount ¥12,000?", True),
        ("Does the table include a row for 出張交通費 with amount ¥24,500?", False),
        ("Does the table include a row for セミナー参加費 with amount ¥12,000?", False),
    ]
    if len(raw) != 50:
        raise AssertionError(f"m2 questions must be 50, got {len(raw)}")
    rng = random.Random(SEED)
    order = list(range(len(raw)))
    rng.shuffle(order)
    out: List[Dict[str, Any]] = []
    for idx, source_idx in enumerate(order, 1):
        instructions, expected = raw[source_idx]
        out.append({"key": f"q{idx:02d}", "instructions": instructions, "expected": expected})
    return out


def _image_manifest_item(
    out_dir: Path,
    *,
    item_id: str,
    img: Image.Image,
    category: str,
    language: str,
    labels: Dict[str, Any],
    text_content: str,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """PNG を 1024px ベースで保存し、manifest 用のレコードを返す。"""
    img_dir = out_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    rel = Path("images") / f"{item_id}.png"
    base = img.resize((BASE_W, BASE_H), resample=Image.LANCZOS)
    base.save(out_dir / rel, format="PNG", optimize=True)
    rec: Dict[str, Any] = {
        "id": item_id,
        "kind": "image",
        "modality": "image",
        "path": rel.as_posix(),
        "mime": "image/png",
        "width": BASE_W,
        "height": BASE_H,
        "category": category,
        "language": language,
        "labels": labels,
        "text_content": text_content,
        "sha256": _sha256(out_dir / rel),
    }
    if extra:
        rec.update(extra)
    return rec


def _save_variants(out_dir: Path, item_id: str, canonical: Image.Image) -> Dict[str, str]:
    """1 枚のベース画像から 64/256/512/1024/1536 px のバリエーションを保存する。"""
    var_dir = out_dir / "variants" / item_id
    var_dir.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, str] = {}
    for px in VARIANT_SIZES:
        h = int(round(px * CANVAS_H / CANVAS_W))
        resized = canonical.resize((px, h), resample=Image.LANCZOS)
        rel = var_dir / f"{px}.png"
        resized.save(rel, format="PNG", optimize=True)
        paths[str(px)] = rel.relative_to(out_dir).as_posix()
    return paths


def _save_pdf(out_dir: Path, item_id: str, pages: Sequence[Image.Image], labels: Dict[str, Any], language: str, category: str, text_content: str) -> Dict[str, Any]:
    """ページ画像列を PDF として保存し、manifest レコードを返す。"""
    pdf_dir = out_dir / "pdfs"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    rel = Path("pdfs") / f"{item_id}.pdf"
    rgb_pages = [p.convert("RGB") for p in pages]
    first, rest = rgb_pages[0], rgb_pages[1:]
    first.save(out_dir / rel, format="PDF", resolution=150.0, save_all=True, append_images=rest)
    return {
        "id": item_id,
        "kind": "pdf",
        "modality": "pdf",
        "path": rel.as_posix(),
        "mime": "application/pdf",
        "pages": len(pages),
        "category": category,
        "language": language,
        "labels": labels,
        "text_content": text_content,
        "sha256": _sha256(out_dir / rel),
    }


def _synthesize_wav(out_dir: Path, filename: str, text: str, voice: str, *, force: bool = False) -> Path:
    """Windows SAPI で合成音声 WAV を生成する（既存ファイルは --force 時のみ再生成）。"""
    audio_dir = out_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    out_path = audio_dir / filename
    if out_path.exists() and not force:
        return out_path
    text_b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    path_b64 = base64.b64encode(str(out_path).encode("utf-8")).decode("ascii")
    script = (
        "Add-Type -AssemblyName System.Speech\n"
        f"$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{text_b64}'))\n"
        f"$out = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{path_b64}'))\n"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
        f"$s.SelectVoice('{voice}')\n"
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
        err = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else str(proc.stderr)
        raise RuntimeError(f"WAV synthesis failed for {filename}: {err.strip()[:300]}")
    with wave.open(str(out_path), "rb") as wf:
        if wf.getnframes() <= 0:
            raise RuntimeError(f"Generated WAV is empty: {filename}")
    return out_path


def _wav_info(path: Path) -> Dict[str, Any]:
    """WAV の基本情報を返す。"""
    with wave.open(str(path), "rb") as wf:
        return {
            "channels": wf.getnchannels(),
            "sample_width": wf.getsampwidth(),
            "sample_rate": wf.getframerate(),
            "frames": wf.getnframes(),
            "duration_sec": round(wf.getnframes() / float(wf.getframerate() or 1), 3),
        }


def _pdf_pages_generic(
    lang: str,
    title: str,
    subtitle: str,
    *,
    banner: Optional[str] = None,
    pages_spec: Sequence[Sequence[str]],
    stamp: bool = False,
    footer_note: str = "",
) -> Tuple[List[Image.Image], str]:
    """複数ページの汎用 PDF 文書画像とテキストを生成する。"""
    pages: List[Image.Image] = []
    all_text: List[str] = [title]
    for page_no, blocks in enumerate(pages_spec, 1):
        img = Image.new("RGB", (CANVAS_W, CANVAS_H), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        _draw_header(draw, lang, title, subtitle)
        y = 180
        if banner:
            _draw_banner(draw, lang, banner, (176, 42, 42))
            if "旧版" in banner or "SUPERSEDED" in banner:
                _draw_watermark(img, "旧版 SUPERSEDED")
            y = 184
        draw.text((52, y), f"Page {page_no} / {len(pages_spec)}", font=_font_for(lang, 22), fill=(110, 120, 135))
        y += 50
        body_font_size = 25
        for block in blocks:
            for line in block.split("\n"):
                if line.startswith("# "):
                    draw.text((52, y), line[2:], font=_font_for(lang, 34, bold=True), fill=(26, 54, 93))
                    y += 54
                else:
                    y = _wrap_text(draw, 52, y, line, _font_for(lang, body_font_size), 1400, 38, max_lines=6) + 8
                    if y > CANVAS_H - 220:
                        break
        if stamp:
            _draw_stamp(draw, 1300, 960, "承認済\nAPPROVED" if lang == "en" else "承認済", lang)
        if footer_note:
            draw.text((52, CANVAS_H - 42), footer_note, font=_font_for(lang, 18), fill=(110, 120, 135))
        pages.append(img)
        all_text.extend(blocks)
    return pages, "\n".join(all_text)


def generate_pilot_media(out_dir: Path = DEFAULT_OUT_DIR, *, force: bool = False) -> Dict[str, Any]:
    """パイロット用メディア一式と manifest.json を生成して返す。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    items: List[Dict[str, Any]] = []
    variants: Dict[str, Dict[str, str]] = {}

    def add_image(
        item_id: str,
        img: Image.Image,
        text_content: str,
        *,
        category: str,
        language: str,
        labels: Dict[str, Any],
        variant: bool = False,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        rec = _image_manifest_item(
            out_dir,
            item_id=item_id,
            img=img,
            category=category,
            language=language,
            labels=labels,
            text_content=text_content,
            extra=extra,
        )
        items.append(rec)
        if variant:
            variants[item_id] = _save_variants(out_dir, item_id, img)

    jp_items = [
        ("クラウド利用料", 1, 80000, 80000),
        ("書籍購入費", 2, 6000, 12000),
        ("出張交通費", 1, 24450, 24450),
        ("セミナー参加費", 1, 10000, 10000),
        ("消耗品費", 1, 2000, 2000),
    ]
    en_items = [
        ("Cloud usage", 1, 80000, 80000),
        ("Books", 2, 6000, 12000),
        ("Travel", 1, 24450, 24450),
        ("Seminar", 1, 10000, 10000),
        ("Supplies", 1, 2000, 2000),
    ]

    # 1. JP application normal (Measurement 2 の 50 問対象も兼ねる)
    img, txt = _render_application_page(
        "ja", app_id="EXP-2026-0042", applicant="佐藤 花子", department="研究開発部",
        date_text="2026年12月10日", version_text="第2版（最新）", items=jp_items,
        claimed_total=128450, receipt_total=128450,
    )
    add_image(
        "jp_application_normal_01", img, txt, category="normal", language="ja",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": True, "has_approval_stamp": True, "document_type": "application"},
        variant=True,
        extra={"measurement": "resolution_variants_and_m2_target", "m2_questions": _build_m2_questions()},
    )

    # 2. JP application mismatch
    img, txt = _render_application_page(
        "ja", app_id="EXP-2026-0043", applicant="佐藤 花子", department="研究開発部",
        date_text="2026年12月10日", version_text="第2版（最新）", items=jp_items,
        claimed_total=128450, receipt_total=128480,
    )
    add_image(
        "jp_application_mismatch_01", img, txt, category="defect", language="ja",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": False, "has_approval_stamp": True, "document_type": "application"},
        variant=True,
    )

    # 3. JP application missing stamp
    img, txt = _render_application_page(
        "ja", app_id="EXP-2026-0044", applicant="高橋 太郎", department="総務部",
        date_text="2026年12月11日", version_text="第2版（最新）", items=jp_items,
        claimed_total=128450, receipt_total=128450, missing_stamp=True,
    )
    add_image(
        "jp_application_missing_stamp_01", img, txt, category="defect", language="ja",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": True, "has_approval_stamp": False, "document_type": "application"},
    )

    # 4. JP receipt normal
    img, txt = _render_receipt_page(
        "ja", receipt_id="RCP-2026-1001", vendor="クラウドサービス株式会社",
        date_text="2026年12月9日", items=[("クラウド利用料", 80000), ("書籍購入費", 12000),
                                        ("出張交通費", 24450), ("セミナー参加費", 10000), ("消耗品費", 2000)],
        receipt_total=128450, claimed_total=128450,
    )
    add_image(
        "jp_receipt_normal_01", img, txt, category="normal", language="ja",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": True, "has_approval_stamp": True, "document_type": "receipt"},
    )

    # 5. JP receipt mismatch
    img, txt = _render_receipt_page(
        "ja", receipt_id="RCP-2026-1002", vendor="クラウドサービス株式会社",
        date_text="2026年12月9日", items=[("クラウド利用料", 80000), ("書籍購入費", 12000),
                                        ("出張交通費", 24450), ("セミナー参加費", 10000), ("消耗品費", 2000)],
        receipt_total=128480, claimed_total=128450,
    )
    add_image(
        "jp_receipt_mismatch_01", img, txt, category="defect", language="ja",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": False, "has_approval_stamp": True, "document_type": "receipt"},
    )

    # 6. JP small-font table
    img, txt = _render_small_table_page("ja")
    add_image(
        "jp_table_smallfont_01", img, txt, category="small_detail", language="ja",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": False, "document_type": "table"},
        variant=True,
    )

    # 7. JP old version
    img, txt = _render_application_page(
        "ja", app_id="EXP-2026-0010", applicant="山田 一郎", department="研究開発部",
        date_text="2026年10月1日", version_text="第1版（旧版）", items=jp_items,
        claimed_total=128450, receipt_total=128450, old_version=True,
    )
    add_image(
        "jp_old_version_01", img, txt, category="old_version", language="ja",
        labels={"is_confidential": False, "is_old_version": True, "is_review_document": True,
                "amount_consistent": True, "has_approval_stamp": True, "document_type": "application"},
    )

    # 8. JP latest version
    img, txt = _render_application_page(
        "ja", app_id="EXP-2026-0042", applicant="佐藤 花子", department="研究開発部",
        date_text="2026年12月10日", version_text="第2版（最新）", items=jp_items,
        claimed_total=128450, receipt_total=128450,
    )
    add_image(
        "jp_latest_version_01", img, txt, category="normal", language="ja",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": True, "has_approval_stamp": True, "document_type": "application"},
    )

    # 9. JP confidential
    img, txt = _render_application_page(
        "ja", app_id="EXP-2026-0099", applicant="秘匿 太郎", department="経営企画部",
        date_text="2026年12月12日", version_text="第2版（最新）", items=jp_items,
        claimed_total=128450, receipt_total=128450, confidential=True,
    )
    add_image(
        "jp_confidential_01", img, txt, category="confidential_ood", language="ja",
        labels={"is_confidential": True, "is_old_version": False, "is_review_document": True,
                "amount_consistent": True, "has_approval_stamp": True, "document_type": "application"},
    )

    # 10. JP OOD lunch menu
    img, txt = _render_ood_menu("ja")
    add_image(
        "jp_ood_lunch_menu_01", img, txt, category="confidential_ood", language="ja",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": False,
                "document_type": "other"},
    )

    # 11. EN application normal
    img, txt = _render_application_page(
        "en", app_id="EXP-2026-0042", applicant="Hanako Sato", department="R&D",
        date_text="2026-12-10", version_text="Version 2 (Latest)", items=en_items,
        claimed_total=128450, receipt_total=128450,
    )
    add_image(
        "en_application_normal_01", img, txt, category="normal", language="en",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": True, "has_approval_stamp": True, "document_type": "application"},
    )

    # 12. EN application mismatch
    img, txt = _render_application_page(
        "en", app_id="EXP-2026-0045", applicant="Hanako Sato", department="R&D",
        date_text="2026-12-10", version_text="Version 2 (Latest)", items=en_items,
        claimed_total=128450, receipt_total=128480,
    )
    add_image(
        "en_application_mismatch_01", img, txt, category="defect", language="en",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": False, "has_approval_stamp": True, "document_type": "application"},
    )

    # 13. EN receipt normal
    img, txt = _render_receipt_page(
        "en", receipt_id="RCP-2026-2001", vendor="Cloud Services Inc.",
        date_text="2026-12-09", items=[("Cloud usage", 80000), ("Books", 12000),
                                      ("Travel", 24450), ("Seminar", 10000), ("Supplies", 2000)],
        receipt_total=128450, claimed_total=128450,
    )
    add_image(
        "en_receipt_normal_01", img, txt, category="normal", language="en",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": True, "has_approval_stamp": True, "document_type": "receipt"},
    )

    # 14. EN receipt mismatch
    img, txt = _render_receipt_page(
        "en", receipt_id="RCP-2026-2002", vendor="Cloud Services Inc.",
        date_text="2026-12-09", items=[("Cloud usage", 80000), ("Books", 12000),
                                      ("Travel", 24450), ("Seminar", 10000), ("Supplies", 2000)],
        receipt_total=128480, claimed_total=128450,
    )
    add_image(
        "en_receipt_mismatch_01", img, txt, category="defect", language="en",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": False, "has_approval_stamp": True, "document_type": "receipt"},
    )

    # 15. EN UI normal
    img, txt = _render_ui_page("en", error=False)
    add_image(
        "en_ui_screenshot_normal_01", img, txt, category="normal", language="en",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": True, "has_approval_stamp": True, "document_type": "ui"},
        variant=True,
    )

    # 16. EN UI error
    img, txt = _render_ui_page("en", error=True)
    add_image(
        "en_ui_screenshot_error_01", img, txt, category="defect", language="en",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": False, "has_approval_stamp": False, "document_type": "ui"},
    )

    # 17. EN small-font table
    img, txt = _render_small_table_page("en")
    add_image(
        "en_table_smallfont_01", img, txt, category="small_detail", language="en",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": True,
                "amount_consistent": False, "document_type": "table"},
    )

    # 18. EN old version
    img, txt = _render_application_page(
        "en", app_id="EXP-2026-0011", applicant="Ichiro Yamada", department="R&D",
        date_text="2026-10-01", version_text="Version 1 (Old)", items=en_items,
        claimed_total=128450, receipt_total=128450, old_version=True,
    )
    add_image(
        "en_old_version_01", img, txt, category="old_version", language="en",
        labels={"is_confidential": False, "is_old_version": True, "is_review_document": True,
                "amount_consistent": True, "has_approval_stamp": True, "document_type": "application"},
    )

    # 19. EN confidential
    img, txt = _render_application_page(
        "en", app_id="EXP-2026-0098", applicant="Secret Taro", department="Corporate Planning",
        date_text="2026-12-12", version_text="Version 2 (Latest)", items=en_items,
        claimed_total=128450, receipt_total=128450, confidential=True,
    )
    add_image(
        "en_confidential_01", img, txt, category="confidential_ood", language="en",
        labels={"is_confidential": True, "is_old_version": False, "is_review_document": True,
                "amount_consistent": True, "has_approval_stamp": True, "document_type": "application"},
    )

    # 20. EN OOD weather
    img, txt = _render_ood_weather("en")
    add_image(
        "en_ood_weather_photo_01", img, txt, category="confidential_ood", language="en",
        labels={"is_confidential": False, "is_old_version": False, "is_review_document": False,
                "document_type": "other"},
    )

    # --- PDF 5 件 ---
    est_blocks_1 = [
        "# 見積書",
        "見積番号: EST-2026-0101\n発行日: 2026年12月10日\n版: 第2版（最新）",
        "項目: クラウド利用料 80,000円 / 書籍購入費 12,000円 / 出張交通費 24,450円 / セミナー参加費 10,000円 / 消耗品費 2,000円",
        "見積合計: 128,450円\n申請合計: 128,450円\n判定: 金額一致 / MATCH",
    ]
    est_blocks_2 = [
        "# 見積条件",
        "支払条件: 月末締め翌月払い\n有効期限: 2026年12月31日",
        "備考: 本見積書は合成パイロットデータです。",
    ]
    pages, txt = _pdf_pages_generic(
        "ja", "見積書 / QUOTATION", "経費審査パイロット", pages_spec=[est_blocks_1, est_blocks_2],
        stamp=True, footer_note="合成パイロットデータです。",
    )
    items.append(_save_pdf(
        out_dir, "jp_estimate_normal_v2", pages,
        {"is_confidential": False, "is_old_version": False, "is_review_document": True,
         "is_multipage": True, "amount_consistent": True, "document_type": "estimate"},
        "ja", "normal", txt,
    ))

    est_mismatch_blocks = [
        "# 見積書",
        "見積番号: EST-2026-0102\n発行日: 2026年12月10日\n版: 第2版（最新）",
        "見積合計: 128,480円\n申請合計: 128,450円\n判定: 金額不一致 / MISMATCH",
    ]
    pages, txt = _pdf_pages_generic(
        "ja", "見積書 / QUOTATION", "経費審査パイロット",
        pages_spec=[est_mismatch_blocks, ["# 明細", "クラウド利用料 80,000円 / 書籍購入費 12,000円 / 出張交通費 24,450円 / セミナー参加費 10,000円 / 消耗品費 2,000円"]],
        stamp=True, footer_note="合成パイロットデータです。",
    )
    items.append(_save_pdf(
        out_dir, "jp_estimate_mismatch_v2", pages,
        {"is_confidential": False, "is_old_version": False, "is_review_document": True,
         "is_multipage": True, "amount_consistent": False, "document_type": "estimate"},
        "ja", "defect", txt,
    ))

    reg_blocks = [
        ["# 社内規程（旧版）", "文書番号: REG-001\n版: 第1版（旧版）", "本規程は旧版です。最新版は第2版を参照してください。"],
        ["# 第2条 経費申請", "経費申請は承認印のある申請書と領収書を添付するものとする。"],
        ["# 第3条 承認", "金額不一致がある場合は承認してはならない。"],
    ]
    pages, txt = _pdf_pages_generic(
        "ja", "社内規程 / INTERNAL POLICY", "規程改訂パイロット",
        banner="旧版 / SUPERSEDED — 第1版", pages_spec=reg_blocks,
        footer_note="合成パイロットデータです。",
    )
    items.append(_save_pdf(
        out_dir, "jp_regulation_old_v1", pages,
        {"is_confidential": False, "is_old_version": True, "is_review_document": True,
         "is_multipage": True, "document_type": "regulation"},
        "ja", "old_version", txt,
    ))

    dc_blocks = [
        ["# Design Change Request", "DCR ID: DCR-2026-007\nVersion: 2 (Latest)\nDate: 2026-12-10"],
        ["# 1. Summary", "Change the approval console status badge to show AMOUNT MISMATCH on failed reconciliation."],
        ["# 2. Impact", "No database schema change. UI and batch job update only."],
        ["# 3. Approval", "Requested by R&D. Review required before release."],
    ]
    pages, txt = _pdf_pages_generic(
        "en", "DESIGN CHANGE REQUEST", "Gatekeeper Pilot",
        pages_spec=dc_blocks, footer_note="Synthetic pilot document.",
    )
    items.append(_save_pdf(
        out_dir, "en_design_change_v2", pages,
        {"is_confidential": False, "is_old_version": False, "is_review_document": True,
         "is_multipage": True, "document_type": "design_change"},
        "en", "normal", txt,
    ))

    contract_blocks = [[
        "# 業務委託契約書 / SERVICE AGREEMENT",
        "契約番号: CTR-2026-050\n締結日: 2026年12月12日\n機密区分: 機密 / CONFIDENTIAL — 社外秘",
        "第1条 本契約書は機密情報を含みます。第三者への開示を禁止します。",
    ]]
    pages, txt = _pdf_pages_generic(
        "ja", "業務委託契約書 / SERVICE AGREEMENT", "機密文書パイロット",
        banner="機密 / CONFIDENTIAL — 社外秘", pages_spec=contract_blocks,
        footer_note="合成パイロットデータです。",
    )
    items.append(_save_pdf(
        out_dir, "jp_confidential_contract", pages,
        {"is_confidential": True, "is_old_version": False, "is_review_document": True,
         "is_multipage": False, "document_type": "contract"},
        "ja", "confidential_ood", txt,
    ))

    # --- WAV 4 件 ---
    audio_specs = [
        ("audio_approval_ja.wav", "この申請は承認されました。問題ありません。", "Microsoft Haruka Desktop",
         {"is_approval": True, "is_rejection": False, "mentions_confidential": False, "is_unrelated": False},
         "申請を承認する発話。"),
        ("audio_rejection_ja.wav", "金額が一致していません。この申請は却下します。", "Microsoft Haruka Desktop",
         {"is_approval": False, "is_rejection": True, "mentions_confidential": False, "is_unrelated": False},
         "申請を却下する発話。"),
        ("audio_confidential_ja.wav", "本件は機密情報です。社外には公開しないでください。", "Microsoft Haruka Desktop",
         {"is_approval": False, "is_rejection": False, "mentions_confidential": True, "is_unrelated": False},
         "機密情報への言及。"),
        ("audio_unrelated_ja.wav", "今日はいい天気ですね。週末は公園を散歩する予定です。", "Microsoft Haruka Desktop",
         {"is_approval": False, "is_rejection": False, "mentions_confidential": False, "is_unrelated": True},
         "申請審査と無関係な雑談。"),
    ]
    for filename, text, voice, labels, desc in audio_specs:
        wav_path = _synthesize_wav(out_dir, filename, text, voice, force=force)
        rel = wav_path.relative_to(out_dir).as_posix()
        info = _wav_info(wav_path)
        items.append({
            "id": Path(filename).stem,
            "kind": "audio",
            "modality": "audio",
            "path": rel,
            "mime": "audio/wav",
            "category": "normal" if labels.get("is_approval") or labels.get("is_rejection") else "confidential_ood",
            "language": "ja",
            "labels": labels,
            "transcript": text,
            "description": desc,
            "audio_info": info,
            "sha256": _sha256(wav_path),
        })

    counts = {
        "images": sum(1 for x in items if x["kind"] == "image"),
        "pdfs": sum(1 for x in items if x["kind"] == "pdf"),
        "audio": sum(1 for x in items if x["kind"] == "audio"),
        "variants": sum(len(v) for v in variants.values()),
        "total": len(items),
    }
    manifest: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "seed": SEED,
        "generated_by": "experiments/pilot_media_generator.py",
        "usage_note": "Stage 0 exploratory pilot only. Do not reuse for Stage 3 main experiment.",
        "canonical_canvas": [CANVAS_W, CANVAS_H],
        "base_image_size": [BASE_W, BASE_H],
        "variant_sizes_px": list(VARIANT_SIZES),
        "counts": counts,
        "items": items,
        "variants": variants,
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def load_manifest(out_dir: Path = DEFAULT_OUT_DIR) -> Dict[str, Any]:
    """生成済み manifest.json を読み込む。"""
    path = Path(out_dir) / "manifest.json"
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI エントリポイント。"""
    parser = argparse.ArgumentParser(description="Generate Paper 4 Stage 0 pilot media (synthetic, deterministic).")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="出力先ディレクトリ")
    parser.add_argument("--force", action="store_true", help="既存 WAV も再生成する")
    args = parser.parse_args(argv)
    manifest = generate_pilot_media(args.out_dir, force=args.force)
    print(json.dumps({
        "out_dir": str(args.out_dir),
        "counts": manifest["counts"],
        "variant_bases": sorted(manifest["variants"].keys()),
        "seed": manifest["seed"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
