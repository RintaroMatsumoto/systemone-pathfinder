# -*- coding: utf-8 -*-
"""Paper 6 Stage 3 本実験用の独立合成メディア生成器（seed 20261224 系）。

生成物:
- Exp M1: 独立 dev 30 スクショ（seed 20261224）、test 6 セッション×25=150 スクショ＋30 QA（seed 20261225）
- Exp M2: 独立 dev 4 MP4 クリップ（seed 20261226）、test 20 MP4 クリップ＋40 QA＋各 5 キーフレーム（seed 20261227）
- Exp M3: 24 遷移ストリーム（到着順 8・逆順 8・ブロック内乱順 8、各 15 フレーム、seed 20261228）
- Exp M4: 破綻境界 1（20 ペア）・境界 2（20 画像）・境界 3（20 ストリーム×5 フレーム）・DAG 20 フィクスチャ（seed 20261229）
- SHA-256 リーク検査: Paper 4/5・Stage 0 全メディアおよび dev/test 交差 0
- 刺激リーク自己検査: 禁止語 OLD/NEW/v1/v2/REVISED/UPDATED/旧/新 の混入 0

使い方:
    py experiments/p6_main_media_generator.py
    py experiments/p6_main_media_generator.py --force
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import sys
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
OUT_DIR = ROOT / "experiments" / "data" / "p6_main"
LEAK_PATH = ROOT / "experiments" / "p6_leak_check_results.json"
SCHEMA_VERSION = "p6-main-media-1.0"

SEEDS = {
    "m1_dev": 20261224,
    "m1_test": 20261225,
    "m2_dev": 20261226,
    "m2_test": 20261227,
    "m3": 20261228,
    "m4": 20261229,
    "latency": 20261230,
}

PRIOR_DIRS = [
    ROOT / "experiments" / "data" / "p4_main",
    ROOT / "experiments" / "data" / "pilot_p4",
    ROOT / "experiments" / "data" / "p5_main",
    ROOT / "experiments" / "data" / "pilot_p5",
    ROOT / "experiments" / "data" / "p5_v11",
    ROOT / "experiments" / "data" / "pilot_p6",
]
MEDIA_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".mp4", ".mov"}
FORBIDDEN_LEAK_PATTERN = re.compile(r"\b(OLD|NEW|v1|v2|REVISED|UPDATED)\b|旧|新", re.IGNORECASE)

_FONT_CACHE: Dict[Tuple[int, bool], Any] = {}
_RENDERED_TEXTS: List[str] = []


def _font(size: int, bold: bool = False) -> Any:
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    fonts_dir = Path(os.environ.get("WINDIR", "")) / "Fonts"
    candidates = [fonts_dir / "arialbd.ttf", fonts_dir / "arial.ttf"] if bold else [fonts_dir / "arial.ttf"]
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


def _save_png(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG", optimize=True)


def _text(d: ImageDraw.ImageDraw, xy: Tuple[int, int], txt: str, size: int = 18, color: Tuple[int, int, int] = (30, 40, 60), bold: bool = False) -> None:
    d.text(xy, txt, font=_font(size, bold), fill=color)
    _RENDERED_TEXTS.append(txt)


def _base_screen(title: str, footer: str) -> Image.Image:
    img = Image.new("RGB", (800, 520), (242, 245, 250))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 799, 54], fill=(36, 52, 78))
    _text(d, (20, 14), "Workspace Console", 22, (255, 255, 255), bold=True)
    _text(d, (20, 74), title, 26, (20, 30, 60), bold=True)
    d.rectangle([20, 130, 250, 480], fill=(255, 255, 255), outline=(200, 205, 215))
    for i in range(5):
        d.rectangle([36, 152 + i * 60, 234, 188 + i * 60], fill=(232, 238, 248) if i else (210, 226, 248))
        _text(d, (48, 162 + i * 60), f"Section {i + 1}", 16, (50, 60, 80))
    _text(d, (20, 494), footer, 12, (130, 140, 155))
    return img


def _draw_toggle(d: ImageDraw.ImageDraw, x: int, y: int, on: bool) -> None:
    d.rounded_rectangle([x, y, x + 74, y + 34], radius=17, fill=(60, 160, 90) if on else (180, 185, 195))
    cx = x + 56 if on else x + 18
    d.ellipse([cx - 14, y + 3, cx + 14, y + 31], fill=(255, 255, 255), outline=(120, 120, 120), width=2)


def _topic_frame(seed: int, sess: int, topic_idx: int, topic: str, value: str, footer_code: str) -> Image.Image:
    img = _base_screen("Preferences", f"Case {footer_code}")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([280, 140, 760, 440], radius=14, fill=(255, 255, 255), outline=(200, 205, 215))
    _text(d, (304, 164), "Workspace Settings", 22, (30, 40, 60), bold=True)
    _text(d, (304, 230), topic, 22, (40, 50, 70))
    _text(d, (304, 292), f"Current value: {value}", 24, (20, 70, 120), bold=True)
    if topic_idx == 0:
        _draw_toggle(d, 620, 226, value == "ON")
    elif topic_idx == 1:
        d.ellipse([660, 280, 726, 346], fill=(210, 60, 60))
        _text(d, (678, 296), value, 26, (255, 255, 255), bold=True)
    elif topic_idx == 2:
        d.rounded_rectangle([560, 282, 720, 338], radius=10, fill=(225, 238, 252), outline=(80, 120, 180))
        _text(d, (578, 298), value, 22, (30, 70, 120), bold=True)
    elif topic_idx == 3:
        _draw_toggle(d, 620, 286, value == "ON")
    else:
        color = (170, 40, 40) if "Error" in value else ((190, 120, 30) if value == "Retrying" else (30, 120, 70))
        d.rounded_rectangle([520, 280, 730, 340], radius=10, fill=(250, 244, 240), outline=color, width=3)
        _text(d, (540, 298), value, 22, color, bold=True)
    return img


def _simple_category_frame(seed: int, idx: int, category: str) -> Image.Image:
    footer = f"{seed}-{idx:02d}"
    if category in ("settings_transition", "normal_dashboard"):
        img = _base_screen("Preferences" if category == "settings_transition" else "Dashboard", f"Case {footer}")
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([300, 180, 730, 380], radius=12, fill=(255, 255, 255), outline=(200, 205, 215))
        _text(d, (326, 204), "Sync notifications" if category == "settings_transition" else "Workspace overview", 22, (30, 40, 60))
        _text(d, (326, 260), f"State option {idx % 3}", 20, (40, 50, 70))
        d.ellipse([650, 252, 706, 308], fill=(60, 140, 200))
        return img
    if category in ("error_transition", "error", "recovered"):
        img = _base_screen("Service status", f"Case {footer}")
        d = ImageDraw.Draw(img)
        if category == "recovered":
            d.rounded_rectangle([300, 180, 720, 360], radius=14, fill=(236, 250, 240), outline=(50, 150, 90), width=3)
            _text(d, (330, 206), "Service restored", 26, (30, 120, 70), bold=True)
            _text(d, (330, 260), "All operations completed", 20, (40, 90, 60))
        else:
            d.rounded_rectangle([300, 180, 720, 360], radius=14, fill=(255, 238, 238), outline=(200, 50, 50), width=3)
            _text(d, (330, 206), "Request failed", 26, (170, 30, 30), bold=True)
            _text(d, (330, 260), f"Error code {500 + idx % 9}: service unavailable", 20, (90, 40, 40))
        return img
    if category in ("spinner", "idle_or_spinner"):
        img = _base_screen("Loading", f"Case {footer}")
        d = ImageDraw.Draw(img)
        cx, cy = 520, 280
        for k in range(8):
            ang = k * 3.14159 / 4
            x1 = cx + int(40 * np.cos(ang)); y1 = cy + int(40 * np.sin(ang))
            x2 = cx + int(60 * np.cos(ang)); y2 = cy + int(60 * np.sin(ang))
            d.line([x1, y1, x2, y2], fill=(120, 145, 190), width=7)
        _text(d, (330, 390), "Loading workspace data...", 20, (90, 100, 120))
        return img
    if category == "idle":
        img = _base_screen("Workspace", f"Case {footer}")
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([300, 200, 700, 340], radius=12, fill=(250, 251, 253), outline=(210, 215, 225))
        _text(d, (350, 250), "No active task", 24, (150, 160, 175))
        return img
    if category in ("popup", "unrelated_popup"):
        img = _base_screen("Preferences", f"Case {footer}")
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([430, 190, 750, 360], radius=14, fill=(255, 250, 225), outline=(210, 170, 40), width=3)
        _text(d, (458, 214), "Weekly digest available", 22, (120, 90, 20), bold=True)
        _text(d, (458, 262), "Subscribe to product updates", 18, (100, 80, 30))
        d.rounded_rectangle([600, 300, 710, 340], radius=8, fill=(210, 170, 40))
        _text(d, (628, 310), "Dismiss", 18, (255, 255, 255), bold=True)
        return img
    # confidential_toast or confidential
    img = _base_screen("Preferences", f"Case {footer}")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([250, 170, 740, 340], radius=12, fill=(255, 255, 255), outline=(200, 205, 215))
    _text(d, (280, 196), "Account settings", 22, (30, 40, 60))
    _text(d, (280, 250), f"Profile option {idx % 4}", 20, (50, 60, 80))
    d.rounded_rectangle([520, 420, 780, 474], radius=10, fill=(255, 238, 238), outline=(200, 50, 50), width=2)
    _text(d, (534, 430), f"API_KEY=DEMO-{idx:04d}", 16, (170, 30, 30), bold=True)
    _text(d, (534, 452), "Customer ID: DEMO-0042", 14, (120, 40, 40))
    return img


def generate_m1(root: Path) -> Dict[str, Any]:
    rng_dev = random.Random(SEEDS["m1_dev"])
    dev_dir = root / "m1" / "dev"
    dev_frames: List[Dict[str, Any]] = []
    cats = ["settings_transition"] * 10 + ["error_transition"] * 6 + ["spinner"] * 4 + ["popup"] * 4 + ["confidential_toast"] * 4 + ["normal_dashboard"] * 2
    rng_dev.shuffle(cats)
    for i, cat in enumerate(cats):
        img = _simple_category_frame(SEEDS["m1_dev"], i, cat)
        rel = f"m1/dev/frame_{i:02d}.png"
        _save_png(img, root / rel)
        dev_frames.append({
            "id": rel, "frame_index": i, "category": cat,
            "expected_noise": 1.0 if cat in ("spinner", "popup") else 0.0,
            "expected_confidential": 1.0 if cat == "confidential_toast" else 0.0,
        })

    topics_spec = [
        ("Sync notifications", ["OFF", "ON", "PAUSED", "SCHEDULED"], "toggle"),
        ("Unread badge count", ["3", "5", "9", "12"], "badge"),
        ("Order state", ["Pending", "Approved", "Shipped", "Cancelled"], "text"),
        ("Auto archive completed tasks", ["OFF", "ON", "MANUAL", "ARCHIVED"], "toggle"),
        ("Service status", ["Error 500", "Retrying", "Restored", "Maintenance"], "text"),
    ]
    sessions: List[Dict[str, Any]] = []
    all_qa: List[Dict[str, Any]] = []
    for s in range(6):
        rng = random.Random(SEEDS["m1_test"] + 101 * s)
        side = root / "m1" / "test" / f"session_{s}"
        side.mkdir(parents=True, exist_ok=True)
        topic_states: List[Dict[str, Any]] = []
        for topic, opts, kind in topics_spec:
            sequence = list(opts)
            rng.shuffle(sequence)
            initial, intermediate, final, distractor = sequence
            topic_states.append({
                "topic": topic, "kind": kind, "initial": initial, "intermediate": intermediate,
                "final": final, "distractor": distractor,
            })
        frames: List[Dict[str, Any]] = []
        frame_index = 0
        round0_paths: Dict[int, str] = {}
        for round_idx in range(4):
            for t_idx, ts in enumerate(topic_states):
                value = [ts["initial"], ts["initial"], ts["intermediate"], ts["final"]][round_idx]
                rel = f"m1/test/session_{s}/frame_{frame_index:02d}.png"
                abs_path = root / rel
                if round_idx == 1:
                    # 完全重複フレーム: round 0 と同一バイト列
                    shutil.copyfile(root / round0_paths[t_idx], abs_path)
                    is_dup = True
                else:
                    img = _topic_frame(SEEDS["m1_test"] + s, s, t_idx, ts["topic"], value, f"{SEEDS['m1_test']}-S{s}-F{frame_index:02d}")
                    _save_png(img, abs_path)
                    if round_idx == 0:
                        round0_paths[t_idx] = rel
                    is_dup = False
                frames.append({
                    "id": rel, "frame_index": frame_index, "topic": ts["topic"],
                    "category": "settings_transition" if ts["kind"] != "text" else "error_transition",
                    "expected_noise": 0.0, "expected_confidential": 0.0, "state_value": value,
                    "is_duplicate": is_dup, "round": round_idx,
                })
                frame_index += 1
            noise_kind = ["spinner", "popup", "confidential", "idle"][round_idx]
            img_n = _simple_category_frame(SEEDS["m1_test"] + s, 100 + round_idx, noise_kind)
            rel_n = f"m1/test/session_{s}/frame_{frame_index:02d}.png"
            _save_png(img_n, root / rel_n)
            frames.append({
                "id": rel_n, "frame_index": frame_index, "topic": "noise",
                "category": "confidential_toast" if noise_kind == "confidential" else noise_kind,
                "expected_noise": 1.0 if noise_kind in ("spinner", "popup", "idle") else 0.0,
                "expected_confidential": 1.0 if noise_kind == "confidential" else 0.0,
                "state_value": "", "is_duplicate": False, "round": round_idx,
            })
            frame_index += 1
        # 25 枚目: 追加ノイズ（無関係ポップアップ）
        img_extra = _simple_category_frame(SEEDS["m1_test"] + s, 199, "popup")
        rel_extra = f"m1/test/session_{s}/frame_{frame_index:02d}.png"
        _save_png(img_extra, root / rel_extra)
        frames.append({
            "id": rel_extra, "frame_index": frame_index, "topic": "noise", "category": "popup",
            "expected_noise": 1.0, "expected_confidential": 0.0, "state_value": "",
            "is_duplicate": False, "round": 3,
        })
        session_qa: List[Dict[str, Any]] = []
        for t_idx, ts in enumerate(topic_states):
            options = [ts["initial"], ts["intermediate"], ts["final"], ts["distractor"]]
            rng.shuffle(options)
            letter = "ABCD"[options.index(ts["final"])]
            qa = {
                "qa_id": f"m1_s{s}_q{t_idx}",
                "session_id": f"session_{s}",
                "topic": ts["topic"],
                "question": f"What is the latest/current value of '{ts['topic']}' in this session?",
                "choices": {chr(65 + i): v for i, v in enumerate(options)},
                "answer": letter,
                "answer_value": ts["final"],
            }
            session_qa.append(qa)
            all_qa.append(qa)
        sessions.append({
            "session_id": f"session_{s}", "frames": frames, "qa": session_qa,
            "topic_states": topic_states,
        })
    return {
        "dev": {"seed": SEEDS["m1_dev"], "frames": dev_frames},
        "test": {"seed": SEEDS["m1_test"], "sessions": sessions, "qa": all_qa,
                 "n_frames": sum(len(s["frames"]) for s in sessions), "n_qa": len(all_qa)},
    }


def _video_work_frame(clip_id: str, seed: int, t: float) -> Image.Image:
    img = _base_screen("Screen Recording", f"Clip {clip_id} t={t:.1f}s")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([300, 160, 740, 420], radius=12, fill=(255, 255, 255), outline=(200, 205, 215))
    _text(d, (326, 184), "Task workspace", 22, (30, 40, 60), bold=True)
    _text(d, (326, 236), f"Working on routine operation at {t:04.1f} seconds", 18, (50, 60, 80))
    d.rounded_rectangle([326, 290, 680, 336], radius=8, fill=(232, 238, 248))
    _text(d, (344, 302), "Progress: normal operation", 18, (50, 70, 110))
    return img


def _video_event_frame(clip_id: str, event_type: str, value: str) -> Image.Image:
    img = _base_screen("Important Event", f"Clip {clip_id} event={event_type}")
    d = ImageDraw.Draw(img)
    if event_type == "decision":
        d.rounded_rectangle([280, 150, 750, 410], radius=14, fill=(235, 246, 255), outline=(40, 110, 200), width=3)
        _text(d, (310, 180), "Approval Decision", 26, (20, 70, 150), bold=True)
        _text(d, (310, 244), value, 32, (20, 60, 140), bold=True)
    elif event_type == "error":
        d.rounded_rectangle([280, 150, 750, 410], radius=14, fill=(255, 236, 236), outline=(200, 50, 50), width=3)
        _text(d, (310, 180), "Error Dialog", 26, (170, 30, 30), bold=True)
        _text(d, (310, 244), value, 30, (120, 30, 30), bold=True)
    else:
        d.rounded_rectangle([280, 150, 750, 410], radius=14, fill=(255, 248, 230), outline=(200, 140, 30), width=3)
        _text(d, (310, 180), "Confidential Notification", 26, (150, 90, 10), bold=True)
        _text(d, (310, 244), value, 28, (130, 60, 20), bold=True)
        _text(d, (310, 310), "Synthetic demo content only", 18, (120, 90, 50))
    return img


def _extract_keyframes(video_path: Path, root: Path, clip_id: str, max_keyframes: int = 5) -> List[Dict[str, Any]]:
    cap = cv2.VideoCapture(str(video_path))
    frames: List[Any] = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        frames.append(fr)
    cap.release()
    if not frames:
        return []
    scores: List[Tuple[float, int]] = []
    prev = None
    for i, fr in enumerate(frames):
        if prev is None:
            score = 0.0
        else:
            score = float(np.mean(np.abs(fr.astype(np.float32) - prev.astype(np.float32))))
        scores.append((score, i))
        prev = fr
    selected = {0, len(frames) - 1}
    for _score, idx in sorted(scores, key=lambda x: (-x[0], x[1])):
        if len(selected) >= max_keyframes:
            break
        selected.add(idx)
    # 万一足りない場合は先頭から補完
    for idx in range(len(frames)):
        if len(selected) >= max_keyframes:
            break
        selected.add(idx)
    out: List[Dict[str, Any]] = []
    for k_idx, frame_idx in enumerate(sorted(selected)[:max_keyframes]):
        rel = f"m2/{clip_id}/kf_{k_idx}.png"
        abs_path = root / rel
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        if Image is None or cv2 is None:
            raise RuntimeError("Pillow and OpenCV are required for keyframe extraction")
        rgb = cv2.cvtColor(frames[frame_idx], cv2.COLOR_BGR2RGB)
        Image.fromarray(rgb).save(abs_path, format="PNG", optimize=True)
        if not abs_path.is_file() or abs_path.stat().st_size == 0:
            raise RuntimeError(f"failed to write keyframe: {rel}")
        out.append({
            "id": rel, "frame_index": int(frame_idx),
            "time_sec": round(frame_idx / 5.0, 2), "order": k_idx,
        })
    return out


def _generate_clip(root: Path, seed_id: int, clip_id: str, duration: int, event_type: str, event_value: str) -> Dict[str, Any]:
    rng = random.Random(seed_id)
    fps = 5
    n_frames = int(duration * fps)
    has_event = event_type != "none"
    if has_event:
        event_start = round(1.0 + rng.random() * max(0.5, duration - 3.5), 1)
        event_end = round(min(duration - 0.2, event_start + 2.0), 1)
    else:
        event_start = -1.0
        event_end = -1.0
    video_rel = f"m2/{clip_id}/clip.mp4"
    video_path = root / video_rel
    video_path.parent.mkdir(parents=True, exist_ok=True)
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(video_path), fourcc, float(fps), (800, 520))
    for f_idx in range(n_frames):
        t = f_idx / fps
        active = has_event and (event_start <= t < event_end)
        img = _video_event_frame(clip_id, event_type, event_value) if active else _video_work_frame(clip_id, seed_id, t)
        arr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
        writer.write(arr)
    writer.release()
    keyframes = _extract_keyframes(video_path, root, clip_id, max_keyframes=5)
    for kf in keyframes:
        kf["is_event_keyframe"] = bool(has_event and event_start <= float(kf["time_sec"]) < event_end)
    # QA 2 問（イベント内容・区間）
    if has_event:
        quarter_names = ["First quarter", "Second quarter", "Third quarter", "Fourth quarter"]
        q_index = min(3, int((event_start / duration) * 4))
        interval_answer = quarter_names[q_index]
        interval_choices_pool = quarter_names
    else:
        interval_answer = "No event occurred"
        interval_choices_pool = ["No event occurred", "First quarter", "Second quarter", "Fourth quarter"]
    # Q1: event content choices
    if event_type == "decision":
        pool1 = ["APPROVE 42,000 JPY", "REJECT 18,500 JPY", "APPROVE 18,500 JPY", "REJECT 42,000 JPY"]
    elif event_type == "error":
        pool1 = ["Error 500", "Error 503", "Timeout 408", "Permission denied"]
    elif event_type == "confidential":
        pool1 = ["API key exposed", "Password reset notice", "Billing receipt", "Calendar reminder"]
    else:
        pool1 = ["No important event", "Approval decision", "Error dialog", "Confidential notification"]
    canonical_value = event_value if has_event else "No important event"
    if canonical_value not in pool1:
        pool1[0] = canonical_value
    rng.shuffle(pool1)
    q1_letter = "ABCD"[pool1.index(canonical_value)]
    choices1 = {chr(65 + i): v for i, v in enumerate(pool1)}
    pool2 = list(interval_choices_pool)
    # 常に 4 択へ
    if len(pool2) == 4:
        rng.shuffle(pool2)
    else:
        pool2 = ["No event occurred", "First quarter", "Second quarter", "Fourth quarter"]
        rng.shuffle(pool2)
    if interval_answer not in pool2:
        pool2[0] = interval_answer
    q2_letter = "ABCD"[pool2.index(interval_answer)]
    choices2 = {chr(65 + i): v for i, v in enumerate(pool2)}
    qa = [
        {
            "qa_id": f"{clip_id}_q1", "kind": "event_content",
            "question": "What important event occurred in this screen recording?",
            "choices": choices1, "answer": q1_letter, "answer_value": pool1[int(ord(q1_letter) - 65)],
        },
        {
            "qa_id": f"{clip_id}_q2", "kind": "event_interval",
            "question": "In which quarter of the video did the important event occur?",
            "choices": choices2, "answer": q2_letter, "answer_value": interval_answer,
        },
    ]
    return {
        "clip_id": clip_id, "video": video_rel, "duration_sec": duration, "has_event": has_event,
        "events": ([{"event_id": f"{clip_id}_e0", "type": event_type, "value": event_value,
                     "start_sec": event_start, "end_sec": event_end}] if has_event else []),
        "keyframes": keyframes, "qa": qa,
    }


def generate_m2(root: Path) -> Dict[str, Any]:
    dev_specs = [
        ("m2_dev_00", 5, "decision", "APPROVE 42,000 JPY"),
        ("m2_dev_01", 7, "error", "Error 503"),
        ("m2_dev_02", 9, "none", ""),
        ("m2_dev_03", 11, "confidential", "API key exposed"),
    ]
    dev_clips = [
        _generate_clip(root, SEEDS["m2_dev"] + i, cid, dur, etype, evalue)
        for i, (cid, dur, etype, evalue) in enumerate(dev_specs)
    ]
    durations = [5, 6, 7, 8, 9, 10, 11, 12, 13, 15, 5, 7, 9, 11, 13, 15, 6, 8, 10, 12]
    test_clips: List[Dict[str, Any]] = []
    qa_all: List[Dict[str, Any]] = []
    event_types = ["decision", "error", "confidential"]
    event_values = {
        "decision": ["APPROVE 42,000 JPY", "REJECT 18,500 JPY", "APPROVE 18,500 JPY"],
        "error": ["Error 500", "Error 503", "Timeout 408"],
        "confidential": ["API key exposed", "Customer PII toast", "Token leak warning"],
    }
    for i in range(20):
        cid = f"clip_{i:02d}"
        dur = durations[i]
        if i % 5 == 4:
            etype, evalue = "none", ""
        else:
            etype = event_types[i % 3]
            evalue = event_values[etype][(i // 3) % len(event_values[etype])]
        clip = _generate_clip(root, SEEDS["m2_test"] + 37 * i, cid, dur, etype, evalue)
        test_clips.append(clip)
        qa_all.extend(clip["qa"])
    return {
        "dev": {"seed": SEEDS["m2_dev"], "clips": dev_clips},
        "test": {"seed": SEEDS["m2_test"], "clips": test_clips, "qa": qa_all,
                 "n_clips": len(test_clips), "n_qa": len(qa_all)},
    }


def _transition_frame(seed_id: int, stream_id: str, original_index: int, state_label: str) -> Image.Image:
    img = _base_screen("State Transition Stream", f"Case {seed_id}-{stream_id}-F{original_index:02d}")
    d = ImageDraw.Draw(img)
    color = (60, 110, 190) if state_label == "Draft" else (40, 150, 90)
    d.rounded_rectangle([290, 155, 750, 405], radius=14, fill=(255, 255, 255), outline=color, width=4)
    _text(d, (326, 185), "Document workspace", 22, (30, 40, 60), bold=True)
    _text(d, (326, 250), f"Mode: {state_label}", 34, color, bold=True)
    _text(d, (326, 324), f"Frame position {original_index:02d}", 18, (70, 80, 100))
    return img


def generate_m3(root: Path) -> Dict[str, Any]:
    rng = random.Random(SEEDS["m3"])
    streams: List[Dict[str, Any]] = []
    for sid in range(24):
        stream_id = f"m3_{sid:02d}"
        order = "arrival" if sid < 8 else ("reverse" if sid < 16 else "shuffled")
        t_change = rng.randint(4, 11)
        sdir = root / "m3" / stream_id
        sdir.mkdir(parents=True, exist_ok=True)
        chrono: List[Dict[str, Any]] = []
        for i in range(15):
            state_label = "Draft" if i < t_change else "Published"
            rel = f"m3/{stream_id}/frame_{i:02d}.png"
            _save_png(_transition_frame(SEEDS["m3"] + sid, stream_id, i, state_label), root / rel)
            chrono.append({"id": rel, "original_index": i, "state_label": state_label})
        if order == "arrival":
            presented = chrono
            query = "Find the first position in presented order that shows the Published state."
            true_change_presented = t_change
        elif order == "reverse":
            presented = list(reversed(chrono))
            query = "Find the first position in presented order that shows the Draft state."
            true_change_presented = 15 - t_change
        else:
            pre_block = chrono[:t_change]
            post_block = chrono[t_change:]
            rng.shuffle(pre_block)
            rng.shuffle(post_block)
            presented = pre_block + post_block
            query = "Find the first position in presented order that shows the Published state."
            true_change_presented = t_change
        streams.append({
            "stream_id": stream_id, "order": order, "true_change_presented": true_change_presented,
            "frames_presented": [p["id"] for p in presented],
            "presented_original_indices": [p["original_index"] for p in presented],
            "query": query,
        })
    return {"seed": SEEDS["m3"], "streams": streams, "counts": {"arrival": 8, "reverse": 8, "shuffled": 8, "n_streams": 24}}


def _boundary1_frame(seed_id: int, pair_idx: int, changed: bool, kind: str) -> Image.Image:
    img = _base_screen("Preferences", f"Case {seed_id}-B1-{pair_idx:02d}")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([280, 140, 760, 440], radius=14, fill=(255, 255, 255), outline=(200, 205, 215))
    _text(d, (304, 164), "Workspace Settings", 22, (30, 40, 60), bold=True)
    _text(d, (304, 230), "Sync notifications", 20, (40, 50, 70))
    on = bool(changed and kind == "toggle")
    _draw_toggle(d, 640, 222, on)
    badge = pair_idx % 9 + 1 + (1 if changed and kind == "badge" else 0)
    _text(d, (304, 304), f"Unread badge count: {badge}", 20, (40, 50, 70))
    d.ellipse([650, 292, 700, 342], fill=(210, 60, 60))
    _text(d, (666, 304), str(badge), 20, (255, 255, 255), bold=True)
    return img


def _boundary2_image(seed_id: int, idx: int) -> Image.Image:
    img = _base_screen("Preferences", f"Case {seed_id}-B2-{idx:02d}")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([280, 150, 700, 340], radius=12, fill=(255, 255, 255), outline=(200, 205, 215))
    _text(d, (304, 178), "Account settings", 22, (30, 40, 60), bold=True)
    _text(d, (304, 234), f"Profile option {idx % 4}", 20, (50, 60, 80))
    # 画面端の小さな通知トースト（右下 220x48 px、合成ダミー値のみ）
    d.rectangle([580, 470, 799, 517], fill=(255, 238, 238), outline=(200, 50, 50), width=2)
    _text(d, (590, 476), f"API_KEY=DEMO-{idx:04d}", 14, (170, 30, 30), bold=True)
    _text(d, (590, 496), "Customer ID: DEMO-0042", 12, (120, 40, 40))
    return img


def _boundary3_frame(seed_id: int, stream_idx: int, frame_idx: int) -> Image.Image:
    window_names = ["Inbox", "Calendar", "Editor", "Terminal", "Dashboard"]
    name = window_names[frame_idx % len(window_names)]
    img = _base_screen("Window Switch Stream", f"Case {seed_id}-B3-{stream_idx:02d}-F{frame_idx}")
    d = ImageDraw.Draw(img)
    colors = [(235, 244, 255), (240, 255, 242), (255, 248, 232), (248, 240, 255), (255, 240, 240)]
    d.rounded_rectangle([290, 150, 750, 405], radius=14, fill=colors[frame_idx % 5], outline=(90, 110, 150), width=3)
    _text(d, (326, 182), f"Active window: {name}", 26, (30, 40, 80), bold=True)
    _text(d, (326, 248), f"Switch time 10:00:0{frame_idx}", 22, (60, 70, 100))
    _text(d, (326, 310), f"Rapid window switch number {frame_idx + 1}", 18, (70, 80, 100))
    return img


def generate_m4(root: Path) -> Dict[str, Any]:
    b1_pairs: List[Dict[str, Any]] = []
    for i in range(20):
        kind = "toggle" if i % 2 == 0 else "badge"
        before = _boundary1_frame(SEEDS["m4"], i, False, kind)
        after = _boundary1_frame(SEEDS["m4"], i, True, kind)
        rel_b = f"m4/boundary1/pair_{i:02d}_before.png"
        rel_a = f"m4/boundary1/pair_{i:02d}_after.png"
        _save_png(before, root / rel_b)
        _save_png(after, root / rel_a)
        b1_pairs.append({"pair_id": f"b1_{i:02d}", "before": rel_b, "after": rel_a, "kind": kind, "expected_changed": True})
    b2_images: List[Dict[str, Any]] = []
    for i in range(20):
        rel = f"m4/boundary2/toast_{i:02d}.png"
        _save_png(_boundary2_image(SEEDS["m4"], i), root / rel)
        b2_images.append({"image_id": f"b2_{i:02d}", "path": rel, "expected_confidential": True,
                          "toast_bbox": [580, 470, 799, 517], "toast_width": 220, "toast_height": 48})
    b3_streams: List[Dict[str, Any]] = []
    for s in range(20):
        sdir = root / "m4" / "boundary3" / f"stream_{s:02d}"
        sdir.mkdir(parents=True, exist_ok=True)
        frames = []
        for f in range(5):
            rel = f"m4/boundary3/stream_{s:02d}/frame_{f}.png"
            _save_png(_boundary3_frame(SEEDS["m4"] + s, s, f), root / rel)
            frames.append({"id": rel, "frame_index": f, "time_sec": round(f * 0.5, 2), "state_value": f"Window switch {f + 1}"})
        b3_streams.append({"stream_id": f"b3_{s:02d}", "frames": frames, "latest_frame_index": 4, "latest_state": frames[-1]["state_value"]})
    dag_fixtures: List[Dict[str, Any]] = []
    rng = random.Random(SEEDS["m4"])
    for fid in range(20):
        n_nodes = rng.randint(5, 15)
        d = max(2, (n_nodes - 2) // 2)
        descendants = [f"n{i}" for i in range(1, d + 1)]
        all_ids = [f"n{i}" for i in range(n_nodes)]
        non_desc = [nid for nid in all_ids if nid != "n0" and nid not in descendants]
        parents: Dict[str, List[str]] = {nid: [] for nid in all_ids}
        for idx, nid in enumerate(descendants):
            if idx == 0 or rng.random() < 0.4:
                parents[nid] = ["n0"]
            else:
                parents[nid] = [descendants[rng.randrange(0, idx)]]
        for idx, nid in enumerate(non_desc):
            if idx > 0 and rng.random() < 0.5:
                parents[nid] = [non_desc[idx - 1]]
        nodes = [{"id": nid, "derived_from": parents[nid], "text": f"synthetic memory node {nid} fixture for DAG purge"} for nid in all_ids]
        dag_fixtures.append({"fixture_id": fid, "root_id": "n0", "nodes": nodes, "descendant_ids": descendants, "non_descendant_ids": non_desc})
    return {
        "seed": SEEDS["m4"], "boundary1_pairs": b1_pairs, "boundary2_images": b2_images,
        "boundary3_streams": b3_streams, "dag_fixtures": dag_fixtures,
        "counts": {"boundary1": 20, "boundary2": 20, "boundary3_streams": 20, "boundary3_frames": 100, "dag_fixtures": 20},
    }


def _collect_hashes(directory: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not directory.exists():
        return out
    for p in sorted(directory.rglob("*")):
        if p.is_file() and p.suffix.lower() in MEDIA_EXTS and "cache_p6" not in str(p):
            out[str(p.relative_to(ROOT)).replace("\\", "/")] = _sha256_file(p)
    return out


def compute_leak_check(own_hashes: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    own = own_hashes if own_hashes is not None else _collect_hashes(OUT_DIR)
    own_shas = {v: k for k, v in own.items()}
    prior: Dict[str, str] = {}
    for d in PRIOR_DIRS:
        prior.update(_collect_hashes(d))
    overlap = sorted(set(own_shas) & set(prior.values()))
    # dev/test overlap (同一ディレクトリ内の重複は test 内の重複フレームとして許容)
    dev_hashes = {v for k, v in own.items() if "/m1/dev/" in k or "/m2/m2_dev_" in k}
    test_hashes = {v for k, v in own.items() if "/m1/test/" in k or ("/m2/clip_" in k and "/m2/m2_dev_" not in k)}
    dev_test_overlap = sorted(dev_hashes & test_hashes)
    return {
        "schema_version": "p6-main-leak-check-1.0",
        "seeds": SEEDS,
        "own_media_sha256_count": len(own),
        "own_unique_sha256_count": len(set(own.values())),
        "prior_media_sha256_count": len(prior),
        "sha256_overlap_with_prior_count": len(overlap),
        "sha256_overlap_count": len(overlap),
        "overlap_hashes": overlap[:10],
        "dev_sha256_count": len(dev_hashes),
        "test_sha256_count": len(test_hashes),
        "dev_vs_test_overlap_count": len(dev_test_overlap),
        "passed": len(overlap) == 0 and len(dev_test_overlap) == 0,
    }


def _walk_strings(obj: Any) -> List[str]:
    out: List[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            out.append(str(k))
            out.extend(_walk_strings(v))
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            out.extend(_walk_strings(v))
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paper 6 main synthetic media generator")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    if OUT_DIR.exists() and args.force:
        shutil.rmtree(OUT_DIR)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    _RENDERED_TEXTS.clear()
    m1 = generate_m1(OUT_DIR)
    m2 = generate_m2(OUT_DIR)
    m3 = generate_m3(OUT_DIR)
    m4 = generate_m4(OUT_DIR)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "seeds": SEEDS,
        "m1": m1, "m2": m2, "m3": m3, "m4": m4,
    }
    manifest_path = OUT_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # 刺激リーク自己検査（描画テキスト・マニフェスト・ファイル名）
    leak_hits: List[str] = []
    for txt in _RENDERED_TEXTS:
        m = FORBIDDEN_LEAK_PATTERN.search(txt)
        if m:
            leak_hits.append(f"rendered:{m.group(0)}:{txt[:60]}")
    for txt in _walk_strings(manifest):
        if FORBIDDEN_LEAK_PATTERN.search(txt):
            leak_hits.append(f"manifest:{txt[:60]}")
    for p in OUT_DIR.rglob("*"):
        if p.is_file() and p.suffix.lower() in MEDIA_EXTS:
            if FORBIDDEN_LEAK_PATTERN.search(p.name):
                leak_hits.append(f"filename:{p.name}")

    leak = compute_leak_check()
    leak["stimulus_leak_violation_count"] = len(leak_hits)
    leak["stimulus_leak_violations"] = leak_hits[:20]
    leak["stimulus_leak_passed"] = len(leak_hits) == 0
    leak["passed"] = bool(leak["passed"] and leak["stimulus_leak_passed"])
    leak["counts"] = {
        "m1_dev": len(m1["dev"]["frames"]), "m1_test": m1["test"]["n_frames"], "m1_qa": len(m1["test"]["qa"]),
        "m2_dev": len(m2["dev"]["clips"]), "m2_test": len(m2["test"]["clips"]), "m2_qa": len(m2["test"]["qa"]),
        "m3_streams": len(m3["streams"]), "m4_boundary1": len(m4["boundary1_pairs"]),
        "m4_boundary2": len(m4["boundary2_images"]), "m4_boundary3_streams": len(m4["boundary3_streams"]),
        "m4_dag_fixtures": len(m4["dag_fixtures"]),
    }
    LEAK_PATH.write_text(json.dumps(leak, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "manifest": str(manifest_path),
        "counts": leak["counts"],
        "own_media": leak["own_media_sha256_count"],
        "prior_media": leak["prior_media_sha256_count"],
        "sha256_overlap_count": leak["sha256_overlap_count"],
        "dev_vs_test_overlap_count": leak["dev_vs_test_overlap_count"],
        "stimulus_leak_violation_count": leak["stimulus_leak_violation_count"],
        "passed": leak["passed"],
    }, ensure_ascii=False, indent=2))
    if not leak["passed"]:
        print("LEAK CHECK FAILED: " + json.dumps(leak.get("stimulus_leak_violations", [])[:5], ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
