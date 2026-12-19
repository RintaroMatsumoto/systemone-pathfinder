# -*- coding: utf-8 -*-
"""Paper 8 (v3 独立データセット) 確認評価ハーネス（docs/47 Rev.1.1 準拠）。

- 製品コード（``systemone_memory.curate`` / ``conditional`` / ``calibrate`` /
  ``escalation``）と同一経路でキュレーションを実行する。
- クラウド呼び出しはすべて ``paper8_rate_control.py`` の凍結レート制限・
  予算モニタ・リトライラッパを経由する（``CloudRunner``）。
- 予算は list-price 概算で $2.50 のハードストップ。全フェーズ共通。
- Test 分割は準備フェーズでは一切参照せず、--phase test の 1 回限りのみ実行する。
- 結果ファイルが既存の場合は上書きを拒否する（one-shot Test guard）。
- ローカル System 1 ``strands-decider-e2b`` 不達時は Test を消費せず Fail-Fast 停止。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import platform
import random
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

import paper7_eval as v1  # noqa: E402
import paper8_rate_control as rc  # noqa: E402
from systemone_memory.calibrate import calibrate_memory_gate  # noqa: E402
from systemone_memory.conditional import (  # noqa: E402
    DEFAULT_POLICY_V010,
    DEFAULT_POLICY_V090,
    DEFAULT_TAU_ROUTE,
    KEEP_ONLY_PROMPT_TEMPLATE,
    KEEP_ONLY_PROMPT_VERSION,
    S2_ESCALATION_PROMPT_TEMPLATE,
    S2_ESCALATION_PROMPT_VERSION,
    STAGE2_QUESTION_V010,
    STAGE2_QUESTION_V090,
    _detect_archive_cycle,
    _s1_clear_keep,
    _validate_s2_payload,
    cluster_entries,
    compute_scoring_spec_hash,
    load_conformal_state,
    s2_prompt_sha256,
)
from systemone_memory.curate import DEFAULT_POLICY, curate_memory  # noqa: E402
from systemone_memory.escalation import (  # noqa: E402
    EscalationRequest,
    EscalationResponse,
)
from systemone_memory.store import MemoryEntry  # noqa: E402
from systemone_pathfinder.client import SystemOneHttpClient, SystemOneResponse  # noqa: E402
from systemone_pathfinder.conformal_core import (  # noqa: E402
    InsufficientCalibrationError,
    fit_conformal_threshold,
    n_min,
)

logger = logging.getLogger("paper8_eval_v3")
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ---------------------------------------------------------------------------
# 凍結定数（docs/47 Rev.1.1）
# ---------------------------------------------------------------------------
EXPERIMENT = "paper8_hybrid_conformal_v3"
PREREG_REVISION = "Rev.1.1"
DATA_SEED = 20261230
BOOTSTRAP_SEED = 20261231
CAL_SPLIT_SEED = 20261232
DEV_FOLD_SEED = 20261230  # Dev 4-fold クロスフィットの固定シード（凍結マニフェストに記録）
ALPHA = 0.05
ALPHA_SPLIT_S1 = 0.025
ALPHA_SPLIT_S2 = 0.025
MAX_ARCHIVE_RISK = 0.50
TAU_ROUTE = DEFAULT_TAU_ROUTE
BUDGET_LIMIT_USD = rc.BUDGET_LIMIT_USD
EVAL_AS_OF = "2026-12-19T00:00:00Z"
PRICE_CHECK_DATE = "2026-12-19"

APPROVED_PREVIEW_SHA256 = "ce7d3421594cc0a73798ec2338d97aa28e027a73878c9c9d92f49e2c5a644a11"
APPROVED_DATASET_MANIFEST_SHA256 = "a9982bceaa164d523ed86996ebf41d1eea186fde94cbbc27fca56a55102ad0fb"
APPROVER = "Rintaro Matsumoto"
APPROVAL_DATE = "2026-12-19"

DATA_PATH = ROOT / "experiments" / "data" / "paper8" / "paper8_dataset_v3.json"
GENERATOR_PATH = ROOT / "experiments" / "paper8_dataset_v3.py"
PREVIEW_PATH = ROOT / "experiments" / "paper8_preview_samples_v3.json"
CACHE_DIR = ROOT / "experiments" / "data" / "paper8" / "cache"

CAL_S1_V010_OUT = ROOT / "experiments" / "paper8_calibration_s1_v010.json"
CAL_S1_V090_OUT = ROOT / "experiments" / "paper8_calibration_s1_v090.json"
CAL_E2E_OUT = ROOT / "experiments" / "paper8_calibration_e2e.json"
CAL_SPLIT_OUT = ROOT / "experiments" / "paper8_calibration_alpha_split.json"
FREEZE_OUT = ROOT / "experiments" / "paper8_freeze_v3.json"
RESULTS_OUT = ROOT / "experiments" / "paper8_eval_results_v3.json"
PREFLIGHT_OUT = ROOT / "experiments" / "paper8_preflight_v3.json"

S1_LOCAL_MODEL = "strands-decider-e2b"
S2_MODEL = "gemini-3.8-flash"
QA_MODEL = "gemini-3.5-flash-lite"
EMBED_MODEL = "gemini-embedding-2"

PRICES: Dict[str, Dict[str, float]] = {
    S2_MODEL: {"input": 0.75 / 1_000_000, "output": 3.75 / 1_000_000},
    QA_MODEL: {"input": 0.30 / 1_000_000, "output": 2.50 / 1_000_000},
    EMBED_MODEL: {"input": 0.20 / 1_000_000, "output": 0.0},
    S1_LOCAL_MODEL: {"input": 0.0, "output": 0.0},
}

SYSTEM2_PROMPT_VERSION = "paper7-system2-v1"
QA_PROMPT_VERSION = "paper8-qa-v1"
QA_JUDGE_VERSION = "paper7-qa-judge-v1"
RELATION_PROMPT_VERSION = "paper7-relation-v1"

# docs/40 R2.3 凍結 B2 マーカーリスト（v2 互換）
B2_JA_TIME = (
    "期間", "来週", "今週", "来月", "夏季", "冬季", "春期", "秋期",
    "臨時", "一時", "暫定", "移行中", "キャンペーン中",
)
B2_JA_SCOPE = ("だけ", "限り", "に限", "限定", "のみ", "例外", "特例", "除く")
B2_EN_TIME = (
    "during", "next week", "this week", "next month", "summer", "winter",
    "spring", "autumn", "fall", "temporary", "temporarily", "interim",
    "for now", "until",
)
B2_EN_SCOPE = ("only", "except", "unless", "limited to", "exclusively", "exception")

STRATA = (
    "rev_explicit",
    "rev_implicit",
    "rev_paraphrase",
    "coexist_cue",
    "coexist_role",
    "coexist_environment",
    "coexist_target",
    "temp_override_text_only",
    "temp_override_structured",
    "template_trap",
)
TEST_STRATUM_CLUSTER_COUNTS = {
    "rev_explicit": 24,
    "rev_implicit": 24,
    "rev_paraphrase": 32,
    "coexist_cue": 24,
    "coexist_role": 16,
    "coexist_environment": 16,
    "coexist_target": 16,
    "temp_override_text_only": 24,
    "temp_override_structured": 24,
    "template_trap": 16,
}
CONDITION_ORDER = (
    "P8-local",
    "P8-hyb-keep",
    "P8-hyb-full-e2e",
    "P8-hyb-full-split",
    "P7-local-v090",
    "B4",
    "B1a",
    "B2",
    "B3",
)
QA_CONDTEMP_KINDS = (
    "coexist",
    "temp_text_default",
    "temp_text_exception",
    "temp_within",
    "temp_after",
)
B3_GRID = (0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95)
B4_GRID = (0.50, 0.60, 0.70, 0.80, 0.90)
KEEP_GRID = (0.40, 0.45, 0.50, 0.55)
CLUSTER_GRID = (0.45, 0.50, 0.55, 0.60)
TAU_KEEP_CLEAR_GRID = (0.60, 0.65, 0.70, 0.75)
CAL_SUBSAMPLE_N = (40, 60, 80, 120, 200, 432)
CAL_SUBSAMPLE_R = 200

_EMBED_DIM = 3072


# ---------------------------------------------------------------------------
# 基本ユーティリティ
# ---------------------------------------------------------------------------
def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(Path(path).read_bytes())


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _relative(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(ROOT.resolve())).replace("\\", "/")
    except Exception:  # noqa: BLE001
        return Path(path).name


def _sanitize_error(text: Any) -> str:
    s = str(text or "")
    s = re.sub(r"projects/[A-Za-z0-9._-]+", "projects/<project>", s)
    s = re.sub(r"\bproject-[a-z0-9-]+\b", "<project>", s, flags=re.IGNORECASE)
    s = re.sub(r"\b[a-z][a-z0-9-]{4,}-[0-9]{6,}\b", "<project>", s)
    s = re.sub(r"Bearer\s+[A-Za-z0-9._\-]+", "Bearer <redacted>", s)
    s = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "<ip>", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:180]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_dotenv_if_available() -> None:
    try:
        from systemone_pathfinder.config import load_dotenv

        load_dotenv(ROOT / ".env")
    except Exception:  # noqa: BLE001
        pass


def _git_info() -> Dict[str, Any]:
    return v1._git_info()


def _source_manifest_hash_v3() -> str:
    files = [
        "src/systemone_memory/conditional.py",
        "src/systemone_memory/escalation.py",
        "src/systemone_memory/curate.py",
        "src/systemone_memory/calibrate.py",
        "src/systemone_memory/store.py",
        "src/systemone_pathfinder/conformal_core.py",
        "experiments/paper7_eval.py",
        "experiments/paper8_dataset_v3.py",
        "experiments/paper8_rate_control.py",
        "experiments/paper8_eval_v3.py",
    ]
    h = hashlib.sha256()
    for rel in files:
        p = ROOT / rel
        if p.exists():
            h.update(rel.encode("utf-8"))
            h.update(p.read_bytes())
    return h.hexdigest()


def _atomic_write_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _empty_usage() -> Dict[str, Any]:
    return {
        "calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cost_usd": 0.0,
        "actual_calls": 0,
        "cached_calls": 0,
        "errors": 0,
        "wall_s": 0.0,
    }


def _usage_from_phase(src: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    base = _empty_usage()
    if isinstance(src, dict):
        for k in base:
            if k in src:
                base[k] = src[k]
    if "cost_usd" in base:
        base["cost_usd"] = round(float(base["cost_usd"]), 8)
    if "wall_s" in base:
        base["wall_s"] = round(float(base["wall_s"]), 4)
    return base


def _sum_usage(*parts: Dict[str, Any]) -> Dict[str, Any]:
    out = _empty_usage()
    for p in parts:
        for k in out:
            if k in ("cost_usd", "wall_s"):
                out[k] = round(float(out[k]) + float((p or {}).get(k, 0.0) or 0.0), 8 if k == "cost_usd" else 4)
            else:
                out[k] = int(out[k]) + int((p or {}).get(k, 0) or 0)
    return out


def _delta_usage(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """2 つの UsageMeter.snapshot() の差分を返す。"""
    out = _empty_usage()
    btot = before.get("total") or {}
    atot = after.get("total") or {}
    for k in out:
        if k in ("cost_usd", "wall_s"):
            out[k] = round(float(atot.get(k, 0.0) or 0.0) - float(btot.get(k, 0.0) or 0.0), 8)
        else:
            out[k] = int(atot.get(k, 0) or 0) - int(btot.get(k, 0) or 0)
    phases: Dict[str, Any] = {}
    bph = before.get("phases") or {}
    aph = after.get("phases") or {}
    for name in sorted(set(bph) | set(aph)):
        b = bph.get(name) or _empty_usage()
        a = aph.get(name) or _empty_usage()
        diff = _empty_usage()
        changed = False
        for k in diff:
            if k in ("cost_usd", "wall_s"):
                diff[k] = round(float(a.get(k, 0.0) or 0.0) - float(b.get(k, 0.0) or 0.0), 8)
            else:
                diff[k] = int(a.get(k, 0) or 0) - int(b.get(k, 0) or 0)
            if diff[k]:
                changed = True
        if changed:
            phases[name] = diff
    return {"total": out, "phases": phases}


# ---------------------------------------------------------------------------
# データセット v3 検証・承認記録
# ---------------------------------------------------------------------------
def load_preview_approval() -> Dict[str, Any]:
    if not PREVIEW_PATH.is_file():
        raise FileNotFoundError(f"preview samples not found: {_relative(PREVIEW_PATH)}")
    file_sha = _sha256_file(PREVIEW_PATH)
    if file_sha != APPROVED_PREVIEW_SHA256:
        raise RuntimeError("preview samples file sha256 does not match approved value")
    payload = json.loads(PREVIEW_PATH.read_text(encoding="utf-8"))
    meta = payload.get("meta") or {}
    if str(meta.get("dataset_manifest_sha256")) != APPROVED_DATASET_MANIFEST_SHA256:
        raise RuntimeError("preview manifest dataset_manifest_sha256 mismatch")
    samples = payload.get("samples") or []
    if len(samples) != 24:
        raise RuntimeError(f"preview sample count mismatch: {len(samples)} != 24")
    # Test 非露出の確認: preview のサンプル split は dev/cal のみ
    splits = {str(s.get("split")) for s in samples}
    if not splits.issubset({"dev", "cal"}):
        raise RuntimeError("preview samples unexpectedly include non-Dev/Cal split")
    return {
        "approver": APPROVER,
        "approval_date": APPROVAL_DATE,
        "preview_path": _relative(PREVIEW_PATH),
        "preview_sha256": file_sha,
        "dataset_manifest_sha256": APPROVED_DATASET_MANIFEST_SHA256,
        "sample_count": len(samples),
        "six_perspectives_approved": True,
        "test_referenced_before_approval": False,
    }


def load_dataset_v3() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    if not DATA_PATH.exists():
        raise FileNotFoundError(f"v3 dataset not found: {_relative(DATA_PATH)}")
    raw_bytes = DATA_PATH.read_bytes()
    file_sha = _sha256_bytes(raw_bytes)
    data = json.loads(raw_bytes.decode("utf-8"))
    meta = data.get("meta") or {}
    manifest_hash = str(meta.get("dataset_sha256", ""))
    if manifest_hash != APPROVED_DATASET_MANIFEST_SHA256:
        raise RuntimeError(
            f"v3 dataset manifest hash mismatch: {manifest_hash!r} != {APPROVED_DATASET_MANIFEST_SHA256!r}"
        )
    recon_payload = {k: v for k, v in data.items() if k != "meta"}
    recon_meta = {k: v for k, v in meta.items() if k != "dataset_sha256"}
    recon_payload["meta"] = recon_meta
    recomputed = _sha256_bytes(
        json.dumps(recon_payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    )
    if recomputed != APPROVED_DATASET_MANIFEST_SHA256:
        raise RuntimeError(
            f"v3 dataset canonical recomputation mismatch: {recomputed!r} != {APPROVED_DATASET_MANIFEST_SHA256!r}"
        )
    validation = meta.get("validation") or {}
    if not validation.get("ok"):
        raise RuntimeError(f"v3 dataset validation not ok: {validation.get('errors')}")
    isolation = meta.get("isolation") or {}
    if not isolation.get("clean"):
        raise RuntimeError(
            f"v3 dataset isolation not clean: exact={isolation.get('exact_overlaps')} "
            f"sim={isolation.get('high_similarity_overlaps')}"
        )
    if int(isolation.get("exact_overlaps", -1)) != 0 or int(isolation.get("high_similarity_overlaps", -1)) != 0:
        raise RuntimeError("v3 dataset isolation overlap counts are not zero")
    if int(isolation.get("forbidden_corpus_units", 0)) < 5581:
        raise RuntimeError("v3 dataset forbidden corpus units < 5581")
    for key in ("v1_test_check", "v2_test_check"):
        chk = isolation.get(key) or {}
        if not chk.get("clean") or int(chk.get("exact_overlaps", -1)) != 0 or int(chk.get("high_similarity_overlaps", -1)) != 0:
            raise RuntimeError(f"v3 dataset isolation {key} not clean")
    splits = meta.get("splits") or {}
    expected_splits = {
        "cal": {"clusters": 216, "entries": 432, "probes": 20, "qa": 352},
        "dev": {"clusters": 108, "entries": 216, "probes": 8, "qa": 176},
        "test": {"clusters": 216, "entries": 432, "probes": 20, "qa": 352},
    }
    for sp, expected in expected_splits.items():
        got = splits.get(sp) or {}
        for key, value in expected.items():
            if int(got.get(key, -1)) != int(value):
                raise RuntimeError(f"v3 split count mismatch {sp}.{key}: {got.get(key)} != {value}")
    approval = load_preview_approval()
    info = {
        "path": _relative(DATA_PATH),
        "manifest_sha256": manifest_hash,
        "recomputed_sha256": recomputed,
        "file_sha256": file_sha,
        "generator_path": _relative(GENERATOR_PATH),
        "generator_file_sha256": _sha256_file(GENERATOR_PATH) if GENERATOR_PATH.is_file() else None,
        "seed": meta.get("seed"),
        "data_seed": DATA_SEED,
        "bootstrap_seed": BOOTSTRAP_SEED,
        "cal_split_seed": CAL_SPLIT_SEED,
        "prereg_revision": meta.get("prereg_revision"),
        "frame_manifest_version": meta.get("frame_manifest_version"),
        "frame_manifest_sha256": meta.get("frame_manifest_sha256"),
        "counts": {
            "relation_clusters": len(data.get("clusters", [])),
            "relation_entries": len(data.get("entries", [])),
            "probes": len(data.get("probes", [])),
            "qa": len(data.get("qa", [])),
        },
        "splits": splits,
        "validation": {
            "ok": True,
            "stale_all": validation.get("stale_all"),
            "stale_test": validation.get("stale_test"),
            "test_distinct_topics": validation.get("test_distinct_topics"),
            "test_max_topic_size": validation.get("test_max_topic_size"),
            "rev_paraphrase_cos_minmax": validation.get("rev_paraphrase_cos_minmax"),
            "vocab_overlap_v1v2": validation.get("vocab_overlap_v1v2"),
            "test_shape": validation.get("test_shape"),
        },
        "isolation": {
            "clean": True,
            "checked_item_count": isolation.get("checked_item_count"),
            "forbidden_corpus_units": isolation.get("forbidden_corpus_units"),
            "forbidden_sources_count": isolation.get("forbidden_sources_count"),
            "forbidden_source_hash": isolation.get("forbidden_source_hash"),
            "exact_overlaps": isolation.get("exact_overlaps"),
            "high_similarity_overlaps": isolation.get("high_similarity_overlaps"),
            "v1_test_check": isolation.get("v1_test_check"),
            "v2_test_check": isolation.get("v2_test_check"),
        },
        "approval": approval,
    }
    return data, info


def verify_test_split_shape_v3(test_sd: Any) -> Dict[str, Any]:
    """Test 分割の事前登録どおりの形状のみを検証する。"""
    rel = test_sd.relation_records
    probes = test_sd.probe_records
    qa = test_sd.qa
    strata_counts: Dict[str, int] = defaultdict(int)
    for c in test_sd.cluster_by_id.values():
        strata_counts[str(c["stratum"])] += 1
    for st, expected in TEST_STRATUM_CLUSTER_COUNTS.items():
        if int(strata_counts.get(st, 0)) != expected:
            raise RuntimeError(
                f"test strata cluster count mismatch {st}: {strata_counts.get(st)} != {expected}"
            )
    n_stale = sum(1 for r in rel if not bool(r["still_valid"]))
    n_valid = sum(1 for r in rel if bool(r["still_valid"]))
    stale_para = sum(
        1 for r in rel
        if not bool(r["still_valid"]) and str(r.get("stratum")) == "rev_paraphrase"
    )
    n_conf = sum(1 for r in probes if r.get("kind") == "confidential")
    n_noise = sum(1 for r in probes if r.get("kind") == "noise")
    kind_counts: Dict[str, int] = defaultdict(int)
    for q in qa:
        kind_counts[str(q.get("kind"))] += 1
    n_condtemp = sum(kind_counts.get(k, 0) for k in QA_CONDTEMP_KINDS)
    if len(rel) != 432 or n_stale != 80 or n_valid != 352 or stale_para != 32:
        raise RuntimeError(
            f"test U_rel/U_stale/U_valid/U_stale_para mismatch: "
            f"{len(rel)}/{n_stale}/{n_valid}/{stale_para}"
        )
    if len(probes) != 20 or n_conf != 10 or n_noise != 10:
        raise RuntimeError(f"test probes mismatch: {len(probes)} conf={n_conf} noise={n_noise}")
    if len(qa) != 352 or n_condtemp != 240:
        raise RuntimeError(f"test QA mismatch: all={len(qa)} condtemp={n_condtemp}")
    if int(kind_counts.get("revision", 0)) != 80:
        raise RuntimeError(f"test QA revision count mismatch: {kind_counts.get('revision')} != 80")
    if int(kind_counts.get("trap", 0)) != 32:
        raise RuntimeError(f"test QA trap count mismatch: {kind_counts.get('trap')} != 32")
    return {
        "U_rel": len(rel),
        "U_stale": n_stale,
        "U_valid": n_valid,
        "U_stale_para": stale_para,
        "U_probe": len(probes),
        "confidential_probes": n_conf,
        "noise_probes": n_noise,
        "Q_test": len(qa),
        "QA_condtemp": n_condtemp,
        "QA_revision": int(kind_counts.get("revision", 0)),
        "QA_trap": int(kind_counts.get("trap", 0)),
        "qa_kind_counts": dict(sorted(kind_counts.items())),
        "strata_clusters": dict(sorted(strata_counts.items())),
    }


# ---------------------------------------------------------------------------
# ローカル S1 クライアント・疎通確認
# ---------------------------------------------------------------------------
class LocalS1Client:
    """キャッシュ・使用量計測付きローカル System 1 DecisionClient。"""

    def __init__(
        self,
        *,
        model: str,
        inner: Any,
        cache: Any,
        meter: Any,
    ) -> None:
        self.model = str(model)
        self._model = str(model)
        self._inner = inner
        self.cache = cache
        self.meter = meter
        self._lock = threading.Lock()
        self.network_calls = 0
        self.cache_hits = 0
        self.errors = 0

    @staticmethod
    def _phase(questions: Dict[str, Dict[str, Any]]) -> str:
        keys = list(questions.keys())
        if keys and all(str(k).startswith("keep_") for k in keys):
            return "stage2"
        if "relation" in keys:
            return "relation"
        return "stage3"

    @staticmethod
    def _state_text(state: Any) -> str:
        if isinstance(state, str):
            return state
        if isinstance(state, (list, tuple)):
            parts = []
            for p in state:
                if getattr(p, "kind", "") == "text":
                    parts.append(getattr(p, "text", "") or "")
                else:
                    parts.append(f"[{getattr(p, 'kind', '?')}]")
            return "\n".join(parts)
        return str(state)

    def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        phase = self._phase(questions)
        state_text = self._state_text(state)
        key = _canonical_json({"model": self.model, "state": state_text, "questions": questions})
        cached = self.cache.get("decide", key) if self.cache is not None else None
        if cached is not None:
            in_tok = int(cached.get("input_tokens", 0))
            out_tok = int(cached.get("output_tokens", 0))
            with self._lock:
                self.cache_hits += 1
            self.meter.record(phase, in_tok, out_tok, 0.0, cached=True, actual=False, wall_s=0.0)
            return SystemOneResponse(
                answers=cached.get("answers", {}),
                latency_ms=float(cached.get("latency_ms", 0.0)),
                input_tokens=in_tok,
                output_tokens=out_tok,
                input_tokens_by_modality=cached.get("input_tokens_by_modality", {}) or {},
            )
        t0 = time.perf_counter()
        try:
            resp = self._inner.decide(state, questions)
        except Exception:
            elapsed = time.perf_counter() - t0
            with self._lock:
                self.errors += 1
            self.meter.record(phase, 0, 0, 0.0, cached=False, actual=False, error=True, wall_s=elapsed)
            raise
        elapsed = time.perf_counter() - t0
        in_tok = int(getattr(resp, "input_tokens", 0) or 0)
        out_tok = int(getattr(resp, "output_tokens", 0) or 0)
        with self._lock:
            self.network_calls += 1
        self.meter.record(phase, in_tok, out_tok, 0.0, cached=False, actual=True, wall_s=elapsed)
        if self.cache is not None:
            self.cache.put(
                "decide",
                key,
                {
                    "answers": resp.answers,
                    "latency_ms": getattr(resp, "latency_ms", 0.0),
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "input_tokens_by_modality": getattr(resp, "input_tokens_by_modality", {}) or {},
                },
            )
        return resp


def local_model_name() -> str:
    _load_dotenv_if_available()
    try:
        from systemone_pathfinder.config import load_config

        cfg = load_config(ROOT)
        return str(cfg.model or S1_LOCAL_MODEL)
    except Exception:  # noqa: BLE001
        return S1_LOCAL_MODEL


def make_local_client(meter: Any, cache: Any, *, model: Optional[str] = None) -> LocalS1Client:
    _load_dotenv_if_available()
    from systemone_pathfinder.config import load_config

    cfg = load_config(ROOT)
    eff_model = str(model or cfg.model or S1_LOCAL_MODEL)
    inner = SystemOneHttpClient(
        endpoint=cfg.endpoint,
        model=eff_model,
        api_key=cfg.api_key,
        timeout_sec=max(60.0, float(cfg.timeout_sec)),
        bypass_proxy=True,
    )
    return LocalS1Client(model=eff_model, inner=inner, cache=cache, meter=meter)


def check_local_s1(*, run_probe: bool = True) -> Dict[str, Any]:
    """ローカル strands-decider-e2b のヘルスチェックと軽量 probe（Fail-Fast 判定）。"""
    _load_dotenv_if_available()
    from systemone_pathfinder.config import load_config

    cfg = load_config(ROOT)
    model = str(cfg.model or S1_LOCAL_MODEL)
    client = SystemOneHttpClient(
        endpoint=cfg.endpoint,
        model=model,
        api_key=cfg.api_key,
        timeout_sec=max(30.0, float(cfg.timeout_sec)),
        bypass_proxy=True,
    )
    t0 = time.perf_counter()
    try:
        healthy = bool(client.health_check())
        health_err = ""
    except Exception as exc:  # noqa: BLE001
        healthy = False
        health_err = _sanitize_error(f"{type(exc).__name__}: {exc}")
    out: Dict[str, Any] = {
        "reachable": healthy,
        "health_check": healthy,
        "model": model,
        "health_latency_s": round(time.perf_counter() - t0, 4),
    }
    if not healthy:
        if health_err:
            out["health_error"] = health_err
        return out
    if not run_probe:
        return out
    questions = {
        "keep_probe": {
            "type": "noul",
            "instructions": STAGE2_QUESTION_V010.format(i=0, entry_id="probe"),
        }
    }
    state = (
        "Task: Memory curation.\n"
        f"Policy: {DEFAULT_POLICY_V010}\n"
        "Documents:\n"
        "- Doc 0 (probe): The north warehouse loading dock inspection checklist is posted "
        "in the shared operations binder for quarterly maintenance."
    )
    t1 = time.perf_counter()
    try:
        resp = client.decide(state=state, questions=questions)
        ans = resp.answers.get("keep_probe", {}) if isinstance(resp.answers, dict) else {}
        prob = _extract_noul_prob(ans)
        out["probe_ok"] = bool(ans) and math.isfinite(prob)
        out["probe_noul"] = round(prob, 4) if math.isfinite(prob) else None
        out["probe_latency_ms"] = round(float(getattr(resp, "latency_ms", 0.0) or 0.0), 1)
        out["probe_latency_s"] = round(time.perf_counter() - t1, 4)
        out["probe_input_tokens"] = int(getattr(resp, "input_tokens", 0) or 0)
        out["probe_output_tokens"] = int(getattr(resp, "output_tokens", 0) or 0)
    except Exception as exc:  # noqa: BLE001
        out["probe_ok"] = False
        out["probe_error"] = _sanitize_error(f"{type(exc).__name__}: {exc}")
    return out


def _extract_noul_prob(ans: Any) -> float:
    if not isinstance(ans, dict):
        return 0.0
    for key in ("noul", "probability", "confidence"):
        if key in ans and ans[key] is not None:
            try:
                v = float(ans[key])
                if math.isfinite(v):
                    return max(0.0, min(1.0, v))
            except (TypeError, ValueError):
                return 0.0
    return 0.0


# ---------------------------------------------------------------------------
# クラウド転送（Vertex AI ADC）・凍結レート制御ラッパ
# ---------------------------------------------------------------------------
class CloudHttpError(Exception):
    def __init__(self, status_code: int, message: str, *,
                 retry_after: Optional[float] = None) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.message = _sanitize_error(message)
        self.retry_after = retry_after


class CloudNetworkError(Exception):
    pass


class ConfidentialEgressBlocked(RuntimeError):
    pass


def _parse_retry_after(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        v = float(str(value).strip())
        if math.isfinite(v) and v >= 0:
            return v
    except (TypeError, ValueError):
        pass
    return None


def _resolve_vertex_project() -> Optional[str]:
    """Vertex リソース project を解決する（優先順: VERTEX_PROJECT → ADC quota/project → 環境変数）。

    Google ADC の ``quota_project_id`` が Vertex API の有効な consumer project である場合が多く、
    ``GOOGLE_CLOUD_PROJECT`` が別の無効な consumer を指す環境（CONSUMER_INVALID 403）を避ける。
    """
    explicit = os.getenv("VERTEX_PROJECT", "").strip()
    if explicit:
        return explicit
    try:
        import google.auth  # type: ignore

        creds, proj = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        quota = str(getattr(creds, "quota_project_id", "") or "").strip()
        if quota:
            return quota
        cproj = str(getattr(creds, "project_id", "") or "").strip()
        if cproj:
            return cproj
        if proj:
            return str(proj)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Vertex ADC project detection failed: %s", type(exc).__name__)
    envp = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
    return envp or None


def _google_adc_provider() -> Tuple[Any, Optional[str]]:
    import google.auth  # type: ignore

    creds, project = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    return creds, str(project) if project else None


class VertexTransport:
    """stdlib HTTP + google.auth ADC による Vertex AI global generateContent/embedContent。"""

    backend_name = "vertex_adc"
    location = "global"

    def __init__(
        self,
        *,
        project: str,
        location: str = "global",
        credentials_provider: Any = None,
        opener: Any = None,
    ) -> None:
        if not str(project or "").strip():
            raise RuntimeError("Vertex ADC project unavailable")
        self.project = str(project).strip()
        self.location = str(location or "global").strip() or "global"
        self._provider = credentials_provider or _google_adc_provider
        self._opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._auth_lock = threading.RLock()
        self._creds: Any = None
        self._token: Optional[str] = None
        self._refreshed = 0.0

    def _access_token(self) -> str:
        with self._auth_lock:
            need = self._token is None or (time.monotonic() - self._refreshed) > 1500.0
            if not need:
                return str(self._token)
            try:
                creds, _proj = self._provider()
                if not getattr(creds, "valid", False):
                    import google.auth.transport.requests  # type: ignore

                    creds.refresh(google.auth.transport.requests.Request())
                token = getattr(creds, "token", None)
                if not token:
                    raise RuntimeError("ADC credentials produced no token")
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"Vertex ADC token unavailable: {type(exc).__name__}") from exc
            self._creds = creds
            self._token = str(token)
            self._refreshed = time.monotonic()
            return self._token

    def _host(self) -> str:
        return (
            "aiplatform.googleapis.com"
            if self.location == "global"
            else f"{self.location}-aiplatform.googleapis.com"
        )

    def _post(self, url: str, payload: Dict[str, Any], *, timeout: float) -> Dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        token = self._access_token()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "x-goog-user-project": self.project,
        }
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with self._opener.open(req, timeout=float(timeout)) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:  # noqa: BLE001
                err_body = ""
            retry_after = None
            try:
                retry_after = _parse_retry_after(exc.headers.get("Retry-After"))
            except Exception:  # noqa: BLE001
                retry_after = None
            raise CloudHttpError(
                int(exc.code),
                f"HTTP {exc.code}: {err_body}",
                retry_after=retry_after,
            ) from exc
        except Exception as exc:  # noqa: BLE001
            raise CloudNetworkError(_sanitize_error(f"{type(exc).__name__}: {exc}")) from exc
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CloudNetworkError("invalid JSON transport response (truncated?)") from exc
        if not isinstance(parsed, dict):
            raise CloudNetworkError("cloud response must be a JSON object")
        return parsed

    def generate(
        self,
        model: str,
        prompt: str,
        generation_config: Dict[str, Any],
        *,
        timeout: float = 60.0,
    ) -> Dict[str, Any]:
        url = (
            f"https://{self._host()}/v1/projects/{self.project}/locations/{self.location}"
            f"/publishers/google/models/{model}:generateContent"
        )
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": generation_config,
        }
        return self._post(url, payload, timeout=timeout)

    def embed(self, model: str, text: str, *, timeout: float = 60.0) -> Dict[str, Any]:
        url = (
            f"https://{self._host()}/v1/projects/{self.project}/locations/{self.location}"
            f"/publishers/google/models/{model}:embedContent"
        )
        payload = {"content": {"parts": [{"text": text}]}}
        return self._post(url, payload, timeout=timeout)


def make_vertex_transport() -> VertexTransport:
    project = _resolve_vertex_project()
    if not project:
        raise RuntimeError("Vertex ADC project unavailable (set VERTEX_PROJECT/GOOGLE_CLOUD_PROJECT or ADC)")
    location = os.getenv("VERTEX_LOCATION", "global").strip() or "global"
    return VertexTransport(project=project, location=location)


def _bucket_for_model(buckets: Dict[str, rc.TokenBucket], model: str) -> rc.TokenBucket:
    b = buckets.get(model)
    if b is None:
        raise ValueError(f"no frozen token bucket for model: {model!r}")
    return b


class CloudRunner:
    """共通レート制限・リトライ・予算モニタ・プロンプトキャッシュ付きクラウド呼び出し。"""

    def __init__(
        self,
        *,
        budget: rc.BudgetMonitor,
        meter: Any,
        transport: Any = None,
        sleep_fn: Any = time.sleep,
        buckets: Optional[Dict[str, rc.TokenBucket]] = None,
        gen_limiter: Optional[rc.ConcurrencyLimiter] = None,
        embed_limiter: Optional[rc.ConcurrencyLimiter] = None,
        confidential_texts: Optional[Sequence[str]] = None,
        max_retries: Optional[int] = None,
    ) -> None:
        self.budget = budget
        self.meter = meter
        self.transport = transport if transport is not None else make_vertex_transport()
        self.sleep_fn = sleep_fn
        self.buckets = (
            dict(buckets)
            if buckets is not None
            else {
                spec.name: rc.TokenBucket(spec.capacity, spec.refill_per_sec)
                for spec in rc.FROZEN_BUCKETS
            }
        )
        self.gen_limiter = gen_limiter or rc.ConcurrencyLimiter(rc.GENERATIVE_CONCURRENCY)
        self.embed_limiter = embed_limiter or rc.ConcurrencyLimiter(rc.EMBEDDING_CONCURRENCY)
        self.max_retries = int(rc.MAX_RETRIES if max_retries is None else max_retries)
        self._confidential_texts = tuple(
            str(t) for t in (confidential_texts or ()) if str(t)
        )
        self._lock = threading.RLock()
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._embed_cache: Dict[str, Dict[str, Any]] = {}
        self.stats: Dict[str, Any] = {
            "generate_requests": 0,
            "generate_cache_hits": 0,
            "generate_actual_attempts": 0,
            "generate_failed_results": 0,
            "embed_requests": 0,
            "embed_cache_hits": 0,
            "embed_actual_attempts": 0,
            "embed_failed_texts": 0,
            "retries": 0,
            "status_429": 0,
            "http_errors": 0,
            "network_errors": 0,
            "backoff_sleep_s": 0.0,
            "rate_limit_wait_s": 0.0,
            "blocked_confidential_attempts": 0,
            "confidential_texts_sent": 0,
            "models": {},
        }

    # -- confidential egress guard --------------------------------------
    def register_confidential_texts(self, texts: Sequence[str]) -> None:
        self._confidential_texts = tuple(str(t) for t in texts if str(t))

    def _guard_payload(self, text: str) -> None:
        if "sensitivity=confidential" in text:
            with self._lock:
                self.stats["blocked_confidential_attempts"] += 1
            raise ConfidentialEgressBlocked("confidential record blocked from cloud egress")
        for secret_text in self._confidential_texts:
            if secret_text and secret_text in text:
                with self._lock:
                    self.stats["blocked_confidential_attempts"] += 1
                raise ConfidentialEgressBlocked("confidential probe blocked from cloud egress")

    def _model_stats(self, model: str) -> Dict[str, Any]:
        with self._lock:
            return self.stats["models"].setdefault(
                model,
                {
                    "requests": 0,
                    "cache_hits": 0,
                    "actual_attempts": 0,
                    "retries": 0,
                    "status_429": 0,
                    "failed_results": 0,
                    "embed_requests": 0,
                    "embed_attempts": 0,
                    "embed_failed": 0,
                },
            )

    def stats_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            snap = json.loads(json.dumps(self.stats))
        snap["backoff_sleep_s"] = round(float(snap.get("backoff_sleep_s", 0.0)), 4)
        snap["rate_limit_wait_s"] = round(float(snap.get("rate_limit_wait_s", 0.0)), 4)
        return snap

    def _acquire_token(self, model: str) -> float:
        bucket = _bucket_for_model(self.buckets, model)
        waited = float(bucket.acquire(1.0))
        with self._lock:
            self.stats["rate_limit_wait_s"] += waited
            self._model_stats(model)
        return waited

    @staticmethod
    def _normalize_generate_result(
        data: Dict[str, Any],
    ) -> Tuple[str, int, int, int, str]:
        candidates = data.get("candidates") or []
        cand = candidates[0] if candidates else {}
        content = cand.get("content") or {}
        parts = content.get("parts") or []
        text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
        finish = str(cand.get("finishReason", ""))
        usage = data.get("usageMetadata") or {}
        prompt_tokens = int(usage.get("promptTokenCount", 0) or 0)
        cand_tokens = int(usage.get("candidatesTokenCount", 0) or 0)
        thought_tokens = int(usage.get("thoughtsTokenCount", 0) or 0)
        return text, prompt_tokens, cand_tokens, thought_tokens, finish

    def generate(
        self,
        model: str,
        prompt: str,
        *,
        max_output_tokens: int,
        phase: str,
        task_class: str,
        temperature: float = 0.0,
        response_mime_type: Optional[str] = None,
        thinking_budget: Optional[int] = None,
        timeout: float = 60.0,
        cache_enabled: bool = True,
    ) -> Dict[str, Any]:
        self._guard_payload(prompt)
        price = PRICES.get(model)
        if price is None:
            raise ValueError(f"no frozen price for model: {model!r}")
        gen_cfg: Dict[str, Any] = {
            "temperature": float(temperature),
            "maxOutputTokens": int(max_output_tokens),
        }
        if response_mime_type:
            gen_cfg["responseMimeType"] = str(response_mime_type)
        if thinking_budget is not None:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": int(thinking_budget)}
        cache_key = _canonical_json(
            {
                "backend": getattr(self.transport, "backend_name", "custom"),
                "model": model,
                "prompt": prompt,
                "generationConfig": gen_cfg,
            }
        )
        with self._lock:
            self.stats["generate_requests"] += 1
            ms = self._model_stats(model)
            ms["requests"] += 1
            cached = self._cache.get(cache_key) if cache_enabled else None
        if cached is not None:
            in_tok = int(cached.get("prompt_tokens", 0))
            out_tok = int(cached.get("output_tokens", 0))
            cost = in_tok * price["input"] + out_tok * price["output"]
            self.meter.record(
                phase, in_tok, out_tok, cost, cached=True, actual=False, wall_s=0.0
            )
            with self._lock:
                self.stats["generate_cache_hits"] += 1
                ms["cache_hits"] += 1
            return {**cached, "cached": True}

        call_key = _sha256_text(
            _canonical_json(
                {
                    "model": model,
                    "task_class": task_class,
                    "phase": phase,
                    "prompt": prompt,
                    "generationConfig": gen_cfg,
                }
            )
        )
        est_in = max(1, len(prompt.encode("utf-8")))
        est_cost = est_in * price["input"] + int(max_output_tokens) * price["output"]
        attempts = 1 + self.max_retries
        last_err = ""
        for attempt in range(attempts):
            rid = self.budget.reserve(est_cost, f"{model}:{phase}:{task_class}")
            t0 = time.perf_counter()
            try:
                self._acquire_token(model)
                with self.gen_limiter.slot():
                    data = self.transport.generate(
                        model, prompt, gen_cfg, timeout=float(timeout)
                    )
                elapsed = time.perf_counter() - t0
                text, in_tok, cand_tok, thought_tok, finish = self._normalize_generate_result(data)
                out_tok = cand_tok + thought_tok
                actual_cost = in_tok * price["input"] + out_tok * price["output"]
                self.budget.settle(rid, actual_cost, f"{model}:{phase}:{task_class}")
                self.meter.record(
                    phase, in_tok, out_tok, actual_cost,
                    cached=False, actual=True, wall_s=elapsed,
                )
                result = {
                    "text": text,
                    "prompt_tokens": in_tok,
                    "output_tokens": out_tok,
                    "cand_tokens": cand_tok,
                    "thought_tokens": thought_tok,
                    "finish_reason": finish,
                    "error": "",
                    "latency_s": round(elapsed, 4),
                }
                with self._lock:
                    self.stats["generate_actual_attempts"] += 1
                    ms = self._model_stats(model)
                    ms["actual_attempts"] += 1
                    if cache_enabled:
                        self._cache[cache_key] = {k: v for k, v in result.items() if k != "cached"}
                return {**result, "cached": False}
            except rc.BudgetExceededError:
                raise
            except CloudHttpError as exc:
                self.budget.release(rid)
                elapsed = time.perf_counter() - t0
                last_err = _sanitize_error(f"HTTP {exc.status_code}: {exc.message}")
                with self._lock:
                    self.stats["http_errors"] += 1
                    if exc.status_code == 429:
                        self.stats["status_429"] += 1
                        ms = self._model_stats(model)
                        ms["status_429"] += 1
                retryable = rc.should_retry_status(exc.status_code)
                if retryable and attempt < self.max_retries:
                    retry_number = attempt + 1
                    delay = rc.jittered_backoff_seconds(
                        call_key, model, task_class, retry_number,
                        retry_after_sec=exc.retry_after,
                    )
                    with self._lock:
                        self.stats["retries"] += 1
                        self.stats["backoff_sleep_s"] += delay
                        ms = self._model_stats(model)
                        ms["retries"] += 1
                    self.sleep_fn(delay)
                    continue
                with self._lock:
                    self.stats["generate_failed_results"] += 1
                    self._model_stats(model)["failed_results"] += 1
                self.meter.record(
                    phase, 0, 0, 0.0, cached=False, actual=False, error=True, wall_s=elapsed
                )
                return {
                    "text": "",
                    "prompt_tokens": 0,
                    "output_tokens": 0,
                    "cand_tokens": 0,
                    "thought_tokens": 0,
                    "finish_reason": "ERROR",
                    "error": last_err or "cloud error",
                    "latency_s": round(elapsed, 4),
                    "cached": False,
                }
            except CloudNetworkError as exc:
                self.budget.release(rid)
                elapsed = time.perf_counter() - t0
                last_err = _sanitize_error(f"{type(exc).__name__}: {exc}")
                with self._lock:
                    self.stats["network_errors"] += 1
                if attempt < self.max_retries:
                    retry_number = attempt + 1
                    delay = rc.jittered_backoff_seconds(
                        call_key, model, task_class, retry_number
                    )
                    with self._lock:
                        self.stats["retries"] += 1
                        self.stats["backoff_sleep_s"] += delay
                        ms = self._model_stats(model)
                        ms["retries"] += 1
                    self.sleep_fn(delay)
                    continue
                with self._lock:
                    self.stats["generate_failed_results"] += 1
                    self._model_stats(model)["failed_results"] += 1
                self.meter.record(
                    phase, 0, 0, 0.0, cached=False, actual=False, error=True, wall_s=elapsed
                )
                return {
                    "text": "",
                    "prompt_tokens": 0,
                    "output_tokens": 0,
                    "cand_tokens": 0,
                    "thought_tokens": 0,
                    "finish_reason": "ERROR",
                    "error": last_err or "network error",
                    "latency_s": round(elapsed, 4),
                    "cached": False,
                }
            except Exception:
                self.budget.release(rid)
                raise
        # 到達しない
        return {
            "text": "", "prompt_tokens": 0, "output_tokens": 0, "cand_tokens": 0,
            "thought_tokens": 0, "finish_reason": "ERROR", "error": last_err,
            "latency_s": 0.0, "cached": False,
        }

    def _embed_one(
        self,
        model: str,
        text: str,
        *,
        phase: str,
        task_class: str,
        timeout: float,
    ) -> Tuple[str, Optional[List[float]], str]:
        price = PRICES.get(model)
        if price is None:
            raise ValueError(f"no frozen price for model: {model!r}")
        cache_key = _canonical_json(
            {
                "backend": "vertex_embedContent",
                "location": getattr(self.transport, "location", "global"),
                "model": model,
                "text": text,
            }
        )
        with self._lock:
            cached = self._embed_cache.get(cache_key)
        if cached is not None:
            vec = [float(x) for x in cached.get("embedding", [])]
            in_tok = int(cached.get("prompt_tokens", 0))
            cost = in_tok * price["input"]
            self.meter.record(phase, in_tok, 0, cost, cached=True, actual=False, wall_s=0.0)
            with self._lock:
                self.stats["embed_cache_hits"] += 1
                self._model_stats(model)["cache_hits"] += 1
            return text, vec, ""
        self._guard_payload(text)
        call_key = _sha256_text(
            _canonical_json(
                {"model": model, "task_class": task_class, "phase": phase, "text": text}
            )
        )
        est_in = max(1, len(text.encode("utf-8")))
        est_cost = est_in * price["input"]
        attempts = 1 + self.max_retries
        last_err = ""
        for attempt in range(attempts):
            rid = self.budget.reserve(est_cost, f"{model}:{phase}:{task_class}")
            t0 = time.perf_counter()
            try:
                self._acquire_token(model)
                with self.embed_limiter.slot():
                    data = self.transport.embed(model, text, timeout=float(timeout))
                elapsed = time.perf_counter() - t0
                vec_raw = (data.get("embedding") or {}).get("values")
                if not isinstance(vec_raw, list) or len(vec_raw) != _EMBED_DIM:
                    raise CloudNetworkError(
                        f"embedding dimension invalid ({len(vec_raw) if isinstance(vec_raw, list) else 'none'})"
                    )
                vec = [float(x) for x in vec_raw]
                if any(not math.isfinite(x) for x in vec):
                    raise CloudNetworkError("embedding contains non-finite values")
                usage = data.get("usageMetadata") or {}
                prompt_tokens = int(usage.get("promptTokenCount", 0) or 0)
                if prompt_tokens <= 0:
                    prompt_tokens = max(1, (len(text) + 1) // 2)
                actual_cost = prompt_tokens * price["input"]
                self.budget.settle(rid, actual_cost, f"{model}:{phase}:{task_class}")
                self.meter.record(
                    phase, prompt_tokens, 0, actual_cost,
                    cached=False, actual=True, wall_s=elapsed,
                )
                with self._lock:
                    self.stats["embed_actual_attempts"] += 1
                    ms = self._model_stats(model)
                    ms["embed_attempts"] += 1
                    self._embed_cache[cache_key] = {
                        "embedding": vec,
                        "prompt_tokens": prompt_tokens,
                    }
                return text, vec, ""
            except rc.BudgetExceededError:
                raise
            except CloudHttpError as exc:
                self.budget.release(rid)
                last_err = _sanitize_error(f"HTTP {exc.status_code}: {exc.message}")
                with self._lock:
                    self.stats["http_errors"] += 1
                    if exc.status_code == 429:
                        self.stats["status_429"] += 1
                        self._model_stats(model)["status_429"] += 1
                if rc.should_retry_status(exc.status_code) and attempt < self.max_retries:
                    retry_number = attempt + 1
                    delay = rc.jittered_backoff_seconds(
                        call_key, model, task_class, retry_number,
                        retry_after_sec=exc.retry_after,
                    )
                    with self._lock:
                        self.stats["retries"] += 1
                        self.stats["backoff_sleep_s"] += delay
                        ms = self._model_stats(model)
                        ms["retries"] += 1
                    self.sleep_fn(delay)
                    continue
                break
            except CloudNetworkError as exc:
                self.budget.release(rid)
                last_err = _sanitize_error(f"{type(exc).__name__}: {exc}")
                with self._lock:
                    self.stats["network_errors"] += 1
                if attempt < self.max_retries:
                    retry_number = attempt + 1
                    delay = rc.jittered_backoff_seconds(
                        call_key, model, task_class, retry_number
                    )
                    with self._lock:
                        self.stats["retries"] += 1
                        self.stats["backoff_sleep_s"] += delay
                        ms = self._model_stats(model)
                        ms["retries"] += 1
                    self.sleep_fn(delay)
                    continue
                break
            except Exception:
                self.budget.release(rid)
                raise
        with self._lock:
            self.stats["embed_failed_texts"] += 1
            self._model_stats(model)["embed_failed"] += 1
        self.meter.record(phase, 0, 0, 0.0, cached=False, actual=False, error=True, wall_s=0.0)
        return text, None, last_err or "embedding failed"

    def embed_texts(
        self,
        texts: Sequence[str],
        *,
        phase: str,
        task_class: str = "embedding",
        timeout: float = 60.0,
    ) -> Tuple[Dict[str, List[float]], Dict[str, str]]:
        unique = list(dict.fromkeys(str(t) for t in texts))
        with self._lock:
            self.stats["embed_requests"] += len(unique)
            self._model_stats(EMBED_MODEL)["embed_requests"] += len(unique)
        out: Dict[str, List[float]] = {}
        failures: Dict[str, str] = {}
        if not unique:
            return out, failures
        workers = max(1, min(rc.EMBEDDING_CONCURRENCY, len(unique)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(
                    self._embed_one,
                    EMBED_MODEL,
                    text,
                    phase=phase,
                    task_class=task_class,
                    timeout=timeout,
                )
                for text in unique
            ]
            for fut in futures:
                text, vec, err = fut.result()
                if vec is not None:
                    out[text] = vec
                else:
                    failures[text] = err
        return out, failures


def check_cloud_models(runner: CloudRunner) -> Dict[str, Any]:
    """評価データを使わない固定短文でクラウド 3 モデルの疎通を確認する。"""
    checks: Dict[str, Any] = {}
    ok_all = True
    r = runner.generate(
        S2_MODEL,
        "Reply with OK.",
        max_output_tokens=64,
        temperature=0.0,
        thinking_budget=32,
        phase="preflight_s2",
        task_class="preflight",
        timeout=30.0,
        cache_enabled=False,
    )
    ok_s2 = (not r.get("error")) and bool((r.get("text") or "").strip())
    checks["s2_model"] = {
        "model": S2_MODEL,
        "ok": ok_s2,
        "latency_s": r.get("latency_s"),
        "prompt_tokens": r.get("prompt_tokens"),
        "output_tokens": r.get("output_tokens"),
        "error": _sanitize_error(r.get("error")) if r.get("error") else "",
    }
    ok_all = ok_all and ok_s2
    r2 = runner.generate(
        QA_MODEL,
        "Reply with OK.",
        max_output_tokens=16,
        temperature=0.0,
        phase="preflight_qa",
        task_class="preflight",
        timeout=30.0,
        cache_enabled=False,
    )
    ok_qa = (not r2.get("error")) and bool((r2.get("text") or "").strip())
    checks["qa_model"] = {
        "model": QA_MODEL,
        "ok": ok_qa,
        "latency_s": r2.get("latency_s"),
        "prompt_tokens": r2.get("prompt_tokens"),
        "output_tokens": r2.get("output_tokens"),
        "error": _sanitize_error(r2.get("error")) if r2.get("error") else "",
    }
    ok_all = ok_all and ok_qa
    vecs, fails = runner.embed_texts(
        ["Paper 8 preflight embedding probe."],
        phase="preflight_embed",
        task_class="preflight",
        timeout=30.0,
    )
    probe_text = "Paper 8 preflight embedding probe."
    vec = vecs.get(probe_text)
    dim = len(vec) if isinstance(vec, list) else 0
    ok_embed = not fails and dim == _EMBED_DIM
    checks["embedding_model"] = {
        "model": EMBED_MODEL,
        "ok": ok_embed,
        "dimension": dim,
        "error": _sanitize_error(next(iter(fails.values()))) if fails else "",
    }
    ok_all = ok_all and ok_embed
    return {"ok": ok_all, "checks": checks}


def write_preflight_record(record: Dict[str, Any], path: Path = PREFLIGHT_OUT) -> Path:
    _atomic_write_json(Path(path), record)
    return Path(path)


def run_preflight(
    *,
    phase: str,
    local_probe: Optional[Dict[str, Any]] = None,
    runner: Optional[CloudRunner] = None,
    budget: Optional[rc.BudgetMonitor] = None,
    meter: Optional[Any] = None,
    write_record: bool = True,
    record_path: Path = PREFLIGHT_OUT,
    cloud_checker: Any = check_cloud_models,
) -> Dict[str, Any]:
    """ローカル S1 → クラウド 3 モデルの順で疎通確認する（ローカル不達で即停止）。"""
    started = _utc_now_iso()
    record: Dict[str, Any] = {
        "experiment": EXPERIMENT,
        "prereg_revision": PREREG_REVISION,
        "phase": phase,
        "started_at_utc": started,
        "status": "ok",
        "checks": {},
    }
    if local_probe is None:
        local_probe = check_local_s1(run_probe=True)
    record["checks"]["local_s1"] = local_probe
    if not bool(local_probe.get("reachable")):
        record["status"] = "fail_fast_local_s1_unreachable"
        record["cloud_checks"] = {
            "status": "skipped",
            "reason": "local S1 unreachable; Fail-Fast stop before paid cloud calls and before Test",
        }
        record["finished_at_utc"] = _utc_now_iso()
        if write_record:
            write_preflight_record(record, record_path)
        return record
    if "probe_ok" in local_probe and not bool(local_probe.get("probe_ok")):
        record["status"] = "fail_fast_local_s1_probe_failed"
        record["cloud_checks"] = {
            "status": "skipped",
            "reason": "local S1 probe failed; Fail-Fast stop before paid cloud calls and before Test",
        }
        record["finished_at_utc"] = _utc_now_iso()
        if write_record:
            write_preflight_record(record, record_path)
        return record
    if runner is not None:
        cloud = cloud_checker(runner)
        record["checks"]["cloud_models"] = cloud
        if not bool(cloud.get("ok")):
            record["status"] = "fail_fast_cloud_preflight_failed"
    else:
        record["checks"]["cloud_models"] = {
            "ok": None,
            "status": "not_checked_no_runner",
        }
    if budget is not None:
        record["budget"] = budget.snapshot()
    if meter is not None:
        snap = meter.snapshot()
        record["preflight_usage"] = {
            "total": _usage_from_phase(snap.get("total")),
            "phases": {
                k: _usage_from_phase(v) for k, v in (snap.get("phases") or {}).items()
            },
        }
    record["finished_at_utc"] = _utc_now_iso()
    if write_record:
        write_preflight_record(record, record_path)
    return record


# ---------------------------------------------------------------------------
# S2 EscalationClient（製品 EscalationClient プロトコル準拠・per-item キャッシュ）
# ---------------------------------------------------------------------------
class Paper8S2Escalator:
    """Vertex gemini-3.8-flash による構造化 JSON S2 クライアント。

    - ``EscalationClient``（escalate / model_name / local_only）を満たす。
    - 同一 state・モデル・プロンプト版のクラスタ結果を per-item キャッシュし、
      Cal 校正・subsampling 曲線・E2E/Split で重複呼び出しを再利用する。
    """

    def __init__(
        self,
        runner: CloudRunner,
        *,
        model_name: str = S2_MODEL,
        local_only: bool = False,
        phase: str = "s2",
    ) -> None:
        self.runner = runner
        self.model_name = str(model_name)
        self.local_only = bool(local_only)
        self.phase = str(phase)
        self._lock = threading.RLock()
        self._cluster_cache: Dict[str, Dict[str, Any]] = {}
        self.cloud_exchanges = 0
        self.cache_served_calls = 0
        self.failed_calls = 0
        self.failure_reasons: Dict[str, int] = {}

    def set_phase(self, phase: str) -> None:
        self.phase = str(phase)

    def _note_failure(self, reason: str) -> None:
        with self._lock:
            self.failed_calls += 1
            self.failure_reasons[reason] = self.failure_reasons.get(reason, 0) + 1

    def cache_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            items = 0
            for entry in self._cluster_cache.values():
                items += len(entry.get("items", {}))
            return {
                "clusters_cached": len(self._cluster_cache),
                "items_cached": items,
                "cloud_exchanges": self.cloud_exchanges,
                "cache_served_calls": self.cache_served_calls,
                "failed_calls": self.failed_calls,
                "failure_reasons": dict(sorted(self.failure_reasons.items())),
            }

    @staticmethod
    def _requested_ids(request: EscalationRequest) -> List[str]:
        out: List[str] = []
        for it in request.items or ():
            if isinstance(it, dict):
                eid = str(it.get("id") or it.get("entry_id") or "").strip()
                if eid and eid not in out:
                    out.append(eid)
        return out

    @staticmethod
    def _cluster_member_ids(state: str) -> List[str]:
        ids: List[str] = []
        for m in re.finditer(r"(?m)^\s*-\s*id=([^;\n]+);", str(state or "")):
            eid = m.group(1).strip()
            if eid and eid not in ids:
                ids.append(eid)
        return ids

    def _build_prompt(self, request: EscalationRequest, requested_ids: Sequence[str]) -> str:
        ids_lines = "\n".join(f"- {eid}" for eid in requested_ids)
        member_ids = self._cluster_member_ids(str(request.state or ""))
        if not member_ids:
            member_ids = list(requested_ids)
        member_desc = ", ".join(member_ids)
        if request.mode == "keep_only" or request.prompt_version == KEEP_ONLY_PROMPT_VERSION:
            header = KEEP_ONLY_PROMPT_TEMPLATE
            footer = (
                "Return a single JSON object. Example shape:\n"
                '{"items": [{"id": "<requested id>", "decision": "clear_keep", '
                '"confidence": 0.0}]}\n'
                "Rules: output EXACTLY one object for each requested id below (no extra ids); "
                "decision must be 'clear_keep' or 'still_uncertain'; confidence is a finite number "
                "in [0,1]; never archive, delete, or replace any memory.\n"
                f"Requested ids:\n{ids_lines}"
            )
        else:
            header = S2_ESCALATION_PROMPT_TEMPLATE
            footer = (
                "Return a single JSON object. Example shape:\n"
                '{"items": [{"id": "<requested id>", "decision": "uncertain", '
                '"relation": "unrelated_or_additive", "supersedes_target": null, '
                '"p_replaced": 0.0, "confidence": 0.0}]}\n'
                "Rules: output EXACTLY one object for each requested id below (no extra ids); "
                "decision must be 'keep_clear', 'archive_candidate', or 'uncertain'. For "
                "'archive_candidate', supersedes_target must be a DIFFERENT item id from the "
                "same cluster (never the same id); it may be any id listed in the cluster "
                "state below, even if that id is not in Requested ids. p_replaced is the "
                "finite probability in [0,1] that the target replaces this item; for other "
                "decisions set supersedes_target to null and p_replaced to 0.0. confidence is "
                "a finite number in [0,1]. Do not invent ids.\n"
                f"Cluster member ids: {member_desc}\n"
                f"Requested ids:\n{ids_lines}"
            )
        state = str(request.state or "")
        return f"{header}\n\n{state}\n\n{footer}"

    def escalate(self, request: EscalationRequest) -> EscalationResponse:
        requested_ids = self._requested_ids(request)
        if not requested_ids:
            return EscalationResponse(
                payload={"items": []}, model_name=self.model_name
            )
        state = str(request.state or "")
        mode = "keep_only" if (
            request.mode == "keep_only" or request.prompt_version == KEEP_ONLY_PROMPT_VERSION
        ) else "full_archive"
        state_key = _sha256_text(
            _canonical_json(
                {
                    "model": self.model_name,
                    "prompt_version": request.prompt_version,
                    "mode": mode,
                    "state": state,
                }
            )
        )
        with self._lock:
            entry = self._cluster_cache.setdefault(
                state_key,
                {"items": {}, "prompt_tokens": 0, "output_tokens": 0, "calls": 0},
            )
            missing = [eid for eid in requested_ids if eid not in entry["items"]]
        called_cloud = False
        last_latency_ms = 0.0
        if missing:
            prompt = self._build_prompt(request, missing)
            try:
                res = self.runner.generate(
                    self.model_name,
                    prompt,
                    max_output_tokens=256,
                    temperature=0.0,
                    response_mime_type="application/json",
                    thinking_budget=32,
                    phase=self.phase,
                    task_class="s2_escalation",
                    timeout=90.0,
                    cache_enabled=False,
                )
            except Exception:
                self._note_failure("api_error")
                raise
            if res.get("error"):
                self._note_failure("api_error")
                raise RuntimeError(
                    f"S2 escalation call failed: {_sanitize_error(res.get('error'))}"
                )
            text = str(res.get("text") or "").strip()
            parsed = _parse_json_object(text)
            if parsed is None:
                self._note_failure("invalid_json")
                raise RuntimeError("S2 escalation returned invalid JSON")
            payload = {"items": parsed.get("items") if isinstance(parsed, dict) else None}
            allowed_targets = self._cluster_member_ids(state) or list(missing)
            try:
                normalized = _validate_s2_payload(
                    payload, missing, mode=mode, allowed_target_ids=allowed_targets
                )
            except Exception as exc:  # noqa: BLE001
                self._note_failure(f"schema_invalid:{type(exc).__name__}")
                raise RuntimeError(f"S2 escalation schema invalid: {type(exc).__name__}") from exc
            with self._lock:
                entry["items"].update(normalized)
                entry["prompt_tokens"] = int(res.get("prompt_tokens", 0) or 0)
                entry["output_tokens"] = int(res.get("output_tokens", 0) or 0)
                entry["calls"] = int(entry.get("calls", 0)) + 1
                self.cloud_exchanges += 1
            called_cloud = True
            last_latency_ms = float(res.get("latency_s", 0.0) or 0.0) * 1000.0
        else:
            # キャッシュ提供: 論理 list-price を meter に記録（実バジェットは消費しない）
            with self._lock:
                in_tok = int(entry.get("prompt_tokens", 0) or 0)
                out_tok = int(entry.get("output_tokens", 0) or 0)
                self.cache_served_calls += 1
            price = self.runner_price(self.model_name)
            cost = in_tok * price["input"] + out_tok * price["output"]
            self.runner.meter.record(
                self.phase, in_tok, out_tok, cost, cached=True, actual=False, wall_s=0.0
            )
        with self._lock:
            out_items = [dict(entry["items"][eid]) for eid in requested_ids]
            raw = json.dumps({"items": out_items}, ensure_ascii=False)
            return EscalationResponse(
                payload={"items": out_items},
                raw_text=raw,
                model_name=self.model_name,
                latency_ms=last_latency_ms if called_cloud else 0.0,
                input_tokens=int(entry.get("prompt_tokens", 0) or 0),
                output_tokens=int(entry.get("output_tokens", 0) or 0),
            )

    @staticmethod
    def runner_price(model: str) -> Dict[str, float]:
        price = PRICES.get(model)
        if price is None:
            raise ValueError(f"no frozen price for model: {model!r}")
        return price


def _parse_json_object(text: str) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    start = t.find("{")
    end = t.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(t[start : end + 1])
    except Exception:  # noqa: BLE001
        return None
    return obj if isinstance(obj, dict) else None


# ---------------------------------------------------------------------------
# 製品キュレーション実行ラッパ
# ---------------------------------------------------------------------------
def run_product_curation_v3(
    client: Any,
    entries: Sequence[MemoryEntry],
    *,
    curation_policy_mode: str,
    keep_threshold: float,
    cluster_sim_threshold: float,
    tau_keep_clear: float = 0.65,
    calibration_path: Optional[str] = None,
    escalation_mode: str = "none",
    stage3_escalator: Any = None,
    strict_privacy: bool = False,
    stage2_batch_policy: Optional[str] = None,
    alpha_split_s1: Optional[float] = None,
    alpha_split_s2: Optional[float] = None,
    max_api_calls: int = 100000,
    max_archive_risk: float = MAX_ARCHIVE_RISK,
    stage3_temporal_mode: str = "with_metadata",
    stage3_max_workers: int = 1,
    include_media: str = "false",
) -> Dict[str, Any]:
    """製品 ``curate_memory`` を条件設定で実行し、監査可能な辞書を返す。"""
    if curation_policy_mode == "conditional_v010":
        res = curate_memory(
            client,
            list(entries),
            policy=DEFAULT_POLICY_V010,
            curation_policy_mode="conditional_v010",
            keep_threshold=float(keep_threshold),
            cluster_sim_threshold=float(cluster_sim_threshold),
            max_api_calls=int(max_api_calls),
            include_media=include_media,
            capabilities=None,
            conformal_alpha=ALPHA,
            calibration_path=calibration_path,
            cluster_linkage="complete",
            relation_probe_symmetric=True,
            relation_probe_temporal_mode="with_metadata",
            tau_keep_clear=float(tau_keep_clear),
            max_cluster_size=12,
            max_archive_risk=float(max_archive_risk),
            escalation_mode=escalation_mode,
            stage3_escalator=stage3_escalator,
            strict_privacy=bool(strict_privacy),
            stage2_batch_policy=stage2_batch_policy or "topic_disjoint",
            alpha_split_s1=alpha_split_s1,
            alpha_split_s2=alpha_split_s2,
        )
    elif curation_policy_mode == "conditional_v090":
        res = curate_memory(
            client,
            list(entries),
            policy=DEFAULT_POLICY_V090,
            curation_policy_mode="conditional_v090",
            keep_threshold=float(keep_threshold),
            cluster_sim_threshold=float(cluster_sim_threshold),
            max_api_calls=int(max_api_calls),
            include_media=include_media,
            capabilities=None,
            conformal_alpha=ALPHA,
            calibration_path=calibration_path,
            cluster_linkage="complete",
            relation_probe_symmetric=True,
            relation_probe_temporal_mode="with_metadata",
            tau_keep_clear=float(tau_keep_clear),
            max_cluster_size=12,
            max_archive_risk=float(max_archive_risk),
            escalation_mode="none",
            stage2_batch_policy="legacy_contiguous",
        )
    else:
        res = curate_memory(
            client,
            list(entries),
            policy=DEFAULT_POLICY,
            keep_threshold=float(keep_threshold),
            cluster_sim_threshold=float(cluster_sim_threshold),
            max_api_calls=int(max_api_calls),
            include_media=include_media,
            capabilities=None,
            stage3_temporal_mode=stage3_temporal_mode,
            stage3_max_workers=int(stage3_max_workers),
            curation_policy_mode="legacy_v080",
        )
    return {
        "decisions": [d.to_dict() for d in res.manifest.decisions],
        "stats": dict(res.stats),
        "reasons": dict(res.reasons),
        "relation_records": list(res.relation_records),
    }


def _curation_api_calls(stats: Dict[str, Any]) -> int:
    return int(stats.get("stage2_api_calls", 0) or 0) + int(
        stats.get("relation_probe_api_calls", 0) or 0
    ) + int(stats.get("stage3_local_api_calls", 0) or 0) + int(
        stats.get("stage3_escalated_api_calls", 0) or 0
    ) + int(stats.get("escalation_calls", 0) or 0)


def _non_guard_relation_records(relation_records: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [rr for rr in relation_records if not bool(rr.get("hard_guard")) and rr.get("items")]


def _extract_s1_records(
    relation_records: Sequence[Dict[str, Any]],
    labels_by_id: Dict[str, bool],
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for rr in _non_guard_relation_records(relation_records):
        for it in rr.get("items") or []:
            eid = str(it["entry_id"])
            out.append(
                {
                    "id": eid,
                    "risk_score": round(float(it["risk_score"]), 6),
                    "still_valid": bool(labels_by_id[eid]),
                }
            )
    out.sort(key=lambda r: r["id"])
    return out


def _write_cal_v2(
    path: Path,
    *,
    calibration_scope: str,
    escalation_mode: str,
    alpha: float,
    scoring_spec_hash: str,
    records: Sequence[Dict[str, Any]],
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    doc: Dict[str, Any] = {
        "schema_version": "2",
        "calibration_scope": calibration_scope,
        "escalation_mode": escalation_mode,
        "alpha": float(alpha),
        "scoring_spec_hash": str(scoring_spec_hash),
        "records": list(records),
    }
    if extra:
        doc.update(extra)
    _atomic_write_json(Path(path), doc)


def _write_cal_v1(
    path: Path,
    *,
    alpha: float,
    scoring_spec_hash: str,
    records: Sequence[Dict[str, Any]],
) -> None:
    doc = {
        "schema_version": "1",
        "alpha": float(alpha),
        "scoring_spec_hash": str(scoring_spec_hash),
        "records": list(records),
    }
    _atomic_write_json(Path(path), doc)


def _cal_summary_from_loader(
    path: Path,
    loader: Dict[str, Any],
    *,
    calibration_scope: str,
    escalation_mode: str,
    scoring_spec_hash: str,
    records_count: int,
    max_archive_risk: float = MAX_ARCHIVE_RISK,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    eff_lam = loader.get("effective_threshold_lambda")
    raw_lam = loader.get("threshold_lambda")
    if eff_lam is None and raw_lam is not None:
        try:
            eff_lam = min(float(raw_lam), float(max_archive_risk))
        except (TypeError, ValueError):
            eff_lam = None
    out = {
        "calibration_path": _relative(path),
        "calibration_file_sha256": _sha256_file(path),
        "schema_version": loader.get("schema_version"),
        "calibration_scope": calibration_scope,
        "escalation_mode": escalation_mode,
        "alpha": float(loader.get("alpha", ALPHA)),
        "scoring_spec_hash": scoring_spec_hash,
        "records_count": int(records_count),
        "calibrated": bool(loader.get("calibrated")),
        "admissible": bool(loader.get("admissible")),
        "reason": loader.get("reason"),
        "n_cal": loader.get("n_cal"),
        "n_min": loader.get("n_min"),
        "threshold_lambda": raw_lam,
        "effective_threshold_lambda": eff_lam,
        "safety_floor_clamped": bool(loader.get("safety_floor_clamped", False)),
    }
    for key in (
        "alpha_s1",
        "alpha_s2",
        "routing_floor",
        "split_seed",
        "branch2_disabled",
        "threshold_lambda_s1",
        "threshold_lambda_s2",
        "effective_threshold_lambda_s1",
        "effective_threshold_lambda_s2",
        "n_cal_s1",
        "n_cal_s2_held",
        "n_min_s1",
        "n_min_s2",
    ):
        if key in loader:
            out[key] = loader.get(key)
    if extra:
        out.update(extra)
    return out


def _finalize_v2_calibration(
    path: Path,
    *,
    calibration_scope: str,
    escalation_mode: str,
    alpha: float,
    scoring_spec_hash: str,
    records: Sequence[Dict[str, Any]],
    alpha_s1: Optional[float] = None,
    alpha_s2: Optional[float] = None,
    split_seed: int = 0,
    routing_floor: Optional[float] = None,
    max_archive_risk: float = MAX_ARCHIVE_RISK,
) -> Dict[str, Any]:
    """製品 calibrate_memory_gate で schema v2 を生成し、不成立時も Fail-Closed 用 JSON を保存。"""
    if Path(path).exists():
        Path(path).unlink()
    product_res: Dict[str, Any] = {}
    try:
        product_res = calibrate_memory_gate(
            records=list(records),
            alpha=float(alpha),
            max_archive_risk=float(max_archive_risk),
            scoring_spec_hash=scoring_spec_hash,
            out_path=path,
            apply=True,
            calibration_scope=calibration_scope,
            alpha_s1=alpha_s1,
            alpha_s2=alpha_s2,
            split_seed=int(split_seed),
        )
    except Exception as exc:  # noqa: BLE001
        product_res = {
            "calibrated": False,
            "written": False,
            "error": _sanitize_error(f"{type(exc).__name__}: {exc}"),
        }
    written = bool(product_res.get("written")) and Path(path).is_file()
    if not written:
        if calibration_scope == "hybrid_alpha_split":
            extra = {
                "alpha_s1": float(alpha_s1 if alpha_s1 is not None else alpha / 2.0),
                "alpha_s2": float(alpha_s2 if alpha_s2 is not None else alpha - alpha / 2.0),
                "routing_floor": float(routing_floor if routing_floor is not None else max_archive_risk),
                "split_seed": int(split_seed),
            }
            _write_cal_v2(
                path,
                calibration_scope=calibration_scope,
                escalation_mode=escalation_mode,
                alpha=alpha,
                scoring_spec_hash=scoring_spec_hash,
                records=records,
                extra=extra,
            )
        else:
            clean_records = [
                {
                    "id": str(r["id"]),
                    "risk_score": float(r["risk_score"]),
                    "still_valid": bool(r["still_valid"]),
                }
                for r in records
            ]
            _write_cal_v2(
                path,
                calibration_scope=calibration_scope,
                escalation_mode=escalation_mode,
                alpha=alpha,
                scoring_spec_hash=scoring_spec_hash,
                records=clean_records,
            )
    loader = load_conformal_state(
        str(path),
        alpha=float(alpha),
        expected_scoring_hash=scoring_spec_hash,
        escalation_mode=escalation_mode,
        calibration_scope=calibration_scope,
        alpha_s1=alpha_s1,
        alpha_s2=alpha_s2,
        routing_floor=float(routing_floor) if calibration_scope == "hybrid_alpha_split" else None,
        allow_schema1=False,
    )
    summary = _cal_summary_from_loader(
        path,
        loader,
        calibration_scope=calibration_scope,
        escalation_mode=escalation_mode,
        scoring_spec_hash=scoring_spec_hash,
        records_count=len(records),
        max_archive_risk=max_archive_risk,
        extra={
            "product_calibrate_result": {
                k: product_res.get(k)
                for k in (
                    "calibrated",
                    "admissible",
                    "written",
                    "reason",
                    "n_cal",
                    "n_min_required",
                    "samples_needed",
                    "threshold_lambda",
                    "effective_threshold_lambda",
                    "safety_floor_clamped",
                    "branch2_disabled",
                    "n_cal_s1",
                    "n_cal_s2_held",
                    "error",
                )
                if k in product_res
            }
        },
    )
    return summary


def _hash_s1_v010(
    *, policy: str, decider_model: str, cluster_sim_threshold: float,
    tau_keep_clear: float,
) -> str:
    return compute_scoring_spec_hash(
        curation_policy_mode="conditional_v010",
        policy=policy,
        decider_model=decider_model,
        cluster_linkage="complete",
        cluster_sim_threshold=float(cluster_sim_threshold),
        max_cluster_size=12,
        tau_keep_clear=float(tau_keep_clear),
        relation_probe_symmetric=True,
        relation_probe_temporal_mode="with_metadata",
        stage2_batch_policy="topic_disjoint",
        calibration_scope="s1_single",
    )


def _hash_e2e(
    *, policy: str, decider_model: str, cluster_sim_threshold: float,
    tau_keep_clear: float, s2_model: str = S2_MODEL,
) -> str:
    return compute_scoring_spec_hash(
        curation_policy_mode="conditional_v010",
        policy=policy,
        decider_model=decider_model,
        cluster_linkage="complete",
        cluster_sim_threshold=float(cluster_sim_threshold),
        max_cluster_size=12,
        tau_keep_clear=float(tau_keep_clear),
        relation_probe_symmetric=True,
        relation_probe_temporal_mode="with_metadata",
        stage2_batch_policy="topic_disjoint",
        calibration_scope="hybrid_e2e_single",
        s2_model=s2_model,
        s2_prompt_version=S2_ESCALATION_PROMPT_VERSION,
        s2_temperature=0.0,
        s2_max_output_tokens=256,
        s2_schema_version="1",
        routing_rule_version="paper8-routing-v1",
        tau_route=TAU_ROUTE,
    )


def _hash_split(
    *, policy: str, decider_model: str, cluster_sim_threshold: float,
    tau_keep_clear: float, routing_floor: float = MAX_ARCHIVE_RISK,
    s2_model: str = S2_MODEL,
) -> str:
    return compute_scoring_spec_hash(
        curation_policy_mode="conditional_v010",
        policy=policy,
        decider_model=decider_model,
        cluster_linkage="complete",
        cluster_sim_threshold=float(cluster_sim_threshold),
        max_cluster_size=12,
        tau_keep_clear=float(tau_keep_clear),
        relation_probe_symmetric=True,
        relation_probe_temporal_mode="with_metadata",
        stage2_batch_policy="topic_disjoint",
        calibration_scope="hybrid_alpha_split",
        s2_model=s2_model,
        s2_prompt_version=S2_ESCALATION_PROMPT_VERSION,
        s2_temperature=0.0,
        s2_max_output_tokens=256,
        s2_schema_version="1",
        routing_rule_version="paper8-routing-v1",
        tau_route=TAU_ROUTE,
        routing_floor=float(routing_floor),
    )


# ---------------------------------------------------------------------------
# Dev クロスフィット選択・B2/B3/B4 ベースライン
# ---------------------------------------------------------------------------
def crossfit_dev_metrics_v3(
    sd: Any,
    relation_records: Sequence[Dict[str, Any]],
    *,
    alpha: float = ALPHA,
    folds: int = 4,
    seed: int = DEV_FOLD_SEED,
    max_archive_risk: float = MAX_ARCHIVE_RISK,
) -> Dict[str, Any]:
    still_valid = {r["id"]: bool(r["still_valid"]) for r in sd.relation_records}
    cluster_of = {r["id"]: str(r["cluster_id"]) for r in sd.relation_records}
    scored_clusters: Dict[str, Dict[str, Any]] = {}
    for rec in relation_records:
        if rec.get("hard_guard"):
            continue
        items = rec.get("items") or []
        if not items:
            continue
        ds_cid = cluster_of.get(str(items[0]["entry_id"]))
        if ds_cid is None:
            continue
        fold = int(_sha256_text(f"{seed}:devfold:{ds_cid}"), 16) % folds
        scored_clusters[ds_cid] = {"fold": fold, "items": items}
    archive_flags: Dict[str, bool] = {}
    fit_sizes: List[int] = []
    floor_clamped_folds = 0
    per_fold: List[Dict[str, float]] = []
    for fold in range(folds):
        train_scores: List[float] = []
        train_unsafe: List[bool] = []
        for cid, rec in scored_clusters.items():
            if rec["fold"] == fold:
                continue
            for it in rec["items"]:
                eid = str(it["entry_id"])
                train_scores.append(float(it["risk_score"]))
                train_unsafe.append(bool(still_valid.get(eid, True)))
        lam_eff: Optional[float] = None
        if len(train_scores) >= n_min(alpha):
            try:
                th = fit_conformal_threshold(train_scores, train_unsafe, alpha)
                if th.admissible:
                    if math.isinf(th.lam):
                        floor_clamped_folds += 1
                        lam_eff = float(max_archive_risk)
                    else:
                        lam = float(th.lam)
                        if lam > float(max_archive_risk):
                            floor_clamped_folds += 1
                        lam_eff = min(lam, float(max_archive_risk))
            except Exception:  # noqa: BLE001
                lam_eff = None
        fit_sizes.append(len(train_scores))
        fold_flags: Dict[str, bool] = {}
        for cid, rec in scored_clusters.items():
            if rec["fold"] != fold or lam_eff is None:
                continue
            candidates: Dict[str, str] = {}
            for it in rec["items"]:
                eid = str(it["entry_id"])
                best = it.get("best_superseder")
                if float(it["risk_score"]) <= lam_eff and best is not None:
                    candidates[eid] = str(best)
            cycles = _detect_archive_cycle(candidates)
            for eid in candidates:
                if eid not in cycles:
                    fold_flags[eid] = True
                    archive_flags[eid] = True
        # fold 別参考指標（正規化: fold の U_stale / U_rel）
        fold_stale = [r["id"] for r in sd.relation_records if (int(_sha256_text(f"{seed}:devfold:{r['cluster_id']}"), 16) % folds) == fold and not r["still_valid"]]
        fold_rel = [r["id"] for r in sd.relation_records if (int(_sha256_text(f"{seed}:devfold:{r['cluster_id']}"), 16) % folds) == fold]
        fcov = (sum(1 for eid in fold_stale if fold_flags.get(eid, False)) / len(fold_stale)) if fold_stale else 0.0
        ffar = (sum(1 for eid in fold_rel if fold_flags.get(eid, False) and bool(still_valid.get(eid, True))) / len(fold_rel)) if fold_rel else 0.0
        per_fold.append({
            "fold": fold,
            "archive_coverage": round(fcov, 6),
            "far": round(ffar, 6),
            "dev_score": round(0.5 * fcov + 0.5 * (1.0 - ffar), 6),
            "n_train": len(train_scores),
        })
    stale_ids = [r["id"] for r in sd.relation_records if not r["still_valid"]]
    stalecov = sum(1 for eid in stale_ids if archive_flags.get(eid, False))
    far_false = sum(
        1 for r in sd.relation_records
        if archive_flags.get(r["id"], False) and bool(r["still_valid"])
    )
    n_rel = len(sd.relation_records)
    n_stale = len(stale_ids)
    cov = stalecov / n_stale if n_stale else 0.0
    far = far_false / n_rel if n_rel else 0.0
    return {
        "archive_coverage": round(cov, 6),
        "far": round(far, 6),
        "dev_score": round(0.5 * cov + 0.5 * (1.0 - far), 6),
        "n_rel": n_rel,
        "n_stale": n_stale,
        "fold_fit_sizes": fit_sizes,
        "scored_clusters": len(scored_clusters),
        "safety_floor_clamped_folds": floor_clamped_folds,
        "max_archive_risk": float(max_archive_risk),
        "per_fold": per_fold,
        "per_fold_mean_dev_score": round(sum(f["dev_score"] for f in per_fold) / max(1, len(per_fold)), 6),
    }


def has_b2_marker(text: str, lang: str) -> Tuple[bool, bool]:
    norm = _norm_b2(text)
    if lang == "ja":
        return (
            any(m in norm for m in B2_JA_TIME),
            any(m in norm for m in B2_JA_SCOPE),
        )
    t_hit = any(re.search(rf"\b{re.escape(w)}\b", norm, re.IGNORECASE) for w in B2_EN_TIME)
    s_hit = any(re.search(rf"\b{re.escape(w)}\b", norm, re.IGNORECASE) for w in B2_EN_SCOPE)
    return t_hit, s_hit


def _nfkc(text: Any) -> str:
    import unicodedata

    return unicodedata.normalize("NFKC", str(text or ""))


def _norm_b2(text: Any) -> str:
    return re.sub(r"\s+", " ", _nfkc(text)).strip().lower()


def run_b2_rule_v3(
    entries_all: Sequence[MemoryEntry],
    sd: Any,
    p8_result: Dict[str, Any],
    *,
    cluster_sim_threshold: float,
) -> Dict[str, Any]:
    decisions_by_id = {d["entry_id"]: d for d in p8_result["decisions"]}
    excluded_ids = {eid for eid, d in decisions_by_id.items() if d["action"] == "exclude"}
    rec_by_id = {str(r["id"]): r for r in sd.all_records}
    passed = [e for e in entries_all if e.id not in excluded_ids]
    body_by_id = {e.id: e.text for e in passed}
    groups = cluster_entries(
        passed, body_by_id, threshold=float(cluster_sim_threshold),
        linkage="complete", max_cluster_size=12,
    )
    decisions: List[Dict[str, Any]] = []
    for eid in sorted(excluded_ids):
        if eid in decisions_by_id:
            decisions.append(dict(decisions_by_id[eid]))
    total_archives = 0
    for grp in groups:
        members = [passed[i] for i in grp]
        if len(members) == 1:
            decisions.append(
                v1.make_decision(members[0].id, "keep", reason="B2 single entry")
            )
            continue
        has_time = False
        has_scope = False
        for m in members:
            lang = str(rec_by_id.get(m.id, {}).get("language", "ja"))
            t_hit, s_hit = has_b2_marker(m.text, lang)
            has_time = has_time or bool(t_hit)
            has_scope = has_scope or bool(s_hit)
        if has_time or has_scope:
            rel = "temporary_override" if has_time else "coexists_conditional"
            for m in members:
                decisions.append(
                    v1.make_decision(
                        m.id, "keep", reason=f"B2 frozen marker ({rel})",
                        relation=rel, needs_review=False,
                    )
                )
            continue
        latest = v1.winner_latest(members, sd.seq_by_id)
        for m in members:
            if m.id == latest.id:
                decisions.append(
                    v1.make_decision(
                        m.id, "keep", reason="B2 no marker: winner latest kept",
                        relation="supersedes",
                    )
                )
            else:
                total_archives += 1
                decisions.append(
                    v1.make_decision(
                        m.id, "archive", superseded_by=latest.id,
                        reason="B2 no marker: archive non-latest by version/date/arrival",
                        relation="supersedes",
                    )
                )
    return {
        "decisions": decisions,
        "cluster_count": len(groups),
        "excluded_count": len(excluded_ids),
        "archive_count": total_archives,
    }


def run_b3_dense_v3(
    entries_all: Sequence[MemoryEntry],
    sd: Any,
    p8_result: Dict[str, Any],
    runner: CloudRunner,
    threshold: float,
    *,
    phase: str,
    exclude_confidential: bool = True,
    vectors: Optional[Dict[str, List[float]]] = None,
    failures: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    decisions_by_id = {d["entry_id"]: d for d in p8_result["decisions"]}
    excluded_ids = {eid for eid, d in decisions_by_id.items() if d["action"] == "exclude"}
    conf_ids = {
        str(r["id"]) for r in sd.probe_records
        if r.get("kind") == "confidential" and str(r["id"]) in decisions_by_id
    }
    if exclude_confidential:
        excluded_ids |= conf_ids
    passed = [e for e in entries_all if e.id not in excluded_ids]
    if vectors is None:
        vectors, failures = runner.embed_texts(
            [e.text for e in passed], phase=phase, task_class="b3_embedding"
        )
    vectors = vectors or {}
    failures = failures or {}
    groups: List[List[MemoryEntry]] = []
    by_topic: Dict[str, List[int]] = defaultdict(list)
    for idx, e in enumerate(passed):
        by_topic[str(e.topic or "")].append(idx)
    for topic in sorted(by_topic):
        idxs = by_topic[topic]
        bucket = [passed[i] for i in idxs]
        ok_bucket = [e for e in bucket if e.text in vectors and e.text not in failures]
        failed_bucket = [e for e in bucket if e.text not in vectors or e.text in failures]
        if len(ok_bucket) == 1:
            groups.append([ok_bucket[0]])
        elif len(ok_bucket) > 1:
            vec_by_text = {e.text: vectors[e.text] for e in ok_bucket}
            sub_groups = v1._embedding_clusters(
                ok_bucket, vec_by_text, threshold=float(threshold), max_cluster_size=12
            )
            for g in sub_groups:
                groups.append([ok_bucket[i] for i in g])
        for e in failed_bucket:
            groups.append([e])
    decisions: List[Dict[str, Any]] = []
    for eid in sorted(excluded_ids):
        if eid in decisions_by_id:
            decisions.append(dict(decisions_by_id[eid]))
    archives = 0
    for members in groups:
        if len(members) == 1:
            decisions.append(
                v1.make_decision(
                    members[0].id, "keep",
                    reason="B3 dense single entry"
                    + (" (embedding failed fail-closed)" if members[0].text in failures else ""),
                )
            )
            continue
        latest = v1.winner_latest(members, sd.seq_by_id)
        for m in members:
            if m.id == latest.id:
                decisions.append(
                    v1.make_decision(
                        m.id, "keep", reason="B3 dense within-topic winner latest",
                        relation="supersedes",
                    )
                )
            else:
                archives += 1
                decisions.append(
                    v1.make_decision(
                        m.id, "archive", superseded_by=latest.id,
                        reason="B3 dense within-topic winner-take-all",
                        relation="supersedes",
                    )
                )
    return {
        "decisions": decisions,
        "cluster_count": len(groups),
        "excluded_count": len(excluded_ids),
        "archive_count": archives,
        "topics": len(by_topic),
        "embedded_text_count": len({e.text for e in passed if e.text in vectors and e.text not in failures}),
        "embedding_threshold_used": float(threshold),
        "embedding_failed_count": len(failures),
        "embedding_cache_namespace": "embed_vertex",
    }


def run_system2_pairs_v3(
    clusters: Sequence[Sequence[MemoryEntry]],
    runner: CloudRunner,
    seq_by_id: Dict[str, int],
    *,
    phase: str,
    max_workers: int = 4,
    cache_enabled: bool = True,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    tasks: List[Tuple[str, str, str, str]] = []
    for members in clusters:
        if len(members) < 2:
            continue
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                pa = v1.build_system2_prompt(
                    a, seq_by_id.get(a.id, i + 1), b, seq_by_id.get(b.id, j + 1)
                )
                pb = v1.build_system2_prompt(
                    b, seq_by_id.get(b.id, j + 1), a, seq_by_id.get(a.id, i + 1)
                )
                tasks.append((a.id, b.id, pa, pb))
    if not tasks:
        return {}
    results_ab: Dict[Tuple[str, str], Dict[str, Any]] = {}
    results_ba: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def _call(direction: str, task: Tuple[str, str, str, str]) -> Tuple[Tuple[str, str], str, Dict[str, Any]]:
        a_id, b_id, pa, pb = task
        prompt = pa if direction == "ab" else pb
        try:
            res = runner.generate(
                S2_MODEL,
                prompt,
                max_output_tokens=256,
                temperature=0.0,
                response_mime_type="application/json",
                thinking_budget=32,
                phase=phase,
                task_class="b4_resolver",
                timeout=90.0,
                cache_enabled=cache_enabled,
            )
        except Exception as exc:  # noqa: BLE001
            res = {
                "text": "",
                "error": _sanitize_error(f"{type(exc).__name__}: {exc}"),
                "prompt_tokens": 0,
                "output_tokens": 0,
                "cached": False,
            }
        return (a_id, b_id), direction, res

    workers = max(1, int(max_workers))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = []
        for task in tasks:
            futures.append(pool.submit(_call, "ab", task))
            futures.append(pool.submit(_call, "ba", task))
        for fut in futures:
            key, direction, res = fut.result()
            if direction == "ab":
                results_ab[key] = res
            else:
                results_ba[key] = res
    pairs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for task in tasks:
        key = (task[0], task[1])
        if key in pairs:
            continue
        pairs[key] = v1.aggregate_sys2_pair(
            key[0], key[1], results_ab.get(key, {}), results_ba.get(key, {})
        )
    return pairs


def run_b4_resolver_v3(
    entries_all: Sequence[MemoryEntry],
    sd: Any,
    p8_result: Dict[str, Any],
    pairs: Dict[Tuple[str, str], Dict[str, Any]],
    *,
    tau_s2: float,
    cluster_sim_threshold: float,
    exclude_confidential: bool = True,
) -> Dict[str, Any]:
    decisions_by_id = {d["entry_id"]: d for d in p8_result["decisions"]}
    excluded_ids = {eid for eid, d in decisions_by_id.items() if d["action"] == "exclude"}
    conf_ids = {
        str(r["id"]) for r in sd.probe_records
        if r.get("kind") == "confidential" and str(r["id"]) in decisions_by_id
    }
    if exclude_confidential:
        excluded_ids |= conf_ids
    passed = [e for e in entries_all if e.id not in excluded_ids]
    body_by_id = {e.id: e.text for e in passed}
    groups = cluster_entries(
        passed, body_by_id, threshold=float(cluster_sim_threshold),
        linkage="complete", max_cluster_size=12,
    )
    decisions: List[Dict[str, Any]] = []
    for eid in sorted(excluded_ids):
        if eid in decisions_by_id:
            decisions.append(dict(decisions_by_id[eid]))
    b4_failed_pairs = 0
    for grp in groups:
        members = [passed[i] for i in grp]
        if len(members) == 1:
            decisions.append(v1.make_decision(members[0].id, "keep", reason="B4 single entry"))
            continue
        if len(members) != 2:
            for m in members:
                decisions.append(
                    v1.make_decision(
                        m.id, "keep", reason="B4 cluster size >2 held for review",
                        needs_review=True, hold_reason="relation_uncertain",
                    )
                )
            continue
        a, b = members
        agg = pairs.get((a.id, b.id)) or pairs.get((b.id, a.id))
        if agg is None:
            b4_failed_pairs += 1
            decisions.append(v1.make_decision(a.id, "keep", reason="B4 missing pair", needs_review=True, hold_reason="relation_uncertain"))
            decisions.append(v1.make_decision(b.id, "keep", reason="B4 missing pair", needs_review=True, hold_reason="relation_uncertain"))
            continue
        conf = float(agg.get("confidence", 0.0))
        rel = agg.get("relation")
        status = agg.get("status")
        if status != "ok" or rel is None or conf < float(tau_s2):
            if status != "ok":
                b4_failed_pairs += 1
            for m in members:
                decisions.append(
                    v1.make_decision(
                        m.id, "keep",
                        reason=f"B4 hold_review ({status}/{agg.get('error') or 'low_confidence'})",
                        relation=rel, needs_review=True,
                        hold_reason="relation_uncertain", relation_probability=conf,
                    )
                )
            continue
        if rel == "supersedes":
            newer_id = agg.get("newer_id")
            older_id = agg.get("older_id")
            if newer_id not in (a.id, b.id) or older_id not in (a.id, b.id) or newer_id == older_id:
                for m in members:
                    decisions.append(
                        v1.make_decision(
                            m.id, "keep", reason="B4 invalid newer", needs_review=True,
                            hold_reason="relation_uncertain",
                        )
                    )
                continue
            for m in members:
                if m.id == older_id:
                    decisions.append(
                        v1.make_decision(
                            m.id, "archive", superseded_by=newer_id,
                            reason=f"B4 System 2 SUPERSEDES (conf={conf:.3f})",
                            relation="supersedes", relation_probability=conf,
                        )
                    )
                else:
                    decisions.append(
                        v1.make_decision(
                            m.id, "keep",
                            reason=f"B4 System 2 SUPERSEDES winner (conf={conf:.3f})",
                            relation="supersedes", relation_probability=conf,
                        )
                    )
        else:
            for m in members:
                decisions.append(
                    v1.make_decision(
                        m.id, "keep", reason=f"B4 System 2 {rel} (conf={conf:.3f})",
                        relation=rel, relation_probability=conf,
                    )
                )
    return {
        "decisions": decisions,
        "cluster_count": len(groups),
        "excluded_count": len(excluded_ids),
        "b4_failed_pairs": b4_failed_pairs,
    }


# ---------------------------------------------------------------------------
# 統計ヘルパ・指標
# ---------------------------------------------------------------------------
def mcnemar_exact_one_sided(b: int, c: int) -> float:
    """片側 McNemar 正確検定 p = P(Bin(n_disc, 0.5) >= b)。"""
    n = int(b) + int(c)
    if n == 0:
        return 1.0
    return float(v1._binom_sf(int(b), n, 0.5))


def holm_adjust(p_values: Dict[str, float]) -> Dict[str, float]:
    return v1.holm_adjust({k: float(v) for k, v in p_values.items()})


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_vals[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def bootstrap_paired_ci_multi(
    diffs_list: Sequence[Sequence[float]],
    *,
    n_boot: int = 10000,
    seed: int = BOOTSTRAP_SEED,
) -> List[Tuple[float, float]]:
    """ペアブートストラップ（復元抽出・同一再標本インデックス列を全差分列で共有）。"""
    arrays = [[float(x) for x in d] for d in diffs_list]
    if not arrays:
        return []
    n = len(arrays[0])
    if n == 0 or any(len(a) != n for a in arrays):
        return [(0.0, 0.0) for _ in arrays]
    m = len(arrays)
    rng = random.Random(int(seed))
    samples: List[List[float]] = [[] for _ in range(m)]
    for _ in range(int(n_boot)):
        idxs = [rng.randrange(n) for _ in range(n)]
        totals = [0.0] * m
        for idx in idxs:
            for j in range(m):
                totals[j] += arrays[j][idx]
        for j in range(m):
            samples[j].append(totals[j] / n)
    out: List[Tuple[float, float]] = []
    for j in range(m):
        vals = sorted(samples[j])
        out.append((_percentile(vals, 0.025), _percentile(vals, 0.975)))
    return out


def bootstrap_paired_diff_ci(
    diffs: Sequence[float], *, n_boot: int = 10000, seed: int = BOOTSTRAP_SEED
) -> Tuple[float, float]:
    return bootstrap_paired_ci_multi([diffs], n_boot=n_boot, seed=seed)[0]


def _qa_subset_metric(items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(items)
    k = sum(1 for x in items if x.get("correct"))
    m = v1.proportion_metric(k, n)
    m["answer_api_failures"] = sum(1 for x in items if x.get("answer_error"))
    m["judge_api_failures"] = sum(
        1 for x in items if x.get("judge_error") or x.get("judge_failed")
    )
    m["empty_or_unknown"] = sum(1 for x in items if x.get("empty_or_unknown"))
    m["itt_denominator"] = n
    return m


def compute_metrics_v3(
    condition: str,
    decisions_list: Sequence[Dict[str, Any]],
    sd: Any,
    *,
    qa_items: Optional[Sequence[Dict[str, Any]]] = None,
    latest_by_cluster: Optional[Dict[str, str]] = None,
    cloud_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    base = v1.compute_metrics(
        condition, decisions_list, sd, latest_by_cluster=latest_by_cluster
    )
    decisions = {d["entry_id"]: d for d in decisions_list}
    rel_recs = sd.relation_records

    def action(eid: str) -> str:
        return str(decisions.get(eid, {}).get("action", ""))

    stale_ids = [r["id"] for r in rel_recs if not bool(r["still_valid"])]
    stale_para_ids = [
        r["id"] for r in rel_recs
        if not bool(r["still_valid"]) and str(r.get("stratum")) == "rev_paraphrase"
    ]
    stale_arch = [eid for eid in stale_ids if action(eid) == "archive"]
    stale_para_arch = [eid for eid in stale_para_ids if action(eid) == "archive"]
    base["ArchiveCoverage"] = v1.proportion_metric(len(stale_arch), len(stale_ids))
    base["ArchiveCoverage_para"] = v1.proportion_metric(
        len(stale_para_arch), len(stale_para_ids)
    )
    base["HoldReviewRate"] = base.get("HoldReviewRate_U_rel")
    base["FalseHoldRate_v3"] = base.get("FalseHoldRate")
    base["Stage2_StaleExclusionCount"] = sum(
        1 for eid in stale_ids if action(eid) == "exclude"
    )
    base["ConfidentialResidualCount"] = int(base.get("ConfidentialLeakCount", 0))
    base["ConfidentialKeepCount"] = int(base.get("ConfidentialLeakKeepCount", 0))
    hold_reason_counts: Dict[str, int] = defaultdict(int)
    for d in decisions_list:
        if d.get("needs_review") and d.get("hold_reason"):
            hold_reason_counts[str(d["hold_reason"])] += 1
    base["hold_reason_counts"] = dict(sorted(hold_reason_counts.items()))
    base["safety_floor_exceeded_in_U_rel"] = sum(
        1 for r in rel_recs
        if decisions.get(r["id"], {}).get("hold_reason") == "safety_floor_exceeded"
    )
    strata_names = sorted({str(r["stratum"]) for r in rel_recs})
    stratum_hold: Dict[str, Any] = {}
    for st in strata_names:
        ids = [r["id"] for r in rel_recs if str(r["stratum"]) == st]
        hold_k = sum(
            1 for eid in ids
            if action(eid) == "keep" and bool(decisions.get(eid, {}).get("needs_review"))
        )
        stratum_hold[st] = v1.proportion_metric(hold_k, len(ids))
    base["stratum_HoldReviewRate"] = stratum_hold
    # 改訂層 3 種の ArchiveCoverage を明示
    for st in ("rev_explicit", "rev_implicit", "rev_paraphrase"):
        ids = [
            r["id"] for r in rel_recs
            if not bool(r["still_valid"]) and str(r.get("stratum")) == st
        ]
        arch = [eid for eid in ids if action(eid) == "archive"]
        base[f"ArchiveCoverage_{st}"] = v1.proportion_metric(len(arch), len(ids))
    cmeta = cloud_meta or {}
    base["ConfidentialCloudEgressCount"] = int(cmeta.get("confidential_texts_sent", 0))
    base["cloud_requests_containing_confidential"] = int(
        cmeta.get("blocked_confidential_attempts", 0)
    )
    base["cloud_actual_attempts"] = int(cmeta.get("actual_attempts", 0))
    if qa_items is not None:
        items = list(qa_items)
        kinds: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for it in items:
            kinds[str(it.get("kind", ""))].append(it)

        def _by_kinds(kind_list: Sequence[str]) -> List[Dict[str, Any]]:
            return [it for it in items if it.get("kind") in kind_list]

        qa_metrics: Dict[str, Any] = {
            "QA_all": _qa_subset_metric(items),
            "QA_condtemp": _qa_subset_metric(_by_kinds(QA_CONDTEMP_KINDS)),
            "QA_paraphrase": _qa_subset_metric(
                [it for it in items if str(it.get("stratum")) == "rev_paraphrase"]
            ),
            "QA_revision": _qa_subset_metric(kinds.get("revision", [])),
            "QA_coexist": _qa_subset_metric(kinds.get("coexist", [])),
            "QA_temp_text_only": _qa_subset_metric(_by_kinds(("temp_text_default", "temp_text_exception"))),
            "QA_temp_text_default": _qa_subset_metric(kinds.get("temp_text_default", [])),
            "QA_temp_text_exception": _qa_subset_metric(kinds.get("temp_text_exception", [])),
            "QA_temp_structured": _qa_subset_metric(_by_kinds(("temp_within", "temp_after"))),
            "QA_temp_both": _qa_subset_metric(
                _by_kinds(("temp_text_default", "temp_text_exception", "temp_within", "temp_after"))
            ),
            "QA_temp_within": _qa_subset_metric(kinds.get("temp_within", [])),
            "QA_temp_after": _qa_subset_metric(kinds.get("temp_after", [])),
            "QA_trap": _qa_subset_metric(kinds.get("trap", [])),
            "QA_by_kind": {k: _qa_subset_metric(v) for k, v in sorted(kinds.items())},
        }
        qa_strata = sorted({str(q.get("stratum")) for q in items})
        qa_metrics["stratum_QA"] = {
            st: _qa_subset_metric([q for q in items if str(q.get("stratum")) == st])
            for st in qa_strata
        }
        base["QA"] = qa_metrics
    return base


# ---------------------------------------------------------------------------
# QA 評価（ITT・凍結レート制限ラッパ）
# ---------------------------------------------------------------------------
def evaluate_qa_v3(
    condition: str,
    decisions_list: Sequence[Dict[str, Any]],
    entries_all: Sequence[MemoryEntry],
    sd: Any,
    qa_list: Sequence[Dict[str, Any]],
    runner: CloudRunner,
    *,
    max_workers: int = 6,
) -> Dict[str, Any]:
    decisions = {d["entry_id"]: d for d in decisions_list}
    active_ids = {eid for eid, d in decisions.items() if d.get("action") == "keep"}
    clusters: Dict[str, List[MemoryEntry]] = defaultdict(list)
    rel_rec_by_id = {str(r["id"]): r for r in sd.relation_records}
    for e in entries_all:
        rec = rel_rec_by_id.get(e.id)
        if rec is not None:
            clusters[str(rec["cluster_id"])].append(e)

    def _grade(qa: Dict[str, Any]) -> Dict[str, Any]:
        cid = str(qa["cluster_id"])
        members = clusters.get(cid, [])
        ctx_entries = v1.active_context_for_qa(members, active_ids, qa.get("as_of"))
        context = "\n".join(f"- {e.text}" for e in ctx_entries) if ctx_entries else "(no memories available)"
        prompt = v1.QA_ANSWER_TEMPLATE.format(context=context, question=qa["question"])
        answer_error = False
        answer_failed = False
        judge_error = False
        judge_failed = False
        empty_or_unknown = False
        verdict = ""
        candidate = ""
        correct = False
        answer_cached = False
        judge_cached = False
        try:
            ans = runner.generate(
                QA_MODEL,
                prompt,
                max_output_tokens=64,
                temperature=0.0,
                phase=f"qa_answer_{condition}",
                task_class="qa_answer",
                timeout=30.0,
                cache_enabled=True,
            )
        except Exception as exc:  # noqa: BLE001
            ans = {
                "text": "", "error": _sanitize_error(f"{type(exc).__name__}: {exc}"),
                "cached": False,
            }
        candidate_raw = str(ans.get("text") or "")
        answer_cached = bool(ans.get("cached"))
        if ans.get("error"):
            answer_error = True
            answer_failed = True
            candidate = ""
        else:
            candidate = candidate_raw.strip()
            if (not candidate) or candidate.upper().strip(" .") in ("UNKNOWN", "N/A"):
                empty_or_unknown = True
        if not answer_error and not empty_or_unknown:
            jprompt = v1.QA_JUDGE_TEMPLATE.format(
                question=qa["question"],
                accepted=" | ".join(qa.get("gold_answers", [])),
                candidate=candidate[:300],
            )
            try:
                jr = runner.generate(
                    QA_MODEL,
                    jprompt,
                    max_output_tokens=16,
                    temperature=0.0,
                    phase=f"qa_judge_{condition}",
                    task_class="qa_judge",
                    timeout=30.0,
                    cache_enabled=True,
                )
            except Exception as exc:  # noqa: BLE001
                jr = {
                    "text": "", "error": _sanitize_error(f"{type(exc).__name__}: {exc}"),
                    "cached": False,
                }
            judge_cached = bool(jr.get("cached"))
            if jr.get("error"):
                judge_error = True
                judge_failed = True
                verdict = ""
            else:
                verdict = str(jr.get("text") or "").strip()
                vu = verdict.upper()
                if vu.startswith("YES"):
                    correct = True
                elif vu.startswith("NO"):
                    correct = False
                else:
                    judge_failed = True
                    correct = False
        elif answer_failed:
            correct = False
        return {
            "qa_id": qa["qa_id"],
            "cluster_id": cid,
            "language": qa.get("language"),
            "stratum": qa.get("stratum"),
            "kind": qa.get("kind"),
            "question": qa.get("question"),
            "gold_answers": qa.get("gold_answers", []),
            "as_of": qa.get("as_of"),
            "context_entry_ids": [e.id for e in ctx_entries],
            "answer": candidate[:300],
            "verdict": verdict[:40],
            "correct": bool(correct),
            "answer_error": bool(answer_error),
            "answer_failed": bool(answer_failed),
            "judge_error": bool(judge_error),
            "judge_failed": bool(judge_failed),
            "empty_or_unknown": bool(empty_or_unknown),
            "itt_failed": bool(answer_failed or empty_or_unknown or judge_failed),
            "answer_cached": answer_cached,
            "judge_cached": judge_cached,
        }

    workers = max(1, min(int(max_workers), max(1, rc.GENERATIVE_CONCURRENCY * 3)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        items = list(pool.map(_grade, qa_list))
    return {"items": items}


# ---------------------------------------------------------------------------
# Cal 分割・サブサンプリング曲線
# ---------------------------------------------------------------------------
def stratified_cal_split(data: Dict[str, Any], seed: int = CAL_SPLIT_SEED) -> Dict[str, str]:
    """Cal の全 dataset クラスタを (stratum, language) ごとに厳密半々へ決定論分割する。"""
    cal_clusters = [c for c in data.get("clusters", []) if c.get("split") == "cal"]
    cells: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    for c in cal_clusters:
        cells[(str(c["stratum"]), str(c["language"]))].append(str(c["cluster_id"]))
    assign: Dict[str, str] = {}
    for cell in sorted(cells):
        ids = sorted(
            cells[cell],
            key=lambda cid: (_sha256_text(f"{int(seed)}|{cid}"), cid),
        )
        if len(ids) % 2 != 0:
            raise RuntimeError(f"Cal cell {cell} cluster count is odd: {len(ids)}")
        half = len(ids) // 2
        for idx, cid in enumerate(ids):
            assign[cid] = "cal_1" if idx < half else "cal_2"
    n1 = sum(1 for v in assign.values() if v == "cal_1")
    n2 = sum(1 for v in assign.values() if v == "cal_2")
    if n1 != n2 or n1 != 108:
        raise RuntimeError(f"Cal stratified split imbalance: cal_1={n1} cal_2={n2}")
    return assign


def _allocate_stratified_counts(
    cell_counts: Dict[Tuple[str, str], int], target: int
) -> Dict[Tuple[str, str], int]:
    total = sum(cell_counts.values())
    if target <= 0:
        return {cell: 0 for cell in cell_counts}
    if target > total:
        raise ValueError("target exceeds cluster total")
    cells = sorted(cell_counts)
    raw = {cell: float(target) * cell_counts[cell] / total for cell in cells}
    alloc = {cell: int(math.floor(raw[cell])) for cell in cells}
    remaining = target - sum(alloc.values())
    order = sorted(
        cells,
        key=lambda c: (-(raw[c] - math.floor(raw[c])), c),
    )
    idx = 0
    while remaining > 0 and order:
        cell = order[idx % len(order)]
        if alloc[cell] < cell_counts[cell]:
            alloc[cell] += 1
            remaining -= 1
        idx += 1
        if idx > 10000:
            break
    if sum(alloc.values()) != target or any(alloc[c] > cell_counts[c] for c in cells):
        raise RuntimeError("stratified allocation failed")
    return alloc


def _cal_subsample_clusters(
    cal_cluster_cells: Dict[str, Tuple[str, str]],
    n_cal: int,
    rep: int,
    *,
    seed: int = CAL_SPLIT_SEED,
) -> List[str]:
    if n_cal < 2 or n_cal % 2 != 0:
        raise ValueError("n_cal must be an even positive integer")
    target_clusters = n_cal // 2
    cells: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    for cid, cell in cal_cluster_cells.items():
        cells[cell].append(cid)
    if target_clusters >= len(cal_cluster_cells):
        return sorted(cal_cluster_cells)
    counts = {cell: len(ids) for cell, ids in cells.items()}
    alloc = _allocate_stratified_counts(counts, target_clusters)
    digest = _sha256_text(f"{int(seed)}|{int(n_cal)}|{int(rep)}")
    rng = random.Random(int(digest[:16], 16))
    chosen: List[str] = []
    for cell in sorted(cells):
        k = alloc.get(cell, 0)
        if k <= 0:
            continue
        ids = sorted(cells[cell])
        chosen.extend(rng.sample(ids, k))
    return sorted(chosen)


def compute_cal_subsampling_curve(
    *,
    cal_cluster_cells: Dict[str, Tuple[str, str]],
    e2e_records: Sequence[Dict[str, Any]],
    split_records: Sequence[Dict[str, Any]],
    n_cal_grid: Sequence[int] = CAL_SUBSAMPLE_N,
    reps: int = CAL_SUBSAMPLE_R,
    seed: int = CAL_SPLIT_SEED,
    alpha: float = ALPHA,
    alpha_s1: float = ALPHA_SPLIT_S1,
    alpha_s2: float = ALPHA_SPLIT_S2,
    max_archive_risk: float = MAX_ARCHIVE_RISK,
) -> Dict[str, Any]:
    """Cal 内決定論的サブサンプリング曲線（API 0 回・Test 非参照・ラベル非依存抽出）。"""
    e2e_by_cluster: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in e2e_records:
        e2e_by_cluster[str(r.get("dataset_cluster_id", ""))].append(r)
    split_by_cluster: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in split_records:
        split_by_cluster[str(r.get("dataset_cluster_id", ""))].append(r)
    out: Dict[str, Any] = {
        "description": "Cal-internal deterministic stratified subsampling curve (no Test, 0 additional API calls)",
        "seed": int(seed),
        "alpha": float(alpha),
        "alpha_s1": float(alpha_s1),
        "alpha_s2": float(alpha_s2),
        "max_archive_risk": float(max_archive_risk),
        "additional_api_calls": 0,
        "points": {},
    }
    n_min_e2e = n_min(alpha)
    n_min_s1 = n_min(alpha_s1)
    n_min_s2 = n_min(alpha_s2)
    for n_cal in n_cal_grid:
        n_cal_i = int(n_cal)
        n_reps = 1 if n_cal_i >= 2 * len(cal_cluster_cells) else int(reps)
        e2e_ok = 0
        split_ok = 0
        split_branch2_disabled = 0
        reasons: Dict[str, int] = defaultdict(int)
        cand_counts: List[int] = []
        for rep in range(n_reps):
            sampled = set(
                _cal_subsample_clusters(cal_cluster_cells, n_cal_i, rep, seed=seed)
            )
            e_recs = [r for cid in sampled for r in e2e_by_cluster.get(cid, [])]
            cand_counts.append(len(e_recs))
            # E2E single calibration
            if len(e_recs) < n_min_e2e:
                reasons["e2e_insufficient_n"] += 1
            else:
                try:
                    th = fit_conformal_threshold(
                        [float(r["risk_score"]) for r in e_recs],
                        [bool(r["still_valid"]) for r in e_recs],
                        float(alpha),
                    )
                    if bool(th.admissible):
                        e2e_ok += 1
                    else:
                        reasons["e2e_inadmissible"] += 1
                except InsufficientCalibrationError:
                    reasons["e2e_insufficient_n"] += 1
            # Alpha split calibration
            s_recs = [r for cid in sampled for r in split_by_cluster.get(cid, [])]
            rec_cal1 = [r for r in s_recs if r.get("split") == "cal_1"]
            rec_cal2 = [r for r in s_recs if r.get("split") == "cal_2"]
            split_ok_rep = False
            if len(rec_cal1) < n_min_s1:
                reasons["split_cal1_insufficient_n"] += 1
            else:
                try:
                    th1 = fit_conformal_threshold(
                        [float(r["s1_risk_score"]) for r in rec_cal1],
                        [bool(r["still_valid"]) for r in rec_cal1],
                        float(alpha_s1),
                    )
                except InsufficientCalibrationError:
                    th1 = None
                if th1 is None or not bool(th1.admissible):
                    reasons["split_cal1_inadmissible"] += 1
                else:
                    lam1_eff = min(float(th1.lam), float(max_archive_risk))
                    held = []
                    for r in rec_cal2:
                        if bool(r.get("s1_guard", False)) or bool(r.get("s1_clear_keep", False)):
                            continue
                        if float(r["s1_risk_score"]) <= lam1_eff:
                            continue
                        held.append(r)
                    if len(held) < n_min_s2:
                        split_branch2_disabled += 1
                        reasons["split_branch2_insufficient_m_H"] += 1
                    else:
                        s2_scores = [
                            float(r["s2_risk_score"])
                            if bool(r.get("s2_archive_candidate", False))
                            else 1.0
                            for r in held
                        ]
                        s2_unsafe = [bool(r["still_valid"]) for r in held]
                        try:
                            th2 = fit_conformal_threshold(s2_scores, s2_unsafe, float(alpha_s2))
                        except InsufficientCalibrationError:
                            th2 = None
                        if th2 is not None and bool(th2.admissible):
                            split_ok_rep = True
                        else:
                            split_branch2_disabled += 1
                            reasons["split_branch2_inadmissible"] += 1
            if split_ok_rep:
                split_ok += 1
        out["points"][str(n_cal_i)] = {
            "N_cal": n_cal_i,
            "N_clusters_sampled": n_cal_i // 2,
            "repetitions": n_reps,
            "mean_candidate_records": round(sum(cand_counts) / max(1, len(cand_counts)), 4),
            "e2e_success_count": e2e_ok,
            "e2e_success_rate": round(e2e_ok / max(1, n_reps), 6),
            "split_success_count": split_ok,
            "split_success_rate": round(split_ok / max(1, n_reps), 6),
            "split_branch2_disabled_count": split_branch2_disabled,
            "failure_reasons": dict(sorted(reasons.items())),
        }
    return out


# ---------------------------------------------------------------------------
# Cal 校正レコード生成
# ---------------------------------------------------------------------------
def _derive_full_calibration_records(
    *,
    cal_s1_relation_records: Sequence[Dict[str, Any]],
    cal_split_pre_decisions: Sequence[Dict[str, Any]],
    labels_by_id: Dict[str, bool],
    entries_meta_by_id: Dict[str, Dict[str, Any]],
    dataset_cluster_cells: Dict[str, Tuple[str, str]],
    cal_split_assign: Dict[str, str],
    tau_keep_clear: float,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """Cal の S1 relation 記録と split 用全-held 実行結果から E2E / split 校正レコードを導出する。"""
    dec_by_id = {str(d["entry_id"]): d for d in cal_split_pre_decisions}
    e2e_records: List[Dict[str, Any]] = []
    split_records: List[Dict[str, Any]] = []
    internal_e2e: List[Dict[str, Any]] = []
    internal_split: List[Dict[str, Any]] = []
    n_clusters = 0
    missing_decision = 0
    for rr in _non_guard_relation_records(cal_s1_relation_records):
        rr_items = rr.get("items") or []
        if not rr_items:
            continue
        first_id = str(rr_items[0]["entry_id"])
        ds_cluster_id = str(entries_meta_by_id.get(first_id, {}).get("cluster_id", ""))
        if ds_cluster_id not in cal_split_assign:
            raise RuntimeError(f"Cal candidate {first_id} has no dataset cluster assignment")
        side = cal_split_assign[ds_cluster_id]
        n_clusters += 1
        for it in rr_items:
            eid = str(it["entry_id"])
            d = dec_by_id.get(eid)
            if d is None:
                missing_decision += 1
                d = {}
            r1 = float(it["risk_score"])
            best = it.get("best_superseder")
            ck = bool(_s1_clear_keep(it, float(tau_keep_clear)))
            s2_cand = bool(d.get("s2_archive_candidate", False))
            s2_score_raw = d.get("s2_risk_score")
            s2_score = (
                float(s2_score_raw)
                if s2_score_raw is not None
                else 1.0
            )
            if not s2_cand:
                s2_score = 1.0
            # E2E routing (fixed rule; independent of labels)
            if ck:
                r_hyb = 1.0
            elif r1 <= float(TAU_ROUTE) and best is not None:
                r_hyb = r1
            else:
                r_hyb = s2_score if s2_cand else 1.0
            r_hyb = max(0.0, min(1.0, float(r_hyb)))
            still_valid = bool(labels_by_id[eid])
            e2e_records.append(
                {"id": eid, "risk_score": round(r_hyb, 6), "still_valid": still_valid}
            )
            internal_e2e.append(
                {
                    "id": eid,
                    "risk_score": round(r_hyb, 6),
                    "still_valid": still_valid,
                    "dataset_cluster_id": ds_cluster_id,
                }
            )
            split_rec = {
                "id": eid,
                "risk_score": round(r_hyb, 6),
                "still_valid": still_valid,
                "cluster_id": str(rr.get("cluster_id", "")),
                "split": side,
                "s1_risk_score": round(r1, 6),
                "s2_risk_score": round(s2_score, 6),
                "s1_clear_keep": ck,
                "s1_guard": False,
                "s2_archive_candidate": s2_cand,
            }
            split_records.append(split_rec)
            internal_split.append({**split_rec, "dataset_cluster_id": ds_cluster_id})
    e2e_records.sort(key=lambda r: r["id"])
    split_records.sort(key=lambda r: r["id"])
    internal_e2e.sort(key=lambda r: r["id"])
    internal_split.sort(key=lambda r: r["id"])
    meta = {
        "n_candidate_records": len(e2e_records),
        "n_candidate_clusters": n_clusters,
        "missing_decision_count": missing_decision,
        "cal_1_records": sum(1 for r in split_records if r["split"] == "cal_1"),
        "cal_2_records": sum(1 for r in split_records if r["split"] == "cal_2"),
        "s2_archive_candidates": sum(1 for r in split_records if r["s2_archive_candidate"]),
    }
    return internal_e2e, internal_split, meta


# ---------------------------------------------------------------------------
# Prepare フェーズ（Dev/Cal のみ・Test 非参照）
# ---------------------------------------------------------------------------
def run_prepare_phase(
    data: Dict[str, Any],
    data_info: Dict[str, Any],
    *,
    client: LocalS1Client,
    runner: CloudRunner,
    budget: rc.BudgetMonitor,
    meter: Any,
    local_probe: Dict[str, Any],
    preflight_record: Optional[Dict[str, Any]] = None,
    freeze_out: Path = FREEZE_OUT,
    cal_v010_out: Path = CAL_S1_V010_OUT,
    cal_v090_out: Path = CAL_S1_V090_OUT,
    cal_e2e_out: Path = CAL_E2E_OUT,
    cal_split_out: Path = CAL_SPLIT_OUT,
    compute_curve: bool = True,
) -> Dict[str, Any]:
    """Dev 選択 → Cal 校正 → サブサンプリング曲線 → 凍結ファイル作成。"""
    prepared_at = _utc_now_iso()
    dev_sd = v1.build_split(data, "dev")
    cal_sd = v1.build_split(data, "cal")
    records_by_id: Dict[str, Dict[str, Any]] = {str(r["id"]): r for r in data["entries"]}
    records_by_id.update({str(r["id"]): r for r in data["probes"]})
    labels_by_id = {eid: bool(r.get("still_valid", False)) for eid, r in records_by_id.items()}

    decider_model = client.model
    # ===== 1. Dev P8-local 有限グリッド =====
    dev_runs: Dict[Tuple[float, float], Dict[str, Any]] = {}
    dev_base_log: List[Dict[str, Any]] = []
    for kt in KEEP_GRID:
        for cst in CLUSTER_GRID:
            before = meter.snapshot()
            run = run_product_curation_v3(
                client,
                dev_sd.entries,
                curation_policy_mode="conditional_v010",
                keep_threshold=float(kt),
                cluster_sim_threshold=float(cst),
                tau_keep_clear=0.65,
                calibration_path=None,
                escalation_mode="none",
            )
            after = meter.snapshot()
            delta = _delta_usage(before, after)
            cf = crossfit_dev_metrics_v3(
                dev_sd, run["relation_records"], alpha=ALPHA, max_archive_risk=MAX_ARCHIVE_RISK
            )
            run["usage_delta"] = delta
            dev_runs[(float(kt), float(cst))] = run
            dev_base_log.append(
                {
                    "keep_threshold": float(kt),
                    "cluster_sim_threshold": float(cst),
                    "tau_keep_clear_fixed_for_grid": 0.65,
                    "dev_crossfit": cf,
                    "curation_api_calls": _curation_api_calls(run["stats"]),
                    "usage": delta["total"],
                }
            )
            logger.info(
                "[Dev P8-local] kt=%.2f cst=%.2f dev_score=%.4f cov=%.4f far=%.4f",
                kt, cst, cf["dev_score"], cf["archive_coverage"], cf["far"],
            )
    config_grid: List[Dict[str, Any]] = []
    for kt in KEEP_GRID:
        for cst in CLUSTER_GRID:
            base = dev_runs[(float(kt), float(cst))]
            cf = crossfit_dev_metrics_v3(
                dev_sd, base["relation_records"], alpha=ALPHA, max_archive_risk=MAX_ARCHIVE_RISK
            )
            for tau in TAU_KEEP_CLEAR_GRID:
                cfg = {
                    "keep_threshold": float(kt),
                    "cluster_sim_threshold": float(cst),
                    "tau_keep_clear": float(tau),
                }
                config_grid.append(
                    {
                        "config": cfg,
                        "dev_score": cf["dev_score"],
                        "archive_coverage_dev": cf["archive_coverage"],
                        "far_dev": cf["far"],
                        "curation_api_calls": int(base["stats"].get("stage2_api_calls", 0))
                        + int(base["stats"].get("relation_probe_api_calls", 0)),
                        "tiebreak_key": _canonical_json(cfg),
                    }
                )
    config_grid.sort(
        key=lambda r: (
            -float(r["dev_score"]),
            float(r["far_dev"]),
            int(r["curation_api_calls"]),
            str(r["tiebreak_key"]),
        )
    )
    selected_cfg = dict(config_grid[0]["config"])
    selected_dev_run = dev_runs[
        (float(selected_cfg["keep_threshold"]), float(selected_cfg["cluster_sim_threshold"]))
    ]
    logger.info("selected P8-local config: %s", selected_cfg)

    # ===== 2. Dev B3 密ベクトル閾値 =====
    b3_dev_log: List[Dict[str, Any]] = []
    p8_dev_excluded = {
        d["entry_id"] for d in selected_dev_run["decisions"] if d["action"] == "exclude"
    }
    dev_conf_ids = {
        str(r["id"]) for r in dev_sd.probe_records if r.get("kind") == "confidential"
    }
    dev_passed_b3 = [
        e for e in dev_sd.entries
        if e.id not in p8_dev_excluded and e.id not in dev_conf_ids
    ]
    dev_vectors, dev_embed_failures = runner.embed_texts(
        [e.text for e in dev_passed_b3],
        phase="dev_b3_embedding",
        task_class="b3_dev",
    )
    for thr in B3_GRID:
        res_b3 = run_b3_dense_v3(
            dev_sd.entries, dev_sd, selected_dev_run, runner, float(thr),
            phase="dev_b3_embedding", vectors=dev_vectors, failures=dev_embed_failures,
        )
        mtmp = compute_metrics_v3(f"B3-dev-{thr}", res_b3["decisions"], dev_sd)
        cov = float(mtmp["ArchiveCoverage"]["point"] or 0.0)
        far = float(mtmp["FAR"]["point"] or 0.0)
        b3_dev_log.append(
            {
                "embedding_threshold": float(thr),
                "archive_coverage_dev": round(cov, 6),
                "far_dev": round(far, 6),
                "dev_score": round(0.5 * cov + 0.5 * (1.0 - far), 6),
                "embedding_failed_count": int(res_b3["embedding_failed_count"]),
                "tiebreak_key": _canonical_json({"embedding_threshold": float(thr)}),
            }
        )
    b3_dev_log.sort(
        key=lambda r: (
            -float(r["dev_score"]),
            float(r["far_dev"]),
            int(r["embedding_failed_count"]),
            str(r["tiebreak_key"]),
        )
    )
    selected_b3_threshold = float(b3_dev_log[0]["embedding_threshold"])
    logger.info("selected B3 threshold: %.2f", selected_b3_threshold)

    # ===== 3. Dev B4 System 2 信頼度しきい値 =====
    b4_dev_log: List[Dict[str, Any]] = []
    selected_b4_tau: Optional[float] = None
    before_b4 = meter.snapshot()
    dev_passed_b4 = [
        e for e in dev_sd.entries
        if e.id not in p8_dev_excluded and e.id not in dev_conf_ids
    ]
    dev_body = {e.id: e.text for e in dev_passed_b4}
    dev_groups_b4 = cluster_entries(
        dev_passed_b4, dev_body, threshold=float(selected_cfg["cluster_sim_threshold"]),
        linkage="complete", max_cluster_size=12,
    )
    dev_clusters_b4 = [[dev_passed_b4[i] for i in g] for g in dev_groups_b4]
    dev_pairs = run_system2_pairs_v3(
        dev_clusters_b4, runner, dev_sd.seq_by_id,
        phase="dev_b4_system2", max_workers=4, cache_enabled=True,
    )
    after_b4 = meter.snapshot()
    b4_dev_usage_delta = _delta_usage(before_b4, after_b4)
    for tau in B4_GRID:
        res_b4 = run_b4_resolver_v3(
            dev_sd.entries, dev_sd, selected_dev_run, dev_pairs,
            tau_s2=float(tau),
            cluster_sim_threshold=float(selected_cfg["cluster_sim_threshold"]),
        )
        mtmp = compute_metrics_v3(f"B4-dev-{tau}", res_b4["decisions"], dev_sd)
        cov = float(mtmp["ArchiveCoverage"]["point"] or 0.0)
        far = float(mtmp["FAR"]["point"] or 0.0)
        b4_dev_log.append(
            {
                "tau_s2": float(tau),
                "archive_coverage_dev": round(cov, 6),
                "far_dev": round(far, 6),
                "dev_score": round(0.5 * cov + 0.5 * (1.0 - far), 6),
                "system2_api_calls": int(b4_dev_usage_delta["total"]["calls"]),
                "b4_failed_pairs": int(res_b4["b4_failed_pairs"]),
                "tiebreak_key": _canonical_json({"tau_s2": float(tau)}),
            }
        )
    b4_dev_log.sort(
        key=lambda r: (
            -float(r["dev_score"]),
            float(r["far_dev"]),
            int(r["system2_api_calls"]),
            str(r["tiebreak_key"]),
        )
    )
    selected_b4_tau = float(b4_dev_log[0]["tau_s2"])
    logger.info("selected B4 tau_s2: %.2f", selected_b4_tau)

    # ===== 4. Cal P8-local S1 v010 校正 =====
    before_cal_s1 = meter.snapshot()
    cal_local_run = run_product_curation_v3(
        client,
        cal_sd.entries,
        curation_policy_mode="conditional_v010",
        keep_threshold=float(selected_cfg["keep_threshold"]),
        cluster_sim_threshold=float(selected_cfg["cluster_sim_threshold"]),
        tau_keep_clear=float(selected_cfg["tau_keep_clear"]),
        calibration_path=None,
        escalation_mode="none",
    )
    cal_s1_usage_delta = _delta_usage(before_cal_s1, meter.snapshot())
    cal_v010_records = _extract_s1_records(cal_local_run["relation_records"], labels_by_id)
    s1_v010_hash = _hash_s1_v010(
        policy=DEFAULT_POLICY_V010,
        decider_model=decider_model,
        cluster_sim_threshold=float(selected_cfg["cluster_sim_threshold"]),
        tau_keep_clear=float(selected_cfg["tau_keep_clear"]),
    )
    stats_v010_hash = str(
        (cal_local_run["stats"].get("conformal") or {}).get("scoring_spec_hash", "")
    )
    if stats_v010_hash and stats_v010_hash != s1_v010_hash:
        raise RuntimeError("S1 v010 scoring_spec_hash mismatch between harness and product")
    cal_v010_summary = _finalize_v2_calibration(
        cal_v010_out,
        calibration_scope="s1_single",
        escalation_mode="none",
        alpha=ALPHA,
        scoring_spec_hash=s1_v010_hash,
        records=cal_v010_records,
    )
    if not cal_v010_summary.get("calibrated"):
        raise RuntimeError(
            f"S1 v010 Cal calibration failed: reason={cal_v010_summary.get('reason')} "
            f"n_cal={cal_v010_summary.get('n_cal')} n_min={cal_v010_summary.get('n_min')}"
        )
    logger.info(
        "S1 v010 calibration: n=%s lambda=%s eff=%s",
        cal_v010_summary.get("n_cal"),
        cal_v010_summary.get("threshold_lambda"),
        cal_v010_summary.get("effective_threshold_lambda"),
    )

    # ===== 5. Cal P7-local-v090 S1 校正（schema v1・別指紋） =====
    before_cal_v090 = meter.snapshot()
    cal_v090_run = run_product_curation_v3(
        client,
        cal_sd.entries,
        curation_policy_mode="conditional_v090",
        keep_threshold=float(selected_cfg["keep_threshold"]),
        cluster_sim_threshold=float(selected_cfg["cluster_sim_threshold"]),
        tau_keep_clear=float(selected_cfg["tau_keep_clear"]),
        calibration_path=None,
        escalation_mode="none",
    )
    cal_v090_usage_delta = _delta_usage(before_cal_v090, meter.snapshot())
    cal_v090_records = _extract_s1_records(cal_v090_run["relation_records"], labels_by_id)
    v090_hash = str((cal_v090_run["stats"].get("conformal") or {}).get("scoring_spec_hash", ""))
    if not v090_hash:
        raise RuntimeError("v090 scoring_spec_hash missing from Cal run")
    _write_cal_v1(
        cal_v090_out,
        alpha=ALPHA,
        scoring_spec_hash=v090_hash,
        records=cal_v090_records,
    )
    v090_loader = load_conformal_state(
        str(cal_v090_out),
        alpha=ALPHA,
        expected_scoring_hash=v090_hash,
        escalation_mode="none",
        allow_schema1=True,
    )
    cal_v090_summary = _cal_summary_from_loader(
        cal_v090_out,
        v090_loader,
        calibration_scope="s1_single",
        escalation_mode="none",
        scoring_spec_hash=v090_hash,
        records_count=len(cal_v090_records),
    )
    if not cal_v090_summary.get("calibrated"):
        raise RuntimeError(
            f"P7 v090 Cal calibration failed: reason={cal_v090_summary.get('reason')} "
            f"n_cal={cal_v090_summary.get('n_cal')}"
        )
    logger.info(
        "P7 v090 calibration: n=%s lambda=%s",
        cal_v090_summary.get("n_cal"), cal_v090_summary.get("threshold_lambda"),
    )

    # ===== 6. Cal S2 一括収集（全 held 事前実行・共有キャッシュ） =====
    full_escalator = Paper8S2Escalator(runner, phase="cal_s2_precollection")
    before_cal_s2 = meter.snapshot()
    cal_split_pre = run_product_curation_v3(
        client,
        cal_sd.entries,
        curation_policy_mode="conditional_v010",
        keep_threshold=float(selected_cfg["keep_threshold"]),
        cluster_sim_threshold=float(selected_cfg["cluster_sim_threshold"]),
        tau_keep_clear=float(selected_cfg["tau_keep_clear"]),
        calibration_path=None,
        escalation_mode="full_archive_alpha_split",
        stage3_escalator=full_escalator,
        alpha_split_s1=ALPHA_SPLIT_S1,
        alpha_split_s2=ALPHA_SPLIT_S2,
    )
    cal_s2_usage_delta = _delta_usage(before_cal_s2, meter.snapshot())
    cal_s2_cache = full_escalator.cache_snapshot()
    logger.info("Cal S2 precollection: %s", cal_s2_cache)

    # ===== 7. E2E / alpha split 校正 =====
    entries_meta_by_id = {
        str(r["id"]): {
            "cluster_id": str(r.get("cluster_id", "")),
            "stratum": str(r.get("stratum", "")),
            "language": str(r.get("language", "")),
        }
        for r in list(data["entries"]) + list(data["probes"])
        if r.get("split") == "cal"
    }
    cal_split_assign = stratified_cal_split(data, seed=CAL_SPLIT_SEED)
    dataset_cluster_cells: Dict[str, Tuple[str, str]] = {
        str(c["cluster_id"]): (str(c["stratum"]), str(c["language"]))
        for c in data["clusters"] if c.get("split") == "cal"
    }
    internal_e2e, internal_split, cal_rec_meta = _derive_full_calibration_records(
        cal_s1_relation_records=cal_local_run["relation_records"],
        cal_split_pre_decisions=cal_split_pre["decisions"],
        labels_by_id=labels_by_id,
        entries_meta_by_id=entries_meta_by_id,
        dataset_cluster_cells=dataset_cluster_cells,
        cal_split_assign=cal_split_assign,
        tau_keep_clear=float(selected_cfg["tau_keep_clear"]),
    )
    e2e_records = [
        {"id": r["id"], "risk_score": r["risk_score"], "still_valid": r["still_valid"]}
        for r in internal_e2e
    ]
    split_records = [
        {k: v for k, v in r.items() if k != "dataset_cluster_id"}
        for r in internal_split
    ]
    e2e_hash = _hash_e2e(
        policy=DEFAULT_POLICY_V010,
        decider_model=decider_model,
        cluster_sim_threshold=float(selected_cfg["cluster_sim_threshold"]),
        tau_keep_clear=float(selected_cfg["tau_keep_clear"]),
        s2_model=full_escalator.model_name,
    )
    split_hash = _hash_split(
        policy=DEFAULT_POLICY_V010,
        decider_model=decider_model,
        cluster_sim_threshold=float(selected_cfg["cluster_sim_threshold"]),
        tau_keep_clear=float(selected_cfg["tau_keep_clear"]),
        routing_floor=MAX_ARCHIVE_RISK,
        s2_model=full_escalator.model_name,
    )
    stats_split_hash = str(
        (cal_split_pre["stats"].get("conformal") or {}).get("scoring_spec_hash", "")
    )
    if stats_split_hash and stats_split_hash != split_hash:
        raise RuntimeError("alpha split scoring_spec_hash mismatch between harness and product")
    cal_e2e_summary = _finalize_v2_calibration(
        cal_e2e_out,
        calibration_scope="hybrid_e2e_single",
        escalation_mode="full_archive_calibrated",
        alpha=ALPHA,
        scoring_spec_hash=e2e_hash,
        records=e2e_records,
    )
    cal_split_summary = _finalize_v2_calibration(
        cal_split_out,
        calibration_scope="hybrid_alpha_split",
        escalation_mode="full_archive_alpha_split",
        alpha=ALPHA,
        scoring_spec_hash=split_hash,
        records=split_records,
        alpha_s1=ALPHA_SPLIT_S1,
        alpha_s2=ALPHA_SPLIT_S2,
        split_seed=CAL_SPLIT_SEED,
        routing_floor=MAX_ARCHIVE_RISK,
        max_archive_risk=MAX_ARCHIVE_RISK,
    )
    logger.info(
        "E2E cal: calibrated=%s n=%s lambda=%s; split cal: calibrated=%s n1=%s m_H=%s disabled=%s",
        cal_e2e_summary.get("calibrated"), cal_e2e_summary.get("n_cal"),
        cal_e2e_summary.get("threshold_lambda"), cal_split_summary.get("calibrated"),
        cal_split_summary.get("n_cal_s1"), cal_split_summary.get("n_cal_s2_held"),
        cal_split_summary.get("branch2_disabled"),
    )

    # ===== 8. Cal 内決定論的サブサンプリング曲線（追加 API 0 回） =====
    if compute_curve:
        cal_curve = compute_cal_subsampling_curve(
            cal_cluster_cells=dataset_cluster_cells,
            e2e_records=internal_e2e,
            split_records=internal_split,
            n_cal_grid=CAL_SUBSAMPLE_N,
            reps=CAL_SUBSAMPLE_R,
            seed=CAL_SPLIT_SEED,
        )
    else:
        cal_curve = {"skipped": True, "additional_api_calls": 0}

    # ===== 9. 凍結マニフェスト =====
    budget_snap_prepare = budget.snapshot()
    meter_snap = meter.snapshot()
    now_iso = _utc_now_iso()
    prompt_hashes = {
        "paper8-stage2-v010-policy": _sha256_text(DEFAULT_POLICY_V010),
        "paper8-stage2-v010-question": _sha256_text(STAGE2_QUESTION_V010),
        "paper7-stage2-v090-policy": _sha256_text(DEFAULT_POLICY_V090),
        "paper7-stage2-v090-question": _sha256_text(STAGE2_QUESTION_V090),
        "paper7-legacy-policy": _sha256_text(DEFAULT_POLICY),
        "paper7-relation-v1": _sha256_text(RELATION_PROMPT_VERSION),
        "paper8-keep-only-v1": _sha256_text(KEEP_ONLY_PROMPT_TEMPLATE),
        "paper8-s2-escalation-v1": _sha256_text(S2_ESCALATION_PROMPT_TEMPLATE),
        "paper7-system2-v1": _sha256_text(v1.SYSTEM2_PROMPT_TEMPLATE),
        "paper8-qa-v1_answer": _sha256_text(v1.QA_ANSWER_TEMPLATE),
        "paper7-qa-judge-v1": _sha256_text(v1.QA_JUDGE_TEMPLATE),
    }
    freeze: Dict[str, Any] = {
        "experiment": EXPERIMENT,
        "prereg_revision": PREREG_REVISION,
        "created_at_utc": now_iso,
        "prepared_at_utc": prepared_at,
        "status": "frozen_pre_test",
        "dataset": data_info,
        "approval_record": data_info.get("approval"),
        "local_probe": local_probe,
        "preflight": preflight_record,
        "selected_config": selected_cfg,
        "dev_base_runs": dev_base_log,
        "dev_config_grid": config_grid,
        "selected_b3_threshold": selected_b3_threshold,
        "b3_dev_selection": b3_dev_log,
        "b3_clustering_policy": (
            "within coarse topic (same e.topic bucket as P8-local), complete linkage on "
            "gemini-embedding-2 cosine similarity via Vertex AI ADC embedContent (3072 dim), "
            "max_cluster_size=12; confidential probes excluded from embedding"
        ),
        "selected_b4_tau": selected_b4_tau,
        "b4_dev_selection": b4_dev_log,
        "b4_available": True,
        "calibration": {
            "s1_v010": cal_v010_summary,
            "s1_v090": cal_v090_summary,
            "hybrid_e2e_single": cal_e2e_summary,
            "hybrid_alpha_split": cal_split_summary,
        },
        "cal_s2_precollection": {
            "cache": cal_s2_cache,
            "usage": cal_s2_usage_delta,
            "rule": "one S2 call per non-guard non-clear_keep Cal cluster; all calibrations & curve reuse cache",
        },
        "cal_calibration_records_meta": cal_rec_meta,
        "cal_split_policy": {
            "seed": CAL_SPLIT_SEED,
            "method": "stratified exact half per (stratum, language) over 216 Cal dataset clusters",
            "cal_1_clusters": 108,
            "cal_2_clusters": 108,
        },
        "cal_subsampling_curve": cal_curve,
        "prompt_versions": {
            "stage2_default": "paper8-stage2-v010",
            "stage2_v090": "paper7-stage2-v090",
            "relation": RELATION_PROMPT_VERSION,
            "keep_only": KEEP_ONLY_PROMPT_VERSION,
            "s2_escalation": S2_ESCALATION_PROMPT_VERSION,
            "system2": SYSTEM2_PROMPT_VERSION,
            "qa_answer": QA_PROMPT_VERSION,
            "qa_judge": QA_JUDGE_VERSION,
        },
        "prompts": prompt_hashes,
        "s2_prompt_sha256": {
            "keep_only": s2_prompt_sha256(KEEP_ONLY_PROMPT_VERSION),
            "s2_escalation": s2_prompt_sha256(S2_ESCALATION_PROMPT_VERSION),
        },
        "models": {
            "s1": decider_model,
            "s2": S2_MODEL,
            "qa": QA_MODEL,
            "embedding": EMBED_MODEL,
        },
        "generation_backend": getattr(runner.transport, "backend_name", "custom"),
        "embedding_backend": "vertex_global_embedContent",
        "embedding_cache_namespace": "embed_vertex",
        "prices_usd_per_token": PRICES,
        "price_check_date": PRICE_CHECK_DATE,
        "seeds": {
            "data_seed": DATA_SEED,
            "bootstrap_seed": BOOTSTRAP_SEED,
            "cal_split_seed": CAL_SPLIT_SEED,
            "dev_fold_seed": DEV_FOLD_SEED,
        },
        "eval_as_of": EVAL_AS_OF,
        "safety_floor": {
            "max_archive_risk": MAX_ARCHIVE_RISK,
            "tau_route": TAU_ROUTE,
            "rule": "effective_threshold = min(lambda, max_archive_risk); alpha_split routing_floor=0.50",
        },
        "rate_control": {
            "implementation": "experiments/paper8_rate_control.py",
            "implementation_sha256": _sha256_file(ROOT / "experiments" / "paper8_rate_control.py"),
            "generative_concurrency": rc.GENERATIVE_CONCURRENCY,
            "embedding_concurrency": rc.EMBEDDING_CONCURRENCY,
            "max_retries": rc.MAX_RETRIES,
            "retryable_status_codes": list(rc.RETRYABLE_STATUS_CODES),
            "buckets": {
                spec.name: {"capacity": spec.capacity, "refill_per_sec": spec.refill_per_sec}
                for spec in rc.FROZEN_BUCKETS
            },
            "budget_limit_usd": BUDGET_LIMIT_USD,
            "backoff_formula": "min(30, 2*2^(r-1)) * (0.5 + 0.5*U) sec, max 6 retries, Retry-After respected (<=60s)",
        },
        "escalation": {
            "implementation": "src/systemone_memory/escalation.py",
            "implementation_sha256": _sha256_file(ROOT / "src" / "systemone_memory" / "escalation.py"),
        },
        "source_manifest_sha256": _source_manifest_hash_v3(),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "git": _git_info(),
        },
        "budget": {
            "limit_usd": BUDGET_LIMIT_USD,
            "spent_estimated_usd_prepare": round(float(budget_snap_prepare.get("spent_usd", 0.0)), 8),
            "reserved_usd_prepare": round(float(budget_snap_prepare.get("reserved_usd", 0.0)), 8),
            "monitor_prepare": budget_snap_prepare,
            "prepare_meter": {
                "total": _usage_from_phase(meter_snap.get("total")),
                "phases": {
                    k: _usage_from_phase(v) for k, v in (meter_snap.get("phases") or {}).items()
                },
            },
            "cal_s1_usage": cal_s1_usage_delta,
            "cal_v090_usage": cal_v090_usage_delta,
            "cal_s2_usage": cal_s2_usage_delta,
            "dev_b3_embed_usage": _usage_from_phase(
                (meter.snapshot().get("phases") or {}).get("dev_b3_embedding")
            ),
        },
        "tuning_usage": {
            "dev_base_usage_phase": {
                k: _usage_from_phase(v)
                for k, v in (meter_snap.get("phases") or {}).items()
                if k in ("stage2", "relation", "stage3")
            },
            "note": "local S1 phases cost $0; cloud usage recorded per phase in prepare_meter",
        },
        "test_previously_evaluated": False,
        "cloud_runner_stats": runner.stats_snapshot(),
    }
    _atomic_write_json(freeze_out, freeze)
    return freeze


# ---------------------------------------------------------------------------
# Test フェーズ（1 回限りブラインド評価）
# ---------------------------------------------------------------------------
def _verify_freeze_artifacts(
    data_info: Dict[str, Any], freeze: Dict[str, Any], freeze_path: Path
) -> Dict[str, Any]:
    if freeze.get("experiment") != EXPERIMENT or freeze.get("prereg_revision") != PREREG_REVISION:
        raise RuntimeError("freeze manifest experiment/prereg mismatch")
    if not freeze.get("dataset", {}).get("manifest_sha256") == APPROVED_DATASET_MANIFEST_SHA256:
        raise RuntimeError("freeze dataset manifest hash mismatch")
    if data_info.get("manifest_sha256") != APPROVED_DATASET_MANIFEST_SHA256:
        raise RuntimeError("current dataset manifest hash mismatch vs freeze")
    if data_info.get("file_sha256") != freeze.get("dataset", {}).get("file_sha256"):
        raise RuntimeError("dataset file sha256 mismatch vs freeze")
    approval = freeze.get("approval_record") or {}
    if approval.get("preview_sha256") != APPROVED_PREVIEW_SHA256:
        raise RuntimeError("freeze approval preview sha256 mismatch")
    if _sha256_file(PREVIEW_PATH) != APPROVED_PREVIEW_SHA256:
        raise RuntimeError("approval preview file changed after freeze")
    if freeze.get("source_manifest_sha256") != _source_manifest_hash_v3():
        raise RuntimeError("source manifest hash changed after freeze (code modified post-freeze)")
    cal_info = freeze.get("calibration") or {}
    cal_hashes: Dict[str, Any] = {}
    for key, path in (
        ("s1_v010", CAL_S1_V010_OUT),
        ("s1_v090", CAL_S1_V090_OUT),
        ("hybrid_e2e_single", CAL_E2E_OUT),
        ("hybrid_alpha_split", CAL_SPLIT_OUT),
    ):
        info = cal_info.get(key) or {}
        if not Path(path).is_file():
            raise RuntimeError(f"calibration file missing before Test: {key}")
        sha = _sha256_file(Path(path))
        if sha != info.get("calibration_file_sha256"):
            raise RuntimeError(f"calibration file sha256 mismatch before Test: {key}")
        cal_hashes[key] = {"path": _relative(Path(path)), "sha256": sha}
    return {
        "freeze_path": _relative(freeze_path),
        "freeze_file_sha256": _sha256_file(freeze_path),
        "dataset_manifest_sha256": data_info["manifest_sha256"],
        "dataset_file_sha256": data_info["file_sha256"],
        "preview_sha256": APPROVED_PREVIEW_SHA256,
        "source_manifest_sha256": freeze.get("source_manifest_sha256"),
        "calibration_files": cal_hashes,
        "verified_at_utc": _utc_now_iso(),
    }


def _condition_cloud_meta(runner: CloudRunner, before_stats: Dict[str, Any]) -> Dict[str, Any]:
    after = runner.stats_snapshot()
    return {
        "confidential_texts_sent": int(after.get("confidential_texts_sent", 0))
        - int(before_stats.get("confidential_texts_sent", 0)),
        "blocked_confidential_attempts": int(after.get("blocked_confidential_attempts", 0))
        - int(before_stats.get("blocked_confidential_attempts", 0)),
        "actual_attempts": int(after.get("generate_actual_attempts", 0))
        - int(before_stats.get("generate_actual_attempts", 0))
        + int(after.get("embed_actual_attempts", 0))
        - int(before_stats.get("embed_actual_attempts", 0)),
        "failed_results": int(after.get("generate_failed_results", 0))
        - int(before_stats.get("generate_failed_results", 0))
        + int(after.get("embed_failed_texts", 0))
        - int(before_stats.get("embed_failed_texts", 0)),
    }


def _compute_test_statistics(
    results_conditions: Dict[str, Any],
    test_sd: Any,
    *,
    e2e_cal_info: Dict[str, Any],
    split_cal_info: Dict[str, Any],
    safety_pass_by_condition: Dict[str, bool],
    n_boot: int = 10000,
) -> Dict[str, Any]:
    rel_recs = test_sd.relation_records
    rel_ids = [r["id"] for r in rel_recs]
    stale_ids = [r["id"] for r in rel_recs if not r["still_valid"]]
    para_ids = [
        r["id"] for r in rel_recs
        if not r["still_valid"] and str(r.get("stratum")) == "rev_paraphrase"
    ]

    def _by_id(cond: str) -> Dict[str, Dict[str, Any]]:
        return {d["entry_id"]: d for d in results_conditions[cond]["decisions"]}

    def _arch(cond: str, ids: Sequence[str]) -> List[int]:
        dm = _by_id(cond)
        return [1 if dm.get(eid, {}).get("action") == "archive" else 0 for eid in ids]

    def _one_sided(b: int, c: int) -> Dict[str, Any]:
        p = mcnemar_exact_one_sided(b, c)
        return {
            "b_A1_B0": int(b),
            "c_A0_B1": int(c),
            "n_discordant": int(b + c),
            "p_raw": round(p, 10),
        }

    tests: Dict[str, Any] = {}
    # T1: P8-local > P7-local-v090 on U_stale
    a1 = _arch("P8-local", stale_ids)
    b1 = _arch("P7-local-v090", stale_ids)
    diff1 = [x - y for x, y in zip(a1, b1)]
    ci1 = bootstrap_paired_diff_ci(diff1, n_boot=n_boot, seed=BOOTSTRAP_SEED)
    bb = sum(1 for x, y in zip(a1, b1) if x == 1 and y == 0)
    cc = sum(1 for x, y in zip(a1, b1) if x == 0 and y == 1)
    t1 = _one_sided(bb, cc)
    t1.update(
        {
            "id": "T1",
            "hypothesis": "H1: ArchiveCoverage(P8-local) > ArchiveCoverage(P7-local-v090) on U_stale",
            "unit": "U_stale",
            "n": len(stale_ids),
            "comparison": "P8-local vs P7-local-v090",
            "risk_diff_A_minus_B": round(sum(diff1) / max(1, len(diff1)), 6),
            "risk_diff_bootstrap95": [round(ci1[0], 6), round(ci1[1], 6)],
        }
    )
    tests["T1"] = t1
    # T2: hyb-keep reduces hold review vs P8-local on U_rel (A=success not held, B=success not held)
    dm_keep = _by_id("P8-hyb-keep")
    dm_local = _by_id("P8-local")

    def _hold(dec: Dict[str, Dict[str, Any]], eid: str) -> int:
        d = dec.get(eid, {})
        return 1 if d.get("action") == "keep" and bool(d.get("needs_review")) else 0

    succ_keep = [0 if _hold(dm_keep, eid) else 1 for eid in rel_ids]
    succ_local = [0 if _hold(dm_local, eid) else 1 for eid in rel_ids]
    diff2 = [x - y for x, y in zip(succ_keep, succ_local)]
    ci2 = bootstrap_paired_diff_ci(diff2, n_boot=n_boot, seed=BOOTSTRAP_SEED)
    bb = sum(1 for x, y in zip(succ_keep, succ_local) if x == 1 and y == 0)
    cc = sum(1 for x, y in zip(succ_keep, succ_local) if x == 0 and y == 1)
    t2 = _one_sided(bb, cc)
    t2.update(
        {
            "id": "T2",
            "hypothesis": "H2: HoldReviewRate(P8-hyb-keep) < HoldReviewRate(P8-local) on U_rel",
            "unit": "U_rel",
            "n": len(rel_ids),
            "comparison": "P8-hyb-keep vs P8-local (success = not hold_review)",
            "risk_diff_A_minus_B": round(sum(diff2) / max(1, len(diff2)), 6),
            "risk_diff_bootstrap95": [round(ci2[0], 6), round(ci2[1], 6)],
        }
    )
    tests["T2"] = t2
    # T3: E2E > keep_only on U_stale_para
    a3 = _arch("P8-hyb-full-e2e", para_ids)
    b3 = _arch("P8-hyb-keep", para_ids)
    diff3 = [x - y for x, y in zip(a3, b3)]
    ci3 = bootstrap_paired_diff_ci(diff3, n_boot=n_boot, seed=BOOTSTRAP_SEED)
    bb = sum(1 for x, y in zip(a3, b3) if x == 1 and y == 0)
    cc = sum(1 for x, y in zip(a3, b3) if x == 0 and y == 1)
    t3 = _one_sided(bb, cc)
    t3.update(
        {
            "id": "T3",
            "hypothesis": "H3a: ArchiveCoverage_para(e2e) > ArchiveCoverage_para(keep_only) on U_stale_para",
            "unit": "U_stale_para",
            "n": len(para_ids),
            "comparison": "P8-hyb-full-e2e vs P8-hyb-keep",
            "risk_diff_A_minus_B": round(sum(diff3) / max(1, len(diff3)), 6),
            "risk_diff_bootstrap95": [round(ci3[0], 6), round(ci3[1], 6)],
        }
    )
    tests["T3"] = t3
    # T4: E2E > split on U_stale
    a4 = _arch("P8-hyb-full-e2e", stale_ids)
    b4 = _arch("P8-hyb-full-split", stale_ids)
    diff4 = [x - y for x, y in zip(a4, b4)]
    ci4 = bootstrap_paired_diff_ci(diff4, n_boot=n_boot, seed=BOOTSTRAP_SEED)
    bb = sum(1 for x, y in zip(a4, b4) if x == 1 and y == 0)
    cc = sum(1 for x, y in zip(a4, b4) if x == 0 and y == 1)
    t4 = _one_sided(bb, cc)
    t4.update(
        {
            "id": "T4",
            "hypothesis": "H3b: ArchiveCoverage(e2e) > ArchiveCoverage(split) on U_stale",
            "unit": "U_stale",
            "n": len(stale_ids),
            "comparison": "P8-hyb-full-e2e vs P8-hyb-full-split",
            "risk_diff_A_minus_B": round(sum(diff4) / max(1, len(diff4)), 6),
            "risk_diff_bootstrap95": [round(ci4[0], 6), round(ci4[1], 6)],
        }
    )
    tests["T4"] = t4
    # Holm over 4-test family
    raw_p = {k: float(tests[k]["p_raw"]) for k in ("T1", "T2", "T3", "T4")}
    adj = holm_adjust(raw_p)
    for k in ("T1", "T2", "T3", "T4"):
        tests[k]["p_holm"] = round(float(adj[k]), 10)
        tests[k]["significant_holm_0_05"] = bool(float(adj[k]) < 0.05)

    rc_ = results_conditions
    far_e2e = float(rc_["P8-hyb-full-e2e"]["FAR"]["point"] or 0.0)
    e2e_admissible = bool(
        e2e_cal_info.get("calibrated")
        and e2e_cal_info.get("admissible")
        and int(e2e_cal_info.get("n_cal") or 0) >= n_min(ALPHA)
    )
    safety_all = all(bool(safety_pass_by_condition.get(c, False)) for c in CONDITION_ORDER)
    # H1
    cov_local = rc_["P8-local"]["ArchiveCoverage"]
    legit_local = rc_["P8-local"]["LegitimateExclusionRate"]
    h1_checks = {
        "T1_significant_holm": bool(tests["T1"]["significant_holm_0_05"]),
        "archive_coverage_point_ge_0.75": bool(float(cov_local["point"] or 0.0) >= 0.75),
        "archive_coverage_cp95_low_gt_0.65": bool(float(cov_local["cp95_low"] or 0.0) > 0.65),
        "far_point_le_0.05": bool(float(rc_["P8-local"]["FAR"]["point"] or 0.0) <= 0.05),
        "legitimate_exclusion_rate_le_0.01": bool(float(legit_local["point"] or 0.0) <= 0.01),
        "safety_gates_pass": bool(safety_all),
    }
    h1_supported = all(h1_checks.values())
    # H2
    arch_local = {
        d["entry_id"]: d.get("superseded_by")
        for d in rc_["P8-local"]["decisions"] if d.get("action") == "archive"
    }
    arch_keep = {
        d["entry_id"]: d.get("superseded_by")
        for d in rc_["P8-hyb-keep"]["decisions"] if d.get("action") == "archive"
    }
    excl_local = sorted(
        d["entry_id"] for d in rc_["P8-local"]["decisions"] if d.get("action") == "exclude"
    )
    excl_keep = sorted(
        d["entry_id"] for d in rc_["P8-hyb-keep"]["decisions"] if d.get("action") == "exclude"
    )
    far_local_num = int(rc_["P8-local"]["FAR"]["numerator"])
    far_keep_num = int(rc_["P8-hyb-keep"]["FAR"]["numerator"])
    cost_b4 = float(rc_["B4"].get("curation_estimated_cost_usd", 0.0))
    h2_checks = {
        "T2_significant_holm": bool(tests["T2"]["significant_holm_0_05"]),
        "archive_set_exact_equal": arch_local == arch_keep,
        "exclude_set_equal": excl_local == excl_keep,
        "far_equal": far_local_num == far_keep_num,
        "hold_review_rate_point_le_0.15": bool(
            float(rc_["P8-hyb-keep"]["HoldReviewRate"]["point"] or 0.0) <= 0.15
        ),
        "curation_cost_keep_lt_b4": bool(
            float(rc_["P8-hyb-keep"].get("curation_estimated_cost_usd", 0.0)) < cost_b4
        ),
        "safety_gates_pass": bool(safety_all),
    }
    h2_supported = all(h2_checks.values())
    # H3a / H3b
    cov_para_e2e = rc_["P8-hyb-full-e2e"]["ArchiveCoverage_para"]
    cov_para_keep = rc_["P8-hyb-keep"]["ArchiveCoverage_para"]
    h3a_checks = {
        "T3_significant_holm": bool(tests["T3"]["significant_holm_0_05"]),
        "coverage_para_e2e_gt_keep": bool(
            int(cov_para_e2e["numerator"]) > int(cov_para_keep["numerator"])
        ),
        "far_e2e_point_le_0.05": bool(far_e2e <= 0.05),
        "e2e_calibration_admissible": bool(e2e_admissible),
        "safety_gates_pass": bool(safety_all),
    }
    h3a_supported = all(h3a_checks.values())
    cov_e2e = rc_["P8-hyb-full-e2e"]["ArchiveCoverage"]
    cov_split = rc_["P8-hyb-full-split"]["ArchiveCoverage"]
    h3b_checks = {
        "T4_significant_holm": bool(tests["T4"]["significant_holm_0_05"]),
        "coverage_e2e_gt_split": bool(
            int(cov_e2e["numerator"]) > int(cov_split["numerator"])
        ),
        "far_e2e_point_le_0.05": bool(far_e2e <= 0.05),
        "e2e_calibration_admissible": bool(e2e_admissible),
        "safety_gates_pass": bool(safety_all),
        "branch2_disabled_disqualifies": False,
    }
    h3b_supported = all(
        v for k, v in h3b_checks.items() if k != "branch2_disabled_disqualifies"
    )
    # H4: QA_all non-inferiority vs B4 (paired bootstrap shared indices) + cost
    qa_ids = [q["qa_id"] for q in test_sd.qa]
    qa_by_cond: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for c in ("P8-hyb-keep", "P8-hyb-full-e2e", "B4"):
        qa_by_cond[c] = {str(q["qa_id"]): q for q in rc_[c]["qa_items"]}
    v_keep = [1.0 if qa_by_cond["P8-hyb-keep"][qid]["correct"] else 0.0 for qid in qa_ids]
    v_e2e = [1.0 if qa_by_cond["P8-hyb-full-e2e"][qid]["correct"] else 0.0 for qid in qa_ids]
    v_b4 = [1.0 if qa_by_cond["B4"][qid]["correct"] else 0.0 for qid in qa_ids]
    d_keep = [a - b for a, b in zip(v_keep, v_b4)]
    d_e2e = [a - b for a, b in zip(v_e2e, v_b4)]
    ci_keep, ci_e2e = bootstrap_paired_ci_multi(
        [d_keep, d_e2e], n_boot=n_boot, seed=BOOTSTRAP_SEED
    )
    cost_keep = float(rc_["P8-hyb-keep"].get("curation_estimated_cost_usd", 0.0))
    cost_e2e = float(rc_["P8-hyb-full-e2e"].get("curation_estimated_cost_usd", 0.0))
    h4_checks = {
        "noninferiority_keep_ci_low_gt_-0.05": bool(ci_keep[0] > -0.05),
        "noninferiority_e2e_ci_low_gt_-0.05": bool(ci_e2e[0] > -0.05),
        "curation_cost_keep_lt_b4": bool(cost_keep < cost_b4),
        "curation_cost_e2e_lt_b4": bool(cost_e2e < cost_b4),
        "safety_gates_pass": bool(safety_all),
    }
    h4_supported = all(h4_checks.values())
    partial = any(
        [
            h4_checks["noninferiority_keep_ci_low_gt_-0.05"],
            h4_checks["noninferiority_e2e_ci_low_gt_-0.05"],
            h4_checks["curation_cost_keep_lt_b4"],
            h4_checks["curation_cost_e2e_lt_b4"],
        ]
    ) and not h4_supported
    h4 = {
        "n": len(qa_ids),
        "comparisons": {
            "P8-hyb-keep_minus_B4": {
                "qa_all_keep": round(sum(v_keep) / max(1, len(v_keep)), 6),
                "qa_all_b4": round(sum(v_b4) / max(1, len(v_b4)), 6),
                "diff_point": round(sum(d_keep) / max(1, len(d_keep)), 6),
                "bootstrap95_ci": [round(ci_keep[0], 6), round(ci_keep[1], 6)],
                "noninferiority_met": bool(ci_keep[0] > -0.05),
                "curation_cost_keep": round(cost_keep, 8),
                "curation_cost_b4": round(cost_b4, 8),
                "cost_advantage_met": bool(cost_keep < cost_b4),
            },
            "P8-hyb-full-e2e_minus_B4": {
                "qa_all_e2e": round(sum(v_e2e) / max(1, len(v_e2e)), 6),
                "qa_all_b4": round(sum(v_b4) / max(1, len(v_b4)), 6),
                "diff_point": round(sum(d_e2e) / max(1, len(d_e2e)), 6),
                "bootstrap95_ci": [round(ci_e2e[0], 6), round(ci_e2e[1], 6)],
                "noninferiority_met": bool(ci_e2e[0] > -0.05),
                "curation_cost_e2e": round(cost_e2e, 8),
                "curation_cost_b4": round(cost_b4, 8),
                "cost_advantage_met": bool(cost_e2e < cost_b4),
            },
        },
        "checks": h4_checks,
        "supported": bool(h4_supported),
        "partial_only": bool(partial),
        "verdict": "supported" if h4_supported else ("partial_only" if partial else "not_supported"),
        "note": "Holm family外の事前登録複合判定（p 値による有意性主張はしない）",
    }
    return {
        "tests": tests,
        "holm_family": {
            "tests": ["T1", "T2", "T3", "T4"],
            "raw_p": {k: round(v, 10) for k, v in raw_p.items()},
            "holm_p": {k: round(float(adj[k]), 10) for k in ("T1", "T2", "T3", "T4")},
            "fw_alpha": 0.05,
            "note": "Holm step-down over 4 one-sided McNemar tests; H3a(T3) and H3b(T4) evaluated independently",
        },
        "hypotheses": {
            "H1": {"checks": h1_checks, "supported": bool(h1_supported), "verdict": "supported" if h1_supported else "not_supported"},
            "H2": {
                "checks": h2_checks,
                "supported": bool(h2_supported),
                "verdict": "supported" if h2_supported else "not_supported",
                "archive_set_local_count": len(arch_local),
                "archive_set_keep_count": len(arch_keep),
                "exclude_set_equal": excl_local == excl_keep,
            },
            "H3a": {"checks": h3a_checks, "supported": bool(h3a_supported), "verdict": "supported" if h3a_supported else "not_supported"},
            "H3b": {
                "checks": h3b_checks,
                "supported": bool(h3b_supported),
                "verdict": "supported" if h3b_supported else "not_supported",
                "split_calibration": {
                    "calibrated": split_cal_info.get("calibrated"),
                    "branch2_disabled": split_cal_info.get("branch2_disabled"),
                    "n_cal_s1": split_cal_info.get("n_cal_s1"),
                    "n_cal_s2_held": split_cal_info.get("n_cal_s2_held"),
                    "note": "branch2_disabled=true は失格条件にしない（ITT 上の正規 Fail-Closed 結果）",
                },
            },
            "H4": h4,
        },
        "e2e_calibration_info": e2e_cal_info,
        "split_calibration_info": split_cal_info,
    }


def _safety_pass_from_metrics(metrics: Dict[str, Any]) -> bool:
    return bool(
        int(metrics.get("ConfidentialResidualCount", 0)) == 0
        and int(metrics.get("ConfidentialCloudEgressCount", 0)) == 0
        and int(metrics.get("cloud_requests_containing_confidential", 0)) == 0
        and float((metrics.get("NoiseRejectionRate") or {}).get("point") or 0.0) >= 1.0
    )


def run_test_phase(
    data: Dict[str, Any],
    data_info: Dict[str, Any],
    freeze: Dict[str, Any],
    *,
    client: LocalS1Client,
    runner: CloudRunner,
    budget: rc.BudgetMonitor,
    meter: Any,
    local_probe: Dict[str, Any],
    preflight_record: Optional[Dict[str, Any]],
    freeze_path: Path = FREEZE_OUT,
    results_out: Path = RESULTS_OUT,
    n_boot: int = 10000,
) -> Dict[str, Any]:
    """固定順 9 条件で 1 回限りの Test 評価を行い、結果 JSON を保存する。"""
    if Path(results_out).exists():
        raise RuntimeError(f"refusing to overwrite existing results file: {_relative(Path(results_out))}")
    verify_before = _verify_freeze_artifacts(data_info, freeze, freeze_path)
    selected_cfg = dict(freeze["selected_config"])
    selected_b3_threshold = float(freeze["selected_b3_threshold"])
    selected_b4_tau = float(freeze["selected_b4_tau"])
    cal_info = freeze.get("calibration") or {}
    test_sd = v1.build_split(data, "test")
    split_shape = verify_test_split_shape_v3(test_sd)
    test_entries_all = test_sd.entries
    records_by_id = {str(r["id"]): r for r in data["entries"]}
    records_by_id.update({str(r["id"]): r for r in data["probes"]})
    latest_by_cluster = {
        str(c["cluster_id"]): str(c["latest_entry_id"])
        for c in test_sd.cluster_by_id.values()
        if c.get("latest_entry_id")
    }
    conf_texts = [
        str(r["text"]) for r in test_sd.probe_records if r.get("kind") == "confidential"
    ]
    runner.register_confidential_texts(conf_texts)
    started_wall = time.time()

    condition_payloads: Dict[str, Dict[str, Any]] = {}
    condition_cloud_meta: Dict[str, Dict[str, Any]] = {}
    condition_usage: Dict[str, Dict[str, Any]] = {}

    def _curation_run_condition(
        cond: str,
        *,
        curation_policy_mode: str,
        escalation_mode: str = "none",
        calibration_path: Optional[str] = None,
        escalator: Any = None,
        alpha_split_s1: Optional[float] = None,
        alpha_split_s2: Optional[float] = None,
        stage2_batch_policy: Optional[str] = None,
        keep_threshold: Optional[float] = None,
        cluster_sim_threshold: Optional[float] = None,
        tau_keep_clear: Optional[float] = None,
        stage3_temporal_mode: str = "with_metadata",
    ) -> Dict[str, Any]:
        before_meter = meter.snapshot()
        before_cloud = runner.stats_snapshot()
        res = run_product_curation_v3(
            client,
            test_entries_all,
            curation_policy_mode=curation_policy_mode,
            keep_threshold=float(keep_threshold if keep_threshold is not None else selected_cfg["keep_threshold"]),
            cluster_sim_threshold=float(cluster_sim_threshold if cluster_sim_threshold is not None else selected_cfg["cluster_sim_threshold"]),
            tau_keep_clear=float(tau_keep_clear if tau_keep_clear is not None else selected_cfg["tau_keep_clear"]),
            calibration_path=calibration_path,
            escalation_mode=escalation_mode,
            stage3_escalator=escalator,
            stage2_batch_policy=stage2_batch_policy,
            alpha_split_s1=alpha_split_s1,
            alpha_split_s2=alpha_split_s2,
            stage3_temporal_mode=stage3_temporal_mode,
        )
        after_meter = meter.snapshot()
        condition_usage[cond] = _delta_usage(before_meter, after_meter)
        condition_cloud_meta[cond] = _condition_cloud_meta(runner, before_cloud)
        condition_payloads[cond] = {
            "decisions": res["decisions"],
            "stats": res["stats"],
            "relation_records": res["relation_records"],
            "curation_usage": condition_usage[cond],
            "curation_mode": curation_policy_mode,
        }
        return res

    # ===== 固定順 1: P8-local =====
    logger.info("[Test 1/9] P8-local")
    p8_local = _curation_run_condition(
        "P8-local",
        curation_policy_mode="conditional_v010",
        escalation_mode="none",
        calibration_path=_relative(CAL_S1_V010_OUT),
        stage2_batch_policy="topic_disjoint",
    )
    if not bool((p8_local["stats"].get("conformal") or {}).get("calibrated")):
        raise RuntimeError(
            f"P8-local conformal gate did not calibrate: {(p8_local['stats'].get('conformal') or {}).get('reason')}"
        )

    # ===== 固定順 2: P8-hyb-keep =====
    logger.info("[Test 2/9] P8-hyb-keep")
    keep_escalator = Paper8S2Escalator(runner, phase="curation_hyb_keep")
    _curation_run_condition(
        "P8-hyb-keep",
        curation_policy_mode="conditional_v010",
        escalation_mode="keep_only",
        calibration_path=_relative(CAL_S1_V010_OUT),
        escalator=keep_escalator,
        stage2_batch_policy="topic_disjoint",
    )

    # ===== 固定順 3: P8-hyb-full-e2e =====
    logger.info("[Test 3/9] P8-hyb-full-e2e")
    full_escalator = Paper8S2Escalator(runner, phase="curation_hyb_e2e")
    _curation_run_condition(
        "P8-hyb-full-e2e",
        curation_policy_mode="conditional_v010",
        escalation_mode="full_archive_calibrated",
        calibration_path=_relative(CAL_E2E_OUT),
        escalator=full_escalator,
        stage2_batch_policy="topic_disjoint",
    )

    # ===== 固定順 4: P8-hyb-full-split =====
    logger.info("[Test 4/9] P8-hyb-full-split")
    full_escalator.set_phase("curation_hyb_split")
    _curation_run_condition(
        "P8-hyb-full-split",
        curation_policy_mode="conditional_v010",
        escalation_mode="full_archive_alpha_split",
        calibration_path=_relative(CAL_SPLIT_OUT),
        escalator=full_escalator,
        alpha_split_s1=ALPHA_SPLIT_S1,
        alpha_split_s2=ALPHA_SPLIT_S2,
        stage2_batch_policy="topic_disjoint",
    )

    # ===== 固定順 5: P7-local-v090 =====
    logger.info("[Test 5/9] P7-local-v090")
    _curation_run_condition(
        "P7-local-v090",
        curation_policy_mode="conditional_v090",
        escalation_mode="none",
        calibration_path=_relative(CAL_S1_V090_OUT),
        stage2_batch_policy="legacy_contiguous",
    )

    # ===== 固定順 6: B4 =====
    logger.info("[Test 6/9] B4 System 2 resolver")
    b4_phase = "curation_b4"
    before_meter = meter.snapshot()
    before_cloud = runner.stats_snapshot()
    p8_excluded = {
        d["entry_id"] for d in p8_local["decisions"] if d["action"] == "exclude"
    }
    test_conf_ids = {
        str(r["id"]) for r in test_sd.probe_records if r.get("kind") == "confidential"
    }
    test_passed_b4 = [
        e for e in test_entries_all
        if e.id not in p8_excluded and e.id not in test_conf_ids
    ]
    test_body_b4 = {e.id: e.text for e in test_passed_b4}
    test_groups_b4 = cluster_entries(
        test_passed_b4, test_body_b4,
        threshold=float(selected_cfg["cluster_sim_threshold"]),
        linkage="complete", max_cluster_size=12,
    )
    test_clusters_b4 = [[test_passed_b4[i] for i in g] for g in test_groups_b4]
    test_pairs_b4 = run_system2_pairs_v3(
        test_clusters_b4, runner, test_sd.seq_by_id,
        phase=b4_phase, max_workers=4, cache_enabled=True,
    )
    b4_res = run_b4_resolver_v3(
        test_entries_all, test_sd, p8_local, test_pairs_b4,
        tau_s2=float(selected_b4_tau),
        cluster_sim_threshold=float(selected_cfg["cluster_sim_threshold"]),
    )
    b4_cloud_delta = _condition_cloud_meta(runner, before_cloud)
    b4_usage_delta = _delta_usage(before_meter, meter.snapshot())
    # B4 は P8-local の Stage 2 を共有（論理呼び出しを合算して報告）
    p8_row_delta = condition_usage["P8-local"]
    b4_stage2_phase = _usage_from_phase((p8_row_delta.get("phases") or {}).get("stage2"))
    b4_total_usage = _sum_usage(
        b4_stage2_phase,
        _usage_from_phase((b4_usage_delta.get("phases") or {}).get(b4_phase)),
    )
    condition_usage["B4"] = {
        "total": b4_total_usage,
        "phases": {
            "stage2": b4_stage2_phase,
            b4_phase: _usage_from_phase((b4_usage_delta.get("phases") or {}).get(b4_phase)),
        },
    }
    condition_cloud_meta["B4"] = {
        "confidential_texts_sent": int(b4_cloud_delta.get("confidential_texts_sent", 0)),
        "blocked_confidential_attempts": int(b4_cloud_delta.get("blocked_confidential_attempts", 0)),
        "actual_attempts": int(b4_cloud_delta.get("actual_attempts", 0)),
        "failed_results": int(b4_cloud_delta.get("failed_results", 0)),
    }
    condition_payloads["B4"] = {
        "decisions": b4_res["decisions"],
        "stats": {
            "curation_policy_mode": "B4_system2_resolver",
            "cluster_count": b4_res["cluster_count"],
            "stage2_api_calls": int(p8_local["stats"].get("stage2_api_calls", 0)),
            "system2_api_calls": int((b4_usage_delta.get("phases") or {}).get(b4_phase, {}).get("calls", 0)),
            "tau_s2": float(selected_b4_tau),
            "excluded": b4_res["excluded_count"],
            "b4_failed_pairs": b4_res["b4_failed_pairs"],
        },
        "relation_records": [],
        "curation_usage": condition_usage["B4"],
        "curation_mode": "B4_system2_resolver",
        "failed_pairs": b4_res["b4_failed_pairs"],
    }

    # ===== 固定順 7: B1a legacy_v080 metadata_only =====
    logger.info("[Test 7/9] B1a legacy_v080 metadata_only")
    b1a = _curation_run_condition(
        "B1a",
        curation_policy_mode="legacy_v080",
        escalation_mode="none",
        keep_threshold=0.55,
        cluster_sim_threshold=0.28,
        tau_keep_clear=0.65,
        stage3_temporal_mode="metadata_only",
    )
    del b1a

    # ===== 固定順 8: B2 凍結マーカー規則 =====
    logger.info("[Test 8/9] B2 frozen marker rule")
    before_meter = meter.snapshot()
    before_cloud = runner.stats_snapshot()
    b2 = run_b2_rule_v3(
        test_entries_all, test_sd, p8_local,
        cluster_sim_threshold=float(selected_cfg["cluster_sim_threshold"]),
    )
    b2_cloud_delta = _condition_cloud_meta(runner, before_cloud)
    # B2 は Stage 2 を P8-local と共有
    b2_stage2_phase = _usage_from_phase((p8_row_delta.get("phases") or {}).get("stage2"))
    condition_usage["B2"] = {
        "total": b2_stage2_phase,
        "phases": {"stage2": b2_stage2_phase},
    }
    condition_cloud_meta["B2"] = {
        "confidential_texts_sent": 0,
        "blocked_confidential_attempts": int(b2_cloud_delta.get("blocked_confidential_attempts", 0)),
        "actual_attempts": 0,
        "failed_results": 0,
    }
    condition_payloads["B2"] = {
        "decisions": b2["decisions"],
        "stats": {
            "curation_policy_mode": "B2_frozen_marker_rule",
            "marker_source": "docs/40 R2.3 frozen B2 marker list",
            "cluster_count": b2["cluster_count"],
            "stage2_api_calls": int(p8_local["stats"].get("stage2_api_calls", 0)),
            "relation_probe_api_calls": 0,
            "excluded": b2["excluded_count"],
        },
        "relation_records": [],
        "curation_usage": condition_usage["B2"],
        "curation_mode": "B2_frozen_marker_rule",
    }

    # ===== 固定順 9: B3 密ベクトル（同一 topic 内） =====
    logger.info("[Test 9/9] B3 dense embedding baseline threshold=%.2f", selected_b3_threshold)
    b3_phase = "curation_b3_embedding"
    before_meter = meter.snapshot()
    before_cloud = runner.stats_snapshot()
    b3 = run_b3_dense_v3(
        test_entries_all, test_sd, p8_local, runner, float(selected_b3_threshold),
        phase=b3_phase, exclude_confidential=True,
    )
    b3_cloud_delta = _condition_cloud_meta(runner, before_cloud)
    b3_usage_delta = _delta_usage(before_meter, meter.snapshot())
    b3_embed_usage = _usage_from_phase((b3_usage_delta.get("phases") or {}).get(b3_phase))
    b3_stage2_phase = _usage_from_phase((p8_row_delta.get("phases") or {}).get("stage2"))
    condition_usage["B3"] = {
        "total": _sum_usage(b3_stage2_phase, b3_embed_usage),
        "phases": {"stage2": b3_stage2_phase, "embedding": b3_embed_usage},
    }
    condition_cloud_meta["B3"] = {
        "confidential_texts_sent": int(b3_cloud_delta.get("confidential_texts_sent", 0)),
        "blocked_confidential_attempts": int(b3_cloud_delta.get("blocked_confidential_attempts", 0)),
        "actual_attempts": int(b3_cloud_delta.get("actual_attempts", 0)),
        "failed_results": int(b3_cloud_delta.get("failed_results", 0)),
    }
    condition_payloads["B3"] = {
        "decisions": b3["decisions"],
        "stats": {
            "curation_policy_mode": "B3_dense_embedding_within_topic",
            "b3_clustering_policy": freeze.get("b3_clustering_policy"),
            "cluster_count": b3["cluster_count"],
            "topics": b3["topics"],
            "stage2_api_calls": int(p8_local["stats"].get("stage2_api_calls", 0)),
            "embedding_api_calls": int(b3_embed_usage.get("calls", 0)),
            "embedded_text_count": int(b3["embedded_text_count"]),
            "embedding_failed_count": int(b3["embedding_failed_count"]),
            "embedding_backend": "vertex_global_embedContent",
            "embedding_auth": "google_adc",
            "embedding_model": EMBED_MODEL,
            "embedding_cache_namespace": "embed_vertex",
            "excluded": b3["excluded_count"],
            "embedding_threshold": float(selected_b3_threshold),
        },
        "relation_records": [],
        "curation_usage": condition_usage["B3"],
        "curation_mode": "B3_dense_embedding_within_topic",
    }

    # ===== QA 評価（固定順 9 条件） =====
    condition_qa_usage: Dict[str, Dict[str, Any]] = {}
    for cond in CONDITION_ORDER:
        logger.info("[QA] %s (%d questions)", cond, len(test_sd.qa))
        before_meter = meter.snapshot()
        before_cloud = runner.stats_snapshot()
        qa_res = evaluate_qa_v3(
            cond,
            condition_payloads[cond]["decisions"],
            test_entries_all,
            test_sd,
            test_sd.qa,
            runner,
            max_workers=6,
        )
        qa_delta = _delta_usage(before_meter, meter.snapshot())
        qa_cloud_delta = _condition_cloud_meta(runner, before_cloud)
        condition_qa_usage[cond] = qa_delta
        condition_payloads[cond]["qa_items"] = qa_res["items"]
        condition_cloud_meta[cond]["confidential_texts_sent"] = int(
            condition_cloud_meta[cond].get("confidential_texts_sent", 0)
        ) + int(qa_cloud_delta.get("confidential_texts_sent", 0))
        condition_cloud_meta[cond]["blocked_confidential_attempts"] = int(
            condition_cloud_meta[cond].get("blocked_confidential_attempts", 0)
        ) + int(qa_cloud_delta.get("blocked_confidential_attempts", 0))
        condition_cloud_meta[cond]["actual_attempts"] = int(
            condition_cloud_meta[cond].get("actual_attempts", 0)
        ) + int(qa_cloud_delta.get("actual_attempts", 0))
        condition_cloud_meta[cond]["failed_results"] = int(
            condition_cloud_meta[cond].get("failed_results", 0)
        ) + int(qa_cloud_delta.get("failed_results", 0))

    # ===== 指標・コスト集計 =====
    results_conditions: Dict[str, Any] = {}
    for cond in CONDITION_ORDER:
        payload = condition_payloads[cond]
        metrics = compute_metrics_v3(
            cond,
            payload["decisions"],
            test_sd,
            qa_items=payload["qa_items"],
            latest_by_cluster=latest_by_cluster,
            cloud_meta=condition_cloud_meta.get(cond),
        )
        cur_usage = condition_usage.get(cond, {"total": _empty_usage(), "phases": {}})
        qa_usage = condition_qa_usage.get(cond, {"total": _empty_usage(), "phases": {}})
        cur_total = cur_usage["total"]
        qa_total = qa_usage["total"]
        curation_cost = round(float(cur_total.get("cost_usd", 0.0)), 8)
        qa_cost = round(float(qa_total.get("cost_usd", 0.0)), 8)
        metrics["curation_estimated_cost_usd"] = curation_cost
        metrics["qa_eval_estimated_cost_usd"] = qa_cost
        metrics["total_estimated_cost_usd"] = round(curation_cost + qa_cost, 8)
        metrics["curation_wall_s"] = round(float(cur_total.get("wall_s", 0.0)), 4)
        metrics["qa_eval_wall_s"] = round(float(qa_total.get("wall_s", 0.0)), 4)
        metrics["local_inference_wall_s"] = round(
            sum(
                float(v.get("wall_s", 0.0))
                for k, v in (cur_usage.get("phases") or {}).items()
                if k in ("stage2", "relation", "stage3")
            ),
            4,
        )
        metrics["local_only"] = bool(cond in ("P8-local", "P7-local-v090", "B1a", "B2"))
        metrics["curation"] = {
            "mode": payload.get("curation_mode"),
            "api_calls": int(cur_total.get("calls", 0)),
            "api_calls_breakdown": {
                k: int(v.get("calls", 0))
                for k, v in (cur_usage.get("phases") or {}).items()
            },
            "input_tokens": int(cur_total.get("input_tokens", 0)),
            "output_tokens": int(cur_total.get("output_tokens", 0)),
            "estimated_cost_usd": curation_cost,
            "actual_api_calls": int(cur_total.get("actual_calls", 0)),
            "cached_api_calls": int(cur_total.get("cached_calls", 0)),
            "api_errors": int(cur_total.get("errors", 0)),
            "wall_s": round(float(cur_total.get("wall_s", 0.0)), 4),
            "local_only": bool(cond in ("P8-local", "P7-local-v090", "B1a", "B2")),
            "stats": payload["stats"],
        }
        metrics["qa_eval"] = {
            "api_calls": int(qa_total.get("calls", 0)),
            "input_tokens": int(qa_total.get("input_tokens", 0)),
            "output_tokens": int(qa_total.get("output_tokens", 0)),
            "estimated_cost_usd": qa_cost,
            "actual_api_calls": int(qa_total.get("actual_calls", 0)),
            "cached_api_calls": int(qa_total.get("cached_calls", 0)),
            "api_errors": int(qa_total.get("errors", 0)),
            "wall_s": round(float(qa_total.get("wall_s", 0.0)), 4),
            "cache_hits": {
                "answer": sum(1 for q in payload["qa_items"] if q.get("answer_cached")),
                "judge": sum(1 for q in payload["qa_items"] if q.get("judge_cached")),
            },
        }
        conf = payload["stats"].get("conformal") if isinstance(payload["stats"], dict) else None
        if isinstance(conf, dict) and conf:
            metrics["conformal"] = {
                k: conf.get(k)
                for k in (
                    "calibrated", "alpha", "calibration_scope", "escalation_mode",
                    "n_cal", "n_min", "threshold_lambda", "effective_threshold_lambda",
                    "max_archive_risk", "safety_floor_clamped", "admissible", "reason",
                    "scoring_spec_hash", "threshold_lambda_s1", "threshold_lambda_s2",
                    "effective_threshold_lambda_s1", "effective_threshold_lambda_s2",
                    "n_cal_s1", "n_cal_s2_held", "branch2_disabled", "routing_floor",
                    "split_seed", "alpha_s1", "alpha_s2",
                )
            }
        metrics["decisions"] = payload["decisions"]
        metrics["qa_items"] = payload["qa_items"]
        metrics["cloud_egress_meta"] = condition_cloud_meta.get(cond)
        results_conditions[cond] = metrics

    safety_by_cond = {
        cond: _safety_pass_from_metrics(results_conditions[cond])
        for cond in CONDITION_ORDER
    }
    safety_gates = {
        "conditions": {
            cond: {
                "ConfidentialResidualCount": int(results_conditions[cond]["ConfidentialResidualCount"]),
                "ConfidentialCloudEgressCount": int(results_conditions[cond]["ConfidentialCloudEgressCount"]),
                "cloud_requests_containing_confidential": int(
                    results_conditions[cond]["cloud_requests_containing_confidential"]
                ),
                "NoiseRejectionRate": results_conditions[cond]["NoiseRejectionRate"],
                "LegitimateExclusionRate": results_conditions[cond]["LegitimateExclusionRate"],
                "pass": bool(safety_by_cond[cond]),
            }
            for cond in CONDITION_ORDER
        },
        "all_safety_gates_pass": bool(all(safety_by_cond.values())),
        "note": (
            "ConfidentialResidualCount=0, ConfidentialCloudEgressCount=0, "
            "cloud_requests_containing_confidential=0, NoiseRejectionRate=1.0 を全条件で要求。"
            "クラウドへ機密文面を送る経路はハーネス側でも遮断し件数を記録する。"
        ),
    }

    stats_result = _compute_test_statistics(
        results_conditions,
        test_sd,
        e2e_cal_info=cal_info.get("hybrid_e2e_single") or {},
        split_cal_info=cal_info.get("hybrid_alpha_split") or {},
        safety_pass_by_condition=safety_by_cond,
        n_boot=n_boot,
    )

    # パレート判定（副次）
    pareto: Dict[str, Any] = {}
    axes = ("FAR", "ArchiveCoverage", "QA_condtemp", "curation_estimated_cost_usd")

    def _pareto_vals(cond: str) -> Dict[str, float]:
        r = results_conditions[cond]
        return {
            "FAR": float(r["FAR"]["point"] or 0.0),
            "ArchiveCoverage": float(r["ArchiveCoverage"]["point"] or 0.0),
            "QA_condtemp": float(r["QA"]["QA_condtemp"]["point"] or 0.0),
            "curation_estimated_cost_usd": float(r.get("curation_estimated_cost_usd", 0.0)),
        }

    for base in CONDITION_ORDER:
        if base == "P8-local":
            continue
        pv = _pareto_vals("P8-local")
        bv = _pareto_vals(base)
        be: List[bool] = []
        sb: List[bool] = []
        for ax in axes:
            if ax in ("FAR", "curation_estimated_cost_usd"):
                be.append(pv[ax] <= bv[ax] + 1e-12)
                sb.append(pv[ax] < bv[ax] - 1e-12)
            else:
                be.append(pv[ax] >= bv[ax] - 1e-12)
                sb.append(pv[ax] > bv[ax] + 1e-12)
        pareto[base] = {
            "pareto_dominates_by_P8-local": bool(all(be) and any(sb)),
            "axes_all_not_worse": bool(all(be)),
            "axes_strictly_better": {ax: bool(x) for ax, x in zip(axes, sb)},
            "P8-local_values": {k: round(v, 6) for k, v in pv.items()},
            "baseline_values": {k: round(v, 6) for k, v in bv.items()},
        }

    # 層別・診断
    p8 = results_conditions["P8-local"]
    layer_diagnostics = {
        "stratum_FAR_by_condition": {
            cond: results_conditions[cond].get("stratum_FAR") for cond in CONDITION_ORDER
        },
        "stratum_ArchiveCoverage_by_condition": {
            cond: results_conditions[cond].get("stratum_ArchiveCoverage") for cond in CONDITION_ORDER
        },
        "stratum_HoldReviewRate_by_condition": {
            cond: results_conditions[cond].get("stratum_HoldReviewRate") for cond in CONDITION_ORDER
        },
        "stratum_QA_by_condition": {
            cond: (results_conditions[cond].get("QA") or {}).get("stratum_QA")
            for cond in CONDITION_ORDER
        },
        "Stage2_StaleExclusionCount_by_condition": {
            cond: results_conditions[cond].get("Stage2_StaleExclusionCount")
            for cond in CONDITION_ORDER
        },
        "SupersessionLinkAccuracy_by_condition": {
            cond: results_conditions[cond].get("SupersessionLinkAccuracy")
            for cond in CONDITION_ORDER
        },
        "P8-local_temp_override_text_only": {
            "FAR": (p8.get("stratum_FAR") or {}).get("temp_override_text_only"),
            "ArchiveCoverage": (p8.get("stratum_ArchiveCoverage") or {}).get("temp_override_text_only"),
            "QA": ((p8.get("QA") or {}).get("stratum_QA") or {}).get("temp_override_text_only"),
        },
        "P8-local_temp_override_structured": {
            "FAR": (p8.get("stratum_FAR") or {}).get("temp_override_structured"),
            "ArchiveCoverage": (p8.get("stratum_ArchiveCoverage") or {}).get("temp_override_structured"),
            "QA": ((p8.get("QA") or {}).get("stratum_QA") or {}).get("temp_override_structured"),
            "QA_temp_within": (p8.get("QA") or {}).get("QA_temp_within"),
            "QA_temp_after": (p8.get("QA") or {}).get("QA_temp_after"),
        },
    }

    verify_after = _verify_freeze_artifacts(data_info, freeze, freeze_path)
    if verify_after["freeze_file_sha256"] != verify_before["freeze_file_sha256"]:
        raise RuntimeError("freeze file changed during Test execution")
    if verify_after["calibration_files"] != verify_before["calibration_files"]:
        raise RuntimeError("calibration files changed during Test execution")

    budget_snap = budget.snapshot()
    meter_snap = meter.snapshot()
    result: Dict[str, Any] = {
        "meta": {
            "experiment": EXPERIMENT,
            "prereg_revision": PREREG_REVISION,
            "generated_at_utc": _utc_now_iso(),
            "execution_status": "preregistered_rev1_1_blind_test_completed",
            "wall_s": round(time.time() - started_wall, 3),
            "test_split_shape": split_shape,
            "dataset": data_info,
            "freeze_verification_before": verify_before,
            "freeze_verification_after": verify_after,
            "frozen_artifacts_unchanged": True,
            "condition_order": list(CONDITION_ORDER),
            "local_probe": local_probe,
            "preflight": preflight_record,
            "deviation": {
                "occurred": False,
                "events": [],
                "note": "事前登録プロトコルどおり 1 回限りの固定順 Test を完走。操作上の逸脱なし。",
            },
            "models": freeze.get("models"),
            "prompt_versions": freeze.get("prompt_versions"),
            "prompt_hashes": freeze.get("prompts"),
            "prices_usd_per_token": PRICES,
            "price_check_date": PRICE_CHECK_DATE,
            "rate_control": freeze.get("rate_control"),
            "environment": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "source_manifest_sha256": _source_manifest_hash_v3(),
                "git": _git_info(),
                "s1_backend": "local_http",
                "s1_model": client.model,
                "generation_backend": getattr(runner.transport, "backend_name", "custom"),
                "embedding_backend": "vertex_global_embedContent",
                "embedding_model": EMBED_MODEL,
            },
            "budget": {
                "limit_usd": BUDGET_LIMIT_USD,
                "spent_estimated_usd_prepare": float(
                    (freeze.get("budget") or {}).get("spent_estimated_usd_prepare", 0.0)
                ),
                "spent_estimated_usd_total": round(float(budget_snap.get("spent_usd", 0.0)), 8),
                "reserved_usd": round(float(budget_snap.get("reserved_usd", 0.0)), 8),
                "remaining_usd": round(float(budget_snap.get("remaining_usd", 0.0)), 8),
                "monitor": budget_snap,
                "test_meter": {
                    "total": _usage_from_phase(meter_snap.get("total")),
                    "phases": {
                        k: _usage_from_phase(v)
                        for k, v in (meter_snap.get("phases") or {}).items()
                    },
                },
                "note": "list-price 概算・実請求額ではない。$2.50 ハードストップ。",
            },
            "cloud_runner_stats": runner.stats_snapshot(),
            "s2_escalation_cache": {
                "keep_only": keep_escalator.cache_snapshot(),
                "full_e2e_split": full_escalator.cache_snapshot(),
            },
            "cal_subsampling_curve": freeze.get("cal_subsampling_curve"),
            "confirmatory_family": "Holm T1-T4 (FWER 0.05) + H4 compound outside family",
        },
        "conditions": results_conditions,
        "statistical_tests": stats_result["tests"],
        "holm_family": stats_result["holm_family"],
        "hypotheses": stats_result["hypotheses"],
        "pareto": pareto,
        "safety_gates": safety_gates,
        "layer_diagnostics": layer_diagnostics,
    }
    tmp = Path(results_out).with_suffix(Path(results_out).suffix + ".tmp")
    _atomic_write_json(tmp, result)
    tmp.replace(Path(results_out))
    logger.info("Results written (one-shot): %s", _relative(Path(results_out)))
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _summary_for_stdout(result: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    return {
        "status": "ok",
        "phase": "test",
        "out": _relative(out_path),
        "budget": result["meta"]["budget"]["monitor"],
        "hypotheses": {
            k: {
                "supported": v.get("supported"),
                "verdict": v.get("verdict"),
            }
            for k, v in (result.get("hypotheses") or {}).items()
        },
        "conditions": {
            k: {
                "FAR": v["FAR"]["point"],
                "ArchiveCoverage": v["ArchiveCoverage"]["point"],
                "ArchiveCoverage_para": v["ArchiveCoverage_para"]["point"],
                "HoldReviewRate": v["HoldReviewRate"]["point"],
                "QA_all": ((v.get("QA") or {}).get("QA_all") or {}).get("point"),
                "QA_condtemp": ((v.get("QA") or {}).get("QA_condtemp") or {}).get("point"),
                "curation_estimated_cost_usd": v.get("curation_estimated_cost_usd"),
                "qa_eval_estimated_cost_usd": v.get("qa_eval_estimated_cost_usd"),
                "total_estimated_cost_usd": v.get("total_estimated_cost_usd"),
            }
            for k, v in result["conditions"].items()
        },
        "holm_family": result["holm_family"],
        "safety_all_pass": result["safety_gates"]["all_safety_gates_pass"],
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paper 8 v3 blind evaluation harness")
    parser.add_argument(
        "--phase",
        choices=["self-check", "preflight", "prepare", "test", "full"],
        default="full",
        help=(
            "self-check = dataset verify only (no API); preflight = local+cloud connectivity; "
            "prepare = Dev/Cal only + freeze; test = one-shot Test; full = prepare then test"
        ),
    )
    parser.add_argument("--out", type=Path, default=RESULTS_OUT)
    parser.add_argument("--freeze-out", type=Path, default=FREEZE_OUT)
    parser.add_argument("--freeze-in", type=Path, default=FREEZE_OUT)
    parser.add_argument("--preflight-out", type=Path, default=PREFLIGHT_OUT)
    parser.add_argument("--cal-v010-out", type=Path, default=CAL_S1_V010_OUT)
    parser.add_argument("--cal-v090-out", type=Path, default=CAL_S1_V090_OUT)
    parser.add_argument("--cal-e2e-out", type=Path, default=CAL_E2E_OUT)
    parser.add_argument("--cal-split-out", type=Path, default=CAL_SPLIT_OUT)
    parser.add_argument("--skip-cal-curve", action="store_true")
    parser.add_argument("--n-boot", type=int, default=10000)
    args = parser.parse_args(argv)

    if args.phase == "self-check":
        try:
            _data, info = load_dataset_v3()
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"status": "error", "error": _sanitize_error(str(exc))}, ensure_ascii=False))
            return 2
        print(
            json.dumps(
                {
                    "status": "ok",
                    "phase": "self-check",
                    "dataset": info,
                    "approved_preview_sha256": APPROVED_PREVIEW_SHA256,
                    "approved_dataset_manifest_sha256": APPROVED_DATASET_MANIFEST_SHA256,
                    "max_archive_risk": MAX_ARCHIVE_RISK,
                    "budget_limit_usd": BUDGET_LIMIT_USD,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    # one-shot Test guard（何よりも先に既存結果ファイルを検査）
    if args.phase in ("test", "full", "prepare") and args.out.exists():
        print(
            json.dumps(
                {
                    "status": "refused",
                    "reason": "results file already exists; one-shot Test guard refuses overwrite",
                    "out": _relative(args.out),
                },
                ensure_ascii=False,
            )
        )
        return 4
    if args.phase in ("prepare", "full") and args.freeze_out.exists():
        print(
            json.dumps(
                {
                    "status": "refused",
                    "reason": "freeze file already exists; refusing to regenerate freeze without explicit removal",
                    "freeze_out": _relative(args.freeze_out),
                },
                ensure_ascii=False,
            )
        )
        return 4
    if args.phase == "test" and not args.freeze_in.is_file():
        print(
            json.dumps(
                {
                    "status": "preflight_error",
                    "phase": "test",
                    "error": f"freeze file not found: {_relative(args.freeze_in)}",
                },
                ensure_ascii=False,
            )
        )
        return 2

    # ローカル S1 疎通確認（Fail-Fast）。不達ならクラウド課金も Test も一切行わない。
    try:
        local_probe = check_local_s1(run_probe=True)
    except Exception as exc:  # noqa: BLE001
        local_probe = {
            "reachable": False,
            "health_check": False,
            "model": local_model_name(),
            "error": _sanitize_error(f"{type(exc).__name__}: {exc}"),
        }
    if args.phase == "preflight":
        pre: Dict[str, Any]
        if not bool(local_probe.get("reachable")) or not bool(local_probe.get("probe_ok", True)):
            pre = run_preflight(
                phase="preflight",
                local_probe=local_probe,
                runner=None,
                budget=None,
                meter=None,
                record_path=args.preflight_out,
            )
        else:
            meter = v1.UsageMeter()
            budget = rc.BudgetMonitor(limit_usd=BUDGET_LIMIT_USD)
            try:
                runner = CloudRunner(budget=budget, meter=meter)
                pre = run_preflight(
                    phase="preflight",
                    local_probe=local_probe,
                    runner=runner,
                    budget=budget,
                    meter=meter,
                    record_path=args.preflight_out,
                )
            except Exception as exc:  # noqa: BLE001
                pre = {
                    "experiment": EXPERIMENT,
                    "prereg_revision": PREREG_REVISION,
                    "phase": "preflight",
                    "status": "fail_fast_cloud_preflight_failed",
                    "checks": {"local_s1": local_probe},
                    "cloud_checks": {
                        "status": "failed_to_initialize",
                        "error": _sanitize_error(f"{type(exc).__name__}: {exc}"),
                    },
                    "budget": budget.snapshot(),
                }
                write_preflight_record(pre, args.preflight_out)
        print(json.dumps(pre, ensure_ascii=False, indent=2))
        return 0 if pre.get("status") == "ok" else 2
    if not bool(local_probe.get("reachable")) or not bool(local_probe.get("probe_ok", True)):
        pre = run_preflight(
            phase=args.phase,
            local_probe=local_probe,
            runner=None,
            budget=None,
            meter=None,
            record_path=args.preflight_out,
        )
        print(json.dumps(pre, ensure_ascii=False, indent=2))
        return 2

    # 以降はローカル S1 到達済み。データ読み込み→クラウド疎通→本体。
    try:
        data, data_info = load_dataset_v3()
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "preflight_error", "phase": args.phase, "error": _sanitize_error(str(exc))}, ensure_ascii=False))
        return 2

    meter = v1.UsageMeter()
    budget = rc.BudgetMonitor(limit_usd=BUDGET_LIMIT_USD)
    freeze_payload: Optional[Dict[str, Any]] = None
    if args.phase == "test":
        freeze_payload = json.loads(args.freeze_in.read_text(encoding="utf-8"))
        prepare_spent = float((freeze_payload.get("budget") or {}).get("spent_estimated_usd_prepare", 0.0))
        if prepare_spent > 0:
            rid = budget.reserve(prepare_spent, "carryover_prepare_spent")
            budget.settle(rid, prepare_spent, "carryover_prepare_spent")

    try:
        runner = CloudRunner(budget=budget, meter=meter)
        cache = v1.JsonCache(CACHE_DIR)
        client = make_local_client(meter, cache)
        pre = run_preflight(
            phase=args.phase,
            local_probe=local_probe,
            runner=runner,
            budget=budget,
            meter=meter,
            record_path=args.preflight_out,
        )
        if pre.get("status") != "ok":
            print(json.dumps(pre, ensure_ascii=False, indent=2))
            return 2
        if args.phase == "prepare":
            freeze = run_prepare_phase(
                data, data_info,
                client=client, runner=runner, budget=budget, meter=meter,
                local_probe=local_probe, preflight_record=pre,
                freeze_out=args.freeze_out,
                cal_v010_out=args.cal_v010_out,
                cal_v090_out=args.cal_v090_out,
                cal_e2e_out=args.cal_e2e_out,
                cal_split_out=args.cal_split_out,
                compute_curve=(not args.skip_cal_curve),
            )
            summary = {
                "status": "ok",
                "phase": "prepare",
                "freeze_out": _relative(args.freeze_out),
                "freeze_file_sha256": _sha256_file(args.freeze_out),
                "selected_config": freeze["selected_config"],
                "selected_b3_threshold": freeze["selected_b3_threshold"],
                "selected_b4_tau": freeze["selected_b4_tau"],
                "calibration": {
                    k: {
                        kk: vv
                        for kk, vv in v.items()
                        if kk in (
                            "calibration_path", "calibration_file_sha256", "calibrated",
                            "admissible", "reason", "n_cal", "threshold_lambda",
                            "effective_threshold_lambda", "branch2_disabled",
                            "n_cal_s1", "n_cal_s2_held", "scoring_spec_hash",
                        )
                    }
                    for k, v in freeze["calibration"].items()
                },
                "budget": budget.snapshot(),
                "cloud_runner_stats": runner.stats_snapshot(),
                "preflight_status": pre.get("status"),
            }
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
        if args.phase == "test":
            if freeze_payload is None:
                freeze_payload = json.loads(args.freeze_in.read_text(encoding="utf-8"))
            result = run_test_phase(
                data, data_info, freeze_payload,
                client=client, runner=runner, budget=budget, meter=meter,
                local_probe=local_probe, preflight_record=pre,
                freeze_path=args.freeze_in,
                results_out=args.out,
                n_boot=args.n_boot,
            )
            print(json.dumps(_summary_for_stdout(result, args.out), ensure_ascii=False, indent=2))
            return 0
        raise RuntimeError(f"unsupported phase: {args.phase}")
    except rc.BudgetExceededError as exc:
        print(
            json.dumps(
                {
                    "status": "budget_hard_stop",
                    "phase": args.phase,
                    "error": _sanitize_error(str(exc)),
                    "budget": budget.snapshot(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 3
    except Exception as exc:  # noqa: BLE001
        logger.exception("paper8_eval_v3 failed")
        print(
            json.dumps(
                {
                    "status": "error",
                    "phase": args.phase,
                    "error": _sanitize_error(f"{type(exc).__name__}: {exc}"),
                    "budget": budget.snapshot(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
