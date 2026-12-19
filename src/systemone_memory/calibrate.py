# -*- coding: utf-8 -*-
"""条件付き記憶キュレーション用の校正ファイル作成・確認シート生成（v0.9.1）。

未校正（L0）プレビューのマニフェストから人間が確認しやすいラベル記入シートを出力し、
確認済みラベル（または ``{id, risk_score, still_valid}`` レコード）から
``scoring_spec_hash`` 自動刻印付きの校正 JSON（``schema_version="1"``）を作成する。

外部依存ゼロ（Python 3.10+ 標準ライブラリのみ）。既定は ``dry_run=True``（非破壊プレビュー）。
"""

from __future__ import annotations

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
    DEFAULT_MAX_ARCHIVE_RISK,
    DEFAULT_POLICY_V090,
    compute_scoring_spec_hash,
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


def extract_review_template(
    manifest_payload: Dict[str, Any],
    *,
    include_all_scored: bool = True,
) -> Dict[str, Any]:
    """``curate_memory`` のプレビュー結果から人間確認用のラベル記入シートを抽出する。

    ``still_valid`` は初期値 ``None`` として出力され、利用者は
    「残すべき記憶なら ``true``、より新しい版に置き換わった古い版なら ``false``」
    を埋めるだけで ``calibrate_memory_gate`` へ渡せる。
    """
    inner = manifest_payload.get("manifest", manifest_payload)
    decisions = inner.get("decisions", []) if isinstance(inner, dict) else []
    stats = manifest_payload.get("stats", {}) if isinstance(manifest_payload, dict) else {}
    conformal = stats.get("conformal", {}) if isinstance(stats, dict) else {}
    scoring_hash = str(conformal.get("scoring_spec_hash") or "")
    alpha = float(conformal.get("alpha", 0.05) or 0.05)

    items: List[Dict[str, Any]] = []
    for d in decisions:
        if not isinstance(d, dict):
            continue
        score = d.get("supersession_score")
        if score is None:
            continue
        if not include_all_scored and not d.get("needs_review"):
            continue
        items.append(
            {
                "id": str(d.get("entry_id", "")),
                "risk_score": round(float(score), 6),
                "still_valid": None,
                "current_action": str(d.get("action", "")),
                "relation": d.get("relation"),
                "needs_review": bool(d.get("needs_review", False)),
                "reason": str(d.get("reason", "")),
            }
        )
    return {
        "schema_version": "1",
        "kind": "memory_calibration_review_template",
        "alpha": alpha,
        "scoring_spec_hash": scoring_hash,
        "instructions": (
            "各レコードの still_valid を true（残すべき有効な記憶）または false（新しい版に置き換わった古い版）"
            "に書き換えてから、sys1-memory calibrate --records <このファイル> --out calibration.json --apply を実行してください。"
        ),
        "n_min_required": n_min(alpha),
        "records": items,
    }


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
    """入力ソースから検証済み ``[{id, risk_score, still_valid}]`` と未記入件数を抽出する。"""
    score_by_id: Dict[str, float] = {}
    if manifest_payload is not None:
        inner = manifest_payload.get("manifest", manifest_payload)
        decisions = inner.get("decisions", []) if isinstance(inner, dict) else []
        for d in decisions:
            if isinstance(d, dict) and d.get("supersession_score") is not None:
                eid = str(d.get("entry_id", "")).strip()
                if eid:
                    score_by_id[eid] = float(d["supersession_score"])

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

        rec = {"id": eid, "risk_score": round(score_f, 6), "still_valid": bool(sv)}
        if eid in seen_ids:
            normalized[seen_ids[eid]] = rec
        else:
            seen_ids[eid] = len(normalized)
            normalized.append(rec)
    return normalized, skipped_unlabeled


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
) -> Dict[str, Any]:
    """確認済みラベルから条件付き記憶キュレーション用の校正 JSON を生成・検証する。

    既定は ``apply=False``（dry-run プレビュー）。``n_cal < n_min(alpha)`` または
    閾値不成立時は fail-closed でファイルを書かずに不足件数を平易に返す。
    """
    if not (0.0 < float(alpha) < 1.0) or not math.isfinite(float(alpha)):
        raise ValueError(f"alpha must be in (0, 1), got {alpha!r}")
    if not (0.0 <= float(max_archive_risk) <= 1.0) or not math.isfinite(float(max_archive_risk)):
        raise ValueError(f"max_archive_risk must be in [0, 1], got {max_archive_risk!r}")

    manifest_payload = _load_manifest_payload(manifest=manifest, manifest_path=manifest_path)
    resolved_records, skipped_unlabeled = _resolve_records(
        manifest_payload=manifest_payload,
        labels=labels,
        labels_path=labels_path,
        records=records,
        records_path=records_path,
    )

    spec_hash = (scoring_spec_hash or "").strip()
    if not spec_hash and manifest_payload is not None:
        st = manifest_payload.get("stats", {})
        if isinstance(st, dict):
            conf = st.get("conformal", {})
            if isinstance(conf, dict) and conf.get("scoring_spec_hash"):
                spec_hash = str(conf["scoring_spec_hash"]).strip()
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

    if n_cal >= n_req:
        scores = [float(r["risk_score"]) for r in resolved_records]
        unsafe = [bool(r["still_valid"]) for r in resolved_records]
        try:
            thr = fit_conformal_threshold(scores, unsafe, float(alpha))
        except InsufficientCalibrationError:
            reason = "insufficient_calibration"
        else:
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

    cal_doc: Dict[str, Any] = {
        "schema_version": "1",
        "alpha": float(alpha),
        "scoring_spec_hash": spec_hash,
        "records": resolved_records,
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
        if reason == "insufficient_calibration":
            ux_summary = (
                f"⚠️ 確認データが不足しているため校正を確定できません（現在 {n_cal} 件 / 必要 {n_req} 件、"
                f"あと {samples_needed} 件必要です）。ファイルは書き込んでいません。"
            )
            next_hint = (
                f"curate_memory のプレビュー結果から確認データをあと {samples_needed} 件追加し、"
                "再度 memory_calibrate（または sys1-memory calibrate）を実行してください。"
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
            f"実効しきい値 {effective_lambda:.2f}、安全床 {float(max_archive_risk):.2f} 適用）。"
            "これで curate_memory / sys1-memory curate に --calibration を渡して L1 運用を開始できます。"
        )
        next_hint = (
            f"curate_memory(directory=..., calibration_path='{out_name}', dry_run=true) で"
            "4 区分プレビューを確認してから適用してください。"
        )
    else:
        ux_summary = (
            f"📝 記憶整理の校正プレビューが完了しました（確認データ {n_cal} 件 / 必要 {n_req} 件充足、"
            f"実効しきい値 {effective_lambda:.2f}、まだファイルは保存していません）。"
            "問題なければ dry_run=false（CLI は --apply）と out_path を指定して保存してください。"
        )
        next_hint = (
            "ユーザーへ件数と実効しきい値を提示し、問題なければ out_path（例: 'memory_calibration.json'）と "
            "dry_run=false で保存してください。"
        )

    return {
        "dry_run": not bool(apply),
        "written": written,
        "calibrated": calibrated,
        "admissible": admissible,
        "reason": reason,
        "alpha": float(alpha),
        "n_cal": n_cal,
        "n_min_required": n_req,
        "samples_needed": samples_needed,
        "skipped_unlabeled": skipped_unlabeled,
        "threshold_lambda": round(raw_lambda, 6) if raw_lambda is not None else None,
        "max_archive_risk": float(max_archive_risk),
        "effective_threshold_lambda": round(effective_lambda, 6) if effective_lambda is not None else None,
        "safety_floor_clamped": safety_floor_clamped,
        "empirical_calibration_risk": empirical_risk,
        "coverage_calibration": coverage_cal,
        "scoring_spec_hash": spec_hash,
        "out_path": out_name,
        "ux_summary": ux_summary,
        "next_step_hint": next_hint,
    }
