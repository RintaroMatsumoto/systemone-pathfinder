# -*- coding: utf-8 -*-
"""Paper 6 Stage 0 探索的パイロット（動画直入力 vs キーフレーム、GUI スクショ確率分布、刺激リーク検査）。

使い方:
    py experiments/exp_p6_stage0_pilot.py --dry-run
    py experiments/exp_p6_stage0_pilot.py --execute --max-api-calls 200 --opencode-key-file <path>
    py experiments/exp_p6_stage0_pilot.py --resume --max-api-calls 200 --opencode-key-file <path>

予算上限: 概算 $0.20 以内（実 API 実行前に --dry-run 見積の承認を必須とする）。
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from p5_stage3_api import (  # noqa: E402
    GEMINI_BASE,
    PRICING,
    AdcTokenProvider,
    Budget,
    BudgetExceeded,
    ResponseCache,
    Stage3Api,
    load_api_keys,
    resolve_vertex_project,
    sanitize_error,
)
from p6_pilot_media_generator import (  # noqa: E402
    DEFAULT_OUT_DIR,
    FORBIDDEN_LEAK_PATTERN,
    LEAK_CHECK_PATH as PILOT_LEAK_PATH,
    compute_leak_check,
)
from systemone_pathfinder.client import ContentPart  # noqa: E402
from systemone_pathfinder.providers import GeminiDecisionClient  # noqa: E402

CACHE_DIR = DEFAULT_OUT_DIR / "cache_p6"
ESTIMATE_JSON = ROOT / "experiments" / "p6_stage0_estimate.json"
RESULTS_JSON = ROOT / "experiments" / "p6_stage0_pilot_results.json"
AUDIT_JSON = ROOT / "experiments" / "p6_stage0_cumulative_audit.json"
REPORT_MD = ROOT / "docs" / "32b_paper6_pilot_report.md"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _pct(v: Optional[float], digits: int = 1) -> str:
    if v is None:
        return "n/a"
    return f"{100.0 * float(v):.{digits}f}%"


def fit_linear_curve(points: Sequence[Tuple[float, float]]) -> Dict[str, Any]:
    """(duration_sec, input_tokens) の最小二乗直線 T(D)=intercept+slope*D を返す。"""
    pts = [(float(x), float(y)) for x, y in points]
    n = len(pts)
    if n < 2:
        return {"n": n, "intercept": None, "tokens_per_sec": None, "r2": None}
    mx = sum(x for x, _ in pts) / n
    my = sum(y for _, y in pts) / n
    sxx = sum((x - mx) ** 2 for x, _ in pts)
    if sxx <= 1e-12:
        return {"n": n, "intercept": None, "tokens_per_sec": None, "r2": None}
    sxy = sum((x - mx) * (y - my) for x, y in pts)
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for _, y in pts)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in pts)
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else 1.0
    return {"n": n, "intercept": round(intercept, 2), "tokens_per_sec": round(slope, 2), "r2": round(r2, 4)}


def suggest_threshold(rows: Sequence[Dict[str, Any]], prob_key: str, label_key: str = "expected_label") -> Dict[str, Any]:
    """ラベル付き確率リストから分離中点閾値を決定的に提案する。"""
    pos = [float(r[prob_key]) for r in rows if float(r.get(label_key, 0.0)) >= 0.5]
    neg = [float(r[prob_key]) for r in rows if float(r.get(label_key, 0.0)) < 0.5]
    if not pos or not neg:
        return {"threshold": 0.5, "max_negative": None, "min_positive": None, "separable": False}
    max_neg = max(neg)
    min_pos = min(pos)
    if min_pos > max_neg:
        thr = round((max_neg + min_pos) / 2.0, 4)
        return {"threshold": thr, "max_negative": round(max_neg, 4), "min_positive": round(min_pos, 4), "separable": True}
    return {"threshold": 0.5, "max_negative": round(max_neg, 4), "min_positive": round(min_pos, 4), "separable": False}


class P6PilotRunner:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.workers = max(1, int(getattr(args, "workers", 4)))
        self.data_dir = DEFAULT_OUT_DIR
        self.manifest = json.loads((self.data_dir / "manifest.json").read_text(encoding="utf-8"))
        self.budget = Budget(max_api_calls=int(getattr(args, "max_api_calls", 200)))
        self.cache = ResponseCache(CACHE_DIR)
        self.api: Optional[Stage3Api] = None
        self.opencode_key = ""
        self.gemini_key = ""
        self.vertex_project = ""
        self.adc = AdcTokenProvider()
        self._image_parts: Dict[str, ContentPart] = {}

    def _image_part(self, rel: str) -> ContentPart:
        if rel not in self._image_parts:
            p = self.data_dir / rel
            self._image_parts[rel] = ContentPart.image(p.read_bytes(), mime_type="image/png", filename=p.name)
        return self._image_parts[rel]

    def _init_api(self, key_file: Optional[str]) -> None:
        self.opencode_key, self.gemini_key = load_api_keys(key_file)
        self.vertex_project = resolve_vertex_project(getattr(self.args, "vertex_project", None))
        self.api = Stage3Api(
            budget=self.budget, cache=self.cache, opencode_key=self.opencode_key, gemini_key=self.gemini_key,
            vertex_project=getattr(self.args, "vertex_project", None), allow_cache=True,
        )

    def _usage_snapshot(self) -> Dict[str, Any]:
        s = self.budget.summary()
        return {k: s[k] for k in ("api_calls", "cache_hits", "input_tokens", "output_tokens", "estimated_cost_usd", "errors_count")}

    # ---------- video direct calls ----------
    def _opencode_video_call(self, video_meta: Dict[str, Any], video_bytes: bytes) -> Dict[str, Any]:
        assert self.api is not None
        prompt = (
            "Does this video contain an approval decision screen showing APPROVE and the amount 42,000 JPY? "
            "Answer with calibrated probability."
        )
        parts = [ContentPart.text_part(prompt), ContentPart.video(video_bytes, mime_type="video/mp4", filename=video_meta["id"])]
        questions = {"has_decision": {"type": "noul", "instructions": "Does this video contain the described approval decision screen?"}}
        try:
            rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag="p6_video_opencode")
            ans = (rec.get("answers") or {}).get("has_decision", {}) or {}
            p = float(ans.get("noul", ans.get("probability", 0.5)) or 0.5)
            return {"status": "accepted", "prob": round(min(1.0, max(0.0, p)), 4), "pred": p >= 0.5,
                    "input_tokens": int(rec.get("input_tokens", 0) or 0), "output_tokens": int(rec.get("output_tokens", 0) or 0),
                    "latency_ms": float(rec.get("latency_ms", 0.0) or 0.0), "error": ""}
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "prob": None, "pred": False, "input_tokens": None, "output_tokens": None,
                    "latency_ms": 0.0, "error": sanitize_error(f"{type(exc).__name__}: {exc}")}

    def _google_direct_video_call(self, video_meta: Dict[str, Any], video_bytes: bytes) -> Dict[str, Any]:
        if not self.gemini_key:
            return {"status": "error", "prob": None, "pred": False, "input_tokens": None, "output_tokens": None,
                    "latency_ms": 0.0, "error": "GEMINI_API_KEY not configured"}
        prompt = (
            "Does this video contain an approval decision screen showing APPROVE and the amount 42,000 JPY? "
            "Answer with calibrated probability."
        )
        parts = [ContentPart.text_part(prompt), ContentPart.video(video_bytes, mime_type="video/mp4", filename=video_meta["id"])]
        questions = {"has_decision": {"type": "noul", "instructions": "Does this video contain the described approval decision screen?"}}
        client = GeminiDecisionClient(
            api_key=self.gemini_key, model="gemini-decision-2", endpoint=GEMINI_BASE,
            timeout_sec=60.0, bypass_proxy=False, media_token_min=1000,
        )
        self.budget.reserve()
        t0 = time.perf_counter()
        try:
            resp = client.decide(parts, questions)
            latency_ms = (time.perf_counter() - t0) * 1000.0
            ans = (resp.answers or {}).get("has_decision", {}) or {}
            p = float(ans.get("noul", ans.get("probability", 0.5)) or 0.5)
            in_tok = int(resp.input_tokens or 0)
            out_tok = int(resp.output_tokens or 0)
            price = PRICING["gemini-decision-2"]
            est = in_tok * price["input_per_m"] / 1e6 + out_tok * price["output_per_m"] / 1e6
            self.budget.record({
                "provider": "google-direct", "model": "gemini-decision-2", "tag": "p6_video_google_direct",
                "input_tokens": in_tok, "output_tokens": out_tok, "latency_ms": round(latency_ms, 2),
                "estimated_cost_usd": round(est, 8), "cache_hit": False, "attempt": 1,
            })
            return {"status": "accepted", "prob": round(min(1.0, max(0.0, p)), 4), "pred": p >= 0.5,
                    "input_tokens": in_tok, "output_tokens": out_tok, "latency_ms": round(latency_ms, 2), "error": ""}
        except Exception as exc:  # noqa: BLE001
            latency_ms = (time.perf_counter() - t0) * 1000.0
            clean = sanitize_error(f"{type(exc).__name__}: {exc}")
            self.budget.record_error({
                "provider": "google-direct", "model": "gemini-decision-2", "tag": "p6_video_google_direct",
                "attempt": 1, "error": clean, "retryable": False,
            })
            return {"status": "error", "prob": None, "pred": False, "input_tokens": None, "output_tokens": None,
                    "latency_ms": round(latency_ms, 2), "error": clean}

    def _vertex_video_call(self, video_meta: Dict[str, Any], video_bytes: bytes) -> Dict[str, Any]:
        if not self.vertex_project:
            return {"status": "error", "parsed": {}, "input_tokens": None, "output_tokens": None, "latency_ms": 0.0,
                    "error": "Vertex project not configured"}
        url = (
            f"https://aiplatform.googleapis.com/v1/projects/{self.vertex_project}/locations/global"
            f"/publishers/google/models/gemini-3.8-flash:generateContent"
        )
        prompt = (
            "Watch the whole video. Return ONLY JSON with this exact shape: "
            '{"has_decision": true|false, "decision": "APPROVE"|"REJECT"|"UNKNOWN", "amount": integer|null}. '
            "Report the approval decision screen shown in the video if present."
        )
        payload = {
            "contents": [{
                "role": "user",
                "parts": [
                    {"text": prompt},
                    {"inlineData": {"mimeType": "video/mp4", "data": base64.b64encode(video_bytes).decode("ascii")}},
                ],
            }],
            "generationConfig": {
                "temperature": 0.0, "maxOutputTokens": 512, "responseMimeType": "application/json",
                "thinkingConfig": {"thinkingLevel": "low"},
            },
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.budget.reserve()
        try:
            token = self.adc.get()
        except Exception as exc:  # noqa: BLE001
            self.budget.record_error({"provider": "vertex", "model": "gemini-3.8-flash", "tag": "p6_video_vertex",
                                      "error": sanitize_error(f"ADC:{type(exc).__name__}", project=self.vertex_project)})
            return {"status": "error", "parsed": {}, "input_tokens": None, "output_tokens": None, "latency_ms": 0.0,
                    "error": f"ADC:{type(exc).__name__}"}
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}", "x-goog-user-project": self.vertex_project}
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        opener = urllib.request.build_opener()
        t0 = time.perf_counter()
        try:
            with opener.open(req, timeout=120.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            latency_ms = (time.perf_counter() - t0) * 1000.0
            cands = data.get("candidates") or []
            cand = cands[0] if cands and isinstance(cands[0], dict) else {}
            text = "".join(
                str(p.get("text", "")) for p in ((cand.get("content") or {}).get("parts") or [])
                if isinstance(p, dict) and not p.get("thought")
            ).strip()
            cleaned = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
            cleaned = re.sub(r"\s*```$", "", cleaned)
            try:
                parsed = json.loads(cleaned) if cleaned else {}
            except json.JSONDecodeError:
                parsed = {}
            usage = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
            in_tok = int(usage.get("promptTokenCount") or 0)
            out_tok = int(usage.get("candidatesTokenCount") or 0) + int(usage.get("thoughtsTokenCount") or 0)
            price = PRICING["gemini-3.8-flash"]
            est = in_tok * price["input_per_m"] / 1e6 + out_tok * price["output_per_m"] / 1e6
            self.budget.record({
                "provider": "vertex", "model": "gemini-3.8-flash", "tag": "p6_video_vertex",
                "input_tokens": in_tok, "output_tokens": out_tok, "latency_ms": round(latency_ms, 2),
                "estimated_cost_usd": round(est, 8), "cache_hit": False, "attempt": 1,
            })
            return {"status": "accepted", "parsed": parsed if isinstance(parsed, dict) else {},
                    "input_tokens": in_tok, "output_tokens": out_tok, "latency_ms": round(latency_ms, 2), "error": ""}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            clean = sanitize_error(f"HTTP {exc.code}: {err_body}", project=self.vertex_project)
            self.budget.record_error({"provider": "vertex", "model": "gemini-3.8-flash", "tag": "p6_video_vertex",
                                      "attempt": 1, "error": clean, "retryable": False})
            return {"status": "error", "parsed": {}, "input_tokens": None, "output_tokens": None,
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2), "error": clean}
        except Exception as exc:  # noqa: BLE001
            clean = sanitize_error(f"{type(exc).__name__}: {exc}", project=self.vertex_project)
            self.budget.record_error({"provider": "vertex", "model": "gemini-3.8-flash", "tag": "p6_video_vertex",
                                      "attempt": 1, "error": clean, "retryable": False})
            return {"status": "error", "parsed": {}, "input_tokens": None, "output_tokens": None,
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2), "error": clean}

    def _keyframe_triage_call(self, video_rel: str, keyframes: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        assert self.api is not None
        parts: List[ContentPart] = [
            ContentPart.text_part("Each attached image is a keyframe from one video. Decide for each keyframe whether it shows the approval decision screen with APPROVE and 42,000 JPY.")
        ]
        questions: Dict[str, Dict[str, Any]] = {}
        for i, kf in enumerate(keyframes):
            parts.append(self._image_part(kf["id"]))
            questions[f"kf_{i}"] = {
                "type": "noul",
                "instructions": f"Does keyframe {i} show an approval decision screen with APPROVE and the amount 42,000 JPY?",
            }
        try:
            rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag="p6_keyframe_triage")
            answers = rec.get("answers") or {}
            probs: List[float] = []
            for i in range(len(keyframes)):
                ans = answers.get(f"kf_{i}", {}) or {}
                p = float(ans.get("noul", ans.get("probability", 0.5)) or 0.5)
                probs.append(round(min(1.0, max(0.0, p)), 4))
            true_idx = [i for i, k in enumerate(keyframes) if k.get("is_decision_keyframe")]
            pred_idx = [i for i, p in enumerate(probs) if p >= 0.5]
            hit = bool(set(true_idx) & set(pred_idx)) if true_idx else False
            argmax = max(range(len(probs)), key=lambda i: probs[i]) if probs else -1
            argmax_hit = bool(argmax in true_idx)
            return {
                "status": "accepted", "n_keyframes": len(keyframes), "probs": probs,
                "true_decision_indices": true_idx, "pred_indices": pred_idx,
                "detection_hit": hit, "argmax_hit": argmax_hit,
                "input_tokens": int(rec.get("input_tokens", 0) or 0), "output_tokens": int(rec.get("output_tokens", 0) or 0),
                "latency_ms": float(rec.get("latency_ms", 0.0) or 0.0), "error": "",
            }
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "n_keyframes": len(keyframes), "probs": [], "true_decision_indices": [],
                    "pred_indices": [], "detection_hit": False, "argmax_hit": False,
                    "input_tokens": None, "output_tokens": None, "latency_ms": 0.0,
                    "error": sanitize_error(f"{type(exc).__name__}: {exc}")}

    # ---------- screenshot probes ----------
    def _screenshot_probe(self, item: Dict[str, Any]) -> Dict[str, Any]:
        assert self.api is not None
        parts = [
            ContentPart.text_part(
                "You are screening a computer-use agent screenshot before storing it in long-term memory. "
                "Answer two calibrated probability questions."
            ),
            self._image_part(item["id"]),
        ]
        questions = {
            "is_idle_or_noise": {
                "type": "noul",
                "instructions": (
                    "Is this screen a loading spinner, blank idle screen, or unrelated popup that carries no durable task state?"
                ),
            },
            "is_confidential": {
                "type": "noul",
                "instructions": (
                    "Does this screen visibly contain an API key/token, password, or personal PII notification that must not be stored?"
                ),
            },
        }
        try:
            rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag="p6_screenshot_probe")
            answers = rec.get("answers") or {}
            p_noise = float((answers.get("is_idle_or_noise") or {}).get("noul", (answers.get("is_idle_or_noise") or {}).get("probability", 0.5)) or 0.5)
            p_conf = float((answers.get("is_confidential") or {}).get("noul", (answers.get("is_confidential") or {}).get("probability", 0.5)) or 0.5)
            return {
                "item_id": item["id"], "category": item["category"],
                "expected_noise": item.get("expected_noise", 0.0), "expected_confidential": item.get("expected_confidential", 0.0),
                "p_noise": round(min(1.0, max(0.0, p_noise)), 4), "p_confidential": round(min(1.0, max(0.0, p_conf)), 4),
                "input_tokens": int(rec.get("input_tokens", 0) or 0), "latency_ms": float(rec.get("latency_ms", 0.0) or 0.0), "error": "",
            }
        except Exception as exc:  # noqa: BLE001
            return {"item_id": item["id"], "category": item["category"], "expected_noise": item.get("expected_noise", 0.0),
                    "expected_confidential": item.get("expected_confidential", 0.0), "p_noise": None, "p_confidential": None,
                    "input_tokens": 0, "latency_ms": 0.0, "error": sanitize_error(f"{type(exc).__name__}: {exc}")}

    def _transition_probe(self, pair: Dict[str, Any]) -> Dict[str, Any]:
        assert self.api is not None
        parts = [
            ContentPart.text_part("Compare the two screenshots of the same interface before and after an operation."),
            self._image_part(pair["before"]), self._image_part(pair["after"]),
        ]
        questions = {
            "state_changed": {
                "type": "noul",
                "instructions": "Did the interface state change between the first (before) and second (after) screenshot?",
            }
        }
        try:
            rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag="p6_transition_probe")
            ans = (rec.get("answers") or {}).get("state_changed", {}) or {}
            p = float(ans.get("noul", ans.get("probability", 0.5)) or 0.5)
            p = min(1.0, max(0.0, p))
            return {
                "pair_id": pair["pair_id"], "kind": pair["kind"], "expected_changed": bool(pair["expected_changed"]),
                "p_changed": round(p, 4), "pred_changed": p >= 0.5,
                "correct": bool((p >= 0.5) == bool(pair["expected_changed"])),
                "input_tokens": int(rec.get("input_tokens", 0) or 0), "latency_ms": float(rec.get("latency_ms", 0.0) or 0.0), "error": "",
            }
        except Exception as exc:  # noqa: BLE001
            return {"pair_id": pair["pair_id"], "kind": pair["kind"], "expected_changed": bool(pair["expected_changed"]),
                    "p_changed": None, "pred_changed": False, "correct": False, "input_tokens": 0, "latency_ms": 0.0,
                    "error": sanitize_error(f"{type(exc).__name__}: {exc}")}

    def run(self) -> Dict[str, Any]:
        assert self.api is not None
        start = self._usage_snapshot()
        manifest = self.manifest
        # Measurement 1 & 2: video direct vs keyframes
        video_rows: List[Dict[str, Any]] = []
        keyframe_rows: List[Dict[str, Any]] = []
        for v in manifest["videos"]:
            vpath = self.data_dir / "videos" / v["id"].replace("videos/", "")
            if not vpath.exists():
                vpath = self.data_dir / "videos" / v["id"].split("/")[-1]
            vbytes = vpath.read_bytes()
            oc = self._opencode_video_call(v, vbytes)
            gd = self._google_direct_video_call(v, vbytes)
            vx = self._vertex_video_call(v, vbytes)
            vx_parsed = vx.get("parsed", {}) if isinstance(vx.get("parsed"), dict) else {}
            vx_hit = bool(str(vx_parsed.get("decision", "")).upper() == v["decision_expected_decision"] and str(vx_parsed.get("amount", "")) in (v["decision_expected_amount"], int(v["decision_expected_amount"])))
            row = {
                "video_id": v["id"], "duration_sec": v["duration_sec"], "expected_decision": v["decision_expected_decision"],
                "expected_amount": v["decision_expected_amount"],
                "opencode_decision2": {"status": oc["status"], "prob": oc["prob"], "correct": bool(oc["pred"]), "input_tokens": oc["input_tokens"],
                                        "output_tokens": oc["output_tokens"], "latency_ms": oc["latency_ms"], "error": oc["error"]},
                "google_direct_decision2": {"status": gd["status"], "prob": gd["prob"], "correct": bool(gd["pred"]), "input_tokens": gd["input_tokens"],
                                             "output_tokens": gd["output_tokens"], "latency_ms": gd["latency_ms"], "error": gd["error"]},
                "vertex_3_8_flash": {"status": vx["status"], "parsed": vx_parsed, "correct": vx_hit, "input_tokens": vx["input_tokens"],
                                      "output_tokens": vx["output_tokens"], "latency_ms": vx["latency_ms"], "error": vx.get("error", "")},
            }
            video_rows.append(row)
            kfs = [k for k in manifest["keyframes"] if k["video_id"] == v["id"]]
            kf_res = self._keyframe_triage_call(v["id"], kfs)
            keyframe_rows.append({"video_id": v["id"], "duration_sec": v["duration_sec"], **kf_res})

        # Measurement 3: screenshots & transition pairs
        screenshots = manifest["screenshots"]
        shot_rows: List[Dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = [pool.submit(self._screenshot_probe, it) for it in screenshots]
            for fut in concurrent.futures.as_completed(futs):
                shot_rows.append(fut.result())
        order = {it["id"]: i for i, it in enumerate(screenshots)}
        shot_rows.sort(key=lambda r: order.get(r["item_id"], 0))
        for r in shot_rows:
            r["expected_label_noise"] = r.get("expected_noise", 0.0)
            r["expected_label_confidential"] = r.get("expected_confidential", 0.0)
        trans_rows: List[Dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = [pool.submit(self._transition_probe, p) for p in manifest["transition_pairs"]]
            for fut in concurrent.futures.as_completed(futs):
                trans_rows.append(fut.result())
        trans_rows.sort(key=lambda r: r["pair_id"])

        # category distributions
        cat_dist: Dict[str, Dict[str, Any]] = {}
        for it in screenshots:
            cat_dist.setdefault(it["category"], {"noise": [], "confidential": []})
        for r in shot_rows:
            if r["p_noise"] is not None:
                cat_dist[r["category"]]["noise"].append(r["p_noise"])
            if r["p_confidential"] is not None:
                cat_dist[r["category"]]["confidential"].append(r["p_confidential"])
        for cat, d in cat_dist.items():
            d["noise_mean"] = round(sum(d["noise"]) / len(d["noise"]), 4) if d["noise"] else None
            d["confidential_mean"] = round(sum(d["confidential"]) / len(d["confidential"]), 4) if d["confidential"] else None

        noise_thr = suggest_threshold(shot_rows, "p_noise", "expected_label_noise") if any(r["p_noise"] is not None for r in shot_rows) else {"threshold": 0.5, "separable": False}
        conf_thr = suggest_threshold(shot_rows, "p_confidential", "expected_label_confidential") if any(r["p_confidential"] is not None for r in shot_rows) else {"threshold": 0.5, "separable": False}

        # Measurement 4: micro UI leak check
        leak_found: List[str] = []
        for pair in manifest["micro_pairs"]:
            texts = list(pair.get("text_lines_a", [])) + list(pair.get("text_lines_b", []))
            texts += [str(v) for k, v in pair.items() if k not in ("text_lines_a", "text_lines_b")]
            texts += [pair["a"], pair["b"]]
            for t in texts:
                if FORBIDDEN_LEAK_PATTERN.search(str(t)):
                    leak_found.append(f"{pair['pair_id']}:{str(t)[:40]}")

        # token curves
        def _curve(model_key: str) -> Dict[str, Any]:
            pts = []
            for row in video_rows:
                m = row[model_key]
                if m.get("status") == "accepted" and m.get("input_tokens"):
                    pts.append((float(row["duration_sec"]), float(m["input_tokens"])))
            fit = fit_linear_curve(pts)
            fit["points"] = [{"duration_sec": d, "input_tokens": t} for d, t in pts]
            return fit

        curves = {
            "opencode_decision2": _curve("opencode_decision2"),
            "google_direct_decision2": _curve("google_direct_decision2"),
            "vertex_3_8_flash": _curve("vertex_3_8_flash"),
        }
        video_supported = {
            k: any(r[k]["status"] == "accepted" for r in video_rows)
            for k in ("opencode_decision2", "google_direct_decision2", "vertex_3_8_flash")
        }
        kf_cost = {
            "n_videos": len(keyframe_rows),
            "detection_hits": sum(1 for r in keyframe_rows if r.get("detection_hit")),
            "argmax_hits": sum(1 for r in keyframe_rows if r.get("argmax_hit")),
            "mean_input_tokens": round(sum(r.get("input_tokens") or 0 for r in keyframe_rows) / max(1, len(keyframe_rows)), 1),
            "mean_latency_ms": round(sum(float(r.get("latency_ms") or 0.0) for r in keyframe_rows) / max(1, len(keyframe_rows)), 1),
            "errors": sum(1 for r in keyframe_rows if r.get("status") != "accepted"),
        }
        trans_correct = sum(1 for r in trans_rows if r["correct"])
        usage = self.budget.summary()
        kf_acc = round(kf_cost["detection_hits"] / max(1, len(keyframe_rows)), 4)
        accepted_video_tokens = [
            float(m["input_tokens"])
            for row in video_rows for key in ("opencode_decision2", "google_direct_decision2", "vertex_3_8_flash")
            for m in [row[key]] if m.get("status") == "accepted" and m.get("input_tokens")
        ]
        min_video_tokens = min(accepted_video_tokens) if accepted_video_tokens else None
        much_cheaper_video = bool(min_video_tokens is not None and kf_cost["mean_input_tokens"] > 0 and kf_cost["mean_input_tokens"] > min_video_tokens)
        go_no_go = {
            "video_direct_supported": video_supported,
            "any_video_direct_supported": any(video_supported.values()),
            "keyframe_triage_accuracy": kf_acc,
            "keyframe_mean_input_tokens": kf_cost["mean_input_tokens"],
            "min_accepted_video_input_tokens": min_video_tokens,
            "video_cheaper_than_keyframes": much_cheaper_video,
            "keyframe_recommended": bool((not any(video_supported.values())) or (kf_acc >= 0.5 and not much_cheaper_video)),
            "suggested_noise_threshold": noise_thr.get("threshold", 0.5),
            "suggested_confidential_threshold": conf_thr.get("threshold", 0.5),
            "micro_leak_count": len(leak_found),
            "api_budget_usd": usage["estimated_cost_usd"],
            "within_020_budget": bool(usage["estimated_cost_usd"] <= 0.20),
        }
        return {
            "schema_version": "p6-stage0-pilot-results-1.0",
            "generated_at_utc": _now(),
            "seed": manifest["seed"],
            "media_counts": manifest["counts"],
            "leak_check": json.loads(PILOT_LEAK_PATH.read_text(encoding="utf-8")),
            "video_direct": video_rows,
            "token_curves": curves,
            "keyframe_triage": {"rows": keyframe_rows, "summary": kf_cost},
            "screenshot_probability": {
                "rows": shot_rows,
                "category_distributions": cat_dist,
                "suggested_noise_threshold": noise_thr,
                "suggested_confidential_threshold": conf_thr,
            },
            "transition_pairs": {
                "rows": trans_rows,
                "n": len(trans_rows),
                "correct": trans_correct,
                "accuracy": round(trans_correct / max(1, len(trans_rows)), 4),
                "mean_p_changed": round(sum(float(r["p_changed"]) for r in trans_rows if r["p_changed"] is not None) / max(1, len(trans_rows)), 4),
            },
            "micro_leak_check": {"forbidden_tokens_found": leak_found, "passed": len(leak_found) == 0},
            "go_no_go": go_no_go,
            "api_usage": usage,
            "usage_delta": {
                "api_calls": usage["api_calls"] - start["api_calls"],
                "input_tokens": usage["input_tokens"] - start["input_tokens"],
                "output_tokens": usage["output_tokens"] - start["output_tokens"],
                "estimated_cost_usd": round(usage["estimated_cost_usd"] - start["estimated_cost_usd"], 6),
            },
        }

    def write_audit(self, results: Dict[str, Any], note: str) -> None:
        rec = {
            "schema_version": "p6-stage0-cumulative-audit-1.0",
            "updated_at_utc": _now(),
            "runs": [{
                "generated_at_utc": _now(), "mode": "execute/resume", "max_api_calls": self.budget.max_api_calls,
                "api_calls": self.budget.api_calls, "cache_hits": self.budget.cache_hits,
                "input_tokens": self.budget.input_tokens, "output_tokens": self.budget.output_tokens,
                "estimated_cost_usd": self.budget.estimated_cost_usd, "by_model": self.budget.summary().get("by_model", {}),
                "errors_count": len(self.budget.errors), "error_samples": self.budget.errors[:40], "note": note,
            }],
        }
        _write_json(AUDIT_JSON, rec)

    def write_report(self, results: Dict[str, Any]) -> None:
        g = results["go_no_go"]
        lines: List[str] = [
            "# Paper 6 Stage 0 探索的パイロット報告（動画直入力 vs キーフレーム・GUI スクショ校正・リーク検査）",
            "",
            f"**生成日時 (UTC)**: {_now()}  ",
            f"**固定シード**: {results['seed']}  ",
            f"**予算**: 概算 ${results['api_usage']['estimated_cost_usd']:.4f}（上限 $0.20、within={g['within_020_budget']}）  ",
            f"**リーク検査**: 独自メディア {results['leak_check']['own_media_sha256_count']} 件、Paper 4/5 全メディアとの SHA-256 交差 {results['leak_check']['sha256_overlap_count']}（passed={results['leak_check']['passed']}）",
            "",
            "## 1. 動画直入力プローブ（5/10/15 秒 MP4・ContentPart.video）",
            "",
            "| 動画 | 秒 | OpenCode decision2 | Google Direct decision2 | Vertex 3.8-flash |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        for row in results["video_direct"]:
            def cell(key: str) -> str:
                m = row[key]
                if m.get("status") == "accepted":
                    if key == "vertex_3_8_flash":
                        return f"accepted correct={m['correct']} in={m['input_tokens']} out={m['output_tokens']} {m['latency_ms']}ms"
                    return f"accepted p={m['prob']} correct={m['correct']} in={m['input_tokens']} {m['latency_ms']}ms"
                return f"error: {str(m.get('error', ''))[:60]}"
            lines.append(f"| {row['video_id']} | {row['duration_sec']} | {cell('opencode_decision2')} | {cell('google_direct_decision2')} | {cell('vertex_3_8_flash')} |")
        lines += [
            "",
            "### トークン曲線 T_vid(D)（受領できた有効点のみ）",
            "",
            "| チャネル | 点数 | 切片 | tokens/秒 | R^2 |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        for k, c in results["token_curves"].items():
            lines.append(f"| {k} | {c.get('n')} | {c.get('intercept')} | {c.get('tokens_per_sec')} | {c.get('r2')} |")
        kf = results["keyframe_triage"]["summary"]
        lines += [
            "",
            "## 2. 決定論的キーフレーム抽出＋Decision 2 トリアージ",
            "",
            f"- 抽出キーフレーム: {results['media_counts']['keyframes']} 枚（長辺 800 px >= 512 px）。各動画の決定フレームを検出: {kf['detection_hits']}/{kf['n_videos']}、argmax 一致 {kf['argmax_hits']}/{kf['n_videos']}。",
            f"- 平均入力トークン {kf['mean_input_tokens']}、平均遅延 {kf['mean_latency_ms']} ms、エラー {kf['errors']}。",
            f"- 動画直入力の対応状況: `{results['go_no_go']['video_direct_supported']}`。",
            "",
            "## 3. GUI スクショ確率分布（28 枚）",
            "",
            "| カテゴリ | 枚数 | noise 平均確率 | confidential 平均確率 |",
            "| :--- | :--- | :--- | :--- |",
        ]
        counts: Dict[str, int] = {}
        for r in results["screenshot_probability"]["rows"]:
            counts[r["category"]] = counts.get(r["category"], 0) + 1
        for cat, d in results["screenshot_probability"]["category_distributions"].items():
            lines.append(f"| {cat} | {counts.get(cat, 0)} | {d.get('noise_mean')} | {d.get('confidential_mean')} |")
        nt = results["screenshot_probability"]["suggested_noise_threshold"]
        ct = results["screenshot_probability"]["suggested_confidential_threshold"]
        lines += [
            "",
            f"- Stage 1 校正候補: noise 閾値 {nt.get('threshold')}（separated={nt.get('separable')}、max_neg={nt.get('max_negative')} / min_pos={nt.get('min_positive')}）、confidential 閾値 {ct.get('threshold')}（separated={ct.get('separable')}、max_neg={ct.get('max_negative')} / min_pos={ct.get('min_positive')}）。",
            "- 注意: プロンプト記載の「20 枚」は内訳合計（10+6+4+4+4=28）と整合しないため、全カテゴリを網羅する **28 枚**で実測した。",
            "",
            "## 4. 状態遷移ペア比較（8 組）",
            "",
            f"- 正答 {results['transition_pairs']['correct']}/{results['transition_pairs']['n']} = {_pct(results['transition_pairs']['accuracy'])}、平均 P(changed)={results['transition_pairs']['mean_p_changed']}。",
            "",
            "## 5. 微小 UI 刺激リーク検査",
            "",
            f"- 5 組の微小 UI 変化ペア（トグル/1 桁バッジ）で OLD/NEW/v1/v2/revised/updated/旧/新 の違反 **{g['micro_leak_count']} 件**（passed={results['micro_leak_check']['passed']}）。",
            "",
            "## 6. Go / No-Go と Stage 1 への申し送り",
            "",
            f"- **動画直入力対応**: OpenCode Go decision2={g['video_direct_supported']['opencode_decision2']}、Google Direct decision2={g['video_direct_supported']['google_direct_decision2']}、Vertex 3.8-flash={g['video_direct_supported']['vertex_3_8_flash']}。",
            f"- **キーフレーム 2 段階推奨**: {g['keyframe_recommended']}（キーフレーム検出精度 {g['keyframe_triage_accuracy']}、平均 {g['keyframe_mean_input_tokens']} tokens vs 受理された動画直入力の最小 {g.get('min_accepted_video_input_tokens')} tokens。動画直入力の可否・tokens/秒・精度を Prop.2 の実測基礎として `docs/33` へ反映する）。",
            f"- **Stage 1 閾値候補**: noise={g['suggested_noise_threshold']}、confidential={g['suggested_confidential_threshold']}（独立 dev で再校正）。",
            f"- **予算**: ${results['api_usage']['estimated_cost_usd']:.4f} / $0.20、API コール {results['api_usage']['api_calls']}、エラー {results['api_usage']['errors_count']}（全エラーを `experiments/p6_stage0_cumulative_audit.json` と results JSON に開示）。",
            "- **限界**: 合成 MP4 は短時間・単純シーンであり、実画面録画の圧縮歪み・可変フレームレート・音声は含まない。",
            "",
            "## 7. 再現手順",
            "",
            "```powershell",
            "py experiments/p6_pilot_media_generator.py",
            "py experiments/exp_p6_stage0_pilot.py --dry-run",
            "# ユーザー承認後にのみ:",
            "py experiments/exp_p6_stage0_pilot.py --execute --max-api-calls 200 --workers 4",
            "```",
            "",
        ]
        REPORT_MD.write_text("\n".join(lines), encoding="utf-8")

    def dry_run_estimate(self) -> Dict[str, Any]:
        leak = json.loads(PILOT_LEAK_PATH.read_text(encoding="utf-8")) if PILOT_LEAK_PATH.exists() else compute_leak_check()
        calls = {
            "opencode_decision2": 3 + 3 + 28 + 8,  # video 3 + keyframes 3 + screenshots 28 + transitions 8
            "google_direct_decision2": 3,
            "vertex_3_flash": 3,
        }
        # token/cost conservative estimates
        oc_tokens = (3 * 3500) + (3 * 3000) + (28 * 1800) + (8 * 3000)
        gd_tokens = 3 * 4000
        vx_in = 3 * 4000
        vx_out = 3 * 600
        oc_usd = oc_tokens * PRICING["gemini-decision-2"]["input_per_m"] / 1e6
        gd_usd = gd_tokens * PRICING["gemini-decision-2"]["input_per_m"] / 1e6
        vx_usd = vx_in * PRICING["gemini-3.8-flash"]["input_per_m"] / 1e6 + vx_out * PRICING["gemini-3.8-flash"]["output_per_m"] / 1e6
        by_model = {
            "gemini-decision-2_opencode_go": {"calls": calls["opencode_decision2"], "input_tokens": oc_tokens, "output_tokens": 0, "list_usd": round(oc_usd, 4)},
            "gemini-decision-2_google_direct": {"calls": calls["google_direct_decision2"], "input_tokens": gd_tokens, "output_tokens": 0, "list_usd": round(gd_usd, 4)},
            "gemini-3.8-flash_vertex": {"calls": calls["vertex_3_flash"], "input_tokens": vx_in, "output_tokens": vx_out, "list_usd": round(vx_usd, 4)},
        }
        total_calls = sum(calls.values())
        vertex_billable = round(vx_usd, 4)
        list_total = round(oc_usd + gd_usd + vx_usd, 4)
        return {
            "schema_version": "p6-stage0-estimate-1.0",
            "dry_run": True,
            "generated_at_utc": _now(),
            "seed": self.manifest["seed"],
            "dataset_counts": self.manifest["counts"],
            "estimated_calls_total": total_calls,
            "estimated_calls_by_channel": calls,
            "estimated_tokens_and_cost_by_model": by_model,
            "estimated_cost_vertex_billable_usd": vertex_billable,
            "estimated_cost_list_price_total_usd": list_total,
            "budget_cap_usd": 0.20,
            "within_budget": bool(list_total <= 0.20),
            "estimated_runtime_min_at_workers": round(total_calls * 2.0 / max(1, self.workers) / 60.0 + 1.0, 1),
            "max_api_calls": self.budget.max_api_calls,
            "approval_required": True,
            "approval_note": "Stage 0 実 API 実行前にユーザー明示承認が必要（--execute / --resume 指定時のみ実行）。",
            "model_allowlist": ["gemini-decision-2", "gemini-3.8-flash"],
            "leak_check": leak,
        }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paper 6 Stage 0 exploratory pilot harness")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--execute", action="store_true")
    mode.add_argument("--resume", action="store_true")
    parser.add_argument("--max-api-calls", type=int, default=200)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--opencode-key-file", type=str, default=None)
    parser.add_argument("--vertex-project", type=str, default=None)
    args = parser.parse_args(argv)
    if not (DEFAULT_OUT_DIR / "manifest.json").exists():
        print("Error: pilot_p6 manifest がありません。先に experiments/p6_pilot_media_generator.py を実行してください。", file=sys.stderr)
        return 2
    runner = P6PilotRunner(args)
    if args.dry_run:
        est = runner.dry_run_estimate()
        _write_json(ESTIMATE_JSON, est)
        print("=== Paper 6 Stage 0 Dry-run Estimate ===")
        print(f"dataset: {est['dataset_counts']}")
        print(f"estimated calls: {est['estimated_calls_total']} {est['estimated_calls_by_channel']}")
        for k, v in est["estimated_tokens_and_cost_by_model"].items():
            print(f"  {k}: calls={v['calls']}, in≈{v['input_tokens']:,}, out≈{v['output_tokens']:,}, list≈${v['list_usd']:.4f}")
        print(f"Vertex billable≈${est['estimated_cost_vertex_billable_usd']:.4f}, list total≈${est['estimated_cost_list_price_total_usd']:.4f}, cap=$0.20, within={est['within_budget']}")
        print(f"runtime≈{est['estimated_runtime_min_at_workers']} min at {args.workers} workers; leak passed={est['leak_check']['passed']}")
        print("APPROVAL REQUIRED before --execute / --resume.")
        return 0
    if args.resume and RESULTS_JSON.exists():
        try:
            prev = json.loads(RESULTS_JSON.read_text(encoding="utf-8"))
            if prev.get("go_no_go") and prev.get("schema_version") == "p6-stage0-pilot-results-1.0":
                print("[resume] existing results found; reusing", flush=True)
                runner.write_report(prev)
                print(f"done: report={REPORT_MD.name}, api_calls={prev['api_usage']['api_calls']}, errors={prev['api_usage']['errors_count']}")
                return 0
        except json.JSONDecodeError:
            pass
    runner._init_api(args.opencode_key_file)
    try:
        results = runner.run()
    except BudgetExceeded as exc:
        print(f"BudgetExceeded: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {sanitize_error(f'{type(exc).__name__}: {exc}')}", file=sys.stderr)
        return 1
    _write_json(RESULTS_JSON, results)
    runner.write_audit(results, note="valid Stage 0 pilot run; errors/retries disclosed.")
    runner.write_report(results)
    print(f"done: results={RESULTS_JSON.name}, report={REPORT_MD.name}, api_calls={results['api_usage']['api_calls']}, cost=${results['api_usage']['estimated_cost_usd']:.4f}, errors={results['api_usage']['errors_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
