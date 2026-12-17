# -*- coding: utf-8 -*-
"""Paper 4 Stage 4: sys1-gate CLI / MCP サーバー / skill のテスト。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from systemone_gate import GateBundle, GateRequest, Gatekeeper  # noqa: E402
from systemone_gate.bundle import finalize_bundle, serialize_bundle  # noqa: E402
from systemone_gate.cli import main as cli_main  # noqa: E402
from systemone_gate.mcp_server import (  # noqa: E402
    TOOLS_SCHEMA,
    execute_tool,
    handle_jsonrpc_message,
)
from systemone_memory.store import FileMemoryStore, MemoryEntry  # noqa: E402


def _bundle() -> GateBundle:
    return finalize_bundle(GateBundle(
        bundle_id="stage4_test",
        rules=[{"id": "L1_FORBID", "when": {"type": "contains_any", "values": ["FORBIDDEN"]},
                "action": "REJECT", "reason": "forbidden", "priority": 1}],
        checklist={
            "checklist_id": "test",
            "questions": {
                "is_review_document": {"type": "noul", "polarity": "fail_if_false"},
                "amount_consistent": {"type": "noul", "polarity": "fail_if_false"},
            },
            "ood_question": "is_review_document", "ood_threshold": 0.5,
            "defer_if_fail_probability": {"is_review_document": 0.5},
        },
        evidence_manifest={"entries": [{"entry_id": "ev_1", "sensitivity": "internal", "valid_from": "2026-01-01"}]},
        conformal={"alpha_primary": 0.05, "thresholds": {"0.05": 0.1}, "n_calibration": 100,
                   "empirical_calibration_risk": 0.0, "reject_threshold": 0.8},
        maturity={"level": "L2_LIMITED_AUTO", "policy": {}, "sprt": {"alpha_s": 0.01, "beta_s": 0.10}},
        providers={"decision": "mock", "system2": "mock", "env_refs": []},
        pricing={},
    ))


def _request() -> dict:
    return {
        "case_id": "case_cli_1", "text": "申請 100,000 円 押印あり",
        "evidence_ids": ["ev_1"], "scope": {"document_type": "application", "language": "ja"},
        "metadata": {"evidence_support_count": 1},
    }


def _answers() -> dict:
    return {
        "L1.5": {
            "is_review_document": {"probability": 0.99, "confidence": 0.99},
            "amount_consistent": {"probability": 0.99, "confidence": 0.99},
        }
    }


class TestGateOpsAndCli(unittest.TestCase):
    """CLI evaluate / shadow / cert / teach / sleep / undo / trust-report。"""

    def _setup_files(self, tmp: Path) -> tuple[Path, Path, Path]:
        bundle_path = tmp / "bundle.json"
        bundle_path.write_text(serialize_bundle(_bundle()), encoding="utf-8")
        req_path = tmp / "request.json"
        req_path.write_text(json.dumps(_request(), ensure_ascii=False), encoding="utf-8")
        ans_path = tmp / "answers.json"
        ans_path.write_text(json.dumps(_answers(), ensure_ascii=False), encoding="utf-8")
        return bundle_path, req_path, ans_path

    def test_evaluate_and_cert_via_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            b, r, a = self._setup_files(tmp_p)
            rc = cli_main(["evaluate", "--bundle", str(b), "--request", str(r), "--answers", str(a), "--json"])
            self.assertEqual(rc, 0)
            # main は stdout を直接出すため、ゲートキーパー直接評価で内容を再確認
            from systemone_gate.ops import build_request_from_dict, evaluate_request, load_bundle
            decision = evaluate_request(load_bundle(b), build_request_from_dict(_request()), _answers())
            self.assertEqual(decision["action"], "APPROVE")
            self.assertIn("certificate", decision)
            self.assertEqual(decision["certificate"]["privacy"]["confidential_external_transmissions"], 0)
            dec_path = tmp_p / "decision.json"
            dec_path.write_text(json.dumps(decision, ensure_ascii=False), encoding="utf-8")
            rc2 = cli_main(["cert", "--decision", str(dec_path), "--json"])
            self.assertEqual(rc2, 0)
            rc3 = cli_main(["trust-report", "--bundle", str(b), "--json"])
            self.assertEqual(rc3, 0)

    def test_shadow_dry_run_apply_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            b, r, a = self._setup_files(tmp_p)
            store = tmp_p / "store"
            rc = cli_main(["shadow", "--bundle", str(b), "--request", str(r), "--store", str(store), "--answers", str(a), "--json"])
            self.assertEqual(rc, 0)
            self.assertFalse((store / "shadow_log.jsonl").exists())
            rc = cli_main(["shadow", "--bundle", str(b), "--request", str(r), "--store", str(store),
                           "--answers", str(a), "--apply", "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(len((store / "shadow_log.jsonl").read_text(encoding="utf-8").splitlines()), 1)
            rc = cli_main(["undo", "--store", str(store), "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual((store / "shadow_log.jsonl").stat().st_size, 0)

    def test_teach_and_sleep_apply_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "memstore"
            s = FileMemoryStore(store)
            s.put(MemoryEntry(id="e1", text="既存ルール", topic="estimate", sensitivity="internal", source="init"))
            s.put(MemoryEntry(id="e2", text="既存ルール", topic="estimate", sensitivity="internal", source="init"))
            rc = cli_main(["teach", "--store", str(store), "--text", "押印必須", "--rationale", "押印なしは否認",
                           "--source", "reviewer-1", "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(len(s.list_entries()), 2)
            rc = cli_main(["teach", "--store", str(store), "--text", "押印必須", "--rationale", "押印なしは否認",
                           "--source", "reviewer-1", "--apply", "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(len(s.list_entries()), 3)
            rc = cli_main(["sleep", "--store", str(store), "--json"])
            self.assertEqual(rc, 0)
            rc = cli_main(["sleep", "--store", str(store), "--apply", "--json"])
            self.assertEqual(rc, 0)
            # 重複テキストの 1 件が archive される（空テキスト e3 は投入していない）
            self.assertEqual(len(s.list_entries()), 2)
            rc = cli_main(["undo", "--store", str(store), "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(len(s.list_entries()), 3)

    def test_invalid_bundle_returns_error_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            bad = tmp_p / "bad.json"
            bad.write_text("{not-json", encoding="utf-8")
            rc = cli_main(["trust-report", "--bundle", str(bad), "--json"])
            self.assertEqual(rc, 2)


class TestGateMcpServer(unittest.TestCase):
    """MCP スキーマ（4 ツール）と JSON-RPC 呼び出し。"""

    def test_tools_schema_and_descriptions(self) -> None:
        names = [t["name"] for t in TOOLS_SCHEMA]
        self.assertEqual(
            names,
            [
                "gate_init_bundle",
                "gate_evaluate",
                "gate_calibrate",
                "gate_teach",
                "gate_trust_report",
                "gate_undo",
            ],
        )
        for tool in TOOLS_SCHEMA:
            desc = tool["description"].lower()
            for kw in ("purpose", "inputs", "outputs", "constraints", "errors", "example"):
                self.assertIn(kw, desc)
            self.assertIn("inputSchema", tool)

    def test_jsonrpc_initialize_list_and_calls(self) -> None:
        init = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert init is not None
        self.assertEqual(init["result"]["serverInfo"]["name"], "systemone-gate")
        listed = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert listed is not None
        self.assertEqual(len(listed["result"]["tools"]), 6)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            b = tmp_p / "bundle.json"
            b.write_text(serialize_bundle(_bundle()), encoding="utf-8")
            req = _request()
            call = handle_jsonrpc_message({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "gate_evaluate",
                           "arguments": {"bundle_path": str(b), "request": req, "answers": _answers()}},
            })
            assert call is not None
            payload = json.loads(call["result"]["content"][0]["text"])
            self.assertEqual(payload["action"], "APPROVE")
            rep = execute_tool("gate_trust_report", {"bundle_path": str(b)})
            self.assertEqual(rep["bundle_id"], "stage4_test")
            store = tmp_p / "mstore"
            FileMemoryStore(store)
            dry = execute_tool("gate_teach", {"store_dir": str(store), "text": "押印必須",
                                              "rationale": "押印なしは否認", "source": "rev-1"})
            self.assertTrue(dry["dry_run"])
            applied = execute_tool("gate_teach", {"store_dir": str(store), "text": "押印必須",
                                                  "rationale": "押印なしは否認", "source": "rev-1", "dry_run": False})
            self.assertFalse(applied["dry_run"])
            und = execute_tool("gate_undo", {"store_dir": str(store)})
            self.assertGreaterEqual(und["restored"], 0)
            err = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                          "params": {"name": "no_such", "arguments": {}}})
            assert err is not None
            self.assertIn("error", err)

    def test_mcp_stdio_subprocess_e2e(self) -> None:
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]
        script = (
            "import sys; sys.path.insert(0, r'" + str(ROOT / "src") + "'); "
            "from systemone_gate.mcp_server import run_stdio_server; raise SystemExit(run_stdio_server())"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            input=("\n".join(lines) + "\n").encode("utf-8"),
            capture_output=True, timeout=30, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        out_lines = [json.loads(x) for x in proc.stdout.decode("utf-8").splitlines() if x.strip()]
        self.assertEqual(out_lines[0]["result"]["serverInfo"]["name"], "systemone-gate")
        self.assertEqual(len(out_lines[1]["result"]["tools"]), 6)

    def test_skill_file_exists(self) -> None:
        skill = ROOT / ".agents" / "skills" / "decision-gatekeeper" / "SKILL.md"
        self.assertTrue(skill.is_file())
        text = skill.read_text(encoding="utf-8")
        self.assertIn("sys1-gate", text)
        self.assertIn("gate_evaluate", text)
        self.assertIn("dry-run", text)


if __name__ == "__main__":
    unittest.main()
