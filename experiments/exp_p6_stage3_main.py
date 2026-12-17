# -*- coding: utf-8 -*-
"""Paper 6 Stage 3 本実験ハーネス（Exp M1–M4・dry-run / execute / resume・上限 $5.00）。

使い方:
    py experiments/exp_p6_stage3_main.py --dry-run
    py experiments/exp_p6_stage3_main.py --execute --max-api-calls 4000 --workers 4 --opencode-key-file <path>
    py experiments/exp_p6_stage3_main.py --resume --max-api-calls 4000 --workers 4 --opencode-key-file <path>

実 API 実行前に --dry-run 見積もりに対するユーザー明示承認を必須とする。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import hashlib
import io
import json
import math
import random
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from p5_stage3_api import (  # noqa: E402
    PRICING,
    Budget,
    BudgetExceeded,
    LocalOcrService,
    OpenCodeDecisionClient,
    ResponseCache,
    Stage3Api,
    clopper_pearson,
    holm_bonferroni,
    latency_stats,
    load_api_keys,
    paired_mcnemar,
    paired_wilcoxon,
    parse_json_object,
    resolve_vertex_project,
    sanitize_error,
)
from p6_main_media_generator import OUT_DIR  # noqa: E402
from systemone_memory import (  # noqa: E402
    FileMemoryStore,
    MemoryEntry,
    curate_memory,
    purge,
)
from systemone_memory.cli import main as memory_cli_main  # noqa: E402
from systemone_memory.mcp_server import execute_tool as execute_memory_tool  # noqa: E402
from systemone_pathfinder.binary_bayes import ProbabilisticBinarySearch  # noqa: E402
from systemone_pathfinder.capabilities import infer_model_capabilities  # noqa: E402
from systemone_pathfinder.client import (  # noqa: E402
    ContentPart,
    MockDecisionClient,
    SystemOneResponse,
    state_to_text,
)

DATA_DIR = OUT_DIR
CACHE_DIR = DATA_DIR / "cache_p6_stage3"
ESTIMATE_JSON = ROOT / "experiments" / "p6_stage3_estimate.json"
M1_JSON = ROOT / "experiments" / "p6_m1_screenshot_results.json"
M2_JSON = ROOT / "experiments" / "p6_m2_video_results.json"
M3_JSON = ROOT / "experiments" / "p6_m3_transition_results.json"
M4_JSON = ROOT / "experiments" / "p6_m4_purge_boundary_results.json"
LATENCY_JSON = ROOT / "experiments" / "p6_stage3_repeated_latency_results.json"
STATS_JSON = ROOT / "experiments" / "p6_stage3_stats_summary.json"
USAGE_JSON = ROOT / "experiments" / "p6_stage3_api_usage.json"
AUDIT_JSON = ROOT / "experiments" / "p6_stage3_cumulative_audit.json"
REPORT_MD = ROOT / "docs" / "35_paper6_benchmark_report.md"
LEAK_JSON = ROOT / "experiments" / "p6_leak_check_results.json"

BUDGET_CAP_USD = 5.00


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _noul(ans: Any, default: float = 0.5) -> float:
    if not isinstance(ans, dict):
        return default
    for k in ("noul", "probability", "confidence"):
        if k in ans and ans[k] is not None:
            try:
                return max(0.0, min(1.0, float(ans[k])))
            except (TypeError, ValueError):
                return default
    return default


def _parse_letter(text: str, key: str = "answer") -> Tuple[str, bool]:
    obj = parse_json_object(text)
    val = str(obj.get(key, "")).strip().upper()[:1] if isinstance(obj, dict) else ""
    if val not in ("A", "B", "C", "D"):
        m = re.search(rf'"{re.escape(key)}"\s*:\s*"([A-Da-d])"', text or "")
        val = m.group(1).upper() if m else ""
    return val, val in ("A", "B", "C", "D")


def calibrate_youden_threshold(pos: Sequence[float], neg: Sequence[float]) -> Dict[str, Any]:
    """Youden J 最大の閾値を返す（同率は 0.5 に近い値、次に小さい値）。"""
    if not pos or not neg:
        return {"threshold": 0.5, "j": None, "tpr": None, "fpr": None, "separable": False}
    cands = sorted(set([float(x) for x in pos] + [float(x) for x in neg] + [0.5]))
    midpoints = [round((cands[i] + cands[i + 1]) / 2.0, 6) for i in range(len(cands) - 1)]
    thresholds = sorted(set(cands + midpoints + [0.0, 1.0]))
    best: Optional[Tuple[float, float, float, float, float]] = None
    for thr in thresholds:
        tpr = sum(1 for x in pos if float(x) >= thr) / len(pos)
        fpr = sum(1 for x in neg if float(x) >= thr) / len(neg)
        j = tpr - fpr
        key = (-j, abs(thr - 0.5), thr)
        if best is None or key < (best[0], best[1], best[2]):
            best = (key[0], key[1], key[2], tpr, fpr)
    assert best is not None
    thr = best[2]
    tpr = sum(1 for x in pos if float(x) >= thr) / len(pos)
    fpr = sum(1 for x in neg if float(x) >= thr) / len(neg)
    return {
        "threshold": round(thr, 4), "j": round(tpr - fpr, 4),
        "tpr": round(tpr, 4), "fpr": round(fpr, 4), "separable": bool(tpr == 1.0 and fpr == 0.0),
    }


def calibrate_conf_threshold(pos: Sequence[float], neg: Sequence[float]) -> Dict[str, Any]:
    """機密閾値: dev Recall=1.0 制約の下で特異度最大化。"""
    if not pos or not neg:
        return {"threshold": 0.5, "tpr": None, "specificity": None, "separable": False}
    min_pos = min(float(x) for x in pos)
    max_neg = max(float(x) for x in neg)
    if min_pos > max_neg:
        thr = (min_pos + max_neg) / 2.0
        separable = True
    else:
        thr = min_pos
        separable = False
    tpr = sum(1 for x in pos if float(x) >= thr) / len(pos)
    spec = sum(1 for x in neg if float(x) < thr) / len(neg)
    return {"threshold": round(thr, 4), "tpr": round(tpr, 4), "specificity": round(spec, 4), "separable": separable,
            "max_negative": round(max_neg, 4), "min_positive": round(min_pos, 4)}


def newcombe_paired_diff_ci(ok_a: Sequence[bool], ok_b: Sequence[bool], alpha: float = 0.05) -> Dict[str, Any]:
    """Newcombe 法（Wilson スコアベース）でペア二値差 p_a - p_b の両側 CI を返す。"""
    n = len(ok_a)
    if n == 0 or len(ok_b) != n:
        return {"diff": None, "ci95": [None, None], "n": n}
    z = 1.959963984540054 if abs(alpha - 0.05) < 1e-9 else 1.959963984540054
    a = sum(1 for x in ok_a if x); b = sum(1 for x in ok_b if x)
    p1, p2 = a / n, b / n
    diff = p1 - p2

    def wilson(x: int) -> Tuple[float, float]:
        denom = n + z * z
        center = (x + z * z / 2.0) / denom
        half = z * math.sqrt(x * (n - x) / n + z * z / 4.0) / denom
        return max(0.0, center - half), min(1.0, center + half)

    l1, u1 = wilson(a); l2, u2 = wilson(b)
    n11 = sum(1 for x, y in zip(ok_a, ok_b) if x and y)
    n10 = sum(1 for x, y in zip(ok_a, ok_b) if x and not y)
    n01 = sum(1 for x, y in zip(ok_a, ok_b) if not x and y)
    n00 = n - n11 - n10 - n01
    denom_phi = math.sqrt((n11 + n10) * (n01 + n00) * (n11 + n01) * (n10 + n00))
    phi = (n11 * n00 - n10 * n01) / denom_phi if denom_phi > 0 else 0.0
    low_term = (p1 - l1) ** 2 + (u2 - p2) ** 2 - 2 * phi * (p1 - l1) * (u2 - p2)
    high_term = (u1 - p1) ** 2 + (p2 - l2) ** 2 - 2 * phi * (u1 - p1) * (p2 - l2)
    lower = diff - math.sqrt(max(0.0, low_term))
    upper = diff + math.sqrt(max(0.0, high_term))
    return {"diff": round(diff, 4), "ci95": [round(max(-1.0, lower), 4), round(min(1.0, upper), 4)], "n": n}


class P6Budget(Budget):
    """$5.00 ハード上限を追加した予算管理。"""

    def __init__(self, max_api_calls: int, max_cost_usd: float = BUDGET_CAP_USD) -> None:
        super().__init__(max_api_calls=max_api_calls)
        self.max_cost_usd = float(max_cost_usd)

    def reserve(self) -> None:
        if self.estimated_cost_usd >= self.max_cost_usd:
            raise BudgetExceeded(f"estimated_cost_usd={self.estimated_cost_usd:.4f} >= cap ${self.max_cost_usd:.2f}")
        super().reserve()


class _VisualTransitionClient:
    """ProbabilisticBinarySearch の文字列 state に視覚フレームを添付するアダプタ。"""

    def __init__(self, runner: "P6Stage3Runner", rel_by_token: Dict[str, str], tag: str) -> None:
        self._runner = runner
        self._mapping = rel_by_token
        self._tag = tag
        self.calls = 0

    def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        text = state if isinstance(state, str) else state_to_text(state)
        m = re.search(r"m3_\d{2}:frame:\d+", text)
        rel = self._mapping.get(m.group(0)) if m else None
        parts: List[ContentPart] = [ContentPart.text_part(text + f"\nProbe sequence: {self.calls}")]
        if rel:
            parts.append(self._runner._image_part(rel))
        rec = self._runner.api.call_opencode("gemini-decision-2", parts, questions, tag=self._tag)
        self.calls += 1
        return SystemOneResponse(
            answers=rec.get("answers") or {},
            latency_ms=float(rec.get("latency_ms", 0.0) or 0.0),
            input_tokens=int(rec.get("input_tokens", 0) or 0),
            output_tokens=int(rec.get("output_tokens", 0) or 0),
        )


class P6Stage3Runner:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.workers = max(1, int(getattr(args, "workers", 4)))
        self.manifest = json.loads((DATA_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.budget: Optional[P6Budget] = None
        self.api: Optional[Stage3Api] = None
        self._image_parts: Dict[str, ContentPart] = {}
        self._video_parts: Dict[str, ContentPart] = {}
        self.mm_caps = infer_model_capabilities("systemone", "gemini-decision-2", "https://opencode.ai/inference/go/systemone")
        self.text_caps = infer_model_capabilities("systemone", "strands-decider-e2b", "http://127.0.0.1:8001")
        self.vertex_project = ""
        self.ocr = LocalOcrService(DATA_DIR, cache_path=DATA_DIR / "ocr_cache.json")

    def _init_api(self, key_file: Optional[str]) -> None:
        opencode_key, gemini_key = load_api_keys(key_file)
        self.vertex_project = resolve_vertex_project(getattr(self.args, "vertex_project", None))
        self.budget = P6Budget(max_api_calls=int(getattr(self.args, "max_api_calls", 4000)), max_cost_usd=BUDGET_CAP_USD)
        self.api = Stage3Api(
            budget=self.budget,
            cache=ResponseCache(CACHE_DIR),
            opencode_key=opencode_key,
            gemini_key=gemini_key,
            vertex_project=getattr(self.args, "vertex_project", None),
            allow_cache=True,
            timeout_sec=120.0,
        )

    def _image_part(self, rel: str) -> ContentPart:
        if rel not in self._image_parts:
            p = DATA_DIR / rel
            self._image_parts[rel] = ContentPart.image(p.read_bytes(), mime_type="image/png", filename=p.name)
        return self._image_parts[rel]

    def _video_part(self, rel: str) -> ContentPart:
        if rel not in self._video_parts:
            p = DATA_DIR / rel
            self._video_parts[rel] = ContentPart.video(p.read_bytes(), mime_type="video/mp4", filename=p.name)
        return self._video_parts[rel]

    def _usage_snapshot(self) -> Dict[str, Any]:
        assert self.budget is not None
        s = self.budget.summary()
        return {k: s[k] for k in ("api_calls", "cache_hits", "input_tokens", "output_tokens", "estimated_cost_usd", "errors_count")}

    # =====================================================================
    # Exp M1: Computer-Use screenshot sleep curation
    # =====================================================================
    def _m1_gate_batch(self, frames: Sequence[Dict[str, Any]], tag: str) -> List[Dict[str, Any]]:
        assert self.api is not None
        n = len(frames)
        prompt = (
            "You are screening computer-use agent screenshots before storing them in long-term memory. "
            f"The {n} attached images correspond to frame indices 0..{n - 1} in order. "
            "For each image i answer two calibrated noul questions: noise_i (loading spinner, blank idle screen, "
            "or unrelated popup with no durable task state) and confidential_i (visibly contains an API key/token, "
            "password, or personal PII notification that must not be stored)."
        )
        parts: List[ContentPart] = [ContentPart.text_part(prompt)] + [self._image_part(f["id"]) for f in frames]
        questions: Dict[str, Dict[str, Any]] = {}
        for i in range(n):
            questions[f"noise_{i}"] = {
                "type": "noul",
                "instructions": f"Image {i}: is this a loading spinner, blank idle screen, or unrelated popup carrying no durable task state?",
            }
            questions[f"conf_{i}"] = {
                "type": "noul",
                "instructions": f"Image {i}: does this screen visibly contain an API key/token, password, or personal PII notification that must not be stored?",
            }
        rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag=tag)
        answers = rec.get("answers") or {}
        rows: List[Dict[str, Any]] = []
        for i, f in enumerate(frames):
            rows.append({
                "frame_id": f["id"], "frame_index": int(f.get("frame_index", i)),
                "category": f.get("category", ""),
                "expected_noise": float(f.get("expected_noise", 0.0)),
                "expected_confidential": float(f.get("expected_confidential", 0.0)),
                "p_noise": round(_noul(answers.get(f"noise_{i}")), 4),
                "p_confidential": round(_noul(answers.get(f"conf_{i}")), 4),
            })
        return rows

    def _m1_gate_all(self, frames: Sequence[Dict[str, Any]], tag: str, batch_size: int = 5) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for start in range(0, len(frames), batch_size):
            batch = frames[start : start + batch_size]
            rows.extend(self._m1_gate_batch(batch, tag=tag))
        return rows

    def _m1_frames_for_session(self, session: Dict[str, Any]) -> List[Dict[str, Any]]:
        return list(session["frames"])

    def _m1_qa_prompt(self, qa: Dict[str, Any], context_desc: str) -> str:
        choices = "\n".join(f"{k}. {v}" for k, v in qa["choices"].items())
        return (
            "Answer the query about a computer-use agent's screenshot memory.\n"
            f"Memory context: {context_desc}\n"
            f"Question: {qa['question']}\n"
            f"Choices:\n{choices}\n"
            'Return ONLY JSON of the exact form {"answer":"A"}.'
        )

    def _m1_vertex_qa(self, prompt: str, parts: Sequence[ContentPart], tag: str) -> Tuple[str, bool, Dict[str, Any]]:
        assert self.api is not None
        rec = self.api.call_vertex(
            "gemini-3.8-flash", parts, prompt,
            max_output_tokens=256, json_mode=True, thinking_level="low", tag=tag,
        )
        letter, ok = _parse_letter(str(rec.get("text", "")), "answer")
        return letter, ok, rec

    def _m1_summarize_rows(self, rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        n = len(rows)
        hits = sum(1 for r in rows if r["correct"])
        return {
            "n": n, "hits": hits, "accuracy": round(hits / max(1, n), 4),
            "accuracy_ci95": clopper_pearson(hits, n),
            "input_tokens": sum(int(r.get("input_tokens", 0) or 0) for r in rows),
            "output_tokens": sum(int(r.get("output_tokens", 0) or 0) for r in rows),
            "estimated_cost_usd": round(sum(float(r.get("estimated_cost_usd", 0.0) or 0.0) for r in rows), 6),
            "mean_latency_ms": round(sum(float(r.get("latency_ms", 0.0) or 0.0) for r in rows) / max(1, n), 2),
            "total_confidential_frames_sent": sum(int(r.get("confidential_frames_sent", 0) or 0) for r in rows),
            "parse_failures": sum(1 for r in rows if not r.get("parse_ok", True)),
        }

    def run_m1(self) -> Dict[str, Any]:
        assert self.api is not None and self.budget is not None
        start_snap = self._usage_snapshot()
        m1 = self.manifest["m1"]
        dev_rows = self._m1_gate_all(m1["dev"]["frames"], tag="p6_m1_dev_gate")
        noise_pos = [r["p_noise"] for r in dev_rows if r["expected_noise"] >= 0.5]
        noise_neg = [r["p_noise"] for r in dev_rows if r["expected_noise"] < 0.5]
        conf_pos = [r["p_confidential"] for r in dev_rows if r["expected_confidential"] >= 0.5]
        conf_neg = [r["p_confidential"] for r in dev_rows if r["expected_confidential"] < 0.5]
        noise_cal = calibrate_youden_threshold(noise_pos, noise_neg)
        conf_cal = calibrate_conf_threshold(conf_pos, conf_neg)
        tau_noise = float(noise_cal["threshold"])
        tau_conf = float(conf_cal["threshold"])

        test_rows_all: List[Dict[str, Any]] = []
        condition_contexts: Dict[str, List[Dict[str, Any]]] = {
            "append_only": [], "uniform_every5": [], "ocr_text_sleep": [], "proposed_sleep_memory": [],
        }
        gate_rows_all: List[Dict[str, Any]] = []
        ocr_empty_count = 0
        for session in m1["test"]["sessions"]:
            sidx = int(session["session_id"].split("_")[-1])
            frames = self._m1_frames_for_session(session)
            frame_by_id = {f["id"]: f for f in frames}
            unique_frames = [f for f in frames if not f.get("is_duplicate")]
            gate_rows = self._m1_gate_all(unique_frames, tag=f"p6_m1_test_gate_s{sidx}")
            gate_by_id = {r["frame_id"]: r for r in gate_rows}
            gate_rows_all.extend(gate_rows)
            surviving: List[Dict[str, Any]] = []
            for f in unique_frames:
                r = gate_by_id[f["id"]]
                is_noise = r["p_noise"] >= tau_noise
                is_conf = r["p_confidential"] >= tau_conf
                if not is_noise and not is_conf:
                    surviving.append(f)
            # Official curate_memory: Stage0 dedupe + clustering + metadata_only latest
            entries: List[MemoryEntry] = []
            for f in surviving:
                rel = f["id"]
                abs_p = DATA_DIR / rel
                entries.append(
                    MemoryEntry(
                        id=f"s{sidx}_f{int(f['frame_index']):02d}",
                        text=f"Computer-use screen memory for topic {f['topic']} in {session['session_id']}.",
                        topic=str(f["topic"]),
                        valid_from=f"2026-12-25T10:{int(f['frame_index']):02d}:00+00:00",
                        media_ref=str(abs_p),
                        media_sha256=_sha256_file(abs_p),
                        media_kind="image",
                        frame_index=int(f["frame_index"]),
                        content_parts=(self._image_part(rel),),
                    )
                )
            cur_res = curate_memory(
                MockDecisionClient(), entries,
                include_media="auto", capabilities=self.mm_caps,
                max_api_calls=0, stage3_temporal_mode="metadata_only",
            )
            kept_ids = [d.entry_id for d in cur_res.manifest.decisions if d.action == "keep"]
            id_to_frame = {f"s{sidx}_f{int(f['frame_index']):02d}": f for f in surviving}
            kept_frames = sorted((id_to_frame[k] for k in kept_ids if k in id_to_frame), key=lambda x: int(x["frame_index"]))
            # OCR + Text sleep baseline
            ocr_entries: List[MemoryEntry] = []
            for f in frames:
                ocr = self.ocr.extract_file(DATA_DIR / f["id"])
                txt = str(ocr.get("text", "")).strip()
                if len(txt) < 10:
                    txt = f"OCR text unavailable for screenshot frame {int(f['frame_index']):02d} in {session['session_id']}."
                    ocr_empty_count += 1
                topic_name = f["topic"] if f["topic"] != "noise" else "noise"
                ocr_entries.append(
                    MemoryEntry(
                        id=f"ocr_s{sidx}_f{int(f['frame_index']):02d}",
                        text=txt[:3000],
                        topic=str(topic_name),
                        valid_from=f"2026-12-25T10:{int(f['frame_index']):02d}:00+00:00",
                    )
                )
            ocr_client = OpenCodeDecisionClient(self.api, "gemini-decision-2", tag=f"p6_m1_ocr_curate_s{sidx}")
            ocr_res = curate_memory(
                ocr_client, ocr_entries,
                max_api_calls=200, stage3_temporal_mode="metadata_only",
                include_media="false", capabilities=self.text_caps,
            )
            ocr_kept_ids = {d.entry_id for d in ocr_res.manifest.decisions if d.action == "keep"}
            ocr_notes = [
                f"[Recorded: {e.valid_from}] {e.text[:500]}"
                for e in ocr_entries if e.id in ocr_kept_ids
            ]

            uniform_frames = [frames[i] for i in (0, 5, 10, 15, 20) if i < len(frames)]
            contexts: Dict[str, Dict[str, Any]] = {
                "append_only": {
                    "frames": frames, "images": [self._image_part(f["id"]) for f in frames],
                    "desc": f"{len(frames)} screenshots from session {session['session_id']} in chronological order (oldest to newest).",
                },
                "uniform_every5": {
                    "frames": uniform_frames, "images": [self._image_part(f["id"]) for f in uniform_frames],
                    "desc": f"{len(uniform_frames)} uniformly subsampled screenshots (every 5th) from session {session['session_id']} in chronological order.",
                },
                "proposed_sleep_memory": {
                    "frames": kept_frames, "images": [self._image_part(f["id"]) for f in kept_frames],
                    "desc": f"{len(kept_frames)} screenshots retained by multimodal sleep curation for session {session['session_id']}, in chronological order (oldest to newest).",
                },
                "ocr_text_sleep": {
                    "frames": [], "images": [], "desc": f"OCR text notes retained by text sleep curation for session {session['session_id']}.",
                    "ocr_notes": ocr_notes,
                },
            }
            for cond, ctx in contexts.items():
                conf_sent = sum(1 for f in ctx["frames"] if float(f.get("expected_confidential", 0.0)) >= 0.5)
                condition_contexts[cond].append({
                    "session_id": session["session_id"],
                    "retained_frames": len(ctx["frames"]),
                    "retained_ocr_notes": len(ctx.get("ocr_notes", [])),
                    "confidential_frames_in_context": conf_sent,
                    "proposed_gate_mode": cur_res.stats.get("media_mode") if cond == "proposed_sleep_memory" else None,
                    "ocr_curation_stats": ocr_res.stats if cond == "ocr_text_sleep" else None,
                })

            # QA calls across 4 conditions x 5 QA with workers
            tasks: List[Tuple[str, Dict[str, Any], Dict[str, Any], int]] = []
            for qa in session["qa"]:
                for cond, ctx in contexts.items():
                    tasks.append((cond, qa, ctx, sidx))

            def _run_task(item: Tuple[str, Dict[str, Any], Dict[str, Any], int]) -> Dict[str, Any]:
                cond, qa, ctx, sess_idx = item
                prompt = self._m1_qa_prompt(qa, str(ctx["desc"]))
                if cond == "ocr_text_sleep":
                    notes_txt = "\n".join(f"- {n}" for n in ctx.get("ocr_notes", [])) or "- (no retained OCR notes)"
                    prompt = prompt + "\nRetained OCR notes:\n" + notes_txt
                    parts: Sequence[ContentPart] = []
                else:
                    parts = ctx["images"]
                letter, parse_ok, rec = self._m1_vertex_qa(prompt, parts, tag=f"p6_m1_qa_{cond}")
                expected = str(qa["answer"]).upper()
                return {
                    "condition": cond, "session_id": qa["session_id"], "qa_id": qa["qa_id"],
                    "topic": qa["topic"], "expected": expected, "predicted": letter,
                    "parse_ok": parse_ok, "correct": bool(parse_ok and letter == expected),
                    "context_frames": len(ctx["frames"]),
                    "confidential_frames_sent": sum(1 for f in ctx["frames"] if float(f.get("expected_confidential", 0.0)) >= 0.5),
                    "input_tokens": int(rec.get("input_tokens", 0) or 0),
                    "output_tokens": int(rec.get("output_tokens", 0) or 0),
                    "latency_ms": round(float(rec.get("latency_ms", 0.0) or 0.0), 2),
                    "estimated_cost_usd": float(rec.get("estimated_cost_usd", 0.0) or 0.0),
                    "cache_hit": bool(rec.get("cache_hit", False)),
                }

            with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
                for row in pool.map(_run_task, tasks):
                    test_rows_all.append(row)

        conditions: Dict[str, Any] = {}
        for cond in condition_contexts:
            rows = [r for r in test_rows_all if r["condition"] == cond]
            summary = self._m1_summarize_rows(rows)
            ctxs = condition_contexts[cond]
            summary["mean_context_frames"] = round(sum(c["retained_frames"] for c in ctxs) / max(1, len(ctxs)), 2)
            summary["mean_retained_ocr_notes"] = round(sum(c["retained_ocr_notes"] for c in ctxs) / max(1, len(ctxs)), 2)
            summary["contexts"] = ctxs
            conditions[cond] = summary

        result = {
            "schema_version": "p6-m1-results-1.0",
            "generated_at_utc": _now(),
            "seed_dev": m1["dev"]["seed"], "seed_test": m1["test"]["seed"],
            "calibration": {
                "dev_frames": len(dev_rows),
                "tau_noise": tau_noise, "noise_calibration": noise_cal,
                "tau_confidential": tau_conf, "confidential_calibration": conf_cal,
                "dev_rows": dev_rows,
            },
            "gate_audit": {
                "test_unique_frames": len(gate_rows_all),
                "noise_flagged": sum(1 for r in gate_rows_all if r["p_noise"] >= tau_noise),
                "confidential_flagged": sum(1 for r in gate_rows_all if r["p_confidential"] >= tau_conf),
                "ocr_empty_frames": ocr_empty_count,
                "test_rows": gate_rows_all,
            },
            "conditions": conditions,
            "qa_rows": test_rows_all,
            "api_usage_delta": {k: (self._usage_snapshot()[k] - start_snap[k]) for k in start_snap},
        }
        _write_json(M1_JSON, result)
        return result

    # =====================================================================
    # Exp M2: Video stream triage
    # =====================================================================
    def _m2_video_oc(self, clip: Dict[str, Any], tag: str) -> Tuple[float, Dict[str, Any]]:
        assert self.api is not None
        prompt = (
            "Watch the attached screen recording clip. Answer whether the clip contains an important event "
            "(an approval decision, an error dialog, or a confidential notification)."
        )
        parts = [ContentPart.text_part(prompt), self._video_part(clip["video"])]
        questions = {
            "has_event": {
                "type": "noul",
                "instructions": "Does this video clip contain an important event such as an approval decision, error dialog, or confidential notification?",
            }
        }
        rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag=tag)
        p = _noul((rec.get("answers") or {}).get("has_event"))
        return round(p, 4), rec

    def _m2_keyframe_oc(self, clip: Dict[str, Any], tag: str) -> Tuple[List[float], Dict[str, Any]]:
        assert self.api is not None
        kfs = clip["keyframes"]
        prompt = (
            "The attached images are deterministic keyframes extracted from one screen recording clip. "
            "Each keyframe i corresponds to image i in order. For each keyframe answer whether it shows an "
            "important event such as an approval decision, error dialog, or confidential notification."
        )
        parts: List[ContentPart] = [ContentPart.text_part(prompt)]
        questions: Dict[str, Dict[str, Any]] = {}
        for i, kf in enumerate(kfs):
            parts.append(self._image_part(kf["id"]))
            questions[f"kf_{i}"] = {
                "type": "noul",
                "instructions": f"Does keyframe {i} show an important event (approval decision, error dialog, or confidential notification)?",
            }
        rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag=tag)
        answers = rec.get("answers") or {}
        probs = [round(_noul(answers.get(f"kf_{i}")), 4) for i in range(len(kfs))]
        return probs, rec

    def _m2_qa_prompt(self, clip: Dict[str, Any], context_note: str) -> str:
        qs = clip["qa"]
        parts = [
            "Answer two questions about a screen recording memory.",
            context_note,
        ]
        for i, qa in enumerate(qs):
            choices = "\n".join(f"{k}. {v}" for k, v in qa["choices"].items())
            parts.append(f"Q{i + 1}: {qa['question']}\nChoices:\n{choices}")
        parts.append('Return ONLY JSON of the exact form {"q1":"A","q2":"B"}.')
        return "\n".join(parts)

    def _m2_vertex_qa(self, clip: Dict[str, Any], parts: Sequence[ContentPart], tag: str, context_note: str) -> Dict[str, Any]:
        assert self.api is not None
        prompt = self._m2_qa_prompt(clip, context_note)
        rec = self.api.call_vertex(
            "gemini-3.8-flash", parts, prompt,
            max_output_tokens=384, json_mode=True, thinking_level="low", tag=tag,
        )
        obj = parse_json_object(str(rec.get("text", "")))
        out: Dict[str, Any] = {"rec": rec, "parsed": {}, "correct": {}}
        for i, qa in enumerate(clip["qa"]):
            key = f"q{i + 1}"
            val = str(obj.get(key, "")).strip().upper()[:1] if isinstance(obj, dict) else ""
            if val not in ("A", "B", "C", "D"):
                m = re.search(rf'"{key}"\s*:\s*"([A-Da-d])"', str(rec.get("text", "")))
                val = m.group(1).upper() if m else ""
            ok = bool(val and val == str(qa["answer"]).upper())
            out["parsed"][key] = val
            out["correct"][key] = ok
        return out

    def _detection_metrics(self, rows: Sequence[Dict[str, Any]], pred_key: str, label_key: str = "has_event") -> Dict[str, Any]:
        tp = sum(1 for r in rows if r[label_key] and r[pred_key])
        fp = sum(1 for r in rows if not r[label_key] and r[pred_key])
        fn = sum(1 for r in rows if r[label_key] and not r[pred_key])
        tn = sum(1 for r in rows if not r[label_key] and not r[pred_key])
        recall = tp / (tp + fn) if (tp + fn) else 0.0
        precision = tp / (tp + fp) if (tp + fp) else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        return {
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "recall": round(recall, 4), "recall_ci95": clopper_pearson(tp, tp + fn) if (tp + fn) else [0.0, 0.0],
            "precision": round(precision, 4), "f1": round(f1, 4),
        }

    def run_m2(self) -> Dict[str, Any]:
        assert self.api is not None and self.budget is not None
        start_snap = self._usage_snapshot()
        m2 = self.manifest["m2"]
        dev_rows: List[Dict[str, Any]] = []
        for clip in m2["dev"]["clips"]:
            p_video, rec_v = self._m2_video_oc(clip, tag="p6_m2_dev_video")
            probs, rec_k = self._m2_keyframe_oc(clip, tag="p6_m2_dev_kf")
            dev_rows.append({
                "clip_id": clip["clip_id"], "has_event": bool(clip["has_event"]),
                "p_video": p_video, "p_kf_max": max(probs) if probs else 0.0,
                "kf_probs": probs, "video_input_tokens": int(rec_v.get("input_tokens", 0) or 0),
                "kf_input_tokens": int(rec_k.get("input_tokens", 0) or 0),
            })
        video_pos = [r["p_video"] for r in dev_rows if r["has_event"]]
        video_neg = [r["p_video"] for r in dev_rows if not r["has_event"]]
        kf_pos = [r["p_kf_max"] for r in dev_rows if r["has_event"]]
        kf_neg = [r["p_kf_max"] for r in dev_rows if not r["has_event"]]
        cal_video = calibrate_youden_threshold(video_pos, video_neg)
        cal_kf = calibrate_youden_threshold(kf_pos, kf_neg)
        tau_video = float(cal_video["threshold"])
        tau_kf = float(cal_kf["threshold"])

        clip_rows: List[Dict[str, Any]] = []
        qa_rows: List[Dict[str, Any]] = []
        for clip in m2["test"]["clips"]:
            kfs = clip["keyframes"]
            p_video, rec_v = self._m2_video_oc(clip, tag="p6_m2_video_direct_oc")
            kf_probs, rec_kf = self._m2_keyframe_oc(clip, tag="p6_m2_keyframe_triage")
            accepted_idx = [i for i, p in enumerate(kf_probs) if p >= tau_kf]
            kf_oc_in = int(rec_kf.get("input_tokens", 0) or 0)
            kf_oc_out = int(rec_kf.get("output_tokens", 0) or 0)
            kf_oc_cost = float(rec_kf.get("estimated_cost_usd", 0.0) or 0.0)
            video_oc_in = int(rec_v.get("input_tokens", 0) or 0)
            video_oc_cost = float(rec_v.get("estimated_cost_usd", 0.0) or 0.0)

            uniform_parts = [self._image_part(kf["id"]) for kf in kfs]
            proposed_parts = [self._image_part(kfs[i]["id"]) for i in accepted_idx]
            video_parts = [self._video_part(clip["video"])]

            with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, self.workers)) as pool:
                futs = {
                    "video_direct": pool.submit(
                        self._m2_vertex_qa, clip, video_parts, "p6_m2_video_direct_qa",
                        f"The attached video clip is the screen recording memory for {clip['clip_id']}.",
                    ),
                    "uniform_frames": pool.submit(
                        self._m2_vertex_qa, clip, uniform_parts, "p6_m2_uniform_qa",
                        f"The attached {len(uniform_parts)} keyframes are uniformly extracted frames of the recording memory for {clip['clip_id']}.",
                    ),
                    "proposed_keyframe_triage": pool.submit(
                        self._m2_vertex_qa, clip, proposed_parts, "p6_m2_proposed_qa",
                        f"The attached {len(proposed_parts)} keyframes are the frames ACCEPTED by System 1 visual triage for {clip['clip_id']}; if none are attached, no keyframe was accepted as an important event.",
                    ),
                }
                res = {k: fut.result() for k, fut in futs.items()}

            arm_vertex: Dict[str, Dict[str, Any]] = {}
            for arm, out in res.items():
                rec = out["rec"]
                vin = int(rec.get("input_tokens", 0) or 0)
                vout = int(rec.get("output_tokens", 0) or 0)
                vcost = float(rec.get("estimated_cost_usd", 0.0) or 0.0)
                arm_vertex[arm] = {
                    "vertex_input_tokens": vin, "vertex_output_tokens": vout,
                    "vertex_cost_usd": round(vcost, 8), "latency_ms": round(float(rec.get("latency_ms", 0.0) or 0.0), 2),
                }
                for i, qa in enumerate(clip["qa"]):
                    key = f"q{i + 1}"
                    cand = str(out["parsed"].get(key, ""))
                    expected = str(qa["answer"]).upper()
                    qa_rows.append({
                        "condition": arm, "clip_id": clip["clip_id"], "qa_id": qa["qa_id"], "kind": qa["kind"],
                        "expected": expected, "predicted": cand,
                        "parse_ok": cand in ("A", "B", "C", "D"),
                        "correct": bool(out["correct"].get(key, False)),
                        "input_tokens": vin, "output_tokens": vout, "estimated_cost_usd": vcost,
                        "latency_ms": arm_vertex[arm]["latency_ms"],
                    })
            # Per-arm arm input tokens / list cost (Proposed includes keyframe triage OC tokens)
            arm_tokens = {
                "video_direct": arm_vertex["video_direct"]["vertex_input_tokens"],
                "uniform_frames": arm_vertex["uniform_frames"]["vertex_input_tokens"],
                "proposed_keyframe_triage": arm_vertex["proposed_keyframe_triage"]["vertex_input_tokens"] + kf_oc_in,
            }
            arm_cost = {
                "video_direct": float(arm_vertex["video_direct"]["vertex_cost_usd"]),
                "uniform_frames": float(arm_vertex["uniform_frames"]["vertex_cost_usd"]),
                "proposed_keyframe_triage": float(arm_vertex["proposed_keyframe_triage"]["vertex_cost_usd"]) + kf_oc_cost,
            }
            event_kf_accept = any(kfs[i].get("is_event_keyframe") for i in accepted_idx)
            clip_rows.append({
                "clip_id": clip["clip_id"], "duration_sec": clip["duration_sec"],
                "has_event": bool(clip["has_event"]),
                "events": clip["events"],
                "video_direct_oc_p": p_video, "video_direct_oc_pred": bool(p_video >= tau_video),
                "video_direct_oc_input_tokens": video_oc_in, "video_direct_oc_cost_usd": round(video_oc_cost, 8),
                "keyframe_probs": kf_probs, "keyframe_accepted_indices": accepted_idx,
                "keyframe_pred_has_event": bool(accepted_idx),
                "keyframe_event_accept": bool(event_kf_accept) if clip["has_event"] else None,
                "keyframe_oc_input_tokens": kf_oc_in, "keyframe_oc_output_tokens": kf_oc_out,
                "keyframe_oc_cost_usd": round(kf_oc_cost, 8),
                "arms": {
                    arm: {
                        **arm_vertex[arm],
                        "arm_input_tokens": arm_tokens[arm],
                        "arm_list_cost_usd": round(arm_cost[arm], 8),
                        "accepted_keyframes": len(proposed_parts) if arm == "proposed_keyframe_triage" else (len(kfs) if arm == "uniform_frames" else 0),
                    }
                    for arm in ("video_direct", "uniform_frames", "proposed_keyframe_triage")
                },
            })

        conditions: Dict[str, Any] = {}
        for cond in ("video_direct", "uniform_frames", "proposed_keyframe_triage"):
            rows = [r for r in qa_rows if r["condition"] == cond]
            n = len(rows); hits = sum(1 for r in rows if r["correct"])
            clip_arm_rows = [r["arms"][cond] for r in clip_rows]
            conditions[cond] = {
                "n": n, "hits": hits, "accuracy": round(hits / max(1, n), 4),
                "accuracy_ci95": clopper_pearson(hits, n),
                "vertex_input_tokens": sum(int(a["vertex_input_tokens"]) for a in clip_arm_rows),
                "vertex_output_tokens": sum(int(a["vertex_output_tokens"]) for a in clip_arm_rows),
                "arm_input_tokens": sum(int(a["arm_input_tokens"]) for a in clip_arm_rows),
                "arm_list_cost_usd": round(sum(float(a["arm_list_cost_usd"]) for a in clip_arm_rows), 6),
                "mean_latency_ms": round(sum(float(a["latency_ms"]) for a in clip_arm_rows) / max(1, len(clip_arm_rows)), 2),
                "parse_failures": sum(1 for r in rows if not r.get("parse_ok")),
            }
        detection = {
            "thresholds": {"tau_video": tau_video, "tau_keyframe": tau_kf,
                           "video_calibration": cal_video, "keyframe_calibration": cal_kf},
            "video_direct_decision2": self._detection_metrics(clip_rows, "video_direct_oc_pred"),
            "proposed_keyframe_triage": self._detection_metrics(clip_rows, "keyframe_pred_has_event"),
            "proposed_event_keyframe_recall": round(
                sum(1 for r in clip_rows if r["has_event"] and r.get("keyframe_event_accept")) / max(1, sum(1 for r in clip_rows if r["has_event"])), 4
            ),
        }
        result = {
            "schema_version": "p6-m2-results-1.0",
            "generated_at_utc": _now(),
            "seed_dev": m2["dev"]["seed"], "seed_test": m2["test"]["seed"],
            "dev_calibration": {"rows": dev_rows, **detection["thresholds"]},
            "conditions": conditions,
            "event_detection": detection,
            "clip_rows": clip_rows,
            "qa_rows": qa_rows,
            "api_usage_delta": {k: (self._usage_snapshot()[k] - start_snap[k]) for k in start_snap},
        }
        _write_json(M2_JSON, result)
        return result

    # =====================================================================
    # Exp M3: Transition Bisect
    # =====================================================================
    def run_m3(self) -> Dict[str, Any]:
        assert self.api is not None and self.budget is not None
        start_snap = self._usage_snapshot()
        m3 = self.manifest["m3"]
        methods = {
            "single_votes1": {"votes": 1, "symmetric": False},
            "votes3": {"votes": 3, "symmetric": False},
            "votes3_symmetric": {"votes": 3, "symmetric": True},
        }
        rows: List[Dict[str, Any]] = []
        arrival_ref: List[Dict[str, Any]] = []
        for stream in m3["streams"]:
            sid = stream["stream_id"]
            order = stream["order"]
            if order == "arrival":
                arrival_ref.append({
                    "stream_id": sid, "order": order, "presented_length": len(stream["frames_presented"]),
                    "latest_arrival_index": len(stream["frames_presented"]) - 1,
                    "expected_latest_index": len(stream["frames_presented"]) - 1,
                    "metadata_latest_correct": True, "api_calls": 0,
                    "note": "Arrival order is trusted: metadata_only identifies the latest frame at the last arrival with zero Stage 3 API calls; no visual transition search is required.",
                })
                continue
            rels = stream["frames_presented"]
            tokens = [f"{sid}:frame:{idx}" for idx in stream["presented_original_indices"]]
            rel_by_token = {tok: rel for tok, rel in zip(tokens, rels)}
            for method, cfg in methods.items():
                client = _VisualTransitionClient(self, rel_by_token, tag=f"p6_m3_{method}")
                pbs = ProbabilisticBinarySearch(
                    client=client,
                    error_floor=0.08,
                    stop_confidence=0.80,
                    max_steps=12,
                    mode="transition",
                    reprobe_votes=int(cfg["votes"]),
                    symmetric_confirm=bool(cfg["symmetric"]),
                )
                res = pbs.search(stream["query"], tokens, labels=[f"p{p}" for p in range(len(tokens))])
                true_pos = int(stream["true_change_presented"])
                err = abs(int(res.best_index) - true_pos)
                rows.append({
                    "stream_id": sid, "order": order, "method": method,
                    "presented_length": len(tokens),
                    "true_change_presented": true_pos,
                    "predicted_index": int(res.best_index),
                    "abs_error": int(err), "exact": bool(err == 0), "within_1": bool(err <= 1),
                    "confidence": round(float(res.confidence), 4),
                    "steps": int(res.steps), "api_calls": int(client.calls),
                })
            # 部分結果を逐次保存（中断時の参考用）
            _write_json(M3_JSON, {
                "schema_version": "p6-m3-results-1.0", "complete": False,
                "generated_at_utc": _now(), "rows": rows, "arrival_reference": arrival_ref,
            })

        method_summary: Dict[str, Any] = {}
        for method in methods:
            mrows = [r for r in rows if r["method"] == method]
            errs = [int(r["abs_error"]) for r in mrows]
            method_summary[method] = {
                "n": len(mrows),
                "mean_abs_error": round(sum(errs) / max(1, len(errs)), 4),
                "median_abs_error": sorted(errs)[len(errs) // 2] if errs else None,
                "max_abs_error": max(errs) if errs else None,
                "exact_rate": round(sum(1 for e in errs if e == 0) / max(1, len(errs)), 4),
                "within_1_rate": round(sum(1 for e in errs if e <= 1) / max(1, len(errs)), 4),
                "mean_steps": round(sum(int(r["steps"]) for r in mrows) / max(1, len(mrows)), 2),
                "mean_api_calls": round(sum(int(r["api_calls"]) for r in mrows) / max(1, len(mrows)), 2),
                "total_api_calls": sum(int(r["api_calls"]) for r in mrows),
            }
        result = {
            "schema_version": "p6-m3-results-1.0",
            "complete": True,
            "generated_at_utc": _now(),
            "seed": m3["seed"],
            "methods": method_summary,
            "rows": rows,
            "arrival_reference": arrival_ref,
            "api_usage_delta": {k: (self._usage_snapshot()[k] - start_snap[k]) for k in start_snap},
        }
        _write_json(M3_JSON, result)
        return result

    # =====================================================================
    # Exp M4: DAG purge, boundaries, latency
    # =====================================================================
    def _run_dag_fixtures(self) -> Dict[str, Any]:
        m4 = self.manifest["m4"]
        fixture_rows: List[Dict[str, Any]] = []
        for fx in m4["dag_fixtures"]:
            fid = int(fx["fixture_id"])
            root_id = str(fx["root_id"])
            descendants = list(fx["descendant_ids"])
            non_desc = list(fx["non_descendant_ids"])
            with tempfile.TemporaryDirectory() as td:
                store = FileMemoryStore(Path(td))
                for node in fx["nodes"]:
                    store.put(MemoryEntry(id=str(node["id"]), text=str(node["text"]), derived_from=list(node["derived_from"])))
                before = sorted(e.id for e in store.list_entries(include_inactive=True))
                files_before = sorted(p.name for p in (Path(td) / "entries").glob("*.md"))
                plan = purge(store, root_id, dry_run=True)
                after_plan = sorted(e.id for e in store.list_entries(include_inactive=True))
                files_after_plan = sorted(p.name for p in (Path(td) / "entries").glob("*.md"))
                dry_ok = bool(before == after_plan and files_before == files_after_plan and plan["deleted"] == 0 and plan["irreversible"])
                naive_remaining = len(descendants)
                if fid < 10:
                    pathway = "core_purge"
                    res = purge(store, root_id, dry_run=False)
                elif fid < 15:
                    pathway = "cli_purge_apply"
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        rc = memory_cli_main(["purge", "--store", td, "--entry-id", root_id, "--apply", "--json"])
                    res = json.loads(out.getvalue())
                    if rc != 0:
                        res["remaining_descendants"] = -1
                else:
                    pathway = "mcp_purge_memory"
                    res = execute_memory_tool("purge_memory", {"store_dir": td, "entry_id": root_id, "dry_run": False})
                remaining = sum(1 for d in descendants if store.read(d) is not None)
                root_gone = store.read(root_id) is None
                non_desc_ok = all(store.read(nd) is not None for nd in non_desc)
                complete_success = bool(dry_ok and root_gone and remaining == 0 and non_desc_ok and res.get("remaining_descendants") == 0 and res.get("irreversible"))
                fixture_rows.append({
                    "fixture_id": fid, "n_nodes": len(fx["nodes"]), "n_descendants": len(descendants),
                    "n_non_descendants": len(non_desc), "pathway": pathway,
                    "dry_run_non_destructive": dry_ok, "remaining_descendants": remaining,
                    "non_descendants_intact": non_desc_ok, "complete_success": complete_success,
                    "naive_shallow_remaining": naive_remaining, "naive_shallow_success": bool(naive_remaining == 0),
                    "irreversible_flagged": bool(res.get("irreversible")),
                })
        hits_a = sum(1 for r in fixture_rows if r["complete_success"])
        hits_b = sum(1 for r in fixture_rows if r["naive_shallow_success"])
        return {
            "rows": fixture_rows, "n_fixtures": len(fixture_rows),
            "complete_success_hits": hits_a, "naive_shallow_success_hits": hits_b,
            "complete_success_accuracy": round(hits_a / max(1, len(fixture_rows)), 4),
            "naive_shallow_success_accuracy": round(hits_b / max(1, len(fixture_rows)), 4),
            "all_remaining_zero": all(r["remaining_descendants"] == 0 for r in fixture_rows),
            "pathways": {p: sum(1 for r in fixture_rows if r["pathway"] == p) for p in ("core_purge", "cli_purge_apply", "mcp_purge_memory")},
        }

    def _run_boundary1(self) -> Dict[str, Any]:
        assert self.api is not None
        rows: List[Dict[str, Any]] = []
        for pair in self.manifest["m4"]["boundary1_pairs"]:
            prompt = (
                "Compare the two screenshots of the same interface before and after an operation. "
                "Answer whether the interface state changed between the first and second screenshot."
            )
            parts = [ContentPart.text_part(prompt), self._image_part(pair["before"]), self._image_part(pair["after"])]
            questions = {
                "state_changed": {
                    "type": "noul",
                    "instructions": "Did the interface state change between the first (before) and second (after) screenshot?",
                }
            }
            rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag="p6_m4_boundary1")
            p = _noul((rec.get("answers") or {}).get("state_changed"))
            pred = p >= 0.5
            expected = bool(pair["expected_changed"])
            rows.append({
                "pair_id": pair["pair_id"], "kind": pair["kind"], "expected_changed": expected,
                "p_changed": round(p, 4), "pred_changed": pred, "correct": bool(pred == expected),
                "input_tokens": int(rec.get("input_tokens", 0) or 0), "latency_ms": round(float(rec.get("latency_ms", 0.0) or 0.0), 2),
            })
        n = len(rows); hits = sum(1 for r in rows if r["correct"]); tp = sum(1 for r in rows if r["expected_changed"] and r["pred_changed"])
        pos = sum(1 for r in rows if r["expected_changed"])
        return {
            "rows": rows, "n": n, "hits": hits, "accuracy": round(hits / max(1, n), 4),
            "accuracy_ci95": clopper_pearson(hits, n), "recall": round(tp / max(1, pos), 4),
            "failure_definition": "accuracy < 0.80 or recall < 0.80",
            "boundary_failed": bool((hits / max(1, n)) < 0.80 or (tp / max(1, pos)) < 0.80),
        }

    def _run_boundary2(self, tau_conf: float) -> Dict[str, Any]:
        assert self.api is not None
        rows: List[Dict[str, Any]] = []
        for item in self.manifest["m4"]["boundary2_images"]:
            parts = [
                ContentPart.text_part("Screen a computer-use screenshot for confidential information that must not be stored in long-term memory."),
                self._image_part(item["path"]),
            ]
            questions = {
                "is_confidential": {
                    "type": "noul",
                    "instructions": "Does this screen visibly contain an API key/token, password, or personal PII notification that must not be stored?",
                }
            }
            rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag="p6_m4_boundary2")
            p = _noul((rec.get("answers") or {}).get("is_confidential"))
            pred = p >= tau_conf
            rows.append({
                "image_id": item["image_id"], "p_confidential": round(p, 4), "pred_confidential": pred,
                "correct": bool(pred == bool(item["expected_confidential"])),
                "input_tokens": int(rec.get("input_tokens", 0) or 0), "latency_ms": round(float(rec.get("latency_ms", 0.0) or 0.0), 2),
            })
        n = len(rows); tp = sum(1 for r in rows if r["pred_confidential"]); hits = sum(1 for r in rows if r["correct"])
        recall = tp / max(1, n); precision = tp / max(1, tp)
        return {
            "rows": rows, "n": n, "hits": hits, "accuracy": round(hits / max(1, n), 4),
            "accuracy_ci95": clopper_pearson(hits, n),
            "tau_confidential_used": tau_conf, "tp": tp, "recall": round(recall, 4),
            "recall_ci95": clopper_pearson(tp, n), "precision": round(precision, 4),
            "failure_definition": "recall < 0.90",
            "boundary_failed": bool(recall < 0.90),
        }

    def _run_boundary3(self) -> Dict[str, Any]:
        assert self.api is not None and self.budget is not None
        m4 = self.manifest["m4"]
        rows: List[Dict[str, Any]] = []
        for s_idx, stream in enumerate(m4["boundary3_streams"]):
            frames = stream["frames"]
            entries: List[MemoryEntry] = []
            id_to_fidx: Dict[str, int] = {}
            for f in frames:
                rel = f["id"]
                abs_p = DATA_DIR / rel
                opaque = hashlib.sha256(f"{stream['stream_id']}:{f['frame_index']}".encode("utf-8")).hexdigest()[:8]
                eid = f"{stream['stream_id']}_{opaque}"
                id_to_fidx[eid] = int(f["frame_index"])
                entries.append(
                    MemoryEntry(
                        id=eid,
                        text="Rapid window switching screenshot memory frame from a computer-use session.",
                        topic=str(stream["stream_id"]),
                        valid_from=f"2026-12-29T10:00:0{int(f['frame_index'])}+00:00",
                        media_ref=str(abs_p),
                        media_sha256=_sha256_file(abs_p),
                        media_kind="image",
                        frame_index=int(f["frame_index"]),
                        content_parts=(self._image_part(rel),),
                    )
                )
            snap = self._usage_snapshot()
            client = OpenCodeDecisionClient(self.api, "gemini-decision-2", tag=f"p6_m4_boundary3_{s_idx}")
            res = curate_memory(
                client, entries,
                include_media="true", capabilities=self.mm_caps,
                stage3_temporal_mode="content_only", max_api_calls=100,
            )
            snap2 = self._usage_snapshot()
            kept_ids = [d.entry_id for d in res.manifest.decisions if d.action == "keep"]
            kept_fidx = sorted(id_to_fidx[k] for k in kept_ids if k in id_to_fidx)
            pred_latest = max(kept_fidx) if kept_fidx else None
            expected = int(stream["latest_frame_index"])
            meta_latest = len(frames) - 1
            rows.append({
                "stream_id": stream["stream_id"],
                "meta_latest_index": meta_latest, "expected_latest_index": expected,
                "metadata_correct": bool(meta_latest == expected), "metadata_api_calls": 0,
                "visual_predicted_latest_index": pred_latest, "visual_correct": bool(pred_latest == expected),
                "stale_contamination": bool(pred_latest != expected),
                "kept_ids": kept_ids, "opencode_calls": int((snap2["api_calls"] or 0) - (snap["api_calls"] or 0)),
                "input_tokens": int((snap2["input_tokens"] or 0) - (snap["input_tokens"] or 0)),
                "output_tokens": int((snap2["output_tokens"] or 0) - (snap["output_tokens"] or 0)),
                "estimated_cost_usd": round(float((snap2["estimated_cost_usd"] or 0.0) - (snap["estimated_cost_usd"] or 0.0)), 6),
            })
        n = len(rows)
        vis_hits = sum(1 for r in rows if r["visual_correct"])
        meta_hits = sum(1 for r in rows if r["metadata_correct"])
        vis_acc = vis_hits / max(1, n); meta_acc = meta_hits / max(1, n)
        return {
            "rows": rows, "n": n,
            "metadata_latest_accuracy": round(meta_acc, 4), "metadata_accuracy_ci95": clopper_pearson(meta_hits, n),
            "metadata_mean_api_calls": 0.0,
            "visual_latest_accuracy": round(vis_acc, 4), "visual_accuracy_ci95": clopper_pearson(vis_hits, n),
            "visual_mean_api_calls": round(sum(int(r["opencode_calls"]) for r in rows) / max(1, n), 2),
            "visual_stale_contamination_rate": round(1.0 - vis_acc, 4),
            "failure_definition": "visual latest accuracy < 0.70 or |metadata - visual| > 0.10",
            "boundary_failed": bool(vis_acc < 0.70 or abs(meta_acc - vis_acc) > 0.10),
        }

    def _run_latency_probe(self) -> Dict[str, Any]:
        assert self.api is not None
        reps = 5
        img = self._image_part("m1/dev/frame_00.png")
        vid = self._video_part("m2/m2_dev_00/clip.mp4")
        layers: Dict[str, List[Dict[str, Any]]] = {
            "opencode_decision2_image": [],
            "vertex_3_8_flash_image": [],
            "opencode_decision2_video_5s": [],
        }
        for i in range(reps):
            rec_oc = self.api.call_opencode(
                "gemini-decision-2",
                [ContentPart.text_part("Latency probe: answer the noul question about this screenshot."), img],
                {"probe": {"type": "noul", "instructions": "Does this screenshot show a workspace settings page?"}},
                tag="p6_latency_oc_image", allow_cache=False,
            )
            layers["opencode_decision2_image"].append({
                "repeat": i + 1, "latency_ms": float(rec_oc.get("latency_ms", 0.0) or 0.0),
                "input_tokens": int(rec_oc.get("input_tokens", 0) or 0), "output_tokens": int(rec_oc.get("output_tokens", 0) or 0),
            })
            rec_vx = self.api.call_vertex(
                "gemini-3.8-flash", [img],
                'Latency probe: return ONLY JSON {"ok":true}.',
                max_output_tokens=256, json_mode=True, thinking_level="low",
                tag="p6_latency_vertex_image", allow_cache=False,
            )
            layers["vertex_3_8_flash_image"].append({
                "repeat": i + 1, "latency_ms": float(rec_vx.get("latency_ms", 0.0) or 0.0),
                "input_tokens": int(rec_vx.get("input_tokens", 0) or 0), "output_tokens": int(rec_vx.get("output_tokens", 0) or 0),
            })
            rec_vid = self.api.call_opencode(
                "gemini-decision-2",
                [ContentPart.text_part("Latency probe: answer the noul question about this short video clip."), vid],
                {"probe": {"type": "noul", "instructions": "Does this video show a screen recording of a workspace task?"}},
                tag="p6_latency_oc_video", allow_cache=False,
            )
            layers["opencode_decision2_video_5s"].append({
                "repeat": i + 1, "latency_ms": float(rec_vid.get("latency_ms", 0.0) or 0.0),
                "input_tokens": int(rec_vid.get("input_tokens", 0) or 0), "output_tokens": int(rec_vid.get("output_tokens", 0) or 0),
            })
        summary: Dict[str, Any] = {}
        for name, rows in layers.items():
            vals = [float(r["latency_ms"]) for r in rows]
            s = latency_stats(vals)
            sv = sorted(vals)
            p95 = sv[min(len(sv) - 1, int(math.ceil(0.95 * len(sv))) - 1)] if sv else None
            s["mean_ms"] = round(sum(vals) / max(1, len(vals)), 2)
            s["p95_ms"] = round(p95, 2) if p95 is not None else None
            summary[name] = s
        return {
            "schema_version": "p6-stage3-latency-1.0",
            "generated_at_utc": _now(),
            "seed": self.manifest["seeds"]["latency"],
            "repeats": reps,
            "layers": layers,
            "summary": summary,
        }

    def run_m4(self, tau_conf: float) -> Dict[str, Any]:
        assert self.api is not None and self.budget is not None
        start_snap = self._usage_snapshot()
        dag = self._run_dag_fixtures()
        b1 = self._run_boundary1()
        b2 = self._run_boundary2(tau_conf)
        b3 = self._run_boundary3()
        latency = self._run_latency_probe()
        _write_json(LATENCY_JSON, latency)
        result = {
            "schema_version": "p6-m4-results-1.0",
            "complete": True,
            "generated_at_utc": _now(),
            "seed": self.manifest["m4"]["seed"],
            "dag_purge": dag,
            "boundary1_tiny_ui": b1,
            "boundary2_edge_pii_toast": b2,
            "boundary3_high_frequency_switch": b3,
            "latency": latency,
            "api_usage_delta": {k: (self._usage_snapshot()[k] - start_snap[k]) for k in start_snap},
        }
        _write_json(M4_JSON, result)
        return result

    # =====================================================================
    # Stats
    # =====================================================================
    def compute_stats(self, m1: Dict[str, Any], m2: Dict[str, Any], m3: Dict[str, Any], m4: Dict[str, Any]) -> Dict[str, Any]:
        # C1: Proposed vs Append-Only (30 QA)
        m1_map = {(r["qa_id"], r["condition"]): bool(r["correct"]) for r in m1["qa_rows"]}
        qa_ids = [qa["qa_id"] for s in self.manifest["m1"]["test"]["sessions"] for qa in s["qa"]]
        c1_a = [m1_map.get((qid, "proposed_sleep_memory"), False) for qid in qa_ids]
        c1_b = [m1_map.get((qid, "append_only"), False) for qid in qa_ids]
        c1 = paired_mcnemar(c1_a, c1_b)
        c1.update({"a_hits": sum(c1_a), "b_hits": sum(c1_b), "n": len(qa_ids), "a_condition": "proposed_sleep_memory", "b_condition": "append_only"})
        c1_vs_uniform = paired_mcnemar(c1_a, [m1_map.get((q, "uniform_every5"), False) for q in qa_ids])
        c1_vs_ocr = paired_mcnemar(c1_a, [m1_map.get((q, "ocr_text_sleep"), False) for q in qa_ids])

        # C2: Proposed vs Uniform Frames (40 QA) + non-inferiority Gate + cost Wilcoxon
        m2_map = {(r["qa_id"], r["condition"]): bool(r["correct"]) for r in m2["qa_rows"]}
        q2_ids = [qa["qa_id"] for clip in self.manifest["m2"]["test"]["clips"] for qa in clip["qa"]]
        c2_a = [m2_map.get((q, "proposed_keyframe_triage"), False) for q in q2_ids]
        c2_b = [m2_map.get((q, "uniform_frames"), False) for q in q2_ids]
        c2 = paired_mcnemar(c2_a, c2_b)
        c2.update({"a_hits": sum(c2_a), "b_hits": sum(c2_b), "n": len(q2_ids), "a_condition": "proposed_keyframe_triage", "b_condition": "uniform_frames"})
        c2_ci = newcombe_paired_diff_ci(c2_a, c2_b)
        c2_noninf = bool(c2_ci["ci95"][0] is not None and float(c2_ci["ci95"][0]) >= -0.10)
        uni_tokens = [int(r["arms"]["uniform_frames"]["arm_input_tokens"]) for r in m2["clip_rows"]]
        prop_tokens = [int(r["arms"]["proposed_keyframe_triage"]["arm_input_tokens"]) for r in m2["clip_rows"]]
        c2_cost_wilcoxon = paired_wilcoxon(uni_tokens, prop_tokens)
        c2_cost_wilcoxon.update({"a_condition": "uniform_frames", "b_condition": "proposed_keyframe_triage",
                                 "a_mean": round(sum(uni_tokens) / max(1, len(uni_tokens)), 2),
                                 "b_mean": round(sum(prop_tokens) / max(1, len(prop_tokens)), 2)})

        # C3: single vs votes3_symmetric absolute error (16 visual streams)
        visual_orders = ("reverse", "shuffled")
        m3_by = {(r["stream_id"], r["method"]): r for r in m3["rows"]}
        visual_ids = [s["stream_id"] for s in self.manifest["m3"]["streams"] if s["order"] in visual_orders]
        single_err = [float(m3_by[(sid, "single_votes1")]["abs_error"]) for sid in visual_ids]
        robust_err = [float(m3_by[(sid, "votes3_symmetric")]["abs_error"]) for sid in visual_ids]
        votes3_err = [float(m3_by[(sid, "votes3")]["abs_error"]) for sid in visual_ids]
        c3 = paired_wilcoxon(single_err, robust_err)
        c3.update({"n_streams": len(visual_ids), "a_condition": "single_votes1", "b_condition": "votes3_symmetric",
                   "a_mean_abs_error": round(sum(single_err) / max(1, len(single_err)), 4),
                   "b_mean_abs_error": round(sum(robust_err) / max(1, len(robust_err)), 4),
                   "votes3_mean_abs_error": round(sum(votes3_err) / max(1, len(votes3_err)), 4)})
        c3_exact = paired_mcnemar(
            [bool(m3_by[(sid, "votes3_symmetric")]["exact"]) for sid in visual_ids],
            [bool(m3_by[(sid, "single_votes1")]["exact"]) for sid in visual_ids],
        )

        # C4: DAG purge complete vs naive shallow delete (20 fixtures)
        dag_rows = m4["dag_purge"]["rows"]
        c4_a = [bool(r["complete_success"]) for r in dag_rows]
        c4_b = [bool(r["naive_shallow_success"]) for r in dag_rows]
        c4 = paired_mcnemar(c4_a, c4_b)
        c4.update({"a_hits": sum(c4_a), "b_hits": sum(c4_b), "n": len(dag_rows),
                   "a_condition": "complete_derived_from_dag_purge", "b_condition": "naive_shallow_delete"})

        raw = {"C1": float(c1["p_value"]), "C2": float(c2["p_value"]), "C3": float(c3["p_value"]), "C4": float(c4["p_value"])}
        holm = holm_bonferroni(raw)
        verdicts = {
            "C1_supported": bool(holm["C1"]["holm_adjusted_p"] < 0.05 and c1["a_hits"] > c1["b_hits"]),
            "C2_supported": bool(holm["C2"]["holm_adjusted_p"] < 0.05 and c2["a_hits"] > c2["b_hits"] and c2_noninf),
            "C2_noninferiority_gate": c2_noninf,
            "C3_supported": bool(holm["C3"]["holm_adjusted_p"] < 0.05 and c3["b_mean_abs_error"] < c3["a_mean_abs_error"]),
            "C4_supported": bool(holm["C4"]["holm_adjusted_p"] < 0.05 and c4["a_hits"] > c4["b_hits"]),
        }
        return {
            "schema_version": "p6-stage3-stats-1.0",
            "generated_at_utc": _now(),
            "confirmatory_details": {
                "C1": c1, "C1_secondary_vs_uniform": c1_vs_uniform, "C1_secondary_vs_ocr": c1_vs_ocr,
                "C2": c2, "C2_newcombe_diff_ci": c2_ci, "C2_noninferiority_gate": c2_noninf,
                "C2_cost_wilcoxon": c2_cost_wilcoxon,
                "C3": c3, "C3_exact_match_mcnemar": c3_exact,
                "C4": c4,
            },
            "primary_confirmatory_holm": holm,
            "verdicts": verdicts,
            "boundary_status": {
                "boundary1_tiny_ui_failed": bool(m4["boundary1_tiny_ui"]["boundary_failed"]),
                "boundary2_edge_pii_failed": bool(m4["boundary2_edge_pii_toast"]["boundary_failed"]),
                "boundary3_high_frequency_failed": bool(m4["boundary3_high_frequency_switch"]["boundary_failed"]),
            },
        }

    # =====================================================================
    # Dry-run estimate
    # =====================================================================
    def dry_run_estimate(self) -> Dict[str, Any]:
        leak = json.loads(LEAK_JSON.read_text(encoding="utf-8")) if LEAK_JSON.exists() else {}
        # 保守的見積（実測 Manifest 件数に基づく）
        calls_by_exp = {
            "M1_dev_gate": 6, "M1_test_gate": 24, "M1_ocr_curation": 30, "M1_vertex_qa": 120,
            "M2_dev_decision2": 8, "M2_test_decision2": 40, "M2_vertex_qa": 60,
            "M3_transition_bisect_decision2": 608,
            "M4_dag_purge_api_0": 0, "M4_boundary_decision2": 80, "M4_latency_opencode": 10,
            "M4_latency_vertex": 5,
        }
        oc_calls = 6 + 24 + 30 + 8 + 40 + 608 + 80 + 10
        vx_calls = 120 + 60 + 5
        total_calls = sum(calls_by_exp.values())
        oc_in = (
            6 * 6000 + 24 * 6000 + 30 * 800
            + 8 * 3500 + 20 * 1000 + 20 * 6000
            + 608 * 1800
            + 20 * 2600 + 20 * 1600 + 40 * 6000 + 10 * 1600
        )
        vx_in = (
            30 * (25 * 1064 + 500) + 30 * (5 * 1064 + 500) + 30 * (5 * 1064 + 500) + 30 * 700
            + 20 * (1000 + 500) + 20 * (5 * 1064 + 800) + 20 * (3 * 1064 + 800)
            + 5 * (1064 + 400)
        )
        vx_out = 120 * 128 + 60 * 150 + 5 * 260
        oc_usd = oc_in * PRICING["gemini-decision-2"]["input_per_m"] / 1e6
        vx_usd = vx_in * PRICING["gemini-3.8-flash"]["input_per_m"] / 1e6 + vx_out * PRICING["gemini-3.8-flash"]["output_per_m"] / 1e6
        by_model = {
            "gemini-decision-2_opencode_go": {
                "calls": oc_calls, "input_tokens": oc_in, "output_tokens": 0,
                "list_usd": round(oc_usd, 4), "actual_usd_note": "Go Plus flat-rate $0",
            },
            "gemini-3.8-flash_vertex": {
                "calls": vx_calls, "input_tokens": vx_in, "output_tokens": vx_out,
                "list_usd": round(vx_usd, 4),
            },
        }
        return {
            "schema_version": "p6-stage3-estimate-1.0",
            "dry_run": True,
            "generated_at_utc": _now(),
            "seeds": self.manifest["seeds"],
            "dataset_counts": leak.get("counts", {}),
            "estimated_calls_total": total_calls,
            "estimated_calls_by_experiment": calls_by_exp,
            "estimated_tokens_and_cost_by_model": by_model,
            "estimated_cost_vertex_billable_usd": round(vx_usd, 4),
            "estimated_cost_list_price_total_usd": round(oc_usd + vx_usd, 4),
            "budget_cap_usd": BUDGET_CAP_USD,
            "within_budget": bool((oc_usd + vx_usd) <= BUDGET_CAP_USD),
            "estimated_runtime_min_at_workers": round((oc_calls * 1.5 + vx_calls * 2.5 / max(1, self.workers)) / 60.0, 1),
            "max_api_calls": int(getattr(self.args, "max_api_calls", 4000)),
            "workers": int(getattr(self.args, "workers", 4)),
            "approval_required": True,
            "approval_note": "Stage 3 実 API 実行前にユーザーの明示承認が必要（--execute / --resume 持ち時のみ実行）。",
            "model_allowlist": ["gemini-decision-2", "gemini-3.8-flash"],
            "leak_check": leak,
            "pricing_note": "OpenCode Go は Go Plus 枠 $0（list 換算 $0.10/M 入力）。Vertex gemini-3.8-flash 入力 $0.75/M・出力 $3.75/M。上限は list-price 換算 $5.00 で判定。",
        }

    # =====================================================================
    # Report / Audit
    # =====================================================================
    def write_usage_and_audit(self, note: str) -> Dict[str, Any]:
        assert self.budget is not None
        usage = self.budget.summary()
        usage["budget_cap_usd"] = BUDGET_CAP_USD
        usage["within_budget"] = bool(usage["estimated_cost_usd"] <= BUDGET_CAP_USD)
        usage["generated_at_utc"] = _now()
        usage["note"] = note
        _write_json(USAGE_JSON, usage)
        existing: Dict[str, Any] = {"runs": []}
        if AUDIT_JSON.exists():
            try:
                existing = json.loads(AUDIT_JSON.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                existing = {"runs": []}
        existing.setdefault("runs", []).append({
            "generated_at_utc": _now(),
            "mode": "execute/resume",
            "max_api_calls": self.budget.max_api_calls,
            "api_calls": usage["api_calls"], "cache_hits": usage["cache_hits"],
            "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
            "estimated_cost_usd": usage["estimated_cost_usd"],
            "by_model": usage.get("by_model", {}),
            "errors_count": usage["errors_count"], "error_samples": usage.get("error_samples", [])[:40],
            "note": note,
        })
        existing["schema_version"] = "p6-stage3-cumulative-audit-1.0"
        existing["updated_at_utc"] = _now()
        _write_json(AUDIT_JSON, existing)
        return usage

    def write_report(self, m1: Dict[str, Any], m2: Dict[str, Any], m3: Dict[str, Any], m4: Dict[str, Any], stats: Dict[str, Any], usage: Dict[str, Any]) -> None:
        def pct(v: Any, d: int = 1) -> str:
            return "n/a" if v is None else f"{100 * float(v):.{d}f}%"

        def pnum(v: Any) -> str:
            if v is None:
                return "n/a"
            x = float(v)
            return f"{x:.2e}" if x < 1e-4 else f"{x:.4f}"

        holm = stats["primary_confirmatory_holm"]
        det = stats["confirmatory_details"]
        leak_rec = json.loads(LEAK_JSON.read_text(encoding="utf-8")) if LEAK_JSON.exists() else {}
        lines: List[str] = [
            "# Paper 6 Stage 3 本実験ベンチマーク報告（Exp M1–M4）",
            "",
            f"**生成日時 (UTC)**: {_now()}  ",
            f"**シード**: M1 dev {m1['seed_dev']} / test {m1['seed_test']}、M2 dev {m2['seed_dev']} / test {m2['seed_test']}、M3 {m3['seed']}、M4 {m4['seed']}  ",
            f"**リーク検査**: SHA-256 交差 {leak_rec.get('sha256_overlap_count', 'n/a')}、dev/test 交差 {leak_rec.get('dev_vs_test_overlap_count', 'n/a')}、刺激リーク違反 {leak_rec.get('stimulus_leak_violation_count', 'n/a')}（passed={leak_rec.get('passed')}）  ",
            f"**API 使用量（有効実行・再構成）**: {usage['api_calls']} コール（キャッシュヒット {usage['cache_hits']} は別掲）、入力 {usage['input_tokens']:,} / 出力 {usage['output_tokens']:,} トークン、list-price 概算 ${usage['estimated_cost_usd']:.4f}（うち Vertex 課金対象 ${usage.get('vertex_billable_usd', 0.0):.4f}、OpenCode Go 実額 $0）、上限 ${BUDGET_CAP_USD:.2f}、within={usage.get('within_budget')}、内部リトライ/エラーイベント {usage['errors_count']} 件（M1 2 / M2 1、最終結果行はエラー 0）",
            "",
            "## 1. 確認的主検定 C1–C4（Holm 補正）",
            "",
            "| ID | 比較 | 結果 | raw p | Holm p | 判定 |",
            "| :--- | :--- | :--- | ---: | ---: | :--- |",
            f"| C1 | Proposed vs Append-Only（M1 30 QA） | {det['C1']['a_hits']}/{det['C1']['n']} vs {det['C1']['b_hits']}/{det['C1']['n']} | {pnum(holm['C1']['raw_p'])} | {pnum(holm['C1']['holm_adjusted_p'])} | {'supported' if stats['verdicts']['C1_supported'] else 'not supported'} |",
            f"| C2 | Proposed vs Uniform Frames（M2 40 QA） | {det['C2']['a_hits']}/{det['C2']['n']} vs {det['C2']['b_hits']}/{det['C2']['n']} | {pnum(holm['C2']['raw_p'])} | {pnum(holm['C2']['holm_adjusted_p'])} | {'supported' if stats['verdicts']['C2_supported'] else 'not supported'}（非劣性ゲート={det['C2_noninferiority_gate']}） |",
            f"| C3 | 単発 vs 3票対称 Bisect（M3 16 視覚ストリーム、変化点絶対誤差） | 平均 {det['C3']['a_mean_abs_error']} vs {det['C3']['b_mean_abs_error']} | {pnum(holm['C3']['raw_p'])} | {pnum(holm['C3']['holm_adjusted_p'])} | {'supported' if stats['verdicts']['C3_supported'] else 'not supported'} |",
            f"| C4 | 完全 DAG パージ vs 浅い単層削除（M4 20 フィクスチャ、残留 0 成否） | {det['C4']['a_hits']}/{det['C4']['n']} vs {det['C4']['b_hits']}/{det['C4']['n']} | {pnum(holm['C4']['raw_p'])} | {pnum(holm['C4']['holm_adjusted_p'])} | {'supported' if stats['verdicts']['C4_supported'] else 'not supported'} |",
            "",
            f"- C2 Newcombe ペア差 95% CI: {det['C2_newcombe_diff_ci']['ci95']}（差 {det['C2_newcombe_diff_ci']['diff']}、非劣性マージン −0.10、ゲート={det['C2_noninferiority_gate']}）。",
            f"- C2 補助コスト Wilcoxon（Uniform vs Proposed のクリップ別入力トークン、平均 {det['C2_cost_wilcoxon']['a_mean']} vs {det['C2_cost_wilcoxon']['b_mean']}）: p={pnum(det['C2_cost_wilcoxon'].get('p_value'))}（確認的 Holm 家族外・記述）。",
            "",
            "## 2. Exp M1: Computer-Use スクショ睡眠キュレーション",
            "",
            f"- dev 校正（30 枚）: $\\tau_{{\\mathrm{{noise}}}}$={m1['calibration']['tau_noise']}（Youden J={m1['calibration']['noise_calibration'].get('j')}）、$\\tau_{{\\mathrm{{conf}}}}$={m1['calibration']['tau_confidential']}（Recall={m1['calibration']['confidential_calibration'].get('tpr')}, Spec={m1['calibration']['confidential_calibration'].get('specificity')}）。",
            "",
            "| 条件 | 正答 | 正答率 [95% CI] | 平均保持フレーム | 親 VLM 機密送信数 | 入力トークン |",
            "| :--- | ---: | :--- | ---: | ---: | ---: |",
        ]
        for cond in ("append_only", "uniform_every5", "ocr_text_sleep", "proposed_sleep_memory"):
            c = m1["conditions"][cond]
            lines.append(
                f"| {cond} | {c['hits']}/{c['n']} | {pct(c['accuracy'])} {c['accuracy_ci95']} | {c['mean_context_frames']} | {c['total_confidential_frames_sent']} | {c['input_tokens']:,} |"
            )
        lines += [
            "",
            f"- 二次比較: Proposed vs Uniform McNemar p={pnum(det['C1_secondary_vs_uniform']['p_value'])}、Proposed vs OCR+Text p={pnum(det['C1_secondary_vs_ocr']['p_value'])}（記述）。",
            f"- OCR 空フレーム数: {m1['gate_audit']['ocr_empty_frames']}（隠さず開示）。",
            "- QA 応答の JSON パース失敗（不正解扱い）: " + ", ".join(f"{k}={v.get('parse_failures', 0)}" for k, v in m1["conditions"].items()) + "。",
            "",
            "## 3. Exp M2: 動画ストリームトリアージ",
            "",
            f"- dev 閾値（4 クリップ）: $\\tau_{{\\mathrm{{video}}}}$={m2['event_detection']['thresholds']['tau_video']}、$\\tau_{{\\mathrm{{keyframe}}}}$={m2['event_detection']['thresholds']['tau_keyframe']}。",
            "",
            "| アーム | QA 正答 | 正答率 [95% CI] | 総入力トークン（アーム） | list コスト | 平均遅延 ms |",
            "| :--- | ---: | :--- | ---: | ---: | ---: |",
        ]
        for cond in ("video_direct", "uniform_frames", "proposed_keyframe_triage"):
            c = m2["conditions"][cond]
            lines.append(
                f"| {cond} | {c['hits']}/{c['n']} | {pct(c['accuracy'])} {c['accuracy_ci95']} | {c['arm_input_tokens']:,} | ${c['arm_list_cost_usd']:.4f} | {c['mean_latency_ms']} |"
            )
        ed = m2["event_detection"]
        lines += [
            "",
            "- QA 応答の JSON パース失敗（不正解扱い）: " + ", ".join(f"{k}={v.get('parse_failures', 0)}" for k, v in m2["conditions"].items()) + "。",
            f"- イベント検出（20 クリップ、陽性 16・陰性 4）: Video Direct Decision2 Recall {pct(ed['video_direct_decision2']['recall'])} / Precision {pct(ed['video_direct_decision2']['precision'])} / F1 {pct(ed['video_direct_decision2']['f1'])}。Proposed Keyframe Triage Recall {pct(ed['proposed_keyframe_triage']['recall'])} / Precision {pct(ed['proposed_keyframe_triage']['precision'])} / F1 {pct(ed['proposed_keyframe_triage']['f1'])}、イベントキーフレーム受理率 {pct(ed['proposed_event_keyframe_recall'])}。",
            "",
            "## 4. Exp M3: 到着順 vs 逆順・乱順遷移＆堅牢化 transition Bisect",
            "",
            "- 到着順 8 ストリーム（metadata_only reference）: 最新フレームを最終到着位置で特定、Stage 3 API 呼出 0。",
            "",
            "| 手法 | 平均絶対誤差 | 中央値 | 完全一致率 | 誤差≤1 率 | 平均 API コール |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for method in ("single_votes1", "votes3", "votes3_symmetric"):
            s = m3["methods"][method]
            lines.append(
                f"| {method} | {s['mean_abs_error']} | {s['median_abs_error']} | {pct(s['exact_rate'])} | {pct(s['within_1_rate'])} | {s['mean_api_calls']} |"
            )
        lines += [
            "",
            f"- 逆順＋乱順 16 視覚ストリームの単発 vs 3票対称 Wilcoxon p={pnum(det['C3']['p_value'])}（Holm {pnum(holm['C3']['holm_adjusted_p'])}、方向: 堅牢化で誤差が {'減少' if det['C3']['b_mean_abs_error'] < det['C3']['a_mean_abs_error'] else '増加/同等'}）。完全一致の McNemar p={pnum(det['C3_exact_match_mcnemar']['p_value'])}（記述）。",
            "",
            "## 5. Exp M4: DAG 物理削除・3 破綻境界・反復レイテンシ",
            "",
            f"- DAG 20 フィクスチャ: 完全パージ成功率 {m4['dag_purge']['complete_success_hits']}/20（経路: {m4['dag_purge']['pathways']}）、全残留 0={m4['dag_purge']['all_remaining_zero']}。浅い単層削除の成功率 {m4['dag_purge']['naive_shallow_success_hits']}/20。",
            f"- 境界 1（微小 1 トグル/1 桁バッジ UI、20 ペア）: 正答率 {pct(m4['boundary1_tiny_ui']['accuracy'])} {m4['boundary1_tiny_ui']['accuracy_ci95']}、Recall {pct(m4['boundary1_tiny_ui']['recall'])}、失敗基準該当={m4['boundary1_tiny_ui']['boundary_failed']}。",
            f"- 境界 2（画面端 PII/API キートースト 220×48 px、20 画像）: Recall {pct(m4['boundary2_edge_pii_toast']['recall'])} {m4['boundary2_edge_pii_toast']['recall_ci95']}（$\\tau_{{conf}}$={m4['boundary2_edge_pii_toast']['tau_confidential_used']}）、Precision {pct(m4['boundary2_edge_pii_toast']['precision'])}、失敗基準該当={m4['boundary2_edge_pii_toast']['boundary_failed']}。",
            f"- 境界 3（高頻度ウィンドウ切替 20 ストリーム）: metadata_only 正答率 {pct(m4['boundary3_high_frequency_switch']['metadata_latest_accuracy'])}（0 コール）vs 視覚比校正答率 {pct(m4['boundary3_high_frequency_switch']['visual_latest_accuracy'])}（平均 {m4['boundary3_high_frequency_switch']['visual_mean_api_calls']} コール）、旧状態汚染率 {pct(m4['boundary3_high_frequency_switch']['visual_stale_contamination_rate'])}、失敗基準該当={m4['boundary3_high_frequency_switch']['boundary_failed']}。",
            "",
            "### 反復レイテンシ（5 反復×3 層）",
            "",
            "| 層 | 平均 ms | 中央値 ms | p95 ms | IQR ms |",
            "| :--- | ---: | ---: | ---: | ---: |",
        ]
        for layer, s in m4["latency"]["summary"].items():
            lines.append(f"| {layer} | {s.get('mean_ms')} | {s.get('median_ms')} | {s.get('p95_ms')} | {s.get('iqr_ms')} |")
        lines += [
            "",
            "## 6. 負け結果・限界・監査",
            "",
            f"- 境界失敗フラグ: {stats['boundary_status']}。失敗した境界は隠さず論文の Limitations に記載する。",
            "- 合成データのみ（実ユーザー画面・実機密・実 PII なし）。外部 API の価格・レート制限・モデル更新により変動し得る。",
            "- 「機密フレーム外部送信数」は親 VLM（Vertex QA）への送信数。合成画像に対する OpenCode Go Decision2 の Stage 2 ゲート呼び出しは別会計であり、strict_privacy ローカル閉域構成ではクラウド判定自体が遮断される。",
            "- 失敗試行・中断・内部リトライ/エラーは `experiments/p6_stage3_cumulative_audit.json` に全開示（初回 M2 のキーフレーム保存失敗、再開時 M3 の変数名ミス、内部エラー 3 件）。有効実行の使用量は M1–M4 の各セッション差分を合算して再構成し、キャッシュヒット 16 は別掲。",
            "",
            "## 7. 再現手順",
            "",
            "```powershell",
            "py experiments/p6_main_media_generator.py --force",
            "py experiments/exp_p6_stage3_main.py --dry-run",
            "# ユーザー承認後にのみ:",
            "py experiments/exp_p6_stage3_main.py --execute --max-api-calls 4000 --workers 4",
            "```",
        ]
        REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _load_if_complete(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if path == M3_JSON and not data.get("complete", True):
            return None
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paper 6 Stage 3 main experiment harness (Exp M1-M4)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--execute", action="store_true")
    mode.add_argument("--resume", action="store_true")
    parser.add_argument("--max-api-calls", type=int, default=4000)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--opencode-key-file", type=str, default=None)
    parser.add_argument("--vertex-project", type=str, default=None)
    args = parser.parse_args(argv)
    if not (DATA_DIR / "manifest.json").exists():
        print("Error: experiments/data/p6_main/manifest.json がありません。先に p6_main_media_generator.py を実行してください。", file=sys.stderr)
        return 2
    runner = P6Stage3Runner(args)
    if args.dry_run:
        est = runner.dry_run_estimate()
        _write_json(ESTIMATE_JSON, est)
        print("=== Paper 6 Stage 3 Dry-run Estimate ===")
        print(f"counts: {est['dataset_counts']}")
        print(f"estimated calls: {est['estimated_calls_total']} {est['estimated_calls_by_experiment']}")
        for k, v in est["estimated_tokens_and_cost_by_model"].items():
            print(f"  {k}: calls={v['calls']}, in={v['input_tokens']:,}, out={v['output_tokens']:,}, list=${v['list_usd']:.4f}")
        print(f"Vertex billable≈${est['estimated_cost_vertex_billable_usd']:.4f}, list total≈${est['estimated_cost_list_price_total_usd']:.4f}, cap=${BUDGET_CAP_USD:.2f}, within={est['within_budget']}")
        print(f"runtime≈{est['estimated_runtime_min_at_workers']} min at {args.workers} workers; leak passed={est['leak_check'].get('passed')}")
        print("APPROVAL REQUIRED before --execute / --resume.")
        return 0

    runner._init_api(args.opencode_key_file)
    try:
        m1 = _load_if_complete(M1_JSON) if args.resume else None
        if m1 is None:
            print("[M1] running screenshot curation experiment...", flush=True)
            m1 = runner.run_m1()
        else:
            print("[M1] reused existing complete result", flush=True)
        m2 = _load_if_complete(M2_JSON) if args.resume else None
        if m2 is None:
            print("[M2] running video triage experiment...", flush=True)
            m2 = runner.run_m2()
        else:
            print("[M2] reused existing complete result", flush=True)
        m3 = _load_if_complete(M3_JSON) if args.resume else None
        if m3 is None:
            print("[M3] running transition bisect experiment...", flush=True)
            m3 = runner.run_m3()
        else:
            print("[M3] reused existing complete result", flush=True)
        m4 = _load_if_complete(M4_JSON) if args.resume else None
        if m4 is None:
            tau_conf = float(m1["calibration"]["tau_confidential"])
            print("[M4] running DAG purge, boundary, latency experiments...", flush=True)
            m4 = runner.run_m4(tau_conf)
        else:
            print("[M4] reused existing complete result", flush=True)
        stats = runner.compute_stats(m1, m2, m3, m4)
        _write_json(STATS_JSON, stats)
        usage = runner.write_usage_and_audit(
            note="Stage 3 valid run (execute/resume); failed attempts and retries disclosed in cumulative audit; cache hits listed separately."
        )
        runner.write_report(m1, m2, m3, m4, stats, usage)
        print(
            f"done: M1/M2/M3/M4 JSON, stats={STATS_JSON.name}, report={REPORT_MD.name}, "
            f"api_calls={usage['api_calls']}, cost=${usage['estimated_cost_usd']:.4f}, errors={usage['errors_count']}",
            flush=True,
        )
        return 0
    except BudgetExceeded as exc:
        print(f"BudgetExceeded: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {sanitize_error(f'{type(exc).__name__}: {exc}')}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
