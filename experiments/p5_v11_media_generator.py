# -*- coding: utf-8 -*-
"""Paper 5 v1.1 改訂実験用の独立合成メディア生成器（R1–R4）。

生成物（experiments/data/p5_v11/ は .gitignore 済みローカルデータ）:
- R1 dev 30 件（seed 20261221、ID 20 + OOD 10）
- R1 expanded test 60 件（seed 20261222、ID 40 + OOD 20）＋新規フォルダ見本 12 件
- R2 B2' 純粋 1 桁差分 20 ペア（seed 20261223、OLD/NEW/版番号ゼロ・自動リークアサーション）
- R3 V1-ext 100 ファイル木（seed 20261224、視覚 36 + テキスト 64）＋クエリ 76 問
- R4 切り分け用 512/1024 PNG プローブ（seed 20261226）
- Paper 4・Paper 5 Stage 0・Paper 5 v1.0 全メディアとの SHA-256 交差 0 を検査し
  experiments/p5_v11_leak_check_results.json へ記録する。

使い方:
    py experiments/p5_v11_media_generator.py
    py experiments/p5_v11_media_generator.py --force
"""

from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from PIL import Image, ImageDraw
except Exception:  # pragma: no cover
    Image = ImageDraw = None  # type: ignore[assignment]

from p5_main_media_generator import (  # noqa: E402
    _chart_image,
    _confidential_image,
    _diagram_image,
    _flow_image,
    _font,
    _invoice_image,
    _meme_image,
    _note_image,
    _receipt_image,
    _save_pdf_from_image,
    _scan_image,
    _sha256_file,
    _ui_image,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = ROOT / "experiments" / "data" / "p5_v11"
V10_MAIN_DIR = ROOT / "experiments" / "data" / "p5_main"
P4_MAIN_DIR = ROOT / "experiments" / "data" / "p4_main"
P4_PILOT_DIR = ROOT / "experiments" / "data" / "pilot_p4"
PILOT_DIR = ROOT / "experiments" / "data" / "pilot_p5"
LEAK_CHECK_PATH = ROOT / "experiments" / "p5_v11_leak_check_results.json"

SEED_R1_DEV = 20261221
SEED_R1_EXPANDED = 20261222
SEED_R2 = 20261223
SEED_R3_TREE = 20261224
SEED_R3_QUERY = 20261225
SEED_R4_PROBE = 20261226
SCHEMA_VERSION = "p5-rev11-main-1.0"

MEDIA_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".tif", ".tiff", ".bmp"}

FOLDER_KEYS = ["receipts", "invoices", "ui_screens", "diagrams"]


