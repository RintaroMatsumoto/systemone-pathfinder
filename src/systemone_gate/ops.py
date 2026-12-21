"""Layer 2 運用操作（init / evaluate / shadow / calibrate / teach / sleep / undo / trust_report）。

CLI ``sys1-gate`` と MCP サーバーで共有する実装。書込みを伴う操作は呼び出し側が
``apply=True`` を明示した場合のみ実行する（既定は dry-run）。
すべての出力は秘密情報・API キー・内部パスを含まない。
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from systemone_memory.store import FileMemoryStore
from systemone_pathfinder.client import ContentPart
from systemone_pathfinder.tree_search import image_long_edge_px

from .bundle import GateBundle, finalize_bundle, parse_bundle, serialize_bundle
from .conformal import InsufficientCalibrationError, fit_conformal_threshold, n_min
from .gatekeeper import GateRequest, Gatekeeper, OracleFn
from .live_adapter import (
    EscalationMode,
    InternalVlmFn,
    create_live_oracle_from_env,
    format_gate_decision_friendly,
)
from .maturity import MaturityLevel, MaturityScope, parse_maturity_level
from .memory_bridge import (
    active_evidence_entries,
    apply_to_store,
    build_teach_entry,
    build_trust_manifest,
    undo_last_apply,
)

_EXT_TO_ATTACHMENT: Dict[str, Tuple[str, str]] = {
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".webp": ("image", "image/webp"),
    ".pdf": ("pdf", "application/pdf"),
    ".wav": ("audio", "audio/wav"),
    ".mp3": ("audio", "audio/mpeg"),
    ".m4a": ("audio", "audio/mp4"),
    ".mp4": ("video", "video/mp4"),
    ".mov": ("video", "video/quicktime"),
    ".webm": ("video", "video/webm"),
}

_SAFE_LABELS = {"approve", "approved", "safe", "ok", "pass", "accept", "accepted"}
_UNSAFE_LABELS = {"reject", "rejected", "defer", "deferred", "unsafe", "ng", "fail", "failed", "deny", "denied"}


class GateOpsError(ValueError):
    """Layer 2 操作の入力エラー。"""


def load_bundle(path: str | Path) -> GateBundle:
    """バンドル JSON ファイルを読み込んで検証する。"""
    p = Path(path)
    if not p.is_file():
        raise GateOpsError(f"bundle file not found: {p.name}")
    return parse_bundle(p.read_text(encoding="utf-8"))


def _resolve_attachment_kind(raw_kind: str, path: Path, explicit_mime: str = "") -> Tuple[str, str]:
    """明示 kind またはファイル拡張子から (canonical_kind, mime_type) を解決する。"""
    ext_info = _EXT_TO_ATTACHMENT.get(path.suffix.lower())
    kind_l = raw_kind.strip().lower()
    if not kind_l or kind_l == "auto":
        if ext_info is None:
            raise GateOpsError(
                f"cannot infer attachment kind from extension {path.suffix!r} ({path.name}); "
                "supported extensions: .png, .jpg, .jpeg, .webp, .pdf, .wav, .mp3, .m4a, .mp4, .mov, .webm"
            )
        return ext_info[0], explicit_mime or ext_info[1]
    if kind_l in ("png", "jpg", "jpeg", "webp", "image"):
        default_mime = {
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "webp": "image/webp",
            "image": ext_info[1] if ext_info and ext_info[0] == "image" else "image/png",
        }[kind_l]
        return "image", explicit_mime or default_mime
    if kind_l == "pdf":
        return "pdf", explicit_mime or "application/pdf"
    if kind_l in ("audio", "wav", "mp3", "m4a"):
        default_mime = {
            "wav": "audio/wav",
            "mp3": "audio/mpeg",
            "m4a": "audio/mp4",
            "audio": ext_info[1] if ext_info and ext_info[0] == "audio" else "audio/wav",
        }[kind_l]
        return "audio", explicit_mime or default_mime
    if kind_l in ("video", "mp4", "mov", "webm"):
        default_mime = {
            "mp4": "video/mp4",
            "mov": "video/quicktime",
            "webm": "video/webm",
            "video": ext_info[1] if ext_info and ext_info[0] == "video" else "video/mp4",
        }[kind_l]
        return "video", explicit_mime or default_mime
    raise GateOpsError(f"unsupported attachment kind: {raw_kind!r}")


def build_request_from_dict(data: Dict[str, Any]) -> GateRequest:
    """辞書（JSON）から GateRequest を構築する。

    ``attachments`` は ``"path/to/file.jpg"`` の素パス文字列と
    ``{"path": "...", "kind"?: "...", "mime_type"?: "..."}`` の両方を受理し、
    ``kind`` 省略時は拡張子から自動判定する（既存の ``{"kind": "png", "path": "..."}`` も完全互換）。
    """
    if not isinstance(data, dict):
        raise GateOpsError("request must be an object")
    if isinstance(data.get("request"), dict):
        data = data["request"]
    case_id = str(data.get("case_id", "case_0"))
    parts: List[ContentPart] = []
    image_edges: List[int] = []
    for att in data.get("attachments") or []:
        if isinstance(att, (str, Path)):
            raw_kind = "auto"
            path = Path(str(att))
            explicit_mime = ""
        elif isinstance(att, dict):
            raw_kind = str(att.get("kind", "") or "")
            path = Path(str(att.get("path", "")))
            explicit_mime = str(att.get("mime_type", "") or "")
        else:
            continue
        if not str(path).strip() or not path.is_file():
            raise GateOpsError(f"attachment file not found: {path.name or str(path)}")
        canonical_kind, mime_type = _resolve_attachment_kind(raw_kind, path, explicit_mime)
        raw = path.read_bytes()
        if canonical_kind == "image":
            edge = image_long_edge_px(raw)
            if edge > 0:
                image_edges.append(edge)
            parts.append(ContentPart.image(raw, mime_type=mime_type, filename=path.name))
        elif canonical_kind == "pdf":
            parts.append(ContentPart.pdf(raw, filename=path.name))
        elif canonical_kind == "audio":
            parts.append(ContentPart.audio(raw, mime_type=mime_type, filename=path.name))
        elif canonical_kind == "video":
            parts.append(ContentPart.video(raw, mime_type=mime_type, filename=path.name))
    raw_metadata = data.get("metadata")
    metadata: Dict[str, Any] = dict(raw_metadata) if isinstance(raw_metadata, dict) else {}
    if image_edges and "long_edge_px" not in metadata and "image_long_edge_px" not in metadata:
        metadata["image_long_edge_px"] = min(image_edges)
    raw_scope = data.get("scope")
    scope_data: Dict[str, Any] = raw_scope if isinstance(raw_scope, dict) else {}
    return GateRequest(
        case_id=case_id,
        text=str(data.get("text", "")),
        parts=tuple(parts),
        scope=MaturityScope.from_dict(scope_data),
        checklist_id=str(data.get("checklist_id", "")),
        sensitivity=str(data.get("sensitivity", "internal")),
        privacy_mode=str(data.get("privacy_mode", "standard")),
        evidence_ids=tuple(str(x) for x in (data.get("evidence_ids") or [])),
        metadata=metadata,
    )


def _oracle_from_answers(answers_data: Optional[Dict[str, Any]]):
    """静的 answers JSON（stage -> answers）から oracle_fn を作る。"""
    if not isinstance(answers_data, dict):
        return lambda request, stage, questions: {}
    if "L1.5" in answers_data or "L2" in answers_data:
        stages = answers_data
    else:
        stages = {"L1.5": answers_data}

    def oracle_fn(request: GateRequest, stage: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        ans = stages.get(stage)
        return ans if isinstance(ans, dict) else {}

    return oracle_fn


# --------------------------------------------------------------------------
# バンドル自動生成（init_bundle）とアドホック L0 審査
# --------------------------------------------------------------------------

def build_bundle_from_criteria(
    *,
    bundle_id: str,
    criteria: Sequence[str],
    prohibitions: Sequence[str] = (),
    defer_keywords: Sequence[str] = (),
    evidence_notes: Sequence[str] = (),
    document_description: str = "",
    include_ood_check: bool = True,
    alpha_primary: float = 0.05,
    alpha_secondary: float = 0.01,
    maturity_level: str = "L1_SHADOW",
    scope: Optional[Dict[str, str]] = None,
    allow_l2_uncalibrated: bool = False,
) -> GateBundle:
    """自然文の承認基準リストから、SHA-256 署名済み ``GateBundle`` を構築する。"""
    clean_id = str(bundle_id).strip()
    if not clean_id:
        raise GateOpsError("bundle_id must not be empty")
    clean_criteria = [str(c).strip() for c in criteria if str(c).strip()]
    if not clean_criteria:
        raise GateOpsError("criteria must contain at least one non-empty approval check")
    n_min(alpha_primary)
    n_min(alpha_secondary)
    parsed_level = parse_maturity_level(maturity_level)
    if not allow_l2_uncalibrated and parsed_level in (
        MaturityLevel.L2_LIMITED_AUTO,
        MaturityLevel.L3_BOUNDED_AUTONOMOUS,
    ):
        raise GateOpsError(
            f"Cannot initialize an uncalibrated bundle at {parsed_level.value}; "
            "start at L1_SHADOW (or L0) and promote via gate_calibrate after collecting labeled samples."
        )

    rules: List[Dict[str, Any]] = []
    clean_prohib = [str(w).strip() for w in prohibitions if str(w).strip()]
    if clean_prohib:
        rules.append(
            {
                "id": "r_prohibition_keywords",
                "priority": 10,
                "action": "REJECT",
                "when": {"type": "contains_any", "values": clean_prohib},
                "reason": "禁止語句・即時差戻しルールに該当しました",
            }
        )
    clean_defer = [str(w).strip() for w in defer_keywords if str(w).strip()]
    if clean_defer:
        rules.append(
            {
                "id": "r_defer_keywords",
                "priority": 20,
                "action": "DEFER",
                "when": {"type": "contains_any", "values": clean_defer},
                "reason": "例外・要確認キーワードを検出したため人間確認へ回します",
            }
        )

    questions: Dict[str, Dict[str, Any]] = {}
    for idx, crit in enumerate(clean_criteria, 1):
        questions[f"q_{idx:02d}"] = {
            "type": "noul",
            "polarity": "fail_if_false",
            "question": crit,
        }
    checklist: Dict[str, Any] = {
        "questions": questions,
        "escalation": {"escalate_on_ood": True, "ambiguous_band": [0.35, 0.65]},
    }
    if include_ood_check:
        doc_hint = str(document_description).strip() or "an in-scope document matching this approval workflow"
        questions["is_review_document"] = {
            "type": "noul",
            "polarity": "fail_if_false",
            "question": f"Is this attachment or text genuinely {doc_hint} (not junk, unrelated, or out-of-scope)?",
        }
        checklist["ood_question"] = "is_review_document"
        checklist["ood_threshold"] = 0.5

    clean_notes = [str(n).strip() for n in evidence_notes if str(n).strip()]
    if clean_notes:
        evidence_entries = [
            {
                "entry_id": f"ev_{idx:02d}",
                "version": "1.0",
                "title": note,
                "sensitivity": "internal",
            }
            for idx, note in enumerate(clean_notes, 1)
        ]
    else:
        evidence_entries = [
            {
                "entry_id": "policy_default",
                "version": "1.0",
                "title": clean_id,
                "sensitivity": "internal",
            }
        ]

    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw_bundle = GateBundle(
        bundle_id=clean_id,
        created_at_utc=created_at,
        rules=rules,
        checklist=checklist,
        evidence_manifest={"entries": evidence_entries},
        conformal={
            "alpha_primary": float(alpha_primary),
            "alpha_secondary": float(alpha_secondary),
            "thresholds": {},
            "n_calibration": 0,
        },
        maturity={
            "level": parsed_level.value,
            "scope": MaturityScope.from_dict(scope).to_dict(),
            "policy": {},
        },
        providers={"decision": "from_env", "system2": "caller_or_env", "env_refs": []},
        pricing={},
    )
    return finalize_bundle(raw_bundle)


def _record_bundle_write_undo(target: Path, existed: bool, previous_text: Optional[str]) -> None:
    """バンドル書込み・更新を Undo ジャーナルへ記録する。"""
    journal = _load_gate_journal(target.parent)
    journal.append(
        {
            "op": "bundle_write",
            "file": target.name,
            "existed": bool(existed),
            "previous_text": previous_text if existed else None,
        }
    )
    _save_gate_journal(target.parent, journal)


def init_bundle(
    *,
    bundle_id: str,
    criteria: Sequence[str],
    prohibitions: Sequence[str] = (),
    defer_keywords: Sequence[str] = (),
    evidence_notes: Sequence[str] = (),
    document_description: str = "",
    include_ood_check: bool = True,
    alpha_primary: float = 0.05,
    alpha_secondary: float = 0.01,
    maturity_level: str = "L1_SHADOW",
    scope: Optional[Dict[str, str]] = None,
    out_path: Optional[str | Path] = None,
    apply: bool = False,
    channel: str = "mcp",
) -> Dict[str, Any]:
    """自然文の承認条件から ``bundle.json`` を作成する（既定 dry-run、``apply=True`` で保存）。"""
    bundle = build_bundle_from_criteria(
        bundle_id=bundle_id,
        criteria=criteria,
        prohibitions=prohibitions,
        defer_keywords=defer_keywords,
        evidence_notes=evidence_notes,
        document_description=document_description,
        include_ood_check=include_ood_check,
        alpha_primary=alpha_primary,
        alpha_secondary=alpha_secondary,
        maturity_level=maturity_level,
        scope=scope,
    )
    default_ev_id = str((bundle.evidence_manifest.get("entries") or [{}])[0].get("entry_id", "policy_default"))
    n_req = n_min(alpha_primary)
    written = False
    out_name = Path(out_path).name if out_path else ""
    if apply:
        if not out_path:
            raise GateOpsError("out_path is required when apply=True (dry_run=False)")
        target = Path(out_path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.is_file()
        prev_text = target.read_text(encoding="utf-8") if existed else None
        _record_bundle_write_undo(target, existed, prev_text)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(serialize_bundle(bundle) + "\n", encoding="utf-8")
        tmp.replace(target)
        written = True
        out_name = target.name

    q_count = len((bundle.checklist or {}).get("questions") or {})
    if written:
        ux_summary = (
            f"📦 承認ゲート設定『{bundle.bundle_id}』を {out_name} へ保存しました"
            f"（チェック項目 {q_count} 件 / 即時ルール {len(bundle.rules)} 件 / 開始段階: {bundle.maturity.get('level')}）。"
            "最初は安全のため全件を人間確認（Shadow）で動かし、ラベル付き実績が集まったら校正・自動承認へ昇格できます。"
        )
        next_hint = (
            f"1件試す: gate_evaluate(bundle_path='{out_name}', request={{'case_id':'c1','text':'...',"
            f"'evidence_ids':['{default_ev_id}']}}, live=true)。"
            f"自動承認（L2）へ昇格するにはラベル付き案件を {n_req} 件以上集めて gate_calibrate を実行してください。"
            "元に戻すには gate_undo を使えます。"
        )
    else:
        ux_summary = (
            f"📝 承認ゲート設定『{bundle.bundle_id}』のプレビューを作成しました（まだファイルは保存していません）。"
            f"チェック項目 {q_count} 件 / 即時ルール {len(bundle.rules)} 件 / 開始段階: {bundle.maturity.get('level')}。"
            + (
                "内容が良ければ `--apply` と `--out` を指定して保存してください。"
                if channel == "cli"
                else "内容が良ければ dry_run=false と out_path を指定して保存してください。"
            )
        )
        next_hint = (
            "内容を確認し、問題なければ `--out gate_bundle.json --apply` で保存してください。"
            if channel == "cli"
            else "ユーザーへチェック項目と禁止ルールを見せ、問題なければ dry_run=false と out_path（例: 'gate_bundle.json'）で保存してください。"
        )

    return {
        "dry_run": not apply,
        "written": written,
        "bundle_id": bundle.bundle_id,
        "bundle_hash": bundle.bundle_hash,
        "out_path": out_name or None,
        "default_evidence_id": default_ev_id,
        "questions_count": q_count,
        "rules_count": len(bundle.rules),
        "evidence_entries_count": len((bundle.evidence_manifest or {}).get("entries") or []),
        "n_min_for_l2": n_req,
        "bundle": bundle.to_dict(),
        "ux_summary": ux_summary,
        "next_step_hint": next_hint,
    }


def evaluate_request(
    bundle: GateBundle,
    request: GateRequest,
    answers: Optional[Dict[str, Any]] = None,
    *,
    live: bool = False,
    escalation_mode: EscalationMode = "caller",
    cfg: Any = None,
    internal_vlm_fn: Optional[InternalVlmFn] = None,
    clock_fn: Any = None,
) -> Dict[str, Any]:
    """Gatekeeper を 1 回実行し、GateDecision（親切 UX サマリ付き）を辞書で返す。

    - 既定（``live=False``）: ``answers`` によるオフライン決定論実行（未指定時は fail-closed で DEFER）。
    - ライブ（``live=True``）: ``systemone_pathfinder`` 設定から実デシジョンモデルを呼び出し、
      ``escalation_mode``（``caller`` / ``internal`` / ``none``）に従って Layer 2 を制御する。
    """
    decider_caps = None
    effective_mode: str = "offline"
    if live and answers is None:
        oracle_fn: Optional[OracleFn]
        oracle_fn, decider_caps = create_live_oracle_from_env(
            cfg=cfg,
            escalation_mode=escalation_mode,
            internal_vlm_fn=internal_vlm_fn,
        )
        effective_mode = escalation_mode
        exec_mode = "live"
    elif answers is not None:
        oracle_fn = _oracle_from_answers(answers)
        exec_mode = "offline"
    else:
        oracle_fn = None
        exec_mode = "offline"

    gk = Gatekeeper(bundle, oracle_fn=oracle_fn, clock_fn=clock_fn)
    decision = gk.evaluate(request).to_dict()
    friendly = format_gate_decision_friendly(
        decision,
        request=request,
        live=(exec_mode == "live"),
        escalation_mode=effective_mode,
        decider_caps=decider_caps,
    )
    decision["execution_mode"] = exec_mode
    if decider_caps is not None:
        decision["decider_capabilities"] = decider_caps.to_dict()
    decision.update(friendly)
    return decision


def evaluate_adhoc_criteria(
    criteria: Sequence[str],
    request: GateRequest,
    answers: Optional[Dict[str, Any]] = None,
    *,
    prohibitions: Sequence[str] = (),
    document_description: str = "",
    include_ood_check: bool = False,
    live: bool = False,
    escalation_mode: EscalationMode = "caller",
    cfg: Any = None,
    internal_vlm_fn: Optional[InternalVlmFn] = None,
    clock_fn: Any = None,
) -> Dict[str, Any]:
    """``bundle.json`` なしで自然文の承認条件リストを即座に試す L0 お試し審査。

    未校正のため ``action`` は常に安全側 ``DEFER``（自動承認しない）を保証しつつ、
    項目ごとの合格/要確認スコアと平易な要約を返す。
    """
    bundle = build_bundle_from_criteria(
        bundle_id="adhoc_l0_preview",
        criteria=criteria,
        prohibitions=prohibitions,
        evidence_notes=["adhoc_user_criteria"],
        document_description=document_description,
        include_ood_check=include_ood_check,
        maturity_level="L0_INITIAL",
    )
    effective_req = request
    if not request.evidence_ids:
        effective_req = replace(request, evidence_ids=("ev_01",))

    decision = evaluate_request(
        bundle,
        effective_req,
        answers,
        live=live,
        escalation_mode=escalation_mode,
        cfg=cfg,
        internal_vlm_fn=internal_vlm_fn,
        clock_fn=clock_fn,
    )
    questions = (bundle.checklist or {}).get("questions") or {}
    per_check = ((decision.get("certificate") or {}).get("scores") or {}).get("per_check") or {}
    criterion_results: List[Dict[str, Any]] = []
    for qid, spec in questions.items():
        if qid == "is_review_document" or not isinstance(spec, dict):
            continue
        if qid in per_check:
            fail_p = float(per_check[qid])
            pass_p = max(0.0, min(1.0, 1.0 - fail_p))
            status = "ok" if fail_p < 0.25 else ("warn" if fail_p < 0.60 else "ng")
            criterion_results.append(
                {
                    "check_id": qid,
                    "criterion": str(spec.get("question", qid)),
                    "pass_probability": round(pass_p, 4),
                    "fail_probability": round(fail_p, 4),
                    "status": status,
                }
            )
    decision["adhoc_l0"] = True
    decision["criterion_results"] = criterion_results

    # プライバシー遮断・モダリティ非対応・Layer 1 ルール発火・オフライン未実行は元の親切警告を保持する
    handoff_reason = str((decision.get("caller_handoff") or {}).get("reason", ""))
    preserve_special = (
        decision.get("route_layer") == "L1"
        or handoff_reason in ("strict_privacy_blocked", "unsupported_modality")
        or (decision.get("score") is None)
    )
    if not preserve_special and criterion_results:
        icons = {"ok": "✅", "warn": "⚠️", "ng": "🛑"}
        lines = [
            f"  {icons[c['status']]} {c['criterion']}（適合見込み {c['pass_probability']:.0%}）"
            for c in criterion_results
        ]
        all_ok = all(c["status"] == "ok" for c in criterion_results)
        verdict_hint = (
            "すべての確認項目が良好でした（参考: 承認候補）。"
            if all_ok
            else "一部の項目に要確認・不備の疑いがあります。該当箇所を確認してください。"
        )
        decision["ux_badge"] = "🔍 お試しチェック結果（L0）"
        decision["ux_summary"] = (
            f"{verdict_hint}\n"
            + "\n".join(lines)
            + "\n※ バンドル未校正（L0）のため自動承認は実行していません（安全側 DEFER）。"
        )
        decision["next_step_hint"] = (
            "同じ基準を繰り返し業務で使う場合は、gate_init_bundle でバンドルを作成し、"
            "実績を貯めて gate_calibrate で自動承認（L2）へ昇格できます。"
        )
    return decision


# --------------------------------------------------------------------------
# 校正・L2 昇格（calibrate_bundle）
# --------------------------------------------------------------------------

def _load_calibration_records(
    samples: Optional[Sequence[Dict[str, Any]]] = None,
    samples_path: Optional[str | Path] = None,
) -> List[Dict[str, Any]]:
    """インメモリ辞書列または JSON / JSONL ファイルから校正レコード一覧を読み込む。"""
    records: List[Dict[str, Any]] = []
    if samples is not None:
        for item in samples:
            if isinstance(item, dict):
                records.append(item)
    if samples_path is not None and str(samples_path).strip():
        p = Path(samples_path)
        if not p.is_file():
            raise GateOpsError(f"calibration samples file not found: {p.name}")
        raw_text = p.read_text(encoding="utf-8").strip()
        if not raw_text:
            return records
        if raw_text.startswith("["):
            parsed = json.loads(raw_text)
            if not isinstance(parsed, list):
                raise GateOpsError("samples JSON must be a list of objects")
            records.extend(x for x in parsed if isinstance(x, dict))
        elif raw_text.startswith("{") and "\n" not in raw_text:
            parsed_obj = json.loads(raw_text)
            if isinstance(parsed_obj, dict) and isinstance(parsed_obj.get("samples"), list):
                records.extend(x for x in parsed_obj["samples"] if isinstance(x, dict))
            elif isinstance(parsed_obj, dict):
                records.append(parsed_obj)
        else:
            for line_no, line in enumerate(raw_text.splitlines(), 1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    raise GateOpsError(f"invalid JSONL line {line_no} in {p.name}: {exc}") from exc
                if isinstance(obj, dict):
                    records.append(obj)
    return records


def _extract_calibration_pair(record: Dict[str, Any]) -> Optional[Tuple[float, bool]]:
    """校正レコードから ``(risk_score, unsafe)`` を取り出す（未ラベル行は None）。"""
    score_val: Any = record.get("score")
    if score_val is None:
        score_val = record.get("risk_score")
    if score_val is None and isinstance(record.get("certificate"), dict):
        scores_blk = record["certificate"].get("scores")
        if isinstance(scores_blk, dict):
            score_val = scores_blk.get("risk_score")
    if score_val is None:
        return None
    try:
        score_f = float(score_val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(score_f):
        return None

    if "unsafe" in record and record["unsafe"] is not None:
        return score_f, bool(record["unsafe"])
    if "safe" in record and record["safe"] is not None:
        return score_f, not bool(record["safe"])
    for key in ("label", "ground_truth", "human_decision", "expected_action"):
        raw_lbl = record.get(key)
        if raw_lbl is None or not str(raw_lbl).strip():
            continue
        lbl = str(raw_lbl).strip().lower()
        if lbl in _SAFE_LABELS:
            return score_f, False
        if lbl in _UNSAFE_LABELS:
            return score_f, True
    return None


def calibrate_bundle(
    bundle_path: str | Path,
    *,
    samples: Optional[Sequence[Dict[str, Any]]] = None,
    samples_path: Optional[str | Path] = None,
    store_dir: Optional[str | Path] = None,
    alpha: Optional[float] = None,
    reject_threshold: Optional[float] = None,
    promote_to_l2: bool = False,
    apply: bool = False,
    channel: str = "mcp",
) -> Dict[str, Any]:
    """ラベル付き校正データと記憶ストア赤入れからバンドルを校正・任意で L2 昇格する（既定 dry-run）。"""
    target_path = Path(bundle_path).resolve()
    bundle = load_bundle(target_path)
    target_alpha = float(alpha if alpha is not None else (bundle.conformal or {}).get("alpha_primary", 0.05))
    required_n = n_min(target_alpha)

    records = _load_calibration_records(samples=samples, samples_path=samples_path)
    scores: List[float] = []
    unsafe_flags: List[bool] = []
    skipped_unlabeled = 0
    for rec in records:
        pair = _extract_calibration_pair(rec)
        if pair is None:
            skipped_unlabeled += 1
        else:
            scores.append(pair[0])
            unsafe_flags.append(pair[1])

    # 記憶ストアの有効な非機密赤入れ（gate_teach）を根拠マニフェストへ同期
    updated_evidence = dict(bundle.evidence_manifest or {})
    existing_entries = list(updated_evidence.get("entries") or [])
    known_ids = {str(e.get("entry_id")) for e in existing_entries if isinstance(e, dict) and "entry_id" in e}
    synced_teach_ids: List[str] = []
    if store_dir is not None and str(store_dir).strip():
        sd = Path(store_dir)
        if not sd.is_dir():
            raise GateOpsError(f"store directory not found: {sd.name}")
        store = FileMemoryStore(sd)
        active = active_evidence_entries(store.list_entries(include_inactive=False), strict_privacy=True)
        for entry in active:
            if entry.id in known_ids:
                continue
            existing_entries.append(
                {
                    "entry_id": entry.id,
                    "version": "teach",
                    "valid_from": entry.valid_from,
                    "valid_to": entry.valid_to,
                    "sensitivity": entry.sensitivity,
                    "title": entry.text[:120],
                    "rationale": str(entry.extra.get("rationale", "")),
                }
            )
            known_ids.add(entry.id)
            synced_teach_ids.append(entry.id)
    updated_evidence["entries"] = existing_entries

    calibrated = False
    lam_value: Optional[float] = None
    emp_risk: Optional[float] = None
    cov_cal: Optional[float] = None
    promotion_blocked_reason = ""
    maturity_before = str((bundle.maturity or {}).get("level", "L1"))
    maturity_after = maturity_before

    updated_conformal = dict(bundle.conformal or {})
    updated_maturity = dict(bundle.maturity or {})

    if len(scores) >= required_n:
        try:
            ct = fit_conformal_threshold(scores, unsafe_flags, target_alpha)
        except InsufficientCalibrationError as exc:
            promotion_blocked_reason = str(exc)
        else:
            calibrated = bool(ct.admissible)
            # Conformal 閾値は切り上げると有限サンプル保証を破るため丸めず exact float を保持する
            lam_value = 1.0 if math.isinf(ct.lam) else float(ct.lam)
            emp_risk = round(float(ct.empirical_risk), 8)
            cov_cal = round(float(ct.coverage_cal), 8)
            thresholds = dict(updated_conformal.get("thresholds") or {})
            thresholds[str(target_alpha)] = lam_value
            updated_conformal["alpha_primary"] = target_alpha
            updated_conformal["thresholds"] = thresholds
            updated_conformal["n_calibration"] = ct.n_cal
            updated_conformal["empirical_calibration_risk"] = emp_risk
            updated_conformal["coverage_calibration"] = cov_cal
            if math.isinf(ct.lam):
                updated_conformal["unbounded_all_safe"] = True
            if reject_threshold is not None:
                updated_conformal["reject_threshold"] = float(reject_threshold)
            if promote_to_l2:
                cur_lvl = parse_maturity_level(maturity_before)
                if cur_lvl == MaturityLevel.L0_INITIAL:
                    promotion_blocked_reason = "L0 から L2 へは直接昇格できません（先に L1 Shadow 運用を経由してください）"
                elif calibrated:
                    updated_maturity["level"] = MaturityLevel.L2_LIMITED_AUTO.value
                    maturity_after = MaturityLevel.L2_LIMITED_AUTO.value
                else:
                    promotion_blocked_reason = "conformal threshold is not admissible"
    else:
        missing = required_n - len(scores)
        promotion_blocked_reason = (
            f"校正サンプル数が不足しています（現在 {len(scores)} 件 / 目標 alpha={target_alpha} には最低 {required_n} 件必要、あと {missing} 件）"
        )

    if reject_threshold is not None and "reject_threshold" not in updated_conformal:
        updated_conformal["reject_threshold"] = float(reject_threshold)

    rebuilt = finalize_bundle(
        GateBundle(
            bundle_version=bundle.bundle_version,
            bundle_id=bundle.bundle_id,
            created_at_utc=bundle.created_at_utc,
            rules=list(bundle.rules),
            checklist=dict(bundle.checklist),
            evidence_manifest=updated_evidence,
            conformal=updated_conformal,
            maturity=updated_maturity,
            providers=dict(bundle.providers),
            pricing=dict(bundle.pricing),
        )
    )

    changed = rebuilt.bundle_hash != bundle.bundle_hash
    applied = False
    if apply and changed and (calibrated or synced_teach_ids):
        prev_text = target_path.read_text(encoding="utf-8")
        _record_bundle_write_undo(target_path, True, prev_text)
        tmp = target_path.with_suffix(target_path.suffix + ".tmp")
        tmp.write_text(serialize_bundle(rebuilt) + "\n", encoding="utf-8")
        tmp.replace(target_path)
        applied = True

    if calibrated:
        promo_txt = (
            f" 成熟度を {maturity_before} → {maturity_after}（限定自動承認）へ昇格{'しました' if applied else 'できます'}。"
            if maturity_after != maturity_before
            else (f" （昇格保留: {promotion_blocked_reason}）" if promotion_blocked_reason else "")
        )
        sync_txt = f" 赤入れ根拠 {len(synced_teach_ids)} 件を同期。" if synced_teach_ids else ""
        if applied:
            ux_summary = (
                f"✅ バンドル『{bundle.bundle_id}』を校正し保存しました"
                f"（ラベル付き {len(scores)} 件 / 目標誤承認上界 {target_alpha:.0%} / 承認閾値 {lam_value} / カバレッジ {cov_cal:.0%}）。"
                f"{sync_txt}{promo_txt}"
            )
            next_hint = (
                "更新したバンドルで gate_evaluate(live=true) を実行できます。"
                f"元に戻すには gate_undo(store_dir='{target_path.parent}') を利用してください。"
            )
        else:
            ux_summary = (
                f"📊 校正プレビュー完了（まだバンドルは書き換えていません）: "
                f"ラベル付き {len(scores)} 件で安全閾値 {lam_value}（カバレッジ {cov_cal:.0%}）を算出しました。"
                f"{sync_txt}{promo_txt}"
            )
            if channel == "cli":
                next_hint = (
                    "内容を確認後、`--apply` でバンドルへ反映してください"
                    + ("（L2 自動承認を有効化する場合は `--promote-to-l2` を併用）。" if not promote_to_l2 else "。")
                )
            else:
                next_hint = (
                    "内容を確認後、dry_run=false でバンドルへ反映してください"
                    + ("（L2 自動承認を有効化する場合は promote_to_l2=true を指定）。" if not promote_to_l2 else "。")
                )
    else:
        sync_txt = f"（赤入れ根拠 {len(synced_teach_ids)} 件のみ同期{'済み' if applied else '候補'}）" if synced_teach_ids else ""
        ux_summary = (
            f"⚠️ 校正はまだ完了できません（fail-closed）: {promotion_blocked_reason}。"
            + (f"（未ラベル行 {skipped_unlabeled} 件をスキップ）" if skipped_unlabeled else "")
            + sync_txt
        )
        next_hint = (
            f"Shadow 運用ログへ人間の正解ラベル（APPROVE/REJECT/DEFER または unsafe: true/false）を"
            f"最低 {required_n} 件分付けてから再実行してください。"
        )

    return {
        "dry_run": not apply,
        "applied": applied,
        "calibrated": calibrated,
        "bundle_id": bundle.bundle_id,
        "n_samples": len(scores),
        "skipped_unlabeled": skipped_unlabeled,
        "n_min_required": required_n,
        "samples_needed": max(0, required_n - len(scores)),
        "alpha": target_alpha,
        "threshold_lambda": lam_value,
        "empirical_calibration_risk": emp_risk,
        "coverage_calibration": cov_cal,
        "synced_teach_entries": synced_teach_ids,
        "maturity_before": maturity_before,
        "maturity_after": maturity_after,
        "promotion_blocked_reason": promotion_blocked_reason,
        "bundle_hash_before": bundle.bundle_hash,
        "bundle_hash_after": rebuilt.bundle_hash,
        "ux_summary": ux_summary,
        "next_step_hint": next_hint,
    }


# --------------------------------------------------------------------------
# 監査ログ・Undo ジャーナル（shadow / bundle_write）
# --------------------------------------------------------------------------

def _load_gate_journal(store_dir: Path) -> List[Dict[str, Any]]:
    path = store_dir / ".sys1_gate_undo.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _save_gate_journal(store_dir: Path, journal: Sequence[Dict[str, Any]]) -> None:
    path = store_dir / ".sys1_gate_undo.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(list(journal), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def shadow_record(
    bundle: GateBundle,
    request: GateRequest,
    answers: Optional[Dict[str, Any]],
    store_dir: Path,
    *,
    apply: bool = False,
    live: bool = False,
    escalation_mode: EscalationMode = "caller",
    cfg: Any = None,
) -> Dict[str, Any]:
    """Shadow 評価を行い、apply=True のときだけ監査ログへ 1 行追記する。"""
    decision = evaluate_request(
        bundle,
        request,
        answers,
        live=live,
        escalation_mode=escalation_mode,
        cfg=cfg,
    )
    record = {
        "case_id": request.case_id,
        "action": decision.get("action"),
        "route_layer": decision.get("route_layer"),
        "certificate": decision.get("certificate"),
    }
    store_dir = Path(store_dir)
    log_path = store_dir / "shadow_log.jsonl"
    if not apply:
        return {
            "dry_run": True,
            "would_append": record,
            "log_file": log_path.name,
            "ux_summary": f"📝 Shadow 評価プレビュー（{request.case_id}: {decision.get('action')}）。まだログには追記していません。",
            "note": "apply=True でのみ shadow_log.jsonl へ追記します。",
        }
    store_dir.mkdir(parents=True, exist_ok=True)
    before = log_path.stat().st_size if log_path.exists() else 0
    with log_path.open("ab") as f:
        f.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
    journal = _load_gate_journal(store_dir)
    journal.append({"op": "shadow_append", "file": log_path.name, "bytes_before": before})
    _save_gate_journal(store_dir, journal)
    return {
        "dry_run": False,
        "appended": record,
        "log_file": log_path.name,
        "journal_entries": len(journal),
        "ux_summary": f"💾 Shadow 評価結果を {log_path.name} へ 1 件記録しました（{request.case_id}）。gate_undo で取り消せます。",
    }


def undo_shadow(store_dir: Path) -> Optional[Dict[str, Any]]:
    """Gate ジャーナルの直近書込み（shadow 追記または bundle 書込み）を巻き戻す。無ければ None。"""
    store_dir = Path(store_dir)
    journal = _load_gate_journal(store_dir)
    if not journal:
        return None
    last = journal.pop()
    op = str(last.get("op", ""))
    if op == "shadow_append":
        log_path = store_dir / str(last.get("file", "shadow_log.jsonl"))
        if log_path.exists():
            size = int(last.get("bytes_before", 0))
            with log_path.open("r+b") as f:
                f.truncate(min(size, log_path.stat().st_size))
        _save_gate_journal(store_dir, journal)
        return {
            "restored": 1,
            "op": "shadow_append_undo",
            "log_file": log_path.name,
            "remaining_journal": len(journal),
            "ux_summary": f"↩️ 直近の Shadow ログ追記（{log_path.name}）を取り消しました。",
        }
    if op == "bundle_write":
        file_name = str(last.get("file", "bundle.json"))
        target = store_dir / file_name
        existed = bool(last.get("existed", False))
        prev_text = last.get("previous_text")
        if existed and isinstance(prev_text, str):
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(prev_text, encoding="utf-8")
            tmp.replace(target)
        elif not existed and target.exists():
            target.unlink()
        _save_gate_journal(store_dir, journal)
        return {
            "restored": 1,
            "op": "bundle_write_undo",
            "bundle_file": file_name,
            "remaining_journal": len(journal),
            "ux_summary": f"↩️ バンドルファイル（{file_name}）の変更を直前の状態へ復元しました。",
        }
    _save_gate_journal(store_dir, journal)
    return None


# --------------------------------------------------------------------------
# teach / sleep / trust_report / undo
# --------------------------------------------------------------------------

def _store_revision(store_dir: Path) -> int:
    manifest = Path(store_dir) / "manifest.json"
    if not manifest.is_file():
        return 0
    data = json.loads(manifest.read_text(encoding="utf-8"))
    return int(data.get("revision", 0))


def teach(
    store_dir: str | Path,
    *,
    text: str,
    rationale: str,
    source: str,
    topic: str = "",
    sensitivity: str = "internal",
    valid_from: Optional[str] = None,
    supersedes: Optional[Sequence[str]] = None,
    apply: bool = False,
    channel: str = "mcp",
) -> Dict[str, Any]:
    """人間の一言理由付き赤入れを記憶ストアへ記録する（dry-run 既定）。"""
    if not str(text).strip():
        raise GateOpsError("text is required")
    store_dir = Path(store_dir)
    digest = hashlib.sha256(f"{text}|{source}|{rationale}".encode("utf-8")).hexdigest()[:10]
    entry_id = f"teach_{digest}"
    entry = build_teach_entry(
        entry_id=entry_id,
        text=str(text),
        rationale=str(rationale),
        source=str(source),
        topic=str(topic),
        sensitivity=str(sensitivity),
        valid_from=valid_from,
        supersedes=list(supersedes or []),
    )
    preview = {"entry": entry.to_dict(), "store_dir": store_dir.name, "entry_id": entry_id}
    if not apply:
        return {
            "dry_run": True,
            "preview": preview,
            "ux_summary": f"📝 赤入れプレビュー（{entry_id}: 「{text[:40]}」 / 理由: {rationale[:40]}）。まだ書き込んでいません。",
            "note": "apply=True でのみ記憶ストアへ書き込みます（undo で巻き戻し可能）。",
            "next_step_hint": (
                "内容が良ければ `--apply` を付けて保存してください。"
                if channel == "cli"
                else "内容が良ければ dry_run=false で保存してください。"
            ),
        }
    store = FileMemoryStore(store_dir)
    if store.read(entry_id) is not None:
        return {
            "dry_run": False,
            "created": False,
            "preview": preview,
            "ux_summary": f"ℹ️ 同じ赤入れ（{entry_id}）はすでに登録済みのため、変更しませんでした。",
            "note": "同一 ID のエントリが既に存在するため変更しませんでした。",
        }
    store.put(entry)
    rev = _store_revision(store_dir)
    manifest = build_trust_manifest(rev, [{"entry_id": entry_id, "action": "keep", "reason": "gate_teach"}])
    applied = apply_to_store(store, manifest)
    return {
        "dry_run": False,
        "created": True,
        "preview": preview,
        "applied": applied,
        "ux_summary": f"✅ 赤入れ『{text[:40]}』を記憶ストアへ保存しました（ID: {entry_id}）。"
        + ("`sys1 gate undo` で取り消せます。" if channel == "cli" else "gate_undo で取り消せます。"),
        "undo_hint": (
            "`sys1 gate undo --store <dir>` で巻き戻せます。"
            if channel == "cli"
            else "gate_undo(store_dir=...) で巻き戻せます。"
        ),
        "next_step_hint": (
            "次回の `sys1 gate calibrate --store <dir>` でバンドルの根拠マニフェストへ自動同期できます。"
            if channel == "cli"
            else "次回の gate_calibrate(..., store_dir=...) でバンドルの根拠マニフェストへ自動同期できます。"
        ),
    }


def sleep_hygiene(
    store_dir: str | Path,
    *,
    apply: bool = False,
    as_of: Optional[str] = None,
    channel: str = "mcp",
) -> Dict[str, Any]:
    """記憶ストアの決定論的睡眠整理（重複・空・期限切れの archive/exclude）。"""
    store_dir = Path(store_dir)
    store = FileMemoryStore(store_dir)
    entries = store.list_entries(include_inactive=False)
    seen_texts: Dict[str, str] = {}
    decisions: List[Dict[str, Any]] = []
    for e in entries:
        if not e.text.strip():
            decisions.append({"entry_id": e.id, "action": "exclude", "reason": "empty_text"})
        elif e.text in seen_texts:
            decisions.append(
                {
                    "entry_id": e.id,
                    "action": "archive",
                    "superseded_by": seen_texts[e.text],
                    "reason": "exact_duplicate",
                }
            )
        elif as_of and e.valid_to and e.valid_to <= as_of:
            decisions.append({"entry_id": e.id, "action": "archive", "reason": "expired_as_of"})
        else:
            seen_texts[e.text] = e.id
            decisions.append({"entry_id": e.id, "action": "keep", "reason": "active_latest"})
    rev = _store_revision(store_dir)
    manifest = build_trust_manifest(rev, decisions)
    counts: Dict[str, int] = {}
    for d in decisions:
        counts[d["action"]] = counts.get(d["action"], 0) + 1
    result: Dict[str, Any] = {
        "dry_run": not apply,
        "store_dir": store_dir.name,
        "revision": rev,
        "stats": {"total": len(decisions), "by_action": counts},
        "manifest": manifest.to_dict(),
    }
    if apply:
        result["applied"] = apply_to_store(store, manifest)
        result["ux_summary"] = (
            f"🌙 記憶ストアを睡眠整理しました（全 {len(decisions)} 件: keep {counts.get('keep', 0)} / "
            f"archive {counts.get('archive', 0)} / exclude {counts.get('exclude', 0)}）。"
            + ("`sys1 gate undo` で戻せます。" if channel == "cli" else "gate_undo で戻せます。")
        )
        result["undo_hint"] = (
            "`sys1 gate undo --store <dir>` で巻き戻せます。"
            if channel == "cli"
            else "gate_undo(store_dir=...) で巻き戻せます。"
        )
    else:
        result["ux_summary"] = (
            f"📝 睡眠整理プレビュー（全 {len(decisions)} 件: keep {counts.get('keep', 0)} / "
            f"archive {counts.get('archive', 0)} / exclude {counts.get('exclude', 0)}）。まだ適用していません。"
        )
        result["note"] = "apply=True でのみマニフェストを適用します。"
    return result


def trust_report(bundle: GateBundle) -> Dict[str, Any]:
    """バンドルの校正・成熟度・ルール・根拠のサマリを返す（読み取り専用）。"""
    conf = bundle.conformal or {}
    mat = bundle.maturity or {}
    entries = (bundle.evidence_manifest or {}).get("entries") or []
    rules = bundle.rules or []
    q_count = len((bundle.checklist or {}).get("questions") or {})
    level = str(mat.get("level", "L1"))
    n_cal = int(conf.get("n_calibration", 0) or 0)
    alpha = float(conf.get("alpha_primary", 0.05) or 0.05)
    required = n_min(alpha) if 0.0 < alpha < 1.0 else 19
    thresholds = conf.get("thresholds") or {}
    has_thr = bool(thresholds) and n_cal >= required
    auto_status = (
        "自動承認有効（校正済み）"
        if has_thr and level.upper().startswith(("L2", "L3"))
        else f"人間確認モード（現在 {level}・校正実績 {n_cal}/{required} 件）"
    )
    return {
        "bundle_id": bundle.bundle_id,
        "bundle_version": bundle.bundle_version,
        "bundle_hash": bundle.bundle_hash,
        "conformal": {
            "alpha_primary": conf.get("alpha_primary"),
            "alpha_secondary": conf.get("alpha_secondary"),
            "thresholds": thresholds,
            "n_calibration": n_cal,
            "n_min_required": required,
            "empirical_calibration_risk": conf.get("empirical_calibration_risk"),
        },
        "maturity": {"level": level, "policy": mat.get("policy"), "sprt": mat.get("sprt")},
        "checks": {
            "rules_count": len(rules),
            "evidence_entries_count": len(entries),
            "confidential_evidence_count": sum(
                1 for e in entries if isinstance(e, dict) and str(e.get("sensitivity")) in ("confidential", "personal")
            ),
            "questions_count": q_count,
        },
        "providers": bundle.providers,
        "ux_summary": (
            f"🛡️ ゲート『{bundle.bundle_id}』の状態: {auto_status}。"
            f"チェック項目 {q_count} 件 / 即時ルール {len(rules)} 件 / 根拠資料 {len(entries)} 件。"
        ),
        "next_step_hint": (
            "このまま gate_evaluate(live=true) で審査できます。"
            if has_thr and level.upper().startswith(("L2", "L3"))
            else f"自動承認へ昇格するにはラベル付き校正データを {max(0, required - n_cal)} 件追加し、gate_calibrate を実行してください。"
        ),
    }


def undo(store_dir: str | Path) -> Dict[str, Any]:
    """直近の Gate 書込み（shadow 追記 / bundle 更新）または記憶ストア適用を巻き戻す。"""
    store_dir = Path(store_dir)
    shadow = undo_shadow(store_dir)
    if shadow is not None:
        return shadow
    store = FileMemoryStore(store_dir)
    res = undo_last_apply(store)
    restored = int(res.get("restored", 0))
    return {
        "restored": restored,
        "op": "memory_manifest_undo",
        "raw": res,
        "ux_summary": (
            f"↩️ 直近の Gate 記憶マニフェスト適用を巻き戻しました（復元: {restored} 件）。"
            if restored > 0
            else "ℹ️ 巻き戻し可能な直近の Gate 書込み履歴はありませんでした。"
        ),
    }
