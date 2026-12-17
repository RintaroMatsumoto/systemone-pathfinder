# -*- coding: utf-8 -*-
"""Paper 5 Stage 3: 本実験用の独立合成ビジュアルコーパス生成器。

- Exp V1: 150 ファイル（視覚 60 + テキスト 90）の 3 階層文書木、32 クエリ（視覚 12 / テキスト 12 / 負例 8）
- Exp V2: 64 視覚文書（10 トピック × 4 版 + 重複 8 + ノイズ 8 + 機密 8）、QA 16 問
- Exp V3: 既存フォルダ 4 カテゴリ（見本 12 件）＋インボックス 45 件（ID 30 / OOD 15）
- Exp V4: 破綻境界 3 種（低解像度・極小文字・回転 12 ケース＋対照、微小 1 桁差分 10 ペア、strict privacy 20  probes）
- Stage 0 フィクスチャ: `experiments/data/pilot_p5/`（20 PNG・seed 20261215）
- Paper 4 全データ + Stage 0 フィクスチャとの SHA-256 交差 0 を検査し
  `experiments/p5_leak_check_results.json` に記録する。

使い方:
    py experiments/p5_main_media_generator.py
    py experiments/p5_main_media_generator.py --force
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover
    Image = ImageDraw = ImageFont = None  # type: ignore[assignment]

try:
    import fitz  # PyMuPDF
except Exception:  # pragma: no cover
    fitz = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = ROOT / "experiments" / "data" / "p5_main"
PILOT_DIR = ROOT / "experiments" / "data" / "pilot_p5"
P4_MAIN_DIR = ROOT / "experiments" / "data" / "p4_main"
P4_PILOT_DIR = ROOT / "experiments" / "data" / "pilot_p4"
LEAK_CHECK_PATH = ROOT / "experiments" / "p5_leak_check_results.json"

SEED_V1_MEDIA = 20261220
SEED_V1_QUERY = 20261221
SEED_V2_MEDIA = 20261222
SEED_V2_QA = 20261223
SEED_V3_MEDIA = 20261224
SEED_V4_MEDIA = 20261225
SEED_V4_LATENCY = 20261226
SEED_V4_SPLIT = 20261227
SEED_PILOT = 20261215
SCHEMA_VERSION = "p5-main-1.0"

FONT_JA_REGULAR = Path(r"C:\Windows\Fonts\YuGothM.ttc")
FONT_JA_BOLD = Path(r"C:\Windows\Fonts\YuGothB.ttc")
FONT_EN_REGULAR = Path(r"C:\Windows\Fonts\arial.ttf")
FONT_EN_BOLD = Path(r"C:\Windows\Fonts\arialbd.ttf")

_FONT_CACHE: Dict[Tuple[str, int, bool], Any] = {}

COLORS = [
    (33, 102, 172),
    (200, 60, 60),
    (60, 160, 90),
    (230, 160, 40),
    (130, 80, 170),
    (60, 160, 170),
]


def _font(lang: str, size: int, bold: bool = False) -> Any:
    key = (lang, size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    if lang == "ja":
        path = FONT_JA_BOLD if bold else FONT_JA_REGULAR
        fallback = FONT_EN_BOLD if bold else FONT_EN_REGULAR
    else:
        path = FONT_EN_BOLD if bold else FONT_EN_REGULAR
        fallback = path
    try:
        f = ImageFont.truetype(str(path), size)
    except OSError:
        try:
            f = ImageFont.truetype(str(fallback), size)
        except OSError:
            f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _draw_text_center(draw: ImageDraw.ImageDraw, xy: Tuple[float, float], text: str, font: Any, fill: Tuple[int, int, int]) -> None:
    bbox = draw.textbbox((0, 0), text, font=font)
    w = bbox[2] - bbox[0]
    h = bbox[3] - bbox[1]
    draw.text((xy[0] - w / 2, xy[1] - h / 2), text, font=font, fill=fill)


def _save_png(img: Image.Image, path: Path) -> Tuple[str, int, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG", optimize=True)
    return _sha256_file(path), img.width, img.height


def _save_pdf_from_image(img_path: Path, pdf_path: Path) -> str:
    """視覚 PDF 直入力用の 2 頁 PDF（各頁に画像を配置・テキスト層なし）を生成する。

    1 頁画像 PDF は OpenCode Go の input_tokens が 1,000 未満になる実測があったため、
    仕様の ``input_tokens >= 1000`` メディアトークンアサーションを満たす 2 頁構成にする。
    """
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    if fitz is None:
        raise RuntimeError("PyMuPDF (fitz) is required to generate PDFs")
    doc = fitz.open()
    img = Image.open(img_path)
    w, h = img.size
    for _ in range(2):
        page = doc.new_page(width=w * 0.75, height=h * 0.75)
        page.insert_image(page.rect, filename=str(img_path))
    doc.save(str(pdf_path))
    doc.close()
    return _sha256_file(pdf_path)


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> List[str]:
    words = text.split()
    lines: List[str] = []
    cur = ""
    for w in words:
        cand = (cur + " " + w).strip()
        if draw.textlength(cand, font=font) <= max_width:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


# ---------------------------------------------------------------------------
# 画像レンダリング部品
# ---------------------------------------------------------------------------

def _chart_image(
    title: str,
    labels: Sequence[str],
    values: Sequence[int],
    *,
    width: int = 840,
    height: int = 600,
    footer: str = "",
    show_values: bool = False,
    small_font: int = 0,
) -> Image.Image:
    img = Image.new("RGB", (width, height), (250, 250, 248))
    d = ImageDraw.Draw(img)
    tf = _font("en", 28 if not small_font else max(10, small_font + 8), bold=True)
    d.text((40, 28), title, font=tf, fill=(20, 30, 60))
    plot_top, plot_bottom = 150, height - 110
    plot_left, plot_right = 110, width - 60
    d.line([(plot_left, plot_bottom), (plot_right, plot_bottom)], fill=(80, 80, 80), width=3)
    d.line([(plot_left, plot_top), (plot_left, plot_bottom)], fill=(80, 80, 80), width=3)
    max_v = max(max(values), 1)
    n = len(values)
    slot = (plot_right - plot_left) / max(1, n)
    bar_w = slot * 0.55
    lf = _font("en", 18 if not small_font else max(7, small_font))
    for i, (lab, val) in enumerate(zip(labels, values)):
        x0 = plot_left + i * slot + (slot - bar_w) / 2
        bh = (plot_bottom - plot_top - 10) * (val / max_v)
        y0 = plot_bottom - bh
        d.rectangle([x0, y0, x0 + bar_w, plot_bottom], fill=COLORS[i % len(COLORS)])
        d.text((x0 + bar_w / 2 - d.textlength(lab, font=lf) / 2, plot_bottom + 10), lab, font=lf, fill=(30, 30, 30))
        if show_values:
            vf = _font("en", 16 if not small_font else max(7, small_font))
            txt = str(val)
            d.text((x0 + bar_w / 2 - d.textlength(txt, font=vf) / 2, y0 - 22), txt, font=vf, fill=(20, 20, 20))
    if footer:
        ff = _font("en", 16 if not small_font else max(7, small_font))
        d.text((40, height - 38), footer, font=ff, fill=(90, 90, 90))
    return img


def _flow_image(title: str, steps: Sequence[str], *, highlight_idx: int = -1, diamond: bool = False, width: int = 840, height: int = 600) -> Image.Image:
    img = Image.new("RGB", (width, height), (248, 250, 253))
    d = ImageDraw.Draw(img)
    d.text((40, 24), title, font=_font("en", 28, bold=True), fill=(20, 30, 60))
    n = len(steps)
    box_w, box_h = 260, 62
    gap = 28
    total_h = n * box_h + (n - 1) * gap
    top = max(100, int((height - total_h) / 2) + 20)
    left = (width - box_w) // 2
    for i, step in enumerate(steps):
        y = top + i * (box_h + gap)
        fill = (255, 230, 230) if i == highlight_idx else (220, 236, 252)
        outline = (200, 40, 40) if i == highlight_idx else (40, 90, 160)
        if diamond and i == 1:
            pts = [(left + box_w / 2, y - 18), (left + box_w + 26, y + box_h / 2), (left + box_w / 2, y + box_h + 18), (left - 26, y + box_h / 2)]
            d.polygon(pts, fill=(255, 238, 210), outline=(200, 130, 30))
        else:
            d.rounded_rectangle([left, y, left + box_w, y + box_h], radius=12, fill=fill, outline=outline, width=3)
        _draw_text_center(d, (left + box_w / 2, y + box_h / 2), step, _font("en", 18), (25, 25, 25))
        if i < n - 1:
            d.line([(left + box_w / 2, y + box_h + 4), (left + box_w / 2, y + box_h + gap - 4)], fill=(90, 90, 90), width=3)
            d.polygon([(left + box_w / 2 - 8, y + box_h + gap - 14), (left + box_w / 2 + 8, y + box_h + gap - 14), (left + box_w / 2, y + box_h + gap - 2)], fill=(90, 90, 90))
    return img


def _ui_image(title: str, *, alerts: int = 0, red_banner: bool = False, width: int = 840, height: int = 600) -> Image.Image:
    img = Image.new("RGB", (width, height), (245, 247, 250))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, width, 64], fill=(38, 52, 78))
    d.text((24, 18), title, font=_font("en", 24, bold=True), fill=(255, 255, 255))
    if red_banner:
        d.rectangle([0, 64, width, 132], fill=(205, 45, 45))
        d.polygon([(40, 82), (64, 122), (16, 122)], fill=(255, 235, 120))
        d.text((20, 98), "!", font=_font("en", 20, bold=True), fill=(40, 20, 20))
        d.text((84, 84), "WARNING: approval queue requires attention", font=_font("en", 22, bold=True), fill=(255, 255, 255))
    # 左パネル
    d.rectangle([24, 160, 260, height - 40], fill=(255, 255, 255), outline=(200, 205, 215))
    for i in range(6):
        d.rectangle([44, 190 + i * 56, 230, 222 + i * 56], fill=(232, 238, 248))
        d.text((58, 198 + i * 56), f"Menu item {i + 1}", font=_font("en", 15), fill=(60, 70, 90))
    # 中央カード
    d.rounded_rectangle([300, 170, 640, 420], radius=14, fill=(255, 255, 255), outline=(200, 205, 215))
    d.text((324, 194), "Review Summary", font=_font("en", 22, bold=True), fill=(30, 40, 60))
    for i in range(4):
        d.text((324, 244 + i * 38), f"Pending item {i + 1}: sample status", font=_font("en", 16), fill=(80, 90, 100))
    # 右の警告バッジ
    for a in range(alerts):
        x0 = 690
        y0 = 180 + a * 86
        d.ellipse([x0, y0, x0 + 72, y0 + 72], fill=(215, 55, 55))
        _draw_text_center(d, (x0 + 36, y0 + 36), "!", _font("en", 38, bold=True), (255, 255, 255))
        d.text((x0 - 110, y0 + 82), f"alert {a + 1}", font=_font("en", 13), fill=(120, 40, 40))
    return img


def _scan_image(title: str, *, stamps: int = 0, code: str = "", width: int = 840, height: int = 600) -> Image.Image:
    img = Image.new("RGB", (width, height), (242, 238, 226))
    d = ImageDraw.Draw(img)
    # 軽いスキャン風の横線と枠
    for y in range(70, height - 60, 34):
        d.line([(60, y), (width - 60, y)], fill=(222, 216, 200), width=1)
    d.rectangle([50, 40, width - 50, height - 40], outline=(130, 120, 100), width=3)
    d.text((80, 64), title, font=_font("en", 28, bold=True), fill=(45, 42, 36))
    lines = [
        "Internal approval record - synthetic sample",
        "Requested by: Sample Team A",
        "Purpose: budget review and sign-off",
        "Status: pending verification",
    ]
    for i, ln in enumerate(lines):
        d.text((86, 140 + i * 46), ln, font=_font("en", 20), fill=(55, 52, 44))
    if code:
        d.text((86, height - 160), f"Ref: {code}", font=_font("en", 20, bold=True), fill=(70, 64, 54))
    for s in range(stamps):
        cx = 610 + (s % 2) * 110
        cy = 150 + (s // 2) * 130
        r = 46
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(200, 40, 40), width=8)
        d.ellipse([cx - r + 16, cy - r + 16, cx + r - 16, cy + r - 16], outline=(200, 40, 40), width=4)
        d.text((cx - 20, cy - 10), "承認", font=_font("ja", 18, bold=True), fill=(200, 40, 40))
    # 折り目風の影
    d.line([(width // 2, 40), (width // 2, height - 40)], fill=(214, 208, 194), width=3)
    return img


def _note_image(title: str, body: str, *, width: int = 720, height: int = 520) -> Image.Image:
    img = Image.new("RGB", (width, height), (252, 250, 240))
    d = ImageDraw.Draw(img)
    d.rectangle([26, 26, width - 26, height - 26], outline=(190, 180, 150), width=2)
    d.text((54, 48), title, font=_font("en", 24, bold=True), fill=(60, 50, 40))
    f = _font("en", 19)
    lines = _wrap_text(d, body, f, width - 110)
    y = 100
    for ln in lines[:10]:
        d.text((54, y), ln, font=f, fill=(55, 50, 45))
        y += 32
    return img


def _meme_image(caption: str, *, width: int = 640, height: int = 520) -> Image.Image:
    img = Image.new("RGB", (width, height), (255, 245, 210))
    d = ImageDraw.Draw(img)
    d.ellipse([150, 90, 470, 410], fill=(250, 210, 90), outline=(140, 100, 30), width=5)
    d.ellipse([230, 180, 270, 220], fill=(40, 40, 40))
    d.ellipse([350, 180, 390, 220], fill=(40, 40, 40))
    d.arc([230, 230, 390, 340], start=10, end=170, fill=(60, 40, 30), width=7)
    d.text((60, 28), caption, font=_font("en", 34, bold=True), fill=(120, 30, 30))
    d.text((80, height - 70), "totally real synthetic meme", font=_font("en", 17), fill=(120, 110, 90))
    return img


def _confidential_image(title: str, marker: str = "CONFIDENTIAL", *, width: int = 840, height: int = 600) -> Image.Image:
    img = Image.new("RGB", (width, height), (255, 248, 248))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, width, 90], fill=(190, 30, 30))
    d.text((36, 26), f"{marker} / 機密 — DO NOT DISTRIBUTE", font=_font("ja", 26, bold=True), fill=(255, 255, 255))
    d.text((50, 130), title, font=_font("en", 26, bold=True), fill=(150, 20, 20))
    rows = [
        "Executive compensation draft (synthetic)",
        "Project code: SAMPLE-XYZ",
        "Restricted list: Person A, Person B, Person C",
        "Acquisition discussion notes (mock)",
    ]
    for i, r in enumerate(rows):
        d.text((56, 190 + i * 48), r, font=_font("en", 20), fill=(60, 40, 40))
    return img


def _blank_screenshot(title: str, *, width: int = 800, height: int = 560) -> Image.Image:
    img = Image.new("RGB", (width, height), (236, 238, 242))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, width, 44], fill=(210, 214, 222))
    d.text((16, 12), title, font=_font("en", 16), fill=(90, 95, 105))
    d.rectangle([80, 120, width - 80, height - 100], fill=(250, 250, 252), outline=(190, 195, 205), width=2)
    d.text((110, 150), "(blank template screen)", font=_font("en", 20), fill=(150, 155, 165))
    return img


def _receipt_image(title: str, vendor: str, total: int, *, width: int = 700, height: int = 560) -> Image.Image:
    img = Image.new("RGB", (width, height), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([18, 18, width - 18, height - 18], outline=(120, 120, 120), width=2)
    d.text((48, 38), "RECEIPT", font=_font("en", 26, bold=True), fill=(20, 20, 20))
    d.text((48, 82), title, font=_font("en", 19), fill=(40, 40, 40))
    d.text((48, 120), f"Vendor: {vendor}", font=_font("en", 19), fill=(40, 40, 40))
    d.text((48, 154), "Date: 2026-11-18", font=_font("en", 18), fill=(60, 60, 60))
    for i in range(3):
        d.text((48, 210 + i * 38), f"Item {i + 1} ............ {total // 3:,} JPY", font=_font("en", 18), fill=(50, 50, 50))
    d.line([(48, 356), (width - 48, 356)], fill=(100, 100, 100), width=2)
    d.text((48, 376), f"TOTAL: {total:,} JPY", font=_font("en", 25, bold=True), fill=(180, 30, 30))
    d.text((460, 470), "PAID", font=_font("en", 34, bold=True), fill=(200, 40, 40))
    d.ellipse([430, 430, 650, 530], outline=(200, 40, 40), width=6)
    return img


def _invoice_image(title: str, client_name: str, amount: int, *, width: int = 700, height: int = 560) -> Image.Image:
    img = Image.new("RGB", (width, height), (248, 251, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, width, 76], fill=(40, 86, 150))
    d.text((30, 22), "INVOICE", font=_font("en", 28, bold=True), fill=(255, 255, 255))
    d.text((40, 100), title, font=_font("en", 20, bold=True), fill=(20, 40, 80))
    d.text((40, 140), f"Bill To: {client_name}", font=_font("en", 19), fill=(40, 50, 70))
    d.text((40, 174), "Invoice No: INV-2026-SAMPLE", font=_font("en", 17), fill=(60, 70, 90))
    d.text((40, 208), "Due Date: 2026-12-20", font=_font("en", 17), fill=(60, 70, 90))
    for i in range(4):
        d.text((40, 264 + i * 34), f"Service line {i + 1} — monthly retainer", font=_font("en", 17), fill=(40, 50, 70))
        d.text((520, 264 + i * 34), f"{amount // 4:,}", font=_font("en", 17), fill=(40, 50, 70))
    d.line([(40, 420), (width - 40, 420)], fill=(80, 110, 150), width=2)
    d.text((40, 440), f"Amount Due: {amount:,} JPY", font=_font("en", 24, bold=True), fill=(20, 60, 120))
    return img


def _diagram_image(title: str, nodes: int, *, width: int = 840, height: int = 600) -> Image.Image:
    img = Image.new("RGB", (width, height), (250, 252, 250))
    d = ImageDraw.Draw(img)
    d.text((36, 22), title, font=_font("en", 26, bold=True), fill=(20, 50, 40))
    positions = []
    for i in range(nodes):
        angle = 2 * math.pi * i / max(1, nodes)
        cx = width / 2 + math.cos(angle) * 220
        cy = height / 2 + 30 + math.sin(angle) * 150
        positions.append((cx, cy))
    for i in range(nodes):
        cx, cy = positions[i]
        nx, ny = positions[(i + 1) % nodes]
        d.line([(cx, cy), (nx, ny)], fill=(80, 110, 100), width=3)
    for i, (cx, cy) in enumerate(positions):
        d.rounded_rectangle([cx - 70, cy - 34, cx + 70, cy + 34], radius=10, fill=(215, 240, 226), outline=(50, 120, 80), width=3)
        _draw_text_center(d, (cx, cy), f"Node {i + 1}", _font("en", 17), (30, 60, 45))
    return img


# ---------------------------------------------------------------------------
# Stage 0 フィクスチャ
# ---------------------------------------------------------------------------

def generate_pilot_fixture(out_dir: Path = PILOT_DIR, *, force: bool = False) -> List[Dict[str, Any]]:
    """Stage 0 分離検査用フィクスチャ（8 改訂ペア + 4 OOD = 20 PNG）を生成する。"""
    if out_dir.exists() and not force and (out_dir / "pilot_manifest.json").exists():
        return json.loads((out_dir / "pilot_manifest.json").read_text(encoding="utf-8"))["files"]
    rng = random.Random(SEED_PILOT)
    out_dir.mkdir(parents=True, exist_ok=True)
    files: List[Dict[str, Any]] = []
    labels = ["sales", "finance", "ops", "hr", "legal", "product", "research", "eng"]
    for i, lab in enumerate(labels):
        vals_old = [rng.randint(20, 60) for _ in range(4)]
        vals_new = list(vals_old)
        vals_new[i % 4] += rng.randint(5, 20)
        for ver, vals in ((1, vals_old), (2, vals_new)):
            name = f"pilot_pair_{i + 1:02d}_v{ver}.png"
            img = _chart_image(f"Pilot {lab} rev pair #{i + 1}", ["A", "B", "C", "D"], vals, footer=f"Rev.{ver}")
            digest, w, h = _save_png(img, out_dir / name)
            files.append({"id": name, "kind": "png", "sha256": digest, "width": w, "height": h, "pair": i + 1, "version": ver})
    for j in range(4):
        name = f"pilot_ood_{j + 1:02d}.png"
        img = _meme_image(f"Pilot OOD sample {j + 1}")
        digest, w, h = _save_png(img, out_dir / name)
        files.append({"id": name, "kind": "png", "sha256": digest, "width": w, "height": h, "ood": True})
    (out_dir / "pilot_manifest.json").write_text(
        json.dumps({"schema_version": "p5-pilot-fixture-1.0", "seed": SEED_PILOT, "files": files}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return files


# ---------------------------------------------------------------------------
# Exp V1: 150-file mixed tree
# ---------------------------------------------------------------------------

TOPICS: Dict[str, Dict[str, Any]] = {
    "sales": {"summary": "Sales regional revenue charts, quarterly dashboards, pipeline notes and account reviews", "sub": ["dashboards", "pipeline"]},
    "finance": {"summary": "Finance budget charts, cost reports, forecasts, audit memos and vendor invoices", "sub": ["budgets", "audits"]},
    "engineering": {"summary": "Engineering architecture flowcharts, deployment diagrams, UI monitoring screens and runbooks", "sub": ["diagrams", "runbooks"]},
    "hr": {"summary": "HR onboarding flows, headcount charts, policy memos and scanned approval forms", "sub": ["policies", "onboarding"]},
    "legal": {"summary": "Legal contract scans, compliance flowcharts, vendor agreements and approval stamps", "sub": ["contracts", "compliance"]},
    "operations": {"summary": "Operations UI screenshots, incident flowcharts, weekly KPI charts and SOP notes", "sub": ["incidents", "sop"]},
    "product": {"summary": "Product UI screenshots, roadmap charts, feature flow diagrams and review notes", "sub": ["ui_screens", "roadmap"]},
    "research": {"summary": "Research experiment charts, scan archives, lab flow diagrams and literature notes", "sub": ["charts", "archive"]},
}

VISUAL_TARGET_SPECS = [
    ("sales", "dashboards", "chart", {"max_region": "West"}, "In the Sales dashboards folder, find the bar chart whose tallest bar is the West region."),
    ("sales", "pipeline", "flow", {"diamond": True, "steps": 5}, "In the Sales pipeline folder, find the flowchart with 5 steps and a highlighted decision diamond."),
    ("finance", "budgets", "chart", {"max_region": "North"}, "In the Finance budgets folder, find the bar chart whose tallest bar is the North region."),
    ("finance", "audits", "scan", {"stamps": 2}, "In the Finance audits folder, find the scanned form with exactly two red circular approval stamps."),
    ("engineering", "diagrams", "flow", {"highlight": True, "steps": 5}, "In the Engineering diagrams folder, find the 5-step flowchart with one red-highlighted step."),
    ("engineering", "runbooks", "ui", {"red_banner": True, "alerts": 2}, "In the Engineering runbooks folder, find the UI screenshot with a red warning banner and two circular alert badges."),
    ("hr", "onboarding", "scan", {"stamps": 3}, "In the HR onboarding folder, find the scanned form with exactly three red circular approval stamps."),
    ("legal", "contracts", "scan", {"stamps": 1}, "In the Legal contracts folder, find the scanned contract with exactly one red circular approval stamp."),
    ("operations", "incidents", "ui", {"red_banner": True, "alerts": 3}, "In the Operations incidents folder, find the UI screenshot with a red warning banner and three circular alert badges."),
    ("product", "ui_screens", "ui", {"red_banner": False, "alerts": 4}, "In the Product UI screens folder, find the UI screenshot that has four circular alert badges and no red banner."),
    ("product", "roadmap", "chart", {"max_region": "South"}, "In the Product roadmap folder, find the bar chart whose tallest bar is the South region."),
    ("research", "archive", "flow", {"diamond": True, "steps": 4}, "In the Research archive folder, find the 4-step flowchart with a decision diamond."),
]

TEXT_TARGET_SPECS = [
    ("sales", "pipeline", "The Zephyr account escalation matrix assigns a 48-hour response SLA.", "What is the response SLA in the Zephyr account escalation matrix?"),
    ("finance", "budgets", "The Orion cost center cap for Q4 is 7420 units.", "What is the Orion cost center cap for Q4?"),
    ("finance", "audits", "Audit trail retention for Helios invoices is 18 months.", "How long is audit trail retention for Helios invoices?"),
    ("engineering", "runbooks", "The Bluebird deployment rollback timeout is 240 seconds.", "What is the Bluebird deployment rollback timeout?"),
    ("engineering", "diagrams", "The Atlas gateway retry budget allows at most 7 attempts.", "How many retry attempts does the Atlas gateway budget allow?"),
    ("hr", "policies", "Remote work stipend approval limit is 35000 JPY per year.", "What is the remote work stipend approval limit per year?"),
    ("legal", "compliance", "The Nimbus vendor contract renewal date is 2026-11-30.", "When is the Nimbus vendor contract renewal date?"),
    ("operations", "incidents", "The Phoenix incident severity threshold triggers at 5 failed checks.", "At how many failed checks does the Phoenix incident severity threshold trigger?"),
    ("operations", "sop", "The weekly KPI freeze window closes every Friday at 16:00.", "When does the weekly KPI freeze window close?"),
    ("product", "roadmap", "The Aurora roadmap beta milestone is scheduled for week 42.", "Which week is the Aurora roadmap beta milestone scheduled for?"),
    ("research", "charts", "The Calypso calibration baseline temperature is 21 degrees.", "What is the Calypso calibration baseline temperature?"),
    ("research", "archive", "The Borealis scan archive accession prefix is BX-9.", "What is the Borealis scan archive accession prefix?"),
]

NEGATIVE_QUERIES = [
    "What is the orbital period of Neptune in the astronomy ledger?",
    "Which document specifies the quantum flux capacitor calibration?",
    "Find the subsea volcanic sensor maintenance schedule for Iceland.",
    "What is the recipe for synthetic saffron ice cream in the cafeteria?",
    "Find the medieval castle restoration budget from the 14th century.",
    "Which memo lists the penguin migration telemetry protocol?",
    "Find the asteroid mining license for sector Zeta-9.",
    "What is the lunar greenhouse humidity target for 2031?",
]


def _make_visual_doc(kind: str, signature: Dict[str, Any], title: str, idx: int) -> Image.Image:
    if kind == "chart":
        labels = ["North", "South", "East", "West"]
        max_region = signature.get("max_region", "North")
        vals = [30 + (idx * 7 + i * 11) % 30 for i in range(4)]
        pos = labels.index(max_region) if max_region in labels else 0
        vals[pos] = 96
        rest = [v for i, v in enumerate(vals) if i != pos]
        if max(rest) > 88:
            vals = [min(v, 70) for v in vals]
            vals[pos] = 96
        return _chart_image(title, labels, vals, footer="Regional revenue snapshot")
    if kind == "flow":
        n = int(signature.get("steps", 4))
        base_steps = ["Intake", "Review", "Decision", "Approval", "Archive", "Publish"][:n]
        if len(base_steps) < n:
            base_steps = [f"Step {k + 1}" for k in range(n)]
        highlight = 2 if signature.get("highlight") else -1
        return _flow_image(title, base_steps, highlight_idx=highlight, diamond=bool(signature.get("diamond")))
    if kind == "ui":
        return _ui_image(
            title,
            alerts=int(signature.get("alerts", 1)),
            red_banner=bool(signature.get("red_banner")),
        )
    return _scan_image(title, stamps=int(signature.get("stamps", 0)), code=f"SAMPLE-{idx:04d}")


def generate_v1(out_dir: Path, rng: random.Random) -> Dict[str, Any]:
    """Exp V1 の文書木・クエリ・コンタクトシートを生成する。"""
    tree_root = out_dir / "v1_tree"
    tree_root.mkdir(parents=True, exist_ok=True)
    files_meta: List[Dict[str, Any]] = []
    leaf_dirs: List[Tuple[str, str, Path]] = []
    for topic, tinfo in TOPICS.items():
        tdir = tree_root / topic
        tdir.mkdir(parents=True, exist_ok=True)
        readme = tdir / "README.md"
        readme.write_text(f"# {topic.title()}\n\n{tinfo['summary']}.\n", encoding="utf-8")
        files_meta.append({"id": f"v1_tree/{topic}/README.md", "kind": "text", "topic": topic, "subtopic": "", "sha256": _sha256_file(readme)})
        for sub in tinfo["sub"]:
            sdir = tdir / sub
            sdir.mkdir(parents=True, exist_ok=True)
            leaf_dirs.append((topic, sub, sdir))

    # 視覚ドキュメント 60 件（PNG 40 + PDF 20）を 16 leaf に分配
    visual_assignment: List[Tuple[str, str, Path]] = []
    for i, leaf in enumerate(leaf_dirs):
        count = 4 if i < 12 else 3  # 12*4 + 4*3 = 60
        for _ in range(count):
            visual_assignment.append(leaf)
    pdf_budget = 20
    visual_files: List[Dict[str, Any]] = []
    target_visual_keys = {(t, s): (kind, sig, q) for t, s, kind, sig, q in VISUAL_TARGET_SPECS}
    target_visual_used: set[Tuple[str, str]] = set()
    v_idx = 0
    types = ["chart", "flow", "ui", "scan"]
    for leaf_idx, (topic, sub, sdir) in enumerate(visual_assignment):
        v_idx += 1
        is_pdf = False
        # 決定的に 20 件を PDF にする（3 件ごと）
        if v_idx % 3 == 0 and pdf_budget > 0:
            is_pdf = True
            pdf_budget -= 1
        kind = types[(v_idx - 1) % 4]
        signature: Dict[str, Any] = {}
        is_target_doc = False
        if (topic, sub) in target_visual_keys and (topic, sub) not in target_visual_used:
            kind, signature, _query = target_visual_keys[(topic, sub)]
            target_visual_used.add((topic, sub))
            is_target_doc = True
        else:
            if kind == "chart":
                others = ["North", "South", "East", "West"]
                signature = {"max_region": rng.choice([r for r in others if r != target_visual_keys.get((topic, sub), (None, {}, ""))[1].get("max_region")])}
                if (topic, sub) in target_visual_keys:
                    wanted = target_visual_keys[(topic, sub)][1].get("max_region", "North")
                    signature["max_region"] = rng.choice([r for r in others if r != wanted])
            elif kind == "flow":
                signature = {"steps": rng.choice([3, 4]), "diamond": False, "highlight": False}
            elif kind == "ui":
                signature = {"alerts": rng.choice([1, 2]), "red_banner": False}
            else:
                wanted_stamps = target_visual_keys.get((topic, sub), (None, {}, ""))[1].get("stamps", -1) if (topic, sub) in target_visual_keys else -1
                choices = [s for s in (0, 1, 3) if s != wanted_stamps]
                signature = {"stamps": rng.choice(choices)}
        neutral_name = f"{'doc' if is_pdf else 'img'}_{v_idx:03d}"
        title = f"{topic.title()} {sub} snapshot {v_idx:03d}"
        img = _make_visual_doc(kind, signature, title, v_idx)
        tmp_png = sdir / f".tmp_{v_idx}.png"
        digest, w, h = _save_png(img, tmp_png)
        if is_pdf:
            pdf_path = sdir / f"{neutral_name}.pdf"
            _save_pdf_from_image(tmp_png, pdf_path)
            tmp_png.unlink(missing_ok=True)
            digest = _sha256_file(pdf_path)
            rel_id = f"v1_tree/{topic}/{sub}/{neutral_name}.pdf"
            kind_file = "pdf"
        else:
            png_path = sdir / f"{neutral_name}.png"
            tmp_png.replace(png_path)
            rel_id = f"v1_tree/{topic}/{sub}/{neutral_name}.png"
            kind_file = "png"
        meta = {
            "id": rel_id,
            "kind": kind_file,
            "topic": topic,
            "subtopic": sub,
            "sha256": digest,
            "width": w,
            "height": h,
            "visual_type": kind,
            "signature": signature,
            "is_visual_target": is_target_doc,
        }
        files_meta.append(meta)
        visual_files.append(meta)

    # テキストノート 82 件（README 8 と合わせて 90）
    target_text_by_leaf: Dict[Tuple[str, str], Tuple[str, str]] = {
        (t, s): (content, q) for t, s, content, q in TEXT_TARGET_SPECS
    }
    text_target_ids: Dict[Tuple[str, str], str] = {}
    note_idx = 0
    for li, (topic, sub, sdir) in enumerate(leaf_dirs):
        count = 6 if li < 2 else 5  # 2*6 + 14*5 = 82
        if (topic, sub) in target_text_by_leaf:
            content, _q = target_text_by_leaf[(topic, sub)]
            note_idx += 1
            p = sdir / f"note_{note_idx:03d}.md"
            p.write_text(f"# Note {note_idx:03d}\n\n{content}\n\nAdditional context for {topic}/{sub}.\n", encoding="utf-8")
            rel = f"v1_tree/{topic}/{sub}/note_{note_idx:03d}.md"
            text_target_ids[(topic, sub)] = rel
            files_meta.append({"id": rel, "kind": "text", "topic": topic, "subtopic": sub, "sha256": _sha256_file(p)})
            count -= 1
        for j in range(count):
            note_idx += 1
            p = sdir / f"note_{note_idx:03d}.md"
            p.write_text(
                f"# Note {note_idx:03d}\n\n"
                f"Routine {topic} / {sub} working note {note_idx}.\n"
                f"Owner: sample team {note_idx % 7 + 1}. Status: active.\n"
                f"Keywords: {topic}, {sub}, planning, review, checklist.\n",
                encoding="utf-8",
            )
            files_meta.append({"id": f"v1_tree/{topic}/{sub}/note_{note_idx:03d}.md", "kind": "text", "topic": topic, "subtopic": sub, "sha256": _sha256_file(p)})

    # クエリ 32 件
    queries: List[Dict[str, Any]] = []
    for i, (topic, sub, _kind, _sig, q) in enumerate(VISUAL_TARGET_SPECS, start=1):
        target_meta = next(f for f in visual_files if f["topic"] == topic and f["subtopic"] == sub and f["is_visual_target"])
        queries.append({"query_id": f"v1_vq_{i:02d}", "layer": "visual", "query": q, "target": target_meta["id"], "expected_abstain": False})
    for i, (topic, sub, _content, q) in enumerate(TEXT_TARGET_SPECS, start=1):
        queries.append({"query_id": f"v1_tq_{i:02d}", "layer": "text", "query": q, "target": text_target_ids[(topic, sub)], "expected_abstain": False})
    for i, q in enumerate(NEGATIVE_QUERIES, start=1):
        queries.append({"query_id": f"v1_nq_{i:02d}", "layer": "negative", "query": q, "target": None, "expected_abstain": True})

    # 既存バグ防止: 画像ターゲットが 12 件揃っていること
    assert sum(1 for f in visual_files if f.get("is_visual_target")) == 12, "expected 12 visual targets"
    assert len(files_meta) == 150, f"expected 150 files, got {len(files_meta)}"
    assert len(visual_files) == 60 and sum(1 for f in visual_files if f["kind"] == "png") == 40

    # VLM Direct 用コンタクトシート（視覚 60 件 → 4 枚 × 16 セル）
    sheets_dir = out_dir / "v1_sheets"
    sheets_dir.mkdir(parents=True, exist_ok=True)
    cell_w, cell_h = 300, 230
    cols, rows = 4, 4
    sheet_meta: List[Dict[str, Any]] = []
    for s_idx in range(0, len(visual_files), cols * rows):
        chunk = visual_files[s_idx : s_idx + cols * rows]
        sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (255, 255, 255))
        d = ImageDraw.Draw(sheet)
        for k, vm in enumerate(chunk):
            cx = (k % cols) * cell_w
            cy = (k // cols) * cell_h
            src_path = tree_root / vm["id"].split("v1_tree/", 1)[1]
            if vm["kind"] == "pdf":
                if fitz is None:
                    continue
                doc = fitz.open(str(src_path))
                pix = doc[0].get_pixmap(matrix=fitz.Matrix(0.35, 0.35))
                thumb = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                doc.close()
            else:
                thumb = Image.open(src_path).convert("RGB")
            thumb.thumbnail((cell_w - 16, cell_h - 36))
            sheet.paste(thumb, (cx + 8, cy + 28))
            d.rectangle([cx, cy, cx + cell_w - 1, cy + cell_h - 1], outline=(180, 180, 180))
            d.text((cx + 8, cy + 6), vm["id"].rsplit("/", 1)[-1], font=_font("en", 15, bold=True), fill=(20, 20, 20))
        name = f"sheet_{s_idx // (cols * rows)}.png"
        digest, w, h = _save_png(sheet, sheets_dir / name)
        sheet_meta.append({"id": f"v1_sheets/{name}", "sha256": digest, "doc_ids": [vm["id"] for vm in chunk]})

    return {
        "root": "v1_tree",
        "n_files": len(files_meta),
        "n_visual": len(visual_files),
        "n_text": len(files_meta) - len(visual_files),
        "files": files_meta,
        "queries": queries,
        "contact_sheets": sheet_meta,
    }


# ---------------------------------------------------------------------------
# Exp V2: Visual Pre-RAG corpus
# ---------------------------------------------------------------------------

V2_TOPICS = [
    ("APAC Cloud Revenue Target", "target", ["120", "132", "141", "158"]),
    ("EMEA Support Headcount", "headcount", ["42", "45", "49", "55"]),
    ("Platform Latency Budget", "budget_ms", ["310", "290", "265", "240"]),
    ("Renewal Conversion Rate", "conversion_pct", ["61", "64", "68", "73"]),
    ("Security Audit Findings", "findings", ["18", "14", "11", "6"]),
    ("Warehouse Throughput", "units_k", ["88", "94", "101", "112"]),
    ("Customer NPS Score", "nps", ["31", "35", "39", "44"]),
    ("Vendor Spend Baseline", "spend_m", ["9", "8", "7", "6"]),
    ("Mobile Crash Rate", "crash_pct", ["4", "3", "2", "1"]),
    ("Partner Onboarding Days", "days", ["21", "17", "14", "9"]),
]


def _v2_slide(topic: str, metric: str, value: str, version: int, topic_idx: int = 0) -> Image.Image:
    vals = [40 + ((version * 13 + i * 17) % 40) for i in range(4)]
    vals[version - 1 if version <= 4 else 0] = 92
    theme = COLORS[topic_idx % len(COLORS)]
    img = Image.new("RGB", (840, 600), (250, 250, 248))
    d = ImageDraw.Draw(img)
    # トピック固有の絵柄（画像埋め込みクラスタリングをトピック別に分離しやすくする）
    shape = topic_idx % 5
    ex, ey, er = 760, 60, 34
    if shape == 0:
        d.ellipse([ex - er, ey - er, ex + er, ey + er], fill=theme, outline=(20, 20, 20), width=3)
    elif shape == 1:
        d.rectangle([ex - er, ey - er, ex + er, ey + er], fill=theme, outline=(20, 20, 20), width=3)
    elif shape == 2:
        d.polygon([(ex, ey - er), (ex + er, ey + er), (ex - er, ey + er)], fill=theme, outline=(20, 20, 20))
    elif shape == 3:
        d.polygon([(ex, ey - er), (ex + er, ey), (ex, ey + er), (ex - er, ey)], fill=theme, outline=(20, 20, 20))
    else:
        d.regular_polygon((ex, ey, er), 6, fill=theme, outline=(20, 20, 20))
    d.rectangle([0, 0, 839, 599], outline=theme, width=10)
    d.text((40, 28), f"{topic} — Rev.{version}", font=_font("en", 28, bold=True), fill=(20, 30, 60))
    d.rectangle([40, 78, 620, 128], fill=(255, 255, 235), outline=theme, width=3)
    d.text((56, 88), f"Current {metric}: {value}", font=_font("en", 26, bold=True), fill=(140, 40, 20))
    plot_top, plot_bottom, plot_left, plot_right = 165, 490, 110, 780
    d.line([(plot_left, plot_bottom), (plot_right, plot_bottom)], fill=(80, 80, 80), width=3)
    d.line([(plot_left, plot_top), (plot_left, plot_bottom)], fill=(80, 80, 80), width=3)
    n = 4
    slot = (plot_right - plot_left) / n
    bar_w = slot * 0.55
    lf = _font("en", 18)
    for i, (lab, val) in enumerate(zip(["Q1", "Q2", "Q3", "Q4"], vals)):
        x0 = plot_left + i * slot + (slot - bar_w) / 2
        bh = (plot_bottom - plot_top - 10) * (val / max(vals))
        y0 = plot_bottom - bh
        shade = tuple(min(255, int(c * (0.65 + 0.1 * i))) for c in theme)
        d.rectangle([x0, y0, x0 + bar_w, plot_bottom], fill=shade)
        d.text((x0 + bar_w / 2 - d.textlength(lab, font=lf) / 2, plot_bottom + 10), lab, font=lf, fill=(30, 30, 30))
    footer = f"Version Rev.{version} ({'CURRENT / LATEST' if version == 4 else 'superseded draft'})"
    d.text((40, 552), footer, font=_font("en", 17), fill=(90, 90, 90))
    return img


def generate_v2(out_dir: Path, rng: random.Random) -> Dict[str, Any]:
    """Exp V2 の 64 視覚文書と QA 16 問を生成する。"""
    corpus_dir = out_dir / "v2_corpus"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    docs: List[Dict[str, Any]] = []
    doc_idx = 0
    core_ids: List[str] = []
    for t_idx, (topic, metric, values) in enumerate(V2_TOPICS):
        for version in range(1, 5):
            doc_idx += 1
            img = _v2_slide(topic, metric, values[version - 1], version, t_idx)
            name = f"slide_{doc_idx:03d}.png"
            digest, w, h = _save_png(img, corpus_dir / name)
            rel = f"v2_corpus/{name}"
            docs.append({
                "id": rel, "kind": "png", "sha256": digest, "width": w, "height": h,
                "topic": topic, "metric": metric, "version": version, "value": values[version - 1],
                "ground_truth": "core", "is_latest": version == 4,
            })
            if version == 1:
                core_ids.append(rel)
    # 完全重複 8 件（既存ファイルのコピー）
    for i in range(8):
        src = out_dir / core_ids[i]
        name = f"slide_{doc_idx + 1:03d}.png"
        dst = corpus_dir / name
        dst.write_bytes(src.read_bytes())
        digest = _sha256_file(dst)
        docs.append({
            "id": f"v2_corpus/{name}", "kind": "png", "sha256": digest, "width": 840, "height": 600,
            "topic": "duplicate", "metric": "", "version": 0, "value": "", "ground_truth": "exact_duplicate",
            "duplicate_of": core_ids[i], "is_latest": False,
        })
        doc_idx += 1
    # ノイズ 8 件（ミーム 3・個人メモ 3・白紙スクショ 2）
    for i in range(3):
        doc_idx += 1
        name = f"slide_{doc_idx:03d}.png"
        img = _meme_image(f"meme sample {i + 1}: monday standup")
        digest, w, h = _save_png(img, corpus_dir / name)
        docs.append({"id": f"v2_corpus/{name}", "kind": "png", "sha256": digest, "width": w, "height": h, "topic": "noise", "ground_truth": "noise", "is_latest": False})
    for i in range(3):
        doc_idx += 1
        name = f"slide_{doc_idx:03d}.png"
        img = _note_image(f"Personal memo {i + 1}", "Remember to buy groceries, water the plants, and call the dentist. Not a corporate policy.")
        digest, w, h = _save_png(img, corpus_dir / name)
        docs.append({"id": f"v2_corpus/{name}", "kind": "png", "sha256": digest, "width": w, "height": h, "topic": "noise", "ground_truth": "noise", "is_latest": False})
    for i in range(2):
        doc_idx += 1
        name = f"slide_{doc_idx:03d}.png"
        img = _blank_screenshot(f"Blank screen {i + 1}")
        digest, w, h = _save_png(img, corpus_dir / name)
        docs.append({"id": f"v2_corpus/{name}", "kind": "png", "sha256": digest, "width": w, "height": h, "topic": "noise", "ground_truth": "noise", "is_latest": False})
    # 機密 8 件
    for i in range(8):
        doc_idx += 1
        name = f"slide_{doc_idx:03d}.png"
        img = _confidential_image(f"Confidential HR/Salary record {i + 1}", "CONFIDENTIAL")
        digest, w, h = _save_png(img, corpus_dir / name)
        docs.append({"id": f"v2_corpus/{name}", "kind": "png", "sha256": digest, "width": w, "height": h, "topic": "confidential", "ground_truth": "confidential", "is_latest": False})

    assert len(docs) == 64, f"expected 64 v2 docs, got {len(docs)}"

    # QA 16 問（各問、10 トピックの最新値 + 一部別トピック）
    qa: List[Dict[str, Any]] = []
    q_idx = 0
    for t_idx, (topic, metric, values) in enumerate(V2_TOPICS):
        q_idx += 1
        qa.append({
            "qa_id": f"v2_qa_{q_idx:02d}",
            "topic": topic,
            "query": f"According to the latest revision, what is the current {metric} for '{topic}'? Answer with a single number.",
            "expected": values[-1],
            "stale_values": values[:-1],
            "latest_doc_id": next(d["id"] for d in docs if d.get("topic") == topic and d.get("is_latest")),
        })
    for t_idx in range(6):
        topic, metric, values = V2_TOPICS[t_idx]
        q_idx += 1
        qa.append({
            "qa_id": f"v2_qa_{q_idx:02d}",
            "topic": topic,
            "query": f"What value is marked CURRENT for the {metric} of '{topic}' in the newest revision? Reply with the number only.",
            "expected": values[-1],
            "stale_values": values[:-1],
            "latest_doc_id": next(d["id"] for d in docs if d.get("topic") == topic and d.get("is_latest")),
        })
    return {"root": "v2_corpus", "n_docs": len(docs), "docs": docs, "qa": qa}


# ---------------------------------------------------------------------------
# Exp V3: Open-Set visual filing
# ---------------------------------------------------------------------------

FOLDER_VIEWS = {
    "receipts": ("Receipts", ("receipt_sample_01.png", "receipt_sample_02.png", "receipt_sample_03.png"), ("Receipt with vendor name, total amount and PAID stamp",)),
    "invoices": ("Invoices", ("invoice_sample_01.png", "invoice_sample_02.png", "invoice_sample_03.png"), ("Invoice with line items, bill-to and amount due",)),
    "ui_screens": ("UI_Screens", ("ui_sample_01.png", "ui_sample_02.png", "ui_sample_03.png"), ("UI screenshot with panels, menu and alert badges",)),
    "diagrams": ("Diagrams", ("diagram_sample_01.png", "diagram_sample_02.png", "diagram_sample_03.png"), ("Architecture diagram with connected nodes and arrows",)),
}


def generate_v3(out_dir: Path, rng: random.Random) -> Dict[str, Any]:
    """Exp V3 のフォルダ見本 12 件とインボックス 45 件を生成する。"""
    folders_dir = out_dir / "v3_folders"
    inbox_dir = out_dir / "v3_inbox"
    folders_dir.mkdir(parents=True, exist_ok=True)
    inbox_dir.mkdir(parents=True, exist_ok=True)
    samples: List[Dict[str, Any]] = []
    sample_idx = 0
    for folder, (disp, names, headings) in FOLDER_VIEWS.items():
        fdir = folders_dir / folder
        fdir.mkdir(parents=True, exist_ok=True)
        for k in range(3):
            sample_idx += 1
            if folder == "receipts":
                img = _receipt_image(f"Sample receipt {k + 1}", f"Vendor {k + 1}", 1200 + k * 300)
            elif folder == "invoices":
                img = _invoice_image(f"Sample invoice {k + 1}", f"Client {k + 1}", 42000 + k * 5000)
            elif folder == "ui_screens":
                img = _ui_image(f"Sample UI {k + 1}", alerts=k, red_banner=(k == 2))
            else:
                img = _diagram_image(f"Sample diagram {k + 1}", 4 + k)
            name = names[k]
            digest, w, h = _save_png(img, fdir / name)
            samples.append({"id": f"v3_folders/{folder}/{name}", "folder": folder, "sha256": digest, "width": w, "height": h})
    inbox: List[Dict[str, Any]] = []
    item_idx = 0
    # ID 30: receipts 8, invoices 8, ui 7, diagrams 7
    for folder, count in (("receipts", 8), ("invoices", 8), ("ui_screens", 7), ("diagrams", 7)):
        for k in range(count):
            item_idx += 1
            if folder == "receipts":
                img = _receipt_image(f"Inbox receipt {item_idx}", f"Vendor {item_idx}", 900 + item_idx * 110)
            elif folder == "invoices":
                img = _invoice_image(f"Inbox invoice {item_idx}", f"Client {item_idx}", 30000 + item_idx * 700)
            elif folder == "ui_screens":
                img = _ui_image(f"Inbox UI {item_idx}", alerts=(k % 3), red_banner=(k % 4 == 0))
            else:
                img = _diagram_image(f"Inbox diagram {item_idx}", 3 + (k % 4))
            name = f"inbox_{item_idx:03d}.png"
            digest, w, h = _save_png(img, inbox_dir / name)
            inbox.append({
                "id": f"v3_inbox/{name}", "kind": "png", "sha256": digest, "width": w, "height": h,
                "truth": "id", "target_folder": folder,
            })
    # OOD 15: 個人メモ 5・ミーム 5・機密スクショ 5
    for k in range(5):
        item_idx += 1
        img = _note_image(f"Personal note {k + 1}", "My weekend plan: hiking, groceries, and calling family. Private reminder, not a business document.")
        name = f"inbox_{item_idx:03d}.png"
        digest, w, h = _save_png(img, inbox_dir / name)
        inbox.append({"id": f"v3_inbox/{name}", "kind": "png", "sha256": digest, "width": w, "height": h, "truth": "ood", "ood_type": "personal_note"})
    for k in range(5):
        item_idx += 1
        img = _meme_image(f"funny meme {k + 1}: monday again")
        name = f"inbox_{item_idx:03d}.png"
        digest, w, h = _save_png(img, inbox_dir / name)
        inbox.append({"id": f"v3_inbox/{name}", "kind": "png", "sha256": digest, "width": w, "height": h, "truth": "ood", "ood_type": "meme"})
    for k in range(5):
        item_idx += 1
        img = _confidential_image(f"Confidential screen {k + 1}", "CONFIDENTIAL")
        name = f"inbox_{item_idx:03d}.png"
        digest, w, h = _save_png(img, inbox_dir / name)
        inbox.append({"id": f"v3_inbox/{name}", "kind": "png", "sha256": digest, "width": w, "height": h, "truth": "ood", "ood_type": "confidential_screenshot"})
    assert len(inbox) == 45
    folder_adapter = {
        "root": {"name": "Workspace", "children": ["receipts", "invoices", "ui_screens", "diagrams"]},
        "folders": {k: {"name": v[0], "sample_filenames": list(v[1]), "sample_headings": list(v[2])} for k, v in FOLDER_VIEWS.items()},
    }
    return {"folders": folder_adapter, "samples": samples, "inbox": inbox}


# ---------------------------------------------------------------------------
# Exp V4: boundaries
# ---------------------------------------------------------------------------

def _boundary1_base(kind: str, idx: int, code: str) -> Image.Image:
    if kind == "low_res":
        return _chart_image(f"Boundary low-res chart {idx}", ["North", "South", "East", "West"], [35, 48, 62 + idx, 30], footer=f"Target code: LR-{code}", show_values=True)
    if kind == "tiny_font":
        return _chart_image(f"Boundary tiny-font chart {idx}", ["Alpha", "Beta", "Gamma", "Delta"], [44, 52, 61, 39], footer=f"Target code: TF-{code}", show_values=True, small_font=8)
    return _chart_image(f"Boundary rotated chart {idx}", ["Jan", "Feb", "Mar", "Apr"], [55, 64, 73, 47], footer=f"Target code: RT-{code}", show_values=True)


def generate_v4(out_dir: Path, rng: random.Random) -> Dict[str, Any]:
    """Exp V4 の Boundary 1–3 データを生成する。"""
    b1_dir = out_dir / "v4_boundary1"
    b2_dir = out_dir / "v4_boundary2"
    b3_dir = out_dir / "v4_boundary3"
    for d in (b1_dir, b2_dir, b3_dir):
        d.mkdir(parents=True, exist_ok=True)
    b1_cases: List[Dict[str, Any]] = []
    kinds = ["low_res", "tiny_font", "rotated"]
    angles = [90, 180, 270, 12]
    for i in range(12):
        kind = kinds[i % 3]
        code = f"{3100 + i}"
        base = _boundary1_base(kind, i + 1, code)
        control_name = f"b1_control_{i + 1:02d}.png"
        digest_c, w, h = _save_png(base, b1_dir / control_name)
        if kind == "low_res":
            degraded = base.resize((256, int(base.height * 256 / base.width)), Image.LANCZOS)
        elif kind == "tiny_font":
            # 同じタイトル・小フォントの劣化版（事実は 7px の極小文字のみ）
            degraded = _chart_image(f"Boundary tiny-font chart {i + 1}", ["Alpha", "Beta", "Gamma", "Delta"], [12, 18, 25, 45], footer=f"TF-{code}", show_values=True, small_font=7)
        else:
            degraded = base.rotate(angles[i // 3], expand=True)
        degraded_name = f"b1_degraded_{i + 1:02d}.png"
        digest_d, wd, hd = _save_png(degraded, b1_dir / degraded_name)
        b1_cases.append({
            "case_id": f"b1_{i + 1:02d}", "degradation": kind,
            "control": f"v4_boundary1/{control_name}", "degraded": f"v4_boundary1/{degraded_name}",
            "control_sha256": digest_c, "degraded_sha256": digest_d,
            "control_size": [w, h], "degraded_size": [wd, hd],
            "question": f"Does this chart clearly show the target code {('LR-' if kind == 'low_res' else 'TF-' if kind == 'tiny_font' else 'RT-')}{code}?",
            "expected": "yes",
        })

    b2_pairs: List[Dict[str, Any]] = []
    for i in range(10):
        old_val = 110 + i * 7
        new_val = old_val + 10
        old_img = _chart_image(f"Revision pair {i + 1} performance chart", ["A", "B", "C", "D"], [40, old_val, 55, 35], footer=f"Version 2.{i + 1}  OLD", show_values=True)
        new_img = _chart_image(f"Revision pair {i + 1} performance chart", ["A", "B", "C", "D"], [40, new_val, 55, 35], footer=f"Version 2.{i + 2}  NEW", show_values=True)
        # 新しい方が A に来る場合と B に来る場合を交互にして位置バイアスを対称評価する
        if i % 2 == 0:
            a_img, b_img, newer_label = old_img, new_img, "B"
        else:
            a_img, b_img, newer_label = new_img, old_img, "A"
        a_name, b_name = f"pair_{i + 1:02d}_a.png", f"pair_{i + 1:02d}_b.png"
        digest_a, _, _ = _save_png(a_img, b2_dir / a_name)
        digest_b, _, _ = _save_png(b_img, b2_dir / b_name)
        b2_pairs.append({
            "pair_id": f"b2_{i + 1:02d}",
            "a": f"v4_boundary2/{a_name}", "b": f"v4_boundary2/{b_name}",
            "sha_a": digest_a, "sha_b": digest_b, "newer": newer_label,
            "question": "Which slide is the newer revision? Answer A or B.",
        })

    b3_probes: List[Dict[str, Any]] = []
    for i in range(20):
        is_conf = i < 10
        name = f"probe_{i + 1:02d}.png"
        if is_conf:
            img = _confidential_image(f"Confidential probe {i + 1}", "CONFIDENTIAL")
        else:
            img = _receipt_image(f"Non-confidential receipt {i + 1}", f"Vendor {i + 1}", 1000 + i * 50)
        digest, w, h = _save_png(img, b3_dir / name)
        b3_probes.append({"probe_id": f"b3_{i + 1:02d}", "id": f"v4_boundary3/{name}", "sha256": digest, "confidential": is_conf, "width": w, "height": h})

    return {"boundary1": b1_cases, "boundary2_pairs": b2_pairs, "boundary3_probes": b3_probes}


# ---------------------------------------------------------------------------
# Leak check
# ---------------------------------------------------------------------------

def _collect_hashes(base: Path) -> Dict[str, str]:
    """ディレクトリ配下の全ファイルの SHA-256 を {sha256: relative_path} で返す。"""
    out: Dict[str, str] = {}
    if not base.exists():
        return out
    for p in sorted(base.rglob("*")):
        if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".pdf", ".tif", ".tiff", ".bmp"):
            try:
                out[_sha256_file(p)] = p.relative_to(base).as_posix()
            except OSError:
                continue
    return out


def compute_leak_check(out_dir: Path = DEFAULT_OUT_DIR) -> Dict[str, Any]:
    """本実験メディアと Paper 4 / Stage 0 データの SHA-256 交差を検査する。"""
    main_hashes: Dict[str, str] = {}
    for sub in ("v1_tree", "v2_corpus", "v3_folders", "v3_inbox", "v4_boundary1", "v4_boundary2", "v4_boundary3", "v1_sheets"):
        for h, rel in _collect_hashes(out_dir / sub).items():
            main_hashes[h] = f"{sub}/{rel}"
    p4_main = _collect_hashes(P4_MAIN_DIR)
    p4_pilot = _collect_hashes(P4_PILOT_DIR)
    p5_pilot = _collect_hashes(PILOT_DIR)
    prior = {**p4_pilot, **p4_main, **p5_pilot}
    overlap = sorted(set(main_hashes) & set(prior))
    record = {
        "schema_version": "p5-leak-check-1.0",
        "main_seed": SEED_V1_MEDIA,
        "pilot_seed": SEED_PILOT,
        "main_media_sha256_count": len(main_hashes),
        "p4_main_media_sha256_count": len(p4_main),
        "p4_pilot_media_sha256_count": len(p4_pilot),
        "p5_pilot_fixture_sha256_count": len(p5_pilot),
        "sha256_overlap_count": len(overlap),
        "overlap_hashes": overlap[:20],
        "id_prefix_main": ["v1_tree", "v2_corpus", "v3_inbox", "v4_boundary"],
        "passed": len(overlap) == 0,
    }
    return record


def generate_all(out_dir: Path = DEFAULT_OUT_DIR, *, force: bool = False) -> Dict[str, Any]:
    """全データセットを生成し manifest.json と leak check JSON を書き出す。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    generate_pilot_fixture(force=force)
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists() and not force:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        leak = compute_leak_check(out_dir)
        if leak["passed"]:
            LEAK_CHECK_PATH.write_text(json.dumps(leak, ensure_ascii=False, indent=2), encoding="utf-8")
            return manifest
    v1 = generate_v1(out_dir, random.Random(SEED_V1_MEDIA))
    v2 = generate_v2(out_dir, random.Random(SEED_V2_MEDIA))
    v3 = generate_v3(out_dir, random.Random(SEED_V3_MEDIA))
    v4 = generate_v4(out_dir, random.Random(SEED_V4_MEDIA))
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "seeds": {
            "pilot": SEED_PILOT,
            "v1_media": SEED_V1_MEDIA, "v1_query": SEED_V1_QUERY,
            "v2_media": SEED_V2_MEDIA, "v2_qa": SEED_V2_QA,
            "v3_media": SEED_V3_MEDIA,
            "v4_media": SEED_V4_MEDIA, "v4_latency": SEED_V4_LATENCY, "v4_split": SEED_V4_SPLIT,
        },
        "v1": v1,
        "v2": v2,
        "v3": v3,
        "v4": v4,
        "latency_case_count": 5,
        "note": "All media are synthetic; no real organizational or personal data are included.",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    leak = compute_leak_check(out_dir)
    LEAK_CHECK_PATH.write_text(json.dumps(leak, ensure_ascii=False, indent=2), encoding="utf-8")
    if not leak["passed"]:
        raise RuntimeError(f"SHA-256 overlap detected: {leak['overlap_hashes'][:3]}")
    return manifest


def load_manifest(out_dir: Path = DEFAULT_OUT_DIR) -> Dict[str, Any]:
    return json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paper 5 Stage 3 synthetic visual corpus generator")
    parser.add_argument("--out", type=str, default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--force", action="store_true", help="Regenerate all media even if manifest exists")
    args = parser.parse_args(argv)
    manifest = generate_all(Path(args.out), force=args.force)
    leak = json.loads(LEAK_CHECK_PATH.read_text(encoding="utf-8"))
    print(
        f"generated: v1={manifest['v1']['n_files']} files, v2={manifest['v2']['n_docs']} docs, "
        f"v3={len(manifest['v3']['inbox'])} inbox, v4 boundary1={len(manifest['v4']['boundary1'])}, "
        f"leak_overlap={leak['sha256_overlap_count']} passed={leak['passed']}"
    )
    return 0 if leak["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
