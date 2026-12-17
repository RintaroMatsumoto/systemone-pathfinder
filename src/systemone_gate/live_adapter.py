# -*- coding: utf-8 -*-
"""Gatekeeper Layer 2 ライブ実行アダプタと親切 UX フォーマッタ（外部依存ゼロ）。

- ``build_live_oracle_fn``: ``systemone_pathfinder`` の ``DecisionClient`` と
  ``ModelCapabilities`` を接続し、Layer 1.5 共有メディア一括判定・事前モダリティガード・
  ``strict_privacy`` クラウド遮断・Layer 2 エスカレーション切替（``caller`` / ``internal`` / ``none``）を行う。
- ``format_gate_decision_friendly``: 専門用語（Conformal / lambda / SPRT 等）を
  人間向け画面から隠し、直感的なバッジ・要約・親エージェント引き継ぎ指示（``caller_handoff``）を付与する。
"""

from __future__ import annotations

import base64
import json
import os
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional

from systemone_pathfinder.capabilities import (
    ModelCapabilities,
    check_request_modalities,
    infer_model_capabilities,
)
from systemone_pathfinder.client import ContentPart, DecisionClient, StateInput
from systemone_pathfinder.config import PathfinderConfig, load_config
from systemone_pathfinder.providers import create_client

from .gatekeeper import GateRequest, OracleFn

EscalationMode = Literal["caller", "internal", "none"]
InternalVlmFn = Callable[[GateRequest, Dict[str, Dict[str, Any]]], Dict[str, Any]]


class UnsupportedModalityError(RuntimeError):
    """現在の判定モデルが未対応の添付モダリティを検出した際の事前遮断エラー。"""


class StrictPrivacyBlockedError(RuntimeError):
    """strict_privacy モードで外部（クラウド）デシジョナ送信を遮断した際のエラー。"""


