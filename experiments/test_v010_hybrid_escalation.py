# -*- coding: utf-8 -*-
"""v0.10.0 Stage 2 純化 + Hybrid Conformal Escalation + EscalationClient のテスト。"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from systemone_memory.calibrate import calibrate_memory_gate, extract_review_template  # noqa: E402
from systemone_memory.conditional import (  # noqa: E402
    DEFAULT_POLICY_V010,
    DEFAULT_POLICY_V090,
    ESCALATION_MODES,
    KEEP_ONLY_PROMPT_VERSION,
    STAGE2_QUESTION_V010,
    STAGE2_QUESTION_V090,
    compute_scoring_spec_hash,
    expected_calibration_scope,
    load_conformal_state,
)
from systemone_memory.curate import build_stage2_batches, curate_memory  # noqa: E402
from systemone_memory.escalation import (  # noqa: E402
    CallableEscalator,
    DecisionClientEscalatorAdapter,
    ESCALATION_PROVIDERS,
    EscalationRequest,
    EscalationResponse,
    GeminiGenerateEscalator,
    OpenAICompatEscalator,
    create_escalator_from_env,
    wrap_callable_escalator,
)
from systemone_memory.store import FileMemoryStore, ManifestDecision, MemoryEntry, MemoryManifest  # noqa: E402
from systemone_pathfinder.client import MockDecisionClient, SystemOneResponse  # noqa: E402
from systemone_pathfinder.plan_tokens import (  # noqa: E402
    PlanTokenError,
    TOKEN_REUSED,
    consume_plan_token,
    issue_plan_token,
    reset_plan_token_store,
)
from systemone_pathfinder.capabilities import build_capability_report  # noqa: E402
from systemone_pathfinder.config import load_config  # noqa: E402
from dataclasses import replace  # noqa: E402


class BehaviorClient(MockDecisionClient):
    """Stage 2 と関係 probe の振る舞いをテスト用に制御するクライアント。"""

    _model = "mock-v010"

    def __init__(self, *, stage2_prob: float = 0.95, relation: str = "uncertain",
                 stage2_error: bool = False) -> None:
        super().__init__()
        self.stage2_prob = stage2_prob
        self.relation = relation
        self.stage2_error = stage2_error
        self.relation_calls = 0
        self.keep_calls = 0
        self.states: List[str] = []

    def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        text = state if isinstance(state, str) else "\n".join(
            getattr(p, "text", "") or "" for p in state if getattr(p, "kind", "") == "text"
        )
        self.states.append(text)
        answers: Dict[str, Any] = {}
        if any(str(k).startswith("keep_") for k in questions):
            self.keep_calls += 1
            if self.stage2_error:
                raise RuntimeError("simulated stage2 error")
            for k in questions:
                answers[k] = {"probability": self.stage2_prob, "confidence": self.stage2_prob}
            return SystemOneResponse(answers=answers, latency_ms=0.1)
        self.relation_calls += 1
        for qid, spec in questions.items():
            if spec.get("type") == "noul":
                answers[qid] = {"probability": 0.8, "confidence": 0.8}
                continue
            if self.relation == "coexist":
                probs = {
                    "A_supersedes_B": 0.02,
                    "B_supersedes_A": 0.02,
                    "coexists_conditional": 0.88,
                    "temporary_override": 0.04,
                    "unrelated_or_additive": 0.04,
                }
            elif self.relation == "revision":
                a_new = "NEW" in text.split("Memory B:")[0]
                b_new = "NEW" in text.split("Memory B:")[-1]
                if a_new and not b_new:
                    probs = {"A_supersedes_B": 0.92, "B_supersedes_A": 0.01, "coexists_conditional": 0.02,
                             "temporary_override": 0.02, "unrelated_or_additive": 0.03}
                elif b_new and not a_new:
                    probs = {"A_supersedes_B": 0.01, "B_supersedes_A": 0.92, "coexists_conditional": 0.02,
                             "temporary_override": 0.02, "unrelated_or_additive": 0.03}
                else:
                    probs = {"A_supersedes_B": 0.3, "B_supersedes_A": 0.3, "coexists_conditional": 0.2,
                             "temporary_override": 0.1, "unrelated_or_additive": 0.1}
            else:
                probs = {"A_supersedes_B": 0.3, "B_supersedes_A": 0.3, "coexists_conditional": 0.25,
                         "temporary_override": 0.1, "unrelated_or_additive": 0.05}
            answers[qid] = {"choice": max(probs, key=lambda k: probs[k]), "probabilities": probs}
        return SystemOneResponse(answers=answers, latency_ms=0.1)


class FakeEscalator:
    """Full/Keep-Only 用の決定論的 EscalationClient。"""

    def __init__(self, *, local_only: bool = False, model_name: str = "fake-s2",
                 keep_decision: str = "clear_keep", keep_conf: float = 0.9) -> None:
        self.local_only = local_only
        self.model_name = model_name
        self.keep_decision = keep_decision
        self.keep_conf = keep_conf
        self.requests: List[EscalationRequest] = []

    def escalate(self, request: EscalationRequest) -> EscalationResponse:
        self.requests.append(request)
        items: List[Dict[str, Any]] = []
        req_items = [dict(x) for x in request.items]
        if request.mode == "keep_only":
            for it in req_items:
                items.append({
                    "id": it["id"],
                    "decision": self.keep_decision,
                    "confidence": self.keep_conf,
                })
        else:
            for it in req_items:
                eid = str(it["id"])
                others = [str(x["id"]) for x in req_items if str(x["id"]) != eid]
                text = str(it.get("text", ""))
                if text.startswith("OLD") and others:
                    items.append({
                        "id": eid,
                        "decision": "archive_candidate",
                        "relation": "supersedes",
                        "supersedes_target": others[0],
                        "p_replaced": 0.9,
                        "confidence": 0.9,
                    })
                else:
                    items.append({
                        "id": eid,
                        "decision": "keep_clear",
                        "relation": "unrelated_or_additive",
                        "supersedes_target": None,
                        "p_replaced": 0.05,
                        "confidence": 0.9,
                    })
        return EscalationResponse(payload={"items": items}, model_name=self.model_name)


def _entries_pair(prefix: str = "e", topic: str = "ops") -> List[MemoryEntry]:
    return [
        MemoryEntry(id=f"{prefix}_old", text=f"OLD {prefix}: hotel cap is 8000 yen in this policy.", topic=topic),
        MemoryEntry(id=f"{prefix}_new", text=f"NEW {prefix}: hotel cap is 12000 yen in this policy.", topic=topic),
    ]


def _s1_hash(*, model: str = "mock-v010", policy: str = DEFAULT_POLICY_V010,
             batch_policy: str = "topic_disjoint") -> str:
    return compute_scoring_spec_hash(
        curation_policy_mode="conditional_v010",
        policy=policy,
        decider_model=model,
        cluster_linkage="complete",
        cluster_sim_threshold=0.50,
        max_cluster_size=12,
        tau_keep_clear=0.65,
        relation_probe_symmetric=True,
        relation_probe_temporal_mode="with_metadata",
        stage2_batch_policy=batch_policy,
        calibration_scope="s1_single",
    )


def _write_cal(path: Path, *, scope: str, hash_val: str, records: List[Dict[str, Any]],
               alpha: float = 0.05, extra: Dict[str, Any] | None = None) -> None:
    doc: Dict[str, Any] = {
        "schema_version": "2",
        "calibration_scope": scope,
        "escalation_mode": {"s1_single": "none", "hybrid_e2e_single": "full_archive_calibrated",
                            "hybrid_alpha_split": "full_archive_alpha_split"}[scope],
        "alpha": alpha,
        "scoring_spec_hash": hash_val,
        "records": records,
    }
    if extra:
        doc.update(extra)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _good_cal_records() -> List[Dict[str, Any]]:
    return (
        [{"id": f"s{i}", "risk_score": 0.05, "still_valid": False} for i in range(19)]
        + [{"id": "unsafe", "risk_score": 0.95, "still_valid": True}]
    )


class TestStage2V010(unittest.TestCase):
    def test_exact_texts_and_modes(self) -> None:
        self.assertIn("non-business filler", DEFAULT_POLICY_V010)
        self.assertNotIn("unrelated notes", DEFAULT_POLICY_V010)
        self.assertIn("non-business filler", STAGE2_QUESTION_V010)
        self.assertIn("durable facts", STAGE2_QUESTION_V090)
        self.assertIn("full_archive_alpha_split", ESCALATION_MODES)
        self.assertEqual(len(ESCALATION_PROVIDERS), 5)

    def test_topic_disjoint_never_batches_same_topic(self) -> None:
        entries = [
            MemoryEntry(id="a1", text="alpha policy cap 100 yen", topic="A"),
            MemoryEntry(id="a2", text="alpha policy cap 200 yen", topic="a"),
            MemoryEntry(id="b1", text="beta policy cap 300 yen", topic="B"),
            MemoryEntry(id="c1", text="gamma policy cap 400 yen", topic="C"),
        ]
        bodies = {e.id: e.text for e in entries}
        batches, info = build_stage2_batches(entries, bodies, batch_size=10, policy="topic_disjoint")
        for batch in batches:
            topics = [e.topic.lower() for e in batch]
            self.assertEqual(len(topics), len(set(topics)))
        self.assertEqual(sorted(e.id for b in batches for e in b), ["a1", "a2", "b1", "c1"])
        self.assertEqual(info["untagged_packed_calls"], 0)

    def test_untagged_anchor_disjoint_packing_and_forced_singletons(self) -> None:
        entries = [
            MemoryEntry(id="u1", text="hokkaido ferry schedule updated for winter", topic=""),
            MemoryEntry(id="u2", text="kyoto temple opening hours for visitors", topic=""),
            MemoryEntry(id="u3", text="hokkaido ferry schedule changed after storm", topic=""),
            MemoryEntry(id="u4", text="secret salary payroll detail", topic="", sensitivity="confidential"),
            MemoryEntry(id="u5", text="   ", topic=""),  # Stage0 would exclude; anchor_terms empty
            MemoryEntry(id="u6", text="osaka warehouse loading dock rules", topic="", media_kind="image"),
        ]
        bodies = {e.id: e.text for e in entries}
        batches, info = build_stage2_batches(entries, bodies, batch_size=10, policy="topic_disjoint")
        by_id = {e.id: b for b in batches for e in b}
        # u1 and u3 share anchors -> must not be in same batch
        b1 = [id(e) for b in batches for e in b if e.id in ("u1", "u3") and e in b]
        for b in batches:
            ids = {e.id for e in b}
            self.assertFalse({"u1", "u3"} <= ids)
        # confidential and media entries are forced singleton
        for forced in ("u4", "u5", "u6"):
            for b in batches:
                if any(e.id == forced for e in b):
                    self.assertEqual(len(b), 1, forced)
        # u1 and u2 can share if anchors disjoint
        self.assertTrue(any({e.id for e in b} == {"u1", "u2"} for b in batches) or len(batches) >= 3)
        self.assertGreaterEqual(info["untagged_packed_calls"], 3)

    def test_stage2_api_error_held_and_never_escalated(self) -> None:
        client = BehaviorClient(stage2_error=True)
        esc = FakeEscalator()
        res = curate_memory(client, _entries_pair(), max_api_calls=100, escalation_mode="full_archive_calibrated",
                            stage3_escalator=esc)
        self.assertEqual(res.stats["stage2_api_errors"], 2)
        self.assertEqual(res.stats["archived"], 0)
        self.assertEqual(res.stats["relation_probe_api_calls"], 0)
        self.assertEqual(len(esc.requests), 0)
        self.assertEqual({d.hold_reason for d in res.manifest.decisions}, {"stage2_api_error"})
        self.assertTrue(all(d.needs_review and d.action == "keep" for d in res.manifest.decisions))


class TestCalibrationScopeAndEscalation(unittest.TestCase):
    def test_scope_compat_ignores_raw_escalation_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cal.json"
            _write_cal(p, scope="s1_single", hash_val="h", records=_good_cal_records(),
                       extra={"escalation_mode": "full_archive_calibrated"})
            ok_none = load_conformal_state(str(p), alpha=0.05, expected_scoring_hash="h",
                                           escalation_mode="none", allow_schema1=False)
            ok_keep = load_conformal_state(str(p), alpha=0.05, expected_scoring_hash="h",
                                           escalation_mode="keep_only", allow_schema1=False)
            bad_e2e = load_conformal_state(str(p), alpha=0.05, expected_scoring_hash="h",
                                           escalation_mode="full_archive_calibrated", allow_schema1=False)
            self.assertTrue(ok_none["calibrated"])
            self.assertTrue(ok_keep["calibrated"])
            self.assertFalse(bad_e2e["calibrated"])
            self.assertEqual(bad_e2e["reason"], "calibration_scope_mismatch")
            self.assertEqual(expected_calibration_scope("keep_only"), "s1_single")
            self.assertEqual(expected_calibration_scope("full_archive_calibrated"), "hybrid_e2e_single")
            self.assertEqual(expected_calibration_scope("full_archive_alpha_split"), "hybrid_alpha_split")

    def test_keep_only_preserves_archives_and_clears_review(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cal = Path(td) / "cal.json"
            _write_cal(cal, scope="s1_single", hash_val=_s1_hash(), records=_good_cal_records())
            client = BehaviorClient(relation="uncertain")
            base = curate_memory(client, _entries_pair(), calibration_path=str(cal), max_api_calls=100)
            self.assertEqual(base.stats["archived"], 0)
            self.assertEqual(base.stats["hold_review"], 2)
            esc = FakeEscalator()
            keep = curate_memory(client, _entries_pair(), calibration_path=str(cal), max_api_calls=100,
                                 escalation_mode="keep_only", stage3_escalator=esc)
            self.assertTrue(keep.stats["conformal"]["calibrated"])
            self.assertEqual(keep.stats["archived"], 0)
            self.assertEqual(keep.stats["hold_review"], 0)
            self.assertEqual(keep.stats["escalation_cleared_review"], 2)
            self.assertEqual(len(esc.requests), 1)
            arch_base = {d.entry_id: (d.action, d.superseded_by) for d in base.manifest.decisions}
            arch_keep = {d.entry_id: (d.action, d.superseded_by) for d in keep.manifest.decisions}
            self.assertEqual(arch_base, arch_keep)
            cleared = [d for d in keep.manifest.decisions if d.escalation_cleared]
            self.assertEqual(len(cleared), 2)
            self.assertTrue(all(d.escalation_branch == "s2" and d.escalation_decision == "clear_keep" for d in cleared))

    def test_keep_only_uncalibrated_does_not_call_s2(self) -> None:
        esc = FakeEscalator()
        res = curate_memory(BehaviorClient(), _entries_pair(), max_api_calls=100,
                            escalation_mode="keep_only", stage3_escalator=esc)
        self.assertEqual(len(esc.requests), 0)
        self.assertEqual(res.stats["archived"], 0)
        self.assertEqual(res.stats["hold_review"], 2)

    def test_full_e2e_calibration_roundtrip_and_scope_hash(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cal = Path(td) / "e2e_cal.json"
            esc = FakeEscalator(model_name="fake-s2")
            # L0 full mode collects r_hyb scores in manifest
            l0 = curate_memory(BehaviorClient(relation="uncertain"), _entries_pair(), max_api_calls=100,
                               escalation_mode="full_archive_calibrated", stage3_escalator=esc)
            self.assertTrue(l0.stats["conformal"]["calibrated"] is False)
            self.assertEqual(l0.stats["conformal"]["calibration_scope"], "hybrid_e2e_single")
            self.assertEqual(l0.stats["escalation_calls"], 1)
            manifest_dict = {
                "dry_run": True,
                "stats": l0.stats,
                "manifest": l0.manifest.to_dict(),
                "reasons": l0.reasons,
            }
            tpl = extract_review_template(manifest_dict)
            self.assertEqual(tpl["calibration_scope"], "hybrid_e2e_single")
            recs = _good_cal_records()
            out = calibrate_memory_gate(manifest=manifest_dict, records=recs, apply=True, out_path=cal)
            self.assertTrue(out["calibrated"])
            self.assertTrue(out["written"])
            doc = json.loads(cal.read_text(encoding="utf-8"))
            self.assertEqual(doc["schema_version"], "2")
            self.assertEqual(doc["calibration_scope"], "hybrid_e2e_single")
            # runtime E2E with calibrated file: old S2 archive candidate r2=0.1 <= 0.5 -> archive
            res = curate_memory(BehaviorClient(relation="uncertain"), _entries_pair(),
                                calibration_path=str(cal), max_api_calls=100,
                                escalation_mode="full_archive_calibrated", stage3_escalator=esc)
            self.assertTrue(res.stats["conformal"]["calibrated"])
            self.assertEqual(res.stats["archived"], 1)
            archived = [d for d in res.manifest.decisions if d.action == "archive"]
            self.assertEqual(archived[0].entry_id, "e_old")
            self.assertEqual(archived[0].superseded_by, "e_new")
            self.assertEqual(archived[0].escalation_branch, "s2")
            # E2E calibration cannot be loaded by keep_only (scope mismatch -> L0)
            bad = curate_memory(BehaviorClient(relation="uncertain"), _entries_pair(),
                                calibration_path=str(cal), max_api_calls=100,
                                escalation_mode="keep_only", stage3_escalator=esc)
            self.assertFalse(bad.stats["conformal"]["calibrated"])
            self.assertEqual(bad.stats["conformal"]["reason"], "calibration_scope_mismatch")
            self.assertEqual(bad.stats["archived"], 0)

    def test_privacy_blocks_cloud_s2_and_strict_privacy(self) -> None:
        entries = [
            MemoryEntry(id="old", text="OLD secret: confidential memo.", topic="x", sensitivity="confidential"),
            MemoryEntry(id="new", text="NEW secret: confidential memo.", topic="x", sensitivity="confidential"),
        ]
        cloud = FakeEscalator(local_only=False)
        res = curate_memory(BehaviorClient(relation="uncertain"), entries, max_api_calls=100,
                            escalation_mode="full_archive_calibrated", stage3_escalator=cloud)
        self.assertEqual(len(cloud.requests), 0)
        self.assertEqual(res.stats["escalation_blocked_count"], 2)
        self.assertEqual({d.hold_reason for d in res.manifest.decisions},
                         {"confidential_escalation_blocked"})

        cloud2 = FakeEscalator(local_only=False)
        res2 = curate_memory(BehaviorClient(relation="uncertain"), _entries_pair(), max_api_calls=100,
                             escalation_mode="full_archive_calibrated", stage3_escalator=cloud2,
                             strict_privacy=True)
        self.assertEqual(len(cloud2.requests), 0)
        self.assertEqual({d.hold_reason for d in res2.manifest.decisions},
                         {"strict_privacy_escalation_blocked"})

        # local-only S2 is allowed under strict_privacy
        local = FakeEscalator(local_only=True)
        res3 = curate_memory(BehaviorClient(relation="uncertain"), entries, max_api_calls=100,
                             escalation_mode="full_archive_calibrated", stage3_escalator=local,
                             strict_privacy=True)
        self.assertEqual(len(local.requests), 1)
        self.assertGreater(res3.stats["escalation_calls"], 0)

    def test_alpha_split_fail_closed_when_branch2_insufficient_and_success_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Build split calibration JSON with explicit records
            from systemone_memory.conditional import expected_calibration_scope  # noqa: F401
            esc = FakeEscalator(model_name="fake-s2")
            l0 = curate_memory(BehaviorClient(relation="uncertain"), _entries_pair(), max_api_calls=100,
                               escalation_mode="full_archive_alpha_split", stage3_escalator=esc)
            stats = l0.stats
            hash_split = stats["conformal"]["scoring_spec_hash"]
            self.assertEqual(stats["conformal"]["calibration_scope"], "hybrid_alpha_split")
            self.assertEqual(stats["conformal"]["routing_floor"], 0.50)
            # enough records: 60 clusters, 120 records, half cal1/cal2
            recs: List[Dict[str, Any]] = []
            for i in range(80):
                split = "cal_1" if i < 40 else "cal_2"
                recs.append({
                    "id": f"c{i}", "risk_score": 0.05 + (i % 3) * 0.01,
                    "still_valid": (i % 4 == 0), "cluster_id": f"g{i // 2}",
                    "split": split,
                    "s1_risk_score": 0.05 if split == "cal_1" else 0.8,
                    "s2_risk_score": 0.05 if i % 4 else 0.95,
                    "s1_clear_keep": False, "s1_guard": False,
                    "s2_archive_candidate": True,
                })
            # make safe/unsafe distribution admissible: 40 cal1 with a few unsafe low scores?
            # Use all cal1 stale safe at 0.05, one unsafe at 0.95 (admissible for alpha .025 n=40)
            for i in range(40):
                recs[i]["s1_risk_score"] = 0.05
                recs[i]["still_valid"] = False
            recs[0]["still_valid"] = True
            recs[0]["s1_risk_score"] = 0.95
            # cal2 held records all s1=0.8; S2 scores low for stale safe, high for valid unsafe
            for i in range(40, 80):
                recs[i]["s2_archive_candidate"] = True
                recs[i]["still_valid"] = False
                recs[i]["s2_risk_score"] = 0.10
            recs[40]["still_valid"] = True
            recs[40]["s2_risk_score"] = 0.95
            cal = Path(td) / "split_cal.json"
            _write_cal(cal, scope="hybrid_alpha_split", hash_val=hash_split, records=recs,
                       extra={"alpha_s1": 0.025, "alpha_s2": 0.025, "routing_floor": 0.50,
                              "split_seed": 1})
            res = curate_memory(BehaviorClient(relation="uncertain"), _entries_pair(),
                                calibration_path=str(cal), max_api_calls=100,
                                escalation_mode="full_archive_alpha_split", stage3_escalator=esc)
            self.assertTrue(res.stats["conformal"]["calibrated"])
            self.assertFalse(res.stats["conformal"]["branch2_disabled"])
            # wrong floor -> calibration_invalid/L0
            res_bad = curate_memory(BehaviorClient(relation="uncertain"), _entries_pair(),
                                    calibration_path=str(cal), max_api_calls=100,
                                    max_archive_risk=0.4,
                                    escalation_mode="full_archive_alpha_split", stage3_escalator=esc)
            self.assertFalse(res_bad.stats["conformal"]["calibrated"])
            self.assertEqual(res_bad.stats["conformal"]["reason"], "calibration_invalid")
            # calibrate_memory_gate branch2 insufficient fail-closed (small records)
            small = Path(td) / "small.json"
            tpl = {
                "schema_version": "2",
                "calibration_scope": "hybrid_alpha_split",
                "escalation_mode": "full_archive_alpha_split",
                "alpha": 0.05,
                "scoring_spec_hash": hash_split,
                "records": [],
            }
            out = calibrate_memory_gate(manifest={"stats": stats, "manifest": {"decisions": []}},
                                        records=[
                                            {"id": "a", "risk_score": 0.1, "still_valid": False,
                                             "s1_risk_score": 0.1, "s2_risk_score": 1.0, "split": "cal_1",
                                             "s1_clear_keep": False, "s1_guard": False,
                                             "s2_archive_candidate": False},
                                        ],
                                        apply=True, out_path=small,
                                        alpha_s1=0.025, alpha_s2=0.025)
            self.assertFalse(out["calibrated"])
            self.assertFalse(small.exists())


class TestEscalationClients(unittest.TestCase):
    def test_callable_and_mock_env(self) -> None:
        req = EscalationRequest(mode="keep_only", prompt_version=KEEP_ONLY_PROMPT_VERSION,
                                state="state", items=({"id": "a", "text": "alpha"},))
        c = wrap_callable_escalator(lambda r: {"items": [{"id": "a", "decision": "clear_keep", "confidence": 0.9}]},
                                    model_name="custom", local_only=True)
        resp = c.escalate(req)
        self.assertIsInstance(resp, EscalationResponse)
        self.assertEqual(resp.payload["items"][0]["decision"], "clear_keep")
        self.assertTrue(c.local_only and c.model_name == "custom")

        esc = create_escalator_from_env({"MEMORY_ESCALATION_PROVIDER": "mock"})
        self.assertIsNotNone(esc)
        self.assertIsInstance(esc, DecisionClientEscalatorAdapter)
        self.assertTrue(esc.local_only)
        resp2 = esc.escalate(req)
        self.assertIn("items", resp2.payload)
        self.assertEqual(resp2.payload["items"][0]["decision"] in ("clear_keep", "still_uncertain"), True)

    def test_provider_validation_and_generation_configs(self) -> None:
        self.assertIsNone(create_escalator_from_env({}))
        with self.assertRaises(ValueError):
            create_escalator_from_env({"MEMORY_ESCALATION_PROVIDER": "bad"})
        with self.assertRaises(ValueError):
            GeminiGenerateEscalator(api_key="", model="gemini-3.8-flash")
        with self.assertRaises(ValueError):
            OpenAICompatEscalator(endpoint="", model="m")
        g = create_escalator_from_env({
            "MEMORY_ESCALATION_PROVIDER": "gemini_generate",
            "MEMORY_ESCALATION_MODEL": "gemini-3.8-flash",
            "MEMORY_ESCALATION_API_KEY": "test-key",
        })
        self.assertIsInstance(g, GeminiGenerateEscalator)
        self.assertFalse(g.local_only)
        o = create_escalator_from_env({
            "MEMORY_ESCALATION_PROVIDER": "openai_compat",
            "MEMORY_ESCALATION_MODEL": "local-model",
            "MEMORY_ESCALATION_ENDPOINT": "http://127.0.0.1:11434/v1",
        })
        self.assertIsInstance(o, OpenAICompatEscalator)
        self.assertTrue(o.local_only)

    def test_decision_adapter_full_payload_schema(self) -> None:
        class C(MockDecisionClient):
            _model = "compat"
            def decide(self, state, questions):
                answers = {}
                for qid, spec in questions.items():
                    if spec.get("type") == "noul":
                        answers[qid] = {"probability": 0.8}
                    else:
                        crit = spec.get("criteria") or {}
                        if crit:
                            best = next(iter(crit))
                            answers[qid] = {"choice": best, "probabilities": {best: 0.9}}
                return SystemOneResponse(answers=answers, latency_ms=0.1)
        ad = DecisionClientEscalatorAdapter(C(), model_name="compat", local_only=True)
        req = EscalationRequest(
            mode="full_archive", prompt_version="paper8-s2-escalation-v1", state="state",
            items=({"id": "a", "text": "A"}, {"id": "b", "text": "B"}),
        )
        resp = ad.escalate(req)
        items = resp.payload["items"]
        self.assertEqual(len(items), 2)
        for it in items:
            self.assertIn(it["decision"], ("keep_clear", "archive_candidate", "uncertain"))
            if it["decision"] == "archive_candidate":
                self.assertIn(it["supersedes_target"], ("a", "b"))


class TestPlanTokenAtomicClaimAndMetadata(unittest.TestCase):
    def test_parallel_consume_exactly_one_winner(self) -> None:
        reset_plan_token_store()
        for _ in range(5):
            tok = issue_plan_token(approved_ready_moves=[{"src": "a", "dst_dir": "b"}],
                                   ambiguous_allowed_targets=[], ttl_sec=900)
            n = 32
            barrier = threading.Barrier(n)
            successes: List[int] = []
            reused: List[int] = []
            lock = threading.Lock()

            def worker() -> None:
                barrier.wait()
                try:
                    consume_plan_token(tok.token)
                    with lock:
                        successes.append(1)
                except PlanTokenError as exc:
                    with lock:
                        if exc.code == TOKEN_REUSED:
                            reused.append(1)

            threads = [threading.Thread(target=worker) for _ in range(n)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
                self.assertFalse(t.is_alive(), "consume race timed out")
            self.assertEqual(len(successes), 1)
            self.assertEqual(len(reused), n - 1)

    def test_new_metadata_undo_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = FileMemoryStore(Path(td))
            store.put(MemoryEntry(id="x", text="policy text old", topic="t"))
            manifest = MemoryManifest(revision=0, decisions=[
                ManifestDecision("x", "keep", needs_review=False, relation="coexists_conditional",
                                 supersession_score=0.9, escalation_branch="s2",
                                 escalation_decision="clear_keep", escalation_cleared=True,
                                 s1_risk_score=0.7, s2_risk_score=1.0, s1_clear_keep=False,
                                 s2_archive_candidate=False, calibration_group="c0")
            ])
            store.apply(manifest)
            status = json.loads((Path(td) / "manifest.json").read_text(encoding="utf-8"))["status"]["x"]
            self.assertEqual(status["escalation_decision"], "clear_keep")
            self.assertTrue(status["escalation_cleared"])
            restore = store.undo_last_apply()
            self.assertEqual(restore["restored"], 1)
            st2 = json.loads((Path(td) / "manifest.json").read_text(encoding="utf-8"))["status"]
            self.assertNotIn("x", st2)

    def test_multi_entry_cluster_s1_score_precedes_clear_keep_in_full_modes(self) -> None:
        """≥3 要素クラスタで別項目との unrelated_or_additive>=0.65 が低リスク r_1 を押し潰さないこと。"""
        entries = [
            MemoryEntry(id="m_old", text="東港配送センターの規定: 梱包の確認時間は10分とする。", topic="東港配送センター"),
            MemoryEntry(id="m_new", text="東港配送センターの規定: 梱包の確認時間は15分に改める。", topic="東港配送センター"),
            MemoryEntry(id="m_other", text="東港配送センターの規定: 梱包の待機場所は第2区画とする。", topic="東港配送センター"),
        ]

        class _TriClusterClient:
            model = "tri-mock-s1"

            def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
                answers: Dict[str, Dict[str, Any]] = {}
                text = str(state)
                for qid, qspec in questions.items():
                    if qspec.get("type") == "noul":
                        answers[qid] = {"noul": 0.95, "probability": 0.95}
                    else:
                        # (m_old=10分, m_new=15分) は強い supersedes (0.85)、m_other=第2区画 とのペアは強い unrelated (0.92)
                        has_old = "10分" in text
                        has_new = "15分" in text
                        has_other = "第2区画" in text
                        if has_other:
                            probs = {
                                "A_supersedes_B": 0.02,
                                "B_supersedes_A": 0.02,
                                "coexists_conditional": 0.02,
                                "temporary_override": 0.02,
                                "unrelated_or_additive": 0.92,
                            }
                            answers[qid] = {"choice": "unrelated_or_additive", "confidence": 0.92, "probabilities": probs}
                        elif has_old and has_new:
                            old_first = text.find("10分") < text.find("15分")
                            if old_first:
                                probs = {
                                    "A_supersedes_B": 0.03,
                                    "B_supersedes_A": 0.85,
                                    "coexists_conditional": 0.04,
                                    "temporary_override": 0.04,
                                    "unrelated_or_additive": 0.04,
                                }
                                answers[qid] = {"choice": "B_supersedes_A", "confidence": 0.85, "probabilities": probs}
                            else:
                                probs = {
                                    "A_supersedes_B": 0.85,
                                    "B_supersedes_A": 0.03,
                                    "coexists_conditional": 0.04,
                                    "temporary_override": 0.04,
                                    "unrelated_or_additive": 0.04,
                                }
                                answers[qid] = {"choice": "A_supersedes_B", "confidence": 0.85, "probabilities": probs}
                        else:
                            probs = {
                                "A_supersedes_B": 0.2,
                                "B_supersedes_A": 0.2,
                                "coexists_conditional": 0.2,
                                "temporary_override": 0.2,
                                "unrelated_or_additive": 0.2,
                            }
                            answers[qid] = {"choice": "unrelated_or_additive", "confidence": 0.2, "probabilities": probs}
                return SystemOneResponse(answers=answers, latency_ms=1.0)

        s2 = CallableEscalator(
            lambda req: {"items": [{"id": it["id"], "decision": "keep_clear", "confidence": 0.9} for it in req.items]},
            model_name="mock-s2",
            local_only=True,
        )
        client = _TriClusterClient()
        with tempfile.TemporaryDirectory() as td:
            # E2E 校正を作成（paper8-routing-v2）
            e2e_hash = compute_scoring_spec_hash(
                curation_policy_mode="conditional_v010",
                policy=DEFAULT_POLICY_V010,
                decider_model="tri-mock-s1",
                cluster_linkage="complete",
                cluster_sim_threshold=0.30,
                max_cluster_size=12,
                tau_keep_clear=0.65,
                relation_probe_symmetric=True,
                relation_probe_temporal_mode="with_metadata",
                stage2_batch_policy="topic_disjoint",
                calibration_scope="hybrid_e2e_single",
                s2_model="mock-s2",
                s2_prompt_version="paper8-s2-escalation-v1",
            )
            cal_path = Path(td) / "cal_e2e.json"
            cal_doc = {
                "schema_version": "2",
                "calibration_scope": "hybrid_e2e_single",
                "escalation_mode": "full_archive_calibrated",
                "alpha": 0.05,
                "scoring_spec_hash": e2e_hash,
                "records": [{"id": f"c{i}", "risk_score": 0.1 if i < 10 else 0.9, "still_valid": i >= 10} for i in range(25)],
            }
            cal_path.write_text(json.dumps(cal_doc), encoding="utf-8")

            res = curate_memory(
                client,
                entries,
                curation_policy_mode="conditional_v010",
                cluster_sim_threshold=0.30,
                escalation_mode="full_archive_calibrated",
                stage3_escalator=s2,
                calibration_path=str(cal_path),
            )
            by_id = {d.entry_id: d for d in res.manifest.decisions}
            self.assertEqual(by_id["m_old"].action, "archive")
            self.assertEqual(by_id["m_old"].superseded_by, "m_new")
            self.assertEqual(by_id["m_old"].escalation_branch, "s1")
            self.assertEqual(by_id["m_new"].action, "keep")
            self.assertEqual(by_id["m_other"].action, "keep")
            self.assertEqual(s2.call_count, 0)

            # 旧 routing v1 指紋の校正 JSON は L0 Fail-Closed になること
            old_hash = compute_scoring_spec_hash(
                curation_policy_mode="conditional_v010",
                policy=DEFAULT_POLICY_V010,
                decider_model="tri-mock-s1",
                cluster_linkage="complete",
                cluster_sim_threshold=0.30,
                max_cluster_size=12,
                tau_keep_clear=0.65,
                relation_probe_symmetric=True,
                relation_probe_temporal_mode="with_metadata",
                stage2_batch_policy="topic_disjoint",
                calibration_scope="hybrid_e2e_single",
                s2_model="mock-s2",
                s2_prompt_version="paper8-s2-escalation-v1",
                routing_rule_version="paper8-routing-v1",
            )
            self.assertNotEqual(old_hash, e2e_hash)
            old_cal_path = Path(td) / "cal_old_v1.json"
            old_cal_path.write_text(json.dumps({**cal_doc, "scoring_spec_hash": old_hash}), encoding="utf-8")
            res_old = curate_memory(
                client,
                entries,
                curation_policy_mode="conditional_v010",
                cluster_sim_threshold=0.30,
                escalation_mode="full_archive_calibrated",
                stage3_escalator=s2,
                calibration_path=str(old_cal_path),
            )
            self.assertEqual(res_old.stats["conformal"]["reason"], "scoring_spec_hash_mismatch")
            self.assertFalse(any(d.action == "archive" for d in res_old.manifest.decisions))


if __name__ == "__main__":
    unittest.main()
