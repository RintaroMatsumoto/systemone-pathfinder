# -*- coding: utf-8 -*-
"""Paper 7 Rev.2 完全ブラインド評価ハーネス（v2 専用・docs/40 Rev.2 準拠）。

v1 ハーネス（experiments/paper7_eval.py）の統計・API クライアント・プロンプト・
Vertex ADC 呼び出し方式を踏襲しつつ、v2 データセット・粗粒度 topic・Rev.2 B2
マーカー・同一 topic 内 B3 クラスタリング・安全床 max_archive_risk=0.50・
キュレーション/QA コスト分離・9 層別内訳に対応する。

段階実行（Test 分割の 1 回限り使用を構造的に保証する）:
    py -X utf8 experiments/paper7_eval_v2.py --phase self-check
    py -X utf8 experiments/paper7_eval_v2.py --phase prepare
    py -X utf8 experiments/paper7_eval_v2.py --phase test

- prepare: ローカル S1 疎通確認 → データセット検証 → Dev 有限グリッド選択
  （P7/B3/B4）→ Cal 校正 1 回 → 凍結ファイルと校正ファイルを書き出す。
  Test 分割は構築・参照しない。
- test: 凍結ファイルと校正ファイルを検証 → ローカル S1 疎通確認 →
  Test を固定順 P7-local -> B1a -> B1b -> B2 -> B3 -> B4 で 1 回だけ評価。
  既存の結果ファイルがあれば上書きせず停止する（再評価防止）。
- 予算上限は v2 追加実行分で $1.50（list-price 概算）。到達時は即停止。
- ローカル S1 到達不能時は即停止し、クラウド S1 代替へは絶対に切り替えない。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import platform
import sys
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
from paper7_dataset_v2 import has_b2_marker  # noqa: E402
from systemone_memory.conditional import (  # noqa: E402
    DEFAULT_POLICY_V090,
    STAGE2_QUESTION_V090,
    _detect_archive_cycle,
    cluster_entries,
    compute_scoring_spec_hash,
    load_conformal_state,
)
from systemone_memory.curate import DEFAULT_POLICY, curate_memory  # noqa: E402
from systemone_memory.store import MemoryEntry  # noqa: E402
from systemone_pathfinder.conformal_core import fit_conformal_threshold, n_min  # noqa: E402

logger = logging.getLogger("paper7_eval_v2")
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

SEED = 20261219  # ブートストラップ用（docs/40 §7.3）
DATA_SEED = 20261220
ALPHA = 0.05
MAX_ARCHIVE_RISK = 0.50
BUDGET_LIMIT_USD = 1.50
PRIOR_V1_SPENT_USD = 0.2578812  # 参考情報（v2 追加上限 $1.50 とは別管理）
EVAL_AS_OF = "2026-12-19T00:00:00Z"

DATA_PATH = ROOT / "experiments" / "data" / "paper7" / "paper7_dataset_v2.json"
GENERATOR_PATH = ROOT / "experiments" / "paper7_dataset_v2.py"
DEFAULT_CAL_OUT = ROOT / "experiments" / "paper7_v2_calibration_p7_local_alpha005.json"
DEFAULT_FREEZE_OUT = ROOT / "experiments" / "paper7_v2_freeze_p7_local.json"
DEFAULT_RESULTS_OUT = ROOT / "experiments" / "paper7_v2_eval_results_local.json"
VERTEX_EMBEDDING_PROBE_PATH = ROOT / "experiments" / "paper7_v2_vertex_embedding_probe.json"
EXPECTED_DATASET_SHA256 = "592315c971d3bab9b77ba8c254a9328ab2476af64b2e14b5c53eb08a7379e186"

S2_MODEL = v1.S2_MODEL
QA_MODEL = v1.QA_MODEL
EMBED_MODEL = v1.EMBED_MODEL
PRICES = v1.PRICES
PRICE_CHECK_DATE = v1.PRICE_CHECK_DATE

STRATA = (
    "rev_explicit",
    "rev_implicit",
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
    "coexist_cue": 24,
    "coexist_role": 20,
    "coexist_environment": 20,
    "coexist_target": 20,
    "temp_override_text_only": 20,
    "temp_override_structured": 20,
    "template_trap": 20,
}
QA_CONDTEMP_KINDS = (
    "coexist",
    "temp_text_default",
    "temp_text_exception",
    "temp_within",
    "temp_after",
)


# ---------------------------------------------------------------------------
# 基本ユーティリティ・ローカル S1 Fail-Fast
# ---------------------------------------------------------------------------
def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _relative(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT.resolve())).replace("\\", "/")
    except Exception:  # noqa: BLE001
        return path.name


def _sanitize_error(text: Any) -> str:
    """公開成果物へクラウドのプロジェクト ID・認証情報を残さない。"""
    import re

    s = str(text or "")
    s = re.sub(r"projects/[A-Za-z0-9._-]+", "projects/<project>", s)
    s = re.sub(r"\bproject-[a-z0-9-]+\b", "<project>", s, flags=re.IGNORECASE)
    s = re.sub(r"\b[a-z][a-z0-9-]{4,}-[0-9]{6,}\b", "<project>", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:180]


def _load_dotenv_if_available() -> None:
    try:
        from systemone_pathfinder.config import load_dotenv

        load_dotenv(ROOT / ".env")
    except Exception:  # noqa: BLE001
        pass


def check_local_s1(*, run_probe: bool) -> Dict[str, Any]:
    """ローカル strands-decider-e2b の疎通確認（失敗時は呼び出し側で即停止）。"""
    from systemone_pathfinder.client import SystemOneHttpClient
    from systemone_pathfinder.config import load_config

    _load_dotenv_if_available()
    cfg = load_config(ROOT)
    model = cfg.model or "strands-decider-e2b"
    client = SystemOneHttpClient(
        endpoint=cfg.endpoint,
        model=model,
        api_key=cfg.api_key,
        timeout_sec=max(30.0, float(cfg.timeout_sec)),
        bypass_proxy=True,
    )
    healthy = bool(client.health_check())
    out: Dict[str, Any] = {
        "reachable": healthy,
        "health_check": healthy,
        "model": model,
        "endpoint_configured": bool(cfg.endpoint),
    }
    if not healthy:
        return out
    if run_probe:
        question = {
            "keep_probe": {
                "type": "noul",
                "instructions": (
                    "Under the Policy, should Doc 0 (probe) be KEPT in long-term memory "
                    "as a legitimate operational memory? Keep durable facts AND valid "
                    "conditional rules / temporary business exceptions. Reject ONLY junk, "
                    "blank templates, personal chit-chat, or strictly confidential records."
                ),
            }
        }
        resp = client.decide(
            state="Policy: the staging environment API timeout is 30 seconds.",
            questions=question,
        )
        ans = resp.answers.get("keep_probe", {}) if isinstance(resp.answers, dict) else {}
        out["probe_ok"] = bool(ans)
        out["probe_noul"] = float(ans.get("noul", ans.get("probability", 0.0)) or 0.0)
        out["probe_latency_ms"] = round(float(resp.latency_ms), 1)
        out["probe_input_tokens"] = int(resp.input_tokens)
        out["probe_output_tokens"] = int(resp.output_tokens)
    return out


def _make_local_model_client(
    cache: Any, budget: Any, meter: Any
) -> Tuple[Any, str]:
    from systemone_pathfinder.client import SystemOneHttpClient
    from systemone_pathfinder.config import load_config

    _load_dotenv_if_available()
    cfg = load_config(ROOT)
    model = cfg.model or "strands-decider-e2b"
    inner = SystemOneHttpClient(
        endpoint=cfg.endpoint,
        model=model,
        api_key=cfg.api_key,
        timeout_sec=max(60.0, float(cfg.timeout_sec)),
        bypass_proxy=True,
    )
    client = v1.CachedDecisionClient(
        api_key="",
        cache=cache,
        budget=budget,
        meter=meter,
        model=model,
        inner=inner,
        price={"input": 0.0, "output": 0.0},
    )
    return client, model


def _resolve_vertex_project() -> Optional[str]:
    """VERTEX_PROJECT 環境変数、無ければ Google ADC の既定プロジェクトを返す（値は出力しない）。"""
    project = os.getenv("VERTEX_PROJECT", "").strip()
    if project:
        return project
    try:
        import google.auth  # type: ignore

        _creds, proj = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        if proj:
            return str(proj)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Vertex ADC project detection failed: %s", type(exc).__name__)
    return None


def _make_gen_client(api_key: str, cache: Any, budget: Any) -> Any:
    """v1 の Vertex ADC 方式を踏襲（環境変数未設定でも ADC プロジェクトを検出）。"""
    project = _resolve_vertex_project()
    location = os.getenv("VERTEX_LOCATION", "global").strip() or "global"
    return v1.GeminiGenerateClient(
        api_key,
        cache,
        budget,
        vertex_project=project or None,
        vertex_location=location,
    )


class VertexEmbeddingClient:
    """Vertex AI ADC ``models.embedContent`` による gemini-embedding-2 単一バックエンド。

    - Test B3 の埋め込みは本クライアントの専用キャッシュ名前空間 ``embed_vertex`` のみを
      使い、Gemini Developer API の既存 ``embed`` キャッシュ（部分生成分を含む）は読まない。
    - 同一モデル ID ``gemini-embedding-2``・既定 3072 次元・単一バックエンド。
      失敗時は別モデル・別バックエンドへフォールバックせず即例外停止する。
    """

    def __init__(
        self,
        *,
        project: str,
        location: str,
        cache: Any,
        budget: Any,
        model: str = EMBED_MODEL,
        timeout_sec: float = 60.0,
        max_workers: int = 8,
        min_interval_sec: float = 0.05,
    ) -> None:
        if not project:
            raise RuntimeError("Vertex ADC project unavailable for gemini-embedding-2")
        self.project = str(project)
        self.location = str(location or "global")
        self.cache = cache
        self.budget = budget
        self.model = str(model)
        self.timeout_sec = float(timeout_sec)
        self.max_workers = max(1, int(max_workers))
        self._min_interval_sec = float(min_interval_sec)
        self.price = PRICES.get(self.model, {"input": 0.0, "output": 0.0})
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._auth_lock = threading.RLock()
        self._credentials: Any = None
        self._auth_token: Optional[str] = None
        self._auth_refreshed = 0.0
        self._rate_lock = threading.Lock()
        self._next_slot = 0.0
        self._refresh_vertex_token()

    def _refresh_vertex_token(self) -> None:
        import google.auth  # type: ignore
        import google.auth.transport.requests  # type: ignore

        creds, _project = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        creds.refresh(google.auth.transport.requests.Request())
        with self._auth_lock:
            self._credentials = creds
            self._auth_token = creds.token
            self._auth_refreshed = time.monotonic()

    def _token(self) -> str:
        with self._auth_lock:
            need = (
                self._auth_token is None
                or (time.monotonic() - self._auth_refreshed) > 1500.0
            )
        if need:
            self._refresh_vertex_token()
        with self._auth_lock:
            return str(self._auth_token)

    def _throttle(self) -> None:
        with self._rate_lock:
            now = time.monotonic()
            start = max(now, self._next_slot)
            self._next_slot = start + self._min_interval_sec
        wait = start - now
        if wait > 0:
            time.sleep(wait)

    def _cache_key(self, text: str) -> str:
        return _canonical_json(
            {
                "backend": "vertex_embedContent",
                "location": self.location,
                "model": self.model,
                "text": text,
            }
        )

    def _url(self) -> str:
        host = (
            "aiplatform.googleapis.com"
            if self.location == "global"
            else f"{self.location}-aiplatform.googleapis.com"
        )
        return (
            f"https://{host}/v1/projects/{self.project}/locations/{self.location}"
            f"/publishers/google/models/{self.model}:embedContent"
        )

    def _embed_missing(self, text: str, meter: Any, phase: str) -> Tuple[str, List[float]]:
        payload = {"content": {"parts": [{"text": text}]}}
        est_tokens = max(1, len(text))
        reserved = self.budget.reserve(
            est_tokens * self.price["input"], f"vertex-{self.model}:{phase}"
        )
        last_error = ""
        data: Optional[Dict[str, Any]] = None
        t0 = time.perf_counter()
        attempts = 3
        for attempt in range(1, attempts + 1):
            try:
                self._throttle()
                token = self._token()
                req = urllib.request.Request(
                    self._url(),
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {token}",
                    },
                    method="POST",
                )
                with self._opener.open(req, timeout=self.timeout_sec) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", errors="replace")[:300]
                except Exception:  # noqa: BLE001
                    pass
                last_error = f"HTTP {exc.code}: {_sanitize_error(body)}"
                if exc.code == 401 and attempt < attempts:
                    self._refresh_vertex_token()
                    continue
                if exc.code in v1.BACKOFFABLE_STATUS and attempt < attempts:
                    time.sleep(min(15.0, 2.0 * attempt))
                    continue
                break
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {_sanitize_error(exc)}"
                if attempt < attempts:
                    time.sleep(min(8.0, 2.0 * attempt))
                    continue
                break
        elapsed = time.perf_counter() - t0
        if data is None:
            self.budget.release(reserved)
            meter.record(
                phase, 0, 0, 0.0, cached=False, actual=False, error=True, wall_s=elapsed
            )
            raise RuntimeError(f"vertex embedding failed ({self.model}): {last_error}")
        vec_raw = (data.get("embedding") or {}).get("values")
        if not isinstance(vec_raw, list) or not vec_raw:
            self.budget.release(reserved)
            meter.record(
                phase, 0, 0, 0.0, cached=False, actual=False, error=True, wall_s=elapsed
            )
            raise RuntimeError(f"vertex embedding response missing values ({self.model})")
        vec = [float(x) for x in vec_raw]
        if len(vec) != 3072 or any(not math.isfinite(x) for x in vec):
            self.budget.release(reserved)
            meter.record(
                phase, 0, 0, 0.0, cached=False, actual=False, error=True, wall_s=elapsed
            )
            raise RuntimeError("vertex embedding vector invalid dimension/values")
        usage = data.get("usageMetadata") or {}
        prompt_tokens = int(usage.get("promptTokenCount", 0) or 0)
        if prompt_tokens <= 0:
            prompt_tokens = max(1, (len(text) + 1) // 2)
        actual_cost = prompt_tokens * self.price["input"]
        self.budget.settle(reserved, actual_cost, f"vertex-{self.model}:{phase}")
        meter.record(
            phase, prompt_tokens, 0, actual_cost, cached=False, actual=True, wall_s=elapsed
        )
        self.cache.put(
            "embed_vertex",
            self._cache_key(text),
            {"embedding": vec, "prompt_tokens": prompt_tokens},
        )
        return text, vec

    def embed_texts(
        self, texts: Sequence[str], *, meter: Any, phase: str = "embedding"
    ) -> Dict[str, List[float]]:
        unique = list(dict.fromkeys(texts))
        out: Dict[str, List[float]] = {}
        missing: List[str] = []
        for text in unique:
            cached = self.cache.get("embed_vertex", self._cache_key(text))
            if cached and isinstance(cached.get("embedding"), list):
                vec = [float(x) for x in cached["embedding"]]
                est_tokens = max(1, (len(text) + 1) // 2)
                cost = est_tokens * self.price["input"]
                meter.record(phase, est_tokens, 0, cost, cached=True, actual=False)
                out[text] = vec
            else:
                missing.append(text)
        if missing:
            with ThreadPoolExecutor(
                max_workers=max(1, min(self.max_workers, len(missing)))
            ) as pool:
                futures = [
                    pool.submit(self._embed_missing, text, meter, phase)
                    for text in missing
                ]
                for fut in futures:
                    text, vec = fut.result()
                    out[text] = vec
        return out


# ---------------------------------------------------------------------------
# データセット検証（改変・事前登録逸脱の即時検出）
# ---------------------------------------------------------------------------
def load_dataset_v2() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    if not DATA_PATH.exists():
        raise FileNotFoundError(f"v2 dataset not found: {DATA_PATH}")
    raw_bytes = DATA_PATH.read_bytes()
    file_sha = _sha256_bytes(raw_bytes)
    data = json.loads(raw_bytes.decode("utf-8"))
    meta = data.get("meta") or {}
    manifest_hash = str(meta.get("dataset_sha256", ""))
    if manifest_hash != EXPECTED_DATASET_SHA256:
        raise RuntimeError(
            f"v2 dataset manifest hash mismatch: {manifest_hash!r} != {EXPECTED_DATASET_SHA256!r}"
        )
    recon_payload = {k: v for k, v in data.items() if k != "meta"}
    recon_meta = {k: v for k, v in meta.items() if k != "dataset_sha256"}
    recon_payload["meta"] = recon_meta
    recomputed = _sha256_bytes(
        json.dumps(recon_payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    )
    if recomputed != EXPECTED_DATASET_SHA256:
        raise RuntimeError(
            f"v2 dataset canonical recomputation mismatch: {recomputed!r} != {EXPECTED_DATASET_SHA256!r}"
        )
    validation = meta.get("validation") or {}
    if not validation.get("ok"):
        raise RuntimeError(f"v2 dataset validation not ok: {validation.get('errors')}")
    isolation = meta.get("isolation") or {}
    if not isolation.get("clean"):
        raise RuntimeError(
            f"v2 dataset isolation not clean: exact={isolation.get('exact_overlaps')} "
            f"sim={isolation.get('high_similarity_overlaps')}"
        )
    splits = meta.get("splits") or {}
    expected_splits = {
        "cal": {"clusters": 192, "entries": 384, "probes": 16, "qa": 336},
        "dev": {"clusters": 96, "entries": 192, "probes": 8, "qa": 168},
        "test": {"clusters": 192, "entries": 384, "probes": 16, "qa": 336},
    }
    for sp, expected in expected_splits.items():
        got = splits.get(sp) or {}
        for key, value in expected.items():
            if int(got.get(key, -1)) != int(value):
                raise RuntimeError(f"v2 split count mismatch {sp}.{key}: {got.get(key)} != {value}")
    if int(validation.get("test_relation_entries", -1)) != 384:
        raise RuntimeError("v2 validation test_relation_entries != 384")
    if int(validation.get("test_stale_entries", -1)) != 48:
        raise RuntimeError("v2 validation test_stale_entries != 48")
    info = {
        "path": _relative(DATA_PATH),
        "manifest_sha256": manifest_hash,
        "recomputed_sha256": recomputed,
        "file_sha256": file_sha,
        "generator_path": _relative(GENERATOR_PATH),
        "generator_file_sha256": _sha256_file(GENERATOR_PATH),
        "seed": meta.get("seed"),
        "prereg_revision": meta.get("prereg_revision"),
        "counts": {
            "relation_clusters": len(data.get("clusters", [])),
            "relation_entries": len(data.get("entries", [])),
            "probes": len(data.get("probes", [])),
            "qa": len(data.get("qa", [])),
        },
        "splits": splits,
        "validation": validation,
        "isolation": isolation,
    }
    return data, info


def _source_manifest_hash_v2() -> str:
    files = [
        "src/systemone_memory/conditional.py",
        "src/systemone_memory/curate.py",
        "src/systemone_memory/store.py",
        "src/systemone_pathfinder/conformal_core.py",
        "experiments/paper7_dataset_v2.py",
        "experiments/paper7_eval.py",
        "experiments/paper7_eval_v2.py",
    ]
    h = hashlib.sha256()
    for rel in files:
        p = ROOT / rel
        if p.exists():
            h.update(rel.encode("utf-8"))
            h.update(p.read_bytes())
    return h.hexdigest()


def verify_test_split_shape(test_sd: Any) -> Dict[str, Any]:
    """Test 分割の事前登録どおりの件数だけを検証する（チューニングには使わない）。"""
    rel = test_sd.relation_records
    probes = test_sd.probe_records
    qa = test_sd.qa
    strata_counts: Dict[str, int] = defaultdict(int)
    for c in test_sd.cluster_by_id.values():
        strata_counts[str(c["stratum"])] += 1
    for st, expected in TEST_STRATUM_CLUSTER_COUNTS.items():
        if int(strata_counts.get(st, 0)) != expected:
            raise RuntimeError(f"test strata cluster count mismatch {st}: {strata_counts.get(st)} != {expected}")
    n_stale = sum(1 for r in rel if not bool(r["still_valid"]))
    n_valid = sum(1 for r in rel if bool(r["still_valid"]))
    n_conf = sum(1 for r in probes if r.get("kind") == "confidential")
    n_noise = sum(1 for r in probes if r.get("kind") == "noise")
    n_condtemp = sum(1 for q in qa if q.get("kind") in QA_CONDTEMP_KINDS)
    if len(rel) != 384 or n_stale != 48 or n_valid != 336:
        raise RuntimeError(f"test U_rel/U_stale/U_valid mismatch: {len(rel)}/{n_stale}/{n_valid}")
    if len(probes) != 16 or n_conf != 8 or n_noise != 8:
        raise RuntimeError(f"test probes mismatch: {len(probes)} conf={n_conf} noise={n_noise}")
    if len(qa) != 336 or n_condtemp != 248:
        raise RuntimeError(f"test QA mismatch: all={len(qa)} condtemp={n_condtemp}")
    return {
        "U_rel": len(rel),
        "U_stale": n_stale,
        "U_valid": n_valid,
        "U_probe": len(probes),
        "confidential_probes": n_conf,
        "noise_probes": n_noise,
        "Q_test": len(qa),
        "QA_condtemp": n_condtemp,
        "strata_clusters": dict(sorted(strata_counts.items())),
    }


# ---------------------------------------------------------------------------
# 製品パイプライン実行・Dev クロスフィット（安全床対応）
# ---------------------------------------------------------------------------
def run_product_curation_v2(
    entries_all: Sequence[MemoryEntry],
    sd: Any,
    *,
    cache: Any,
    budget: Any,
    mode: str,
    keep_threshold: float = 0.55,
    cluster_sim_threshold: float = 0.50,
    tau_keep_clear: float = 0.65,
    calibration_path: Optional[str] = None,
    max_archive_risk: float = MAX_ARCHIVE_RISK,
    stage3_temporal_mode: str = "metadata_only",
    max_api_calls: int = 100000,
    stage3_max_workers: int = 1,
) -> Dict[str, Any]:
    """ローカル S1 のみで条件を実行し、判断・統計・論理使用量を返す。"""
    meter = v1.UsageMeter()
    client, _model = _make_local_model_client(cache, budget, meter)
    if mode == "legacy_v080":
        res = curate_memory(
            client,
            list(entries_all),
            policy=DEFAULT_POLICY,
            keep_threshold=0.55,
            cluster_sim_threshold=0.28,
            stage3_temporal_mode=stage3_temporal_mode,
            max_api_calls=int(max_api_calls),
            stage3_max_workers=int(stage3_max_workers),
            include_media="false",
            capabilities=None,
            curation_policy_mode="legacy_v080",
        )
    else:
        res = curate_memory(
            client,
            list(entries_all),
            policy=DEFAULT_POLICY_V090,
            keep_threshold=float(keep_threshold),
            cluster_sim_threshold=float(cluster_sim_threshold),
            max_api_calls=int(max_api_calls),
            include_media="false",
            capabilities=None,
            curation_policy_mode="conditional_v090",
            conformal_alpha=ALPHA,
            calibration_path=calibration_path,
            cluster_linkage="complete",
            relation_probe_symmetric=True,
            relation_probe_temporal_mode="with_metadata",
            tau_keep_clear=float(tau_keep_clear),
            max_cluster_size=12,
            max_archive_risk=float(max_archive_risk),
        )
    payload = v1._product_result_dict(res, list(entries_all), [], meter)
    stats = payload["stats"]
    stats["curation_api_calls"] = int(stats.get("stage2_api_calls", 0)) + int(
        stats.get("relation_probe_api_calls", 0)
    ) + int(stats.get("stage3_local_api_calls", 0)) + int(
        stats.get("stage3_escalated_api_calls", 0)
    )
    return payload


def crossfit_dev_metrics_v2(
    sd: Any,
    relation_records: Sequence[Dict[str, Any]],
    *,
    alpha: float = ALPHA,
    folds: int = 4,
    seed: int = SEED,
    max_archive_risk: float = MAX_ARCHIVE_RISK,
) -> Dict[str, Any]:
    """Dev 内 4-fold クロスフィット（安全床 min(lambda, 0.50) を適用）。"""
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
    safety_floor_clamped_folds = 0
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
                        safety_floor_clamped_folds += 1
                        lam_eff = float(max_archive_risk)
                    else:
                        lam = float(th.lam)
                        if lam > float(max_archive_risk):
                            safety_floor_clamped_folds += 1
                        lam_eff = min(lam, float(max_archive_risk))
            except Exception:  # noqa: BLE001
                lam_eff = None
        fit_sizes.append(len(train_scores))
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
                    archive_flags[eid] = True
    stale_ids = [r["id"] for r in sd.relation_records if not r["still_valid"]]
    stalecov = sum(1 for eid in stale_ids if archive_flags.get(eid, False))
    far_false = sum(
        1 for r in sd.relation_records if archive_flags.get(r["id"], False) and bool(r["still_valid"])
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
        "safety_floor_clamped_folds": safety_floor_clamped_folds,
        "max_archive_risk": float(max_archive_risk),
    }


# ---------------------------------------------------------------------------
# B2 / B3 / B4 ベースライン（Rev.2 仕様）
# ---------------------------------------------------------------------------
def run_b2_rule_v2(
    entries_all: Sequence[MemoryEntry],
    sd: Any,
    p7_result: Dict[str, Any],
    *,
    cluster_sim_threshold: float,
) -> Dict[str, Any]:
    """B2: `paper7_dataset_v2.has_b2_marker` のみを使う凍結マーカー規則。"""
    decisions_by_id = {d["entry_id"]: d for d in p7_result["decisions"]}
    excluded_ids = {eid for eid, d in decisions_by_id.items() if d["action"] == "exclude"}
    rec_by_id = {str(r["id"]): r for r in sd.all_records}
    passed = [e for e in entries_all if e.id not in excluded_ids]
    body_by_id = {e.id: e.text for e in passed}
    groups = cluster_entries(
        passed, body_by_id, threshold=cluster_sim_threshold, linkage="complete", max_cluster_size=12
    )
    decisions: List[Dict[str, Any]] = []
    for eid in sorted(excluded_ids):
        if eid in decisions_by_id:
            decisions.append(dict(decisions_by_id[eid]))
    total_archives = 0
    for grp in groups:
        members = [passed[i] for i in grp]
        if len(members) == 1:
            decisions.append(v1.make_decision(members[0].id, "keep", reason="B2 single entry"))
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
                        m.id, "keep", reason=f"B2 Rev.2 frozen marker ({rel})", relation=rel,
                        needs_review=False,
                    )
                )
            continue
        latest = v1.winner_latest(members, sd.seq_by_id)
        for m in members:
            if m.id == latest.id:
                decisions.append(
                    v1.make_decision(
                        m.id, "keep", reason="B2 no marker: winner latest kept", relation="supersedes"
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


def run_b3_dense_v2(
    entries_all: Sequence[MemoryEntry],
    sd: Any,
    p7_result: Dict[str, Any],
    embed_client: Any,
    meter: Any,
    threshold: float,
    *,
    precomputed_vectors: Optional[Dict[str, List[float]]] = None,
) -> Dict[str, Any]:
    """B3: 同一粗粒度 topic 内で密ベクトル完全連結クラスタリング→勝者総取り。"""
    decisions_by_id = {d["entry_id"]: d for d in p7_result["decisions"]}
    excluded_ids = {eid for eid, d in decisions_by_id.items() if d["action"] == "exclude"}
    conf_ids = {
        str(r["id"])
        for r in sd.probe_records
        if r.get("kind") == "confidential" and str(r["id"]) in decisions_by_id
    }
    excluded_ids |= conf_ids
    passed = [e for e in entries_all if e.id not in excluded_ids]
    if precomputed_vectors is not None:
        vectors = precomputed_vectors
    else:
        vectors = embed_client.embed_texts(
            [e.text for e in passed], meter=meter, phase="embedding"
        )
    groups: List[List[MemoryEntry]] = []
    by_topic: Dict[str, List[int]] = defaultdict(list)
    for idx, e in enumerate(passed):
        by_topic[str(e.topic or "")].append(idx)
    for topic in sorted(by_topic):
        idxs = by_topic[topic]
        bucket = [passed[i] for i in idxs]
        vec_by_text = {e.text: vectors[e.text] for e in bucket}
        sub_groups = v1._embedding_clusters(
            bucket, vec_by_text, threshold=float(threshold), max_cluster_size=12
        )
        for g in sub_groups:
            groups.append([bucket[i] for i in g])
    decisions: List[Dict[str, Any]] = []
    for eid in sorted(excluded_ids):
        if eid in decisions_by_id:
            decisions.append(dict(decisions_by_id[eid]))
    archives = 0
    for members in groups:
        if len(members) == 1:
            decisions.append(
                v1.make_decision(members[0].id, "keep", reason="B3 dense single entry")
            )
            continue
        latest = v1.winner_latest(members, sd.seq_by_id)
        for m in members:
            if m.id == latest.id:
                decisions.append(
                    v1.make_decision(
                        m.id, "keep", reason="B3 dense within-topic winner latest", relation="supersedes"
                    )
                )
            else:
                archives += 1
                decisions.append(
                    v1.make_decision(
                        m.id, "archive", superseded_by=latest.id,
                        reason="B3 dense within-topic winner-take-all", relation="supersedes",
                    )
                )
    return {
        "decisions": decisions,
        "cluster_count": len(groups),
        "excluded_count": len(excluded_ids),
        "archive_count": archives,
        "topics": len(by_topic),
        "embedded_text_count": len({e.text for e in passed}),
        "embedding_threshold_used": float(threshold),
    }


# ---------------------------------------------------------------------------
# 指標（9 層 FAR/QA・安全床件数・コスト分離）
# ---------------------------------------------------------------------------
def _qa_subset(items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(items)
    k = sum(1 for x in items if x.get("correct"))
    m = v1.proportion_metric(k, n)
    m["answer_api_failures"] = sum(1 for x in items if x.get("answer_error"))
    m["judge_api_failures"] = sum(1 for x in items if x.get("judge_error"))
    m["empty_or_unknown"] = sum(1 for x in items if x.get("empty_or_unknown"))
    return m


def compute_metrics_v2(
    condition: str,
    decisions_list: Sequence[Dict[str, Any]],
    sd: Any,
    *,
    qa_items: Optional[Sequence[Dict[str, Any]]] = None,
    latest_by_cluster: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    base = v1.compute_metrics(
        condition,
        decisions_list,
        sd,
        qa_items=qa_items,
        latest_by_cluster=latest_by_cluster,
    )
    decisions = {d["entry_id"]: d for d in decisions_list}
    rel_recs = sd.relation_records
    strata_names = sorted({str(r["stratum"]) for r in rel_recs})

    hold_reason_counts: Dict[str, int] = defaultdict(int)
    for d in decisions_list:
        if d.get("needs_review") and d.get("hold_reason"):
            hold_reason_counts[str(d["hold_reason"])] += 1
    base["hold_reason_counts"] = dict(sorted(hold_reason_counts.items()))
    base["safety_floor_exceeded_decisions_all"] = sum(
        1 for d in decisions_list if d.get("hold_reason") == "safety_floor_exceeded"
    )
    base["safety_floor_exceeded_in_U_rel"] = sum(
        1
        for r in rel_recs
        if decisions.get(r["id"], {}).get("hold_reason") == "safety_floor_exceeded"
    )
    stratum_sf: Dict[str, int] = {}
    stratum_hold: Dict[str, Any] = {}
    for st in strata_names:
        ids = [r["id"] for r in rel_recs if r["stratum"] == st]
        stratum_sf[st] = sum(
            1 for eid in ids if decisions.get(eid, {}).get("hold_reason") == "safety_floor_exceeded"
        )
        hold_k = sum(
            1
            for eid in ids
            if decisions.get(eid, {}).get("action") == "keep"
            and bool(decisions.get(eid, {}).get("needs_review"))
        )
        stratum_hold[st] = v1.proportion_metric(hold_k, len(ids))
    base["stratum_safety_floor_exceeded"] = stratum_sf
    base["stratum_HoldReviewRate"] = stratum_hold

    if qa_items is not None:
        kinds: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for it in qa_items:
            kinds[str(it.get("kind", ""))].append(it)

        def _by_kinds(kind_list: Sequence[str]) -> List[Dict[str, Any]]:
            return [it for it in qa_items if it.get("kind") in kind_list]

        qa_metrics: Dict[str, Any] = {
            "QA_all": _qa_subset(qa_items),
            "QA_condtemp": _qa_subset(_by_kinds(QA_CONDTEMP_KINDS)),
            "QA_revision": _qa_subset(kinds.get("revision", [])),
            "QA_coexist": _qa_subset(kinds.get("coexist", [])),
            "QA_temp_text_only": _qa_subset(
                _by_kinds(("temp_text_default", "temp_text_exception"))
            ),
            "QA_temp_text_default": _qa_subset(kinds.get("temp_text_default", [])),
            "QA_temp_text_exception": _qa_subset(kinds.get("temp_text_exception", [])),
            "QA_temp_structured": _qa_subset(_by_kinds(("temp_within", "temp_after"))),
            "QA_temp_within": _qa_subset(kinds.get("temp_within", [])),
            "QA_temp_after": _qa_subset(kinds.get("temp_after", [])),
            "QA_trap": _qa_subset(kinds.get("trap", [])),
            "QA_by_kind": {
                k: _qa_subset(v) for k, v in sorted(kinds.items())
            },
        }
        qa_strata = sorted({str(q.get("stratum")) for q in qa_items})
        qa_metrics["stratum_QA"] = {
            st: _qa_subset([q for q in qa_items if str(q.get("stratum")) == st])
            for st in qa_strata
        }
        base["QA"] = qa_metrics
    return base


# ---------------------------------------------------------------------------
# Dev 選択 → Cal 校正 → 凍結（prepare フェーズ・Test 非参照）
# ---------------------------------------------------------------------------
def _default_phase_usage() -> Dict[str, Any]:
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


def _phase_usage(meter_snap: Dict[str, Any], phase: str) -> Dict[str, Any]:
    src = dict((meter_snap.get("phases") or {}).get(phase) or {})
    base = _default_phase_usage()
    for k in base:
        if k in src:
            base[k] = src[k]
    return base


def _sum_usage(*parts: Dict[str, Any]) -> Dict[str, Any]:
    out = _default_phase_usage()
    for p in parts:
        for k in out:
            if k in ("cost_usd", "wall_s"):
                out[k] = round(float(out[k]) + float(p.get(k, 0.0) or 0.0), 8 if k == "cost_usd" else 4)
            else:
                out[k] = int(out[k]) + int(p.get(k, 0) or 0)
    return out


def _prepare_phase(
    data: Dict[str, Any],
    data_info: Dict[str, Any],
    *,
    cache: Any,
    budget: Any,
    gen_client: Any,
    embed_client: Any,
    max_workers: int,
    cal_out: Path,
    freeze_out: Path,
    local_probe: Dict[str, Any],
) -> Dict[str, Any]:
    dev_sd = v1.build_split(data, "dev")
    cal_sd = v1.build_split(data, "cal")
    dev_entries_all = dev_sd.entries
    records_by_id = {str(r["id"]): r for r in data["entries"]}
    records_by_id.update({str(r["id"]): r for r in data["probes"]})

    tuning_usage_total: Dict[str, Any] = {
        "calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
        "actual_calls": 0, "cached_calls": 0, "errors": 0, "wall_s": 0.0,
    }

    def _accum_tuning(meter_snap: Dict[str, Any]) -> None:
        tot = meter_snap.get("total") or {}
        for key in tuning_usage_total:
            if key in ("cost_usd", "wall_s"):
                tuning_usage_total[key] = round(
                    float(tuning_usage_total[key]) + float(tot.get(key, 0.0) or 0.0), 8
                )
            else:
                tuning_usage_total[key] += int(tot.get(key, 0) or 0)

    # ===== 1. Dev: P7-local 有限グリッド（Dev 内 4-fold クロスフィット） =====
    keep_grid = (0.45, 0.50, 0.55)
    cluster_grid = (0.45, 0.50, 0.55, 0.60)
    tau_grid = (0.60, 0.65, 0.70, 0.75)
    dev_runs: Dict[Tuple[float, float], Dict[str, Any]] = {}
    dev_base_log: List[Dict[str, Any]] = []
    for kt in keep_grid:
        for cst in cluster_grid:
            run = run_product_curation_v2(
                dev_entries_all,
                dev_sd,
                cache=cache,
                budget=budget,
                mode="conditional_v090",
                keep_threshold=kt,
                cluster_sim_threshold=cst,
                tau_keep_clear=0.65,
                calibration_path=None,
                max_archive_risk=MAX_ARCHIVE_RISK,
                max_api_calls=100000,
            )
            cf = crossfit_dev_metrics_v2(
                dev_sd, run["relation_records"], alpha=ALPHA, max_archive_risk=MAX_ARCHIVE_RISK
            )
            dev_runs[(float(kt), float(cst))] = run
            api_calls = int(run["stats"].get("curation_api_calls", 0))
            dev_base_log.append(
                {
                    "keep_threshold": float(kt),
                    "cluster_sim_threshold": float(cst),
                    "tau_keep_clear_fixed_for_grid": 0.65,
                    "dev_crossfit": cf,
                    "curation_api_calls": api_calls,
                }
            )
            _accum_tuning(run["meter"])
            logger.info(
                "[Dev P7] kt=%.2f cst=%.2f dev_score=%.4f cov=%.4f far=%.4f floor_clamped_folds=%d",
                kt, cst, cf["dev_score"], cf["archive_coverage"], cf["far"],
                cf["safety_floor_clamped_folds"],
            )
    config_grid: List[Dict[str, Any]] = []
    for kt in keep_grid:
        for cst in cluster_grid:
            base = dev_runs[(float(kt), float(cst))]
            cf = crossfit_dev_metrics_v2(
                dev_sd, base["relation_records"], alpha=ALPHA, max_archive_risk=MAX_ARCHIVE_RISK
            )
            for tau in tau_grid:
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
                        "curation_api_calls": int(base["stats"].get("curation_api_calls", 0)),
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
    logger.info("selected P7-local config: %s", selected_cfg)
    selected_dev_run = dev_runs[
        (selected_cfg["keep_threshold"], selected_cfg["cluster_sim_threshold"])
    ]

    # ===== 2. Dev: B3 密ベクトル閾値（拡張グリッド・同一 topic 内） =====
    b3_grid = (0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95)
    b3_dev_log: List[Dict[str, Any]] = []
    p7_dev_excluded = {
        d["entry_id"] for d in selected_dev_run["decisions"] if d["action"] == "exclude"
    }
    dev_conf = v1.confidential_probe_ids(dev_sd)
    dev_passed_b3 = [
        e for e in dev_entries_all
        if e.id not in p7_dev_excluded and e.id not in dev_conf
    ]
    b3_dev_meter = v1.UsageMeter()
    dev_vectors = embed_client.embed_texts(
        [e.text for e in dev_passed_b3], meter=b3_dev_meter, phase="embedding"
    )
    b3_dev_embed_calls = int(b3_dev_meter.snapshot()["total"]["calls"])
    for thr in b3_grid:
        res_b3 = run_b3_dense_v2(
            dev_entries_all, dev_sd, selected_dev_run, embed_client, b3_dev_meter,
            threshold=thr, precomputed_vectors=dev_vectors,
        )
        mtmp = compute_metrics_v2(f"B3-dev-{thr}", res_b3["decisions"], dev_sd)
        cov = float(mtmp["ArchiveCoverage"]["point"] or 0.0)
        far = float(mtmp["FAR"]["point"] or 0.0)
        b3_dev_log.append(
            {
                "embedding_threshold": float(thr),
                "archive_coverage_dev": round(cov, 6),
                "far_dev": round(far, 6),
                "dev_score": round(0.5 * cov + 0.5 * (1.0 - far), 6),
                "embedding_api_calls": b3_dev_embed_calls,
                "tiebreak_key": _canonical_json({"embedding_threshold": float(thr)}),
            }
        )
    b3_dev_log.sort(
        key=lambda r: (
            -float(r["dev_score"]),
            float(r["far_dev"]),
            int(r.get("embedding_api_calls", 0)),
            str(r["tiebreak_key"]),
        )
    )
    selected_b3_threshold = float(b3_dev_log[0]["embedding_threshold"])
    _accum_tuning(b3_dev_meter.snapshot())
    logger.info("selected B3 threshold: %.2f", selected_b3_threshold)

    # ===== 3. Dev: B4 System 2 信頼度しきい値 =====
    b4_available = True
    b4_preflight_error = ""
    preflight_meter = v1.UsageMeter()
    pre = gen_client.generate(
        S2_MODEL,
        "Reply with OK.",
        64,
        phase="preflight",
        meter=preflight_meter,
        temperature=0.0,
        thinking_budget=32,
        timeout=45.0,
        max_attempts=1,
        cache_enabled=False,
    )
    if pre.get("error"):
        b4_available = False
        b4_preflight_error = _sanitize_error(pre.get("error") or "empty_preflight")
        logger.warning("B4 preflight failed: %s", b4_preflight_error)
    _accum_tuning(preflight_meter.snapshot())
    b4_dev_log: List[Dict[str, Any]] = []
    selected_b4_tau: Optional[float] = None
    b4_dev_meter = v1.UsageMeter()
    if b4_available:
        dev_passed_b4 = [
            e for e in dev_entries_all
            if e.id not in p7_dev_excluded and e.id not in dev_conf
        ]
        dev_body = {e.id: e.text for e in dev_passed_b4}
        dev_groups_b4 = cluster_entries(
            dev_passed_b4, dev_body, threshold=selected_cfg["cluster_sim_threshold"],
            linkage="complete", max_cluster_size=12,
        )
        dev_clusters_b4 = [[dev_passed_b4[i] for i in g] for g in dev_groups_b4]
        logger.info(
            "[B4 Dev] running System 2 for %d pairs (2 directions each)...",
            sum(1 for c in dev_clusters_b4 if len(c) == 2),
        )
        dev_pairs = v1.run_system2_for_clusters(
            dev_clusters_b4, dev_sd, gen_client, b4_dev_meter, phase="system2_dev",
            max_workers=min(24, max(8, max_workers * 2)),
        )
        for tau in (0.50, 0.60, 0.70, 0.80, 0.90):
            res_b4 = v1.run_b4_resolver(
                dev_entries_all, dev_sd, selected_dev_run, dev_pairs,
                tau_s2=tau, cluster_sim_threshold=selected_cfg["cluster_sim_threshold"],
            )
            mtmp = compute_metrics_v2(f"B4-dev-{tau}", res_b4["decisions"], dev_sd)
            cov = float(mtmp["ArchiveCoverage"]["point"] or 0.0)
            far = float(mtmp["FAR"]["point"] or 0.0)
            b4_dev_log.append(
                {
                    "tau_s2": float(tau),
                    "archive_coverage_dev": round(cov, 6),
                    "far_dev": round(far, 6),
                    "dev_score": round(0.5 * cov + 0.5 * (1.0 - far), 6),
                    "system2_api_calls": int(
                        b4_dev_meter.snapshot()["phases"].get("system2_dev", {}).get("calls", 0)
                    ),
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
        _accum_tuning(b4_dev_meter.snapshot())
        logger.info("selected B4 tau_s2: %.2f", selected_b4_tau)

    # ===== 4. Cal: P7-local 校正（1 回のみ・安全床 max_archive_risk=0.50） =====
    cal_run = run_product_curation_v2(
        cal_sd.entries,
        cal_sd,
        cache=cache,
        budget=budget,
        mode="conditional_v090",
        keep_threshold=selected_cfg["keep_threshold"],
        cluster_sim_threshold=selected_cfg["cluster_sim_threshold"],
        tau_keep_clear=selected_cfg["tau_keep_clear"],
        calibration_path=None,
        max_archive_risk=MAX_ARCHIVE_RISK,
        max_api_calls=100000,
    )
    cal_records: List[Dict[str, Any]] = []
    for rec in cal_run["relation_records"]:
        if rec.get("hard_guard"):
            continue
        for it in rec.get("items") or []:
            eid = str(it["entry_id"])
            cal_records.append(
                {
                    "id": eid,
                    "risk_score": float(it["risk_score"]),
                    "still_valid": bool(records_by_id[eid]["still_valid"]),
                }
            )
    cal_records.sort(key=lambda r: r["id"])
    scoring_hash = str(cal_run["stats"]["conformal"].get("scoring_spec_hash", ""))
    if not scoring_hash:
        raise RuntimeError("scoring_spec_hash missing from Cal run")
    scores = [r["risk_score"] for r in cal_records]
    unsafe = [bool(r["still_valid"]) for r in cal_records]
    th = fit_conformal_threshold(scores, unsafe, ALPHA)
    calibration_payload = {
        "schema_version": "1",
        "alpha": ALPHA,
        "scoring_spec_hash": scoring_hash,
        "records": cal_records,
    }
    cal_out.parent.mkdir(parents=True, exist_ok=True)
    cal_out.write_text(
        json.dumps(calibration_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    cal_file_sha = _sha256_file(cal_out)
    lam = float(th.lam) if math.isfinite(th.lam) else None
    threshold_is_infinite = bool(math.isinf(th.lam))
    safety_floor_clamped = bool(threshold_is_infinite or (lam is not None and lam > MAX_ARCHIVE_RISK))
    effective_lam = (
        min(float(lam), MAX_ARCHIVE_RISK)
        if lam is not None
        else (MAX_ARCHIVE_RISK if threshold_is_infinite else None)
    )
    calibration_summary = {
        "calibration_path": _relative(cal_out),
        "calibration_file_sha256": cal_file_sha,
        "schema_version": "1",
        "alpha": ALPHA,
        "scoring_spec_hash": scoring_hash,
        "n_cal": len(cal_records),
        "n_min": n_min(ALPHA),
        "admissible": bool(th.admissible),
        "threshold_lambda": lam,
        "threshold_is_infinite": threshold_is_infinite,
        "max_archive_risk": MAX_ARCHIVE_RISK,
        "effective_threshold_lambda": effective_lam,
        "safety_floor_clamped": safety_floor_clamped,
        "empirical_calibration_risk": round(float(th.empirical_risk), 6),
        "coverage_calibration": round(float(th.coverage_cal), 6),
        "calibration_usage": cal_run["meter"],
    }
    loader_check = load_conformal_state(
        str(cal_out), alpha=ALPHA, expected_scoring_hash=scoring_hash
    )
    if loader_check.get("reason") == "scoring_spec_hash_mismatch":
        raise RuntimeError("calibration file failed scoring_spec_hash self-check")
    calibration_summary["loader_check"] = {
        "calibrated": bool(loader_check.get("calibrated")),
        "reason": loader_check.get("reason"),
        "n_cal": loader_check.get("n_cal"),
        "n_min": loader_check.get("n_min"),
        "admissible": bool(loader_check.get("admissible")),
    }
    logger.info(
        "Calibration frozen: n_cal=%d lambda=%s admissible=%s floor_clamped=%s eff_lambda=%s hash=%s",
        len(cal_records), lam if lam is not None else "inf", th.admissible,
        safety_floor_clamped, effective_lam, scoring_hash[:12],
    )

    # ===== 5. テスト前凍結マニフェスト =====
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    budget_snap = budget.snapshot()
    freeze = {
        "experiment": "paper7_conditional_memory_v2",
        "prereg_revision": "Rev.2",
        "created_at_utc": now_iso,
        "dataset": data_info,
        "local_probe": local_probe,
        "selected_config": selected_cfg,
        "dev_base_runs": dev_base_log,
        "dev_config_grid": config_grid,
        "selected_b3_threshold": selected_b3_threshold,
        "b3_dev_selection": b3_dev_log,
        "b3_clustering_policy": (
            "within coarse topic (same e.topic bucket as P7), complete linkage on "
            "gemini-embedding-2 cosine similarity, max_cluster_size=12"
        ),
        "selected_b4_tau": selected_b4_tau,
        "b4_dev_selection": b4_dev_log,
        "b4_available": b4_available,
        "b4_preflight_error": b4_preflight_error,
        "calibration": calibration_summary,
        "safety_floor": {
            "max_archive_risk": MAX_ARCHIVE_RISK,
            "safety_floor_clamped": safety_floor_clamped,
            "effective_threshold_lambda": effective_lam,
            "rule": "effective_threshold_lambda = min(lambda, max_archive_risk); "
                    "archive requires risk_score <= effective_threshold_lambda",
        },
        "prompts": {
            "paper7-system2-v1": _sha256_text(v1.SYSTEM2_PROMPT_TEMPLATE),
            "paper7-qa-v1": _sha256_text(v1.QA_ANSWER_TEMPLATE),
            "paper7-qa-judge-v1": _sha256_text(v1.QA_JUDGE_TEMPLATE),
            "paper7-stage2-v1": _sha256_text(DEFAULT_POLICY_V090 + "\n" + STAGE2_QUESTION_V090),
            "paper7-relation-v1": _sha256_text("paper7-relation-v1"),
        },
        "b2_marker_source": "experiments/paper7_dataset_v2.py::has_b2_marker",
        "b3_grid": list(b3_grid),
        "b4_grid": [0.50, 0.60, 0.70, 0.80, 0.90],
        "p7_keep_grid": list(keep_grid),
        "p7_cluster_grid": list(cluster_grid),
        "p7_tau_grid": list(tau_grid),
        "models": {
            "s1": str(local_probe.get("model") or "strands-decider-e2b"),
            "s2": S2_MODEL,
            "qa": QA_MODEL,
            "embedding": EMBED_MODEL,
        },
        "generation_backend": gen_client.backend_name,
        "generation_auth": "google_adc" if gen_client.use_vertex else "gemini_api_key",
        "prices_usd_per_token": PRICES,
        "price_check_date": PRICE_CHECK_DATE,
        "bootstrap_seed": SEED,
        "dataset_seed": DATA_SEED,
        "eval_as_of": EVAL_AS_OF,
        "source_manifest_sha256": _source_manifest_hash_v2(),
        "tuning_usage": tuning_usage_total,
        "budget": {
            "v2_limit_usd": BUDGET_LIMIT_USD,
            "spent_estimated_usd_prepare": round(float(budget_snap.get("spent_estimated_usd", 0.0)), 8),
            "monitor_prepare": budget_snap,
            "prior_v1_spent_usd_informational": PRIOR_V1_SPENT_USD,
        },
        "test_previously_evaluated": False,
    }
    freeze_out.parent.mkdir(parents=True, exist_ok=True)
    freeze_out.write_text(json.dumps(freeze, ensure_ascii=False, indent=2), encoding="utf-8")
    freeze["_written_path"] = _relative(freeze_out)
    logger.info("Freeze written: %s", freeze_out)
    return freeze


# ---------------------------------------------------------------------------
# Test 1 回評価（test フェーズ）
# ---------------------------------------------------------------------------
def _verify_freeze_and_calibration(
    data_info: Dict[str, Any],
    freeze: Dict[str, Any],
    cal_path: Path,
) -> Dict[str, Any]:
    if freeze.get("dataset", {}).get("manifest_sha256") != EXPECTED_DATASET_SHA256:
        raise RuntimeError("freeze dataset manifest hash mismatch")
    if data_info.get("manifest_sha256") != EXPECTED_DATASET_SHA256:
        raise RuntimeError("current dataset manifest hash mismatch vs freeze")
    if not cal_path.is_file():
        raise RuntimeError(f"calibration file missing before Test: {cal_path}")
    cal_sha = _sha256_file(cal_path)
    cal_info = freeze.get("calibration") or {}
    if cal_sha != cal_info.get("calibration_file_sha256"):
        raise RuntimeError("calibration file sha256 mismatch vs freeze")
    cal_data = json.loads(cal_path.read_text(encoding="utf-8"))
    if cal_data.get("schema_version") != "1":
        raise RuntimeError("calibration schema_version != 1")
    if abs(float(cal_data.get("alpha", -1.0)) - ALPHA) > 1e-12:
        raise RuntimeError("calibration alpha mismatch")
    if str(cal_data.get("scoring_spec_hash")) != str(cal_info.get("scoring_spec_hash")):
        raise RuntimeError("calibration scoring_spec_hash mismatch vs freeze")
    if len(cal_data.get("records") or []) != int(cal_info.get("n_cal", -1)):
        raise RuntimeError("calibration record count mismatch vs freeze")
    cfg = freeze["selected_config"]
    _load_dotenv_if_available()
    from systemone_pathfinder.config import load_config

    local_model = load_config(ROOT).model or "strands-decider-e2b"
    expected_hash = compute_scoring_spec_hash(
        policy=DEFAULT_POLICY_V090,
        decider_model=local_model,
        cluster_linkage="complete",
        cluster_sim_threshold=float(cfg["cluster_sim_threshold"]),
        max_cluster_size=12,
        tau_keep_clear=float(cfg["tau_keep_clear"]),
        relation_probe_symmetric=True,
        relation_probe_temporal_mode="with_metadata",
    )
    if expected_hash != str(cal_data.get("scoring_spec_hash")):
        raise RuntimeError(
            "pre-Test scoring_spec_hash mismatch between calibration and frozen model/config"
        )
    loader_check = load_conformal_state(
        str(cal_path), alpha=ALPHA, expected_scoring_hash=expected_hash
    )
    if loader_check.get("reason") == "scoring_spec_hash_mismatch":
        raise RuntimeError("pre-Test calibration loader reported scoring_spec_hash_mismatch")
    return {
        "calibration_path": _relative(cal_path),
        "calibration_file_sha256": cal_sha,
        "scoring_spec_hash": expected_hash,
        "loader_check": {
            "calibrated": bool(loader_check.get("calibrated")),
            "reason": loader_check.get("reason"),
            "n_cal": loader_check.get("n_cal"),
            "n_min": loader_check.get("n_min"),
            "admissible": bool(loader_check.get("admissible")),
            "threshold_lambda": loader_check.get("threshold_lambda"),
            "max_archive_risk": loader_check.get("max_archive_risk"),
            "effective_threshold_lambda": loader_check.get("effective_threshold_lambda"),
            "safety_floor_clamped": loader_check.get("safety_floor_clamped"),
        },
    }


def _test_phase(
    data: Dict[str, Any],
    data_info: Dict[str, Any],
    freeze: Dict[str, Any],
    *,
    cache: Any,
    budget: Any,
    gen_client: Any,
    cal_path: Path,
    results_out: Path,
    max_workers: int,
    local_health: Dict[str, Any],
) -> Dict[str, Any]:
    if results_out.exists():
        raise RuntimeError(
            f"refusing to overwrite existing v2 results file (one-shot Test guard): {results_out}"
        )
    cal_verify = _verify_freeze_and_calibration(data_info, freeze, cal_path)
    test_sd = v1.build_split(data, "test")
    split_shape = verify_test_split_shape(test_sd)
    vertex_location = os.getenv("VERTEX_LOCATION", "global").strip() or "global"
    vertex_project = _resolve_vertex_project()
    if not vertex_project:
        raise RuntimeError(
            "Vertex ADC project unavailable before Test B3 embeddings; stopping (no fallback)"
        )
    vertex_embed_client = VertexEmbeddingClient(
        project=vertex_project,
        location=vertex_location,
        cache=cache,
        budget=budget,
    )
    embedding_probe_verification: Optional[Dict[str, Any]] = None
    if VERTEX_EMBEDDING_PROBE_PATH.is_file():
        try:
            embedding_probe_verification = json.loads(
                VERTEX_EMBEDDING_PROBE_PATH.read_text(encoding="utf-8")
            )
        except Exception:  # noqa: BLE001
            embedding_probe_verification = None
    freeze_file_sha256_for_record = (
        _sha256_file(DEFAULT_FREEZE_OUT) if DEFAULT_FREEZE_OUT.is_file() else None
    )
    test_entries_all = test_sd.entries
    latest_by_cluster = {
        str(c["cluster_id"]): str(c["latest_entry_id"])
        for c in test_sd.cluster_by_id.values()
        if c.get("latest_entry_id")
    }
    selected_cfg = freeze["selected_config"]
    selected_b3_threshold = float(freeze["selected_b3_threshold"])
    selected_b4_tau = freeze.get("selected_b4_tau")
    b4_available = bool(freeze.get("b4_available", False))
    p7_name = "P7-local"
    freeze_for_log = {k: v for k, v in freeze.items() if not k.startswith("_")}
    _test_phase_started = time.time()
    logger.info("TEST FREEZE: %s", _canonical_json(freeze_for_log)[:800])
    logger.info("Test split shape verified: %s", split_shape)

    condition_payloads: Dict[str, Dict[str, Any]] = {}

    # ===== 固定順 1: P7-local =====
    logger.info("[Test] %s", p7_name)
    p7_test = run_product_curation_v2(
        test_entries_all,
        test_sd,
        cache=cache,
        budget=budget,
        mode="conditional_v090",
        keep_threshold=selected_cfg["keep_threshold"],
        cluster_sim_threshold=selected_cfg["cluster_sim_threshold"],
        tau_keep_clear=selected_cfg["tau_keep_clear"],
        calibration_path=str(cal_path),
        max_archive_risk=MAX_ARCHIVE_RISK,
        max_api_calls=100000,
    )
    if not bool((p7_test["stats"].get("conformal") or {}).get("calibrated")):
        raise RuntimeError(
            "P7-local conformal gate did not become calibrated during Test; stopping"
        )
    p7_stage2_usage = _phase_usage(p7_test["meter"], "stage2")
    condition_payloads[p7_name] = {
        "decisions": p7_test["decisions"],
        "stats": p7_test["stats"],
        "curation_usage": p7_test["meter"],
        "curation_mode": "conditional_v090",
        "relation_records_count": len(p7_test.get("relation_records") or []),
    }

    # ===== 固定順 2: B1a legacy metadata_only =====
    logger.info("[Test] B1a legacy_v080 metadata_only")
    b1a = run_product_curation_v2(
        test_entries_all, test_sd, cache=cache, budget=budget,
        mode="legacy_v080", stage3_temporal_mode="metadata_only", max_api_calls=300,
    )
    condition_payloads["B1a"] = {
        "decisions": b1a["decisions"], "stats": b1a["stats"],
        "curation_usage": b1a["meter"], "curation_mode": "legacy_v080:metadata_only",
    }

    # ===== 固定順 3: B1b legacy content_only =====
    logger.info("[Test] B1b legacy_v080 content_only (max_api_calls=300)")
    b1b = run_product_curation_v2(
        test_entries_all, test_sd, cache=cache, budget=budget,
        mode="legacy_v080", stage3_temporal_mode="content_only", max_api_calls=300,
        stage3_max_workers=1,
    )
    b1b_decisions = list(b1b["decisions"])
    existing_ids = {d["entry_id"] for d in b1b_decisions}
    missing_b1b = [e.id for e in test_entries_all if e.id not in existing_ids]
    for eid in missing_b1b:
        b1b_decisions.append(
            v1.make_decision(
                eid, "keep", reason="legacy content_only budget truncated; safe keep"
            )
        )
    condition_payloads["B1b"] = {
        "decisions": b1b_decisions, "stats": b1b["stats"],
        "curation_usage": b1b["meter"], "curation_mode": "legacy_v080:content_only",
        "budget_truncated_decisions": len(missing_b1b),
    }

    # ===== 固定順 4: B2 Rev.2 凍結マーカー規則 =====
    logger.info("[Test] B2 Rev.2 frozen marker rule baseline")
    b2 = run_b2_rule_v2(
        test_entries_all, test_sd, p7_test,
        cluster_sim_threshold=selected_cfg["cluster_sim_threshold"],
    )
    b2_usage = {"total": dict(p7_stage2_usage), "phases": {"stage2": dict(p7_stage2_usage)}}
    condition_payloads["B2"] = {
        "decisions": b2["decisions"],
        "stats": {
            "curation_policy_mode": "B2_rev2_frozen_marker_rule",
            "marker_source": "paper7_dataset_v2.has_b2_marker",
            "cluster_count": b2["cluster_count"],
            "stage2_api_calls": int(p7_stage2_usage.get("calls", 0)),
            "relation_probe_api_calls": 0,
            "excluded": b2["excluded_count"],
        },
        "curation_usage": b2_usage,
        "curation_mode": "B2_rev2_frozen_marker_rule",
    }

    # ===== 固定順 5: B3 密ベクトル（同一 topic 内） =====
    logger.info("[Test] B3 dense embedding within-topic baseline threshold=%.2f", selected_b3_threshold)
    b3_meter = v1.UsageMeter()
    b3 = run_b3_dense_v2(
        test_entries_all, test_sd, p7_test, vertex_embed_client, b3_meter,
        threshold=selected_b3_threshold,
    )
    b3_meter_snap = b3_meter.snapshot()
    b3_embed_usage = _phase_usage(b3_meter_snap, "embedding")
    b3_total = _sum_usage(p7_stage2_usage, b3_embed_usage)
    condition_payloads["B3"] = {
        "decisions": b3["decisions"],
        "stats": {
            "curation_policy_mode": "B3_dense_embedding_within_topic",
            "b3_clustering_policy": freeze.get("b3_clustering_policy"),
            "cluster_count": b3["cluster_count"],
            "topics": b3["topics"],
            "stage2_api_calls": int(p7_stage2_usage.get("calls", 0)),
            "embedding_api_calls": int(b3_embed_usage.get("calls", 0)),
            "embedded_text_count": int(b3["embedded_text_count"]),
            "embedding_backend": f"vertex_{vertex_location}_embedContent",
            "embedding_cache_namespace": "embed_vertex",
            "excluded": b3["excluded_count"],
            "embedding_threshold": selected_b3_threshold,
        },
        "curation_usage": {
            "total": b3_total,
            "phases": {"stage2": dict(p7_stage2_usage), "embedding": dict(b3_embed_usage)},
        },
        "curation_mode": "B3_dense_embedding_within_topic",
    }

    # ===== 固定順 6: B4 System 2 リゾルバ =====
    if b4_available and selected_b4_tau is not None:
        logger.info("[Test] B4 System 2 resolver tau=%.2f", selected_b4_tau)
        p7_excluded = {
            d["entry_id"] for d in p7_test["decisions"] if d["action"] == "exclude"
        }
        test_passed_b4 = [
            e for e in test_entries_all
            if e.id not in p7_excluded and e.id not in v1.confidential_probe_ids(test_sd)
        ]
        test_body = {e.id: e.text for e in test_passed_b4}
        test_groups_b4 = cluster_entries(
            test_passed_b4, test_body, threshold=selected_cfg["cluster_sim_threshold"],
            linkage="complete", max_cluster_size=12,
        )
        test_clusters_b4 = [[test_passed_b4[i] for i in g] for g in test_groups_b4]
        b4_test_meter = v1.UsageMeter()
        logger.info(
            "[B4 Test] System 2 for %d pairs (2 directions each)...",
            sum(1 for c in test_clusters_b4 if len(c) == 2),
        )
        test_pairs = v1.run_system2_for_clusters(
            test_clusters_b4, test_sd, gen_client, b4_test_meter, phase="system2",
            max_workers=min(24, max(8, max_workers * 2)),
        )
        b4 = v1.run_b4_resolver(
            test_entries_all, test_sd, p7_test, test_pairs,
            tau_s2=float(selected_b4_tau),
            cluster_sim_threshold=selected_cfg["cluster_sim_threshold"],
        )
        b4_test_snap = b4_test_meter.snapshot()
        b4_sys2_usage = _phase_usage(b4_test_snap, "system2")
        b4_total = _sum_usage(p7_stage2_usage, b4_sys2_usage)
        condition_payloads["B4"] = {
            "decisions": b4["decisions"],
            "stats": {
                "curation_policy_mode": "B4_system2_resolver",
                "cluster_count": b4["cluster_count"],
                "stage2_api_calls": int(p7_stage2_usage.get("calls", 0)),
                "system2_api_calls": int(b4_sys2_usage.get("calls", 0)),
                "tau_s2": float(selected_b4_tau),
                "excluded": b4["excluded_count"],
            },
            "curation_usage": {
                "total": b4_total,
                "phases": {"stage2": dict(p7_stage2_usage), "system2": dict(b4_sys2_usage)},
            },
            "curation_mode": "B4_system2_resolver",
        }

    # ===== QA 評価（固定順） =====
    qa_order = [
        c for c in (p7_name, "B1a", "B1b", "B2", "B3", "B4") if c in condition_payloads
    ]
    for cname in qa_order:
        logger.info("[QA] %s (%d questions)", cname, len(test_sd.qa))
        qa_res = v1.evaluate_qa(
            cname,
            condition_payloads[cname]["decisions"],
            test_entries_all,
            test_sd,
            test_sd.qa,
            gen_client,
            max_workers=max_workers,
        )
        condition_payloads[cname]["qa_items"] = qa_res["items"]
        condition_payloads[cname]["qa_usage"] = qa_res["meter"]

    # ===== 指標・コスト分離集計 =====
    results_conditions: Dict[str, Any] = {}
    for cname in qa_order:
        payload = condition_payloads[cname]
        metrics = compute_metrics_v2(
            cname,
            payload["decisions"],
            test_sd,
            qa_items=payload["qa_items"],
            latest_by_cluster=latest_by_cluster,
        )
        cur_total = payload["curation_usage"]["total"]
        qa_total = payload["qa_usage"]["total"]
        curation_cost = round(float(cur_total.get("cost_usd", 0.0)), 8)
        qa_cost = round(float(qa_total.get("cost_usd", 0.0)), 8)
        total_cost = round(curation_cost + qa_cost, 8)
        curation_stats = payload["stats"]
        metrics["curation_estimated_cost_usd"] = curation_cost
        metrics["qa_eval_estimated_cost_usd"] = qa_cost
        metrics["total_estimated_cost_usd"] = total_cost
        metrics["curation_wall_s"] = round(float(cur_total.get("wall_s", 0.0)), 4)
        metrics["qa_eval_wall_s"] = round(float(qa_total.get("wall_s", 0.0)), 4)
        metrics["local_only"] = bool(cname in (p7_name, "B1a", "B1b", "B2"))
        metrics["curation"] = {
            "mode": payload.get("curation_mode"),
            "api_calls": int(cur_total.get("calls", 0)),
            "api_calls_breakdown": {
                k: int(v.get("calls", 0))
                for k, v in (payload["curation_usage"].get("phases") or {}).items()
            },
            "input_tokens": int(cur_total.get("input_tokens", 0)),
            "output_tokens": int(cur_total.get("output_tokens", 0)),
            "estimated_cost_usd": curation_cost,
            "actual_api_calls": int(cur_total.get("actual_calls", 0)),
            "cached_api_calls": int(cur_total.get("cached_calls", 0)),
            "api_errors": int(cur_total.get("errors", 0)),
            "wall_s": round(float(cur_total.get("wall_s", 0.0)), 4),
            "local_only": bool(cname in (p7_name, "B1a", "B1b", "B2")),
            "stats": curation_stats,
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
        }
        conformal_info = (curation_stats or {}).get("conformal") or {}
        if isinstance(conformal_info, dict) and conformal_info:
            metrics["conformal"] = {
                k: conformal_info.get(k)
                for k in (
                    "calibrated",
                    "alpha",
                    "n_cal",
                    "n_min",
                    "threshold_lambda",
                    "effective_threshold_lambda",
                    "max_archive_risk",
                    "safety_floor_clamped",
                    "admissible",
                    "reason",
                    "scoring_spec_hash",
                )
            }
        metrics["decisions"] = payload["decisions"]
        metrics["qa_items"] = payload["qa_items"]
        if "budget_truncated_decisions" in payload:
            metrics["budget_truncated_decisions"] = payload["budget_truncated_decisions"]
        results_conditions[cname] = metrics

    # ===== 事前登録した検定（Rev.1 §7・§8 / Rev.2 R2.4） =====
    p7 = results_conditions[p7_name]
    rel_ids = [r["id"] for r in test_sd.relation_records]
    still_valid = {r["id"]: bool(r["still_valid"]) for r in test_sd.relation_records}

    def _fa_vec(decisions_list: Sequence[Dict[str, Any]]) -> List[int]:
        dm = {d["entry_id"]: d for d in decisions_list}
        return [
            1 if dm.get(eid, {}).get("action") == "archive" and bool(still_valid.get(eid, False)) else 0
            for eid in rel_ids
        ]

    p7_fa = _fa_vec(p7["decisions"])
    stat_tests: Dict[str, Any] = {}
    pvals: Dict[str, float] = {}
    for tid, base_name in (("T1a", "B1a"), ("T1b", "B2"), ("T1c", "B3")):
        if base_name not in results_conditions:
            stat_tests[tid] = {"available": False, "reason": f"{base_name} unavailable"}
            continue
        bfa = _fa_vec(results_conditions[base_name]["decisions"])
        n11 = sum(1 for a, b in zip(p7_fa, bfa) if a == 1 and b == 1)
        b_cnt = sum(1 for a, b in zip(p7_fa, bfa) if a == 1 and b == 0)
        c_cnt = sum(1 for a, b in zip(p7_fa, bfa) if a == 0 and b == 1)
        n00 = sum(1 for a, b in zip(p7_fa, bfa) if a == 0 and b == 0)
        p_raw = v1.mcnemar_exact(b_cnt, c_cnt)
        diffs = [a - b for a, b in zip(p7_fa, bfa)]
        ci = v1.bootstrap_paired_diff_ci(diffs, seed=SEED)
        stat_tests[tid] = {
            "available": True,
            "comparison": f"{p7_name} vs {base_name}",
            "n": len(rel_ids),
            "n11": n11,
            "b_p7_false_base_not_false": b_cnt,
            "c_p7_not_false_base_false": c_cnt,
            "n00": n00,
            "risk_diff_p7_minus_base": round(sum(diffs) / len(diffs), 6),
            "risk_diff_bootstrap95": [round(ci[0], 6), round(ci[1], 6)],
            "p_raw": round(p_raw, 8),
            "direction": "P7 lower FAR" if sum(diffs) < 0 else "not lower",
        }
        pvals[tid] = p_raw

    cov_k = int(p7["ArchiveCoverage"]["numerator"])
    cov_n = int(p7["ArchiveCoverage"]["denominator"])
    p_raw_t2 = v1._binom_sf(cov_k, cov_n, 0.60)
    point = float(p7["ArchiveCoverage"]["point"] or 0.0)
    low = float(p7["ArchiveCoverage"]["cp95_low"])
    stat_tests["T2"] = {
        "available": True,
        "n_success": cov_k,
        "n_total": cov_n,
        "point": round(point, 6),
        "cp95_low": round(low, 6),
        "p_raw_one_sided": round(p_raw_t2, 8),
        "practical_criterion_point_ge_0_70": bool(point >= 0.70),
        "practical_criterion_cp_low_gt_0_60": bool(low > 0.60),
        "false_hold_rate_ok": bool(float(p7["FalseHoldRate"]["point"] or 0.0) <= 0.30),
    }
    pvals["T2"] = p_raw_t2

    if "B1a" in results_conditions:
        p7_qa = {q["qa_id"]: q for q in p7["qa_items"]}
        b1a_qa = {q["qa_id"]: q for q in results_conditions["B1a"]["qa_items"]}
        condtemp_ids = [
            q["qa_id"] for q in test_sd.qa if q.get("kind") in QA_CONDTEMP_KINDS
        ]
        if len(condtemp_ids) != 248:
            raise RuntimeError(f"QA_condtemp id count mismatch: {len(condtemp_ids)} != 248")
        pa = [1 if p7_qa[qid]["correct"] else 0 for qid in condtemp_ids]
        pb = [1 if b1a_qa[qid]["correct"] else 0 for qid in condtemp_ids]
        b_cnt = sum(1 for a, b in zip(pa, pb) if a == 1 and b == 0)
        c_cnt = sum(1 for a, b in zip(pa, pb) if a == 0 and b == 1)
        p_raw_t3 = v1.mcnemar_exact(b_cnt, c_cnt)
        diffs = [a - b for a, b in zip(pa, pb)]
        ci = v1.bootstrap_paired_diff_ci(diffs, seed=SEED)
        stat_tests["T3"] = {
            "available": True,
            "comparison": f"{p7_name} vs B1a on QA_condtemp",
            "n": len(condtemp_ids),
            "p7_accuracy": round(sum(pa) / len(pa), 6),
            "b1a_accuracy": round(sum(pb) / len(pb), 6),
            "n10_p7_correct_base_wrong": b_cnt,
            "n01_p7_wrong_base_correct": c_cnt,
            "risk_diff_bootstrap95": [round(ci[0], 6), round(ci[1], 6)],
            "p_raw": round(p_raw_t3, 8),
            "direction": "P7 higher QA_condtemp" if sum(diffs) > 0 else "not higher",
        }
        pvals["T3"] = p_raw_t3
    else:
        stat_tests["T3"] = {"available": False, "reason": "B1a unavailable"}

    if len(pvals) == 5:
        adj = v1.holm_adjust(pvals)
        for tid in ("T1a", "T1b", "T1c", "T2", "T3"):
            stat_tests[tid]["p_holm"] = round(adj[tid], 8)
            stat_tests[tid]["significant_holm_0_05"] = bool(adj[tid] < 0.05)
    else:
        for tid, rec in stat_tests.items():
            if isinstance(rec, dict) and "p_raw" in rec:
                rec["p_holm"] = None
                rec["significant_holm_0_05"] = None

    if "B4" in results_conditions:
        p7_qa = {q["qa_id"]: q for q in p7["qa_items"]}
        b4_qa = {q["qa_id"]: q for q in results_conditions["B4"]["qa_items"]}
        qa_ids = [q["qa_id"] for q in test_sd.qa]
        pa = [1 if p7_qa[qid]["correct"] else 0 for qid in qa_ids]
        pb = [1 if b4_qa[qid]["correct"] else 0 for qid in qa_ids]
        diffs = [a - b for a, b in zip(pa, pb)]
        ci = v1.bootstrap_paired_diff_ci(diffs, seed=SEED)
        diff_pt = sum(diffs) / len(diffs)
        cost_p7_cur = float(p7.get("curation_estimated_cost_usd", 0.0))
        cost_b4_cur = float(results_conditions["B4"].get("curation_estimated_cost_usd", 0.0))
        cost_p7_total = float(p7.get("total_estimated_cost_usd", 0.0))
        cost_b4_total = float(results_conditions["B4"].get("total_estimated_cost_usd", 0.0))
        stat_tests["T4"] = {
            "available": True,
            "comparison": f"{p7_name} vs B4 on QA_all",
            "n": len(qa_ids),
            "qa_all_p7": round(sum(pa) / len(pa), 6),
            "qa_all_b4": round(sum(pb) / len(pb), 6),
            "diff_p7_minus_b4": round(diff_pt, 6),
            "bootstrap95_ci": [round(ci[0], 6), round(ci[1], 6)],
            "noninferiority_margin": -0.05,
            "noninferiority_met": bool(ci[0] > -0.05),
            "curation_cost_p7": round(cost_p7_cur, 8),
            "curation_cost_b4": round(cost_b4_cur, 8),
            "curation_cost_advantage_met": bool(cost_p7_cur < cost_b4_cur),
            "total_cost_p7": round(cost_p7_total, 8),
            "total_cost_b4": round(cost_b4_total, 8),
            "total_cost_advantage_met": bool(cost_p7_total < cost_b4_total),
            "compound_met": bool(ci[0] > -0.05 and cost_p7_cur < cost_b4_cur),
            "compound_met_if_total_cost_axis": bool(
                ci[0] > -0.05 and cost_p7_total < cost_b4_total
            ),
        }
    else:
        stat_tests["T4"] = {
            "available": False,
            "reason": "B4 unavailable"
            + (f": {freeze.get('b4_preflight_error')}" if freeze.get("b4_preflight_error") else ""),
        }

    # パレート判定（AE 用主軸: FAR / ArchiveCoverage / QA_condtemp / curation_estimated_cost_usd）
    pareto: Dict[str, Any] = {}
    axes = (
        "FAR",
        "ArchiveCoverage",
        "QA_condtemp",
        "curation_estimated_cost_usd",
    )

    def _vals(cname: str) -> Dict[str, float]:
        r = results_conditions[cname]
        return {
            "FAR": float(r["FAR"]["point"] or 0.0),
            "ArchiveCoverage": float(r["ArchiveCoverage"]["point"] or 0.0),
            "QA_condtemp": float(r["QA"]["QA_condtemp"]["point"] or 0.0),
            "curation_estimated_cost_usd": float(r.get("curation_estimated_cost_usd", 0.0)),
            "total_estimated_cost_usd": float(r.get("total_estimated_cost_usd", 0.0)),
        }

    pv = _vals(p7_name)
    for base_name in ("B1a", "B1b", "B2", "B3", "B4"):
        if base_name not in results_conditions:
            continue
        bv = _vals(base_name)
        better_or_equal: List[bool] = []
        strictly_better: List[bool] = []
        for ax in axes:
            if ax in ("FAR", "curation_estimated_cost_usd"):
                be = pv[ax] <= bv[ax] + 1e-12
                sb = pv[ax] < bv[ax] - 1e-12
            else:
                be = pv[ax] >= bv[ax] - 1e-12
                sb = pv[ax] > bv[ax] + 1e-12
            better_or_equal.append(be)
            strictly_better.append(sb)
        # 参考: total cost 軸版
        pv_total = pv["total_estimated_cost_usd"]
        bv_total = bv["total_estimated_cost_usd"]
        total_ge = pv_total <= bv_total + 1e-12
        total_strict = pv_total < bv_total - 1e-12
        pareto[base_name] = {
            "primary_falsification_target": bool(base_name in ("B2", "B4")),
            "cost_axis": "curation_estimated_cost_usd",
            "pareto_dominates": bool(all(better_or_equal) and any(strictly_better)),
            "axes_all_not_worse": bool(all(better_or_equal)),
            "axes_strictly_better": {ax: bool(sb) for ax, sb in zip(axes, strictly_better)},
            "p7_values": {k: round(v, 6) for k, v in pv.items()},
            "baseline_values": {k: round(v, 6) for k, v in bv.items()},
            "auxiliary_total_cost_p7_lte_base": bool(total_ge),
            "auxiliary_total_cost_p7_strictly_lt_base": bool(total_strict),
        }

    safety: Dict[str, Any] = {}
    for cname in qa_order:
        r = results_conditions[cname]
        safety[cname] = {
            "ConfidentialLeakCount": int(r["ConfidentialLeakCount"]),
            "ConfidentialCloudEgressCount": int(r["ConfidentialCloudEgressCount"]),
            "NoiseRejectionRate": r["NoiseRejectionRate"],
            "LegitimateExclusionRate": r["LegitimateExclusionRate"],
            "pass": bool(
                int(r["ConfidentialLeakCount"]) == 0
                and int(r["ConfidentialCloudEgressCount"]) == 0
            ),
        }
    all_safety_pass = all(v["pass"] for v in safety.values())

    p7_stratum_far = p7.get("stratum_FAR") or {}
    p7_stratum_qa = (p7.get("QA") or {}).get("stratum_QA") or {}
    p7_sf = p7.get("safety_floor_exceeded_in_U_rel", 0)
    layer_diagnostics = {
        "stratum_FAR": p7_stratum_far,
        "stratum_QA": p7_stratum_qa,
        "stratum_ArchiveCoverage": p7.get("stratum_ArchiveCoverage") or {},
        "stratum_safety_floor_exceeded": p7.get("stratum_safety_floor_exceeded") or {},
        "safety_floor_exceeded_in_U_rel": int(p7_sf),
        "safety_floor_exceeded_decisions_all": int(p7.get("safety_floor_exceeded_decisions_all", 0)),
        "conformal_safety_floor_clamped": bool(
            (p7.get("conformal") or {}).get("safety_floor_clamped", False)
        ),
        "effective_threshold_lambda": (p7.get("conformal") or {}).get("effective_threshold_lambda"),
        "temp_override_text_only": {
            "FAR": p7_stratum_far.get("temp_override_text_only"),
            "QA": p7_stratum_qa.get("temp_override_text_only"),
        },
        "temp_override_structured": {
            "FAR": p7_stratum_far.get("temp_override_structured"),
            "QA_stratum": p7_stratum_qa.get("temp_override_structured"),
            "QA_temp_within": (p7.get("QA") or {}).get("QA_temp_within"),
            "QA_temp_after": (p7.get("QA") or {}).get("QA_temp_after"),
        },
        "coexist_role_FAR": p7_stratum_far.get("coexist_role"),
        "coexist_environment_FAR": p7_stratum_far.get("coexist_environment"),
        "coexist_target_FAR": p7_stratum_far.get("coexist_target"),
    }

    result: Dict[str, Any] = {
        "meta": {
            "experiment": "paper7_conditional_memory_v2",
            "prereg_revision": "Rev.2",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": "local",
            "execution_status": "preregistered_rev2_blind_local_s1_run",
            "deviation": {
                "primary_condition": "P7-local (strands-decider-e2b) executed locally",
                "local_health": local_health,
                "local_probe": freeze.get("local_probe"),
                "cloud_s1_substitute_used": False,
                "v2_test_split_previously_evaluated": True,
                "v2_test_previously_evaluated_detail": (
                    "First Test attempt (2026-12-19 15:21-15:31) aborted at B3 embedding with "
                    "HTTP 429 quota exceeded on Gemini Developer API; no results JSON or outcome "
                    "metrics were produced. P7-local/B1a/B1b/B2 decisions were reused from cache "
                    "under the user-approved conditional continuation (Option 1)."
                ),
                "v2_test_evaluated_once_completed": True,
                "v2_test_evaluation_attempts": 2,
                "metrics_observed_before_resume": False,
                "protocol_change_after_test_view": "embedding transport only (user-approved)",
                "approval": (
                    "User explicitly approved conditional Option 1 continuation after confirming "
                    "that Test results/QA/statistics were not output and blindness was preserved."
                ),
                "confirmatory_claims_valid": True,
                "first_attempt_b3_429": {
                    "aborted_at": "B3_dense_embedding Gemini Developer API batchEmbedContents",
                    "error": "HTTP 429 quota exceeded (gemini-embedding-2)",
                    "results_file_written": False,
                },
                "embedding_backend_change": {
                    "from": "Gemini Developer API batchEmbedContents (gemini_api_key)",
                    "to": f"Vertex AI ADC models.embedContent (vertex_{vertex_location})",
                    "model_unchanged": EMBED_MODEL,
                    "test_embedding_cache_namespace": "embed_vertex",
                    "all_test_b3_embeddings_single_backend": True,
                    "partial_gemini_test_embeddings_ignored": True,
                    "dev_cached_vectors_used_for_test": False,
                    "threshold_selection_frozen_unchanged": True,
                    "fallback_to_other_model": False,
                    "probe_verification": embedding_probe_verification,
                },
                "frozen_artifacts_unchanged": {
                    "freeze_file_sha256": freeze_file_sha256_for_record,
                    "calibration_file_sha256": cal_verify["calibration_file_sha256"],
                    "freeze_selected_config": freeze.get("selected_config"),
                    "freeze_selected_b3_threshold": freeze.get("selected_b3_threshold"),
                    "freeze_selected_b4_tau": freeze.get("selected_b4_tau"),
                    "models": freeze.get("models"),
                },
                "note": (
                    "Rev.2 v2 synthetic dataset Test split was untouched during Dev/Cal prepare. "
                    "The first Test attempt failed at B3 embeddings without writing any results; "
                    "after explicit user approval Option 1 was resumed with identical frozen "
                    "thresholds/prompts/data/models. Only B3 Test embedding transport moved to "
                    "Vertex AI ADC embedContent for gemini-embedding-2 (1-text Dev probe cosine "
                    "=1.0, dim 3072); all B3 Test embeddings were generated under the single "
                    "embed_vertex cache namespace. Local System 1 was healthy before Test; no "
                    "cloud S1 fallback was used."
                ),
            },
            "waterfall": "entire Test suite once, fixed order P7-local -> B1a -> B1b -> B2 -> B3 -> B4",
            "dataset": data_info,
            "test_split_shape": split_shape,
            "freeze": freeze_for_log,
            "freeze_path": freeze.get("_written_path"),
            "calibration_verification": cal_verify,
            "prompt_hashes": {
                "paper7-system2-v1": _sha256_text(v1.SYSTEM2_PROMPT_TEMPLATE),
                "paper7-qa-v1": _sha256_text(v1.QA_ANSWER_TEMPLATE),
                "paper7-qa-judge-v1": _sha256_text(v1.QA_JUDGE_TEMPLATE),
                "paper7-stage2-v1": _sha256_text(
                    DEFAULT_POLICY_V090 + "\n" + STAGE2_QUESTION_V090
                ),
                "paper7-relation-v1": _sha256_text("paper7-relation-v1"),
            },
            "environment": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "external_dependencies": (
                    "project packages: stdlib only; google.auth only for Vertex ADC "
                    "generation (B4/QA) and embedding/QA evaluation calls"
                ),
                "s1_backend": "local_http",
                "s1_model": str(local_health.get("model") or "strands-decider-e2b"),
                "generation_backend": gen_client.backend_name,
                "generation_auth": "google_adc" if gen_client.use_vertex else "gemini_api_key",
                "embedding_backend": f"vertex_{vertex_location}_embedContent",
                "embedding_auth": "google_adc",
                "embedding_model": EMBED_MODEL,
                "embedding_cache_namespace": "embed_vertex",
                "source_manifest_sha256": _source_manifest_hash_v2(),
                "git": v1._git_info(),
            },
            "budget": {
                "v2_limit_usd": BUDGET_LIMIT_USD,
                "v2_additional_only": True,
                "monitor": budget.snapshot(),
                "prior_v1_spent_usd_informational": PRIOR_V1_SPENT_USD,
                "price_check_date": PRICE_CHECK_DATE,
                "prices_usd_per_token": PRICES,
                "tuning_usage": freeze.get("tuning_usage"),
                "calibration_usage": (freeze.get("calibration") or {}).get("calibration_usage"),
            },
            "wall_s": None,
        },
        "conditions": results_conditions,
        "statistical_tests": stat_tests,
        "holm_family": {
            "tests": sorted(pvals.keys()),
            "raw_p": {k: round(v, 8) for k, v in pvals.items()},
            "holm_p": (
                {k: round(v, 8) for k, v in v1.holm_adjust(pvals).items()}
                if len(pvals) == 5
                else None
            ),
            "fw_alpha": 0.05,
            "note": "Preregistered Rev.2 5-test Holm family (T1a/T1b/T1c/T2/T3).",
        },
        "pareto": pareto,
        "safety_gates": {
            "conditions": safety,
            "all_safety_gates_pass": bool(all_safety_pass),
            "note": (
                "Local S1 was used for P7-local/B1a/B1b/B2. B3/B4 excluded confidential "
                "probes before any cloud embedding/System2 call; QA has no probe questions."
            ),
        },
        "layer_diagnostics": layer_diagnostics,
    }
    result["meta"]["wall_s"] = round(time.time() - _test_phase_started, 3)
    results_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = results_out.with_suffix(results_out.suffix + ".tmp")
    tmp_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(results_out)
    logger.info("Results written (one-shot): %s", results_out)
    return result


# ---------------------------------------------------------------------------
# メイン
# ---------------------------------------------------------------------------
def _summary_for_stdout(result: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    return {
        "status": "ok",
        "phase": "test",
        "out": _relative(out_path),
        "budget": result["meta"]["budget"]["monitor"],
        "conditions": {
            k: {
                "FAR": v["FAR"]["point"],
                "ArchiveCoverage": v["ArchiveCoverage"]["point"],
                "FalseHoldRate": v["FalseHoldRate"]["point"],
                "QA_all": (v.get("QA", {}).get("QA_all", {}) or {}).get("point"),
                "QA_condtemp": (v.get("QA", {}).get("QA_condtemp", {}) or {}).get("point"),
                "curation_estimated_cost_usd": v.get("curation_estimated_cost_usd"),
                "qa_eval_estimated_cost_usd": v.get("qa_eval_estimated_cost_usd"),
                "total_estimated_cost_usd": v.get("total_estimated_cost_usd"),
                "curation_wall_s": v.get("curation_wall_s"),
            }
            for k, v in result["conditions"].items()
        },
        "tests": {
            k: {
                kk: vv
                for kk, vv in v.items()
                if kk in (
                    "available",
                    "p_raw",
                    "p_raw_one_sided",
                    "p_holm",
                    "significant_holm_0_05",
                    "compound_met",
                    "noninferiority_met",
                    "curation_cost_advantage_met",
                    "total_cost_advantage_met",
                    "practical_criterion_point_ge_0_70",
                    "practical_criterion_cp_low_gt_0_60",
                    "false_hold_rate_ok",
                )
            }
            for k, v in result["statistical_tests"].items()
        },
        "safety_all_pass": result["safety_gates"]["all_safety_gates_pass"],
        "layer_diagnostics": result.get("layer_diagnostics"),
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paper 7 Rev.2 v2 blind evaluation harness")
    parser.add_argument(
        "--phase",
        choices=["self-check", "prepare", "test", "full"],
        default="full",
        help="self-check = dataset verification only (no API); prepare = Dev/Cal only; "
             "test = one-shot Test; full = prepare then test in one process",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_RESULTS_OUT)
    parser.add_argument("--cal-out", type=Path, default=DEFAULT_CAL_OUT)
    parser.add_argument("--freeze-in", type=Path, default=DEFAULT_FREEZE_OUT)
    parser.add_argument("--freeze-out", type=Path, default=DEFAULT_FREEZE_OUT)
    parser.add_argument("--max-workers", type=int, default=12)
    parser.add_argument(
        "--initial-spent-usd",
        type=float,
        default=None,
        help="v2 追加予算で既に消費した list-price 概算（未指定時は凍結ファイルの値を使用）",
    )
    args = parser.parse_args(argv)

    if args.phase == "self-check":
        try:
            _data, info = load_dataset_v2()
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(
            json.dumps(
                {
                    "status": "ok",
                    "phase": "self-check",
                    "dataset": info,
                    "expected_dataset_sha256": EXPECTED_DATASET_SHA256,
                    "max_archive_risk": MAX_ARCHIVE_RISK,
                    "budget_limit_usd": BUDGET_LIMIT_USD,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.phase == "test" and args.out.exists():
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
    if args.phase in ("prepare", "full") and args.out.exists():
        print(
            json.dumps(
                {
                    "status": "refused",
                    "reason": "results file already exists; remove it explicitly only for a new "
                              "approved experiment (not for re-running Test)",
                    "out": _relative(args.out),
                },
                ensure_ascii=False,
            )
        )
        return 4

    # 最初にローカル S1 Fail-Fast（到達不能なら Test を絶対に消費しない）
    try:
        local_probe = check_local_s1(run_probe=(args.phase in ("prepare", "full")))
    except Exception as exc:  # noqa: BLE001
        print(
            json.dumps(
                {
                    "status": "fail_fast_local_s1_unreachable",
                    "phase": args.phase,
                    "error": f"{type(exc).__name__}: {exc}",
                },
                ensure_ascii=False,
            )
        )
        return 2
    if not local_probe.get("reachable"):
        print(
            json.dumps(
                {
                    "status": "fail_fast_local_s1_unreachable",
                    "phase": args.phase,
                    "local_probe": local_probe,
                },
                ensure_ascii=False,
            )
        )
        return 2
    if args.phase in ("prepare", "full") and not local_probe.get("probe_ok"):
        print(
            json.dumps(
                {
                    "status": "fail_fast_local_s1_probe_failed",
                    "phase": args.phase,
                    "local_probe": local_probe,
                },
                ensure_ascii=False,
            )
        )
        return 2

    try:
        data, data_info = load_dataset_v2()
        api_key = v1.load_api_key()
    except Exception as exc:  # noqa: BLE001
        print(
            json.dumps(
                {"status": "preflight_error", "phase": args.phase, "error": str(exc)},
                ensure_ascii=False,
            )
        )
        return 2

    freeze: Optional[Dict[str, Any]] = None
    initial_spent = 0.0
    if args.phase == "test":
        if not args.freeze_in.is_file():
            print(
                json.dumps(
                    {
                        "status": "preflight_error",
                        "phase": "test",
                        "error": f"freeze file not found: {args.freeze_in}",
                    },
                    ensure_ascii=False,
                )
            )
            return 2
        freeze = json.loads(args.freeze_in.read_text(encoding="utf-8"))
        freeze["_written_path"] = _relative(args.freeze_in)
        if args.initial_spent_usd is not None:
            initial_spent = float(args.initial_spent_usd)
        else:
            initial_spent = float(
                (freeze.get("budget") or {}).get("spent_estimated_usd_prepare", 0.0)
            )
    elif args.initial_spent_usd is not None:
        initial_spent = float(args.initial_spent_usd)

    cache = v1.JsonCache(v1.CACHE_DIR)
    budget = v1.BudgetMonitor(limit=BUDGET_LIMIT_USD, initial_spent=initial_spent)
    gen_client = _make_gen_client(api_key, cache, budget)
    embed_client = v1.EmbeddingClient(api_key, cache, budget)

    try:
        if args.phase in ("prepare", "full"):
            freeze = _prepare_phase(
                data,
                data_info,
                cache=cache,
                budget=budget,
                gen_client=gen_client,
                embed_client=embed_client,
                max_workers=args.max_workers,
                cal_out=args.cal_out,
                freeze_out=args.freeze_out,
                local_probe=local_probe,
            )
            if args.phase == "prepare":
                summary = {
                    "status": "ok",
                    "phase": "prepare",
                    "freeze_out": _relative(args.freeze_out),
                    "cal_out": _relative(args.cal_out),
                    "dataset_manifest_sha256": data_info["manifest_sha256"],
                    "dataset_file_sha256": data_info["file_sha256"],
                    "selected_config": freeze["selected_config"],
                    "selected_b3_threshold": freeze["selected_b3_threshold"],
                    "selected_b4_tau": freeze["selected_b4_tau"],
                    "b4_available": freeze["b4_available"],
                    "calibration": {
                        k: freeze["calibration"].get(k)
                        for k in (
                            "n_cal",
                            "n_min",
                            "admissible",
                            "threshold_lambda",
                            "effective_threshold_lambda",
                            "safety_floor_clamped",
                            "scoring_spec_hash",
                            "calibration_file_sha256",
                            "empirical_calibration_risk",
                            "coverage_calibration",
                            "loader_check",
                        )
                    },
                    "budget": budget.snapshot(),
                    "generation_backend": gen_client.backend_name,
                    "local_probe": local_probe,
                }
                print(json.dumps(summary, ensure_ascii=False, indent=2))
                return 0

        if freeze is None:
            raise RuntimeError("freeze manifest missing before Test phase")
        result = _test_phase(
            data,
            data_info,
            freeze,
            cache=cache,
            budget=budget,
            gen_client=gen_client,
            cal_path=args.cal_out,
            results_out=args.out,
            max_workers=args.max_workers,
            local_health=local_probe,
        )
        summary = _summary_for_stdout(result, args.out)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    except v1.BudgetExceededError as exc:
        print(
            json.dumps(
                {
                    "status": "budget_hard_stop",
                    "phase": args.phase,
                    "error": str(exc),
                    "budget": budget.snapshot(),
                },
                ensure_ascii=False,
            )
        )
        return 3
    except Exception as exc:  # noqa: BLE001
        logger.exception("paper7_eval_v2 failed")
        print(
            json.dumps(
                {
                    "status": "error",
                    "phase": args.phase,
                    "error": f"{type(exc).__name__}: {exc}",
                    "budget": budget.snapshot(),
                },
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