def _build_decider_questions(questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """バンドルのチェックリスト定義を DecisionClient.decide 用辞書へ正規化する。"""
    out: Dict[str, Dict[str, Any]] = {}
    for qid, spec in questions.items():
        if not isinstance(spec, dict):
            continue
        q_type = str(spec.get("type", "noul")).lower()
        prompt = str(spec.get("question") or spec.get("prompt") or f"Does the request satisfy check '{qid}'?")
        if q_type == "choice":
            raw_choices = spec.get("choices")
            if not isinstance(raw_choices, list) or not raw_choices:
                safe_raw = spec.get("safe_choices")
                fail_raw = spec.get("failure_choices")
                safe: List[Any] = safe_raw if isinstance(safe_raw, list) else []
                fail: List[Any] = fail_raw if isinstance(fail_raw, list) else []
                raw_choices = list(dict.fromkeys([*safe, *fail])) or ["safe", "unsafe"]
            out[qid] = {"type": "choice", "question": prompt, "choices": [str(c) for c in raw_choices]}
        elif q_type == "score":
            out[qid] = {"type": "score", "question": prompt}
        else:
            out[qid] = {"type": "noul", "question": prompt}
    return out


def _build_state(request: GateRequest) -> StateInput:
    """GateRequest を DecisionClient 用のテキストまたは ContentPart 列へ変換する。"""
    text_body = request.text.strip() or f"(case_id={request.case_id})"
    if not request.parts:
        return text_body
    parts: List[ContentPart] = [ContentPart.text_part(text_body)]
    parts.extend(request.parts)
    return parts


def _call_internal_openai_vlm(
    request: GateRequest,
    questions: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """環境変数 GATE_SYSTEM2_* で設定された OpenAI 互換 VLM を stdlib で呼び出す。"""
    endpoint = os.getenv("GATE_SYSTEM2_ENDPOINT", "").strip().rstrip("/")
    model = os.getenv("GATE_SYSTEM2_MODEL", "").strip()
    api_key = os.getenv("GATE_SYSTEM2_API_KEY", "").strip()
    timeout_sec = float(os.getenv("GATE_SYSTEM2_TIMEOUT_SEC", "45.0"))
    if not endpoint or not model:
        return {
            "_meta": {
                "decision_recommendation": "DEFER",
                "handoff_to": "caller_vlm",
                "rationale_ja": (
                    "内部 System 2 VLM（GATE_SYSTEM2_ENDPOINT / GATE_SYSTEM2_MODEL）が未設定のため、"
                    "安全側 DEFER としました。"
                ),
            },
            "_rationale": "Internal System 2 VLM not configured; fail-closed DEFER.",
        }

    url = endpoint if endpoint.endswith("/chat/completions") else f"{endpoint}/chat/completions"
    q_list = [f"- {qid}: {spec.get('question') or qid}" for qid, spec in questions.items() if isinstance(spec, dict)]
    prompt_text = (
        "You are Layer 2 of an approval gatekeeper. Inspect the request and checklist, and return strict JSON:\n"
        '{"decision_recommendation": "APPROVE" | "REJECT" | "DEFER", "rationale_ja": "<concise Japanese reason>"}\n'
        f"Case ID: {request.case_id}\nRequest text:\n{request.text}\nChecklist:\n" + "\n".join(q_list)
    )
    content_blocks: List[Dict[str, Any]] = [{"type": "text", "text": prompt_text}]
    for part in request.parts:
        if part.kind == "image" and part.data is not None:
            b64 = base64.b64encode(part.data).decode("ascii")
            content_blocks.append({
                "type": "image_url",
                "image_url": {"url": f"data:{part.mime_type or 'image/png'};base64,{b64}"},
            })
        elif part.kind == "text" and part.text:
            content_blocks.append({"type": "text", "text": part.text})

    payload = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 512,
        "messages": [{"role": "user", "content": content_blocks}],
    }
    headers = {"Content-Type": "application/json", "User-Agent": "systemone-gate/0.5.0"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    choices = raw.get("choices") or []
    msg = (choices[0].get("message") or {}).get("content", "") if choices else ""
    text = str(msg).strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines).strip()
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Internal System 2 VLM did not return a JSON object")
    rec = str(parsed.get("decision_recommendation", "DEFER")).upper()
    if rec not in ("APPROVE", "REJECT", "DEFER"):
        rec = "DEFER"
    rationale = str(parsed.get("rationale_ja") or parsed.get("rationale") or "")
    return {
        "_meta": {"decision_recommendation": rec, "rationale_ja": rationale},
        "_rationale": rationale,
    }


def build_live_oracle_fn(
    client: DecisionClient,
    caps: ModelCapabilities,
    *,
    escalation_mode: EscalationMode = "caller",
    internal_vlm_fn: Optional[InternalVlmFn] = None,
) -> OracleFn:
    """実デシジョンモデルと 4 象限エスカレーション規約を結ぶ ``oracle_fn`` を生成する。"""
    if escalation_mode not in ("caller", "internal", "none"):
        raise ValueError(f"Unsupported escalation_mode={escalation_mode!r}. Use caller, internal, or none.")

    def _oracle(
        request: GateRequest,
        stage: str,
        questions: Dict[str, Dict[str, Any]],
    ) -> Dict[str, Dict[str, Any]]:
        if stage == "L1.5":
            if request.privacy_mode in ("strict_privacy", "local_only") and not caps.local_only:
                raise StrictPrivacyBlockedError(
                    f"strict_privacy_cloud_decider_blocked:provider={caps.provider}:model={caps.model}"
                )
            modality_check = check_request_modalities(caps, request.parts)
            if not modality_check.supported:
                raise UnsupportedModalityError(modality_check.reason)
            decider_questions = _build_decider_questions(questions)
            if not decider_questions:
                return {}
            resp = client.decide(state=_build_state(request), questions=decider_questions)
            return dict(resp.answers)

        if stage == "L2":
            if request.privacy_mode in ("strict_privacy", "local_only"):
                return {
                    "_meta": {
                        "decision_recommendation": "DEFER",
                        "handoff_to": "local_human",
                        "rationale_ja": "strict_privacy モードのため外部 VLM へ送信せずローカル確認（DEFER）としました。",
                        "rationale": "strict_privacy blocks external Layer 2 VLM escalation; fail-closed DEFER.",
                    },
                }
            if escalation_mode == "caller":
                return {
                    "_meta": {
                        "decision_recommendation": "DEFER",
                        "handoff_to": "caller_vlm",
                        "rationale_ja": (
                            "一次ゲート（Layer 1.5）で要精査と判定されたため、二重 VLM 課金を避け、"
                            "親エージェント（または担当者）の確認へ引き継ぎます。"
                        ),
                        "rationale": "Escalated from Layer 1.5 to caller for direct inspection (escalation_mode='caller').",
                    },
                }
            if escalation_mode == "none":
                return {
                    "_meta": {
                        "decision_recommendation": "DEFER",
                        "rationale_ja": "エスカレーション無効（escalation_mode='none'）のため安全側 DEFER としました。",
                        "rationale": "Escalation disabled (escalation_mode='none'); fail-closed DEFER.",
                    },
                }
            vlm_runner = internal_vlm_fn or _call_internal_openai_vlm
            return vlm_runner(request, questions)

        return {}

    return _oracle


def create_live_oracle_from_env(
    project_root: Optional[Path] = None,
    *,
    cfg: Optional[PathfinderConfig] = None,
    escalation_mode: EscalationMode = "caller",
    internal_vlm_fn: Optional[InternalVlmFn] = None,
) -> tuple[OracleFn, ModelCapabilities]:
    """`.env` / 環境変数（または明示 ``PathfinderConfig``）からライブ ``oracle_fn`` と能力情報を構築する。"""
    resolved_cfg = cfg if cfg is not None else load_config(project_root)
    caps = infer_model_capabilities(resolved_cfg.provider, resolved_cfg.model, resolved_cfg.endpoint)
    client = create_client(resolved_cfg)
    oracle_fn = build_live_oracle_fn(
        client,
        caps,
        escalation_mode=escalation_mode,
        internal_vlm_fn=internal_vlm_fn,
    )
    return oracle_fn, caps


def format_gate_decision_friendly(
    decision: Dict[str, Any],
    *,
    request: Optional[GateRequest] = None,
    live: bool = False,
    escalation_mode: str = "offline",
    decider_caps: Optional[ModelCapabilities] = None,
) -> Dict[str, Any]:
    """GateDecision 辞書に親切 UX バッジ・要約・親エージェント引き継ぎ情報を生成する。"""
    action = str(decision.get("action", "DEFER")).upper()
    reasons = [str(r) for r in (decision.get("reasons") or [])]
    reasons_joined = " ".join(reasons)
    raw_cert = decision.get("certificate")
    cert: Dict[str, Any] = raw_cert if isinstance(raw_cert, dict) else {}
    raw_scores = cert.get("scores")
    scores_block: Dict[str, Any] = raw_scores if isinstance(raw_scores, dict) else {}
    raw_per_check = scores_block.get("per_check")
    per_check: Dict[str, Any] = raw_per_check if isinstance(raw_per_check, dict) else {}
    raw_esc = decision.get("escalation")
    esc: Dict[str, Any] = raw_esc if isinstance(raw_esc, dict) else {}
    esc_reason = str(esc.get("reason", ""))
    rationale = str(cert.get("rationale", ""))

    attachments = [
        {"kind": p.kind, "filename": p.filename or f"attachment.{p.kind}", "mime_type": p.mime_type}
        for p in (request.parts if request is not None else ())
    ]
    suspect_checks = [
        {"check_id": k, "fail_probability": round(float(v), 4)}
        for k, v in sorted(per_check.items(), key=lambda kv: float(kv[1]), reverse=True)
        if float(v) >= 0.25
    ]

    handoff_needed = False
    handoff_reason = ""
    handoff_instruction = ""
    next_step_hint = ""

    if action == "APPROVE":
        badge = "✅ 承認可"
        summary = "✅ 承認可: チェック項目に不備は見つかりませんでした（詳細根拠は Trust Certificate に記録済み）。"
        next_step_hint = "このまま承認処理へ進めます。監査が必要な場合のみ certificate を提示してください。"
    elif action == "REJECT":
        badge = "🛑 差戻し"
        summary = f"🛑 差戻し: 規定違反または明確な不備を検出しました（理由: {rationale or reasons_joined or 'ルール不一致'}）。"
        next_step_hint = "不備内容を申請者へ返却してください。判断基準を修正したい場合は gate_teach を利用できます。"
    else:
        if (
            "StrictPrivacyBlockedError" in reasons_joined
            or "strict_privacy" in reasons_joined
            or "PRIVACY_LOCAL" in reasons_joined
        ):
            badge = "🔒 機密ガードによりローカル遮断"
            summary = (
                "🔒 機密保護のため自動処理を停止しました（外部モデルへの送信は 0 件）。"
                "ローカル閉域の判定モデルまたは担当者による直接確認が必要です。"
            )
            handoff_needed = True
            handoff_reason = "strict_privacy_blocked"
            handoff_instruction = "機密文書のため外部 API へ送信できません。ローカル環境で担当者が確認してください。"
            next_step_hint = "ローカル閉域エンドポイント（127.0.0.1）を設定するか、人間レビューへ回してください。"
        elif "UnsupportedModalityError" in reasons_joined:
            badge = "⚠️ 添付形式が現在のモデルに非対応"
            mdl_label = decider_caps.model if decider_caps is not None else "現在のモデル"
            summary = (
                f"⚠️ 現在の判定モデル（{mdl_label}）は添付ファイル形式に非対応のため安全側で保留しました。"
                "マルチモーダル対応モデル（gemini-decision-2 / gpt-6-luna-decision）へ切り替えるか、"
                "ローカル OCR / 親 VLM でテキスト抽出してから再評価してください。"
            )
            handoff_needed = True
            handoff_reason = "unsupported_modality"
            handoff_instruction = (
                "親エージェントが VLM の場合は添付ファイルを直接確認してください。"
                "テキスト専用の場合はローカル OCR またはマルチモーダル Decider へ切り替えてください。"
            )
            next_step_hint = "sys1_capabilities で対応モダリティを確認し、適切なモデルまたは親 VLM で確認してください。"
        elif "oracle_fn_not_configured_fail_closed" in reasons_joined or (not live and "answers" not in reasons_joined and decision.get("score") is None and "EVIDENCE_MISSING" not in reasons_joined and "L1" != decision.get("route_layer")):
            badge = "⚠️ モデル未実行（オフライン安全保留）"
            summary = (
                "⚠️ オフライン検証モードでモデル回答（answers）が未指定のため、安全側で保留（DEFER）しました。"
                "実モデルで自動審査するには `live=true`（CLI は `--live`）を指定してください。"
            )
            next_step_hint = "ライブ審査を行う場合は live=true（推奨: escalation_mode='caller'）で gate_evaluate を呼び出してください。"
        elif "EVIDENCE_MISSING" in reasons_joined:
            badge = "⚠️ 根拠資料不足のため要確認"
            summary = "⚠️ 審査の根拠となる規程・参照資料が紐づいていないため、自動承認せず確認待ち（DEFER）にしました。"
            handoff_needed = True
            handoff_reason = "evidence_missing"
            handoff_instruction = "該当する規程・根拠 ID を補完するか、担当者に判断を仰いでください。"
            next_step_hint = "evidence_ids とバンドルの根拠マニフェストを確認してください。"
        elif esc.get("to") == "L2" or "layer2_recommended_defer" in reasons_joined or "ood_flag_defer" in reasons_joined:
            badge = "⚠️ 上位・人間確認が必要（要精査）"
            top_items = ", ".join(f"{c['check_id']}({c['fail_probability']:.0%})" for c in suspect_checks[:3])
            detail = f" 注目項目: {top_items}。" if top_items else ""
            summary = f"⚠️ 一次チェックで迷いまたは想定外パターンを検出したため、安全側で保留しました。{detail}"
            handoff_needed = True
            handoff_reason = esc_reason or "layer2_defer"
            handoff_instruction = (
                "親エージェントが VLM の場合は添付ファイルと注目項目を直接精査し、最終判断または人間確認を提案してください。"
                "親エージェントがテキスト専用の場合は、担当者へ確認を依頼するか escalation_mode='internal'（内部 VLM 設定時）を利用してください。"
            )
            next_step_hint = "caller_handoff.suspect_checks と添付資料を確認し、必要なら人間レビューへ回してください。"
        else:
            badge = "⚠️ 安全確認のため保留（DEFER）"
            summary = (
                "⚠️ 自動承認の安全条件（較正データ量・成熟度・閾値等）を満たさないため、"
                "自動処理せず確認待ちにしました。"
            )
            handoff_needed = True
            handoff_reason = reasons[0] if reasons else "safety_defer"
            handoff_instruction = "判断の根拠（certificate.reasons）を確認のうえ、担当者が最終判断してください。"
            next_step_hint = "gate_trust_report でバンドルの較正・成熟度状態を確認できます。"

    return {
        "ux_badge": badge,
        "ux_summary": summary,
        "caller_handoff": {
            "needed": handoff_needed,
            "reason": handoff_reason,
            "escalation_mode": escalation_mode,
            "suspect_checks": suspect_checks,
            "attachments": attachments,
            "instruction": handoff_instruction,
        },
        "next_step_hint": next_step_hint,
    }
