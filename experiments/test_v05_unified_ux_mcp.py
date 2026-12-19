# -*- coding: utf-8 -*-
"""v0.5.0 統合 UX・4 象限能力宣言・ライブ Gatekeeper・統合 MCP ゲートウェイのテスト。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from systemone_gate.bundle import GateBundle, finalize_bundle, serialize_bundle  # noqa: E402
from systemone_gate.gatekeeper import GateRequest  # noqa: E402
from systemone_gate.live_adapter import build_live_oracle_fn  # noqa: E402
from systemone_gate.ops import evaluate_request  # noqa: E402
from systemone_pathfinder.capabilities import (  # noqa: E402
    build_capability_report,
    check_request_modalities,
    infer_model_capabilities,
    resolve_quadrant,
)
from systemone_pathfinder.client import ContentPart, MockDecisionClient, SystemOneResponse  # noqa: E402
from systemone_pathfinder.config import PathfinderConfig  # noqa: E402
from systemone_pathfinder.mcp_server import execute_tool as execute_core_tool  # noqa: E402
from systemone_pathfinder.sys1_cli import main as sys1_main  # noqa: E402
from systemone_pathfinder.unified_mcp import (  # noqa: E402
    execute_unified_tool,
    get_unified_tools_schema,
    handle_unified_jsonrpc_message,
    parse_profiles,
)


def _mock_cfg(provider: str = "mock", model: str = "mock", endpoint: str = "") -> PathfinderConfig:
    return PathfinderConfig(
        provider=provider,  # type: ignore[arg-type]
        endpoint=endpoint,
        model=model,
        api_key="",
        timeout_sec=10.0,
        temperature=1.0,
        prob_epsilon=1e-6,
        stop_threshold=0.75,
        max_expansions=10,
        max_depth=3,
    )


def _sample_bundle(*, escalate_band: bool = False) -> GateBundle:
    checklist = {
        "checklist_id": "v05_test",
        "questions": {
            "is_review_document": {
                "type": "noul",
                "polarity": "fail_if_false",
                "question": "Is this a valid approval application document?",
            },
            "amount_consistent": {
                "type": "noul",
                "polarity": "fail_if_false",
                "question": "Are the stated amounts consistent?",
            },
        },
        "ood_question": "is_review_document",
        "ood_threshold": 0.5,
        "defer_if_fail_probability": {"is_review_document": 0.5},
    }
    if escalate_band:
        checklist["escalation"] = {
            "escalate_on_ood": True,
            "ambiguous_band": [0.25, 0.75],
            "score_threshold": 0.4,
        }
    return finalize_bundle(
        GateBundle(
            bundle_id="v05_gate_test",
            rules=[],
            checklist=checklist,
            evidence_manifest={"entries": [{"entry_id": "ev_1", "sensitivity": "internal", "valid_from": "2026-01-01"}]},
            conformal={
                "alpha_primary": 0.05,
                "thresholds": {"0.05": 0.2},
                "n_calibration": 100,
                "empirical_calibration_risk": 0.0,
                "reject_threshold": 0.85,
            },
            maturity={"level": "L2_LIMITED_AUTO", "policy": {}, "sprt": {"alpha_s": 0.01, "beta_s": 0.10}},
            providers={"decision": "mock", "system2": "mock", "env_refs": []},
            pricing={},
        )
    )


class _FixedProbClient(MockDecisionClient):
    """テスト用の固定確率クライアント。"""

    def __init__(self, prob: float) -> None:
        super().__init__()
        self._prob = prob
        self.calls = 0

    def decide(self, state, questions, temperature: float = 1.0) -> SystemOneResponse:
        self.calls += 1
        answers = {qid: {"probability": self._prob, "confidence": self._prob} for qid in questions}
        return SystemOneResponse(answers=answers, latency_ms=1.0, input_tokens=1200, output_tokens=0)


class TestCapabilityRegistryAndQuadrants(unittest.TestCase):
    """モデル能力推論・4 象限分類・事前モダリティガードの検証。"""

    def test_infer_known_and_unknown_models(self) -> None:
        e2b = infer_model_capabilities("systemone", "strands-decider-e2b", "http://127.0.0.1:8001")
        self.assertFalse(e2b.is_multimodal)
        self.assertTrue(e2b.local_only)
        self.assertEqual(e2b.recommended_query_language, "en_or_bilingual")

        d2 = infer_model_capabilities("systemone", "gemini-decision-2", "https://opencode.ai/inference/go")
        self.assertTrue(d2.is_multimodal)
        self.assertFalse(d2.local_only)
        self.assertEqual(d2.min_image_long_edge_px, 512)

        luna = infer_model_capabilities("systemone", "gpt-6-luna-decision", "https://opencode.ai/inference/go")
        self.assertTrue(luna.is_multimodal)

        unk = infer_model_capabilities("systemone", "future-model-x", "https://example.invalid")
        self.assertFalse(unk.is_multimodal)

        with mock.patch.dict(os.environ, {"DECIDER_MODALITIES": "image,pdf"}):
            overridden = infer_model_capabilities("systemone", "future-model-x", "https://example.invalid")
            self.assertEqual(overridden.modalities, ("text", "image", "pdf"))
            self.assertTrue(overridden.is_multimodal)

    def test_four_quadrants(self) -> None:
        text_caps = infer_model_capabilities("systemone", "strands-decider-e2b", "http://127.0.0.1:8001")
        mm_caps = infer_model_capabilities("gemini", "gemini-decision-2", "https://generativelanguage.googleapis.com")

        q1 = resolve_quadrant(text_caps, caller_modalities=("text",), system2_configured=False)
        self.assertEqual(q1.quadrant, "Q1_TEXT_DECIDER__TEXT_LLM")
        self.assertEqual(q1.recommended_gate_escalation_mode, "none")

        q2 = resolve_quadrant(text_caps, caller_modalities=("text", "image"), system2_configured=False)
        self.assertEqual(q2.quadrant, "Q2_TEXT_DECIDER__VLM_CALLER")
        self.assertEqual(q2.recommended_gate_escalation_mode, "caller")

        q3 = resolve_quadrant(mm_caps, caller_modalities=("text",), system2_configured=True)
        self.assertEqual(q3.quadrant, "Q3_MM_DECIDER__TEXT_LLM")
        self.assertEqual(q3.recommended_gate_escalation_mode, "internal")

        q4 = resolve_quadrant(mm_caps, caller_modalities=("text", "image", "pdf"), system2_configured=True)
        self.assertEqual(q4.quadrant, "Q4_MM_DECIDER__VLM_CALLER")
        self.assertEqual(q4.recommended_gate_escalation_mode, "caller")

    def test_preflight_modality_guard(self) -> None:
        text_caps = infer_model_capabilities("systemone", "strands-decider-e2b", "http://127.0.0.1:8001")
        mm_caps = infer_model_capabilities("gemini", "gemini-decision-2", "https://generativelanguage.googleapis.com")
        img_part = ContentPart.image(b"\x89PNG\r\n\x1a\n", filename="scan.png")

        res_block = check_request_modalities(text_caps, [img_part])
        self.assertFalse(res_block.supported)
        self.assertIn("image", res_block.unsupported_modalities)
        self.assertIn("unsupported_modality", res_block.reason)

        res_ok = check_request_modalities(mm_caps, [img_part])
        self.assertTrue(res_ok.supported)


class TestSkippedMediaVisibility(unittest.TestCase):
    """テキスト専用整理ツールが非テキストファイルを無言スキップせず可視化すること。"""

    def test_sort_and_curate_report_skipped_media(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.md").write_text("# Draft 1\ninitial setup notes", encoding="utf-8")
            (root / "b.md").write_text("# Draft 2\nfinal approved spec", encoding="utf-8")
            (root / "receipt.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (root / "contract.pdf").write_bytes(b"%PDF-1.4\n")

            cfg = _mock_cfg()
            sort_out = execute_core_tool("sort_documents", {"directory": str(root), "criterion": "draft to final"}, cfg)
            self.assertEqual(sort_out["skipped_media"], {".pdf": 1, ".png": 1})
            self.assertIn("2 件", sort_out["skipped_media_note"])
            self.assertIn("gate_evaluate", sort_out["ux_summary"])

            curate_out = execute_core_tool("curate_for_rag", {"directory": str(root)}, cfg)
            self.assertEqual(curate_out["skipped_media"], {".pdf": 1, ".png": 1})
            self.assertIn("2 件", curate_out["friendly_report"])


class TestLiveGatekeeperAdapterAndUxSummary(unittest.TestCase):
    """sys1-gate のライブ実行・4 象限引き継ぎ・プライバシー遮断・親切 UX。"""

    def _req(self, *, privacy_mode: str = "standard", with_image: bool = False) -> GateRequest:
        parts = (ContentPart.image(b"\x89PNG\r\n\x1a\n", filename="form.png"),) if with_image else ()
        return GateRequest(
            case_id="case_v05",
            text="申請書 100,000円 押印あり",
            parts=parts,
            evidence_ids=("ev_1",),
            privacy_mode=privacy_mode,
            metadata={"evidence_support_count": 1},
        )

    def test_offline_missing_answers_fails_closed_with_live_hint(self) -> None:
        out = evaluate_request(_sample_bundle(), self._req(), answers=None, live=False)
        self.assertEqual(out["action"], "DEFER")
        self.assertEqual(out["execution_mode"], "offline")
        self.assertIn("live=true", out["ux_summary"])

    def test_live_mock_approve_and_caller_handoff_on_escalation(self) -> None:
        bundle = _sample_bundle(escalate_band=True)
        # 高確信（p=0.95 -> fail=0.05 <= lambda=0.2）で APPROVE
        high_client = _FixedProbClient(0.95)
        caps = infer_model_capabilities("mock", "mock")
        with mock.patch("systemone_gate.live_adapter.create_client", return_value=high_client):
            out_ok = evaluate_request(bundle, self._req(with_image=True), live=True, escalation_mode="caller", cfg=_mock_cfg())
        self.assertEqual(out_ok["action"], "APPROVE")
        self.assertEqual(out_ok["execution_mode"], "live")
        self.assertEqual(out_ok["ux_badge"], "✅ 承認可")
        self.assertFalse(out_ok["caller_handoff"]["needed"])
        self.assertEqual(high_client.calls, 1)

        # 曖昧（p=0.55 -> fail=0.45、ambiguous_band [0.25, 0.75] に該当）で caller handoff
        mid_client = _FixedProbClient(0.55)
        with mock.patch("systemone_gate.live_adapter.create_client", return_value=mid_client):
            out_defer = evaluate_request(bundle, self._req(with_image=True), live=True, escalation_mode="caller", cfg=_mock_cfg())
        self.assertEqual(out_defer["action"], "DEFER")
        self.assertEqual(out_defer["escalation"]["to"], "L2")
        self.assertIn("layer2_recommended_defer", out_defer["reasons"])
        self.assertTrue(out_defer["caller_handoff"]["needed"])
        self.assertEqual(out_defer["caller_handoff"]["escalation_mode"], "caller")
        self.assertEqual(len(out_defer["caller_handoff"]["attachments"]), 1)
        self.assertTrue(len(out_defer["caller_handoff"]["suspect_checks"]) >= 1)
        self.assertEqual(caps.is_multimodal, True)

    def test_live_internal_vlm_callback_and_strict_privacy_cloud_block(self) -> None:
        bundle = _sample_bundle(escalate_band=True)
        mid_client = _FixedProbClient(0.55)

        def fake_internal_vlm(req: GateRequest, questions: dict) -> dict:
            return {
                "is_review_document": {"probability": 0.99, "confidence": 0.99},
                "amount_consistent": {"probability": 0.99, "confidence": 0.99},
                "_meta": {"decision_recommendation": "APPROVE", "rationale_ja": "画像上の金額と押印を目視一致確認"},
                "_rationale": "画像上の金額と押印を目視一致確認",
            }

        with mock.patch("systemone_gate.live_adapter.create_client", return_value=mid_client):
            out_int = evaluate_request(
                bundle,
                self._req(with_image=True),
                live=True,
                escalation_mode="internal",
                cfg=_mock_cfg(),
                internal_vlm_fn=fake_internal_vlm,
            )
        self.assertEqual(out_int["action"], "APPROVE")
        self.assertEqual(out_int["certificate"]["rationale"], "画像上の金額と押印を目視一致確認")

        # strict_privacy でローカル前段未実施（Layer 1）および前段通過後のクラウド Decider（Layer 1.5）の双方を遮断
        cloud_cfg = _mock_cfg(provider="gemini", model="gemini-decision-2", endpoint="https://generativelanguage.googleapis.com")
        spy_client = _FixedProbClient(0.99)
        with mock.patch("systemone_gate.live_adapter.create_client", return_value=spy_client):
            out_priv_l1 = evaluate_request(bundle, self._req(privacy_mode="strict_privacy"), live=True, cfg=cloud_cfg)
        self.assertEqual(out_priv_l1["action"], "DEFER")
        self.assertEqual(spy_client.calls, 0)
        self.assertEqual(out_priv_l1["caller_handoff"]["reason"], "strict_privacy_blocked")
        self.assertIn("🔒", out_priv_l1["ux_badge"])

        req_after_local = GateRequest(
            case_id="case_priv_l15",
            text="社内稟議",
            evidence_ids=("ev_1",),
            privacy_mode="strict_privacy",
            metadata={
                "evidence_support_count": 1,
                "local_screening": {"performed": True, "confidential": False, "ocr_engine": "rapidocr"},
            },
        )
        with mock.patch("systemone_gate.live_adapter.create_client", return_value=spy_client):
            out_priv_l15 = evaluate_request(bundle, req_after_local, live=True, cfg=cloud_cfg)
        self.assertEqual(out_priv_l15["action"], "DEFER")
        self.assertEqual(spy_client.calls, 0)
        self.assertEqual(out_priv_l15["caller_handoff"]["reason"], "strict_privacy_blocked")
        self.assertIn("🔒", out_priv_l15["ux_badge"])

    def test_live_text_only_decider_blocks_image_before_network(self) -> None:
        bundle = _sample_bundle()
        local_text_cfg = _mock_cfg(provider="systemone", model="strands-decider-e2b", endpoint="http://127.0.0.1:8001")
        spy_client = _FixedProbClient(0.99)
        with mock.patch("systemone_gate.live_adapter.create_client", return_value=spy_client):
            out = evaluate_request(bundle, self._req(with_image=True), live=True, cfg=local_text_cfg)
        self.assertEqual(out["action"], "DEFER")
        self.assertEqual(spy_client.calls, 0)
        self.assertEqual(out["caller_handoff"]["reason"], "unsupported_modality")
        self.assertIn("strands-decider-e2b", out["ux_summary"])

        # build_live_oracle_fn が不正 escalation_mode を弾くことも確認
        with self.assertRaises(ValueError):
            build_live_oracle_fn(spy_client, infer_model_capabilities("mock", "mock"), escalation_mode="bad")  # type: ignore[arg-type]


class TestUnifiedMcpGatewayAndSys1Cli(unittest.TestCase):
    """統合 MCP サーバー（sys1 mcp）と sys1 doctor CLI の E2E 検証。"""

    def test_profiles_and_tool_count(self) -> None:
        all_tools = get_unified_tools_schema(parse_profiles("all"))
        names = [t["name"] for t in all_tools]
        self.assertEqual(len(names), 21)
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(names[0], "sys1_capabilities")

        core_gate = get_unified_tools_schema(parse_profiles("core,gate"))
        self.assertEqual(len(core_gate), 16)
        self.assertNotIn("curate_memory", [t["name"] for t in core_gate])

        with self.assertRaises(ValueError):
            parse_profiles("unknown_profile")

    def test_unified_dispatch_across_all_domains(self) -> None:
        cfg = _mock_cfg(provider="mock", model="mock")
        cap = execute_unified_tool(
            "sys1_capabilities",
            {"caller_modalities": ["text", "image", "pdf"], "check_health": True},
            cfg,
        )
        self.assertEqual(cap["routing"]["quadrant"], "Q4_MM_DECIDER__VLM_CALLER")
        self.assertTrue(cap["decider"]["healthy"])

        hc = execute_unified_tool("health_check", {}, cfg)
        self.assertTrue(hc["healthy"])
        self.assertIn("capabilities", hc)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            bundle_p = tmp_p / "bundle.json"
            bundle_p.write_text(serialize_bundle(_sample_bundle()), encoding="utf-8")
            with mock.patch.dict(os.environ, {"DECIDER_PROVIDER": "mock", "DECIDER_MODEL": "mock"}):
                gate_out = execute_unified_tool(
                    "gate_evaluate",
                    {
                        "bundle_path": str(bundle_p),
                        "request": {
                            "case_id": "c_unified",
                            "text": "申請書",
                            "evidence_ids": ["ev_1"],
                            "metadata": {"evidence_support_count": 1},
                        },
                        "live": True,
                        "escalation_mode": "caller",
                    },
                    cfg,
                )
            self.assertEqual(gate_out["execution_mode"], "live")
            self.assertIn("ux_summary", gate_out)

            manifest_p = tmp_p / "manifest.json"
            manifest_p.write_text(json.dumps({"revision": 1, "decisions": [{"action": "keep"}]}), encoding="utf-8")
            mem_out = execute_unified_tool("memory_manifest", {"path": str(manifest_p)}, cfg)
            self.assertEqual(mem_out["total"], 1)

        # 未ロードプロファイルのツール呼び出しはエラーになる
        err = handle_unified_jsonrpc_message(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "curate_memory", "arguments": {}}},
            cfg,
            profiles=("core",),
        )
        assert err is not None
        self.assertIn("error", err)

    def test_sys1_doctor_and_unified_mcp_stdio_e2e(self) -> None:
        rc = sys1_main(["doctor", "--provider", "mock", "--caller-modalities", "text,image,pdf", "--check-health", "--json"])
        self.assertEqual(rc, 0)

        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "sys1_capabilities", "arguments": {"caller_modalities": ["text", "image"]}},
            }),
        ]
        proc = subprocess.run(
            [sys.executable, "-m", "systemone_pathfinder.sys1_cli", "mcp", "--provider", "mock", "--profiles", "all"],
            input=("\n".join(lines) + "\n").encode("utf-8"),
            capture_output=True,
            timeout=30,
            check=False,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        out = [json.loads(x) for x in proc.stdout.decode("utf-8").splitlines() if x.strip()]
        self.assertEqual(out[0]["result"]["serverInfo"]["name"], "systemone")
        self.assertEqual(len(out[1]["result"]["tools"]), 21)
        cap_payload = json.loads(out[2]["result"]["content"][0]["text"])
        self.assertEqual(cap_payload["routing"]["quadrant"], "Q4_MM_DECIDER__VLM_CALLER")

    def test_all_four_skills_harmonized(self) -> None:
        for skill_name in ("ragless-tree-search", "decision-organizer", "memory-hygiene", "decision-gatekeeper"):
            p = ROOT / ".agents" / "skills" / skill_name / "SKILL.md"
            self.assertTrue(p.is_file(), f"missing skill: {skill_name}")
            txt = p.read_text(encoding="utf-8")
            self.assertIn("sys1_capabilities", txt, f"{skill_name} missing sys1_capabilities")
            self.assertIn("sys1 mcp", txt, f"{skill_name} missing unified sys1 mcp")

    def test_build_capability_report_has_no_secrets(self) -> None:
        cfg = _mock_cfg(provider="gemini", model="gemini-decision-2", endpoint="https://generativelanguage.googleapis.com")
        rep = build_capability_report(cfg, caller_modalities=("text", "image"))
        dumped = json.dumps(rep, ensure_ascii=False)
        self.assertNotIn("api_key", dumped.lower())


if __name__ == "__main__":
    unittest.main()
