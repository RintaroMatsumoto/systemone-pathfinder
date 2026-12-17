"""Layer 2 運用操作（evaluate / shadow / teach / sleep / undo / trust_report）。

CLI ``sys1-gate`` と MCP サーバーで共有する実装。書込みを伴う操作は呼び出し側が
``apply=True`` を明示した場合のみ実行する（既定は dry-run）。
すべての出力は秘密情報・API キー・内部パスを含まない。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from systemone_pathfinder.client import ContentPart

from .bundle import GateBundle, parse_bundle
from .gatekeeper import GateRequest, Gatekeeper, OracleFn
from .live_adapter import (
    EscalationMode,
    InternalVlmFn,
    create_live_oracle_from_env,
    format_gate_decision_friendly,
)
from .maturity import MaturityScope
from .memory_bridge import (
    apply_to_store,
    build_teach_entry,
    build_trust_manifest,
    undo_last_apply,
)
from systemone_memory.store import FileMemoryStore


class GateOpsError(ValueError):
    """Layer 2 操作の入力エラー。"""


def load_bundle(path: str | Path) -> GateBundle:
    """バンドル JSON ファイルを読み込んで検証する。"""
    p = Path(path)
    if not p.is_file():
        raise GateOpsError(f"bundle file not found: {p.name}")
    return parse_bundle(p.read_text(encoding="utf-8"))


def build_request_from_dict(data: Dict[str, Any]) -> GateRequest:
    """辞書（JSON）から GateRequest を構築する。添付はローカルパスのみ受理する。"""
    if not isinstance(data, dict):
        raise GateOpsError("request must be an object")
    if isinstance(data.get("request"), dict):
        data = data["request"]
    case_id = str(data.get("case_id", "case_0"))
    parts: List[ContentPart] = []
    for att in data.get("attachments") or []:
        if not isinstance(att, dict):
            continue
        kind = str(att.get("kind", ""))
        path = Path(str(att.get("path", "")))
        if not path.is_file():
            raise GateOpsError(f"attachment file not found: {path.name}")
        raw = path.read_bytes()
        if kind == "png":
            parts.append(ContentPart.image(raw, mime_type=str(att.get("mime_type", "image/png")), filename=path.name))
        elif kind == "pdf":
            parts.append(ContentPart.pdf(raw, filename=path.name))
        elif kind == "audio":
            parts.append(ContentPart.audio(raw, mime_type=str(att.get("mime_type", "audio/wav")), filename=path.name))
        else:
            raise GateOpsError(f"unsupported attachment kind: {kind!r}")
    raw_metadata = data.get("metadata")
    metadata: Dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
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
        metadata=dict(metadata),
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


# --------------------------------------------------------------------------
# 監査ログ・Undo ジャーナル（shadow）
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
) -> Dict[str, Any]:
    """Shadow 評価を行い、apply=True のときだけ監査ログへ 1 行追記する。"""
    decision = evaluate_request(bundle, request, answers, live=live, escalation_mode=escalation_mode)
    record = {
        "case_id": request.case_id,
        "action": decision.get("action"),
        "route_layer": decision.get("route_layer"),
        "certificate": decision.get("certificate"),
    }
    store_dir = Path(store_dir)
    log_path = store_dir / "shadow_log.jsonl"
    if not apply:
        return {"dry_run": True, "would_append": record, "log_file": log_path.name,
                "note": "apply=True でのみ shadow_log.jsonl へ追記します。"}
    store_dir.mkdir(parents=True, exist_ok=True)
    before = log_path.stat().st_size if log_path.exists() else 0
    with log_path.open("ab") as f:
        f.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
    journal = _load_gate_journal(store_dir)
    journal.append({"op": "shadow_append", "file": log_path.name, "bytes_before": before})
    _save_gate_journal(store_dir, journal)
    return {"dry_run": False, "appended": record, "log_file": log_path.name, "journal_entries": len(journal)}


def undo_shadow(store_dir: Path) -> Optional[Dict[str, Any]]:
    """Gate ジャーナルの直近 shadow 追記を巻き戻す。無ければ None。"""
    store_dir = Path(store_dir)
    journal = _load_gate_journal(store_dir)
    if not journal:
        return None
    last = journal.pop()
    if last.get("op") != "shadow_append":
        _save_gate_journal(store_dir, journal)
        return None
    log_path = store_dir / str(last.get("file", "shadow_log.jsonl"))
    if log_path.exists():
        size = int(last.get("bytes_before", 0))
        with log_path.open("r+b") as f:
            f.truncate(min(size, log_path.stat().st_size))
    _save_gate_journal(store_dir, journal)
    return {"restored": 1, "op": "shadow_append_undo", "log_file": log_path.name, "remaining_journal": len(journal)}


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
        return {"dry_run": True, "preview": preview,
                "note": "apply=True でのみ記憶ストアへ書き込みます（undo で巻き戻し可能）。"}
    store = FileMemoryStore(store_dir)
    if store.read(entry_id) is not None:
        return {"dry_run": False, "created": False, "preview": preview,
                "note": "同一 ID のエントリが既に存在するため変更しませんでした。"}
    store.put(entry)
    rev = _store_revision(store_dir)
    manifest = build_trust_manifest(rev, [{"entry_id": entry_id, "action": "keep", "reason": "gate_teach"}])
    applied = apply_to_store(store, manifest)
    return {"dry_run": False, "created": True, "preview": preview, "applied": applied,
            "undo_hint": "`sys1-gate undo --store <dir>` で巻き戻せます。"}


def sleep_hygiene(
    store_dir: str | Path,
    *,
    apply: bool = False,
    as_of: Optional[str] = None,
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
            decisions.append({"entry_id": e.id, "action": "archive", "superseded_by": seen_texts[e.text],
                              "reason": "exact_duplicate"})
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
        "dry_run": not apply, "store_dir": store_dir.name, "revision": rev,
        "stats": {"total": len(decisions), "by_action": counts},
        "manifest": manifest.to_dict(),
    }
    if apply:
        result["applied"] = apply_to_store(store, manifest)
        result["undo_hint"] = "`sys1-gate undo --store <dir>` で巻き戻せます。"
    else:
        result["note"] = "apply=True でのみマニフェストを適用します。"
    return result


def trust_report(bundle: GateBundle) -> Dict[str, Any]:
    """バンドルの校正・成熟度・ルール・根拠のサマリを返す（読み取り専用）。"""
    conf = bundle.conformal or {}
    mat = bundle.maturity or {}
    entries = (bundle.evidence_manifest or {}).get("entries") or []
    rules = bundle.rules or []
    return {
        "bundle_id": bundle.bundle_id,
        "bundle_version": bundle.bundle_version,
        "bundle_hash": bundle.bundle_hash,
        "conformal": {
            "alpha_primary": conf.get("alpha_primary"),
            "alpha_secondary": conf.get("alpha_secondary"),
            "thresholds": conf.get("thresholds"),
            "n_calibration": conf.get("n_calibration"),
            "empirical_calibration_risk": conf.get("empirical_calibration_risk"),
        },
        "maturity": {"level": mat.get("level"), "policy": mat.get("policy"), "sprt": mat.get("sprt")},
        "checks": {
            "rules_count": len(rules),
            "evidence_entries_count": len(entries),
            "confidential_evidence_count": sum(
                1 for e in entries if isinstance(e, dict) and str(e.get("sensitivity")) in ("confidential", "personal")
            ),
            "questions_count": len((bundle.checklist or {}).get("questions") or {}),
        },
        "providers": bundle.providers,
    }


def undo(store_dir: str | Path) -> Dict[str, Any]:
    """直近の Gate 書込み（shadow 追記）または記憶ストア適用を巻き戻す。"""
    store_dir = Path(store_dir)
    shadow = undo_shadow(store_dir)
    if shadow is not None:
        return shadow
    store = FileMemoryStore(store_dir)
    res = undo_last_apply(store)
    return {"restored": int(res.get("restored", 0)), "op": "memory_manifest_undo", "raw": res}
