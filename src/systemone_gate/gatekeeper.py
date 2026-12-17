"""4 層ハイブリッド判定エンジン（Layer 1 → 1.5 → 2 → 3）と Trust Certificate。

純粋コア: 外部依存ゼロ（stdlib のみ）、I/O・ネットワークなし。
オラクル（Layer 1.5 / Layer 2）は ``oracle_fn(request, stage, questions)`` を注入する。
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from systemone_pathfinder.client import ContentPart

from .bundle import GateBundle, compute_bundle_hash
from .conformal import ConformalThreshold, max_admissible_false_approvals, n_min
from .maturity import (
    MaturityLevel,
    MaturityPolicy,
    MaturityScope,
    MaturityState,
    demote,
    parse_maturity_level,
)

Action = str  # "APPROVE" | "REJECT" | "DEFER"
OracleFn = Callable[
    ["GateRequest", str, Dict[str, Dict[str, Any]]],
    Dict[str, Dict[str, Any]],
]
ClockFn = Callable[[], str]

DEFAULT_CONFIDENTIAL_MARKERS: Tuple[str, ...] = (
    "機密",
    "社外秘",
    "confidential",
    "personal",
    "個人情報",
)
_PRIVACY_MODES = ("standard", "strict_privacy", "local_only")
_RULE_TYPES = {
    "contains_any",
    "metadata_equals",
    "metadata_truthy",
    "sensitivity_in",
    "sha256_in_blocklist",
    "missing_field",
    "resolution_below",
    "evidence_support_zero",
}
_ACTION_SEVERITY = {"REJECT": 3, "DEFER": 2}


@dataclass(frozen=True)
class GateRequest:
    """ゲートキーパーへの 1 判定リクエスト。"""

    case_id: str
    text: str = ""
    parts: Tuple[ContentPart, ...] = ()
    scope: MaturityScope = field(default_factory=MaturityScope)
    checklist_id: str = ""
    sensitivity: str = "internal"
    privacy_mode: str = "standard"
    evidence_ids: Tuple[str, ...] = ()
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.privacy_mode not in _PRIVACY_MODES:
            raise ValueError(f"Unsupported privacy_mode: {self.privacy_mode!r}")


@dataclass(frozen=True)
class Layer1Result:
    """Layer 1 決定論ガードの結果。"""

    passed: bool
    action: Optional[str] = None
    rule_id: str = ""
    reason: str = ""
    trace: Tuple[Dict[str, Any], ...] = ()

    def to_trace_list(self) -> List[Dict[str, Any]]:
        """トレースを辞書リストへ変換する。"""
        return [dict(t) for t in self.trace]


@dataclass(frozen=True)
class TrustCertificate:
    """根拠・保証値・成熟度・監査情報を記録した JSON 証明書。"""

    certificate_version: str
    decision_id: str
    timestamp_utc: str
    case_id: str
    action: str
    route_layer: str
    scope: Dict[str, Any]
    maturity: Dict[str, Any]
    conformal: Dict[str, Any]
    scores: Dict[str, Any]
    ood: Dict[str, Any]
    evidence: Tuple[Dict[str, Any], ...]
    escalation: Dict[str, Any]
    privacy: Dict[str, Any]
    drift: Dict[str, Any]
    rationale: str
    cost: Dict[str, Any]
    bundle_hash: str
    audit_ref: str

    def to_dict(self) -> Dict[str, Any]:
        """JSON 化可能な辞書へ変換する。"""
        return {
            "certificate_version": self.certificate_version,
            "decision_id": self.decision_id,
            "timestamp_utc": self.timestamp_utc,
            "case_id": self.case_id,
            "action": self.action,
            "route_layer": self.route_layer,
            "scope": self.scope,
            "maturity": self.maturity,
            "conformal": self.conformal,
            "scores": self.scores,
            "ood": self.ood,
            "evidence": [dict(e) for e in self.evidence],
            "escalation": self.escalation,
            "privacy": self.privacy,
            "drift": self.drift,
            "rationale": self.rationale,
            "cost": self.cost,
            "bundle_hash": self.bundle_hash,
            "audit_ref": self.audit_ref,
        }


@dataclass(frozen=True)
class GateDecision:
    """ゲートキーパーの最終判定結果。"""

    action: str
    route_layer: str
    score: Optional[float]
    threshold: Optional[float]
    escalation: Dict[str, Any]
    ood: Dict[str, Any]
    certificate: TrustCertificate
    reasons: Tuple[str, ...]
    cost_estimate_usd: float = 0.0
    local_only: bool = False
    confidential_transmissions: int = 0

    def to_dict(self) -> Dict[str, Any]:
        """JSON 化可能な辞書へ変換する。"""
        return {
            "action": self.action,
            "route_layer": self.route_layer,
            "score": self.score,
            "threshold": self.threshold,
            "escalation": self.escalation,
            "ood": self.ood,
            "reasons": list(self.reasons),
            "cost_estimate_usd": self.cost_estimate_usd,
            "local_only": self.local_only,
            "confidential_transmissions": self.confidential_transmissions,
            "certificate": self.certificate.to_dict(),
        }


def _extract_observable_text(request: GateRequest) -> str:
    """Layer 1 が決定論的に検査できるテキスト（添付メタ・OCR 層を含む）を返す。"""
    chunks: List[str] = [request.text]
    for key in ("ocr_text", "local_text", "local_ocr_text", "sidecar_text", "text_layer", "visible_text"):
        value = request.metadata.get(key)
        if isinstance(value, str):
            chunks.append(value)
    for part in request.parts:
        if getattr(part, "filename", None):
            chunks.append(str(part.filename))
    markers = request.metadata.get("confidential_markers")
    if isinstance(markers, (list, tuple)):
        chunks.extend(str(m) for m in markers)
    return "\n".join(c for c in chunks if c)


def _part_sha256(part: ContentPart) -> Optional[str]:
    """ContentPart のバイト列 SHA-256（hex）を返す。"""
    data = getattr(part, "data", None)
    if isinstance(data, (bytes, bytearray)):
        return hashlib.sha256(bytes(data)).hexdigest()
    return None


class Layer1Guard:
    """決定論ガード（0 ms・コスト 0・外部依存なし）。"""

    def __init__(self, rules: Optional[Sequence[Dict[str, Any]]] = None) -> None:
        self._rules: List[Dict[str, Any]] = []
        for rule in rules or []:
            if not isinstance(rule, dict):
                raise ValueError("Layer 1 rule must be an object")
            when = rule.get("when")
            if not isinstance(when, dict) or "type" not in when:
                raise ValueError(f"Layer 1 rule requires when.type: {rule!r}")
            if when["type"] not in _RULE_TYPES:
                raise ValueError(f"Unsupported Layer 1 rule type: {when['type']!r}")
            action = str(rule.get("action", "")).upper()
            if action not in _ACTION_SEVERITY:
                raise ValueError(f"Layer 1 rule action must be REJECT or DEFER: {rule!r}")
            self._rules.append(rule)
        self._order = sorted(
            range(len(self._rules)),
            key=lambda i: (int(self._rules[i].get("priority", 100)), i),
        )

    @staticmethod
    def _match(when: Dict[str, Any], request: GateRequest, observable_lower: str) -> bool:
        """1 ルールの条件を評価する。"""
        kind = when["type"]
        if kind == "contains_any":
            values = [str(v).lower() for v in when.get("values", [])]
            return any(v and v in observable_lower for v in values)
        if kind == "metadata_equals":
            key = str(when.get("key", ""))
            return request.metadata.get(key) == when.get("value")
        if kind == "metadata_truthy":
            return bool(request.metadata.get(str(when.get("key", ""))))
        if kind == "sensitivity_in":
            allowed_sensitivities = {str(v).lower() for v in when.get("values", [])}
            return request.sensitivity.lower() in allowed_sensitivities
        if kind == "sha256_in_blocklist":
            block = {str(v).lower() for v in when.get("values", [])}
            candidates: List[str] = []
            meta_sha = request.metadata.get("sha256")
            if isinstance(meta_sha, str):
                candidates.append(meta_sha.lower())
            for part in request.parts:
                digest = _part_sha256(part)
                if digest:
                    candidates.append(digest)
            return any(c in block for c in candidates)
        if kind == "missing_field":
            fields = request.metadata.get("fields")
            field_name = str(when.get("field", ""))
            if not isinstance(fields, dict):
                return when.get("match_when_fields_missing", True) is True
            return field_name not in fields or fields.get(field_name) in (None, "")
        if kind == "resolution_below":
            min_edge = float(when.get("min_long_edge", 512))
            value = request.metadata.get("long_edge_px", request.metadata.get("image_long_edge_px"))
            if value is None:
                return False
            try:
                return float(value) < min_edge
            except (TypeError, ValueError):
                return False
        if kind == "evidence_support_zero":
            support = request.metadata.get("evidence_support_count", len(request.evidence_ids))
            return int(support) <= 0
        return False

    def check(self, request: GateRequest) -> Layer1Result:
        """全ルールを優先度順に評価し、最も重いアクションを返す。"""
        observable_lower = _extract_observable_text(request).lower()
        trace: List[Dict[str, Any]] = []
        chosen_action: Optional[str] = None
        chosen_rule: Dict[str, Any] = {}
        for index in self._order:
            rule = self._rules[index]
            if not self._match(rule["when"], request, observable_lower):
                continue
            action = str(rule.get("action")).upper()
            trace.append({
                "rule_id": str(rule.get("id", f"rule_{index}")),
                "action": action,
                "reason": str(rule.get("reason", "")),
            })
            if chosen_action is None or _ACTION_SEVERITY[action] > _ACTION_SEVERITY[chosen_action]:
                chosen_action = action
                chosen_rule = rule
        if chosen_action is None:
            return Layer1Result(passed=True, trace=tuple(trace))
        return Layer1Result(
            passed=False,
            action=chosen_action,
            rule_id=str(chosen_rule.get("id", "rule")),
            reason=str(chosen_rule.get("reason", "")),
            trace=tuple(trace),
        )


def _clip01(value: float) -> float:
    """値を [0, 1] にクリップする。"""
    return min(max(float(value), 0.0), 1.0)


def _answer_noul_prob(answer: Any) -> float:
    """noul 回答辞書から True 確率を取り出す。"""
    if not isinstance(answer, dict):
        return 0.5
    for key in ("probability", "noul", "prob", "confidence"):
        if key in answer:
            try:
                return _clip01(float(answer[key]))
            except (TypeError, ValueError):
                return 0.5
    return 0.5


def _question_failure_prob(spec: Dict[str, Any], answer: Any) -> float:
    """質問仕様と回答から失敗（違反・defect）確率を返す。

    回答が欠落している場合は保守的に 1.0（未知=危険）を返す。
    """
    if not isinstance(answer, dict):
        return 1.0
    q_type = str(spec.get("type", "noul"))
    if q_type == "noul":
        p_true = _answer_noul_prob(answer)
        polarity = str(spec.get("polarity", "fail_if_true"))
        if polarity == "fail_if_false":
            return _clip01(1.0 - p_true)
        return p_true
    if q_type == "choice":
        probs = answer.get("probabilities")
        if not isinstance(probs, dict) or not probs:
            choice = answer.get("choice")
            if spec.get("safe_choices") and choice is not None:
                return 0.0 if choice in spec.get("safe_choices", []) else 1.0
            if spec.get("failure_choices") and choice is not None:
                return 1.0 if choice in spec.get("failure_choices", []) else 0.0
            return 0.5
        safe_choices = spec.get("safe_choices")
        failure_choices = spec.get("failure_choices")
        if isinstance(safe_choices, list) and safe_choices:
            return _clip01(1.0 - sum(float(probs.get(c, 0.0)) for c in safe_choices))
        if isinstance(failure_choices, list) and failure_choices:
            return _clip01(sum(float(probs.get(c, 0.0)) for c in failure_choices))
        return _clip01(1.0 - max(float(v) for v in probs.values()))
    if q_type == "score":
        try:
            raw_score = answer.get("score")
            if raw_score is None:
                raw_score = answer.get("probability")
            if raw_score is None:
                raw_score = 0.5
            return _clip01(1.0 - float(raw_score))
        except (TypeError, ValueError):
            return 1.0
    return 0.5


def _score_answers(
    questions: Dict[str, Dict[str, Any]],
    answers: Dict[str, Dict[str, Any]],
) -> Tuple[Dict[str, float], float]:
    """全質問の失敗確率とリスクスコア（最大失敗確率）を計算する。"""
    failure_probs: Dict[str, float] = {}
    for qid, spec in questions.items():
        if not isinstance(spec, dict):
            continue
        failure_probs[qid] = _question_failure_prob(spec, answers.get(qid))
    score = max(failure_probs.values()) if failure_probs else 0.0
    return failure_probs, score


@dataclass(frozen=True)
class _OodResult:
    flag: bool
    probability: Optional[float]
    reason: str


def _evaluate_ood(
    checklist: Dict[str, Any],
    questions: Dict[str, Dict[str, Any]],
    answers: Dict[str, Dict[str, Any]],
) -> _OodResult:
    """OOD 判定（is_review_document 等の安全側確率）を評価する。"""
    ood_q = checklist.get("ood_question")
    if not ood_q and "is_review_document" in questions:
        ood_q = "is_review_document"
    if not ood_q or ood_q not in questions:
        return _OodResult(flag=False, probability=None, reason="")
    spec = questions[ood_q]
    if not isinstance(spec, dict):
        return _OodResult(flag=False, probability=None, reason="")
    threshold = float(checklist.get("ood_threshold", 0.5))
    answer = answers.get(ood_q)
    if not isinstance(answer, dict):
        return _OodResult(flag=True, probability=1.0, reason=f"{ood_q}_missing")
    if str(spec.get("type", "noul")) == "noul":
        p_true = _answer_noul_prob(answer)
        ood_prob = 1.0 - p_true
        flag = p_true < threshold
        return _OodResult(
            flag=bool(flag),
            probability=ood_prob,
            reason="" if not flag else f"{ood_q}_prob_below_{threshold}",
        )
    return _OodResult(flag=False, probability=None, reason="")


def _parse_threshold(bundle: GateBundle) -> Tuple[Optional[float], Optional[ConformalThreshold], str]:
    """バンドルから主 alpha の閾値を復元する。"""
    conf = bundle.conformal or {}
    try:
        alpha_primary = float(conf.get("alpha_primary", 0.05))
    except (TypeError, ValueError):
        return None, None, "invalid_alpha_primary"
    raw_thresholds = conf.get("thresholds") or {}
    lam: Optional[float] = None
    if isinstance(raw_thresholds, dict):
        for key, value in raw_thresholds.items():
            try:
                if abs(float(key) - alpha_primary) < 1e-12:
                    lam = float(value)
                    break
            except (TypeError, ValueError):
                continue
    if lam is None:
        return alpha_primary, None, "threshold_missing"
    try:
        n_cal = int(conf.get("n_calibration", conf.get("n_cal", 0)))
    except (TypeError, ValueError):
        n_cal = 0
    required = n_min(alpha_primary)
    if n_cal < required:
        return alpha_primary, None, "insufficient_calibration"
    max_false = max_admissible_false_approvals(n_cal, alpha_primary)
    threshold = ConformalThreshold(
        alpha=alpha_primary,
        lam=lam,
        n_cal=n_cal,
        n_min=required,
        empirical_risk=float(conf.get("empirical_calibration_risk", conf.get("empirical_risk", 0.0))),
        coverage_cal=float(conf.get("coverage_calibration", 1.0)),
        max_false_approvals=max_false,
        admissible=True,
    )
    return alpha_primary, threshold, ""


class Gatekeeper:
    """4 層ハイブリッド判定エンジン（純粋コア）。"""

    def __init__(
        self,
        bundle: GateBundle,
        policy: Optional[MaturityPolicy] = None,
        oracle_fn: Optional[OracleFn] = None,
        clock_fn: Optional[ClockFn] = None,
    ) -> None:
        self.bundle = bundle
        mat = bundle.maturity or {}
        self.policy = policy or MaturityPolicy.from_dict(mat.get("policy") if isinstance(mat.get("policy"), dict) else {})
        self._oracle_fn = oracle_fn
        self._clock_fn = clock_fn
        self._guard = Layer1Guard(bundle.rules)
        self._decision_counter = 0
        level = parse_maturity_level(mat.get("level", "L1_SHADOW"))
        scope = MaturityScope.from_dict(mat.get("scope") if isinstance(mat.get("scope"), dict) else {})
        self.maturity_state = MaturityState(level=level, scope=scope)
        self.alpha_primary, self.threshold, self._threshold_error = _parse_threshold(bundle)
        reject = (bundle.conformal or {}).get("reject_threshold")
        self.reject_threshold: Optional[float] = None
        if reject is not None:
            try:
                self.reject_threshold = float(reject)
            except (TypeError, ValueError):
                self.reject_threshold = None
        sprt_raw = mat.get("sprt")
        sprt: Dict[str, Any] = sprt_raw if isinstance(sprt_raw, dict) else {}
        alpha_s = float(sprt.get("alpha_s", 0.01))
        beta_s = float(sprt.get("beta_s", 0.10))
        self._beta_upper = math.log((1.0 - beta_s) / alpha_s)
        self._beta_lower = math.log(beta_s / (1.0 - alpha_s))
        self._bundle_hash = bundle.bundle_hash or compute_bundle_hash(bundle.to_dict())

    @property
    def guard(self) -> Layer1Guard:
        """Layer 1 決定論ガード。"""
        return self._guard

    def apply_demotion(self, trigger: str, reason: str = "") -> MaturityState:
        """監査 SPRT 警報等による自動降格を成熟度状態へ適用する。"""
        self.maturity_state = demote(self.maturity_state, trigger, reason)
        return self.maturity_state

    def _next_ids(self) -> Tuple[str, str, str]:
        self._decision_counter += 1
        decision_id = f"dec_{self._decision_counter:04d}"
        audit_ref = f"audit_{self._decision_counter:04d}"
        ts = self._clock_fn() if self._clock_fn is not None else ""
        return decision_id, audit_ref, ts

    def _drift_dict(self, request: GateRequest) -> Dict[str, Any]:
        return {
            "beta_sprt_status": "continue",
            "cumulative_llr": 0.0,
            "upper_bound": round(self._beta_upper, 6),
            "lower_bound": round(self._beta_lower, 6),
            "bernoulli_status": "continue",
            "last_audit_seq": int(request.metadata.get("audit_seq", 0) or 0),
        }

    def _conformal_dict(self) -> Dict[str, Any]:
        if self.threshold is None:
            try:
                alpha = float(self.alpha_primary if self.alpha_primary is not None else 0.05)
            except (TypeError, ValueError):
                alpha = 0.05
            return {
                "alpha": alpha,
                "threshold_lambda": None,
                "n_calibration": 0,
                "n_min": n_min(alpha),
                "empirical_calibration_risk": 0.0,
                "valid": False,
            }
        return self.threshold.to_dict()

    def _evidence_list(self, request: GateRequest) -> List[Dict[str, Any]]:
        entries = (self.bundle.evidence_manifest or {}).get("entries") or []
        by_id: Dict[str, Dict[str, Any]] = {}
        for entry in entries:
            if isinstance(entry, dict) and "entry_id" in entry:
                by_id[str(entry["entry_id"])] = entry
        out: List[Dict[str, Any]] = []
        for eid in request.evidence_ids:
            entry = by_id.get(str(eid))
            if entry is None:
                continue
            out.append({
                "entry_id": str(entry.get("entry_id", eid)),
                "version": str(entry.get("version", "")),
                "valid_from": entry.get("valid_from"),
                "valid_to": entry.get("valid_to"),
                "source_sha256": str(entry.get("source_sha256", "")),
                "sensitivity": str(entry.get("sensitivity", "")),
            })
        return out

    def _matched_support_count(self, request: GateRequest) -> int:
        explicit = request.metadata.get("evidence_support_count")
        if explicit is not None:
            try:
                return int(explicit)
            except (TypeError, ValueError):
                return 0
        return len(self._evidence_list(request))

    def _base_certificate(
        self,
        *,
        decision_id: str,
        audit_ref: str,
        timestamp: str,
        request: GateRequest,
        action: str,
        route_layer: str,
        score: Optional[float],
        threshold_lam: Optional[float],
        ood: _OodResult,
        escalation: Dict[str, Any],
        privacy: Dict[str, Any],
        rationale: str,
        failure_probs: Optional[Dict[str, float]] = None,
        evidence: Optional[List[Dict[str, Any]]] = None,
    ) -> TrustCertificate:
        scores_dict: Dict[str, Any] = {
            "risk_score": None if score is None else round(float(score), 8),
            "ood_probability": None if ood.probability is None else round(float(ood.probability), 8),
            "checklist_max_fail_probability": None if score is None else round(float(score), 8),
        }
        if failure_probs:
            scores_dict["per_check"] = {k: round(v, 8) for k, v in failure_probs.items()}
        cost = {"input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0.0, "latency_ms": 0.0}
        meta_cost = request.metadata.get("cost")
        if isinstance(meta_cost, dict):
            cost.update(meta_cost)
        state = self.maturity_state
        return TrustCertificate(
            certificate_version="p4-trust-cert-1.0",
            decision_id=decision_id,
            timestamp_utc=timestamp,
            case_id=request.case_id,
            action=action,
            route_layer=route_layer,
            scope=request.scope.to_dict(),
            maturity={
                "level": state.level.value,
                "scope_state": "certified" if state.level in (
                    MaturityLevel.L2_LIMITED_AUTO,
                    MaturityLevel.L3_BOUNDED_AUTONOMOUS,
                ) else ("shadow" if state.level == MaturityLevel.L1_SHADOW else "initial"),
            },
            conformal=self._conformal_dict(),
            scores=scores_dict,
            ood={"flag": ood.flag, "reason": ood.reason},
            evidence=tuple(evidence or []),
            escalation=escalation,
            privacy=privacy,
            drift=self._drift_dict(request),
            rationale=rationale,
            cost=cost,
            bundle_hash=self._bundle_hash,
            audit_ref=audit_ref,
        )

    def _decision(
        self,
        *,
        action: str,
        route_layer: str,
        score: Optional[float],
        threshold_lam: Optional[float],
        ood: _OodResult,
        escalation: Dict[str, Any],
        privacy: Dict[str, Any],
        certificate: TrustCertificate,
        reasons: List[str],
        local_only: bool = False,
    ) -> GateDecision:
        return GateDecision(
            action=action,
            route_layer=route_layer,
            score=score,
            threshold=threshold_lam,
            escalation=escalation,
            ood={"flag": ood.flag, "reason": ood.reason},
            certificate=certificate,
            reasons=tuple(reasons),
            local_only=local_only,
            confidential_transmissions=0,
        )

    def _privacy_decision(
        self,
        request: GateRequest,
        decision_id: str,
        audit_ref: str,
        timestamp: str,
        action: str,
        reason: str,
        rule_id: str,
        ocr_engine: str,
    ) -> GateDecision:
        privacy = {
            "mode": request.privacy_mode,
            "local_only": True,
            "confidential_external_transmissions": 0,
            "ocr_engine": ocr_engine,
        }
        ood = _OodResult(flag=False, probability=None, reason="")
        escalation = {"to": "none", "reason": reason}
        cert = self._base_certificate(
            decision_id=decision_id,
            audit_ref=audit_ref,
            timestamp=timestamp,
            request=request,
            action=action,
            route_layer="L1",
            score=None,
            threshold_lam=None,
            ood=ood,
            escalation=escalation,
            privacy=privacy,
            rationale=reason,
            failure_probs=None,
            evidence=self._evidence_list(request),
        )
        return self._decision(
            action=action,
            route_layer="L1",
            score=None,
            threshold_lam=None,
            ood=ood,
            escalation=escalation,
            privacy=privacy,
            certificate=cert,
            reasons=[f"{rule_id}: {reason}"],
            local_only=True,
        )

    def _strict_privacy_gate(
        self,
        request: GateRequest,
    ) -> Optional[Tuple[str, str, str]]:
        """strict_privacy / local_only の前段判定。ブロック時は (action, reason, rule_id) を返す。"""
        screen = request.metadata.get("local_screening")
        if not isinstance(screen, dict) or not screen.get("performed"):
            return ("DEFER", "local_screening_not_performed_fail_closed", "PRIVACY_LOCAL_FAIL_CLOSED")
        if not screen.get("ocr_ok") or not screen.get("e2b_ok"):
            return ("DEFER", "local_ocr_or_e2b_unavailable_fail_closed", "PRIVACY_LOCAL_FAIL_CLOSED")
        markers_text = _extract_observable_text(request)
        marker_hit = any(m.lower() in markers_text.lower() for m in DEFAULT_CONFIDENTIAL_MARKERS)
        if (
            bool(screen.get("e2b_confidential"))
            or bool(screen.get("markers_found"))
            or marker_hit
            or request.sensitivity.lower() in ("confidential", "personal")
        ):
            return ("DEFER", "confidential_detected_locally_no_cloud_egress", "PRIVACY_CONFIDENTIAL_BLOCK")
        if request.privacy_mode == "local_only":
            local_action = str(screen.get("local_decision", "DEFER")).upper()
            if local_action not in ("APPROVE", "REJECT", "DEFER"):
                local_action = "DEFER"
            return (local_action, str(screen.get("reason", "local_only_decision")), "PRIVACY_LOCAL_ONLY")
        return None

    def evaluate(self, request: GateRequest) -> GateDecision:
        """4 層パイプラインを実行し、GateDecision と Trust Certificate を返す。"""
        decision_id, audit_ref, timestamp = self._next_ids()
        ocr_engine = str(request.metadata.get("ocr_engine", ""))

        # --- 3 層プライバシー境界（strict / local_only） --------------------
        if request.privacy_mode in ("strict_privacy", "local_only"):
            screen = request.metadata.get("local_screening")
            if isinstance(screen, dict):
                ocr_engine = str(screen.get("ocr_engine", ocr_engine))
            blocked = self._strict_privacy_gate(request)
            if blocked is not None:
                action, reason, rule_id = blocked
                return self._privacy_decision(
                    request, decision_id, audit_ref, timestamp, action, reason, rule_id, ocr_engine
                )
            # strict_privacy で非機密と確定: 以降のクラウド判定へ進む
            if request.privacy_mode == "local_only":  # pragma: no cover - 上で必ず返る
                return self._privacy_decision(
                    request, decision_id, audit_ref, timestamp, "DEFER",
                    "local_only_fallback", "PRIVACY_LOCAL_ONLY", ocr_engine,
                )

        # --- Layer 1: 決定論ガード -----------------------------------------
        l1 = self._guard.check(request)
        if not l1.passed:
            action = l1.action or "DEFER"
            reason = l1.reason or l1.rule_id
            privacy = {
                "mode": request.privacy_mode,
                "local_only": False,
                "confidential_external_transmissions": 0,
                "ocr_engine": ocr_engine,
            }
            ood = _OodResult(flag=False, probability=None, reason="")
            escalation = {"to": "none", "reason": f"layer1_{action.lower()}"}
            cert = self._base_certificate(
                decision_id=decision_id,
                audit_ref=audit_ref,
                timestamp=timestamp,
                request=request,
                action=action,
                route_layer="L1",
                score=None,
                threshold_lam=None,
                ood=ood,
                escalation=escalation,
                privacy=privacy,
                rationale=reason,
                failure_probs=None,
                evidence=self._evidence_list(request),
            )
            return self._decision(
                action=action,
                route_layer="L1",
                score=None,
                threshold_lam=None,
                ood=ood,
                escalation=escalation,
                privacy=privacy,
                certificate=cert,
                reasons=[f"Layer1 {l1.rule_id}: {reason}"],
            )

        # --- 根拠不在（Unwritten Policy）: 必須 DEFER ----------------------
        if request.metadata.get("require_evidence", True):
            if self._matched_support_count(request) <= 0:
                privacy = {
                    "mode": request.privacy_mode,
                    "local_only": False,
                    "confidential_external_transmissions": 0,
                    "ocr_engine": ocr_engine,
                }
                ood = _OodResult(flag=False, probability=None, reason="")
                escalation = {"to": "none", "reason": "evidence_missing"}
                reason = "no_evidence_support_mandatory_defer"
                cert = self._base_certificate(
                    decision_id=decision_id,
                    audit_ref=audit_ref,
                    timestamp=timestamp,
                    request=request,
                    action="DEFER",
                    route_layer="L1",
                    score=None,
                    threshold_lam=None,
                    ood=ood,
                    escalation=escalation,
                    privacy=privacy,
                    rationale=reason,
                    failure_probs=None,
                    evidence=self._evidence_list(request),
                )
                return self._decision(
                    action="DEFER",
                    route_layer="L1",
                    score=None,
                    threshold_lam=None,
                    ood=ood,
                    escalation=escalation,
                    privacy=privacy,
                    certificate=cert,
                    reasons=["EVIDENCE_MISSING: no_evidence_support_mandatory_defer"],
                )

        # --- Layer 1.5: マルチモーダル決定モデル --------------------------
        privacy = {
            "mode": request.privacy_mode,
            "local_only": False,
            "confidential_external_transmissions": 0,
            "ocr_engine": ocr_engine,
        }
        questions = (self.bundle.checklist or {}).get("questions") or {}
        if not isinstance(questions, dict):
            questions = {}
        if self._oracle_fn is None:
            reason = "oracle_fn_not_configured_fail_closed"
            ood = _OodResult(flag=False, probability=None, reason=reason)
            escalation = {"to": "none", "reason": reason}
            cert = self._base_certificate(
                decision_id=decision_id, audit_ref=audit_ref, timestamp=timestamp,
                request=request, action="DEFER", route_layer="L1.5", score=None,
                threshold_lam=None, ood=ood, escalation=escalation, privacy=privacy,
                rationale=reason, failure_probs=None, evidence=self._evidence_list(request),
            )
            return self._decision(
                action="DEFER", route_layer="L1.5", score=None, threshold_lam=None,
                ood=ood, escalation=escalation, privacy=privacy, certificate=cert,
                reasons=[reason],
            )
        try:
            answers_l15 = self._oracle_fn(request, "L1.5", questions)
        except Exception as exc:  # noqa: BLE001 - fail-closed
            reason = f"layer1_5_oracle_error:{type(exc).__name__}"
            ood = _OodResult(flag=False, probability=None, reason=reason)
            escalation = {"to": "none", "reason": reason}
            cert = self._base_certificate(
                decision_id=decision_id, audit_ref=audit_ref, timestamp=timestamp,
                request=request, action="DEFER", route_layer="L1.5", score=None,
                threshold_lam=None, ood=ood, escalation=escalation, privacy=privacy,
                rationale=reason, failure_probs=None, evidence=self._evidence_list(request),
            )
            return self._decision(
                action="DEFER", route_layer="L1.5", score=None, threshold_lam=None,
                ood=ood, escalation=escalation, privacy=privacy, certificate=cert,
                reasons=[reason],
            )
        if not isinstance(answers_l15, dict):
            answers_l15 = {}
        failure_probs, score = _score_answers(questions, answers_l15)
        ood = _evaluate_ood(self.bundle.checklist or {}, questions, answers_l15)

        # --- エスカレーション判定 -> Layer 2 ------------------------------
        esc_cfg = (self.bundle.checklist or {}).get("escalation")
        if not isinstance(esc_cfg, dict):
            esc_cfg = {}
        escalate = bool(ood.flag) if esc_cfg.get("escalate_on_ood", True) else False
        esc_reason = ood.reason if ood.flag else ""
        if bool(request.metadata.get("force_escalate")):
            escalate = True
            esc_reason = esc_reason or "metadata_force_escalate"
        score_thr = esc_cfg.get("score_threshold")
        if score_thr is not None:
            try:
                if score > float(score_thr):
                    escalate = True
                    esc_reason = esc_reason or "score_above_escalation_threshold"
            except (TypeError, ValueError):
                pass
        band = esc_cfg.get("ambiguous_band")
        if isinstance(band, (list, tuple)) and len(band) == 2:
            lo, hi = float(band[0]), float(band[1])
            if any(lo <= p <= hi for p in failure_probs.values()):
                escalate = True
                esc_reason = esc_reason or "probability_in_ambiguous_band"

        escalation_dict: Dict[str, Any] = {"to": "none", "reason": ""}
        l2_recommendation = ""
        l2_meta: Dict[str, Any] = {}
        rationale_override = ""
        if escalate:
            escalation_dict = {"to": "L2", "reason": esc_reason or "escalated"}
            try:
                answers_l2 = self._oracle_fn(request, "L2", questions)
            except Exception as exc:  # noqa: BLE001 - fail-closed
                reason = f"layer2_oracle_error:{type(exc).__name__}"
                ood = _OodResult(flag=True, probability=ood.probability, reason=reason)
                cert = self._base_certificate(
                    decision_id=decision_id, audit_ref=audit_ref, timestamp=timestamp,
                    request=request, action="DEFER", route_layer="L2", score=score,
                    threshold_lam=self.threshold.lam if self.threshold else None,
                    ood=ood, escalation=escalation_dict, privacy=privacy,
                    rationale=reason, failure_probs=failure_probs,
                    evidence=self._evidence_list(request),
                )
                return self._decision(
                    action="DEFER", route_layer="L2", score=score,
                    threshold_lam=self.threshold.lam if self.threshold else None,
                    ood=ood, escalation=escalation_dict, privacy=privacy,
                    certificate=cert, reasons=[reason],
                )
            if not isinstance(answers_l2, dict):
                answers_l2 = {}
            merged = dict(answers_l15)
            for qid, answer in answers_l2.items():
                if qid in ("_meta", "_rationale"):
                    continue
                if isinstance(answer, dict):
                    merged[qid] = answer
            failure_probs, score = _score_answers(questions, merged)
            ood = _evaluate_ood(self.bundle.checklist or {}, questions, merged)
            meta_val = answers_l2.get("_meta")
            if isinstance(meta_val, dict):
                l2_meta = meta_val
            l2_recommendation = str(l2_meta.get("decision_recommendation", "")).upper()
            rationale_override = str(
                answers_l2.get("_rationale")
                or l2_meta.get("rationale_ja")
                or l2_meta.get("rationale")
                or ""
            )

        # --- Layer 3: Conformal + 成熟度ゲート -----------------------------
        lam_for_cert = self.threshold.lam if self.threshold is not None else None
        reasons: List[str] = []
        defer_cfg = (self.bundle.checklist or {}).get("defer_if_fail_probability")
        forced_defer_rule = ""
        if isinstance(defer_cfg, dict):
            for qid, threshold in defer_cfg.items():
                try:
                    if failure_probs.get(str(qid), 0.0) >= float(threshold):
                        forced_defer_rule = str(qid)
                        break
                except (TypeError, ValueError):
                    continue
        if l2_recommendation == "DEFER":
            action = "DEFER"
            reasons.append("layer2_recommended_defer")
        elif ood.flag:
            action = "DEFER"
            reasons.append("ood_flag_defer")
        elif forced_defer_rule:
            action = "DEFER"
            reasons.append(f"defer_rule_triggered:{forced_defer_rule}")
        elif self.threshold is None:
            action = "DEFER"
            reasons.append(f"no_valid_conformal_threshold:{self._threshold_error}")
        elif self.maturity_state.level not in (
            MaturityLevel.L2_LIMITED_AUTO,
            MaturityLevel.L3_BOUNDED_AUTONOMOUS,
        ):
            action = "DEFER"
            reasons.append(f"maturity_{self.maturity_state.level.value}_no_auto_decision")
        elif score <= self.threshold.lam:
            action = "APPROVE"
            reasons.append("score_le_conformal_lambda")
        elif self.reject_threshold is not None and score >= self.reject_threshold:
            action = "REJECT"
            reasons.append("score_ge_reject_threshold")
        else:
            action = "DEFER"
            reasons.append("score_in_defer_band")

        if action == "APPROVE":
            rationale = rationale_override or (
                f"risk_score={score:.4f} <= lambda={self.threshold.lam if self.threshold else None}"
            )
        elif action == "REJECT":
            rationale = rationale_override or f"risk_score={score:.4f} >= reject_threshold={self.reject_threshold}"
        else:
            rationale = rationale_override or f"DEFER: {reasons[0]}"

        cert = self._base_certificate(
            decision_id=decision_id,
            audit_ref=audit_ref,
            timestamp=timestamp,
            request=request,
            action=action,
            route_layer="L3",
            score=score,
            threshold_lam=lam_for_cert,
            ood=ood,
            escalation=escalation_dict,
            privacy=privacy,
            rationale=rationale,
            failure_probs=failure_probs,
            evidence=self._evidence_list(request),
        )
        return self._decision(
            action=action,
            route_layer="L3",
            score=score,
            threshold_lam=lam_for_cert,
            ood=ood,
            escalation=escalation_dict,
            privacy=privacy,
            certificate=cert,
            reasons=reasons,
        )