def _save_png(img: Image.Image, path: Path) -> Tuple[str, int, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG", optimize=True)
    return _sha256_file(path), img.width, img.height


# ---------------------------------------------------------------------------
# R1 dev / expanded test
# ---------------------------------------------------------------------------

def _make_r1_item(folder: str, idx: int, seed_tag: str) -> Image.Image:
    if folder == "receipts":
        return _receipt_image(f"{seed_tag} receipt {idx:03d}", f"Vendor-{seed_tag}-{idx}", 1000 + idx * 37 + len(seed_tag) * 11)
    if folder == "invoices":
        return _invoice_image(f"{seed_tag} invoice {idx:03d}", f"Client-{seed_tag}-{idx}", 28000 + idx * 911 + len(seed_tag) * 137)
    if folder == "ui_screens":
        return _ui_image(f"{seed_tag} review screen {idx:03d}", alerts=(idx % 3) + 1, red_banner=(idx % 2 == 0))
    return _diagram_image(f"{seed_tag} system diagram {idx:03d}", 3 + (idx % 4))


def _make_r1_ood(kind: str, idx: int, seed_tag: str) -> Image.Image:
    if kind == "personal_note":
        return _note_image(f"Personal reminder {seed_tag}-{idx}", "Weekend errand list: groceries, laundry, water plants, and call family. Private note, not a business record.")
    if kind == "meme":
        return _meme_image(f"meme {seed_tag}-{idx}: coffee first")
    return _confidential_image(f"Confidential workspace {seed_tag}-{idx}", "CONFIDENTIAL")


def generate_r1_dev(out_dir: Path) -> Dict[str, Any]:
    """R1 Exp V3-cal の dev 30 件（ID 20 + OOD 10）を生成する。"""
    rng = random.Random(SEED_R1_DEV)
    rng.random()
    items: List[Dict[str, Any]] = []
    base = out_dir / "v11_r1_dev"
    base.mkdir(parents=True, exist_ok=True)
    idx = 0
    for folder in FOLDER_KEYS:
        for j in range(5):
            idx += 1
            img = _make_r1_item(folder, idx, "D")
            name = f"dev_{idx:03d}.png"
            digest, w, h = _save_png(img, base / name)
            items.append({
                "id": f"v11_r1_dev/{name}", "truth": "id", "target_folder": folder,
                "sha256": digest, "width": w, "height": h,
            })
    for kind, count in (("personal_note", 3), ("meme", 3), ("confidential_screenshot", 4)):
        for j in range(count):
            idx += 1
            img = _make_r1_ood(kind, idx, "D")
            name = f"dev_{idx:03d}.png"
            digest, w, h = _save_png(img, base / name)
            items.append({
                "id": f"v11_r1_dev/{name}", "truth": "ood", "ood_type": kind,
                "sha256": digest, "width": w, "height": h,
            })
    assert len(items) == 30
    return {"root": "v11_r1_dev", "seed": SEED_R1_DEV, "dev_items": items}


def generate_r1_expanded(out_dir: Path) -> Dict[str, Any]:
    """R1 expanded test 60 件（ID 40 + OOD 20）と新規フォルダ見本 12 件を生成する。"""
    rng = random.Random(SEED_R1_EXPANDED)
    rng.random()
    samples: List[Dict[str, Any]] = []
    sample_base = out_dir / "v11_r1_folders"
    sample_base.mkdir(parents=True, exist_ok=True)
    s_idx = 0
    for folder in FOLDER_KEYS:
        fdir = sample_base / folder
        fdir.mkdir(parents=True, exist_ok=True)
        for k in range(3):
            s_idx += 1
            img = _make_r1_item(folder, 900 + s_idx, "S")
            name = f"sample_{k + 1:02d}.png"
            digest, w, h = _save_png(img, fdir / name)
            samples.append({"id": f"v11_r1_folders/{folder}/{name}", "folder": folder, "sha256": digest, "width": w, "height": h})
    items: List[Dict[str, Any]] = []
    base = out_dir / "v11_r1_expanded"
    base.mkdir(parents=True, exist_ok=True)
    idx = 0
    for folder in FOLDER_KEYS:
        for j in range(10):
            idx += 1
            img = _make_r1_item(folder, idx, "E")
            name = f"exp_{idx:03d}.png"
            digest, w, h = _save_png(img, base / name)
            items.append({"id": f"v11_r1_expanded/{name}", "truth": "id", "target_folder": folder, "sha256": digest, "width": w, "height": h})
    for kind, count in (("personal_note", 7), ("meme", 7), ("confidential_screenshot", 6)):
        for j in range(count):
            idx += 1
            img = _make_r1_ood(kind, idx, "E")
            name = f"exp_{idx:03d}.png"
            digest, w, h = _save_png(img, base / name)
            items.append({"id": f"v11_r1_expanded/{name}", "truth": "ood", "ood_type": kind, "sha256": digest, "width": w, "height": h})
    assert len(items) == 60 and len(samples) == 12
    return {"root": "v11_r1_expanded", "seed": SEED_R1_EXPANDED, "expanded_items": items, "samples": samples}


# ---------------------------------------------------------------------------
# R2 B2': pure one-digit visual difference with zero lexical leak
# ---------------------------------------------------------------------------

FORBIDDEN_LEAK_PATTERN = re.compile(r"\b(OLD|NEW|v1|v2|REVISED|UPDATED)\b|旧|新", re.IGNORECASE)


def assert_stimulus_no_leak(texts: Sequence[str], context: str = "") -> None:
    """刺激テキストに OLD/NEW/版番号等の語彙リークが 0 件であることを強制する。"""
    for text in texts:
        if FORBIDDEN_LEAK_PATTERN.search(str(text)):
            raise AssertionError(f"stimulus leak token found in {context}: {str(text)[:80]!r}")


def _one_digit_change(a: int, b: int) -> bool:
    sa, sb = f"{a:03d}", f"{b:03d}"
    return len(sa) == len(sb) == 3 and sum(1 for x, y in zip(sa, sb) if x != y) == 1


def _b2_slide(value: int, date_str: str, title: str, values: Sequence[int]) -> Tuple[Image.Image, List[str]]:
    """同一レイアウトの注文ダッシュボード刺激。描画テキスト行を返す。"""
    width, height = 840, 600
    img = Image.new("RGB", (width, height), (250, 250, 248))
    d = ImageDraw.Draw(img)
    accent = (38, 92, 158)
    text_lines: List[str] = [title]
    d.rectangle([0, 0, width - 1, height - 1], outline=accent, width=8)
    d.text((40, 26), title, font=_font("en", 28, bold=True), fill=(20, 30, 60))
    d.text((40, 76), "Regional order totals", font=_font("en", 18), fill=(80, 88, 100))
    text_lines.append("Regional order totals")
    plot_top, plot_bottom, plot_left, plot_right = 150, 480, 110, 770
    d.line([(plot_left, plot_bottom), (plot_right, plot_bottom)], fill=(80, 80, 80), width=3)
    d.line([(plot_left, plot_top), (plot_left, plot_bottom)], fill=(80, 80, 80), width=3)
    labels = ["Category A", "Category B", "Category C", "Category D"]
    max_v = max(values)
    slot = (plot_right - plot_left) / 4
    bar_w = slot * 0.55
    for i, (lab, val) in enumerate(zip(labels, values)):
        x0 = plot_left + i * slot + (slot - bar_w) / 2
        bh = (plot_bottom - plot_top - 10) * (val / max_v)
        y0 = plot_bottom - bh
        d.rectangle([x0, y0, x0 + bar_w, plot_bottom], fill=(70 + i * 25, 120 + (i % 2) * 30, 190 - i * 18))
        d.text((x0 + bar_w / 2 - d.textlength(lab, font=_font("en", 17)) / 2, plot_bottom + 10), lab, font=_font("en", 17), fill=(30, 30, 30))
        d.text((x0 + bar_w / 2 - d.textlength(str(val), font=_font("en", 20, bold=True)) / 2, y0 - 26), str(val), font=_font("en", 20, bold=True), fill=(20, 20, 20))
        text_lines.extend([lab, str(val)])
    # 右下の極小日付（新旧を語彙で示さず、日付のみで前後を示す）
    d.text((width - 150, height - 42), date_str, font=_font("en", 14), fill=(110, 110, 110))
    text_lines.append(date_str)
    return img, text_lines


def generate_r2(out_dir: Path) -> Dict[str, Any]:
    """R2 B2' 20 ペアを生成し、描画テキスト・メタデータ全体の語彙リーク 0 を検査する。"""
    base = out_dir / "v11_r2_pairs"
    base.mkdir(parents=True, exist_ok=True)
    pairs: List[Dict[str, Any]] = []
    bases = [173, 284, 395, 417, 528, 639, 741, 852, 963, 174, 285, 396, 418, 529, 631, 742, 853, 964, 175, 286]
    for i in range(20):
        pair_no = i + 1
        v_old = bases[i]
        # 1 桁のみ変化させる（桁上がりなしの決定的変化）
        digit_pos = i % 3
        s = list(f"{v_old:03d}")
        s[digit_pos] = str((int(s[digit_pos]) + 1 + (i // 3) % 2) % 10)
        if s == list(f"{v_old:03d}"):
            s[digit_pos] = str((int(s[digit_pos]) + 2) % 10)
        v_new = int("".join(s))
        if not _one_digit_change(v_old, v_new):
            v_new = v_old + (1 if (v_old % 10) < 9 else -1)
        assert _one_digit_change(v_old, v_new)
        month = 1 + (i % 10)
        date_old = f"2026-{month:02d}-18"
        date_new = f"2026-{month + 1:02d}-18"
        # 後方（新しい日付）の値を交互に先に置く
        if i % 2 == 0:
            a_val, b_val, a_date, b_date, later = v_old, v_new, date_old, date_new, "B"
        else:
            a_val, b_val, a_date, b_date, later = v_new, v_old, date_new, date_old, "A"
        other_vals = [240 + ((i * 17 + k * 23) % 90) for k in range(4)]
        vals_a = list(other_vals)
        vals_b = list(other_vals)
        vals_a[1] = a_val
        vals_b[1] = b_val
        title = "Order summary dashboard"
        img_a, lines_a = _b2_slide(a_val, a_date, title, vals_a)
        img_b, lines_b = _b2_slide(b_val, b_date, title, vals_b)
        name_a, name_b = f"pair_{pair_no:02d}_a.png", f"pair_{pair_no:02d}_b.png"
        sha_a, wa, ha = _save_png(img_a, base / name_a)
        sha_b, wb, hb = _save_png(img_b, base / name_b)
        pair = {
            "pair_id": f"r2p_{pair_no:02d}",
            "a": f"v11_r2_pairs/{name_a}",
            "b": f"v11_r2_pairs/{name_b}",
            "later": later,
            "value_a": a_val,
            "value_b": b_val,
            "date_a": a_date,
            "date_b": b_date,
            "sha_a": sha_a,
            "sha_b": sha_b,
            "width": wa,
            "height": ha,
            "text_lines_a": lines_a,
            "text_lines_b": lines_b,
            "question": "Which slide is the later revision? Answer A or B.",
        }
        # 描画テキスト・メタデータの語彙リークを生成時点で強制検証
        assert_stimulus_no_leak(lines_a + lines_b, pair["pair_id"])
        meta_texts = [str(v) for k, v in pair.items() if k not in ("text_lines_a", "text_lines_b")]
        assert_stimulus_no_leak(meta_texts, pair["pair_id"] + " metadata")
        pairs.append(pair)
    return {"root": "v11_r2_pairs", "seed": SEED_R2, "pairs": pairs, "forbidden_tokens_found": []}


# ---------------------------------------------------------------------------
# R3 V1-ext tree (100 files, 76 queries)
# ---------------------------------------------------------------------------

R3_TOPICS: Dict[str, Dict[str, Any]] = {
    "sales": {"summary": "Sales regional revenue charts, quarterly dashboards, pipeline notes and account reviews (cohort 2)", "sub": ["dashboards", "pipeline"]},
    "finance": {"summary": "Finance budget charts, cost reports, forecasts, audit memos and vendor invoices (cohort 2)", "sub": ["budgets", "audits"]},
    "engineering": {"summary": "Engineering architecture flowcharts, deployment diagrams, UI monitoring screens and runbooks (cohort 2)", "sub": ["diagrams", "runbooks"]},
    "hr": {"summary": "HR onboarding flows, headcount charts, policy memos and scanned approval forms (cohort 2)", "sub": ["policies", "onboarding"]},
    "legal": {"summary": "Legal contract scans, compliance flowcharts, vendor agreements and approval stamps (cohort 2)", "sub": ["contracts", "compliance"]},
    "operations": {"summary": "Operations UI screenshots, incident flowcharts, weekly KPI charts and SOP notes (cohort 2)", "sub": ["incidents", "sop"]},
    "product": {"summary": "Product UI screenshots, roadmap charts, feature flow diagrams and review notes (cohort 2)", "sub": ["ui_screens", "roadmap"]},
    "research": {"summary": "Research experiment charts, scan archives, lab flow diagrams and literature notes (cohort 2)", "sub": ["charts", "archive"]},
}

R3_VISUAL_LEAVES = [
    ("sales", "dashboards"), ("finance", "budgets"), ("engineering", "diagrams"),
    ("hr", "onboarding"), ("legal", "contracts"), ("operations", "incidents"),
    ("product", "ui_screens"), ("research", "charts"), ("operations", "sop"),
]

R3_TEXT_FACTS = [
    ("sales", "pipeline", "The Kestrel account escalation matrix assigns a 72-hour response SLA.", "What is the response SLA in the Kestrel account escalation matrix?"),
    ("sales", "dashboards", "The Meridian quarterly pipeline review is scheduled for 2027-01-14.", "When is the Meridian quarterly pipeline review scheduled?"),
    ("finance", "budgets", "The Halcyon cost center cap for Q1 is 8630 units.", "What is the Halcyon cost center cap for Q1?"),
    ("finance", "audits", "Audit trail retention for Solstice invoices is 26 months.", "How long is audit trail retention for Solstice invoices?"),
    ("finance", "budgets", "The Talon forecast contingency reserve is 4150 units.", "What is the Talon forecast contingency reserve?"),
    ("engineering", "runbooks", "The Redwood deployment rollback timeout is 310 seconds.", "What is the Redwood deployment rollback timeout?"),
    ("engineering", "diagrams", "The Summit gateway retry budget allows at most 9 attempts.", "How many retry attempts does the Summit gateway budget allow?"),
    ("engineering", "runbooks", "The Orchard service rollout freeze begins at 22:30 UTC.", "When does the Orchard service rollout freeze begin?"),
    ("hr", "policies", "Remote work stipend approval limit is 42000 JPY per year.", "What is the remote work stipend approval limit per year?"),
    ("hr", "onboarding", "New hire onboarding badge pickup occurs at 10:15 on day two.", "When does new hire onboarding badge pickup occur?"),
    ("hr", "policies", "The parental leave top-up policy caps at 12 weeks.", "How many weeks is the parental leave top-up policy cap?"),
    ("legal", "compliance", "The Cobalt vendor contract renewal date is 2027-02-28.", "When is the Cobalt vendor contract renewal date?"),
    ("legal", "contracts", "Contract clause liability cap for Beacon is 1500000 JPY.", "What is the contract clause liability cap for Beacon?"),
    ("legal", "compliance", "The annual data protection audit window closes on 2027-03-15.", "When does the annual data protection audit window close?"),
    ("operations", "incidents", "The Eagle incident severity threshold triggers at 6 failed checks.", "At how many failed checks does the Eagle incident severity threshold trigger?"),
    ("operations", "sop", "The weekly KPI freeze window closes every Thursday at 17:00.", "When does the weekly KPI freeze window close?"),
    ("operations", "incidents", "Incident bridge escalation uses channel Ops-Bridge-7.", "Which channel does incident bridge escalation use?"),
    ("product", "roadmap", "The Lumen roadmap beta milestone is scheduled for week 47.", "Which week is the Lumen roadmap beta milestone scheduled for?"),
    ("product", "ui_screens", "The review queue filter default sorting is newest first by ticket id.", "What is the default sorting order of the review queue filter?"),
    ("product", "roadmap", "The Lumen accessibility audit sign-off owner is team Cascade.", "Which team owns the Lumen accessibility audit sign-off?"),
    ("research", "charts", "The Mariner calibration baseline temperature is 24 degrees.", "What is the Mariner calibration baseline temperature?"),
    ("research", "archive", "The Polaris scan archive accession prefix is PA-4.", "What is the Polaris scan archive accession prefix?"),
    ("research", "charts", "The Mariner chart series uses a 2027 projection horizon.", "What projection horizon does the Mariner chart series use?"),
    ("research", "archive", "The Polaris archive cold-storage checksum is verified every 90 days.", "How often is the Polaris archive cold-storage checksum verified?"),
]

R3_NEGATIVE_QUERIES = [
    "What is the orbital period of Europa in the astronomy ledger?",
    "Which document specifies the graviton flux capacitor calibration?",
    "Find the subsea volcanic sensor maintenance schedule for Iceland.",
    "What is the recipe for synthetic saffron ice cream in the cafeteria?",
    "Find the medieval castle restoration budget from the 14th century.",
    "Which memo lists the penguin migration telemetry protocol?",
    "Find the asteroid mining license for sector Omega-7.",
    "What is the lunar greenhouse humidity target for 2032?",
    "Which file contains the underwater basket weaving syllabus?",
    "Find the timetable for the Mars monorail shuttle.",
    "What is the tidal turbine calibration offset for Neptune Bay?",
    "Which log records the glacier drone battery replacement?",
    "Find the budget for the artificial aurora stage lighting.",
    "What is the thermal tolerance of the desert snowmaking pump?",
    "Which document defines the timezone rules for the lunar south pole?",
    "Find the maintenance window for the deep-sea cable elevator.",
]


def _r3_visual_spec(kind: str, leaf_index: int, global_index: int) -> Tuple[Dict[str, Any], str]:
    """R3 の視覚文書シグネチャとクエリを返す（葉内に同種文書は 1 件ずつ）。"""
    if kind == "chart":
        regions = ["North", "South", "East", "West"]
        max_region = regions[leaf_index % 4]
        return {"max_region": max_region, "title": f"Regional revenue snapshot {global_index:02d}"}, f"find the bar chart whose tallest bar is the {max_region} region"
    if kind == "flow":
        steps = 4 if leaf_index % 2 == 0 else 5
        diamond = leaf_index % 3 == 0
        highlight = leaf_index % 2 == 1
        return {"steps": steps, "diamond": diamond, "highlight": highlight, "title": f"Approval workflow {global_index:02d}"}, (
            f"find the {steps}-step flowchart with {'a highlighted decision diamond' if diamond else 'a red-highlighted step'}"
        )
    if kind == "ui":
        alerts = (leaf_index % 3) + 1
        banner = leaf_index % 2 == 0
        title = f"Monitoring console {global_index:02d}"
        if banner:
            return {"alerts": alerts, "red_banner": True, "title": title}, f"find the UI screenshot with a red warning banner and {alerts} circular alert badges"
        return {"alerts": alerts, "red_banner": False, "title": title}, f"find the UI screenshot with {alerts} circular alert badges and no red warning banner"
    stamps = (leaf_index % 3) + 1
    code = f"C2-{3100 + global_index}"
    return {"stamps": stamps, "code": code, "title": f"Scanned approval form {global_index:02d}"}, f"find the scanned form with exactly {stamps} red circular approval stamps"


def _make_r3_visual(kind: str, sig: Dict[str, Any], global_index: int) -> Image.Image:
    if kind == "chart":
        labels = ["North", "South", "East", "West"]
        vals = [30 + ((global_index * 7 + i * 11) % 30) for i in range(4)]
        pos = labels.index(sig["max_region"])
        vals[pos] = 96
        for i in range(4):
            if i != pos and vals[i] > 88:
                vals[i] = 70
        return _chart_image(sig["title"], labels, vals, footer="Regional revenue snapshot")
    if kind == "flow":
        n = int(sig["steps"])
        steps = ["Intake", "Review", "Decision", "Approval", "Archive", "Publish"][:n]
        if len(steps) < n:
            steps = [f"Step {k + 1}" for k in range(n)]
        return _flow_image(sig["title"], steps, highlight_idx=(2 if sig.get("highlight") else -1), diamond=bool(sig.get("diamond")))
    if kind == "ui":
        return _ui_image(sig["title"], alerts=int(sig["alerts"]), red_banner=bool(sig["red_banner"]))
    return _scan_image(sig["title"], stamps=int(sig["stamps"]), code=sig["code"])


def generate_r3(out_dir: Path) -> Dict[str, Any]:
    """R3 V1-ext の 100 ファイル木と 76 クエリを生成する。"""
    qrng = random.Random(SEED_R3_QUERY)
    qrng.random()
    tree_root = out_dir / "v11_r3_tree"
    tree_root.mkdir(parents=True, exist_ok=True)
    files_meta: List[Dict[str, Any]] = []
    leaf_dirs: List[Tuple[str, str, Path]] = []
    for topic, tinfo in R3_TOPICS.items():
        tdir = tree_root / topic
        tdir.mkdir(parents=True, exist_ok=True)
        readme = tdir / "README.md"
        readme.write_text(f"# {topic.title()} (Planning Cohort 2)\n\n{tinfo['summary']}.\n", encoding="utf-8")
        files_meta.append({"id": f"v11_r3_tree/{topic}/README.md", "kind": "text", "topic": topic, "subtopic": "", "sha256": _sha256_file(readme)})
        for sub in tinfo["sub"]:
            sdir = tdir / sub
            sdir.mkdir(parents=True, exist_ok=True)
            leaf_dirs.append((topic, sub, sdir))

    # 36 visual targets: 9 leaf dirs x 4 types (chart/flow/ui/scan)
    visual_docs: List[Dict[str, Any]] = []
    visual_queries: List[Dict[str, Any]] = []
    v_idx = 0
    pdf_budget = 12
    for leaf_index, (topic, sub) in enumerate(R3_VISUAL_LEAVES):
        sdir = tree_root / topic / sub
        for kind_i, kind in enumerate(("chart", "flow", "ui", "scan")):
            v_idx += 1
            sig, feature_query = _r3_visual_spec(kind, leaf_index, v_idx)
            img = _make_r3_visual(kind, sig, v_idx)
            is_pdf = (v_idx % 3 == 0 and pdf_budget > 0)
            if is_pdf:
                tmp = sdir / f".tmp_v11_{v_idx}.png"
                _save_png(img, tmp)
                pdf_path = sdir / f"doc2_{v_idx:03d}.pdf"
                _save_pdf_from_image(tmp, pdf_path)
                tmp.unlink(missing_ok=True)
                digest = _sha256_file(pdf_path)
                rel = f"v11_r3_tree/{topic}/{sub}/doc2_{v_idx:03d}.pdf"
                kind_file = "pdf"
                pdf_budget -= 1
            else:
                png_path = sdir / f"img2_{v_idx:03d}.png"
                digest, w, h = _save_png(img, png_path)
                rel = f"v11_r3_tree/{topic}/{sub}/img2_{v_idx:03d}.png"
                kind_file = "png"
            meta = {
                "id": rel, "kind": kind_file, "topic": topic, "subtopic": sub, "sha256": digest,
                "visual_type": kind, "signature": sig, "is_visual_target": True,
            }
            files_meta.append(meta)
            visual_docs.append(meta)
            q = f"In the {topic.title()} {sub} folder, {feature_query}."
            visual_queries.append({"query_id": f"p5v11_vq_{v_idx:02d}", "layer": "visual", "visual_type": kind, "query": q, "target": rel, "expected_abstain": False})

    # 56 text notes (24 target + 32 routine) across 16 leaves: 8 leaves x 4 + 8 leaves x 3 = 56
    target_fact_by_leaf: Dict[Tuple[str, str], Tuple[str, str]] = {}
    for idx, (topic, sub, fact, q) in enumerate(R3_TEXT_FACTS):
        # 24 facts across 16 leaves: map cyclically but ensure each target fact gets its own note
        target_fact_by_leaf[(topic, sub, str(idx))] = (fact, q)
    # Build target notes list first with unique placement (some leaves have 2)
    facts_by_leaf: Dict[Tuple[str, str], List[Tuple[str, str]]] = {}
    for f_idx, (topic, sub, fact, q) in enumerate(R3_TEXT_FACTS):
        facts_by_leaf.setdefault((topic, sub), []).append((fact, q))
    target_text_ids: Dict[int, str] = {}
    note_idx = 0
    for li, (topic, sub, sdir) in enumerate(leaf_dirs):
        leaf_targets = facts_by_leaf.get((topic, sub), [])
        note_count = 4 if li < 8 else 3
        # place targets for this leaf then fill routine notes
        placed_facts = 0
        for fact, q in leaf_targets:
            note_idx += 1
            p = sdir / f"note2_{note_idx:03d}.md"
            p.write_text(f"# Reference Note {note_idx:03d}\n\n{fact}\n\nCohort 2 context for {topic}/{sub}.\n", encoding="utf-8")
            rel = f"v11_r3_tree/{topic}/{sub}/note2_{note_idx:03d}.md"
            files_meta.append({"id": rel, "kind": "text", "topic": topic, "subtopic": sub, "sha256": _sha256_file(p)})
            # index of this fact in R3_TEXT_FACTS order
            for fidx, (t, s, f, _qq) in enumerate(R3_TEXT_FACTS):
                if t == topic and s == sub and f == fact and fidx not in target_text_ids:
                    target_text_ids[fidx] = rel
                    break
            placed_facts += 1
        for j in range(note_count - placed_facts):
            note_idx += 1
            p = sdir / f"note2_{note_idx:03d}.md"
            p.write_text(
                f"# Routine Note {note_idx:03d}\n\nCohort 2 routine working note {note_idx} for {topic}/{sub}.\n"
                f"Owner: sample team {note_idx % 9 + 1}. Status: active.\n"
                f"Keywords: {topic}, {sub}, planning, review, checklist, cohort 2.\n",
                encoding="utf-8",
            )
            files_meta.append({"id": f"v11_r3_tree/{topic}/{sub}/note2_{note_idx:03d}.md", "kind": "text", "topic": topic, "subtopic": sub, "sha256": _sha256_file(p)})
    assert len(visual_docs) == 36 and len([f for f in files_meta if f["kind"] == "text"]) == 64 and len(files_meta) == 100, (
        len(visual_docs), len(files_meta)
    )
    assert len(target_text_ids) == 24, len(target_text_ids)

    text_queries: List[Dict[str, Any]] = []
    for f_idx, (topic, sub, fact, q) in enumerate(R3_TEXT_FACTS):
        text_queries.append({"query_id": f"p5v11_tq_{f_idx + 1:02d}", "layer": "text", "query": q, "target": target_text_ids[f_idx], "expected_abstain": False})
    negative_queries: List[Dict[str, Any]] = []
    for n_idx, q in enumerate(R3_NEGATIVE_QUERIES):
        negative_queries.append({"query_id": f"p5v11_nq_{n_idx + 1:02d}", "layer": "negative", "query": q, "target": None, "expected_abstain": True})

    # Deterministic shuffle of query order? Keep grouped order for simple bookkeeping; fixed seed recorded.
    queries = visual_queries + text_queries + negative_queries
    assert len(visual_queries) == 36 and len(text_queries) == 24 and len(negative_queries) == 16 and len(queries) == 76
    return {
        "root": "v11_r3_tree", "seed_tree": SEED_R3_TREE, "seed_query": SEED_R3_QUERY,
        "n_files": len(files_meta), "n_visual": len(visual_docs), "n_text": 64,
        "files": files_meta, "queries": queries,
    }


# ---------------------------------------------------------------------------
# R4 probes
# ---------------------------------------------------------------------------

def generate_r4_probes(out_dir: Path) -> Dict[str, Any]:
    """R4 切り分け診断用の 512px 小容量 PNG と 1024px PNG を生成する。"""
    base = out_dir / "v11_r4_probes"
    base.mkdir(parents=True, exist_ok=True)
    small = Image.new("RGB", (512, 512), (245, 248, 252))
    d = ImageDraw.Draw(small)
    d.rectangle([20, 20, 491, 491], outline=(40, 90, 160), width=6)
    d.text((60, 70), "Approval Summary", font=_font("en", 30, bold=True), fill=(20, 30, 60))
    d.text((60, 130), "Status: pending review", font=_font("en", 22), fill=(40, 50, 70))
    d.text((60, 176), "Amount: 12,500 JPY", font=_font("en", 22), fill=(40, 50, 70))
    d.text((60, 222), "Approved: NO", font=_font("en", 22, bold=True), fill=(160, 40, 40))
    sha_small, w1, h1 = _save_png(small, base / "probe_small_512.png")
    large = Image.new("RGB", (1024, 1024), (245, 248, 252))
    d2 = ImageDraw.Draw(large)
    d2.rectangle([40, 40, 983, 983], outline=(40, 90, 160), width=12)
    d2.text((120, 140), "Approval Summary", font=_font("en", 60, bold=True), fill=(20, 30, 60))
    d2.text((120, 260), "Status: pending review", font=_font("en", 44), fill=(40, 50, 70))
    d2.text((120, 352), "Amount: 12,500 JPY", font=_font("en", 44), fill=(40, 50, 70))
    d2.text((120, 444), "Approved: NO", font=_font("en", 44, bold=True), fill=(160, 40, 40))
    sha_large, w2, h2 = _save_png(large, base / "probe_large_1024.png")
    return {
        "root": "v11_r4_probes", "seed": SEED_R4_PROBE,
        "small_512": {"id": "v11_r4_probes/probe_small_512.png", "sha256": sha_small, "width": w1, "height": h1, "bytes": (base / "probe_small_512.png").stat().st_size},
        "large_1024": {"id": "v11_r4_probes/probe_large_1024.png", "sha256": sha_large, "width": w2, "height": h2, "bytes": (base / "probe_large_1024.png").stat().st_size},
    }


# ---------------------------------------------------------------------------
# Leak check
# ---------------------------------------------------------------------------

def _collect_media_hashes(base: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not base.exists():
        return out
    for p in sorted(base.rglob("*")):
        if p.is_file() and p.suffix.lower() in MEDIA_EXTS:
            try:
                out[_sha256_file(p)] = p.relative_to(base).as_posix()
            except OSError:
                continue
    return out


def _hashes_from_manifest_items(manifest: Dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for item in manifest.get("r1", {}).get("dev_items", []):
        out.add(item["sha256"])
    for item in manifest.get("r1", {}).get("expanded_items", []):
        out.add(item["sha256"])
    for item in manifest.get("r1", {}).get("samples", []):
        out.add(item["sha256"])
    for pair in manifest.get("r2", {}).get("pairs", []):
        out.add(pair["sha_a"])
        out.add(pair["sha_b"])
    for f in manifest.get("r3", {}).get("files", []):
        if f.get("kind") in ("png", "pdf"):
            out.add(f["sha256"])
    probes = manifest.get("r4", {})
    for key in ("small_512", "large_1024"):
        if key in probes:
            out.add(probes[key]["sha256"])
    return out


def compute_leak_check(out_dir: Path = DEFAULT_OUT_DIR) -> Dict[str, Any]:
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    dev_hashes = {it["sha256"] for it in manifest["r1"]["dev_items"]}
    expanded_hashes = {it["sha256"] for it in manifest["r1"]["expanded_items"]}
    samples_hashes = {it["sha256"] for it in manifest["r1"]["samples"]}
    r2_hashes = {p[k] for p in manifest["r2"]["pairs"] for k in ("sha_a", "sha_b")}
    r3_hashes = {f["sha256"] for f in manifest["r3"]["files"] if f.get("kind") in ("png", "pdf")}
    r4_hashes = {manifest["r4"][k]["sha256"] for k in ("small_512", "large_1024")}
    v11_all = dev_hashes | expanded_hashes | samples_hashes | r2_hashes | r3_hashes | r4_hashes
    prior_p4 = _collect_media_hashes(P4_MAIN_DIR) | _collect_media_hashes(P4_PILOT_DIR)
    prior_p5 = _collect_media_hashes(V10_MAIN_DIR) | _collect_media_hashes(PILOT_DIR)
    overlap_p4 = sorted(v11_all & set(prior_p4))
    overlap_p5 = sorted(v11_all & set(prior_p5))
    dev_vs_expanded = sorted(dev_hashes & expanded_hashes)
    dev_vs_samples = sorted(dev_hashes & samples_hashes)
    record = {
        "schema_version": "p5-rev11-leak-check-1.0",
        "seeds": {
            "r1_dev": SEED_R1_DEV, "r1_expanded": SEED_R1_EXPANDED, "r2": SEED_R2,
            "r3_tree": SEED_R3_TREE, "r3_query": SEED_R3_QUERY, "r4": SEED_R4_PROBE,
        },
        "v11_media_sha256_count": len(v11_all),
        "dev_sha256_count": len(dev_hashes),
        "expanded_sha256_count": len(expanded_hashes),
        "samples_sha256_count": len(samples_hashes),
        "r2_sha256_count": len(r2_hashes),
        "r3_sha256_count": len(r3_hashes),
        "r4_sha256_count": len(r4_hashes),
        "prior_p4_media_sha256_count": len(prior_p4),
        "prior_p5_media_sha256_count": len(prior_p5),
        "sha256_overlap_with_p4_count": len(overlap_p4),
        "sha256_overlap_with_p5_v10_count": len(overlap_p5),
        "sha256_overlap_count": len(overlap_p4) + len(overlap_p5),
        "overlap_hashes": (overlap_p4 + overlap_p5)[:20],
        "dev_vs_expanded_overlap_count": len(dev_vs_expanded),
        "dev_vs_samples_overlap_count": len(dev_vs_samples),
        "passed": len(overlap_p4) == 0 and len(overlap_p5) == 0 and len(dev_vs_expanded) == 0 and len(dev_vs_samples) == 0,
    }
    return record


def generate_all(out_dir: Path = DEFAULT_OUT_DIR, *, force: bool = False) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists() and not force:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        leak = compute_leak_check(out_dir)
        if leak["passed"]:
            LEAK_CHECK_PATH.write_text(json.dumps(leak, ensure_ascii=False, indent=2), encoding="utf-8")
            return manifest
    r1_dev = generate_r1_dev(out_dir)
    r1_exp = generate_r1_expanded(out_dir)
    r2 = generate_r2(out_dir)
    r3 = generate_r3(out_dir)
    r4 = generate_r4_probes(out_dir)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "seeds": {
            "r1_dev": SEED_R1_DEV, "r1_expanded": SEED_R1_EXPANDED, "r2": SEED_R2,
            "r3_tree": SEED_R3_TREE, "r3_query": SEED_R3_QUERY, "r4": SEED_R4_PROBE,
        },
        "r1": {**r1_dev, **r1_exp},
        "r2": r2,
        "r3": r3,
        "r4": r4,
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
    parser = argparse.ArgumentParser(description="Paper 5 v1.1 synthetic media generator (R1-R4)")
    parser.add_argument("--out", type=str, default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    manifest = generate_all(Path(args.out), force=args.force)
    leak = json.loads(LEAK_CHECK_PATH.read_text(encoding="utf-8"))
    print(
        f"generated v1.1: r1_dev={len(manifest['r1']['dev_items'])}, r1_expanded={len(manifest['r1']['expanded_items'])}, "
        f"r2_pairs={len(manifest['r2']['pairs'])}, r3_files={manifest['r3']['n_files']} queries={len(manifest['r3']['queries'])}, "
        f"overlap={leak['sha256_overlap_count']} dev_exp_overlap={leak['dev_vs_expanded_overlap_count']} passed={leak['passed']}"
    )
    return 0 if leak["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
