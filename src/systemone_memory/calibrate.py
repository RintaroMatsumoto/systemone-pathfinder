# -*- coding: utf-8 -*-
"""条件付き記憶キュレーション用の校正ファイル作成・確認シート生成（v0.10.0）。

- ``s1_single``: S1 単独校正（none / keep_only 用・schema v2）
- ``hybrid_e2e_single``: Full-Archive E2E 単一校正
- ``hybrid_alpha_split``: 研究用 alpha 分割校正（Cal_1 の S1 校正 + Cal_2 保留集合の S2 校正）

外部依存ゼロ（Python 3.10+ 標準ライブラリのみ）。既定は ``dry_run=True``。
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from systemone_pathfinder.conformal_core import (
    InsufficientCalibrationError,
    fit_conformal_threshold,
    n_min,
)

from .conditional import (
    CALIBRATION_SCOPES,
    DEFAULT_MAX_ARCHIVE_RISK,
    DEFAULT_POLICY_V090,
    expected_calibration_scope,
    compute_scoring_spec_hash,
)

_OPTIONAL_RECORD_FIELDS = (
    "split",
    "s1_risk_score",
    "s2_risk_score",
    "s1_clear_keep",
    "s1_guard",
    "s2_archive_candidate",
    "cluster_id",
)


def _load_json_or_jsonl_records(path: Path) -> List[Dict[str, Any]]:
    """JSON 配列 / ``{"records"|"labels": [...]}`` / JSONL ファイルから辞書列を読み込む。"""
    if not path.is_file():
        raise ValueError(f"Input file not found: {path}")
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    if raw.startswith("[") or raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict)]
        if isinstance(parsed, dict):
            for key in ("records", "labels", "items"):
                if isinstance(parsed.get(key), list):
                    return [x for x in parsed[key] if isinstance(x, dict)]
            return [parsed]
    out: List[Dict[str, Any]] = []
    for line_no, line in enumerate(raw.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSONL line {line_no} in {path.name}: {exc}") from exc
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _load_manifest_payload(
    manifest: Optional[Dict[str, Any]] = None,
    manifest_path: Optional[str | Path] = None,
) -> Optional[Dict[str, Any]]:
    """インメモリ辞書または保存済みマニフェスト JSON を読み込む。"""
    if manifest is not None:
        return manifest
    if manifest_path is not None and str(manifest_path).strip():
        p = Path(manifest_path)
        if not p.is_file():
            raise ValueError(f"Manifest file not found: {p}")
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Manifest JSON must be an object")
        return data
    return None


def _manifest_stats(manifest_payload: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if isinstance(manifest_payload, dict) and isinstance(manifest_payload.get("stats"), dict):
        return manifest_payload["stats"]
    return {}


def _manifest_decisions(manifest_payload: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not isinstance(manifest_payload, dict):
        return []
    inner = manifest_payload.get("manifest", manifest_payload)
    if isinstance(inner, dict) and isinstance(inner.get("decisions"), list):
        return [d for d in inner["decisions"] if isinstance(d, dict)]
    return []


def _resolve_scope(
    explicit_scope: Optional[str],
    manifest_payload: Optional[Dict[str, Any]],
) -> str:
    if explicit_scope is not None:
        scope = str(explicit_scope)
        if scope not in CALIBRATION_SCOPES:
            raise ValueError(f"Unsupported calibration_scope: {scope!r}")
        return scope
    stats = _manifest_stats(manifest_payload)
    conf = stats.get("conformal") if isinstance(stats.get("conformal"), dict) else {}
    raw = conf.get("calibration_scope") if isinstance(conf, dict) else None
    if isinstance(raw, str) and raw in CALIBRATION_SCOPES:
        return raw
    mode = stats.get("escalation_mode")
    if isinstance(mode, str) and mode:
        try:
            return expected_calibration_scope(mode)
        except ValueError:
            pass
    return "s1_single"


def _mode_for_scope(scope: str, manifest_payload: Optional[Dict[str, Any]]) -> str:
    stats = _manifest_stats(manifest_payload)
    raw = stats.get("escalation_mode")
    if isinstance(raw, str) and raw:
        try:
            if expected_calibration_scope(raw) == scope:
                return raw
        except ValueError:
            pass
    return {
        "s1_single": "none",
        "hybrid_e2e_single": "full_archive_calibrated",
        "hybrid_alpha_split": "full_archive_alpha_split",
    }[scope]


def extract_review_template(
    manifest_payload: Dict[str, Any],
    *,
    include_all_scored: bool = True,
) -> Dict[str, Any]:
    """``curate_memory`` のプレビュー結果から人間確認用のラベル記入シートを抽出する。"""
    decisions = _manifest_decisions(manifest_payload)
    stats = _manifest_stats(manifest_payload)
    conformal = stats.get("conformal", {}) if isinstance(stats, dict) else {}
    scoring_hash = str(conformal.get("scoring_spec_hash") or "")
    alpha = float(conformal.get("alpha", 0.05) or 0.05)
    scope = _resolve_scope(None, manifest_payload)
    escalation_mode = _mode_for_scope(scope, manifest_payload)

    items: List[Dict[str, Any]] = []
    for d in decisions:
        score = d.get("supersession_score")
        if score is None:
            continue
        if not include_all_scored and not d.get("needs_review"):
            continue
        rec: Dict[str, Any] = {
            "id": str(d.get("entry_id", "")),
            "risk_score": round(float(score), 6),
            "still_valid": None,
            "current_action": str(d.get("action", "")),
            "relation": d.get("relation"),
            "needs_review": bool(d.get("needs_review", False)),
            "reason": str(d.get("reason", "")),
        }
        if scope == "hybrid_alpha_split":
            rec.update(
                {
                    "cluster_id": d.get("calibration_group"),
                    "s1_risk_score": (
                        round(float(d["s1_risk_score"]), 6)
                        if d.get("s1_risk_score") is not None
                        else rec["risk_score"]
                    ),
                    "s2_risk_score": (
                        round(float(d["s2_risk_score"]), 6)
                        if d.get("s2_risk_score") is not None
                        else 1.0
                    ),
                    "s1_clear_keep": bool(d.get("s1_clear_keep", False)),
                    "s1_guard": False,
                    "s2_archive_candidate": bool(d.get("s2_archive_candidate", False)),
                }
            )
        items.append(rec)
    out: Dict[str, Any] = {
        "schema_version": "2",
        "kind": "memory_calibration_review_template",
        "calibration_scope": scope,
        "escalation_mode": escalation_mode,
        "alpha": alpha,
        "scoring_spec_hash": scoring_hash,
        "instructions": (
            "各レコードの still_valid を true（残すべき有効な記憶）または false（新しい版に置き換わった古い版）"
            "に書き換えてから、sys1-memory calibrate --records <このファイル> --out calibration.json --apply を実行してください。"
        ),
        "n_min_required": n_min(alpha),
        "records": items,
    }
    if scope == "hybrid_alpha_split":
        out["alpha_s1"] = alpha / 2.0
        out["alpha_s2"] = alpha - alpha / 2.0
        out["n_min_s2_required"] = n_min(alpha / 2.0)
    return out


def _parse_bool_label(raw: Any) -> Optional[bool]:
    """still_valid / is_stale / label から bool へ変換する（未記入は None）。"""
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        tok = raw.strip().lower()
        if tok in ("true", "yes", "keep", "valid", "still_valid", "1"):
            return True
        if tok in ("false", "no", "archive", "stale", "superseded", "0"):
            return False
    return None


def _resolve_records(
    *,
    manifest_payload: Optional[Dict[str, Any]],
    labels: Optional[Sequence[Dict[str, Any]]],
    labels_path: Optional[str | Path],
    records: Optional[Sequence[Dict[str, Any]]],
    records_path: Optional[str | Path],
) -> Tuple[List[Dict[str, Any]], int]:
    """入力ソースから検証済みレコードと未記入件数を抽出する。"""
    score_by_id: Dict[str, float] = {}
    meta_by_id: Dict[str, Dict[str, Any]] = {}
    for d in _manifest_decisions(manifest_payload):
        eid = str(d.get("entry_id", "")).strip()
        if not eid:
            continue
        if d.get("supersession_score") is not None:
            try:
                score_by_id[eid] = float(d["supersession_score"])
            except (TypeError, ValueError):
                pass
        meta: Dict[str, Any] = {}
        for key in ("cluster_id", "split", "s1_risk_score", "s2_risk_score",
                    "s1_clear_keep", "s1_guard", "s2_archive_candidate"):
            val = d.get("calibration_group") if key == "cluster_id" else d.get(key)
            if val is not None:
                meta[key] = val
        meta_by_id[eid] = meta

    raw_items: List[Dict[str, Any]] = []
    if records is not None:
        raw_items.extend(x for x in records if isinstance(x, dict))
    if records_path is not None and str(records_path).strip():
        raw_items.extend(_load_json_or_jsonl_records(Path(records_path)))
    if labels is not None:
        raw_items.extend(x for x in labels if isinstance(x, dict))
    if labels_path is not None and str(labels_path).strip():
        raw_items.extend(_load_json_or_jsonl_records(Path(labels_path)))

    normalized: List[Dict[str, Any]] = []
    skipped_unlabeled = 0
    seen_ids: Dict[str, int] = {}
    for idx, item in enumerate(raw_items):
        eid = str(item.get("id") or item.get("entry_id") or f"rec_{idx + 1:04d}").strip()
        sv: Optional[bool] = None
        if "still_valid" in item:
            sv = _parse_bool_label(item.get("still_valid"))
        elif "unsafe" in item:
            sv = _parse_bool_label(item.get("unsafe"))
        elif "is_stale" in item:
            stale_val = _parse_bool_label(item.get("is_stale"))
            sv = (not stale_val) if stale_val is not None else None
        elif "label" in item:
            sv = _parse_bool_label(item.get("label"))

        if sv is None:
            skipped_unlabeled += 1
            continue

        raw_score = item.get("risk_score")
        if raw_score is None:
            raw_score = item.get("supersession_score")
        if raw_score is None:
            raw_score = item.get("score")
        if raw_score is None and eid in score_by_id:
            raw_score = score_by_id[eid]
        if raw_score is None:
            raise ValueError(
                f"Calibration record '{eid}' is missing risk_score (and was not found in manifest)"
            )
        try:
            score_f = float(raw_score)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Calibration record '{eid}' has non-numeric risk_score: {raw_score!r}") from exc
        if not math.isfinite(score_f) or not (0.0 <= score_f <= 1.0):
            raise ValueError(f"Calibration record '{eid}' risk_score out of [0,1]: {score_f}")

        rec: Dict[str, Any] = {"id": eid, "risk_score": round(score_f, 6), "still_valid": bool(sv)}
        meta = meta_by_id.get(eid, {})
        for key in _OPTIONAL_RECORD_FIELDS:
            val = item.get(key)
            if val is None:
                val = meta.get(key)
            if val is None and key == "cluster_id":
                val = item.get("calibration_group")
            if val is not None:
                if key in ("s1_risk_score", "s2_risk_score"):
                    try:
                        fval = float(val)
                    except (TypeError, ValueError):
                        fval = None
                    if fval is not None and math.isfinite(fval) and 0.0 <= fval <= 1.0:
                        rec[key] = round(fval, 6)
                elif key in ("s1_clear_keep", "s1_guard", "s2_archive_candidate"):
                    rec[key] = bool(val)
                else:
                    rec[key] = str(val)
        if eid in seen_ids:
            normalized[seen_ids[eid]] = rec
        else:
            seen_ids[eid] = len(normalized)
            normalized.append(rec)
    return normalized, skipped_unlabeled


def _assign_split(records: List[Dict[str, Any]], split_seed: int) -> None:
    """cluster_id 単位で Cal_1 / Cal_2 を決定論的に層化二等分する。"""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for rec in records:
        group = str(rec.get("cluster_id") or rec["id"])
        groups.setdefault(group, []).append(rec)
    ordered = sorted(
        groups.keys(),
        key=lambda g: hashlib.sha256(f"{int(split_seed)}|{g}".encode("utf-8")).hexdigest(),
    )
    assign = {g: ("cal_1" if i % 2 == 0 else "cal_2") for i, g in enumerate(ordered)}
    for rec in records:
        if rec.get("split") not in ("cal_1", "cal_2"):
            rec["split"] = assign[str(rec.get("cluster_id") or rec["id"])]


def calibrate_memory_gate(
    *,
    manifest: Optional[Dict[str, Any]] = None,
    manifest_path: Optional[str | Path] = None,
    labels: Optional[Sequence[Dict[str, Any]]] = None,
    labels_path: Optional[str | Path] = None,
    records: Optional[Sequence[Dict[str, Any]]] = None,
    records_path: Optional[str | Path] = None,
    alpha: float = 0.05,
    max_archive_risk: float = DEFAULT_MAX_ARCHIVE_RISK,
    scoring_spec_hash: Optional[str] = None,
    decider_model: str = "",
    policy: str = DEFAULT_POLICY_V090,
    cluster_linkage: str = "complete",
    relation_probe_symmetric: bool = True,
    out_path: Optional[str | Path] = None,
    apply: bool = False,
    calibration_scope: Optional[str] = None,
    alpha_s1: Optional[float] = None,
    alpha_s2: Optional[float] = None,
    split_seed: int = 0,
    channel: str = "mcp",
) -> Dict[str, Any]:
    """確認済みラベルから校正 JSON（schema v2）を生成・検証する。"""
    if not (0.0 < float(alpha) < 1.0) or not math.isfinite(float(alpha)):
        raise ValueError(f"alpha must be in (0, 1), got {alpha!r}")
    if not (0.0 <= float(max_archive_risk) <= 1.0) or not math.isfinite(float(max_archive_risk)):
        raise ValueError(f"max_archive_risk must be in [0, 1], got {max_archive_risk!r}")

    manifest_payload = _load_manifest_payload(manifest=manifest, manifest_path=manifest_path)
    scope = _resolve_scope(calibration_scope, manifest_payload)
    escalation_mode = _mode_for_scope(scope, manifest_payload)
    stats = _manifest_stats(manifest_payload)
    manifest_conf = stats.get("conformal") if isinstance(stats.get("conformal"), dict) else {}

    resolved_records, skipped_unlabeled = _resolve_records(
        manifest_payload=manifest_payload,
        labels=labels,
        labels_path=labels_path,
        records=records,
        records_path=records_path,
    )

    spec_hash = (scoring_spec_hash or "").strip()
    if not spec_hash and isinstance(manifest_conf, dict) and manifest_conf.get("scoring_spec_hash"):
        spec_hash = str(manifest_conf["scoring_spec_hash"]).strip()
    if not spec_hash and records_path is not None and str(records_path).strip():
        p_rec = Path(records_path)
        if p_rec.is_file():
            try:
                raw_obj = json.loads(p_rec.read_text(encoding="utf-8"))
                if isinstance(raw_obj, dict) and raw_obj.get("scoring_spec_hash"):
                    spec_hash = str(raw_obj["scoring_spec_hash"]).strip()
            except json.JSONDecodeError:
                pass
    if not spec_hash:
        spec_hash = compute_scoring_spec_hash(
            curation_policy_mode="conditional_v090",
            policy=policy,
            decider_model=decider_model,
            cluster_linkage=cluster_linkage,
            relation_probe_symmetric=relation_probe_symmetric,
        )

    n_req = n_min(float(alpha))
    n_cal = len(resolved_records)
    samples_needed = max(0, n_req - n_cal)
    calibrated = False
    admissible = False
    raw_lambda: Optional[float] = None
    effective_lambda: Optional[float] = None
    safety_floor_clamped = False
    empirical_risk: Optional[float] = None
    coverage_cal: Optional[float] = None
    reason = "insufficient_calibration"
    branch2_disabled = False
    n_cal_s1: Optional[int] = None
    n_cal_s2_held: Optional[int] = None
    raw_lambda_s1: Optional[float] = None
    raw_lambda_s2: Optional[float] = None
    effective_lambda_s1: Optional[float] = None
    effective_lambda_s2: Optional[float] = None
    alpha_s1_eff: Optional[float] = None
    alpha_s2_eff: Optional[float] = None

    if scope == "hybrid_alpha_split":
        a1 = float(alpha) / 2.0 if alpha_s1 is None else float(alpha_s1)
        a2 = float(alpha) - a1 if alpha_s2 is None else float(alpha_s2)
        if not (0.0 < a1 < 1.0 and 0.0 < a2 < 1.0 and a1 + a2 <= float(alpha) + 1e-12):
            raise ValueError("alpha_s1/alpha_s2 must be in (0,1) and satisfy alpha_s1 + alpha_s2 <= alpha")
        alpha_s1_eff, alpha_s2_eff = a1, a2
        _assign_split(resolved_records, split_seed)
        cal1 = [r for r in resolved_records if r.get("split") == "cal_1"]
        cal2 = [r for r in resolved_records if r.get("split") == "cal_2"]
        n_cal_s1 = len(cal1)
        req1 = n_min(a1)
        req2 = n_min(a2)
        if n_cal_s1 < req1:
            samples_needed = req1 - n_cal_s1
            reason = "insufficient_calibration"
        else:
            miss_s1 = False
            for rec in cal1:
                if "s1_risk_score" not in rec or "still_valid" not in rec:
                    miss_s1 = True
                    break
            if miss_s1:
                raise ValueError("hybrid_alpha_split requires s1_risk_score and still_valid on cal_1 records")
            try:
                thr1 = fit_conformal_threshold(
                    [float(r["s1_risk_score"]) for r in cal1],
                    [bool(r["still_valid"]) for r in cal1],
                    a1,
                )
            except InsufficientCalibrationError:
                reason = "insufficient_calibration"
                thr1 = None
            if thr1 is not None and not thr1.admissible:
                reason = "inadmissible_threshold"
                thr1 = None
            if thr1 is not None:
                raw_lambda_s1 = float(thr1.lam) if math.isfinite(thr1.lam) else None
                lam1_eff = min(float(thr1.lam), float(max_archive_risk))
                effective_lambda_s1 = lam1_eff
                h_records: List[Dict[str, Any]] = []
                for rec in cal2:
                    if "s1_risk_score" not in rec or "s2_risk_score" not in rec:
                        raise ValueError(
                            "hybrid_alpha_split requires s1_risk_score and s2_risk_score on cal_2 records"
                        )
                    r1 = float(rec["s1_risk_score"])
                    if bool(rec.get("s1_guard", False)) or bool(rec.get("s1_clear_keep", False)):
                        continue
                    if r1 <= lam1_eff:
                        continue
                    h_records.append(rec)
                n_cal_s2_held = len(h_records)
                if n_cal_s2_held < req2:
                    branch2_disabled = True
                    samples_needed = req2 - n_cal_s2_held
                    reason = "insufficient_branch2_calibration"
                else:
                    scores2 = [
                        float(r["s2_risk_score"]) if bool(r.get("s2_archive_candidate", False)) else 1.0
                        for r in h_records
                    ]
                    unsafe2 = [bool(r["still_valid"]) for r in h_records]
                    try:
                        thr2 = fit_conformal_threshold(scores2, unsafe2, a2)
                    except InsufficientCalibrationError:
                        branch2_disabled = True
                        reason = "insufficient_branch2_calibration"
                        thr2 = None
                    else:
                        if thr2 is None or not thr2.admissible:
                            branch2_disabled = True
                            reason = "inadmissible_threshold"
                            thr2 = None
                    if thr2 is not None:
                        raw_lambda_s2 = float(thr2.lam) if math.isfinite(thr2.lam) else None
                        effective_lambda_s2 = min(float(thr2.lam), float(max_archive_risk))
                        calibrated = True
                        admissible = True
                        reason = "ok"
                        raw_lambda = raw_lambda_s1
                        effective_lambda = effective_lambda_s1
                        safety_floor_clamped = bool(
                            (raw_lambda_s1 is not None and effective_lambda_s1 is not None and effective_lambda_s1 < raw_lambda_s1)
                            or (raw_lambda_s2 is not None and effective_lambda_s2 is not None and effective_lambda_s2 < raw_lambda_s2)
                        )
                        empirical_risk = round(float(thr1.empirical_risk), 6)
                        coverage_cal = round(float(thr1.coverage_cal), 6)
    else:
        if n_cal >= n_req:
            scores = [float(r["risk_score"]) for r in resolved_records]
            unsafe = [bool(r["still_valid"]) for r in resolved_records]
            try:
                thr = fit_conformal_threshold(scores, unsafe, float(alpha))
            except InsufficientCalibrationError:
                reason = "insufficient_calibration"
                thr = None
            if thr is not None:
                admissible = bool(thr.admissible)
                if admissible:
                    calibrated = True
                    reason = "ok"
                    raw_lambda = float(thr.lam) if math.isfinite(thr.lam) else None
                    effective_lambda = (
                        min(float(thr.lam), float(max_archive_risk))
                        if math.isfinite(thr.lam)
                        else float(max_archive_risk)
                    )
                    safety_floor_clamped = (raw_lambda is None) or (effective_lambda < raw_lambda)
                    empirical_risk = round(float(thr.empirical_risk), 6)
                    coverage_cal = round(float(thr.coverage_cal), 6)
                else:
                    reason = "inadmissible_threshold"

    cal_doc: Dict[str, Any]
    if scope == "hybrid_alpha_split":
        cal_doc = {
            "schema_version": "2",
            "calibration_scope": scope,
            "escalation_mode": escalation_mode,
            "alpha": float(alpha),
            "alpha_s1": float(alpha_s1_eff if alpha_s1_eff is not None else alpha / 2.0),
            "alpha_s2": float(alpha_s2_eff if alpha_s2_eff is not None else alpha - alpha / 2.0),
            "routing_floor": float(max_archive_risk),
            "split_seed": int(split_seed),
            "scoring_spec_hash": spec_hash,
            "records": resolved_records,
        }
    else:
        clean_records = [
            {"id": r["id"], "risk_score": r["risk_score"], "still_valid": r["still_valid"]}
            for r in resolved_records
        ]
        cal_doc = {
            "schema_version": "2",
            "calibration_scope": scope,
            "escalation_mode": escalation_mode,
            "alpha": float(alpha),
            "scoring_spec_hash": spec_hash,
            "records": clean_records,
        }

    written = False
    out_name: Optional[str] = Path(out_path).name if out_path else None
    if apply:
        if not out_path:
            raise ValueError("out_path is required when apply=True (dry_run=False)")
        if calibrated:
            target = Path(out_path).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(json.dumps(cal_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(target)
            written = True
            out_name = target.name

    if not calibrated:
        if branch2_disabled:
            ux_summary = (
                f"⚠️ 分割校正の第2分岐（保留集合）の確認データが不足または不成立のため、校正を確定できません"
                f"（第2分岐の保留データが {n_cal_s2_held or 0} 件 / 必要 {n_min(float(alpha_s2_eff or alpha / 2.0))} 件、"
                f"あと {samples_needed} 件必要です）。ファイルは書き込んでいません。"
            )
            next_hint = (
                "Cal_2 の保留データを追加するか、split を使わず E2E 単一校正（hybrid_e2e_single）を検討してください。"
            )
        elif reason == "insufficient_calibration":
            ux_summary = (
                f"⚠️ 確認データが不足しているため校正を確定できません（現在 {n_cal} 件 / 必要 {n_req} 件、"
                f"あと {samples_needed} 件必要です）。ファイルは書き込んでいません。"
            )
            next_hint = (
                f"確認データをあと {samples_needed} 件追加し、"
                + (
                    "再度 `sys1 memory calibrate` を実行してください。"
                    if channel == "cli"
                    else "再度 memory_calibrate を実行してください。"
                )
            )
        else:
            ux_summary = (
                f"⚠️ 現在の確認データ（{n_cal} 件）では安全基準を満たす自動アーカイブ閾値が見つかりませんでした。"
                "安全のためファイルは書き込まず、L0 保留運用のまま維持します。"
            )
            next_hint = (
                "真の改訂（still_valid=false）と残すべき記憶（still_valid=true）のラベルを見直すか、"
                "確認データを追加してから再校正してください。"
            )
    elif written:
        ux_summary = (
            f"✅ 記憶整理の校正ファイルを {out_name} へ保存しました（確認データ {n_cal} 件 / "
            f"実効しきい値 {effective_lambda:.2f}、安全床 {float(max_archive_risk):.2f} 適用、scope={scope}）。"
            + (
                "これで `sys1 memory curate --calibration` で L1 運用を開始できます。"
                if channel == "cli"
                else "これで curate_memory の calibration_path に渡して L1 運用を開始できます。"
            )
        )
        next_hint = (
            f"`sys1 memory curate --dir <dir> --calibration {out_name}` で 4 区分プレビューを確認してから適用してください。"
            if channel == "cli"
            else (
                f"curate_memory(directory=..., calibration_path='{out_name}', dry_run=true) で"
                "4 区分プレビューを確認してから適用してください。"
            )
        )
    else:
        ux_summary = (
            f"📝 記憶整理の校正プレビューが完了しました（確認データ {n_cal} 件 / 必要 {n_req} 件充足、"
            f"実効しきい値 {effective_lambda:.2f}、scope={scope}、まだファイルは保存していません）。"
            + (
                "問題なければ `--apply` と `--out` を指定して保存してください。"
                if channel == "cli"
                else "問題なければ dry_run=false と out_path を指定して保存してください。"
            )
        )
        next_hint = (
            "内容を確認し、問題なければ `--out memory_calibration.json --apply` で保存してください。"
            if channel == "cli"
            else (
                "ユーザーへ件数と実効しきい値を提示し、問題なければ out_path（例: 'memory_calibration.json'）と "
                "dry_run=false で保存してください。"
            )
        )

    return {
        "dry_run": not bool(apply),
        "written": written,
        "calibrated": calibrated,
        "admissible": admissible,
        "reason": reason,
        "calibration_scope": scope,
        "escalation_mode": escalation_mode,
        "alpha": float(alpha),
        "alpha_s1": alpha_s1_eff,
        "alpha_s2": alpha_s2_eff,
        "n_cal": n_cal,
        "n_min_required": n_req,
        "samples_needed": samples_needed,
        "skipped_unlabeled": skipped_unlabeled,
        "threshold_lambda": round(raw_lambda, 6) if raw_lambda is not None else None,
        "threshold_lambda_s1": round(raw_lambda_s1, 6) if raw_lambda_s1 is not None else None,
        "threshold_lambda_s2": round(raw_lambda_s2, 6) if raw_lambda_s2 is not None else None,
        "effective_threshold_lambda_s1": (
            round(effective_lambda_s1, 6) if effective_lambda_s1 is not None else None
        ),
        "effective_threshold_lambda_s2": (
            round(effective_lambda_s2, 6) if effective_lambda_s2 is not None else None
        ),
        "max_archive_risk": float(max_archive_risk),
        "effective_threshold_lambda": round(effective_lambda, 6) if effective_lambda is not None else None,
        "safety_floor_clamped": safety_floor_clamped,
        "empirical_calibration_risk": empirical_risk,
        "coverage_calibration": coverage_cal,
        "scoring_spec_hash": spec_hash,
        "scope_hash_consistent": bool(bool(spec_hash) and (manifest_payload is None or bool(spec_hash))),
        "n_cal_s1": n_cal_s1,
        "n_cal_s2_held": n_cal_s2_held,
        "branch2_disabled": branch2_disabled,
        "out_path": out_name,
        "ux_summary": ux_summary,
        "next_step_hint": next_hint,
    }
