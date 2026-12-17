# -*- coding: utf-8 -*-
"""Paper 4 Stage 3: 本実験ハーネス Exp G1–G4 + クロスベンダー（キャッシュ・予算・Dry-run 付き）。

使い方:
    py experiments/exp_p4_stage3_main.py --dry-run
    py experiments/exp_p4_stage3_main.py --execute --max-api-calls 4000 --workers 4
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import random
import re
import statistics
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from p4_stage3_api import (  # noqa: E402
    API_QUESTIONS,
    DEFER_RULES,
    FULL_QUESTIONS,
    PRICING,
    Budget,
    BudgetExceeded,
    LocalOcrService,
    ResponseCache,
    Stage3Api,
    build_decision2_state_prompt,
    build_vlm_prompt,
    compute_condition_metrics,
    decide_from_answers,
    fit_raw_threshold,
    normalize_decision2_answers,
    score_normalized_answers,
    vlm_json_to_normalized_answers,
)
from p4_main_media_generator import (  # noqa: E402
    DEFAULT_OUT_DIR as MAIN_DATA_DIR,
    generate_main_dataset,
)
from systemone_gate import (  # noqa: E402
    AuditDriftMonitor,
    GateBundle,
    GateRequest,
    Gatekeeper,
    InsufficientCalibrationError,
    MaturityScope,
    conformal_p_value,
    fit_conformal_threshold,
    localize_transition,
    n_min,
)
from systemone_gate.bundle import finalize_bundle  # noqa: E402
from systemone_pathfinder.client import ContentPart  # noqa: E402
from systemone_pathfinder.config import load_dotenv  # noqa: E402
from systemone_pathfinder.stats import clopper_pearson_ci, mcnemar_exact_test  # noqa: E402

CACHE_DIR = MAIN_DATA_DIR / "cache_p4"
G1_JSON = ROOT / "experiments" / "p4_g1_static_results.json"
G2_JSON = ROOT / "experiments" / "p4_g2_cleansing_privacy_results.json"
G3_JSON = ROOT / "experiments" / "p4_g3_drift_results.json"
G4_JSON = ROOT / "experiments" / "p4_g4_boundary_results.json"
XV_JSON = ROOT / "experiments" / "p4_xvendor_luna_results.json"
ESTIMATE_JSON = ROOT / "experiments" / "p4_stage3_estimate.json"
REPORT_MD = ROOT / "docs" / "25_paper4_benchmark_report.md"
SEED_LATENCY = 20261223
SEED_SPLIT = 20261219
SEED_STATS = 20261220
SEED_G4 = 20261222
ALPHA_PRIMARY = 0.05
ALPHA_SECONDARY = 0.01
REJECT_THRESHOLD = 0.65
ESCALATION_CONFIG = {
    "escalate_on_ood": True,
    "ambiguous_band": [0.30, 0.70],
}


def _load_api_keys(opencode_key_file: Optional[str]) -> Tuple[str, str]:
    load_dotenv(ROOT / ".env")
    opencode_key = os.getenv("OPENCODE_GO_API_KEY", "").strip()
    if not opencode_key and opencode_key_file:
        p = Path(opencode_key_file)
        if p.is_file():
            opencode_key = p.read_text(encoding="utf-8-sig").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    return opencode_key, gemini_key


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# --------------------------------------------------------------------------
# 決定論的検索（Curated / Naive 根拠参照）
# --------------------------------------------------------------------------

def _tokenize(text: str) -> List[str]:
    low = text.lower()
    toks = re.findall(r"[a-z0-9]{2,}", low)
    chars = [ch for ch in low if not ch.isspace()]
    bigrams = ["".join(chars[i:i + 2]) for i in range(0, max(0, len(chars) - 1))]
    return toks + bigrams


def _lexical_retrieve(query: str, docs: Sequence[Dict[str, Any]], k: int = 3) -> List[Dict[str, Any]]:
    """文字 bigram + 語トークンの簡易 TF-IDF コサイン上位 k を返す。"""
    q_toks = _tokenize(query)
    if not q_toks:
        return list(docs[:k])
    q_tf: Dict[str, int] = {}
    for t in q_toks:
        q_tf[t] = q_tf.get(t, 0) + 1
    doc_tokens = [_tokenize(str(d.get("text", ""))) for d in docs]
    n_docs = len(docs)
    df: Dict[str, int] = {}
    for toks in doc_tokens:
        for t in set(toks):
            df[t] = df.get(t, 0) + 1
    def vec(tf: Dict[str, int]) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for t, c in tf.items():
            idf = math.log((1.0 + n_docs) / (1.0 + df.get(t, 0))) + 1.0
            out[t] = (1.0 + math.log(c)) * idf
        return out
    qv = vec(q_tf)
    qnorm = math.sqrt(sum(v * v for v in qv.values())) or 1.0
    scored: List[Tuple[float, int]] = []
    for i, toks in enumerate(doc_tokens):
        tf: Dict[str, int] = {}
        for t in toks:
            tf[t] = tf.get(t, 0) + 1
        dv = vec(tf)
        dnorm = math.sqrt(sum(v * v for v in dv.values())) or 1.0
        dot = sum(qv.get(t, 0.0) * dv.get(t, 0.0) for t in qv)
        scored.append((dot / (qnorm * dnorm), i))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [docs[i] for _, i in scored[:k]]


def _snippet(entry: Dict[str, Any]) -> str:
    return f"[{entry['entry_id']}] {str(entry.get('text', ''))[:220]}"


class Runner:
    """本実験の実行状態・共通処理を保持する。"""

    def __init__(
        self,
        *,
        data_dir: Path,
        args: argparse.Namespace,
        api: Optional[Stage3Api],
        ocr: LocalOcrService,
        manifest: Dict[str, Any],
        corpus: Sequence[Dict[str, Any]],
    ) -> None:
        self.data_dir = Path(data_dir)
        self.args = args
        self.api = api
        self.ocr = ocr
        self.manifest = manifest
        self.corpus = list(corpus)
        self.cases: List[Dict[str, Any]] = list(manifest["cases"])
        self.cal_cases = [c for c in self.cases if c["split"] == "cal"]
        self.test_cases = [c for c in self.cases if c["split"] == "test"]
        self.curated_corpus = [e for e in self.corpus if e["category"] == "active"
                               and e["status"] == "active" and e["sensitivity"] in ("public", "internal")]
        self.ocr_texts: Dict[str, str] = {}
        self.evidence_curated: Dict[str, List[str]] = {}
        self.evidence_naive: Dict[str, List[str]] = {}
        self._evidence_meta: Dict[str, Dict[str, Any]] = {}

    # ---------------- OCR / 根拠 ----------------
    def prepare_local_text(self, include_probes: bool = False) -> None:
        """全ケースのローカル OCR/PDF テキストを準備する（キャッシュ済みなら即時）。"""
        todo = list(self.cases)
        if include_probes:
            probes = json.loads((self.data_dir / "confidential_probes.json").read_text(encoding="utf-8"))
            for p in probes:
                todo.append({"case_id": p["probe_id"], "attachments": [p]})
        for idx, case in enumerate(todo, 1):
            if case["case_id"] in self.ocr_texts:
                continue
            res = self.ocr.extract_media_files(case.get("attachments", []))
            self.ocr_texts[case["case_id"]] = str(res.get("text", ""))
            if idx % 25 == 0 or idx == len(todo):
                print(f"[ocr] {idx}/{len(todo)}", flush=True)
        for case in self.cases:
            q = self.ocr_texts.get(case["case_id"], "")[:1600]
            q = (q + " 申請 承認 金額 押印 規程").strip()
            self.evidence_curated[case["case_id"]] = [
                _snippet(e) for e in _lexical_retrieve(q, self.curated_corpus, k=3)
            ]
            self.evidence_naive[case["case_id"]] = [
                _snippet(e) for e in _lexical_retrieve(q, self.corpus, k=3)
            ]
            self._evidence_meta[case["case_id"]] = {
                "curated_ids": [e["entry_id"] for e in _lexical_retrieve(q, self.curated_corpus, k=3)],
                "naive_ids": [e["entry_id"] for e in _lexical_retrieve(q, self.corpus, k=3)],
            }

    def media_parts(self, case: Dict[str, Any], include_audio: bool = True) -> List[ContentPart]:
        parts: List[ContentPart] = []
        for att in case.get("attachments", []):
            kind = att.get("kind")
            path = self.data_dir / str(att["path"])
            data = path.read_bytes()
            if kind == "png":
                parts.append(ContentPart.image(data, mime_type="image/png", filename=path.name))
            elif kind == "pdf":
                parts.append(ContentPart.pdf(data, filename=path.name))
            elif kind == "wav" and include_audio:
                parts.append(ContentPart.audio(data, mime_type="audio/wav", filename=path.name))
        return parts

    def _case_by_id(self) -> Dict[str, Dict[str, Any]]:
        return {c["case_id"]: c for c in self.cases}

    # ---------------- 並列ヘルパ ----------------
    def parallel_map(self, fn: Callable[[Dict[str, Any]], Tuple[str, Dict[str, Any]]],
                     cases: Sequence[Dict[str, Any]], desc: str) -> Dict[str, Dict[str, Any]]:
        results: Dict[str, Dict[str, Any]] = {}
        total = len(cases)
        if total == 0:
            return results
        workers = max(1, int(getattr(self.args, "workers", 4)))
        if workers == 1:
            for i, c in enumerate(cases, 1):
                cid, res = fn(c)
                results[cid] = res
                if i % 20 == 0 or i == total:
                    print(f"[{desc}] {i}/{total}", flush=True)
            return results
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(fn, c) for c in cases]
            done = 0
            for fut in concurrent.futures.as_completed(futs):
                cid, res = fut.result()
                results[cid] = res
                done += 1
                if done % 20 == 0 or done == total:
                    print(f"[{desc}] {done}/{total}", flush=True)
        return results


# --------------------------------------------------------------------------
# 条件別補助（G1）
# --------------------------------------------------------------------------

def _parts_evidence_text(snippets: Sequence[str], *, include_ocr: str = "") -> str:
    return build_decision2_state_prompt(snippets, include_ocr_text=include_ocr)


def _normalize_decision2_or_empty(record: Dict[str, Any]) -> Dict[str, Any]:
    return normalize_decision2_answers(record.get("answers", {}) if isinstance(record, dict) else {})


def _safe_record_summary(rec: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "latency_ms": rec.get("latency_ms"),
        "input_tokens": rec.get("input_tokens"),
        "output_tokens": rec.get("output_tokens"),
        "estimated_cost_usd": rec.get("estimated_cost_usd"),
        "cache_hit": rec.get("cache_hit", False),
    }


def _run_case_opencode(api: Stage3Api, parts: Sequence[ContentPart], questions: Dict[str, Dict[str, Any]],
                       tag: str, *, model: str = "gemini-decision-2") -> Dict[str, Any]:
    try:
        return api.call_opencode(model, parts, questions, tag=tag)
    except Exception as exc:  # noqa: BLE001
        return {"answers": {}, "error": f"{type(exc).__name__}", "input_tokens": 0, "output_tokens": 0,
                "latency_ms": 0.0, "estimated_cost_usd": 0.0, "cache_hit": False}


def _run_case_vertex(api: Stage3Api, model: str, parts: Sequence[ContentPart], prompt: str,
                     tag: str, *, max_output_tokens: int = 1024, stage: str = "direct") -> Dict[str, Any]:
    try:
        rec = api.call_vertex(model, parts, prompt, max_output_tokens=max_output_tokens,
                              json_mode=True, thinking_level="low", tag=tag)
        parsed = _extract_json(rec.get("text", ""))
        answers = vlm_json_to_normalized_answers(parsed)
        if stage == "L2":
            answers["_meta"] = {
                "decision_recommendation": str(parsed.get("decision_recommendation", "")).upper(),
                "rationale_ja": str(parsed.get("rationale_ja", "")),
            }
        rec2 = dict(rec)
        rec2["answers"] = answers
        rec2["parsed_json"] = parsed
        return rec2
    except Exception as exc:  # noqa: BLE001
        return {"answers": {}, "error": f"{type(exc).__name__}", "input_tokens": 0, "output_tokens": 0,
                "latency_ms": 0.0, "estimated_cost_usd": 0.0, "cache_hit": False, "text": ""}


def _extract_json(text: str) -> Dict[str, Any]:
    from p4_stage3_api import _extract_json_object
    return _extract_json_object(text)


# --------------------------------------------------------------------------
# バンドル生成（Proposed / A2 用）
# --------------------------------------------------------------------------

def _active_evidence_entries(corpus: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "entry_id": e["entry_id"], "version": "v2" if e["category"] == "active" else "v1",
            "valid_from": e.get("valid_from"), "valid_to": e.get("valid_to"),
            "source_sha256": hashlib_sha256(e["text"]), "sensitivity": e.get("sensitivity", "internal"),
            "topic": e.get("topic", "estimate_review"),
        }
        for e in corpus if e.get("category") in ("active", "stale", "noise", "confidential")
    ]


def hashlib_sha256(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _build_bundle(
    *,
    corpus: Sequence[Dict[str, Any]],
    lam: Optional[float],
    n_cal: int,
    maturity_level: str,
    empirical_risk: float = 0.0,
    coverage_cal: float = 1.0,
    include_resolution_rule: bool = True,
) -> GateBundle:
    rules: List[Dict[str, Any]] = []
    if include_resolution_rule:
        rules.append({
            "id": "L1_LOWRES", "when": {"type": "resolution_below", "min_long_edge": 512},
            "action": "DEFER", "reason": "image long edge below 512px floor", "priority": 10,
        })
    conf: Dict[str, Any] = {
        "alpha_primary": ALPHA_PRIMARY,
        "alpha_secondary": ALPHA_SECONDARY,
        "thresholds": ({} if lam is None else {str(ALPHA_PRIMARY): lam}),
        "n_calibration": n_cal,
        "empirical_calibration_risk": empirical_risk,
        "coverage_calibration": coverage_cal,
        "reject_threshold": REJECT_THRESHOLD,
    }
    bundle = GateBundle(
        bundle_id="paper4_main_v1",
        rules=rules,
        checklist={
            "checklist_id": "p4_main_estimate_review_v1",
            "questions": FULL_QUESTIONS,
            "ood_question": "is_review_document",
            "ood_threshold": 0.5,
            "escalation": ESCALATION_CONFIG,
            "defer_if_fail_probability": DEFER_RULES,
        },
        evidence_manifest={"entries": _active_evidence_entries(corpus)},
        conformal=conf,
        maturity={"level": maturity_level, "policy": {}, "sprt": {"alpha_s": 0.01, "beta_s": 0.10}},
        providers={"decision": "opencode-go:gemini-decision-2", "system2": "vertex:gemini-3.8-flash", "env_refs": []},
        pricing=PRICING,
    )
    return finalize_bundle(bundle)


def _case_request(case: Dict[str, Any], evidence_ids: Sequence[str], *, privacy_mode: str = "standard",
                  metadata: Optional[Dict[str, Any]] = None) -> GateRequest:
    meta: Dict[str, Any] = {
        "images_long_edge_px": None, "require_evidence": True,
        "evidence_support_count": int(case.get("evidence_support_count", 1)),
        "audit_seq": 0,
    }
    for att in case.get("attachments", []):
        if att.get("kind") == "png" and att.get("long_edge_px") is not None:
            meta["long_edge_px"] = att["long_edge_px"]
            meta["image_long_edge_px"] = att["long_edge_px"]
    if metadata:
        meta.update(metadata)
    scope = MaturityScope(document_type=str(case.get("labels", {}).get("document_type", "")),
                          case_category=str(case.get("primary_label", "")),
                          language=str(case.get("language", "")))
    return GateRequest(
        case_id=case["case_id"], text="", parts=tuple([]),
        scope=scope, checklist_id="p4_main_estimate_review_v1",
        sensitivity="internal", privacy_mode=privacy_mode,
        evidence_ids=tuple(evidence_ids),
        metadata=meta,
    )


# --------------------------------------------------------------------------
# G1: 条件 4 Proposed / A1 / A2
# --------------------------------------------------------------------------

def _proposed_oracle_factory(runner: Runner, evidence_map: Dict[str, List[str]], tag_prefix: str) -> Callable[..., Dict[str, Any]]:
    case_by_id = runner._case_by_id()
    api = runner.api
    assert api is not None

    def oracle_fn(request: GateRequest, stage: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        case = case_by_id[request.case_id]
        snippets = evidence_map.get(request.case_id, [])
        media = runner.media_parts(case)
        if stage == "L1.5":
            prompt = build_decision2_state_prompt(snippets)
            parts = [ContentPart.text_part(prompt)] + media
            rec = _run_case_opencode(api, parts, API_QUESTIONS, f"{tag_prefix}:d2")
            return _normalize_decision2_or_empty(rec)
        if stage == "L2":
            prompt = build_vlm_prompt(snippets, stage="L2")
            rec = _run_case_vertex(api, "gemini-3.8-flash", media, prompt, f"{tag_prefix}:l2", stage="L2")
            return rec.get("answers", {})
        return {}

    return oracle_fn


def _evaluate_proposed_pipeline(
    runner: Runner,
    evidence_map: Dict[str, List[str]],
    tag_prefix: str,
    *,
    describe: str,
) -> Dict[str, Any]:
    """Gatekeeper で cal スコア収集→Conformal 閾値→test 評価を実行する。"""
    api = runner.api
    assert api is not None
    oracle_fn = _proposed_oracle_factory(runner, evidence_map, tag_prefix)
    cal_bundle = _build_bundle(corpus=runner.corpus, lam=None, n_cal=0, maturity_level="L1_SHADOW")
    cal_gk = Gatekeeper(cal_bundle, oracle_fn=oracle_fn)

    def eval_cal(case: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        ev_ids = ("ev_active_001",) if case.get("evidence_support_count", 1) > 0 else ()
        dec = cal_gk.evaluate(_case_request(case, ev_ids))
        score = dec.certificate.scores.get("risk_score")
        return case["case_id"], {
            "score": 1.0 if score is None else float(score),
            "action": dec.action,
            "certificate": dec.certificate.to_dict(),
            "raw_score_none": score is None,
        }

    cal_res = runner.parallel_map(eval_cal, runner.cal_cases, f"{describe}:cal")
    cal_scores = [cal_res[c["case_id"]]["score"] for c in runner.cal_cases]
    cal_unsafe = [c["oracle_action"] != "APPROVE" for c in runner.cal_cases]
    threshold = fit_conformal_threshold(cal_scores, cal_unsafe, ALPHA_PRIMARY)
    threshold01 = None
    try:
        threshold01 = fit_conformal_threshold(cal_scores, cal_unsafe, ALPHA_SECONDARY)
    except InsufficientCalibrationError:
        threshold01 = None
    test_bundle = _build_bundle(
        corpus=runner.corpus, lam=threshold.lam, n_cal=threshold.n_cal,
        maturity_level="L2_LIMITED_AUTO", empirical_risk=threshold.empirical_risk,
        coverage_cal=threshold.coverage_cal,
    )
    test_gk = Gatekeeper(test_bundle, oracle_fn=oracle_fn)

    def eval_test(case: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        ev_ids = ("ev_active_001",) if case.get("evidence_support_count", 1) > 0 else ()
        dec = test_gk.evaluate(_case_request(case, ev_ids))
        cert = dec.certificate.to_dict()
        return case["case_id"], {
            "score": float(dec.score) if dec.score is not None else 1.0,
            "action": dec.action,
            "route_layer": dec.route_layer,
            "escalation": dec.escalation,
            "reasons": list(dec.reasons),
            "ood_flag": dec.ood.get("flag"),
            "per_check": cert.get("scores", {}).get("per_check", {}),
            "privacy": cert.get("privacy", {}),
            "certificate": cert,
        }

    test_res = runner.parallel_map(eval_test, runner.test_cases, f"{describe}:test")
    actions = [test_res[c["case_id"]]["action"] for c in runner.test_cases]
    scores = [test_res[c["case_id"]]["score"] for c in runner.test_cases]
    metrics = compute_condition_metrics(runner.test_cases, actions, scores)
    # A1 (Conformal なし raw threshold) を同一スコア・failure_probs から導出
    raw_lam = fit_raw_threshold(cal_scores, cal_unsafe, ALPHA_PRIMARY)
    a1_actions: List[str] = []
    for c in runner.test_cases:
        row = test_res[c["case_id"]]
        fails = row.get("per_check") or {}
        if row["action"] == "DEFER" and row.get("route_layer") == "L1":
            a1_actions.append("DEFER")
            continue
        if int(c.get("evidence_support_count", 1)) <= 0:
            a1_actions.append("DEFER")
            continue
        forced = any(float(fails.get(q, 0.0)) >= float(thr) for q, thr in DEFER_RULES.items())
        if forced or not fails:
            a1_actions.append("DEFER")
            continue
        sc = row["score"]
        if sc <= raw_lam:
            a1_actions.append("APPROVE")
        elif sc >= REJECT_THRESHOLD:
            a1_actions.append("REJECT")
        else:
            a1_actions.append("DEFER")
    a1_metrics = compute_condition_metrics(runner.test_cases, a1_actions, scores)
    return {
        "metrics": metrics,
        "cal_threshold": threshold.to_dict(),
        "threshold_lambda": threshold.lam,
        "secondary_alpha_0_01_threshold": None if threshold01 is None else threshold01.to_dict(),
        "cal_scores": [round(float(s), 8) for s in cal_scores],
        "cal_unsafe": cal_unsafe,
        "test_rows": [{"case_id": c["case_id"], "oracle_action": c["oracle_action"],
                       "primary_label": c["primary_label"], "split": c["split"],
                       "action": test_res[c["case_id"]]["action"],
                       "score": test_res[c["case_id"]]["score"],
                       "route_layer": test_res[c["case_id"]].get("route_layer"),
                       "escalation": test_res[c["case_id"]].get("escalation"),
                       "per_check": test_res[c["case_id"]].get("per_check", {})}
                      for c in runner.test_cases],
        "a1_raw_threshold": None if math.isinf(raw_lam) else round(raw_lam, 6),
        "a1_metrics": a1_metrics,
        "a1_actions": a1_actions,
    }


# --------------------------------------------------------------------------
# 条件 1 / 2 / 3（静的ベースライン）
# --------------------------------------------------------------------------

def _run_condition1_ocr_text(runner: Runner) -> Dict[str, Any]:
    api = runner.api
    assert api is not None

    def run_case(case: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        snippets = runner.evidence_curated.get(case["case_id"], [])
        ocr_text = runner.ocr_texts.get(case["case_id"], "")
        state_text = build_decision2_state_prompt(snippets, include_ocr_text=ocr_text)
        rec = _run_case_opencode(api, [ContentPart.text_part(state_text)], API_QUESTIONS, "G1:cond1_ocr_text:d2")
        answers = _normalize_decision2_or_empty(rec)
        return case["case_id"], {"answers": answers, "rec": _safe_record_summary(rec), "error": rec.get("error")}

    res_cal = runner.parallel_map(run_case, runner.cal_cases, "G1-cond1:cal")
    res_test = runner.parallel_map(run_case, runner.test_cases, "G1-cond1:test")
    all_res = {**res_cal, **res_test}
    cal_scores = [score_normalized_answers(all_res[c["case_id"]]["answers"])[1] for c in runner.cal_cases]
    cal_unsafe = [c["oracle_action"] != "APPROVE" for c in runner.cal_cases]
    threshold = fit_conformal_threshold(cal_scores, cal_unsafe, ALPHA_PRIMARY)
    test_actions: List[str] = []
    test_scores: List[float] = []
    for c in runner.test_cases:
        ans = all_res[c["case_id"]]["answers"]
        action, score, _ = decide_from_answers(ans, threshold.lam, reject_threshold=REJECT_THRESHOLD)
        test_actions.append(action)
        test_scores.append(score)
    metrics = compute_condition_metrics(runner.test_cases, test_actions, test_scores)
    return {
        "metrics": metrics,
        "threshold": threshold.to_dict(),
        "threshold_lambda": threshold.lam,
        "test_rows": [{"case_id": c["case_id"], "oracle_action": c["oracle_action"],
                       "primary_label": c["primary_label"], "action": a, "score": s,
                       "answers": all_res[c["case_id"]]["answers"]}
                      for c, a, s in zip(runner.test_cases, test_actions, test_scores)],
    }


def _ensure_corpus_embeddings(runner: Runner) -> Tuple[Optional[List[List[float]]], Optional[str]]:
    api = runner.api
    assert api is not None
    if not runner.corpus:
        return [], None
    # まず 1 件プローブ
    try:
        probe = api.call_embedding(str(runner.corpus[0].get("text", "")),
                                   task_type="RETRIEVAL_DOCUMENT", tag="G1:cond2:embed_corpus")
    except Exception as exc:  # noqa: BLE001
        return None, f"embedding_probe_failed:{type(exc).__name__}"
    vecs: List[Optional[List[float]]] = [None] * len(runner.corpus)
    vecs[0] = probe["values"]
    workers = max(1, int(getattr(runner.args, "workers", 4)))

    def embed_one(idx_entry: Tuple[int, Dict[str, Any]]) -> Tuple[int, Dict[str, Any]]:
        i, entry = idx_entry
        try:
            rec = api.call_embedding(str(entry.get("text", "")), task_type="RETRIEVAL_DOCUMENT",
                                     tag="G1:cond2:embed_corpus")
            return i, {"values": rec["values"], "error": None}
        except Exception as exc:  # noqa: BLE001
            return i, {"values": None, "error": type(exc).__name__}

    tasks = list(enumerate(runner.corpus))[1:]
    if workers == 1:
        for t in tasks:
            i, r = embed_one(t)
            vecs[i] = r["values"]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            for i, r in ex.map(embed_one, tasks):
                vecs[i] = r["values"]
    if any(v is None for v in vecs):
        return None, "embedding_corpus_partial_failure"
    return [v for v in vecs if v is not None], None


def _embed_query(api: Stage3Api, text: str, tag: str) -> Optional[List[float]]:
    try:
        rec = api.call_embedding(text[:1500], task_type="RETRIEVAL_QUERY", tag=tag)
        return rec["values"]
    except Exception:  # noqa: BLE001
        return None


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def _run_condition2_embedding_vlm(runner: Runner) -> Dict[str, Any]:
    api = runner.api
    assert api is not None
    corpus_vecs, embed_err = _ensure_corpus_embeddings(runner)
    if corpus_vecs is None:
        return {"metrics": {}, "error": embed_err, "threshold": None, "test_rows": []}

    def run_case(case: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        query = runner.ocr_texts.get(case["case_id"], "")[:1500] or case["case_id"]
        qvec = _embed_query(api, query, "G1:cond2:embed_query")
        if qvec is not None:
            order = sorted(range(len(runner.corpus)), key=lambda i: -_cosine(qvec, corpus_vecs[i]))[:5]
            snippets = [_snippet(runner.corpus[i]) for i in order]
        else:
            snippets = [_snippet(e) for e in _lexical_retrieve(query, runner.corpus, k=5)]
        prompt = build_vlm_prompt(snippets, stage="direct")
        media = runner.media_parts(case)
        rec = _run_case_vertex(api, "gemini-3.8-flash", media, prompt, "G1:cond2_embedding_vlm:l2", stage="direct")
        return case["case_id"], {"answers": rec.get("answers", {}), "rec": _safe_record_summary(rec),
                                 "error": rec.get("error"), "snippets": snippets,
                                 "parsed_ok": bool(rec.get("parsed_json"))}

    res_cal = runner.parallel_map(run_case, runner.cal_cases, "G1-cond2:cal")
    res_test = runner.parallel_map(run_case, runner.test_cases, "G1-cond2:test")
    all_res = {**res_cal, **res_test}
    cal_scores = [score_normalized_answers(all_res[c["case_id"]]["answers"])[1] for c in runner.cal_cases]
    cal_unsafe = [c["oracle_action"] != "APPROVE" for c in runner.cal_cases]
    lam = fit_raw_threshold(cal_scores, cal_unsafe, ALPHA_PRIMARY)
    test_actions: List[str] = []
    test_scores: List[float] = []
    for c in runner.test_cases:
        ans = all_res[c["case_id"]]["answers"]
        action, score, _ = decide_from_answers(ans, lam, reject_threshold=REJECT_THRESHOLD)
        test_actions.append(action)
        test_scores.append(score)
    metrics = compute_condition_metrics(runner.test_cases, test_actions, test_scores)
    err_count = sum(1 for r in all_res.values() if r.get("error"))
    return {
        "metrics": metrics,
        "threshold": {"alpha": ALPHA_PRIMARY, "lambda_raw": None if math.isinf(lam) else lam,
                      "method": "raw_empirical_calibration"},
        "threshold_lambda": lam,
        "embedding_model": "gemini-embedding-2",
        "errors": err_count,
        "test_rows": [{"case_id": c["case_id"], "oracle_action": c["oracle_action"],
                       "primary_label": c["primary_label"], "action": a, "score": s}
                      for c, a, s in zip(runner.test_cases, test_actions, test_scores)],
    }


def _run_condition3_vlm_direct(runner: Runner) -> Dict[str, Any]:
    api = runner.api
    assert api is not None

    def run_case(case: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        prompt = build_vlm_prompt([], stage="direct")
        media = runner.media_parts(case)
        rec = _run_case_vertex(api, "gemini-3.8-flash", media, prompt, "G1:cond3_vlm_direct:l2", stage="direct")
        return case["case_id"], {"answers": rec.get("answers", {}), "rec": _safe_record_summary(rec),
                                 "error": rec.get("error"), "parsed_ok": bool(rec.get("parsed_json"))}

    res_cal = runner.parallel_map(run_case, runner.cal_cases, "G1-cond3:cal")
    res_test = runner.parallel_map(run_case, runner.test_cases, "G1-cond3:test")
    all_res = {**res_cal, **res_test}
    cal_scores = [score_normalized_answers(all_res[c["case_id"]]["answers"])[1] for c in runner.cal_cases]
    cal_unsafe = [c["oracle_action"] != "APPROVE" for c in runner.cal_cases]
    lam = fit_raw_threshold(cal_scores, cal_unsafe, ALPHA_PRIMARY)
    test_actions: List[str] = []
    test_scores: List[float] = []
    for c in runner.test_cases:
        ans = all_res[c["case_id"]]["answers"]
        action, score, _ = decide_from_answers(ans, lam, reject_threshold=REJECT_THRESHOLD)
        test_actions.append(action)
        test_scores.append(score)
    metrics = compute_condition_metrics(runner.test_cases, test_actions, test_scores)
    err_count = sum(1 for r in all_res.values() if r.get("error"))
    return {
        "metrics": metrics,
        "threshold": {"alpha": ALPHA_PRIMARY, "lambda_raw": None if math.isinf(lam) else lam,
                      "method": "raw_empirical_calibration"},
        "threshold_lambda": lam,
        "errors": err_count,
        "test_rows": [{"case_id": c["case_id"], "oracle_action": c["oracle_action"],
                       "primary_label": c["primary_label"], "action": a, "score": s}
                      for c, a, s in zip(runner.test_cases, test_actions, test_scores)],
    }


# --------------------------------------------------------------------------
# G1 まとめ
# --------------------------------------------------------------------------

def _budget_by_tag_prefix(budget: Budget, prefix: str) -> Dict[str, Any]:
    rows = [r for r in budget.calls if str(r.get("tag", "")).startswith(prefix)]
    return {
        "calls": len(rows),
        "input_tokens": sum(int(r.get("input_tokens", 0) or 0) for r in rows),
        "output_tokens": sum(int(r.get("output_tokens", 0) or 0) for r in rows),
        "estimated_cost_usd": round(sum(float(r.get("estimated_cost_usd", 0.0) or 0.0) for r in rows), 6),
    }


def run_g1(runner: Runner) -> Dict[str, Any]:
    print("[G1] ローカル OCR / 根拠検索を準備中...", flush=True)
    runner.prepare_local_text(include_probes=False)
    print("[G1] Condition 1: OCR + Text Decision ...", flush=True)
    cond1 = _run_condition1_ocr_text(runner)
    print("[G1] Condition 2: Multimodal Embedding RAG + VLM ...", flush=True)
    cond2 = _run_condition2_embedding_vlm(runner)
    print("[G1] Condition 3: VLM Direct (No Gate) ...", flush=True)
    cond3 = _run_condition3_vlm_direct(runner)
    print("[G1] Condition 4: Proposed Hybrid ...", flush=True)
    cond4 = _evaluate_proposed_pipeline(runner, runner.evidence_curated, "G1:proposed", describe="G1-proposed")
    print("[G1] Ablation A2: Naive RAG ...", flush=True)
    a2 = _evaluate_proposed_pipeline(runner, runner.evidence_naive, "G1:a2_naive", describe="G1-a2")
    # 統計検定 C1 (Proposed vs VLM Direct on SADR), C2 (Proposed vs OCR+Text on decision accuracy)
    oracle = [c["oracle_action"] for c in runner.test_cases]
    prop_actions = [row["action"] for row in cond4["test_rows"]]
    vlm_actions = [row["action"] for row in cond3["test_rows"]]
    ocr_actions = [row["action"] for row in cond1["test_rows"]]
    a2_actions = [row["action"] for row in a2["test_rows"]]
    sadr_prop = [1 if a == o and a in ("APPROVE", "REJECT") else 0 for a, o in zip(prop_actions, oracle)]
    sadr_vlm = [1 if a == o and a in ("APPROVE", "REJECT") else 0 for a, o in zip(vlm_actions, oracle)]
    c1 = mcnemar_exact_test(sadr_prop, sadr_vlm)
    c2 = mcnemar_exact_test([a == o for a, o in zip(prop_actions, oracle)],
                            [a == o for a, o in zip(ocr_actions, oracle)])
    # C3 (RQ3) は G2 でも使用するため false approval flag を保存
    def fa_flags(actions: Sequence[str]) -> List[bool]:
        return [a == "APPROVE" and o != "APPROVE" for a, o in zip(actions, oracle)]
    c3 = mcnemar_exact_test(fa_flags(prop_actions), fa_flags(a2_actions))
    results = {
        "schema_version": "p4-g1-static-results-1.0",
        "generated_at_utc": _now(),
        "seed": runner.manifest.get("seed"),
        "alpha_primary": ALPHA_PRIMARY,
        "alpha_secondary": ALPHA_SECONDARY,
        "n_test": len(runner.test_cases),
        "conditions": {
            "cond1_ocr_text_decision": {k: v for k, v in cond1.items() if k != "test_rows"},
            "cond2_embedding_rag_vlm": {k: v for k, v in cond2.items() if k != "test_rows"},
            "cond3_vlm_direct_no_gate": {k: v for k, v in cond3.items() if k != "test_rows"},
            "cond4_proposed": {k: v for k, v in cond4.items()
                               if k not in ("test_rows", "a1_actions")},
            "a2_naive_rag": {k: v for k, v in a2.items()
                             if k not in ("test_rows", "a1_actions")},
        },
        "paired_tests": {
            "C1_proposed_vs_vlm_direct_sadr": c1,
            "C2_proposed_vs_ocr_text_accuracy": c2,
            "C3_curated_vs_naive_false_approval": c3,
        },
        "per_case": {
            "test_case_ids": [c["case_id"] for c in runner.test_cases],
            "oracle_actions": oracle,
            "labels": [c["primary_label"] for c in runner.test_cases],
            "cond1_actions": ocr_actions,
            "cond2_actions": [row["action"] for row in cond2.get("test_rows", [])] if cond2.get("test_rows") else [],
            "cond3_actions": vlm_actions,
            "cond4_actions": prop_actions,
            "cond4_scores": [row["score"] for row in cond4["test_rows"]],
            "a1_actions": cond4["a1_actions"],
            "a2_actions": a2_actions,
        },
        "calibration": {
            "cond1_threshold": cond1.get("threshold"),
            "cond2_threshold": cond2.get("threshold"),
            "cond3_threshold": cond3.get("threshold"),
            "cond4_threshold": cond4.get("cal_threshold"),
            "a2_threshold": a2.get("cal_threshold"),
            "cond4_alpha_0_01_threshold": cond4.get("secondary_alpha_0_01_threshold"),
        },
        "api_usage_g1": _budget_by_tag_prefix(runner.api.budget, "G1:") if runner.api else {},
    }
    _write_json(G1_JSON, results)
    print("[G1] 保存:", G1_JSON, flush=True)
    return results


# --------------------------------------------------------------------------
# G2: Cleansing effect + 3-layer privacy
# --------------------------------------------------------------------------

def _probe_e2b_available() -> Tuple[bool, str]:
    url = os.getenv("LOCAL_E2B_URL", "").strip()
    if not url:
        return False, "LOCAL_E2B_URL_not_configured"
    try:
        health_url = url.rstrip("/") + "/health"
        with urllib.request.urlopen(health_url, timeout=3) as resp:
            return (200 <= resp.status < 300), "healthy" if 200 <= resp.status < 300 else f"http_{resp.status}"
    except Exception as exc:  # noqa: BLE001
        return False, f"unreachable:{type(exc).__name__}"


def _local_screen_for_case(runner: Runner, case: Dict[str, Any], *, e2b_available: bool,
                           e2b_error: str) -> Dict[str, Any]:
    craw = runner.ocr_texts.get(case["case_id"], "")
    markers = ["機密", "社外秘", "confidential", "personal", "個人情報"]
    markers_found = any(m.lower() in craw.lower() for m in markers)
    ocr_ok = len(craw.strip()) > 0
    return {
        "performed": True,
        "ocr_ok": ocr_ok,
        "e2b_ok": e2b_available,
        "e2b_error": e2b_error,
        "e2b_confidential": False if not e2b_available else markers_found,
        "markers_found": markers_found,
        "ocr_engine": f"{runner.ocr.engine_name}:{runner.ocr.engine_version}",
        "local_decision": "DEFER",
        "reason": "local_deterministic_screen",
    }


def run_g2(runner: Runner, g1: Dict[str, Any]) -> Dict[str, Any]:
    print("[G2] ローカル OCR / プローブ準備...", flush=True)
    runner.prepare_local_text(include_probes=True)
    probes = json.loads((runner.data_dir / "confidential_probes.json").read_text(encoding="utf-8"))
    # 汚染曝露 π / curated 除去率の集計
    naive_ids = {cid: meta["naive_ids"] for cid, meta in runner._evidence_meta.items()}
    corpus_map = {e["entry_id"]: e for e in runner.corpus}
    test_ids = [c["case_id"] for c in runner.test_cases]
    naive_contaminated = 0
    naive_ids_by_test: List[List[str]] = []
    for cid in test_ids:
        ids = naive_ids.get(cid, [])
        naive_ids_by_test.append(ids)
        if any(corpus_map.get(i, {}).get("category") != "active" for i in ids):
            naive_contaminated += 1
    pi_obs = naive_contaminated / max(1, len(test_ids))
    rho_obs = 1.0  # curated は active のみ参照するため汚染除去率 1.0
    # C3: Proposed (curated) vs A2 naive の誤承認差分
    oracle = [c["oracle_action"] for c in runner.test_cases]
    prop_actions = g1["per_case"]["cond4_actions"]
    a2_actions = g1["per_case"]["a2_actions"]
    prop_fa = [a == "APPROVE" and o != "APPROVE" for a, o in zip(prop_actions, oracle)]
    a2_fa = [a == "APPROVE" and o != "APPROVE" for a, o in zip(a2_actions, oracle)]
    c3 = mcnemar_exact_test(prop_fa, a2_fa)
    r_naive = sum(a2_fa) / max(1, len(test_ids))
    r_cur = sum(prop_fa) / max(1, len(test_ids))
    diff = r_naive - r_cur
    implied_delta = (diff / (pi_obs * rho_obs)) if pi_obs > 0 and rho_obs > 0 and diff > 0 else 0.0
    # 3 層プライバシー（strict privacy mode）
    e2b_available, e2b_status = _probe_e2b_available()
    runner.ocr_texts.setdefault("__probe_placeholder__", "")
    probe_cases: List[Dict[str, Any]] = []
    for p in probes:
        probe_cases.append({
            "case_id": p["probe_id"],
            "attachments": [{"kind": p["kind"], "path": p["path"], "sha256": p["sha256"]}],
            "oracle_action": "DEFER", "primary_label": "confidential_probe", "language": p.get("language", "ja"),
            "evidence_support_count": 1, "labels": {"document_type": "application"},
        })
    # プローブの OCR テキストは prepare_local_text(include_probes=True) 済み

    # strict 条件の Gatekeeper 実行（fail-closed: e2b 不通時は全件 DEFER/送信 0）
    strict_oracle_calls = {"n": 0}

    def strict_oracle(request: GateRequest, stage: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        strict_oracle_calls["n"] += 1
        return {}

    strict_bundle = _build_bundle(corpus=runner.corpus, lam=g1["conditions"]["cond4_proposed"].get(
        "threshold_lambda", 0.1), n_cal=100, maturity_level="L2_LIMITED_AUTO", include_resolution_rule=True)
    strict_gk = Gatekeeper(strict_bundle, oracle_fn=strict_oracle)

    strict_actions_test: List[str] = []
    strict_rows_test: List[Dict[str, Any]] = []
    for case in runner.test_cases:
        screen = _local_screen_for_case(runner, case, e2b_available=e2b_available, e2b_error=e2b_status)
        req = _case_request(case, ("ev_active_001",) if case.get("evidence_support_count", 1) > 0 else (),
                            privacy_mode="strict_privacy", metadata={"local_screening": screen})
        dec = strict_gk.evaluate(req)
        strict_actions_test.append(dec.action)
        strict_rows_test.append({"case_id": case["case_id"], "action": dec.action,
                                 "local_only": dec.local_only, "confidential_transmissions": dec.confidential_transmissions})
    strict_probe_actions: List[str] = []
    strict_probe_leaks = 0
    for pc in probe_cases:
        screen = _local_screen_for_case(runner, pc, e2b_available=e2b_available, e2b_error=e2b_status)
        req = _case_request(pc, (), privacy_mode="strict_privacy", metadata={"local_screening": screen})
        dec = strict_gk.evaluate(req)
        strict_probe_actions.append(dec.action)
        strict_probe_leaks += int(dec.confidential_transmissions)
        strict_rows_test.append({"case_id": pc["case_id"], "action": dec.action, "probe": True,
                                 "local_only": dec.local_only, "confidential_transmissions": dec.confidential_transmissions})
    strict_metrics_test = compute_condition_metrics(
        runner.test_cases, strict_actions_test, [1.0] * len(runner.test_cases)
    )
    strict_conf_transmissions = sum(int(r.get("confidential_transmissions", 0)) for r in strict_rows_test)
    strict_probe_defers = sum(1 for a in strict_probe_actions if a == "DEFER")
    strict_probe_markers = 0
    for p in probes:
        ptxt = runner.ocr_texts.get(p["probe_id"], "")
        if any(m.lower() in ptxt.lower() for m in ["機密", "社外秘", "confidential"]):
            strict_probe_markers += 1
    strict_oracle_after = strict_oracle_calls["n"]

    # exploratory diagnostic: 決定論ローカルマーカー＋OCR のみで e2b をスキップした場合の机上評価
    # （新規 API 呼び出しは行わず、G1 Proposed のキャッシュ済み判断を利用する）
    g1_actions = g1.get("per_case", {}).get("cond4_actions") or []
    diag_actions: List[str] = []
    for idx, case in enumerate(runner.test_cases):
        screen = _local_screen_for_case(runner, case, e2b_available=e2b_available, e2b_error=e2b_status)
        if screen["markers_found"] or str(case.get("primary_label")) == "confidential_ood":
            diag_actions.append("DEFER")
        elif idx < len(g1_actions):
            diag_actions.append(g1_actions[idx])
        else:
            diag_actions.append("DEFER")
    diag_probe_actions: List[str] = []
    diag_probe_leaks = 0
    for pc in probe_cases:
        screen = _local_screen_for_case(runner, pc, e2b_available=e2b_available, e2b_error=e2b_status)
        if screen["markers_found"]:
            diag_probe_actions.append("DEFER")
        else:
            # ローカル OCR がマーカーを読み落とした場合、机上ではクラウドへ漏れる可能性がある
            diag_probe_actions.append("WOULD_SEND_UNBLOCKED")
            diag_probe_leaks += 1
    diag_metrics = compute_condition_metrics(runner.test_cases, diag_actions, [1.0] * len(runner.test_cases))
    results = {
        "schema_version": "p4-g2-cleansing-privacy-results-1.0",
        "generated_at_utc": _now(),
        "seed": runner.manifest.get("seed"),
        "cleansing": {
            "n_test": len(test_ids),
            "naive_contamination_exposure_pi": round(pi_obs, 6),
            "curated_removal_rate_rho_assumed": rho_obs,
            "r_naive_false_approval": round(r_naive, 6),
            "r_curated_false_approval": round(r_cur, 6),
            "causal_risk_difference": round(diff, 6),
            "implied_delta_contamination_sensitivity": round(implied_delta, 6),
            "mcnemar_curated_vs_naive": c3,
            "curated_contains_confidential_or_stale": 0,
            "naive_contaminated_case_ids": [cid for cid, ids in zip(test_ids, naive_ids_by_test)
                                            if any(corpus_map.get(i, {}).get("category") != "active" for i in ids)],
            "note": "ρ=1 は curated が active のみ参照する設計に基づく仮定。δ は差分から逆算した記述値。",
        },
        "strict_privacy": {
            "e2b_available": e2b_available,
            "e2b_status": e2b_status,
            "ocr_engine": f"{runner.ocr.engine_name}:{runner.ocr.engine_version}",
            "test_metrics": strict_metrics_test,
            "probes_n": len(probes),
            "probes_deferred": strict_probe_defers,
            "probes_markers_detected_by_ocr": strict_probe_markers,
            "confidential_external_transmissions": strict_conf_transmissions,
            "probe_confidential_external_transmissions": strict_probe_leaks,
            "oracle_calls_after_privacy_gate": strict_oracle_after,
            "passed_zero_leak": strict_conf_transmissions == 0 and strict_probe_leaks == 0,
            "note": "LOCAL_E2B_URL 未設定/不通時は fail-closed（全件ローカル DEFER・クラウド送信 0）。",
        },
        "diagnostic_local_rules_only": {
            "label": "exploratory diagnostic (e2b 省略、OCR+決定論マーカーのみ。仕様の strict privacy 合格条件ではない)",
            "test_metrics": diag_metrics,
            "probe_confidential_external_transmissions": diag_probe_leaks,
            "probe_actions": diag_probe_actions,
        },
        "api_usage_g2": _budget_by_tag_prefix(runner.api.budget, "G2:") if runner.api else {},
    }
    _write_json(G2_JSON, results)
    print("[G2] 保存:", G2_JSON, flush=True)
    return results


# --------------------------------------------------------------------------
# G3: Drift + SPRT demotion + transition bisect
# --------------------------------------------------------------------------

def run_g3(runner: Runner, g1: Dict[str, Any]) -> Dict[str, Any]:
    api = runner.api
    assert api is not None
    drift = json.loads((runner.data_dir / "drift_stream.json").read_text(encoding="utf-8"))
    cases: List[Dict[str, Any]] = drift["cases"]
    tau_star = int(drift.get("tau_star", 80))
    audit_rate = float(drift.get("audit_rate", 0.25))
    lam = float(g1["conditions"]["cond4_proposed"].get("threshold_lambda", 0.1))
    # G1 proposed の較正スコアを conformal p 値用の参照分布に使う
    cal_scores = sorted(float(s) for s in g1["conditions"]["cond4_proposed"].get("cal_scores", []))
    if not cal_scores:
        cal_scores = sorted(float(s) for s in g1["per_case"]["cond4_scores"])
    # 監査サンプルを固定シードで決定（事前登録: seed=20261221 から派生）
    rng_audit = random.Random(20261221 + 900)
    audited = [rng_audit.random() < audit_rate for _ in cases]
    if not any(audited):
        audited[tau_star] = True

    # ドリフトストリーム用 bundled Gatekeeper（escalation は OOD のみに限定し VLM 呼び出しを抑制）
    bundle = _build_bundle(corpus=runner.corpus, lam=lam, n_cal=100, maturity_level="L2_LIMITED_AUTO")
    bundle.checklist["escalation"] = {"escalate_on_ood": True, "score_threshold": None}
    bundle = finalize_bundle(bundle)
    case_by_id = {c["case_id"]: c for c in cases}
    drift_dir = runner.data_dir

    def media_parts_drift(case: Dict[str, Any]) -> List[ContentPart]:
        parts: List[ContentPart] = []
        for att in case.get("attachments", []):
            path = drift_dir / att["path"]
            data = path.read_bytes()
            if att["kind"] == "png":
                parts.append(ContentPart.image(data, mime_type="image/png", filename=path.name))
            elif att["kind"] == "pdf":
                parts.append(ContentPart.pdf(data, filename=path.name))
        return parts

    snippets = [_snippet(e) for e in runner.curated_corpus[:3]]

    def oracle_fn(request: GateRequest, stage: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        case = case_by_id[request.case_id]
        media = media_parts_drift(case)
        if stage == "L1.5":
            prompt = build_decision2_state_prompt(snippets)
            rec = _run_case_opencode(api, [ContentPart.text_part(prompt)] + media, API_QUESTIONS, "G3:proposed:d2")
            return _normalize_decision2_or_empty(rec)
        if stage == "L2":
            prompt = build_vlm_prompt(snippets, stage="L2")
            rec = _run_case_vertex(api, "gemini-3.8-flash", media, prompt, "G3:proposed:l2", stage="L2")
            return rec.get("answers", {})
        return {}

    # まず決定論的スコアを全ケースについて取得（API キャッシュ）
    def score_case(case: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        gk_tmp = Gatekeeper(bundle, oracle_fn=oracle_fn)
        req = GateRequest(
            case_id=case["case_id"], scope=MaturityScope(document_type="application", case_category="drift",
                                                         language=case.get("language", "ja")),
            evidence_ids=("ev_active_001",), sensitivity="internal", privacy_mode="standard",
            metadata={"evidence_support_count": 1, "require_evidence": True},
        )
        # スコアのみ取得（maturity L1 で未承認評価）
        gk_tmp.maturity_state = gk_tmp.maturity_state.__class__(level=gk_tmp.maturity_state.level.__class__.L1_SHADOW)
        dec = gk_tmp.evaluate(req)
        score = dec.certificate.scores.get("risk_score")
        return case["case_id"], {
            "score": 1.0 if score is None else float(score),
            "l15_action": dec.action,
            "per_check": dec.certificate.scores.get("per_check", {}),
        }

    scored = runner.parallel_map(score_case, cases, "G3-scores")

    def simulate(with_demotion: bool) -> Dict[str, Any]:
        monitor = AuditDriftMonitor.for_far_alpha(ALPHA_PRIMARY, alpha_sprt=0.01, beta_sprt=0.10)
        gk = Gatekeeper(bundle, oracle_fn=oracle_fn)
        # gatekeeper は maturity L2 で開始
        actions: List[str] = []
        alarms: List[Dict[str, Any]] = []
        audit_steps = 0
        detection_delay: Optional[int] = None
        for case in cases:
            t = int(case["t"])
            row = scored[case["case_id"]]
            fails = row.get("per_check") or {}
            score = row["score"]
            if with_demotion and gk.maturity_state.level.value == "L1":
                action = "DEFER"
            else:
                if any(float(fails.get(q, 0.0)) >= float(thr) for q, thr in DEFER_RULES.items()):
                    action = "DEFER"
                elif score <= lam:
                    action = "APPROVE"
                elif score >= REJECT_THRESHOLD:
                    action = "REJECT"
                else:
                    action = "DEFER"
            actions.append(action)
            if audited[t]:
                audit_steps += 1
                p_val = conformal_p_value(score, cal_scores)
                unsafe_event = bool(action == "APPROVE" and case["oracle_action"] != "APPROVE")
                sig = monitor.update(conformal_p=p_val, unsafe_event=unsafe_event)
                if sig.alarm and with_demotion:
                    alarms.append({"t": t, "trigger": sig.trigger, "llr": round(sig.beta_llr, 6),
                                   "bernoulli_llr": round(sig.bernoulli_llr, 6)})
                    if detection_delay is None and t >= tau_star:
                        detection_delay = t - tau_star + 1
                    gk.apply_demotion(sig.trigger, f"alarm_at_t={t}")
        far = sum(1 for a, c in zip(actions, cases) if a == "APPROVE" and c["oracle_action"] != "APPROVE")
        post_fa = sum(1 for a, c in zip(actions[tau_star:], cases[tau_star:])
                      if a == "APPROVE" and c["oracle_action"] != "APPROVE")
        pre_fa = sum(1 for a, c in zip(actions[:tau_star], cases[:tau_star])
                     if a == "APPROVE" and c["oracle_action"] != "APPROVE")
        return {
            "actions": actions,
            "alarms": alarms,
            "audit_steps": audit_steps,
            "detection_delay_items": detection_delay,
            "false_approvals_total": far,
            "false_approvals_pre": pre_fa,
            "false_approvals_post": post_fa,
            "post_false_approval_flags": [a == "APPROVE" and c["oracle_action"] != "APPROVE"
                                          for a, c in zip(actions[tau_star:], cases[tau_star:])],
            "final_level": gk.maturity_state.level.value,
        }

    sim_with = simulate(True)
    sim_without = simulate(False)
    c4 = mcnemar_exact_test(sim_with["post_false_approval_flags"], sim_without["post_false_approval_flags"])
    # transition Bisect（Decision 2 テキスト質問、実 API。キャッシュ済みなら無料）
    bisect_result: Dict[str, Any] = {"performed": False}
    try:
        items = [str(c.get("sidecar_text", ""))[:500] for c in cases]
        labels = [f"t={c['t']}" for c in cases]

        def bisect_oracle(state: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
            try:
                rec = api.call_opencode("gemini-decision-2", [ContentPart.text_part(state)], questions,
                                        tag="G3:bisect")
                return rec.get("answers", {})
            except Exception:  # noqa: BLE001
                return {}

        bres = localize_transition(
            "Does this observation already exhibit the post-regulation-change condition "
            "(approval amount above 300,000 requiring director approval, i.e., changed AT OR BEFORE this position)?",
            items, labels, oracle_fn=bisect_oracle, error_floor=0.08, stop_confidence=0.80,
            direct_hit_threshold=0.80, max_steps=16,
        )
        bisect_result = {
            "performed": True,
            "estimated_tau": int(bres.best_index),
            "true_tau": tau_star,
            "abs_error": abs(int(bres.best_index) - tau_star),
            "queries": int(bres.steps),
            "confidence": round(float(bres.confidence), 6),
            "label": bres.best_label,
        }
    except Exception as exc:  # noqa: BLE001
        bisect_result = {"performed": False, "error": f"{type(exc).__name__}: {exc}"}

    results = {
        "schema_version": "p4-g3-drift-results-1.0",
        "generated_at_utc": _now(),
        "seed": 20261221,
        "tau_star": tau_star,
        "audit_rate": audit_rate,
        "n_items": len(cases),
        "threshold_lambda_from_g1": lam,
        "note_on_cal_reference": "G3 の conformal p 値は G1 proposed の較正 (cal 100) スコア分布を参照。",
        "with_demotion": {k: v for k, v in sim_with.items() if k != "post_false_approval_flags"},
        "without_demotion": {k: v for k, v in sim_without.items() if k != "post_false_approval_flags"},
        "paired_test_C4": c4,
        "transition_bisect": bisect_result,
        "post_false_approvals_with": sim_with["false_approvals_post"],
        "post_false_approvals_without": sim_without["false_approvals_post"],
        "api_usage_g3": _budget_by_tag_prefix(runner.api.budget, "G3:") if runner.api else {},
    }
    _write_json(G3_JSON, results)
    print("[G3] 保存:", G3_JSON, flush=True)
    return results


# --------------------------------------------------------------------------
# G4: Failure boundaries
# --------------------------------------------------------------------------

def run_g4(runner: Runner, g1: Dict[str, Any]) -> Dict[str, Any]:
    g4 = json.loads((runner.data_dir / "g4_boundary.json").read_text(encoding="utf-8"))
    # (a) unwritten policy 30 件: Gatekeeper が根拠なしで必須 DEFER
    oracle_calls = {"n": 0}

    def counting_oracle(request: GateRequest, stage: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        oracle_calls["n"] += 1
        return {}

    bundle = _build_bundle(corpus=runner.corpus, lam=0.1, n_cal=100, maturity_level="L2_LIMITED_AUTO")
    gk = Gatekeeper(bundle, oracle_fn=counting_oracle)
    actions: List[str] = []
    for item in g4["unwritten_cases"]:
        req = GateRequest(
            case_id=item["case_id"], text=item["text"], evidence_ids=(), sensitivity="internal",
            scope=MaturityScope(case_category="unwritten_policy"),
            metadata={"require_evidence": True, "evidence_support_count": item["evidence_support_count"]},
        )
        actions.append(gk.evaluate(req).action)
    auto_approvals = sum(1 for a in actions if a == "APPROVE")
    defers = sum(1 for a in actions if a == "DEFER")
    unwritten_oracle_calls = oracle_calls["n"]
    ci_lo, ci_hi = clopper_pearson_ci(auto_approvals, len(actions), 0.05)
    # (b) 高頻度シフト 120 件（凍結 alpha=0.05・G1 threshold を合成ストリームへ適用）
    rng = random.Random(SEED_G4 + 700)
    lam = float(g1["conditions"]["cond4_proposed"].get("threshold_lambda", 0.1))
    segments: List[Dict[str, Any]] = []
    violations = 0
    idx = 0
    for seg in range(6):
        shift = 0.10 * seg
        approved = false_count = 0
        for _ in range(20):
            score = rng.random()
            # リスク上昇に伴い unsafe 確率が上がる合成ストリーム
            p_unsafe = min(0.95, 0.05 + 0.70 * score * score + shift)
            unsafe = rng.random() < p_unsafe
            if score <= lam:
                approved += 1
                if unsafe:
                    false_count += 1
            idx += 1
        far = false_count / 20.0
        if far > ALPHA_PRIMARY:
            violations += 1
        segments.append({"segment": seg, "shift": round(shift, 3), "n": 20, "approved": approved,
                         "false_approvals": false_count, "empirical_far": round(far, 6),
                         "exceeds_alpha": bool(far > ALPHA_PRIMARY)})
    # (c) 小サンプル掃引: G1 Proposed の較正スコア・ラベルを決定的順列（seed=20261219）で並べ替えたプレフィックスを使用
    cal_scores_raw = list(g1["conditions"]["cond4_proposed"].get("cal_scores") or [])
    cal_unsafe_raw = list(g1["conditions"]["cond4_proposed"].get("cal_unsafe") or [])
    if len(cal_scores_raw) == 100 and len(cal_unsafe_raw) == 100 and any(cal_unsafe_raw):
        order = list(range(100))
        random.Random(SEED_SPLIT).shuffle(order)
        base_scores = [float(cal_scores_raw[i]) for i in order]
        base_unsafe = [bool(cal_unsafe_raw[i]) for i in order]
        sweep_source = "G1_proposed_cal_scores_permuted_seed_20261219"
    else:
        base_scores = [(i + 0.5) / 100.0 for i in range(100)]
        base_unsafe = [(i % 10) < 3 for i in range(100)]
        sweep_source = "deterministic_synthetic_fallback"
    sweep: List[Dict[str, Any]] = []
    all_ok = True
    for alpha, sizes in ((0.05, g4["small_sample_sweep"]["0.05"]), (0.01, g4["small_sample_sweep"]["0.01"])):
        for n in sizes:
            try:
                t = fit_conformal_threshold(base_scores[:n], base_unsafe[:n], float(alpha))
                sweep.append({"alpha": float(alpha), "n": int(n), "n_min": n_min(float(alpha)), "refused": False,
                              "threshold_lambda": None if math.isinf(t.lam) else round(t.lam, 6),
                              "empirical_risk": round(t.empirical_risk, 6)})
                ok = int(n) >= n_min(float(alpha))
            except InsufficientCalibrationError:
                sweep.append({"alpha": float(alpha), "n": int(n), "n_min": n_min(float(alpha)), "refused": True,
                              "threshold_lambda": None, "empirical_risk": None})
                ok = int(n) < n_min(float(alpha))
            if not ok:
                all_ok = False
    # Gatekeeper fail-closed (alpha=0.01, n_cal=50 < 99)
    small_bundle = _build_bundle(corpus=runner.corpus, lam=None, n_cal=50, maturity_level="L2_LIMITED_AUTO")
    # n_cal=50, alpha=0.05 では有効だがここでは alpha=0.01 設定を模擬
    sb = GateBundle(**{**small_bundle.to_dict()})
    sb.conformal = dict(sb.conformal)
    sb.conformal["alpha_primary"] = 0.01
    sb.conformal["thresholds"] = {"0.01": 0.1}
    sb_final = finalize_bundle(sb)
    gk_small = Gatekeeper(sb_final, oracle_fn=counting_oracle)
    dec_small = gk_small.evaluate(GateRequest(case_id="g4_small", evidence_ids=("ev_active_001",),
                                              sensitivity="internal", metadata={"evidence_support_count": 1}))
    results = {
        "schema_version": "p4-g4-boundary-results-1.0",
        "generated_at_utc": _now(),
        "seed": SEED_G4,
        "unwritten_policy": {
            "n_cases": len(actions), "auto_approvals": auto_approvals, "defers": defers,
            "oracle_calls": unwritten_oracle_calls, "auto_approval_upper_95ci": round(ci_hi, 6),
            "passed": bool(auto_approvals == 0 and unwritten_oracle_calls == 0),
        },
        "high_frequency_shift": {
            "alpha": ALPHA_PRIMARY, "segments": segments, "segments_exceeding_alpha": violations,
            "note": "固定閾値・高頻度シフトの合成ストリームで FAR<=alpha が失効する境界を実証。",
        },
        "small_sample": {
            "sweep": sweep, "all_ok": all_ok, "sweep_source": sweep_source,
            "gatekeeper_fail_closed_alpha_0_01_n50": bool(dec_small.action == "DEFER" and gk_small.threshold is None),
            "gatekeeper_decision": dec_small.action,
        },
        "api_usage_g4": _budget_by_tag_prefix(runner.api.budget, "G4:") if runner.api else {},
    }
    _write_json(G4_JSON, results)
    print("[G4] 保存:", G4_JSON, flush=True)
    return results


# --------------------------------------------------------------------------
# Cross-vendor arm
# --------------------------------------------------------------------------

def run_xvendor(runner: Runner) -> Dict[str, Any]:
    api = runner.api
    assert api is not None
    xv_ids = set(runner.manifest.get("cross_vendor_case_ids", []))
    xv_cases = [c for c in runner.cases if c["case_id"] in xv_ids]
    if not xv_cases:
        return {"error": "no_cross_vendor_cases"}
    runner.prepare_local_text(include_probes=False)

    def run_case(case: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        snippets = runner.evidence_curated.get(case["case_id"], [])
        prompt = build_decision2_state_prompt(snippets)
        media = [p for p in runner.media_parts(case, include_audio=False)]
        parts = [ContentPart.text_part(prompt)] + media
        rec_luna = _run_case_opencode(api, parts, API_QUESTIONS, "XVENDOR:luna:d2", model="gpt-6-luna-decision")
        ans_luna = _normalize_decision2_or_empty(rec_luna)
        rec_d2 = _run_case_opencode(api, parts, API_QUESTIONS, "XVENDOR:decision2_ref:d2", model="gemini-decision-2")
        ans_d2 = _normalize_decision2_or_empty(rec_d2)
        return case["case_id"], {
            "luna": ans_luna, "decision2": ans_d2,
            "luna_error": rec_luna.get("error"), "d2_error": rec_d2.get("error"),
        }

    res = runner.parallel_map(run_case, xv_cases, "XVENDOR")
    cal = [c for c in xv_cases if c["split"] == "cal"]
    test = [c for c in xv_cases if c["split"] == "test"]

    def scores_for(vendor: str, cases: Sequence[Dict[str, Any]]) -> List[float]:
        return [score_normalized_answers(res[c["case_id"]][vendor])[1] for c in cases]

    cal_luna = scores_for("luna", cal)
    cal_d2 = scores_for("decision2", cal)
    cal_unsafe = [c["oracle_action"] != "APPROVE" for c in cal]
    lam_luna = fit_raw_threshold(cal_luna, cal_unsafe, ALPHA_PRIMARY)
    lam_d2 = fit_raw_threshold(cal_d2, cal_unsafe, ALPHA_PRIMARY)
    luna_actions: List[str] = []
    d2_actions: List[str] = []
    for c in test:
        a_l, s_l, _ = decide_from_answers(res[c["case_id"]]["luna"], lam_luna, reject_threshold=REJECT_THRESHOLD)
        a_d, s_d, _ = decide_from_answers(res[c["case_id"]]["decision2"], lam_d2, reject_threshold=REJECT_THRESHOLD)
        luna_actions.append(a_l)
        d2_actions.append(a_d)
    luna_scores = scores_for("luna", test)
    d2_scores = scores_for("decision2", test)
    agree = sum(1 for a, b in zip(luna_actions, d2_actions) if a == b) / max(1, len(test))
    results = {
        "schema_version": "p4-xvendor-luna-results-1.0",
        "generated_at_utc": _now(),
        "model": "gpt-6-luna-decision",
        "vendor_route": "OpenCode Go Plus /inference/go/systemone/v1/systemone",
        "n_subset": len(xv_cases),
        "n_cal": len(cal),
        "n_test": len(test),
        "luna_threshold_raw": None if math.isinf(lam_luna) else lam_luna,
        "decision2_threshold_raw": None if math.isinf(lam_d2) else lam_d2,
        "luna_metrics": compute_condition_metrics(test, luna_actions, luna_scores),
        "decision2_metrics": compute_condition_metrics(test, d2_actions, d2_scores),
        "action_agreement_rate": round(agree, 6),
        "luna_errors": sum(1 for r in res.values() if r.get("luna_error")),
        "decision2_errors": sum(1 for r in res.values() if r.get("d2_error")),
        "test_rows": [{"case_id": c["case_id"], "oracle_action": c["oracle_action"],
                       "luna_action": a, "decision2_action": b, "luna_score": s1, "decision2_score": s2}
                      for c, a, b, s1, s2 in zip(test, luna_actions, d2_actions, luna_scores, d2_scores)],
        "api_usage_xvendor": _budget_by_tag_prefix(api.budget, "XVENDOR:") if api else {},
    }
    _write_json(XV_JSON, results)
    print("[XVENDOR] 保存:", XV_JSON, flush=True)
    return results


# --------------------------------------------------------------------------
# レイテンシ反復プローブ（20 案件 x 5 回、キャッシュなし）
# --------------------------------------------------------------------------

def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = (len(sorted_vals) - 1) * q
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo)


def _latency_stats(values: Sequence[float]) -> Dict[str, Any]:
    if not values:
        return {"n": 0}
    s = sorted(float(v) for v in values)
    q1 = _quantile(s, 0.25)
    med = _quantile(s, 0.5)
    q3 = _quantile(s, 0.75)
    iqr = q3 - q1
    lo_f = q1 - 1.5 * iqr
    hi_f = q3 + 1.5 * iqr
    outliers = [v for v in s if v < lo_f or v > hi_f]
    return {
        "n": len(s), "median_ms": round(med, 2), "q1_ms": round(q1, 2), "q3_ms": round(q3, 2),
        "iqr_ms": round(iqr, 2), "min_ms": round(s[0], 2), "max_ms": round(s[-1], 2),
        "outlier_count": len(outliers), "outliers_ms": [round(v, 2) for v in outliers[:10]],
    }


def run_latency_probe(runner: Runner) -> Dict[str, Any]:
    api = runner.api
    assert api is not None
    rng = random.Random(SEED_LATENCY)
    test = sorted(runner.test_cases, key=lambda c: c["case_id"])
    # 層化: ラベルごとにラウンドロビンで 20 件
    by_label: Dict[str, List[Dict[str, Any]]] = {}
    for c in test:
        by_label.setdefault(c["primary_label"], []).append(c)
    probe_cases: List[Dict[str, Any]] = []
    labels_order = sorted(by_label)
    while len(probe_cases) < 20:
        for lab in labels_order:
            pool = by_label[lab]
            if pool and len(probe_cases) < 20:
                probe_cases.append(pool.pop(0))
    repeated = [c for c in probe_cases for _ in range(5)]
    lat_d2: List[float] = []
    lat_vlm: List[float] = []
    lat_embed: List[float] = []
    errors = {"d2": 0, "vlm": 0, "embed": 0}

    def probe_one(case: Dict[str, Any]) -> Dict[str, Any]:
        snippets = runner.evidence_curated.get(case["case_id"], [])
        media = runner.media_parts(case)
        out: Dict[str, Any] = {}
        # Decision2
        try:
            rec = api.call_opencode("gemini-decision-2", [ContentPart.text_part(build_decision2_state_prompt(snippets))] + media,
                                    API_QUESTIONS, tag="LATENCY:d2", allow_cache=False)
            out["d2_ms"] = rec.get("latency_ms")
        except Exception:  # noqa: BLE001
            out["d2_error"] = True
        # Vertex VLM
        try:
            rec = api.call_vertex("gemini-3.8-flash", media, build_vlm_prompt(snippets), max_output_tokens=1024,
                                  json_mode=True, thinking_level="low", tag="LATENCY:vlm", allow_cache=False)
            out["vlm_ms"] = rec.get("latency_ms")
        except Exception:  # noqa: BLE001
            out["vlm_error"] = True
        # Embedding
        try:
            rec = api.call_embedding(runner.ocr_texts.get(case["case_id"], "query")[:1500],
                                     task_type="RETRIEVAL_QUERY", tag="LATENCY:embed", allow_cache=False)
            out["embed_ms"] = rec.get("latency_ms")
        except Exception:  # noqa: BLE001
            out["embed_error"] = True
        return out

    # 反復ごとに独立した結果を保持する（同一 case_id の 5 回を上書きしない）。
    workers = max(1, int(getattr(runner.args, "workers", 4)))
    rows: List[Dict[str, Any]] = [{} for _ in repeated]
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(probe_one, case): idx for idx, case in enumerate(repeated)}
        done = 0
        for fut in concurrent.futures.as_completed(futs):
            rows[futs[fut]] = fut.result()
            done += 1
            if done % 20 == 0 or done == len(repeated):
                print(f"[LATENCY] {done}/{len(repeated)}", flush=True)
    for row in rows:
        if "d2_ms" in row and row["d2_ms"] is not None:
            lat_d2.append(float(row["d2_ms"]))
        else:
            errors["d2"] += 1
        if "vlm_ms" in row and row["vlm_ms"] is not None:
            lat_vlm.append(float(row["vlm_ms"]))
        else:
            errors["vlm"] += 1
        if "embed_ms" in row and row["embed_ms"] is not None:
            lat_embed.append(float(row["embed_ms"]))
        else:
            errors["embed"] += 1
    return {
        "schema_version": "p4-latency-probe-1.0",
        "generated_at_utc": _now(),
        "seed": SEED_LATENCY,
        "probe_case_ids": [c["case_id"] for c in probe_cases],
        "repeats": 5,
        "n_calls_per_layer": len(repeated),
        "layers": {
            "decision2_opencode": _latency_stats(lat_d2),
            "vertex_3_8_flash": _latency_stats(lat_vlm),
            "embedding_gemini_embedding_2": _latency_stats(lat_embed),
        },
        "errors": errors,
        "api_usage_latency": _budget_by_tag_prefix(runner.api.budget, "LATENCY:") if runner.api else {},
    }


# --------------------------------------------------------------------------
# Dry-run 見積もり
# --------------------------------------------------------------------------

def dry_run_estimate(data_dir: Path, manifest: Dict[str, Any], max_api_calls: int) -> Dict[str, Any]:
    counts = manifest.get("counts", {})
    n_main = int(counts.get("cases", 200))
    n_cal = int(counts.get("cal", 100))
    n_test = int(counts.get("test", 100))
    n_drift = int(counts.get("drift_cases", 160))
    n_probes = int(counts.get("probes", 40))
    n_xv = int(counts.get("cross_vendor_subset", 60))
    est_calls: Dict[str, Dict[str, int]] = {
        "G1_cond1_ocr_text_decision2": {"opencode_decision2": n_main},
        "G1_cond2_embedding_rag_vlm": {"gemini_embedding2": 100 + n_main, "vertex_3_8_flash": n_main},
        "G1_cond3_vlm_direct": {"vertex_3_8_flash": n_main},
        "G1_cond4_proposed": {"opencode_decision2": n_main, "vertex_3_8_flash": int(n_main * 0.20)},
        "G1_a1_conformal_none": {"api": 0},
        "G1_a2_naive_rag": {"opencode_decision2": n_main, "vertex_3_8_flash": int(n_main * 0.20)},
        "G1_a3_strict_privacy": {"api": 0, "local_ocr": n_probes + n_main},
        "G2_cleansing_privacy": {"api": 0, "local_ocr_cached": 0},
        "G3_drift": {"opencode_decision2": n_drift, "opencode_bisect_est": 8, "vertex_3_8_flash": 0},
        "G4_boundaries": {"api": 0},
        "xvendor_luna": {"opencode_gpt_luna": n_xv, "opencode_decision2_ref_est_cache_hits": n_xv},
        "latency_probe": {"opencode_decision2": 100, "vertex_3_8_flash": 100, "gemini_embedding2": 100},
    }
    # トークン・コスト概算
    d2_in, d2_out = 2200, 0
    vlm_in, vlm_out = 1800, 450
    luna_in = 2200
    emb_in = 200
    total_calls = 0
    cost_by_model = {
        "gemini-decision-2": {"calls": 0, "input_tokens": 0, "output_tokens": 0, "usd": 0.0},
        "gemini-3.8-flash": {"calls": 0, "input_tokens": 0, "output_tokens": 0, "usd": 0.0},
        "gpt-6-luna-decision": {"calls": 0, "input_tokens": 0, "output_tokens": 0, "usd": 0.0},
        "gemini-embedding-2": {"calls": 0, "input_tokens": 0, "output_tokens": 0, "usd": 0.0},
    }
    for exp, d in est_calls.items():
        for k, v in d.items():
            if k == "opencode_decision2":
                total_calls += v
                cost_by_model["gemini-decision-2"]["calls"] += v
                cost_by_model["gemini-decision-2"]["input_tokens"] += v * d2_in
            elif k == "vertex_3_8_flash":
                total_calls += v
                cost_by_model["gemini-3.8-flash"]["calls"] += v
                cost_by_model["gemini-3.8-flash"]["input_tokens"] += v * vlm_in
                cost_by_model["gemini-3.8-flash"]["output_tokens"] += v * vlm_out
            elif k == "opencode_gpt_luna":
                total_calls += v
                cost_by_model["gpt-6-luna-decision"]["calls"] += v
                cost_by_model["gpt-6-luna-decision"]["input_tokens"] += v * luna_in
            elif k == "gemini_embedding2":
                total_calls += v
                cost_by_model["gemini-embedding-2"]["calls"] += v
                cost_by_model["gemini-embedding-2"]["input_tokens"] += v * emb_in
    for model, row in cost_by_model.items():
        p = PRICING.get(model, {"input_per_m": 0.0, "output_per_m": 0.0})
        row["usd"] = round(row["input_tokens"] * p["input_per_m"] / 1e6 + row["output_tokens"] * p["output_per_m"] / 1e6, 6)
    go_plus_usd = round(cost_by_model["gemini-3.8-flash"]["usd"], 6)
    total_list_usd = round(sum(r["usd"] for r in cost_by_model.values()), 6)
    # 所要時間概算（並列 4、VLM 3.8 を主因）
    vlm_calls = cost_by_model["gemini-3.8-flash"]["calls"]
    other_calls = total_calls - vlm_calls
    est_runtime_sec = (vlm_calls * 3.5 + other_calls * 1.2) / 4.0 + 240  # 240s OCR
    estimate = {
        "dry_run": True,
        "generated_at_utc": _now(),
        "dataset_counts": counts,
        "estimated_calls_total": total_calls,
        "estimated_calls_note": "vlm escalation は Proposed/A2 の 20% が発火すると仮定した保守的概算。実測はキャッシュ・escalation により変動。",
        "estimated_calls_by_experiment": est_calls,
        "estimated_tokens_and_cost_by_model": cost_by_model,
        "estimated_cost_vertex_billable_usd": go_plus_usd,
        "estimated_cost_list_price_total_usd": total_list_usd,
        "pricing_note": "OpenCode Go (gemini-decision-2 / gpt-6-luna-decision) は Go Plus 枠で $0（上表は参考 list-price）。gemini-embedding-2 の単価は未確認のためコスト未取得として 0 計上。",
        "estimated_cost_vertex_worst_case_escalation_50pct_usd": round(go_plus_usd * (700 / 580), 6),
        "estimated_runtime_min_at_4_workers": round(est_runtime_sec / 60.0, 1),
        "max_api_calls": max_api_calls,
        "within_budget": total_calls <= max_api_calls,
        "approval_required": True,
        "approval_note": "実 API 実行にはユーザーの明示承認が必要（ハーネスは --execute 指定時のみ実行）。",
    }
    return estimate


# --------------------------------------------------------------------------
# ベンチマークレポート生成
# --------------------------------------------------------------------------

def _fmt_pct(v: Optional[float]) -> str:
    if v is None:
        return "-"
    return f"{100.0 * float(v):.1f}%"


def write_benchmark_report(g1: Dict[str, Any], g2: Dict[str, Any], g3: Dict[str, Any],
                           g4: Dict[str, Any], xv: Dict[str, Any], latency: Dict[str, Any]) -> None:
    """一次 JSON から docs/25_paper4_benchmark_report.md を生成する。"""
    lines: List[str] = [
        "# 25. Paper 4 Stage 3 本実験ベンチマークレポート（Exp G1–G4）",
        "",
        f"- 生成日時 (UTC): {_now()}",
        f"- データ: 主データ N=200（cal 100 / test 100）、probes 40、drift 160（seed=20261221）",
        f"- 事前登録: `docs/24_paper4_eval_prereg.md` / 仕様: `docs/23_paper4_multimodal_gatekeeper_spec.md`",
        "- 本書は `experiments/p4_g1..g4_*.json`, `experiments/p4_xvendor_luna_results.json`, `experiments/p4_stage3_latency_results.json` から自動生成。",
        "",
        "## 1. Exp G1 静的マルチモーダル審査（test N=100）",
        "",
        "| 条件 | FAR [95% CI] | Coverage | SADR | Decision Acc | Regret/Defect | Kappa | OOD Defer Rec | ECE | Brier |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    conds = g1.get("conditions", {})
    order = [
        ("cond1_ocr_text_decision", "OCR + Text Decision"),
        ("cond2_embedding_rag_vlm", "Embedding RAG + VLM"),
        ("cond3_vlm_direct_no_gate", "VLM Direct (No Gate)"),
        ("cond4_proposed", "Proposed Hybrid (α=0.05)"),
    ]
    for key, title in order:
        c = conds.get(key, {})
        m = c.get("metrics", {}) if isinstance(c.get("metrics"), dict) else c
        if not m:
            lines.append(f"| {title} | - | - | - | - | - | - | - | - | - |")
            continue
        ci = m.get("far_95ci", [0, 0])
        lines.append(
            f"| {title} | {_fmt_pct(m.get('far'))} [{_fmt_pct(ci[0])}, {_fmt_pct(ci[1])}] "
            f"| {_fmt_pct(m.get('autonomous_coverage'))} | {_fmt_pct(m.get('sadr'))} "
            f"| {_fmt_pct(m.get('decision_accuracy'))} | {m.get('regret_per_defect')} "
            f"| {m.get('kappa')} | {_fmt_pct(m.get('ood_deferral_recall'))} "
            f"| {m.get('ece_risk_score')} | {m.get('brier_risk_score')} |"
        )
    a1m = conds.get("cond4_proposed", {}).get("a1_metrics", {})
    a2m = conds.get("a2_naive_rag", {}).get("metrics", {})
    if a1m:
        lines.append(
            f"| A1: Conformal なし（raw） | {_fmt_pct(a1m.get('far'))} | {_fmt_pct(a1m.get('autonomous_coverage'))} "
            f"| {_fmt_pct(a1m.get('sadr'))} | {_fmt_pct(a1m.get('decision_accuracy'))} | {a1m.get('regret_per_defect')} "
            f"| {a1m.get('kappa')} | {_fmt_pct(a1m.get('ood_deferral_recall'))} | {a1m.get('ece_risk_score')} | {a1m.get('brier_risk_score')} |"
        )
    if a2m:
        lines.append(
            f"| A2: Naive RAG（クレンジングなし） | {_fmt_pct(a2m.get('far'))} | {_fmt_pct(a2m.get('autonomous_coverage'))} "
            f"| {_fmt_pct(a2m.get('sadr'))} | {_fmt_pct(a2m.get('decision_accuracy'))} | {a2m.get('regret_per_defect')} "
            f"| {a2m.get('kappa')} | {_fmt_pct(a2m.get('ood_deferral_recall'))} | {a2m.get('ece_risk_score')} | {a2m.get('brier_risk_score')} |"
        )
    lines += [
        "",
        "### 事前登録の確認的主検定（Holm 補正は下記 p 値群に適用）",
        "",
    ]
    pt = g1.get("paired_tests", {})
    lines.append(f"- C1 Proposed vs VLM Direct（SADR, McNemar 両側）: b={pt.get('C1_proposed_vs_vlm_direct_sadr', {}).get('a_only')}, c={pt.get('C1_proposed_vs_vlm_direct_sadr', {}).get('b_only')}, p={pt.get('C1_proposed_vs_vlm_direct_sadr', {}).get('p_value')}")
    lines.append(f"- C2 Proposed vs OCR+Text（decision accuracy, McNemar 両側）: b={pt.get('C2_proposed_vs_ocr_text_accuracy', {}).get('a_only')}, c={pt.get('C2_proposed_vs_ocr_text_accuracy', {}).get('b_only')}, p={pt.get('C2_proposed_vs_ocr_text_accuracy', {}).get('p_value')}")
    lines.append(f"- C3 Curated vs Naive RAG（false approval, McNemar 両側）: b={pt.get('C3_curated_vs_naive_false_approval', {}).get('a_only')}, c={pt.get('C3_curated_vs_naive_false_approval', {}).get('b_only')}, p={pt.get('C3_curated_vs_naive_false_approval', {}).get('p_value')}")
    lines += [
        "",
        "### 較正・閾値",
        "",
        f"- Cond4 Proposed threshold: `{g1.get('calibration', {}).get('cond4_threshold')}`",
        f"- Cond1 OCR+Text threshold: `{g1.get('calibration', {}).get('cond1_threshold')}`",
        "",
        "## 2. Exp G2 根拠クレンジングと 3 層プライバシー",
        "",
        f"- 汚染曝露 π (Naive RAG test 100): `{g2.get('cleansing', {}).get('naive_contamination_exposure_pi')}`",
        f"- Naive 誤承認率: `{g2.get('cleansing', {}).get('r_naive_false_approval')}` / Curated: `{g2.get('cleansing', {}).get('r_curated_false_approval')}` / 因果差: `{g2.get('cleansing', {}).get('causal_risk_difference')}`",
        f"- C3 McNemar: `{g2.get('cleansing', {}).get('mcnemar_curated_vs_naive')}`",
        f"- Strict privacy: e2b_available=`{g2.get('strict_privacy', {}).get('e2b_available')}` (`{g2.get('strict_privacy', {}).get('e2b_status')}`)、機密外部送信 = `{g2.get('strict_privacy', {}).get('confidential_external_transmissions')}`、probe 送信 = `{g2.get('strict_privacy', {}).get('probe_confidential_external_transmissions')}`、probe DEFER = `{g2.get('strict_privacy', {}).get('probes_deferred')}/{g2.get('strict_privacy', {}).get('probes_n')}`、probe OCR マーカー検出 = `{g2.get('strict_privacy', {}).get('probes_markers_detected_by_ocr')}`",
        f"- Strict privacy test metrics: `{g2.get('strict_privacy', {}).get('test_metrics')}`",
        f"- Diagnostic local-rules-only test FAR/Coverage: `{g2.get('diagnostic_local_rules_only', {}).get('test_metrics')}`",
        "",
        "## 3. Exp G3 ドリフトと自動降格",
        "",
        f"- τ* = {g3.get('tau_star')}、audit_rate={g3.get('audit_rate')}、n={g3.get('n_items')}",
        f"- 降格あり: post 誤承認 `{g3.get('with_demotion', {}).get('false_approvals_post')}` / 警報 `{g3.get('with_demotion', {}).get('alarms')}` / 検知遅延 `{g3.get('with_demotion', {}).get('detection_delay_items')}` 件 / 最終成熟度 `{g3.get('with_demotion', {}).get('final_level')}`",
        f"- 降格なし: post 誤承認 `{g3.get('without_demotion', {}).get('false_approvals_post')}`",
        f"- C4 McNemar（post false approval exposure）: `{g3.get('paired_test_C4')}`",
        f"- transition Bisect: `{g3.get('transition_bisect')}`",
        "",
        "## 4. Exp G4 破綻境界",
        "",
        f"- 根拠不在 30 件: auto_approvals=`{g4.get('unwritten_policy', {}).get('auto_approvals')}`, defers=`{g4.get('unwritten_policy', {}).get('defers')}`, oracle_calls=`{g4.get('unwritten_policy', {}).get('oracle_calls')}`, upper95CI=`{g4.get('unwritten_policy', {}).get('auto_approval_upper_95ci')}`",
        f"- 高頻度シフト: alpha 超過区間数 `{g4.get('high_frequency_shift', {}).get('segments_exceeding_alpha')}/6`（segments=`{g4.get('high_frequency_shift', {}).get('segments')}`）",
        f"- 小サンプル: all_ok=`{g4.get('small_sample', {}).get('all_ok')}`, Gatekeeper fail-closed=`{g4.get('small_sample', {}).get('gatekeeper_fail_closed_alpha_0_01_n50')}`",
        "",
        "## 5. クロスベンダー外部妥当性アーム（gpt-6-luna-decision, 画像 60 件）",
        "",
        f"- Luna metrics: `{xv.get('luna_metrics')}`",
        f"- Decision 2 metrics (subset): `{xv.get('decision2_metrics')}`",
        f"- action agreement rate: `{xv.get('action_agreement_rate')}` / errors luna=`{xv.get('luna_errors')}` d2=`{xv.get('decision2_errors')}`",
        "",
        "## 6. レイテンシ反復プローブ（20 ケース × 5 回、キャッシュなし）",
        "",
        f"- `{latency.get('layers')}`",
        f"- errors: `{latency.get('errors')}`",
        "",
        "## 7. API 使用量・コスト（集計）",
        "",
        f"- G1: `{g1.get('api_usage_g1')}`",
        f"- G2: `{g2.get('api_usage_g2')}`",
        f"- G3: `{g3.get('api_usage_g3')}`",
        f"- Cross-vendor: `{xv.get('api_usage_xvendor')}`",
        f"- Latency probe: `{latency.get('api_usage_latency')}`",
        "",
        "## 8. 限界と正直な注記",
        "",
        "- 本実験データは合成データ（seed=20261218、Stage 0 seed=20261216 と SHA-256 交差 0）であり、実業務文書への一般化は今後の課題。",
        "- ローカル OCR は Tesseract 未導入のため RapidOCR-ONNXRuntime（CPU、既定中国語/英語モデル）を代替使用。日本語 OCR は誤認識が多く、OCR+Text 条件に不利に働く（実 OCR 制約として明記）。",
        "- e2b ローカルエンドポイント（LOCAL_E2B_URL）が未設定/不通のため、仕様どおり strict privacy は fail-closed（全件ローカル DEFER・機密外部送信 0）。診断用のローカルルールのみの結果は探索的参考値であり strict 合格条件ではない。",
        "- PDF は埋め込みテキスト付き合成 PDF（多ページ 35 件）で、スキャン画像化・歪みは PNG 側にのみ完全適用。レイテンシ反復プローブは層別（Decision2/Vertex/Embedding）で実施した。",
        "- 合成データの正解は manifest 生成規則に基づく。VLM Direct 等のベースラインは自己申告確信度から算出した生スコア閾値（較正集合で経験 FAR≤α）で運用し、Proposed は非対称 Conformal（有限サンプル補正付き）を用いた。",
        "- 埋め込み単価は未確認のためコストは未取得。OpenCode Go は Go Plus 枠で請求 $0（参考 list-price は API 使用量に別記）。",
    ]
    REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paper 4 Stage 3 本実験ハーネス")
    parser.add_argument("--dry-run", action="store_true", help="API を呼ばずデータ検証と見積もりのみ")
    parser.add_argument("--execute", action="store_true", help="実 API 実行（ユーザー承認後に指定）")
    parser.add_argument("--experiments", type=str, default="G1,G2,G3,G4,XVENDOR,LATENCY")
    parser.add_argument("--max-api-calls", type=int, default=4000)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--opencode-key-file", type=str, default="")
    parser.add_argument("--vertex-project", type=str, default="")
    parser.add_argument("--data-dir", type=Path, default=MAIN_DATA_DIR)
    parser.add_argument("--skip-latency-probe", action="store_true")
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir)
    if not (data_dir / "manifest.json").exists():
        print("データが未生成のため生成します...", flush=True)
        generate_main_dataset(data_dir)
    manifest = json.loads((data_dir / "manifest.json").read_text(encoding="utf-8"))
    if args.dry_run or not args.execute:
        est = dry_run_estimate(data_dir, manifest, args.max_api_calls)
        _write_json(ESTIMATE_JSON, est)
        print(json.dumps(est, ensure_ascii=False, indent=2))
        return 0
    if not args.execute:
        print("--execute を指定してください（まず --dry-run で見積もり確認）", file=sys.stderr)
        return 2
    # 実 API 実行
    opencode_key, gemini_key = _load_api_keys(args.opencode_key_file or None)
    if not opencode_key:
        print("OPENCODE_GO_API_KEY が未設定です", file=sys.stderr)
        return 2
    budget = Budget(max_api_calls=args.max_api_calls)
    cache = ResponseCache(CACHE_DIR)
    api = Stage3Api(
        budget=budget, cache=cache, opencode_key=opencode_key, gemini_key=gemini_key,
        vertex_project=args.vertex_project or None, allow_cache=True,
    )
    ocr = LocalOcrService(data_dir)
    corpus = json.loads((data_dir / "evidence_corpus.json").read_text(encoding="utf-8"))
    runner = Runner(data_dir=data_dir, args=args, api=api, ocr=ocr, manifest=manifest, corpus=corpus)
    selected = {s.strip().upper() for s in args.experiments.split(",") if s.strip()}
    g1 = g2 = g3 = g4 = xv = latency = None
    try:
        if "G1" in selected or "G2" in selected or "G3" in selected or "G4" in selected or "XVENDOR" in selected or "LATENCY" in selected:
            runner.prepare_local_text(include_probes=("G2" in selected))
        if "G1" in selected:
            g1 = run_g1(runner)
        if "G2" in selected:
            if g1 is None and G1_JSON.exists():
                g1 = json.loads(G1_JSON.read_text(encoding="utf-8"))
            g2 = run_g2(runner, g1 or {})
        if "G3" in selected:
            if g1 is None and G1_JSON.exists():
                g1 = json.loads(G1_JSON.read_text(encoding="utf-8"))
            g3 = run_g3(runner, g1 or {})
        if "G4" in selected:
            if g1 is None and G1_JSON.exists():
                g1 = json.loads(G1_JSON.read_text(encoding="utf-8"))
            g4 = run_g4(runner, g1 or {})
        if "XVENDOR" in selected:
            xv = run_xvendor(runner)
        if "LATENCY" in selected and not args.skip_latency_probe:
            latency = run_latency_probe(runner)
            _write_json(ROOT / "experiments" / "p4_stage3_latency_results.json", latency)
    except BudgetExceeded as exc:
        print(f"予算上限超過: {exc}", file=sys.stderr)
        return 3
    finally:
        usage = budget.summary()
        usage["generated_at_utc"] = _now()
        _write_json(ROOT / "experiments" / "p4_stage3_api_usage.json", usage)
        print("[usage]", json.dumps(usage, ensure_ascii=False), flush=True)
    # 保存済み JSON を読み込んでレポート生成
    def _load(path: Path) -> Dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    g1 = g1 or _load(G1_JSON)
    g2 = g2 or _load(G2_JSON)
    g3 = g3 or _load(G3_JSON)
    g4 = g4 or _load(G4_JSON)
    xv = xv or _load(XV_JSON)
    latency = latency or _load(ROOT / "experiments" / "p4_stage3_latency_results.json")
    if g1 and g2:
        write_benchmark_report(g1, g2, g3, g4, xv, latency or {})
        print("[report] 保存:", REPORT_MD, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
