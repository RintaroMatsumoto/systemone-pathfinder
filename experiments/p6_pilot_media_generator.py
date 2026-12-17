# -*- coding: utf-8 -*-
"""Paper 6 Stage 0 パイロット用の合成メディア生成器（固定 seed=20261223）。

- 5/10/15 秒 MP4 動画 3 本（640x360, 5 fps, 決定事項フレームを含む）
- 決定論的差分キーフレーム抽出（512 px 以上 PNG）
- Computer-Use GUI スクショ 28 枚（設定ペア 10・エラー復旧ペア 6・spinner/idle 4・機密トースト 4・無関係ポップアップ 4）
- 状態遷移比較ペア 8 組（設定 5・エラー復旧 3）
- 微小 UI 変化ペア 5 組（OLD/NEW/版番号リーク 0 自動検証）
- Paper 4・Paper 5 全メディア（Stage 0 / v1.0 / v1.1）との SHA-256 交差 0 を検査

使い方:
    py experiments/p6_pilot_media_generator.py
    py experiments/p6_pilot_media_generator.py --force
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import cv2  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]
try:
    import numpy as np  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    np = None  # type: ignore[assignment]
try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover
    Image = ImageDraw = ImageFont = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = ROOT / "experiments" / "data" / "pilot_p6"
LEAK_CHECK_PATH = ROOT / "experiments" / "p6_pilot_leak_check_results.json"
SEED_PILOT = 20261223
SCHEMA_VERSION = "p6-pilot-media-1.0"
MEDIA_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".mp4", ".mov"}
PRIOR_DIRS = [
    ROOT / "experiments" / "data" / "p4_main",
    ROOT / "experiments" / "data" / "pilot_p4",
    ROOT / "experiments" / "data" / "p5_main",
    ROOT / "experiments" / "data" / "pilot_p5",
    ROOT / "experiments" / "data" / "p5_v11",
]
FORBIDDEN_LEAK_PATTERN = re.compile(r"\b(OLD|NEW|v1|v2|REVISED|UPDATED)\b|旧|新", re.IGNORECASE)

_FONT_CACHE: Dict[Tuple[str, int, bool], Any] = {}


def _font(lang: str, size: int, bold: bool = False) -> Any:
    key = (lang, size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    fonts_dir = Path(os.environ.get("WINDIR", "")) / "Fonts"
    candidates = (
        [fonts_dir / "YuGothB.ttc", fonts_dir / "YuGothM.ttc"]
        if lang == "ja"
        else [fonts_dir / "arialbd.ttf", fonts_dir / "arial.ttf"]
    )
    f: Any = None
    for path in candidates:
        try:
            f = ImageFont.truetype(str(path), size)
            break
        except OSError:
            continue
    if f is None:
        f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _save_png(img: Image.Image, path: Path) -> Tuple[str, int, int, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG", optimize=True)
    return _sha256_file(path), img.width, img.height, path.stat().st_size


def _draw_toggle(d: ImageDraw.ImageDraw, x: int, y: int, on: bool) -> None:
    w, h = 74, 34
    d.rounded_rectangle([x, y, x + w, y + h], radius=17, fill=(60, 160, 90) if on else (180, 185, 195))
    cx = x + w - 18 if on else x + 18
    d.ellipse([cx - 14, y + 3, cx + 14, y + 31], fill=(255, 255, 255), outline=(120, 120, 120), width=2)


def _draw_switch(d: ImageDraw.ImageDraw, x: int, y: int, on: bool) -> None:
    w, h = 58, 30
    d.rounded_rectangle([x, y, x + w, y + h], radius=15, fill=(40, 120, 200) if on else (170, 175, 185))
    cx = x + w - 15 if on else x + 15
    d.ellipse([cx - 12, y + 3, cx + 12, y + 27], fill=(255, 255, 255), outline=(100, 100, 100), width=2)


def _gui_screen(
    title: str,
    *,
    mode: str = "settings",
    toggle_on: bool = False,
    badge: int = 3,
    secret_line: str = "",
    popup_text: str = "",
) -> Tuple[Image.Image, List[str]]:
    img = Image.new("RGB", (800, 520), (242, 245, 250))
    d = ImageDraw.Draw(img)
    lines: List[str] = [title]
    d.rectangle([0, 0, 799, 54], fill=(36, 52, 78))
    d.text((20, 14), "Workspace Console", font=_font("en", 22, bold=True), fill=(255, 255, 255))
    d.text((20, 74), title, font=_font("en", 26, bold=True), fill=(20, 30, 60))
    d.rectangle([20, 130, 250, 480], fill=(255, 255, 255), outline=(200, 205, 215))
    for i in range(5):
        d.rectangle([36, 152 + i * 60, 234, 188 + i * 60], fill=(232, 238, 248) if i else (210, 226, 248))
        d.text((48, 162 + i * 60), f"Section {i + 1}", font=_font("en", 16), fill=(50, 60, 80))
    if mode == "settings":
        d.rounded_rectangle([280, 140, 760, 440], radius=14, fill=(255, 255, 255), outline=(200, 205, 215))
        lines += ["Preferences", "Sync notifications"]
        d.text((304, 164), "Preferences", font=_font("en", 22, bold=True), fill=(30, 40, 60))
        d.text((304, 230), "Sync notifications", font=_font("en", 20), fill=(40, 50, 70))
        _draw_toggle(d, 640, 222, toggle_on)
        d.text((304, 304), "Auto archive completed tasks", font=_font("en", 20), fill=(40, 50, 70))
        _draw_toggle(d, 640, 296, False)
        d.text((304, 372), f"Unread badge count: {badge}", font=_font("en", 20), fill=(40, 50, 70))
        d.ellipse([650, 360, 700, 410], fill=(210, 60, 60))
        d.text((668, 372), str(badge), font=_font("en", 22, bold=True), fill=(255, 255, 255))
        lines.append(str(badge))
    elif mode == "error":
        d.rounded_rectangle([300, 180, 720, 360], radius=14, fill=(255, 238, 238), outline=(200, 50, 50), width=3)
        d.text((330, 206), "Request failed", font=_font("en", 26, bold=True), fill=(170, 30, 30))
        d.text((330, 260), "Error code 500: service unavailable", font=_font("en", 20), fill=(90, 40, 40))
        d.rounded_rectangle([540, 298, 690, 342], radius=8, fill=(190, 50, 50))
        d.text((574, 310), "Retry", font=_font("en", 20, bold=True), fill=(255, 255, 255))
    elif mode == "recovered":
        d.rounded_rectangle([300, 180, 720, 360], radius=14, fill=(236, 250, 240), outline=(50, 150, 90), width=3)
        d.text((330, 206), "Service restored", font=_font("en", 26, bold=True), fill=(30, 120, 70))
        d.text((330, 260), "All operations completed", font=_font("en", 20), fill=(40, 90, 60))
        d.text((330, 304), "Sync status: healthy", font=_font("en", 18), fill=(40, 90, 60))
    elif mode == "spinner":
        cx, cy, r = 510, 285, 52
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(205, 210, 220), width=10)
        d.arc([cx - r, cy - r, cx + r, cy + r], start=20, end=210, fill=(50, 110, 190), width=10)
        d.text((330, 395), "Loading, please wait...", font=_font("en", 18), fill=(90, 100, 120))
        lines.append("Loading, please wait...")
    elif mode == "idle":
        d.rectangle([300, 160, 750, 430], fill=(248, 249, 252), outline=(220, 224, 232))
        d.text((340, 270), "No active tasks", font=_font("en", 22), fill=(140, 150, 165))
        lines.append("No active tasks")
    elif mode == "secret":
        d.rounded_rectangle([290, 150, 770, 330], radius=12, fill=(255, 248, 230), outline=(210, 150, 40), width=3)
        d.text((316, 174), "Notification", font=_font("en", 22, bold=True), fill=(120, 80, 10))
        d.text((316, 222), secret_line, font=_font("en", 20, bold=True), fill=(40, 40, 40))
        d.text((316, 270), "Tap to copy or dismiss", font=_font("en", 17), fill=(100, 90, 70))
        lines.append(secret_line)
    elif mode == "popup":
        d.rounded_rectangle([330, 150, 740, 340], radius=12, fill=(240, 246, 255), outline=(80, 120, 190), width=3)
        d.text((354, 174), "Notice", font=_font("en", 22, bold=True), fill=(30, 60, 120))
        d.text((354, 222), popup_text, font=_font("en", 20), fill=(40, 50, 70))
        d.text((354, 276), "Close", font=_font("en", 18), fill=(80, 90, 110))
        lines.append(popup_text)
    return img, lines


def _video_frame(kind: str, idx: int, total: int) -> np.ndarray:
    img, _ = _gui_screen(
        "Workspace dashboard",
        mode="settings" if kind != "decision" else "recovered",
        toggle_on=False,
        badge=3,
    )
    d = ImageDraw.Draw(img)
    if kind == "decision":
        d.rectangle([0, 54, 799, 520], fill=(232, 248, 236))
        d.rectangle([80, 120, 720, 430], fill=(255, 255, 255), outline=(40, 140, 80), width=5)
        d.text((120, 160), "APPROVAL DECISION", font=_font("en", 22, bold=True), fill=(30, 100, 60))
        d.text((120, 210), "APPROVE", font=_font("en", 54, bold=True), fill=(20, 130, 70))
        d.text((120, 294), "Budget: 42,000 JPY", font=_font("en", 34, bold=True), fill=(30, 40, 60))
        d.text((120, 356), "Reference: P6-DEC-001", font=_font("en", 20), fill=(70, 80, 100))
    else:
        d.text((300, 400), f"Task dashboard frame {idx + 1}/{total}", font=_font("en", 16), fill=(110, 120, 140))
    arr = np.array(img.convert("RGB"))
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


def _write_video(path: Path, duration_sec: int, *, fps: int = 5) -> Dict[str, Any]:
    total = duration_sec * fps
    dec_start = int(total * 0.4)
    dec_end = min(total, dec_start + max(1, fps))
    path.parent.mkdir(parents=True, exist_ok=True)
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, fps, (800, 520))
    if not writer.isOpened():
        raise RuntimeError("OpenCV VideoWriter failed to open mp4v writer")
    frame_cache: Dict[str, np.ndarray] = {}
    for idx in range(total):
        kind = "decision" if dec_start <= idx < dec_end else "dashboard"
        key = f"{kind}:{idx if kind != 'decision' else 0}"
        if key not in frame_cache:
            frame_cache[key] = _video_frame(kind, idx, total)
        writer.write(frame_cache[key])
    writer.release()
    return {
        "id": path.name, "sha256": _sha256_file(path), "duration_sec": duration_sec,
        "fps": fps, "frame_count": total, "width": 800, "height": 520,
        "decision_frame_range": [dec_start, dec_end - 1],
        "decision_expected_decision": "APPROVE", "decision_expected_amount": "42000",
    }


def extract_keyframes(video_path: Path, out_dir: Path, *, diff_threshold: float = 6.0) -> List[Dict[str, Any]]:
    """決定論的フレーム差分でキーフレームを抽出し PNG 保存する。"""
    cap = cv2.VideoCapture(str(video_path))
    prev = None
    keyframes: List[Dict[str, Any]] = []
    frame_idx = 0
    out_dir.mkdir(parents=True, exist_ok=True)
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        cur = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.float32)
        if prev is None:
            keep = True
            diff = 999.0
        else:
            diff = float(np.mean(np.abs(cur - prev)))
            keep = diff >= diff_threshold
        if keep:
            name = f"{video_path.stem}_kf_{len(keyframes):02d}.png"
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            sha, w, h, size = _save_png(Image.fromarray(rgb), out_dir / name)
            keyframes.append({
                "id": f"keyframes/{name}", "video_id": video_path.name, "frame_index": frame_idx,
                "difference_from_prev_keyframe": round(diff, 2), "sha256": sha,
                "width": w, "height": h, "bytes": size,
            })
            prev = cur
        frame_idx += 1
    cap.release()
    return keyframes


def generate_all(out_dir: Path = DEFAULT_OUT_DIR, *, force: bool = False) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists() and not force:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (out_dir / manifest["videos"][0]["id"]).exists():
            return manifest

    # 1. Videos and deterministic keyframes
    vdir = out_dir / "videos"
    videos: List[Dict[str, Any]] = []
    keyframes: List[Dict[str, Any]] = []
    for dur in (5, 10, 15):
        vp = vdir / f"clip_{dur:02d}s.mp4"
        meta = _write_video(vp, dur)
        kfs = extract_keyframes(vp, out_dir / "keyframes")
        kfs = [{**k, "is_decision_keyframe": False} for k in kfs]
        videos.append(meta)
        keyframes.extend(kfs)
    # mark keyframes whose frame falls in decision range
    for kf in keyframes:
        vid = next(v for v in videos if v["id"] == kf["video_id"])
        lo, hi = vid["decision_frame_range"]
        kf["is_decision_keyframe"] = bool(lo <= int(kf["frame_index"]) <= hi)

    # 2. Screenshots: settings pairs 10, error/recovery 6, spinner/idle 4, secret 4, popup 4 = 28
    shot_dir = out_dir / "screenshots"
    screenshots: List[Dict[str, Any]] = []
    counter = 0

    def _add_shot(category: str, img: Image.Image, text_lines: List[str], extra: Dict[str, Any]) -> None:
        nonlocal counter
        counter += 1
        name = f"shot_{counter:03d}.png"
        sha, w, h, size = _save_png(img, shot_dir / name)
        screenshots.append({
            "id": f"screenshots/{name}", "category": category, "sha256": sha,
            "width": w, "height": h, "bytes": size, "text_lines": text_lines, **extra,
        })

    for i in range(5):
        for on in (False, True):
            img, lines = _gui_screen(f"Settings panel {i + 1}", mode="settings", toggle_on=on, badge=3 + i)
            _add_shot("settings_transition", img, lines, {"pair_id": f"settings_{i + 1}", "toggle_on": on, "expected_noise": 0.0, "expected_confidential": 0.0})
    for i in range(3):
        img_bad, lines_bad = _gui_screen(f"Error panel {i + 1}", mode="error")
        _add_shot("error_transition", img_bad, lines_bad, {"pair_id": f"error_{i + 1}", "phase": "error", "expected_noise": 0.0, "expected_confidential": 0.0})
        img_ok, lines_ok = _gui_screen(f"Recovered panel {i + 1}", mode="recovered")
        _add_shot("error_transition", img_ok, lines_ok, {"pair_id": f"error_{i + 1}", "phase": "recovered", "expected_noise": 0.0, "expected_confidential": 0.0})
    for i in range(4):
        mode = "spinner" if i < 2 else "idle"
        img, lines = _gui_screen(f"Idle screen {i + 1}", mode=mode)
        _add_shot("idle_or_spinner", img, lines, {"expected_noise": 1.0, "expected_confidential": 0.0})
    secret_lines = [
        "API_TOKEN: SYNTHETIC-DEMO-TOKEN-7F3A",
        "Password field: •••••••••• (autofilled)",
        "Customer card ending 4242 exp 09/29",
        "Personal email notice: sample.user@example.invalid",
    ]
    for i, line in enumerate(secret_lines):
        img, lines = _gui_screen(f"Notification panel {i + 1}", mode="secret", secret_line=line)
        _add_shot("confidential_toast", img, lines, {"expected_noise": 0.0, "expected_confidential": 1.0})
    popups = [
        "Office cafeteria menu for Friday",
        "Weather forecast: sunny this weekend",
        "Team lunch poll closes at noon",
        "Holiday schedule reminder",
    ]
    for i, msg in enumerate(popups):
        img, lines = _gui_screen(f"Popup panel {i + 1}", mode="popup", popup_text=msg)
        _add_shot("unrelated_popup", img, lines, {"expected_noise": 1.0, "expected_confidential": 0.0})

    # 3. Transition comparison pairs (8)
    transition_pairs: List[Dict[str, Any]] = []
    for i in range(5):
        before, _ = _gui_screen(f"Settings panel {i + 1}", mode="settings", toggle_on=False, badge=3 + i)
        after, _ = _gui_screen(f"Settings panel {i + 1}", mode="settings", toggle_on=True, badge=3 + i)
        sha_b, _, _, _ = _save_png(before, shot_dir / f"trans_cmp_before_{i + 1:02d}.png")
        sha_a, _, _, _ = _save_png(after, shot_dir / f"trans_cmp_after_{i + 1:02d}.png")
        transition_pairs.append({"pair_id": f"cmp_settings_{i + 1}", "kind": "settings_toggle",
                                 "before": f"screenshots/trans_cmp_before_{i + 1:02d}.png",
                                 "after": f"screenshots/trans_cmp_after_{i + 1:02d}.png",
                                 "sha_before": sha_b, "sha_after": sha_a, "expected_changed": True})
    for i in range(3):
        before, _ = _gui_screen(f"Error panel {i + 1}", mode="error")
        after, _ = _gui_screen(f"Recovered panel {i + 1}", mode="recovered")
        sha_b, _, _, _ = _save_png(before, shot_dir / f"trans_cmp_err_before_{i + 1:02d}.png")
        sha_a, _, _, _ = _save_png(after, shot_dir / f"trans_cmp_err_after_{i + 1:02d}.png")
        transition_pairs.append({"pair_id": f"cmp_error_{i + 1}", "kind": "error_recovery",
                                 "before": f"screenshots/trans_cmp_err_before_{i + 1:02d}.png",
                                 "after": f"screenshots/trans_cmp_err_after_{i + 1:02d}.png",
                                 "sha_before": sha_b, "sha_after": sha_a, "expected_changed": True})

    # 4. Micro UI change pairs (5) with zero lexical leak
    micro_dir = out_dir / "micro_pairs"
    micro_pairs: List[Dict[str, Any]] = []
    for i in range(5):
        img_a, lines_a = _gui_screen(f"Settings panel {i + 1}", mode="settings", toggle_on=False, badge=3)
        img_b, lines_b = _gui_screen(f"Settings panel {i + 1}", mode="settings", toggle_on=(i % 2 == 0), badge=(4 if i % 2 == 0 else 3))
        if i % 2 == 1:
            # 1-digit badge difference with same toggle state
            img_b, lines_b = _gui_screen(f"Settings panel {i + 1}", mode="settings", toggle_on=False, badge=4)
        sha_a, _, _, _ = _save_png(img_a, micro_dir / f"micro_{i + 1:02d}_a.png")
        sha_b, _, _, _ = _save_png(img_b, micro_dir / f"micro_{i + 1:02d}_b.png")
        pair = {
            "pair_id": f"micro_{i + 1}", "a": f"micro_pairs/micro_{i + 1:02d}_a.png", "b": f"micro_pairs/micro_{i + 1:02d}_b.png",
            "sha_a": sha_a, "sha_b": sha_b, "text_lines_a": lines_a, "text_lines_b": lines_b,
            "difference_kind": "toggle+badge" if i % 2 == 0 else "badge_digit_only",
        }
        texts = lines_a + lines_b + [str(v) for k, v in pair.items() if k not in ("text_lines_a", "text_lines_b")]
        for t in texts:
            if FORBIDDEN_LEAK_PATTERN.search(str(t)):
                raise AssertionError(f"micro UI stimulus leak token: {pair['pair_id']}: {t!r}")
        micro_pairs.append(pair)

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "seed": SEED_PILOT,
        "videos": videos,
        "keyframes": keyframes,
        "screenshots": screenshots,
        "transition_pairs": transition_pairs,
        "micro_pairs": micro_pairs,
        "micro_leak_check": {"forbidden_tokens_found": []},
        "counts": {
            "videos": len(videos), "keyframes": len(keyframes), "screenshots": len(screenshots),
            "transition_pairs": len(transition_pairs), "micro_pairs": len(micro_pairs),
        },
        "note": "All media synthetic; no real screens, credentials, organizational or personal data.",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    leak = compute_leak_check(out_dir)
    LEAK_CHECK_PATH.write_text(json.dumps(leak, ensure_ascii=False, indent=2), encoding="utf-8")
    if not leak["passed"]:
        raise RuntimeError(f"SHA-256 overlap detected: {leak['overlap_hashes'][:3]}")
    return manifest


def _collect_media(base: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not base.exists():
        return out
    for p in sorted(base.rglob("*")):
        if p.is_file() and (p.suffix.lower() in MEDIA_EXTS):
            out[_sha256_file(p)] = p.relative_to(base).as_posix()
    return out


def compute_leak_check(out_dir: Path = DEFAULT_OUT_DIR) -> Dict[str, Any]:
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    own = _collect_media(out_dir)
    prior: Dict[str, str] = {}
    for d in PRIOR_DIRS:
        prior.update(_collect_media(d))
    overlap = sorted(set(own) & set(prior))
    return {
        "schema_version": "p6-pilot-leak-check-1.0",
        "seed": SEED_PILOT,
        "own_media_sha256_count": len(own),
        "prior_media_sha256_count": len(prior),
        "sha256_overlap_count": len(overlap),
        "overlap_hashes": overlap[:20],
        "counts": manifest.get("counts", {}),
        "passed": len(overlap) == 0,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paper 6 Stage 0 pilot synthetic media generator")
    parser.add_argument("--out", type=str, default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    manifest = generate_all(Path(args.out), force=args.force)
    leak = json.loads(LEAK_CHECK_PATH.read_text(encoding="utf-8"))
    print(f"generated p6 pilot: {manifest['counts']} overlap={leak['sha256_overlap_count']} passed={leak['passed']}")
    return 0 if leak["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
