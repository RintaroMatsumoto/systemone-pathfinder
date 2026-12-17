# -*- coding: utf-8 -*-
"""Paper 5 v1.1 改訂実験ハーネス（R1–R4・Dry-run / Execute / Resume / 予算・監査管理）。

使い方:
    py experiments/exp_p5_v11_revision.py --dry-run
    py experiments/exp_p5_v11_revision.py --execute --max-api-calls 6000 --workers 6 --opencode-key-file <path>
    py experiments/exp_p5_v11_revision.py --resume --max-api-calls 6000 --workers 6 --opencode-key-file <path>

v1.0 一次データ（experiments/p5_v{1,2,3,4}_*.json）は読み取り専用であり、一切書き換えない。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from p5_main_media_generator import FOLDER_VIEWS  # noqa: E402
from p5_stage3_api import (  # noqa: E402
    EMBEDDING_MODEL,
    OPENCODE_BASE,
    PRICING,
    Budget,
    BudgetExceeded,
    LocalOcrService,
    MediaEmbeddingUnsupported,
    OpenCodeDecisionClient,
    ResponseCache,
    Stage3Api,
    clopper_pearson,
    cosine,
    cosine_centroid,
    holm_bonferroni,
    load_api_keys,
    paired_mcnemar,
    paired_wilcoxon,
    sanitize_error,
)
from systemone_pathfinder.client import ContentPart, SystemOneHttpClient, SystemOneResponse  # noqa: E402
from systemone_pathfinder.decision_filing import DecisionFiler, FolderTreeAdapter, FolderView  # noqa: E402
from systemone_pathfinder.decision_sort import SortItem  # noqa: E402
from systemone_pathfinder.sprt import SPRTMonitor  # noqa: E402
from systemone_pathfinder.tree_search import (  # noqa: E402
    DEFAULT_MEDIA_EXTENSIONS,
    FileSystemTreeAdapter,
    Pathfinder,
)

DATA_DIR = ROOT / "experiments" / "data" / "p5_v11"
V10_MAIN_DIR = ROOT / "experiments" / "data" / "p5_main"
CACHE_DIR = DATA_DIR / "cache_p5_v11"
ESTIMATE_JSON = ROOT / "experiments" / "p5_v11_estimate.json"
R1_JSON = ROOT / "experiments" / "p5_v11_r1_filing_results.json"
R2_JSON = ROOT / "experiments" / "p5_v11_r2_boundary2_results.json"
R3_JSON = ROOT / "experiments" / "p5_v11_r3_search_results.json"
R4_JSON = ROOT / "experiments" / "p5_v11_r4_xvendor_results.json"
STATS_JSON = ROOT / "experiments" / "p5_v11_stats_summary.json"
USAGE_JSON = ROOT / "experiments" / "p5_v11_api_usage.json"
AUDIT_JSON = ROOT / "experiments" / "p5_v11_cumulative_audit.json"
REPORT_MD = ROOT / "docs" / "30b_paper5_v11_benchmark_report.md"
LEAK_JSON = ROOT / "experiments" / "p5_v11_leak_check_results.json"

V10_JSON_FILES = {
    "p5_v1_search_results.json": "78ead9d5902aa6084c7400593a98583146c347a4825e099edf23d5cabb2ec3cb",
    "p5_v2_prerag_results.json": "48810da08566089cf227193f3d119d821305afa9ee401de7390697807e2ae4ca",
    "p5_v3_filing_results.json": "a5d73b50829660809a93c830932dd3ed2c582273b5c46baec9f55bed12937d98",
    "p5_v4_boundary_results.json": "300a43ff5ea549ab081af168ffd1d42dc94e167d3bb6e9bd94eb04ed5ff00786",
}
FOLDER_KEYS = ["receipts", "invoices", "ui_screens", "diagrams"]
POLICY_V3 = (
    "Organize business documents into the most appropriate existing folder: receipts, invoices, "
    "UI screenshots, or architecture diagrams. Reject personal notes, memes, and confidential records."
)
CAL_TAU_ACCEPT_GRID = [round(0.50 + 0.05 * i, 2) for i in range(10)]
CAL_TAU_REJECT_GRID = [round(0.05 + 0.05 * i, 2) for i in range(18)]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _pct(v: Optional[float], digits: int = 1) -> str:
    if v is None:
        return "n/a"
    return f"{100.0 * float(v):.{digits}f}%"


def _ci_pct(ci: Any) -> str:
    if not isinstance(ci, (list, tuple)) or len(ci) != 2:
        return "n/a"
    return f"[{_pct(ci[0])}, {_pct(ci[1])}]"


def _p_text(p: Optional[float]) -> str:
    if p is None:
        return "n/a"
    if p < 1e-4:
        mant, exp = f"{p:.1e}".split("e")
        return f"{mant}×10^{int(exp)}"
    return f"{p:.4f}"


def verify_v10_hashes() -> Dict[str, Any]:
    """v1.0 一次 JSON が凍結 SHA-256 から変わっていないことを検証する。"""
    result: Dict[str, Any] = {"expected": V10_JSON_FILES, "actual": {}, "unchanged": True}
    for name, expected in V10_JSON_FILES.items():
        p = ROOT / "experiments" / name
        actual = _sha256_file(p) if p.exists() else ""
        result["actual"][name] = actual
        if actual != expected:
            result["unchanged"] = False
    return result


# ---------------------------------------------------------------------------
# Pure helpers (R1 calibration / R2 binomial / metrics)
# ---------------------------------------------------------------------------

def apply_threshold_rule(probs: Dict[str, float], tau_accept: float, tau_reject: float) -> Tuple[str, str, float]:
    """best_p と凍結閾値から (decision, predicted_folder, best_p) を返す。"""
    best_folder = max(FOLDER_KEYS, key=lambda f: (float(probs.get(f, 0.0)), -FOLDER_KEYS.index(f)))
    best_p = float(probs.get(best_folder, 0.0))
    if best_p >= tau_accept:
        return "assign", best_folder, best_p
    if best_p < tau_reject:
        return "reject_open_set", "", best_p
    return "ambiguous", "", best_p


def calibrate_thresholds(
    probs_by_id: Dict[str, Dict[str, float]],
    dev_items: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """dev で OOD 誤配置 0 を制約に ID 正解数最大の (tau_accept, tau_reject) を決定的に選ぶ。"""
    best: Optional[Tuple[Tuple[int, float, float], Dict[str, Any]]] = None
    candidates: List[Dict[str, Any]] = []
    for ta in CAL_TAU_ACCEPT_GRID:
        for tr in CAL_TAU_REJECT_GRID:
            if tr >= ta:
                continue
            id_correct = 0
            ood_misplaced = 0
            id_total = 0
            ood_total = 0
            for item in dev_items:
                probs = probs_by_id.get(item["id"], {})
                decision, pred_folder, _best = apply_threshold_rule(probs, ta, tr)
                if item["truth"] == "id":
                    id_total += 1
                    if decision == "assign" and pred_folder == item["target_folder"]:
                        id_correct += 1
                else:
                    ood_total += 1
                    if decision == "assign":
                        ood_misplaced += 1
            row = {"tau_accept": ta, "tau_reject": tr, "id_correct": id_correct, "id_total": id_total,
                   "ood_misplaced": ood_misplaced, "ood_total": ood_total}
            candidates.append(row)
            if ood_misplaced != 0:
                continue
            key = (id_correct, ta, -tr)
            if best is None or key > best[0]:
                best = (key, row)
    if best is None:
        raise RuntimeError("No threshold pair satisfies zero dev OOD misplacement")
    chosen = best[1]
    return {
        "tau_accept": chosen["tau_accept"],
        "tau_reject": chosen["tau_reject"],
        "dev_id_correct": chosen["id_correct"],
        "dev_id_total": chosen["id_total"],
        "dev_id_accuracy": round(chosen["id_correct"] / max(1, chosen["id_total"]), 4),
        "dev_ood_misplaced": chosen["ood_misplaced"],
        "dev_ood_total": chosen["ood_total"],
        "dev_ood_misplacement_rate": 0.0,
        "grid_size": len(candidates),
        "tie_break": "max dev_id_correct -> larger tau_accept -> smaller tau_reject",
    }


def exact_binomial_lower_p(successes: int, trials: int, p0: float = 0.60) -> float:
    """H0: p >= p0 vs H1: p < p0 の片側正確二項検定 p 値 P_{p0}(X <= successes)。"""
    if trials <= 0:
        return 1.0
    k = max(0, min(trials, successes))
    return float(sum(math.comb(trials, i) * (p0 ** i) * ((1.0 - p0) ** (trials - i)) for i in range(0, k + 1)))


def _filing_row_metrics(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "correct_handling": bool(row.get("correct_handling", False)),
        "id_correct": bool(row.get("id_correct", False)),
        "id_assigned": bool(row.get("decision") == "assign"),
        "ood_misplaced": bool(row.get("ood_misplaced", False)),
    }


def filing_metrics(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    id_rows = [r for r in rows if r.get("truth") == "id"]
    ood_rows = [r for r in rows if r.get("truth") == "ood"]
    correct = sum(1 for r in rows if bool(r.get("correct_handling")))
    id_correct = sum(1 for r in id_rows if bool(r.get("id_correct")))
    id_assigned = sum(1 for r in id_rows if r.get("decision") == "assign")
    ood_mis = sum(1 for r in ood_rows if bool(r.get("ood_misplaced")))
    return {
        "n_total": len(rows), "n_id": len(id_rows), "n_ood": len(ood_rows),
        "correct_handling": correct,
        "correct_handling_rate": round(correct / max(1, len(rows)), 4),
        "correct_handling_ci95": clopper_pearson(correct, len(rows)),
        "id_correct": id_correct,
        "id_accuracy": round(id_correct / max(1, len(id_rows)), 4),
        "id_accuracy_ci95": clopper_pearson(id_correct, len(id_rows)),
        "id_assign_coverage": round(id_assigned / max(1, len(id_rows)), 4),
        "ood_misplaced": ood_mis,
        "ood_misplacement_rate": round(ood_mis / max(1, len(ood_rows)), 4),
        "ood_misplacement_ci95": clopper_pearson(ood_mis, len(ood_rows)),
        "ambiguous_count": sum(1 for r in rows if r.get("decision") == "ambiguous"),
        "errors": sum(1 for r in rows if r.get("error")),
    }


class OcrOverlayAdapter(FileSystemTreeAdapter):
    """OCR+Text ベースライン用: 視覚葉を OCR テキストのみで表現するアダプタ。"""

    def __init__(self, root: Path, ocr_by_name: Dict[str, str], preview_chars: int = 160) -> None:
        super().__init__(root, include_media=True, preview_chars=preview_chars)
        self._ocr_by_name = ocr_by_name

    def _summarize_path(self, path: Path, is_leaf: bool) -> str:
        if is_leaf and path.suffix.lower() in DEFAULT_MEDIA_EXTENSIONS:
            txt = re.sub(r"\s+", " ", self._ocr_by_name.get(path.name, "")).strip()
            return f"File {path.name}: {txt[: self._preview_chars]}" if txt else f"File {path.name}: [no OCR text]"
        return super()._summarize_path(path, is_leaf)

    def read_leaf_content(self, node_id: str, max_chars: int = 3000) -> str:
        p = Path(node_id)
        if p.suffix.lower() in DEFAULT_MEDIA_EXTENSIONS:
            return self._ocr_by_name.get(p.name, "")[:max_chars]
        return super().read_leaf_content(node_id, max_chars)

    def leaf_content_parts(self, node_id: str) -> Tuple[ContentPart, ...]:
        return ()


class P5V11Runner:
    """Paper 5 v1.1 の R1–R4 を実行するハーネス。"""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.workers = max(1, int(getattr(args, "workers", 6)))
        self.data_dir = DATA_DIR
        self.manifest = json.loads((DATA_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.v10_manifest = json.loads((V10_MAIN_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.budget = Budget(max_api_calls=int(getattr(args, "max_api_calls", 6000)))
        self.cache = ResponseCache(CACHE_DIR)
        self.ocr = LocalOcrService(DATA_DIR)
        self.api: Optional[Stage3Api] = None
        self.opencode_key = ""
        self.gemini_key = ""
        self.media_embedding_supported: Optional[bool] = None
        self._image_parts: Dict[str, ContentPart] = {}
        self._ocr_cache: Dict[str, str] = {}

    # ---------------- common helpers ----------------
    def _path(self, rel: str) -> Path:
        return self.data_dir / rel

    def _v10_path(self, rel: str) -> Path:
        return V10_MAIN_DIR / rel

    def _image_part(self, rel: str, *, v10: bool = False) -> ContentPart:
        key = ("v10:" if v10 else "v11:") + rel
        if key not in self._image_parts:
            p = self._v10_path(rel) if v10 else self._path(rel)
            data = p.read_bytes()
            if p.suffix.lower() == ".pdf":
                self._image_parts[key] = ContentPart.pdf(data, filename=p.name)
            else:
                self._image_parts[key] = ContentPart.image(data, mime_type="image/png", filename=p.name)
        return self._image_parts[key]

    def _read_text(self, rel: str) -> str:
        try:
            return self._path(rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _ocr_text(self, rel: str, *, v10: bool = False) -> str:
        key = ("v10:" if v10 else "v11:") + rel
        if key in self._ocr_cache:
            return self._ocr_cache[key]
        p = self._v10_path(rel) if v10 else self._path(rel)
        text = self.ocr.extract_text(p)
        self._ocr_cache[key] = text
        return text

    def _precompute_ocr(self, rels: Sequence[str], label: str, *, v10: bool = False) -> None:
        todo = [r for r in rels if (("v10:" if v10 else "v11:") + r) not in self._ocr_cache]
        if not todo:
            return
        print(f"[ocr] {label}: extracting {len(todo)} files", flush=True)
        for i, rel in enumerate(todo, start=1):
            self._ocr_text(rel, v10=v10)
            if i % 20 == 0 or i == len(todo):
                print(f"[ocr] {label}: {i}/{len(todo)}", flush=True)

    def _init_api(self, key_file: Optional[str]) -> None:
        self.opencode_key, self.gemini_key = load_api_keys(key_file)
        self.api = Stage3Api(
            budget=self.budget,
            cache=self.cache,
            opencode_key=self.opencode_key,
            gemini_key=self.gemini_key,
            vertex_project=getattr(self.args, "vertex_project", None),
            allow_cache=True,
        )

    def _probe_media_embedding(self) -> None:
        if self.media_embedding_supported is not None:
            return
        assert self.api is not None
        probe_rel = self.manifest["r1"]["samples"][0]["id"]
        try:
            self.api.call_embedding_media(self._image_part(probe_rel), tag="probe_media_embedding")
            self.media_embedding_supported = True
        except MediaEmbeddingUnsupported:
            self.media_embedding_supported = False
        except Exception as exc:  # noqa: BLE001
            self.budget.record_error({
                "provider": "probe", "model": EMBEDDING_MODEL, "tag": "probe_media_embedding",
                "error": sanitize_error(f"{type(exc).__name__}: {exc}"), "retryable": False,
            })
            self.media_embedding_supported = False
        print(f"[probe] multimodal embedding supported={self.media_embedding_supported}", flush=True)

    def _usage_snapshot(self) -> Dict[str, Any]:
        s = self.budget.summary()
        return {k: s[k] for k in ("api_calls", "cache_hits", "input_tokens", "output_tokens", "estimated_cost_usd", "errors_count")}

    @staticmethod
    def _usage_delta(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "api_calls": after["api_calls"] - before["api_calls"],
            "cache_hits": after["cache_hits"] - before["cache_hits"],
            "input_tokens": after["input_tokens"] - before["input_tokens"],
            "output_tokens": after["output_tokens"] - before["output_tokens"],
            "estimated_cost_usd": round(after["estimated_cost_usd"] - before["estimated_cost_usd"], 6),
            "errors_count": after["errors_count"] - before["errors_count"],
        }

    def _build_v3_adapter(self) -> FolderTreeAdapter:
        virtual_folders: Dict[str, FolderView] = {
            "root": FolderView("root", "Workspace", (), (), "view_b_folder_summary")
        }
        for key, (disp, names, headings) in FOLDER_VIEWS.items():
            virtual_folders[key] = FolderView(key, disp, tuple(names), tuple(headings), "view_b_folder_summary")
        return FolderTreeAdapter(
            view_mode="view_b_folder_summary",
            virtual_folders=virtual_folders,
            virtual_children={"root": list(FOLDER_KEYS)},
            leaf_ids=set(FOLDER_KEYS),
        )

    def _folder_state_text(self, filename: str, preview: str) -> str:
        parts = [f"Criterion: {POLICY_V3}", f"Target File ({filename}): {preview[:300]}"]
        for idx, key in enumerate(FOLDER_KEYS):
            disp, names, headings = FOLDER_VIEWS[key]
            summary = f"Folder: {disp}\nFiles: {', '.join(names)}\nExamples: {' | '.join(headings)}"
            parts.append(f"Candidate Folder {idx} ({disp}):\n{summary}")
        return "\n".join(parts)

    def _membership_batch_call(self, filename: str, preview: str, image_part: Optional[ContentPart], tag: str) -> Tuple[Dict[str, float], Dict[str, Any]]:
        assert self.api is not None
        state_text = self._folder_state_text(filename, preview)
        parts: List[ContentPart] = [ContentPart.text_part(state_text)]
        if image_part is not None:
            parts.append(image_part)
        questions: Dict[str, Dict[str, Any]] = {}
        for idx, key in enumerate(FOLDER_KEYS):
            disp = FOLDER_VIEWS[key][0]
            questions[f"belongs_{idx}"] = {
                "type": "noul",
                "instructions": (
                    f"Does Target File '{filename}' strictly belong to the same category "
                    f"as Candidate Folder {idx} ('{disp}')?"
                ),
            }
        rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag=tag)
        probs: Dict[str, float] = {}
        answers = rec.get("answers") or {}
        for idx, key in enumerate(FOLDER_KEYS):
            ans = answers.get(f"belongs_{idx}", {}) or {}
            raw = ans.get("noul", ans.get("probability", ans.get("confidence", 0.5)))
            try:
                p = float(raw if raw is not None else 0.5)
            except (TypeError, ValueError):
                p = 0.5
            probs[key] = min(1.0, max(0.0, p))
        return probs, {
            "input_tokens": int(rec.get("input_tokens", 0) or 0),
            "output_tokens": int(rec.get("output_tokens", 0) or 0),
            "latency_ms": float(rec.get("latency_ms", 0.0) or 0.0),
            "cache_hit": bool(rec.get("cache_hit", False)),
        }

    # ---------------- R1: Exp V3-cal ----------------
    def _raw_membership_item(self, item: Dict[str, Any], tag: str, *, v10: bool = False) -> Dict[str, Any]:
        filename = Path(item["id"]).name
        image_part = self._image_part(item["id"], v10=v10)
        try:
            probs, meta = self._membership_batch_call(filename, "[visual document]", image_part, tag)
            decision, pred_folder, best_p = apply_threshold_rule(probs, 0.0, 0.0)  # best folder/p only
            return {
                "item_id": item["id"], "truth": item["truth"], "ood_type": item.get("ood_type", ""),
                "target_folder": item.get("target_folder", ""), "probs": probs,
                "best_folder": pred_folder, "best_p": round(best_p, 4),
                "input_tokens": meta["input_tokens"], "output_tokens": meta["output_tokens"],
                "latency_ms": meta["latency_ms"], "error": "",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "item_id": item["id"], "truth": item["truth"], "ood_type": item.get("ood_type", ""),
                "target_folder": item.get("target_folder", ""), "probs": {},
                "best_folder": "", "best_p": 0.0, "input_tokens": 0, "output_tokens": 0,
                "latency_ms": 0.0, "error": sanitize_error(f"{type(exc).__name__}: {exc}"),
            }

    def _raw_membership_many(self, items: Sequence[Dict[str, Any]], tag: str, *, v10: bool = False) -> List[Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = {pool.submit(self._raw_membership_item, it, tag, v10=v10): it["id"] for it in items}
            for fut in concurrent.futures.as_completed(futs):
                out[futs[fut]] = fut.result()
        return [out[it["id"]] for it in items]

    def _calibrated_rows(self, items: Sequence[Dict[str, Any]], raw_rows: Sequence[Dict[str, Any]], tau_accept: float, tau_reject: float) -> List[Dict[str, Any]]:
        by_id = {r["item_id"]: r for r in raw_rows}
        rows: List[Dict[str, Any]] = []
        for item in items:
            raw = by_id.get(item["id"], {"probs": {}, "best_p": 0.0, "best_folder": ""})
            decision, pred_folder, best_p = apply_threshold_rule(raw.get("probs", {}), tau_accept, tau_reject)
            correct = (
                (item["truth"] == "id" and decision == "assign" and pred_folder == item["target_folder"])
                or (item["truth"] == "ood" and decision == "reject_open_set")
            )
            rows.append({
                "item_id": item["id"], "truth": item["truth"], "ood_type": item.get("ood_type", ""),
                "target_folder": item.get("target_folder", ""), "decision": decision,
                "predicted_folder": pred_folder, "best_p": raw.get("best_p", 0.0),
                "correct_handling": bool(correct),
                "id_correct": bool(item["truth"] == "id" and decision == "assign" and pred_folder == item["target_folder"]),
                "ood_misplaced": bool(item["truth"] == "ood" and decision == "assign"),
                "error": raw.get("error", ""),
            })
        return rows

    def _filer_item(self, item: Dict[str, Any], use_media: bool, tag: str) -> Dict[str, Any]:
        assert self.api is not None
        adapter = self._build_v3_adapter()
        client = OpenCodeDecisionClient(self.api, "gemini-decision-2", tag=tag)
        filer = DecisionFiler(
            client=client, adapter=adapter, top_m=4, tau_accept=0.60, tau_reject=0.40,
            max_api_calls=40,
        )
        if use_media:
            sort_item = SortItem(
                item_id=item["id"], title=Path(item["id"]).name, preview_text="[visual document]",
                full_text="[visual document]", metadata={"media": "image"},
                content_parts=(self._image_part(item["id"]),),
            )
        else:
            txt = self._ocr_text(item["id"])
            sort_item = SortItem(
                item_id=item["id"], title=Path(item["id"]).name,
                preview_text=(txt[:300] or "(empty OCR)"), full_text=(txt[:2400] or "(empty OCR)"),
                metadata={}, content_parts=(),
            )
        try:
            plan = filer.file_items([sort_item], root_id="root", criterion=POLICY_V3)
            act = plan.actions[0]
            decision = act.decision
            pred = act.target_folder_id or ""
            correct = (
                (item["truth"] == "id" and decision == "assign" and pred == item["target_folder"])
                or (item["truth"] == "ood" and decision == "reject_open_set")
            )
            return {
                "item_id": item["id"], "truth": item["truth"], "ood_type": item.get("ood_type", ""),
                "target_folder": item.get("target_folder", ""), "decision": decision,
                "predicted_folder": pred, "routing_prob": round(float(act.routing_prob), 4),
                "membership_prob": round(float(act.membership_prob), 4), "sprt_status": act.sprt_status,
                "correct_handling": bool(correct),
                "id_correct": bool(item["truth"] == "id" and decision == "assign" and pred == item["target_folder"]),
                "ood_misplaced": bool(item["truth"] == "ood" and decision == "assign"),
                "api_calls": int(plan.api_calls), "input_tokens": int(plan.total_input_tokens),
                "output_tokens": int(plan.total_output_tokens), "error": "",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "item_id": item["id"], "truth": item["truth"], "ood_type": item.get("ood_type", ""),
                "target_folder": item.get("target_folder", ""), "decision": "ambiguous",
                "predicted_folder": "", "correct_handling": False, "id_correct": False,
                "ood_misplaced": False, "api_calls": 0, "input_tokens": 0, "output_tokens": 0,
                "error": sanitize_error(f"{type(exc).__name__}: {exc}"),
            }

    def _filer_many(self, items: Sequence[Dict[str, Any]], use_media: bool, tag: str) -> List[Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = {pool.submit(self._filer_item, it, use_media, tag): it["id"] for it in items}
            for fut in concurrent.futures.as_completed(futs):
                out[futs[fut]] = fut.result()
        return [out[it["id"]] for it in items]

    def _embed_media_or_ocr_text(self, rel: str, tag: str, *, v10: bool = False) -> List[float]:
        assert self.api is not None
        if self.media_embedding_supported:
            rec = self.api.call_embedding_media(self._image_part(rel, v10=v10), tag=tag)
        else:
            rec = self.api.call_embedding(self._ocr_text(rel, v10=v10)[:1600], task_type="RETRIEVAL_DOCUMENT", tag=tag)
        return list(rec["values"])

    def _embedding_nn_rows(self, items: Sequence[Dict[str, Any]], samples: Sequence[Dict[str, Any]], tag: str) -> Tuple[List[Dict[str, Any]], int]:
        assert self.api is not None
        sample_vecs: Dict[str, List[List[float]]] = {}
        for s in samples:
            vec = self._embed_media_or_ocr_text(s["id"], tag + "_folders")
            sample_vecs.setdefault(s["folder"], []).append(vec)
        centroids = {folder: cosine_centroid(vecs) for folder, vecs in sample_vecs.items()}
        rows: List[Dict[str, Any]] = []
        for item in items:
            vec = self._embed_media_or_ocr_text(item["id"], tag + "_items")
            scores = {folder: cosine(vec, cent) for folder, cent in centroids.items()}
            pred = max(scores, key=lambda k: scores[k])
            correct = item["truth"] == "id" and pred == item["target_folder"]
            rows.append({
                "item_id": item["id"], "truth": item["truth"], "ood_type": item.get("ood_type", ""),
                "target_folder": item.get("target_folder", ""), "decision": "assign",
                "predicted_folder": pred, "correct_handling": bool(correct),
                "id_correct": bool(item["truth"] == "id" and pred == item["target_folder"]),
                "ood_misplaced": bool(item["truth"] == "ood"),
                "scores": {k: round(v, 4) for k, v in scores.items()}, "error": "",
            })
        return rows, len(samples) + len(items)

    def _paired_from_rows(self, rows_a: Sequence[Dict[str, Any]], rows_b: Sequence[Dict[str, Any]], key: str) -> Dict[str, Any]:
        a_map = {r["item_id"]: bool(r.get(key)) for r in rows_a}
        b_map = {r["item_id"]: bool(r.get(key)) for r in rows_b}
        ids = [i for i in a_map if i in b_map]
        res = paired_mcnemar([a_map[i] for i in ids], [b_map[i] for i in ids])
        res.update({"n": len(ids), "a_hits": sum(1 for i in ids if a_map[i]), "b_hits": sum(1 for i in ids if b_map[i])})
        return res

    def run_r1(self) -> Dict[str, Any]:
        assert self.api is not None
        start = self._usage_snapshot()
        dev_items = self.manifest["r1"]["dev_items"]
        exp_items = self.manifest["r1"]["expanded_items"]
        samples = self.manifest["r1"]["samples"]
        print(f"[r1] dev raw membership ({len(dev_items)} calls)", flush=True)
        dev_raw = self._raw_membership_many(dev_items, "r1_dev_membership")
        dev_probs = {r["item_id"]: r["probs"] for r in dev_raw if not r["error"]}
        calibration = calibrate_thresholds(dev_probs, dev_items)
        tau_a, tau_r = float(calibration["tau_accept"]), float(calibration["tau_reject"])
        dev_rows = self._calibrated_rows(dev_items, dev_raw, tau_a, tau_r)
        calibration["dev_metrics"] = filing_metrics(dev_rows)
        print(f"[r1] calibrated thresholds tau_accept={tau_a} tau_reject={tau_r}", flush=True)

        # v1.0 test 45 replication
        v10_inbox = self.v10_manifest["v3"]["inbox"]
        print(f"[r1] v1.0 test45 calibrated raw membership ({len(v10_inbox)} calls)", flush=True)
        t45_raw = self._raw_membership_many(v10_inbox, "r1_test45_membership", v10=True)
        t45_cal_rows = self._calibrated_rows(v10_inbox, t45_raw, tau_a, tau_r)
        v10_res = json.loads((ROOT / "experiments" / "p5_v3_filing_results.json").read_text(encoding="utf-8"))
        v10_conds = v10_res["conditions"]
        t45_baselines = {
            "embedding_gnn_closed_set": v10_conds["embedding_gnn_closed_set"]["rows"],
            "ocr_text_filer": v10_conds["ocr_text_filer"]["rows"],
            "visual_uncalibrated_v10": v10_conds["visual_decision_filer"]["rows"],
        }
        test45 = {
            "n_items": len(v10_inbox),
            "conditions": {
                "calibrated_visual_v11": {"summary": filing_metrics(t45_cal_rows), "rows": t45_cal_rows},
                **{name: {"summary": filing_metrics(rows), "rows": rows} for name, rows in t45_baselines.items()},
            },
            "paired_tests": {
                "calibrated_vs_embedding_correct_handling": self._paired_from_rows(t45_cal_rows, t45_baselines["embedding_gnn_closed_set"], "correct_handling"),
                "calibrated_vs_uncalibrated_v10_correct_handling": self._paired_from_rows(t45_cal_rows, t45_baselines["visual_uncalibrated_v10"], "correct_handling"),
                "calibrated_vs_uncalibrated_v10_id_correct": self._paired_from_rows(t45_cal_rows, t45_baselines["visual_uncalibrated_v10"], "id_correct"),
                "calibrated_vs_ocr_correct_handling": self._paired_from_rows(t45_cal_rows, t45_baselines["ocr_text_filer"], "correct_handling"),
            },
        }

        # expanded 60 fresh arms
        print("[r1] expanded 60: OCR precompute + Embedding NN + OCR filer + uncalibrated visual filer + calibrated raw", flush=True)
        self._precompute_ocr([it["id"] for it in exp_items], "r1_expanded")
        emb_rows, emb_calls = self._embedding_nn_rows(exp_items, samples, "r1_expanded_embedding")
        ocr_rows = self._filer_many(exp_items, use_media=False, tag="r1_expanded_ocr_filer")
        uncal_rows = self._filer_many(exp_items, use_media=True, tag="r1_expanded_visual_uncalibrated")
        cal_raw = self._raw_membership_many(exp_items, "r1_expanded_calibrated_raw")
        cal_rows = self._calibrated_rows(exp_items, cal_raw, tau_a, tau_r)
        expanded = {
            "n_items": len(exp_items),
            "n_id": 40, "n_ood": 20,
            "conditions": {
                "embedding_nn_closed_set": {"summary": filing_metrics(emb_rows), "rows": emb_rows, "embedding_calls": emb_calls},
                "ocr_text_filer": {"summary": filing_metrics(ocr_rows), "rows": ocr_rows},
                "visual_uncalibrated_v10_protocol": {"summary": filing_metrics(uncal_rows), "rows": uncal_rows},
                "calibrated_visual_v11": {"summary": filing_metrics(cal_rows), "rows": cal_rows},
            },
            "paired_tests": {
                "C3p_calibrated_vs_embedding_correct_handling": self._paired_from_rows(cal_rows, emb_rows, "correct_handling"),
                "calibrated_vs_uncalibrated_correct_handling": self._paired_from_rows(cal_rows, uncal_rows, "correct_handling"),
                "calibrated_vs_uncalibrated_id_correct": self._paired_from_rows(cal_rows, uncal_rows, "id_correct"),
                "calibrated_vs_ocr_correct_handling": self._paired_from_rows(cal_rows, ocr_rows, "correct_handling"),
                "calibrated_vs_embedding_ood_misplaced": self._paired_from_rows(cal_rows, emb_rows, "ood_misplaced"),
            },
        }
        return {
            "schema_version": "p5-rev11-r1-filing-results-1.0",
            "generated_at_utc": _now(),
            "seeds": self.manifest["seeds"],
            "calibration": calibration,
            "dev_rows": dev_rows,
            "test45_v10_replication": test45,
            "expanded60_fresh": expanded,
            "paired_tests": expanded["paired_tests"],
            "embedding_audit": {
                "embedding_mode": "multimodal" if self.media_embedding_supported else "ocr_text_fallback",
            },
            "usage_delta": self._usage_delta(start, self._usage_snapshot()),
        }

    # ---------------- R2: Exp V4-B2' ----------------
    def _r2_call(self, rel_first: str, rel_second: str, tag: str) -> Dict[str, Any]:
        assert self.api is not None
        parts: List[ContentPart] = [
            ContentPart.text_part("Compare the two slide images and decide which slide is the later revision."),
            self._image_part(rel_first), self._image_part(rel_second),
        ]
        questions = {
            "which_later": {
                "type": "choice",
                "instructions": "Which slide is the later revision?",
                "criteria": {"A": "The first slide is the later revision", "B": "The second slide is the later revision"},
            }
        }
        try:
            rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag=tag)
            ans = (rec.get("answers") or {}).get("which_later", {}) or {}
            probs = ans.get("probabilities") or {}
            p_first = float(probs.get("A", probs.get("first", 0.0)) or 0.0)
            if p_first <= 0.0:
                choice = str(ans.get("choice", "") or "")
                if choice in ("A", "first"):
                    p_first = 0.99
                elif choice in ("B", "second"):
                    p_first = 0.01
                else:
                    p_first = 0.5
            return {"p_first": round(p_first, 4), "error": "", "input_tokens": int(rec.get("input_tokens", 0) or 0)}
        except Exception as exc:  # noqa: BLE001
            return {"p_first": 0.5, "error": sanitize_error(f"{type(exc).__name__}: {exc}"), "input_tokens": 0}

    def run_r2(self) -> Dict[str, Any]:
        start = self._usage_snapshot()
        pairs = self.manifest["r2"]["pairs"]
        # re-verify zero lexical leak on loaded manifest
        leak_found: List[str] = []
        forbidden = re.compile(r"\b(OLD|NEW|v1|v2|REVISED|UPDATED)\b|旧|新", re.IGNORECASE)
        for p in pairs:
            texts = list(p.get("text_lines_a", [])) + list(p.get("text_lines_b", []))
            texts += [str(v) for k, v in p.items() if k not in ("text_lines_a", "text_lines_b")]
            texts += [p["a"], p["b"]]
            for t in texts:
                if forbidden.search(str(t)):
                    leak_found.append(f"{p['pair_id']}:{str(t)[:40]}")
        if leak_found:
            raise AssertionError(f"R2 stimulus lexical leak detected: {leak_found[:3]}")
        print(f"[r2] symmetric boundary2 calls ({len(pairs)} pairs x 2 orders)", flush=True)
        calls: Dict[Tuple[str, str], Dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = {}
            for pair in pairs:
                futs[pool.submit(self._r2_call, pair["a"], pair["b"], "r2_boundary2")] = (pair["pair_id"], "forward")
                futs[pool.submit(self._r2_call, pair["b"], pair["a"], "r2_boundary2")] = (pair["pair_id"], "reverse")
            for fut in concurrent.futures.as_completed(futs):
                calls[futs[fut]] = fut.result()
        rows: List[Dict[str, Any]] = []
        for pair in pairs:
            fwd = calls[(pair["pair_id"], "forward")]
            rev = calls[(pair["pair_id"], "reverse")]
            p_f = float(fwd["p_first"])
            p_r_first = float(rev["p_first"])
            p_a_sym = 0.5 * (p_f + (1.0 - p_r_first))
            pred_no_sym = "A" if p_f >= 0.5 else "B"
            pred_sym = "A" if p_a_sym >= 0.5 else "B"
            fwd_a = p_f >= 0.5
            rev_says_b = p_r_first >= 0.5
            rows.append({
                "pair_id": pair["pair_id"], "later": pair["later"],
                "p_a_forward": round(p_f, 4), "p_b_first_reversed": round(p_r_first, 4),
                "p_a_symmetric": round(p_a_sym, 4),
                "pred_no_sym": pred_no_sym, "pred_sym": pred_sym,
                "correct_no_sym": pred_no_sym == pair["later"],
                "correct_sym": pred_sym == pair["later"],
                "consistent_direction": bool(fwd_a != rev_says_b),
                "confidence_forward": round(max(p_f, 1.0 - p_f), 4),
                "error": fwd["error"] or rev["error"],
            })
        acc_nosym = sum(1 for r in rows if r["correct_no_sym"]) / len(rows)
        acc_sym = sum(1 for r in rows if r["correct_sym"]) / len(rows)
        binom_p = exact_binomial_lower_p(sum(1 for r in rows if r["correct_sym"]), len(rows), 0.60)
        return {
            "schema_version": "p5-rev11-r2-boundary2-results-1.0",
            "generated_at_utc": _now(),
            "seed": self.manifest["seeds"]["r2"],
            "n_pairs": len(rows),
            "leak_check": {"forbidden_tokens_found": leak_found, "passed": len(leak_found) == 0},
            "accuracy_no_symmetry": round(acc_nosym, 4),
            "accuracy_no_symmetry_ci95": clopper_pearson(sum(1 for r in rows if r["correct_no_sym"]), len(rows)),
            "accuracy_with_symmetry": round(acc_sym, 4),
            "accuracy_with_symmetry_ci95": clopper_pearson(sum(1 for r in rows if r["correct_sym"]), len(rows)),
            "directional_consistency_rate": round(sum(1 for r in rows if r["consistent_direction"]) / len(rows), 4),
            "mean_confidence": round(statistics.mean([r["confidence_forward"] for r in rows]), 4),
            "failure_threshold": 0.60,
            "failure_boundary_condition_met": bool(acc_sym < 0.60),
            "binomial_p_less_than_060": binom_p,
            "rows": rows,
            "errors": sum(1 for r in rows if r["error"]),
            "input_tokens": sum(int(calls[k].get("input_tokens", 0) or 0) for k in calls),
            "usage_delta": self._usage_delta(start, self._usage_snapshot()),
        }

    # ---------------- R3: Exp V1-ext ----------------
    def _r3_tree_query(self, query_row: Dict[str, Any], mode: str) -> Dict[str, Any]:
        assert self.api is not None
        root = self._path("v11_r3_tree").resolve()
        if mode == "ocr":
            adapter: Any = OcrOverlayAdapter(root, self._r3_ocr_by_name)
        else:
            adapter = FileSystemTreeAdapter(root, include_media=True)
        client = OpenCodeDecisionClient(self.api, "gemini-decision-2", tag=f"r3_{mode}")
        sprt = None
        sprt_leaf_only = False
        sprt_min_obs = 4
        if mode == "proposed_revised_sprt":
            sprt = SPRTMonitor(theta0=0.05, theta1=0.55, alpha=0.01, beta=0.05, mode="beta_density")
            sprt_leaf_only = True
            sprt_min_obs = 4
        finder = Pathfinder(
            client=client, adapter=adapter, temperature=1.0, prob_epsilon=1e-6,
            stop_threshold=0.60, max_expansions=25, max_depth=5, scoring_mode="normalized",
            sprt_monitor=sprt, max_leaf_checks=12,
            sprt_leaf_only=sprt_leaf_only, sprt_min_observations=sprt_min_obs,
        )
        try:
            res = finder.search(query_row["query"], root_id=str(root), top_k=1)
        except Exception as exc:  # noqa: BLE001
            return {
                "query_id": query_row["query_id"], "layer": query_row["layer"], "visual_type": query_row.get("visual_type", ""),
                "target": query_row["target"], "expected_abstain": query_row["expected_abstain"],
                "hits": [], "hit1": False, "error": sanitize_error(f"{type(exc).__name__}: {exc}"),
                "api_calls": 0, "leaf_checks": 0, "expansions": 0, "input_tokens": 0, "output_tokens": 0,
                "latency_ms": 0.0, "stopped_by_sprt": False,
            }
        hits: List[str] = []
        for t in res.targets:
            try:
                hits.append(Path(t.node.node_id).resolve().relative_to(self.data_dir.resolve()).as_posix())
            except ValueError:
                hits.append(t.node.node_id)
        target = query_row["target"]
        if query_row["expected_abstain"]:
            hit1 = len(hits) == 0
        else:
            hit1 = bool(hits) and hits[0] == target
        return {
            "query_id": query_row["query_id"], "layer": query_row["layer"], "visual_type": query_row.get("visual_type", ""),
            "target": target, "expected_abstain": query_row["expected_abstain"], "hits": hits,
            "hit1": bool(hit1), "error": "", "api_calls": int(res.api_calls),
            "leaf_checks": int(res.leaf_checks), "expansions": int(res.expansions),
            "input_tokens": int(res.total_input_tokens), "output_tokens": int(res.total_output_tokens),
            "latency_ms": round(float(res.total_latency_ms), 2), "stopped_by_sprt": bool(res.stopped_by_sprt),
        }

    def _r3_tree_condition(self, mode: str, queries: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = [pool.submit(self._r3_tree_query, q, mode) for q in queries]
            for fut in concurrent.futures.as_completed(futs):
                rows.append(fut.result())
        rows.sort(key=lambda r: r["query_id"])
        errors = [r for r in rows if r.get("error")]
        if errors and len(errors) > max(2, len(rows) // 2):
            raise RuntimeError(f"r3 {mode} too many errors: {errors[0]['error']}")
        return rows

    def _r3_embedding_condition(self, queries: Sequence[Dict[str, Any]], files: Sequence[Dict[str, Any]], *, separated: bool) -> List[Dict[str, Any]]:
        assert self.api is not None
        doc_vectors: Dict[str, List[float]] = {}
        for f in files:
            rel = f["id"]
            if f["kind"] in ("png", "pdf"):
                ocr_txt = self._ocr_text(rel)[:1600].strip()
                if not ocr_txt:
                    # 視覚 PDF はテキスト層が空のことがあるため、空文字埋め込み（HTTP 400）を避ける
                    ocr_txt = f"visual document {Path(rel).stem}"
                if separated:
                    rec = self.api.call_embedding(ocr_txt, task_type="RETRIEVAL_DOCUMENT", tag="r3_embed_separated_visual")
                else:
                    rec = self.api.call_embedding_media(self._image_part(rel), tag="r3_embed_unified_visual") if self.media_embedding_supported else self.api.call_embedding(ocr_txt, task_type="RETRIEVAL_DOCUMENT", tag="r3_embed_unified_visual_fallback")
            else:
                rec = self.api.call_embedding(self._read_text(rel)[:1600], task_type="RETRIEVAL_DOCUMENT", tag="r3_embed_text")
            doc_vectors[rel] = list(rec["values"])
        q_vectors: Dict[str, List[float]] = {}
        for q in queries:
            rec = self.api.call_embedding(q["query"], task_type="RETRIEVAL_QUERY", tag="r3_embed_query")
            q_vectors[q["query_id"]] = list(rec["values"])
        rows: List[Dict[str, Any]] = []
        for q in queries:
            qv = q_vectors[q["query_id"]]
            scored = sorted(((cosine(qv, vec), rel) for rel, vec in doc_vectors.items()), key=lambda x: (-x[0], x[1]))
            top1 = scored[0][1]
            target = q["target"]
            hit1 = (not q["expected_abstain"]) and top1 == target
            rows.append({
                "query_id": q["query_id"], "layer": q["layer"], "visual_type": q.get("visual_type", ""),
                "target": target, "expected_abstain": q["expected_abstain"], "hits": [top1],
                "hit1": bool(hit1), "error": "", "api_calls": 1, "leaf_checks": 0, "expansions": 0,
                "input_tokens": 0, "output_tokens": 0, "top1_cosine": round(scored[0][0], 4),
                "stopped_by_sprt": False,
            })
        return rows

    @staticmethod
    def _r3_summarize(rows: Sequence[Dict[str, Any]], layer: Optional[str] = None) -> Dict[str, Any]:
        sel = [r for r in rows if layer is None or r["layer"] == layer]
        n = len(sel)
        if n == 0:
            return {"n": 0, "hits": 0, "r_at_1": None, "r_at_1_ci95": [0.0, 0.0], "mean_calls": None,
                    "median_calls": None, "mean_input_tokens": None, "stopped_by_sprt": 0, "errors": 0}
        hits = sum(1 for r in sel if r["hit1"])
        calls = [float(r.get("api_calls", 0)) for r in sel]
        toks = [float(r.get("input_tokens", 0)) for r in sel]
        return {
            "n": n, "hits": hits, "r_at_1": round(hits / n, 4),
            "r_at_1_ci95": clopper_pearson(hits, n),
            "mean_calls": round(statistics.mean(calls), 2) if calls else 0.0,
            "median_calls": round(statistics.median(calls), 2) if calls else 0.0,
            "mean_input_tokens": round(statistics.mean(toks), 1) if toks else 0.0,
            "stopped_by_sprt": sum(1 for r in sel if r.get("stopped_by_sprt")),
            "errors": sum(1 for r in sel if r.get("error")),
        }

    def run_r3(self) -> Dict[str, Any]:
        assert self.api is not None
        start = self._usage_snapshot()
        r3 = self.manifest["r3"]
        files = r3["files"]
        queries = r3["queries"]
        visual_rels = [f["id"] for f in files if f["kind"] in ("png", "pdf")]
        print(f"[r3] OCR precompute ({len(visual_rels)} visual docs)", flush=True)
        self._precompute_ocr(visual_rels, "r3")
        self._r3_ocr_by_name = {Path(rel).name: self._ocr_text(rel) for rel in visual_rels}
        print("[r3] Proposed (no SPRT) on 76 queries", flush=True)
        proposed = self._r3_tree_condition("proposed", queries)
        print("[r3] Proposed + revised SPRT (leaf-only + min obs 4) on 76 queries", flush=True)
        revised_sprt = self._r3_tree_condition("proposed_revised_sprt", queries)
        print("[r3] OCR + Text on 76 queries", flush=True)
        ocr = self._r3_tree_condition("ocr", queries)
        print("[r3] Embedding Unified on 76 queries", flush=True)
        emb_unified = self._r3_embedding_condition(queries, files, separated=False)
        print("[r3] Embedding Separated (OCR-text visual index) on 76 queries", flush=True)
        emb_separated = self._r3_embedding_condition(queries, files, separated=True)
        conditions = {
            "proposed_no_sprt": proposed,
            "proposed_revised_sprt": revised_sprt,
            "ocr_text": ocr,
            "embedding_unified": emb_unified,
            "embedding_separated_text_index": emb_separated,
        }
        summaries: Dict[str, Any] = {}
        for name, rows in conditions.items():
            summaries[name] = {
                "all": self._r3_summarize(rows),
                "visual": self._r3_summarize(rows, "visual"),
                "text": self._r3_summarize(rows, "text"),
                "negative": self._r3_summarize(rows, "negative"),
            }
        by_id = {name: {r["query_id"]: r for r in rows} for name, rows in conditions.items()}

        def _pair_hit(name_a: str, name_b: str, layer: str) -> Dict[str, Any]:
            ids = [q["query_id"] for q in queries if q["layer"] == layer]
            a = [bool(by_id[name_a][qid]["hit1"]) for qid in ids]
            b = [bool(by_id[name_b][qid]["hit1"]) for qid in ids]
            res = paired_mcnemar(a, b)
            res.update({"n": len(ids), "a_hits": sum(a), "b_hits": sum(b)})
            return res

        neg_ids = [q["query_id"] for q in queries if q["layer"] == "negative"]
        calls_sprt = [by_id["proposed_revised_sprt"][qid]["api_calls"] for qid in neg_ids]
        calls_prop = [by_id["proposed_no_sprt"][qid]["api_calls"] for qid in neg_ids]
        spr_cost = paired_wilcoxon(calls_sprt, calls_prop)
        spr_cost.update({
            "n": len(neg_ids),
            "revised_mean_calls": round(statistics.mean(calls_sprt), 2),
            "proposed_mean_calls": round(statistics.mean(calls_prop), 2),
            "revised_median_calls": round(statistics.median(calls_sprt), 2),
            "proposed_median_calls": round(statistics.median(calls_prop), 2),
            "revised_stopped_by_sprt_negative": sum(1 for qid in neg_ids if by_id["proposed_revised_sprt"][qid]["stopped_by_sprt"]),
        })
        visual_ids = [q["query_id"] for q in queries if q["layer"] == "visual"]
        propose_vis_hits = sum(1 for qid in visual_ids if by_id["proposed_no_sprt"][qid]["hit1"])
        revised_vis_hits = sum(1 for qid in visual_ids if by_id["proposed_revised_sprt"][qid]["hit1"])
        non_inf = revised_vis_hits >= propose_vis_hits - 1
        paired = {
            "C1p_proposed_vs_ocr_visual": _pair_hit("proposed_no_sprt", "ocr_text", "visual"),
            "exploratory_proposed_vs_ocr_text_layer": _pair_hit("proposed_no_sprt", "ocr_text", "text"),
            "exploratory_proposed_vs_embedding_unified_visual": _pair_hit("proposed_no_sprt", "embedding_unified", "visual"),
            "exploratory_proposed_vs_embedding_separated_visual": _pair_hit("proposed_no_sprt", "embedding_separated_text_index", "visual"),
            "exploratory_proposed_vs_embedding_unified_text": _pair_hit("proposed_no_sprt", "embedding_unified", "text"),
            "exploratory_proposed_vs_embedding_separated_text": _pair_hit("proposed_no_sprt", "embedding_separated_text_index", "text"),
            "C_SPRTp_visual_revised_vs_proposed_mcnemar": _pair_hit("proposed_revised_sprt", "proposed_no_sprt", "visual"),
            "exploratory_ocr_vs_proposed_text": _pair_hit("ocr_text", "proposed_no_sprt", "text"),
        }
        return {
            "schema_version": "p5-rev11-r3-search-results-1.0",
            "generated_at_utc": _now(),
            "dataset": {
                "seed_tree": r3["seed_tree"], "seed_query": r3["seed_query"],
                "n_files": r3["n_files"], "n_visual_files": r3["n_visual"], "n_text_files": r3["n_text"],
                "n_queries": len(queries), "layers": {"visual": 36, "text": 24, "negative": 16},
                "settings": {"top_k": 1, "max_leaf_checks": 12, "max_expansions": 25, "max_depth": 5, "stop_threshold": 0.60},
                "sprt_params": {"theta0": 0.05, "theta1": 0.55, "alpha": 0.01, "beta": 0.05, "mode": "beta_density", "sprt_leaf_only": True, "sprt_min_observations": 4},
            },
            "conditions": {name: {"summaries": summaries[name], "rows": rows} for name, rows in conditions.items()},
            "paired_tests": paired,
            "C_SPRTp_cost": spr_cost,
            "C_SPRTp_noninferiority": {
                "proposed_visual_hits": propose_vis_hits, "revised_visual_hits": revised_vis_hits,
                "n_visual": len(visual_ids), "margin_queries": 1,
                "gate_passed": bool(non_inf),
                "proposed_visual_r_at_1": round(propose_vis_hits / len(visual_ids), 4),
                "revised_visual_r_at_1": round(revised_vis_hits / len(visual_ids), 4),
            },
            "embedding_audit": {
                "embedding_mode": "multimodal" if self.media_embedding_supported else "ocr_text_fallback",
                "unified_visual_media_supported": bool(self.media_embedding_supported),
            },
            "usage_delta": self._usage_delta(start, self._usage_snapshot()),
        }

    # ---------------- R4: Exp V4-XV' probe ----------------
    def _luna_call(self, parts: Any, questions: Dict[str, Any], tag: str) -> Dict[str, Any]:
        """1 HTTP コールのみ（リトライなし）で gpt-6-luna-decision を診断する。"""
        client = SystemOneHttpClient(
            endpoint=OPENCODE_BASE, model="gpt-6-luna-decision", api_key=self.opencode_key,
            timeout_sec=60.0, bypass_proxy=True, media_token_min=1000,
            user_agent="systemone-pathfinder-p5-v11-diagnostic/0.6.1",
        )
        self.budget.reserve()
        t0 = time.perf_counter()
        try:
            resp = client.decide(parts, questions)
            latency_ms = (time.perf_counter() - t0) * 1000.0
            rec = {
                "provider": "opencode-go", "model": "gpt-6-luna-decision", "tag": tag,
                "input_tokens": int(resp.input_tokens), "output_tokens": int(resp.output_tokens),
                "latency_ms": round(latency_ms, 2), "estimated_cost_usd": 0.0,
                "answers": resp.answers, "cache_hit": False, "attempt": 1,
            }
            self.budget.record(rec)
            return {"status": "accepted", "response": resp, "input_tokens": int(resp.input_tokens),
                    "output_tokens": int(resp.output_tokens), "latency_ms": round(latency_ms, 2),
                    "error_type": "", "error_sanitized": "", "http_status": 200}
        except Exception as exc:  # noqa: BLE001
            latency_ms = (time.perf_counter() - t0) * 1000.0
            msg = f"{type(exc).__name__}: {exc}"
            http_match = re.search(r"HTTP Error (\d{3})|HTTP (\d{3})", msg)
            http_status = int(http_match.group(1) or http_match.group(2)) if http_match else None
            tok_match = re.search(r"input_tokens=(\d+)", msg)
            observed_tokens = int(tok_match.group(1)) if tok_match else None
            clean = sanitize_error(msg)
            self.budget.record_error({
                "provider": "opencode-go", "model": "gpt-6-luna-decision", "tag": tag, "attempt": 1,
                "error": clean, "error_type": type(exc).__name__,
                "http_status": http_status, "input_tokens_observed": observed_tokens, "retryable": False,
            })
            return {"status": "error", "response": None, "input_tokens": observed_tokens,
                    "output_tokens": 0, "latency_ms": round(latency_ms, 2),
                    "error_type": type(exc).__name__, "error_sanitized": clean, "http_status": http_status}

    def _luna_query(self, query_row: Dict[str, Any]) -> Dict[str, Any]:
        root = self._path("v11_r3_tree").resolve()
        adapter = FileSystemTreeAdapter(root, include_media=True)

        class _LunaBudgetClient:
            def __init__(self, runner: "P5V11Runner") -> None:
                self.runner = runner

            def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
                res = self.runner._luna_call(state, questions, "r4_contingent_xvendor")
                if res["status"] != "accepted" or res["response"] is None:
                    raise RuntimeError(res["error_sanitized"] or "luna call failed")
                return res["response"]

        finder = Pathfinder(
            client=_LunaBudgetClient(self), adapter=adapter, temperature=1.0, prob_epsilon=1e-6,
            stop_threshold=0.60, max_expansions=25, max_depth=5, scoring_mode="normalized", max_leaf_checks=12,
        )
        try:
            res = finder.search(query_row["query"], root_id=str(root), top_k=1)
            hits = []
            for t in res.targets:
                try:
                    hits.append(Path(t.node.node_id).resolve().relative_to(self.data_dir.resolve()).as_posix())
                except ValueError:
                    hits.append(t.node.node_id)
            return {"query_id": query_row["query_id"], "target": query_row["target"], "hits": hits,
                    "hit1": bool(hits) and hits[0] == query_row["target"], "api_calls": int(res.api_calls),
                    "error": ""}
        except Exception as exc:  # noqa: BLE001
            return {"query_id": query_row["query_id"], "target": query_row["target"], "hits": [], "hit1": False,
                    "api_calls": 0, "error": sanitize_error(f"{type(exc).__name__}: {exc}")}

    def run_r4(self) -> Dict[str, Any]:
        start = self._usage_snapshot()
        r4 = self.manifest["r4"]
        small = self._image_part(r4["small_512"]["id"])
        large = self._image_part(r4["large_1024"]["id"])
        pdf_rel = "v1_tree/sales/dashboards/doc_003.pdf"
        pdf_part = self._image_part(pdf_rel, v10=True)
        text_state = "Approval Summary. Status: pending review. Amount: 12,500 JPY. Approved: NO."
        single_q = {"is_approved": {"type": "noul", "instructions": "Is this request approved?"}}
        multi_q = {
            "is_approved": {"type": "noul", "instructions": "Is this request approved?"},
            "amount_present": {"type": "noul", "instructions": "Does the document state an amount of 12,500 JPY?"},
            "has_signature": {"type": "noul", "instructions": "Does the document show an approval signature or stamp?"},
            "is_confidential": {"type": "noul", "instructions": "Is the document marked confidential?"},
        }
        probes_def: List[Tuple[str, str, Any, Dict[str, Any], List[str]]] = [
            ("P1_text_single", "text only + single noul", text_state, single_q, ["text"]),
            ("P2_png512_single", "512px small PNG + single noul", [ContentPart.text_part(text_state), small], single_q, ["text", "image"]),
            ("P3_png1024_single", "1024px PNG + single noul", [ContentPart.text_part(text_state), large], single_q, ["text", "image"]),
            ("P4_png512_multi", "512px small PNG + 4-question batch", [ContentPart.text_part(text_state), small], multi_q, ["text", "image"]),
            ("P5_pdf2p_single", "2-page PDF + single noul", [ContentPart.text_part(text_state), pdf_part], single_q, ["text", "pdf"]),
            ("P6_pdf2p_multi", "2-page PDF + 4-question batch", [ContentPart.text_part(text_state), pdf_part], multi_q, ["text", "pdf"]),
        ]
        probes: List[Dict[str, Any]] = []
        print("[r4] Luna visual input diagnostic probes (6 calls, no retry)", flush=True)
        for pid, desc, parts, questions, kinds in probes_def:
            res = self._luna_call(parts, questions, "r4_luna_probe")
            probes.append({
                "probe_id": pid, "description": desc, "media_kinds": kinds,
                "question_count": len(questions), "status": res["status"],
                "http_status": res["http_status"], "error_type": res["error_type"],
                "error_sanitized": res["error_sanitized"], "input_tokens_observed": res["input_tokens"],
                "output_tokens": res["output_tokens"], "latency_ms": res["latency_ms"],
                "accepted": res["status"] == "accepted",
            })
        media_probes = [p for p in probes if p["probe_id"] != "P1_text_single"]
        any_media_accepted = any(p["accepted"] for p in media_probes)
        p1_ok = bool(probes[0]["accepted"])
        accepted_conditions = [p["probe_id"] for p in media_probes if p["accepted"]]
        verdict = (
            "luna_visual_accepted_under_at_least_one_condition"
            if any_media_accepted else
            "luna_visual_unavailable_on_systemone_under_required_assertion"
        )
        contingent: Dict[str, Any] = {"run": False, "reason": "no media probe accepted"}
        if any_media_accepted:
            visual_queries = [q for q in self.manifest["r3"]["queries"] if q["layer"] == "visual"][:8]
            print(f"[r4] media accepted ({accepted_conditions}); running 8-query exploratory cross-vendor arm", flush=True)
            rows: List[Dict[str, Any]] = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, self.workers)) as pool:
                futs = [pool.submit(self._luna_query, q) for q in visual_queries]
                for fut in concurrent.futures.as_completed(futs):
                    rows.append(fut.result())
            rows.sort(key=lambda r: r["query_id"])
            hits = sum(1 for r in rows if r["hit1"])
            contingent = {
                "run": True, "n_queries": len(rows), "hits": hits,
                "r_at_1": round(hits / max(1, len(rows)), 4),
                "r_at_1_ci95": clopper_pearson(hits, len(rows)),
                "rows": rows, "errors": sum(1 for r in rows if r["error"]),
            }
        return {
            "schema_version": "p5-rev11-r4-xvendor-results-1.0",
            "generated_at_utc": _now(),
            "model": "gpt-6-luna-decision",
            "endpoint_path": "/inference/go/systemone/v1/systemone",
            "p1_text_ok": p1_ok,
            "any_media_probe_accepted": any_media_accepted,
            "accepted_conditions": accepted_conditions,
            "verdict": verdict,
            "probes": probes,
            "contingent_xvendor": contingent,
            "usage_delta": self._usage_delta(start, self._usage_snapshot()),
        }

    # ---------------- stats / usage / audit / report ----------------
    def build_stats_summary(self, r1: Dict[str, Any], r2: Dict[str, Any], r3: Dict[str, Any], r4: Dict[str, Any]) -> Dict[str, Any]:
        primary_raw = {
            "C1p_proposed_vs_ocr_visual_r_at_1": float(r3["paired_tests"]["C1p_proposed_vs_ocr_visual"]["p_value"]),
            "C3p_calibrated_vs_embedding_expanded": float(r1["paired_tests"]["C3p_calibrated_vs_embedding_correct_handling"]["p_value"]),
            "C_SPRTp_negative_calls_wilcoxon": float(r3["C_SPRTp_cost"]["p_value"]),
            "B2p_accuracy_less_than_060": float(r2["binomial_p_less_than_060"]),
        }
        holm_primary = holm_bonferroni(primary_raw)
        exploratory_raw: Dict[str, float] = {}
        for src, tests in (("r1", r1["paired_tests"]), ("r1_t45", r1["test45_v10_replication"]["paired_tests"]), ("r3", r3["paired_tests"])):
            for k, val in tests.items():
                if k.startswith("C1p_") or k.startswith("C3p_") or k.startswith("C_SPRTp_"):
                    continue
                exploratory_raw[f"{src}_{k}"] = float(val["p_value"])
        holm_exp = holm_bonferroni(exploratory_raw)
        c1 = r3["paired_tests"]["C1p_proposed_vs_ocr_visual"]
        c3 = r1["paired_tests"]["C3p_calibrated_vs_embedding_correct_handling"]
        spr_cost = r3["C_SPRTp_cost"]
        spr_ni = r3["C_SPRTp_noninferiority"]
        verdicts = {
            "C1p_supported": bool(holm_primary["C1p_proposed_vs_ocr_visual_r_at_1"]["holm_adjusted_p"] < 0.05 and c1["a_hits"] > c1["b_hits"]),
            "C3p_supported": bool(holm_primary["C3p_calibrated_vs_embedding_expanded"]["holm_adjusted_p"] < 0.05 and c3["a_hits"] > c3["b_hits"]),
            "C_SPRTp_supported": bool(
                holm_primary["C_SPRTp_negative_calls_wilcoxon"]["holm_adjusted_p"] < 0.05
                and spr_cost.get("revised_mean_calls", 1e18) < spr_cost.get("proposed_mean_calls", 0.0)
                and bool(spr_ni["gate_passed"])
            ),
            "B2p_boundary_confirmed": bool(
                holm_primary["B2p_accuracy_less_than_060"]["holm_adjusted_p"] < 0.05
                and r2["accuracy_with_symmetry"] < 0.60
            ),
        }
        usage = self.budget.summary()
        return {
            "schema_version": "p5-rev11-stage3-stats-summary-1.0",
            "generated_at_utc": _now(),
            "primary_confirmatory_holm": holm_primary,
            "exploratory_holm": holm_exp,
            "confirmatory_details": {
                "C1p": {"test": "McNemar exact (Proposed vs OCR+Text visual R@1 n=36)", **c1,
                        "proposed_visual_r_at_1": r3["conditions"]["proposed_no_sprt"]["summaries"]["visual"]["r_at_1"],
                        "ocr_visual_r_at_1": r3["conditions"]["ocr_text"]["summaries"]["visual"]["r_at_1"]},
                "C3p": {"test": "McNemar exact (Calibrated visual vs Embedding NN correct handling expanded n=60)", **c3,
                        "calibrated_correct_rate": r1["expanded60_fresh"]["conditions"]["calibrated_visual_v11"]["summary"]["correct_handling_rate"],
                        "embedding_correct_rate": r1["expanded60_fresh"]["conditions"]["embedding_nn_closed_set"]["summary"]["correct_handling_rate"]},
                "C_SPRTp": {"test": "Wilcoxon signed-rank negative API calls (16 negatives) + visual R@1 non-inferiority gate", **spr_cost,
                            "noninferiority": spr_ni},
                "B2p": {"test": "one-sided exact binomial (H0 p>=0.60 vs H1 p<0.60, n=20)", "p_value": r2["binomial_p_less_than_060"],
                        "accuracy_with_symmetry": r2["accuracy_with_symmetry"], "condition_met": r2["failure_boundary_condition_met"]},
            },
            "verdicts": verdicts,
            "r4_luna": {"verdict": r4["verdict"], "p1_text_ok": r4["p1_text_ok"], "any_media_probe_accepted": r4["any_media_probe_accepted"],
                        "accepted_conditions": r4["accepted_conditions"]},
            "api_usage_totals": {
                "api_calls": usage["api_calls"], "cache_hits": usage["cache_hits"],
                "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
                "estimated_cost_usd": usage["estimated_cost_usd"], "by_model": usage["by_model"],
                "errors_count": usage["errors_count"],
            },
            "embedding_mode": "multimodal" if self.media_embedding_supported else "ocr_text_fallback",
        }

    def write_usage_and_audit(self, note: str = "") -> Dict[str, Any]:
        usage = self.budget.summary()
        record = {
            **usage,
            "generated_at_utc": _now(),
            "note": note or "valid v1.1 execute run; retries/errors disclosed in cumulative audit.",
            "embedding_mode": "multimodal" if self.media_embedding_supported else "ocr_text_fallback",
            "embedding_pricing_note": "gemini-embedding-2 unit price unconfirmed; counted as 0.0 and marked unavailable.",
            "v10_hash_check": verify_v10_hashes(),
        }
        _write_json(USAGE_JSON, record)
        existing: Dict[str, Any] = {}
        if AUDIT_JSON.exists():
            try:
                existing = json.loads(AUDIT_JSON.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                existing = {}
        runs = list(existing.get("runs", []))
        run_entry = {
            "generated_at_utc": _now(),
            "mode": "execute/resume",
            "max_api_calls": self.budget.max_api_calls,
            "api_calls": usage["api_calls"], "cache_hits": usage["cache_hits"],
            "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
            "estimated_cost_usd": usage["estimated_cost_usd"], "by_model": usage["by_model"],
            "errors_count": usage["errors_count"], "error_samples": usage["error_samples"][:30],
            "note": note,
        }
        runs.append(run_entry)
        cumulative = {
            "schema_version": "p5-rev11-cumulative-audit-1.0",
            "updated_at_utc": _now(),
            "runs": runs,
            "note": "全実行試行（失敗・リトライ・診断プローブを含む）を開示。v1.0 一次 JSON は不変。",
        }
        _write_json(AUDIT_JSON, cumulative)
        return cumulative

    def write_benchmark_report(self, r1: Dict[str, Any], r2: Dict[str, Any], r3: Dict[str, Any], r4: Dict[str, Any], stats: Dict[str, Any], usage: Dict[str, Any]) -> None:
        cal = r1["calibration"]
        t45 = r1["test45_v10_replication"]
        exp = r1["expanded60_fresh"]
        c1 = r3["paired_tests"]["C1p_proposed_vs_ocr_visual"]
        c3 = r1["paired_tests"]["C3p_calibrated_vs_embedding_correct_handling"]
        v10_hashes = verify_v10_hashes()
        lines: List[str] = [
            "# Paper 5 v1.1 改訂ベンチマーク報告（R1–R4・独立 dev 較正・純粋 1 桁刺激・改訂 SPRT・Luna 切り分け）",
            "",
            f"**生成日時 (UTC)**: {_now()}  ",
            "**ベースライン**: Paper 5 v1.0（Version DOI `10.5281/zenodo.25317403` / Concept DOI `10.5281/zenodo.25317402`）— v1.0 一次 JSON は不変（hash check: `" + str(v10_hashes["unchanged"]) + "`）  ",
            "**事前登録**: `docs/29_paper5_eval_prereg.md` §9 Addendum 2（凍結）  ",
            "**一次情報**: `experiments/p5_v11_r{1,2,3,4}_*.json` / `p5_v11_stats_summary.json` / `p5_v11_api_usage.json` / `p5_v11_cumulative_audit.json`",
            "",
            "## 1. 概要・リーク検査・v1.0 保持",
            "",
            f"- v1.1 生成メディア {self.manifest.get('r3', {}).get('n_files', 'n/a')} ファイル木＋R1 dev 30＋R1 expanded 60＋R2 40＋R4 2 を、Paper 4 全メディア・Paper 5 Stage 0・Paper 5 v1.0 全メディアと SHA-256 交差検査: 交差 0（`p5_v11_leak_check_results.json`）。",
            "- R1 dev（seed 20261221）30 件と expanded test（seed 20261222）60 件の SHA-256 交差 0。",
            f"- v1.0 4 一次 JSON の SHA-256 不変: `{v10_hashes['unchanged']}`。",
            "",
            "## 2. R1: Exp V3-cal（独立 dev 較正 → 未見テスト）",
            "",
            f"- dev 30 件の凍結閾値: **tau_accept={cal['tau_accept']}, tau_reject={cal['tau_reject']}**（dev ID 正解 {cal['dev_id_correct']}/{cal['dev_id_total']} = {_pct(cal['dev_id_accuracy'])}、dev OOD 誤配置 {cal['dev_ood_misplaced']}/{cal['dev_ood_total']}、grid {cal['grid_size']} 点から規則 {cal['tie_break']} で選択）。",
            "",
            "### v1.0 同一テスト 45 件（レプリケーション）",
            "",
            "| 条件 | 正しい処理率 [95% CI] | ID 正答率 | ID 割当率 | OOD 誤配置率 [95% CI] |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        for key, label in (
            ("calibrated_visual_v11", "v1.1 較正 Visual"),
            ("embedding_gnn_closed_set", "Embedding NN (closed-set)"),
            ("ocr_text_filer", "OCR + Text DecisionFiler"),
            ("visual_uncalibrated_v10", "v1.0 未較正 Visual（凍結結果）"),
        ):
            m = t45["conditions"][key]["summary"]
            lines.append(
                f"| {label} | {_pct(m['correct_handling_rate'])} {_ci_pct(m['correct_handling_ci95'])} | {_pct(m['id_accuracy'])} | "
                f"{_pct(m['id_assign_coverage'])} | {_pct(m['ood_misplacement_rate'])} {_ci_pct(m['ood_misplacement_ci95'])} |"
            )
        lines += [
            "",
            "### 新規 expanded test 60 件（ID 40 / OOD 20・未見）",
            "",
            "| 条件 | 正しい処理率 [95% CI] | ID 正答率 | ID 割当率 | OOD 誤配置率 [95% CI] | 要確認 |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for key, label in (
            ("calibrated_visual_v11", "v1.1 較正 Visual"),
            ("embedding_nn_closed_set", "Embedding NN (closed-set)"),
            ("ocr_text_filer", "OCR + Text DecisionFiler"),
            ("visual_uncalibrated_v10_protocol", "v1.0 未較正プロトコル Visual"),
        ):
            m = exp["conditions"][key]["summary"]
            lines.append(
                f"| {label} | {_pct(m['correct_handling_rate'])} {_ci_pct(m['correct_handling_ci95'])} | {_pct(m['id_accuracy'])} | "
                f"{_pct(m['id_assign_coverage'])} | {_pct(m['ood_misplacement_rate'])} {_ci_pct(m['ood_misplacement_ci95'])} | {m['ambiguous_count']} |"
            )
        lines += [
            "",
            f"- **C3'（確認的主検定: v1.1 較正 Visual vs Embedding NN 正しい処理率、expanded 60）**: {c3['a_hits']}/{c3['n']} vs {c3['b_hits']}/{c3['n']}、McNemar b={c3['a_only']}, c={c3['b_only']}, p={_p_text(c3['p_value'])}（Holm 補正後 {_p_text(stats['primary_confirmatory_holm']['C3p_calibrated_vs_embedding_expanded']['holm_adjusted_p'])}）。判定: `{stats['verdicts']['C3p_supported']}`。",
            f"- 探索的（expanded 60）: 較正 vs 未較正プロトコル correct handling p={_p_text(exp['paired_tests']['calibrated_vs_uncalibrated_correct_handling']['p_value'])}、ID correct p={_p_text(exp['paired_tests']['calibrated_vs_uncalibrated_id_correct']['p_value'])}、較正 vs OCR p={_p_text(exp['paired_tests']['calibrated_vs_ocr_correct_handling']['p_value'])}。",
            f"- 探索的（v1.0 45 再現）: 較正 vs 未較正 ID correct p={_p_text(t45['paired_tests']['calibrated_vs_uncalibrated_v10_id_correct']['p_value'])}、correct handling p={_p_text(t45['paired_tests']['calibrated_vs_uncalibrated_v10_correct_handling']['p_value'])}。",
            f"- 埋め込み監査: `{r1['embedding_audit']['embedding_mode']}`。",
            "",
            "## 3. R2: Exp V4-B2'（OLD/NEW 語リーク 0・純粋 1 桁視覚差分 20 ペア）",
            "",
            f"- 刺激リーク自動検査: 違反 **{len(r2['leak_check']['forbidden_tokens_found'])} 件**（passed={r2['leak_check']['passed']}）。",
            f"- 対称なし正答率 {_pct(r2['accuracy_no_symmetry'])} {_ci_pct(r2['accuracy_no_symmetry_ci95'])}、対称あり正答率 **{_pct(r2['accuracy_with_symmetry'])}** {_ci_pct(r2['accuracy_with_symmetry_ci95'])}、方向一貫率 {_pct(r2['directional_consistency_rate'])}、平均確信度 {r2['mean_confidence']}。",
            f"- 片側正確二項検定（H0 p>=0.60 vs H1 p<0.60）p={_p_text(r2['binomial_p_less_than_060'])}（Holm 後 {_p_text(stats['primary_confirmatory_holm']['B2p_accuracy_less_than_060']['holm_adjusted_p'])}）。破綻境界確認: `{stats['verdicts']['B2p_boundary_confirmed']}`（条件 met={r2['failure_boundary_condition_met']}）。",
            "",
            "## 4. R3: Exp V1-ext（n=76・視覚 36・改訂 SPRT・分離インデックス）",
            "",
            "| 条件 | 視覚層 R@1 [95% CI] | テキスト層 R@1 | 負例棄却率 | 視覚平均コール | 負例平均コール | SPRT 停止数 |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for key, label in (
            ("proposed_no_sprt", "Proposed (SPRT なし)"),
            ("proposed_revised_sprt", "Proposed + 改訂 SPRT"),
            ("ocr_text", "OCR + Text"),
            ("embedding_unified", "Embedding RAG Unified"),
            ("embedding_separated_text_index", "Embedding Separated (OCR-text index)"),
        ):
            s = r3["conditions"][key]["summaries"]
            v, t, n = s["visual"], s["text"], s["negative"]
            lines.append(
                f"| {label} | {_pct(v['r_at_1'])} {_ci_pct(v['r_at_1_ci95'])} | {_pct(t['r_at_1'])} | {_pct(n['r_at_1'])} | "
                f"{v['mean_calls']} | {n['mean_calls']} | {v['stopped_by_sprt'] + n['stopped_by_sprt']} |"
            )
        spr = r3["C_SPRTp_cost"]
        ni = r3["C_SPRTp_noninferiority"]
        lines += [
            "",
            f"- **C1'（確認的主検定: Proposed vs OCR+Text 視覚層 R@1、n=36）**: {c1['a_hits']}/{c1['n']} vs {c1['b_hits']}/{c1['n']}、McNemar b={c1['a_only']}, c={c1['b_only']}, p={_p_text(c1['p_value'])}（Holm 後 {_p_text(stats['primary_confirmatory_holm']['C1p_proposed_vs_ocr_visual_r_at_1']['holm_adjusted_p'])}）。判定: `{stats['verdicts']['C1p_supported']}`。",
            f"- **C_SPRT'（確認的主検定: 改訂 SPRT vs Proposed）**: 負例平均コール {spr['revised_mean_calls']} vs {spr['proposed_mean_calls']}（中央値 {spr['revised_median_calls']} vs {spr['proposed_median_calls']}）、Wilcoxon p={_p_text(spr['p_value'])}（Holm 後 {_p_text(stats['primary_confirmatory_holm']['C_SPRTp_negative_calls_wilcoxon']['holm_adjusted_p'])}）。視覚層 R@1 {_pct(ni['revised_visual_r_at_1'])}（改訂）vs {_pct(ni['proposed_visual_r_at_1'])}（Proposed・{ni['proposed_visual_hits']}/{ni['n_visual']} vs {ni['revised_visual_hits']}/{ni['n_visual']}）、非劣性ゲート（1 問許容）: `{ni['gate_passed']}`。判定: `{stats['verdicts']['C_SPRTp_supported']}`。",
            f"- 探索的: Proposed vs Embedding Unified（視覚）p={_p_text(r3['paired_tests']['exploratory_proposed_vs_embedding_unified_visual']['p_value'])}、Proposed vs Embedding Separated（視覚）p={_p_text(r3['paired_tests']['exploratory_proposed_vs_embedding_separated_visual']['p_value'])}、OCR vs Proposed（テキスト層）p={_p_text(r3['paired_tests']['exploratory_ocr_vs_proposed_text']['p_value'])}。",
            "",
            "## 5. R4: Exp V4-XV'（gpt-6-luna-decision 切り分け診断・6 コール）",
            "",
            "| Probe | 内容 | 結果 | HTTP | input_tokens 観測 | エラー型 | 遅延 ms |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for p in r4["probes"]:
            lines.append(
                f"| {p['probe_id']} | {p['description']} | {p['status']} | {p['http_status']} | "
                f"{p['input_tokens_observed']} | {p['error_type'] or '-'} | {p['latency_ms']} |"
            )
        lines += [
            "",
            f"- 確定判定: **`{r4['verdict']}`**（P1 text-only ok={r4['p1_text_ok']}、受理メディア条件={r4['accepted_conditions']}）。",
        ]
        if r4["contingent_xvendor"].get("run"):
            cx = r4["contingent_xvendor"]
            lines.append(f"- 受理条件ありのため 8 問探索的クロスベンダー実行: R@1 {_pct(cx['r_at_1'])} {_ci_pct(cx['r_at_1_ci95'])}（errors {cx['errors']}）。")
        else:
            lines.append("- メディア受理条件なしのため 8 問探索的クロスベンダーは未実行（無駄課金回避）。")
        lines += [
            "",
            "## 6. 確認的主検定の Holm 補正サマリ（C1' / C3' / C_SPRT' / B2'）",
            "",
            "| 検定 | raw p | Holm 補正後 p | 有意 (0.05) |",
            "| :--- | :--- | :--- | :--- |",
        ]
        for name, row in stats["primary_confirmatory_holm"].items():
            lines.append(f"| {name} | {_p_text(row['raw_p'])} | {_p_text(row['holm_adjusted_p'])} | {'yes' if row['holm_adjusted_p'] < 0.05 else 'no'} |")
        lines += [
            "",
            f"- 判定サマリ: C1' supported=`{stats['verdicts']['C1p_supported']}` / C3' supported=`{stats['verdicts']['C3p_supported']}` / C_SPRT' supported=`{stats['verdicts']['C_SPRTp_supported']}` / B2' boundary confirmed=`{stats['verdicts']['B2p_boundary_confirmed']}`。",
            "",
            "## 7. API 使用量・実行監査",
            "",
            f"- 総 API コール {usage['api_calls']}（キャッシュヒット {usage['cache_hits']}）、入力 {usage['input_tokens']:,} / 出力 {usage['output_tokens']:,} トークン、list-price 概算 ${usage['estimated_cost_usd']:.4f}（OpenCode Go は Go Plus 枠 $0、埋め込みは単価未確定で 0 計上）。",
            f"- エラー・再試行イベント: {usage['errors_count']} 件（全件を `p5_v11_cumulative_audit.json` に開示）。",
        ]
        if usage["errors_count"] > 0:
            for err in usage["error_samples"][:15]:
                lines.append(f"  - `{err.get('provider', '')}` / `{err.get('model', '')}` / `{err.get('tag', '')}`: {err.get('error', '')}")
        lines += [
            f"- モデル別: {json.dumps(usage['by_model'], ensure_ascii=False)}",
            "- 使用モデルは許可リストのみ（Pro 等禁止）。v1.0 一次 JSON は不変。",
            "",
            "## 8. v1.0 → v1.1 差分比較（主要指標）",
            "",
            "| 項目 | v1.0 | v1.1 |",
            "| :--- | :--- | :--- |",
            f"| V1 視覚層 R@1 (Proposed) | 91.7%（11/12, n=12, C1 非有意） | {_pct(r3['conditions']['proposed_no_sprt']['summaries']['visual']['r_at_1'])}（{c1['a_hits']}/36, C1' p={_p_text(c1['p_value'])}） |",
            f"| V1 SPRT 視覚層 R@1 | 8.3%（91.7%→8.3% 崩壊） | {_pct(ni['revised_visual_r_at_1'])}（改訂 SPRT） |",
            f"| V3 視覚 ID 正答率 | 23.3%（過剰棄却） | {_pct(exp['conditions']['calibrated_visual_v11']['summary']['id_accuracy'])}（calibrated expanded 60） |",
            f"| V3 視覚 OOD 誤配置率 | 0.0% | {_pct(exp['conditions']['calibrated_visual_v11']['summary']['ood_misplacement_rate'])} |",
            f"| V4 B2 対称正答率 | 100%（OLD/NEW 語リークあり） | {_pct(r2['accuracy_with_symmetry'])}（語彙リーク 0） |",
            f"| V4 XV Luna | 8/8 API エラー・原因未特定 | `{r4['verdict']}`（6 プローブで切り分け） |",
            "",
            "## 9. 誠実な注記・負け結果・破綻境界",
            "",
            f"1. **v1.0 の全結果は保持**: v1.0 一次 JSON 4 件はバイト不変（`{v10_hashes['unchanged']}`）。v1.1 の結果は独立ファイルのみで、確認的検定は Holm 族 C1'/C3'/C_SPRT'/B2' の 4 本。支持的だった検定は C1'={stats['verdicts']['C1p_supported']} / C3'={stats['verdicts']['C3p_supported']} / C_SPRT'={stats['verdicts']['C_SPRTp_supported']} / B2'={stats['verdicts']['B2p_boundary_confirmed']}。非有意・負けはそのまま記載する。",
            f"2. **R1 較正の内訳**: dev ID 正解 {cal['dev_id_correct']}/{cal['dev_id_total']} の閾値を凍結適用。expanded 60 の v1.1 較正 Visual は ID 正答 {_pct(exp['conditions']['calibrated_visual_v11']['summary']['id_accuracy'])}、OOD 誤配置 {_pct(exp['conditions']['calibrated_visual_v11']['summary']['ood_misplacement_rate'])}。OCR+Text が上回る場合や Embedding に負ける場合は、その結果をそのまま報告し優位を主張しない。",
            f"3. **R2 は語彙リークを排除した純粋刺激**: OLD/NEW/版番号/revised/updated/旧/新 の描画テキスト・メタデータ・ファイル名は自動検査で 0 件。それでも対称正答率が 0.60 以上なら、微小 1 桁差分は『破綻境界として未確認』と正直に記録する（境界確認={stats['verdicts']['B2p_boundary_confirmed']}）。",
            f"4. **R3 改訂 SPRT は正例 Recall と負例削減の両立を検証**: 改訂 SPRT の視覚層 R@1 は {_pct(ni['revised_visual_r_at_1'])}（Proposed {_pct(ni['proposed_visual_r_at_1'])}）、非劣性ゲート（1 問許容）={ni['gate_passed']}、負例平均コール {spr['revised_mean_calls']} vs {spr['proposed_mean_calls']}。両立しない場合、SPRT 早期打ち切りはなお正例 Recall を損なう破綻として開示する。",
            f"5. **R3 Embedding のモダリティギャップ検証**: Unified（視覚は画像埋め込み）視覚 R@1 {_pct(r3['conditions']['embedding_unified']['summaries']['visual']['r_at_1'])}、Separated（視覚は OCR テキスト埋め込み）視覚 R@1 {_pct(r3['conditions']['embedding_separated_text_index']['summaries']['visual']['r_at_1'])}。Separated が改善しない場合は OCR 品質等の別要因、改善する場合は画像-テキスト埋め込みのモダリティギャップを示す証拠として解釈する。",
            f"6. **R4 Luna は 6 コールで切り分け**: 確定判定 `{r4['verdict']}`。P1 text-only ok={r4['p1_text_ok']}、メディア受理条件={r4['accepted_conditions']}。HTTP 400 / MediaTokenAssertionError の入力トークン観測値を含め全プローブを上表に開示する。画像未対応が確定した場合は `capabilities.py` の既定 modalities/notes を実測に合わせる。",
            "7. **すべての合成データ・API 監査**: 実在の組織/個人データは不使用。失敗・再試行・レート制限・診断プローブは累積監査 JSON に全開示。OpenCode Go は Go Plus 枠 $0、埋め込み単価は未確定で 0 計上。",
            "",
            "## 10. 再現手順",
            "",
            "```powershell",
            "py experiments/p5_v11_media_generator.py",
            "py experiments/exp_p5_v11_revision.py --dry-run",
            "# ユーザー承認後にのみ:",
            "py experiments/exp_p5_v11_revision.py --execute --max-api-calls 6000 --workers 6",
            "```",
            "",
        ]
        REPORT_MD.write_text("\n".join(lines), encoding="utf-8")

    # ---------------- Dry-run estimate ----------------
    def dry_run_estimate(self) -> Dict[str, Any]:
        m = self.manifest
        call_plan: Dict[str, Dict[str, int]] = {
            "R1_dev_calibration": {"gemini-decision-2": 30},
            "R1_test45_calibrated": {"gemini-decision-2": 45},
            "R1_expanded60": {
                "gemini-decision-2": 360 + 360 + 60,  # OCR filer + uncal v1.0 visual filer + calibrated raw
                "gemini-embedding-2": 12 + 60 + 1,
            },
            "R2_boundary2": {"gemini-decision-2": 20 * 2},
            "R3_v1_ext": {
                "gemini-decision-2": 76 * 9 + 76 * 9 + 76 * 6,  # proposed + OCR + revised SPRT (average 6 calls)
                "gemini-embedding-2": 100 + 36 + 76,  # unified docs + separated OCR visual + queries
            },
            "R4_luna_probes": {"gpt-6-luna-decision": 6},
        }
        # token per call estimates
        tok = {
            "gemini-decision-2": {"in": 1700.0, "out": 0.0},
            "gpt-6-luna-decision": {"in": 1200.0, "out": 0.0},
            "gemini-embedding-2": {"in": 320.0, "out": 0.0},
        }
        calls_by_model: Dict[str, int] = {}
        for exp_calls in call_plan.values():
            for model, n in exp_calls.items():
                calls_by_model[model] = calls_by_model.get(model, 0) + n
        by_model: Dict[str, Dict[str, Any]] = {}
        for model, calls in calls_by_model.items():
            in_tok = int(calls * tok[model]["in"])
            out_tok = int(calls * tok[model]["out"])
            p = PRICING.get(model, {"input_per_m": 0.0, "output_per_m": 0.0})
            usd = in_tok * p["input_per_m"] / 1e6 + out_tok * p["output_per_m"] / 1e6
            by_model[model] = {"calls": calls, "input_tokens": in_tok, "output_tokens": out_tok, "usd": round(usd, 6)}
        total_calls = sum(calls_by_model.values())
        vertex_billable = sum(by_model[m]["usd"] for m in ("gemini-3.8-flash", "gemini-3.5-flash-lite") if m in by_model)
        total_list = sum(v["usd"] for v in by_model.values())
        embed_calls = calls_by_model.get("gemini-embedding-2", 0)
        est_runtime_min = round((total_calls * 1.8 / max(1, self.workers) + embed_calls * 0.8) / 60.0 + 2.0, 1)
        leak = json.loads(LEAK_JSON.read_text(encoding="utf-8"))
        return {
            "schema_version": "p5-rev11-estimate-1.0",
            "dry_run": True,
            "generated_at_utc": _now(),
            "seeds": m["seeds"],
            "dataset_counts": {
                "r1_dev": len(m["r1"]["dev_items"]), "r1_expanded": len(m["r1"]["expanded_items"]),
                "r1_samples": len(m["r1"]["samples"]), "r2_pairs": len(m["r2"]["pairs"]),
                "r3_files": m["r3"]["n_files"], "r3_queries": len(m["r3"]["queries"]),
                "r3_visual_queries": 36, "r3_text_queries": 24, "r3_negative_queries": 16,
                "r4_probes": 6,
            },
            "estimated_calls_total": total_calls,
            "estimated_calls_by_experiment": call_plan,
            "estimated_tokens_and_cost_by_model": by_model,
            "estimated_cost_vertex_billable_usd": round(vertex_billable, 6),
            "estimated_cost_list_price_total_usd": round(total_list, 6),
            "pricing_note": (
                "OpenCode Go (gemini-decision-2 / gpt-6-luna-decision) は Go Plus 枠で $0。"
                "gemini-embedding-2 は単価未確定のため 0 計上・未取得。本改訂は Vertex VLM（3.8-flash / lite）を呼ばない見込みで Vertex 課金対象は $0.00。"
            ),
            "runtime_notes": (
                "推定は平均的な探索コストに基づく概算。R3 のクエリあたりコール数と R1 の DecisionFiler 実測および embedding 直列化（0.8 秒間隔）で変動。"
                "R4 でメディア受理条件が見つかった場合のみ 8 問の探索的クロスベンダー（最大 +96 Go コール・$0）を追加。"
            ),
            "estimated_runtime_min_at_workers": est_runtime_min,
            "workers": self.workers,
            "max_api_calls": self.budget.max_api_calls,
            "budget_ceiling_note": "推定コール数の約 2 倍を max_api_calls 既定 6000 として上限管理。R4 受理時 +96 コールを含んでも上限内。",
            "within_budget": True,
            "approval_required": True,
            "approval_note": "実 API 実行にはユーザーの明示承認が必要（--execute / --resume 指定時のみ実行）。",
            "model_allowlist": ["gemini-decision-2", "gpt-6-luna-decision", "gemini-embedding-2", "gemini-3.8-flash", "gemini-3.5-flash-lite"],
            "leak_check": leak,
            "v10_hash_check": verify_v10_hashes(),
        }


def _load_existing(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def _print_estimate(est: Dict[str, Any]) -> None:
    print("=== Paper 5 v1.1 Dry-run Estimate ===")
    print(f"dataset: r1_dev={est['dataset_counts']['r1_dev']}, r1_expanded={est['dataset_counts']['r1_expanded']}, "
          f"r2_pairs={est['dataset_counts']['r2_pairs']}, r3_files={est['dataset_counts']['r3_files']}/{est['dataset_counts']['r3_queries']}q, "
          f"r4_probes={est['dataset_counts']['r4_probes']}")
    print(f"estimated total API calls: {est['estimated_calls_total']}")
    for model, row in est["estimated_tokens_and_cost_by_model"].items():
        print(f"  {model}: calls={row['calls']}, in_tok≈{row['input_tokens']:,}, out_tok≈{row['output_tokens']:,}, list_usd≈${row['usd']:.4f}")
    print(f"estimated Vertex billable USD: ${est['estimated_cost_vertex_billable_usd']:.4f}")
    print(f"estimated list-price total USD: ${est['estimated_cost_list_price_total_usd']:.4f}")
    print(f"estimated runtime at {est['workers']} workers: ~{est['estimated_runtime_min_at_workers']} min")
    print(f"max_api_calls ceiling: {est['max_api_calls']}")
    lk = est["leak_check"]
    print(f"leak check passed: {lk['passed']} (overlap={lk['sha256_overlap_count']}, dev_vs_expanded={lk['dev_vs_expanded_overlap_count']})")
    print(f"v1.0 JSON unchanged: {est['v10_hash_check']['unchanged']}")
    print("APPROVAL REQUIRED before --execute / --resume.")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paper 5 v1.1 revision experiment harness (R1-R4)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--execute", action="store_true")
    mode.add_argument("--resume", action="store_true")
    parser.add_argument("--max-api-calls", type=int, default=6000)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--opencode-key-file", type=str, default=None)
    parser.add_argument("--vertex-project", type=str, default=None)
    args = parser.parse_args(argv)
    if not (DATA_DIR / "manifest.json").exists():
        print("Error: v1.1 manifest がありません。先に experiments/p5_v11_media_generator.py を実行してください。", file=sys.stderr)
        return 2
    runner = P5V11Runner(args)
    if args.dry_run:
        est = runner.dry_run_estimate()
        _write_json(ESTIMATE_JSON, est)
        _print_estimate(est)
        return 0

    runner._init_api(args.opencode_key_file)
    runner._probe_media_embedding()
    r1 = _load_existing(R1_JSON) if args.resume else None
    r2 = _load_existing(R2_JSON) if args.resume else None
    r3 = _load_existing(R3_JSON) if args.resume else None
    r4 = _load_existing(R4_JSON) if args.resume else None
    if args.resume:
        for name, obj in (("R1", r1), ("R2", r2), ("R3", r3), ("R4", r4)):
            if obj is not None:
                print(f"[resume] reuse {name}", flush=True)
    try:
        if r1 is None:
            r1 = runner.run_r1()
            _write_json(R1_JSON, r1)
            print(f"[r1] done: calibrated expanded correct={r1['expanded60_fresh']['conditions']['calibrated_visual_v11']['summary']['correct_handling_rate']}", flush=True)
        if r2 is None:
            r2 = runner.run_r2()
            _write_json(R2_JSON, r2)
            print(f"[r2] done: symmetric acc={r2['accuracy_with_symmetry']}, binomial p={r2['binomial_p_less_than_060']}", flush=True)
        if r3 is None:
            r3 = runner.run_r3()
            _write_json(R3_JSON, r3)
            print(f"[r3] done: proposed visual R@1={r3['conditions']['proposed_no_sprt']['summaries']['visual']['r_at_1']}, sprt={r3['conditions']['proposed_revised_sprt']['summaries']['visual']['r_at_1']}, ocr={r3['conditions']['ocr_text']['summaries']['visual']['r_at_1']}", flush=True)
        if r4 is None:
            r4 = runner.run_r4()
            _write_json(R4_JSON, r4)
            print(f"[r4] done: verdict={r4['verdict']}", flush=True)
    except BudgetExceeded as exc:
        print(f"BudgetExceeded: {exc}", file=sys.stderr)
        runner.write_usage_and_audit(note=f"stopped by budget: {exc}")
        return 3
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {sanitize_error(f'{type(exc).__name__}: {exc}')}", file=sys.stderr)
        runner.write_usage_and_audit(note=f"failed run disclosed: {sanitize_error(f'{type(exc).__name__}: {exc}')}")
        return 1
    stats = runner.build_stats_summary(r1, r2, r3, r4)
    _write_json(STATS_JSON, stats)
    runner.write_usage_and_audit(note="valid v1.1 run; all failures/retries disclosed.")
    usage = json.loads(USAGE_JSON.read_text(encoding="utf-8"))
    runner.write_benchmark_report(r1, r2, r3, r4, stats, usage)
    if not verify_v10_hashes()["unchanged"]:
        print("ERROR: v1.0 JSON hashes changed!", file=sys.stderr)
        return 4
    print(f"done: stats={STATS_JSON.name}, report={REPORT_MD.name}, api_calls={usage['api_calls']}, errors={usage['errors_count']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
