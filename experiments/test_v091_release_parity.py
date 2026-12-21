# -*- coding: utf-8 -*-
"""リリース整合ガード（Release Parity Gate・v0.10.0）＋ memory_calibrate / 統一 sys1 CLI テスト。

研究が進んで新機能や新バージョンを追加した際に、MCP スキーマ・ux_summary・
capabilities / sys1 doctor・4 スキル・.env.example・日英マニュアル・README が
置き去りになることを構造的に防ぐ常設テスト群。
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List

import systemone_gate
import systemone_memory
import systemone_pathfinder
from systemone_gate.mcp_server import SERVER_INFO as GATE_SERVER_INFO
from systemone_memory import calibrate_memory_gate, curate_memory
from systemone_memory.cli import main as memory_cli_main
from systemone_memory.conditional import DEFAULT_POLICY_V010, compute_scoring_spec_hash
from systemone_memory.mcp_server import SERVER_INFO as MEMORY_SERVER_INFO
from systemone_memory.store import MemoryEntry
from systemone_pathfinder.capabilities import build_capability_report
from systemone_pathfinder.config import load_config
from systemone_pathfinder.mcp_server import SERVER_INFO as CORE_SERVER_INFO
from systemone_pathfinder.providers import create_client
from systemone_pathfinder.sys1_cli import _format_doctor_text, main as sys1_cli_main
from systemone_pathfinder.unified_mcp import (
    SERVER_INFO as UNIFIED_SERVER_INFO,
    execute_unified_tool,
    get_unified_tools_schema,
)

ROOT = Path(__file__).resolve().parent.parent


def _pyproject_version() -> str:
    txt = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', txt, re.M)
    assert m is not None, "version not found in pyproject.toml"
    return m.group(1)


class TestReleaseParityGate(unittest.TestCase):
    """研究とプロダクト（MCP / Skills / CLI / Docs）の乖離を検知する常設テスト。"""

    def test_single_source_of_truth_versions(self) -> None:
        ver = _pyproject_version()
        self.assertEqual(systemone_pathfinder.__version__, ver)
        self.assertEqual(systemone_memory.__version__, ver)
        self.assertEqual(systemone_gate.__version__, ver)
        self.assertEqual(CORE_SERVER_INFO["version"], ver)
        self.assertEqual(MEMORY_SERVER_INFO["version"], ver)
        self.assertEqual(GATE_SERVER_INFO["version"], ver)
        self.assertEqual(UNIFIED_SERVER_INFO["version"], ver)
        server_json = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
        self.assertEqual(server_json["version"], ver)
        self.assertEqual(server_json["packages"][0]["version"], ver)

        cfg = replace(load_config(), provider="mock", model="mock", endpoint="")
        report = build_capability_report(cfg, caller_modalities=("text", "image", "pdf"))
        self.assertEqual(report["memory_hygiene"]["version"], ver)
        self.assertEqual(report["visual_search"]["version"], ver)
        self.assertEqual(report["triage_safety"]["version"], ver)
        self.assertTrue(report["memory_hygiene"]["conditional_curation"])
        self.assertTrue(report["memory_hygiene"]["memory_calibrate"])
        self.assertEqual(report["memory_hygiene"]["default_max_archive_risk"], 0.50)
        self.assertEqual(report["memory_hygiene"]["default_policy_mode"], "conditional_v010")
        self.assertEqual(report["memory_hygiene"]["supported_policy_modes"], ["legacy_v080", "conditional_v090", "conditional_v010"])
        self.assertEqual(report["memory_hygiene"]["default_escalation_mode"], "none")
        self.assertEqual(len(report["memory_hygiene"]["escalation_modes"]), 4)
        self.assertEqual(
            report["memory_hygiene"]["escalation_providers"],
            ["systemone", "gemini_decision", "mock", "gemini_generate", "openai_compat"],
        )
        self.assertIn("EscalationClient", report["memory_hygiene"]["escalation_client_protocol"])
        self.assertTrue(report["memory_hygiene"]["escalation_custom_callable"])
        self.assertTrue(report["memory_hygiene"]["keep_only_zero_recalibration_guarantee"])
        self.assertTrue(report["memory_hygiene"]["full_archive_e2e_calibration"])
        self.assertTrue(report["memory_hygiene"]["confidential_cloud_escalation_blocked"])
        self.assertTrue(report["memory_hygiene"]["strict_privacy_fail_closed"])
        self.assertTrue(report["memory_hygiene"]["stage2_topic_disjoint_batching"])
        self.assertTrue(report["memory_hygiene"]["stage2_untagged_anchor_disjoint_packing"])
        self.assertEqual(report["memory_hygiene"]["stage2_api_error_hold_reason"], "stage2_api_error")
        self.assertEqual(report["memory_hygiene"]["calibration_schema_version"], "2")
        self.assertTrue(report["triage_safety"]["plan_bound_single_use_token"])
        self.assertTrue(report["triage_safety"]["unpreviewed_apply_disabled_default"])
        self.assertTrue(report["triage_safety"]["plan_token_atomic_claim"])
        self.assertEqual(report["triage_safety"]["plan_token_lock"], "threading.RLock")

        # 4 スキル・README・マニュアルの見出しに現在バージョンが反映されていること
        doc_paths = [
            ROOT / "README.md",
            ROOT / "README_ja.md",
            ROOT / "docs" / "USER_MANUAL_ja.md",
            ROOT / "docs" / "USER_MANUAL_en.md",
            ROOT / ".agents" / "skills" / "ragless-tree-search" / "SKILL.md",
            ROOT / ".agents" / "skills" / "decision-organizer" / "SKILL.md",
            ROOT / ".agents" / "skills" / "memory-hygiene" / "SKILL.md",
            ROOT / ".agents" / "skills" / "decision-gatekeeper" / "SKILL.md",
        ]
        for p in doc_paths:
            txt = p.read_text(encoding="utf-8")
            self.assertIn(f"v{ver}", txt, f"Version v{ver} missing in {p.relative_to(ROOT)}")

    def test_all_mcp_tools_tdqs_annotations_and_property_descriptions(self) -> None:
        tools = get_unified_tools_schema()
        self.assertEqual(len(tools), 21)
        names = [t["name"] for t in tools]
        self.assertIn("memory_calibrate", names)

        for t in tools:
            name = t["name"]
            desc = t.get("description", "")
            for section in ("Purpose:", "Inputs:", "Outputs:", "Constraints:", "Errors:", "Example:"):
                self.assertIn(section, desc, f"{name} missing TDQS section {section}")
            ann = t.get("annotations") or {}
            self.assertIn("readOnlyHint", ann, f"{name} missing annotations")
            props = (t.get("inputSchema") or {}).get("properties") or {}
            for pname, pspec in props.items():
                self.assertTrue(
                    bool(pspec.get("description")),
                    f"{name}.{pname} is missing inputSchema description",
                )
                if pspec.get("type") == "object" and isinstance(pspec.get("properties"), dict):
                    for sp, sdef in pspec["properties"].items():
                        self.assertTrue(
                            bool(sdef.get("description")),
                            f"{name}.{pname}.{sp} is missing nested inputSchema description",
                        )
                if (
                    pspec.get("type") == "array"
                    and isinstance(pspec.get("items"), dict)
                    and isinstance(pspec["items"].get("properties"), dict)
                ):
                    for sp, sdef in pspec["items"]["properties"].items():
                        self.assertTrue(
                            bool(sdef.get("description")),
                            f"{name}.{pname}[].{sp} is missing nested inputSchema description",
                        )

        # curate_memory の policy に旧 DEFAULT_POLICY の default が残っていないこと
        curate_tool = next(t for t in tools if t["name"] == "curate_memory")
        cprops = curate_tool["inputSchema"]["properties"]
        self.assertNotIn("default", cprops["policy"])
        self.assertEqual(cprops["curation_policy_mode"]["default"], "conditional_v010")
        self.assertIn("conditional_v010", cprops["curation_policy_mode"]["enum"])
        self.assertEqual(cprops["escalation_mode"]["default"], "none")
        self.assertEqual(
            cprops["escalation_mode"]["enum"],
            ["none", "keep_only", "full_archive_calibrated", "full_archive_alpha_split"],
        )
        self.assertFalse(cprops["strict_privacy"]["default"])
        self.assertTrue(cprops["dry_run"]["default"])
        self.assertEqual(cprops["stage2_batch_policy"]["enum"],
                         ["topic_disjoint", "single_document", "legacy_contiguous"])
        self.assertTrue(curate_tool["annotations"]["openWorldHint"])
        self.assertIn("max_archive_risk", curate_tool["description"])
        self.assertIn("memory_calibrate", curate_tool["description"])
        self.assertNotIn("--apply", curate_tool["inputSchema"]["properties"]["dry_run"]["description"])
        cal_tool = next(t for t in tools if t["name"] == "memory_calibrate")
        calprops = cal_tool["inputSchema"]["properties"]
        self.assertEqual(calprops["dry_run"]["default"], True)
        self.assertEqual(calprops["calibration_scope"]["enum"],
                         ["s1_single", "hybrid_e2e_single", "hybrid_alpha_split"])
        self.assertIn("alpha_s1", calprops)
        self.assertIn("alpha_s2", calprops)
        self.assertIn("split_seed", calprops)
        self.assertIn("hybrid_alpha_split", cal_tool["description"])
        self.assertIn("research", cal_tool["description"].lower())

        # triage_files の apply 説明が UNPREVIEWED_APPLY_DISABLED 契約と矛盾しないこと
        triage_tool = next(t for t in tools if t["name"] == "triage_files")
        apply_desc = triage_tool["inputSchema"]["properties"]["apply"]["description"]
        self.assertIn("UNPREVIEWED_APPLY_DISABLED", apply_desc)
        self.assertIn("apply_triage_moves", apply_desc)

    def test_mcp_triage_preview_ux_never_recommends_cli_apply_flag(self) -> None:
        cfg = replace(load_config(), provider="mock", model="mock", endpoint="")
        with tempfile.TemporaryDirectory() as td:
            inbox = Path(td) / "inbox"
            target = Path(td) / "target"
            inbox.mkdir()
            (target / "docs").mkdir(parents=True)
            (inbox / "spec.md").write_text("API specification draft", encoding="utf-8")
            (target / "docs" / "readme.md").write_text("API documentation", encoding="utf-8")

            res = execute_unified_tool(
                "triage_files",
                {"inbox_dir": str(inbox), "target_root": str(target), "apply": False},
                cfg,
            )
            ux = str(res.get("ux_summary", ""))
            self.assertNotIn("--apply", ux)
            self.assertIn("apply_triage_moves", ux)
            self.assertIn("undo_triage", ux)

    def test_skills_no_raw_latex_and_no_duplicate_headings(self) -> None:
        skill_dir = ROOT / ".agents" / "skills"
        for skill_md in sorted(skill_dir.glob("*/SKILL.md")):
            txt = skill_md.read_text(encoding="utf-8")
            # コードブロックを除いた本文に生の LaTeX ($...$) がないこと
            stripped = re.sub(r"```.*?```", "", txt, flags=re.S)
            self.assertIsNone(
                re.search(r"\$[^$\n]+\$", stripped),
                f"Raw LaTeX found in {skill_md.relative_to(ROOT)}",
            )
            headings = re.findall(r"^#{2,3}\s+(.+)$", stripped, re.M)
            self.assertEqual(
                len(headings),
                len(set(headings)),
                f"Duplicate headings in {skill_md.relative_to(ROOT)}: {headings}",
            )
            # 「### 例 N:」見出しが逆順になっていないこと
            ex_nums = [int(m) for m in re.findall(r"^###\s+例\s+(\d+)[:：]", stripped, re.M)]
            self.assertEqual(
                ex_nums,
                sorted(ex_nums),
                f"Out-of-order example headings in {skill_md.relative_to(ROOT)}: {ex_nums}",
            )

    def test_env_example_and_user_manual_completeness(self) -> None:
        env_txt = (ROOT / ".env.example").read_text(encoding="utf-8")
        for key in (
            "DECIDER_PROVIDER",
            "gemini-decision-2",
            "DECIDER_MODALITIES",
            "DECIDER_LOCAL_ONLY",
            "SYS1_PLAN_TOKEN_TTL_SEC",
            "SYS1_ALLOW_UNPREVIEWED_APPLY",
            "GATE_SYSTEM2_MODEL",
            "MEMORY_ESCALATION_PROVIDER",
            "MEMORY_ESCALATION_MODEL",
            "MEMORY_ESCALATION_ENDPOINT",
            "MEMORY_ESCALATION_API_KEY",
            "MEMORY_ESCALATION_STRICT_PRIVACY",
        ):
            self.assertIn(key, env_txt, f".env.example missing {key}")
        for prov in ("systemone", "gemini_decision", "mock", "gemini_generate", "openai_compat"):
            self.assertIn(prov, env_txt)
        self.assertIn(f"v{_pyproject_version()}", env_txt)

        ja_manual = (ROOT / "docs" / "USER_MANUAL_ja.md").read_text(encoding="utf-8").strip()
        self.assertFalse(
            ja_manual.splitlines()[-1].startswith("- **"),
            "USER_MANUAL_ja.md ends with an unanswered FAQ heading",
        )
        self.assertIn("memory_calibrate", ja_manual)
        self.assertIn("Plan-Bound", ja_manual)
        self.assertIn("TOCTOU", ja_manual)
        self.assertIn("conditional_v010", ja_manual)
        self.assertIn("escalation_mode", ja_manual)
        self.assertIn("--strict-privacy", ja_manual)
        self.assertIn("permissions", ja_manual)
        self.assertIn("python -c", ja_manual)
        self.assertIn(f"v{_pyproject_version()}", ja_manual)

        en_manual = (ROOT / "docs" / "USER_MANUAL_en.md").read_text(encoding="utf-8")
        self.assertIn("memory_calibrate", en_manual)
        self.assertIn("21-Tool MCP", en_manual)
        self.assertIn("conditional_v010", en_manual)
        self.assertIn("escalation_mode", en_manual)
        self.assertIn("--strict-privacy", en_manual)
        self.assertIn("permissions", en_manual)
        self.assertIn("python -c", en_manual)
        self.assertIn(f"v{_pyproject_version()}", en_manual)
        self.assertTrue((ROOT / "AGENTS.md").is_file())

    def test_sys1_doctor_shows_v091_safety_and_memory_status(self) -> None:
        cfg = replace(load_config(), provider="mock", model="mock", endpoint="")
        report = build_capability_report(cfg, caller_modalities=("text", "image", "pdf"))
        text = _format_doctor_text(report)
        self.assertIn("Triage Safety", text)
        self.assertIn("plan_token=True", text)
        self.assertIn("atomic_claim=True", text)
        self.assertIn("policy=conditional_v010", text)
        self.assertIn("safety_floor=0.5", text)
        self.assertIn("calibrate=True", text)
        self.assertIn("escalation_providers=systemone|gemini_decision|mock|gemini_generate|openai_compat", text)
        self.assertIn("s2_privacy=fail_closed", text)

    def test_skills_v010_deny_and_memory_privacy_parity(self) -> None:
        organizer = (ROOT / ".agents" / "skills" / "decision-organizer" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Move-Item", organizer)
        self.assertIn("python -c", organizer)
        self.assertIn("OS 権限分離", organizer)
        memory = (ROOT / ".agents" / "skills" / "memory-hygiene" / "SKILL.md").read_text(encoding="utf-8")
        for key in ("conditional_v010", "escalation_mode", "strict_privacy", "EscalationClient", "confidential"):
            self.assertIn(key, memory)
        self.assertNotIn("$", re.sub(r"```.*?```", "", memory, flags=re.S))


class TestMemoryCalibrateAndUnifiedCLI(unittest.TestCase):
    """memory_calibrate（確認シート→自動刻印校正→L1 連携）と sys1 統一 CLI のテスト。"""

    def test_template_and_calibrate_end_to_end_cli_and_mcp(self) -> None:
        cfg = replace(load_config(), provider="mock", model="mock", endpoint="")
        client = create_client(cfg)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mem_dir = root / "mem"
            mem_dir.mkdir()
            (mem_dir / "a.md").write_text("Expense policy v1: hotel cap is 8000 yen.", encoding="utf-8")
            (mem_dir / "b.md").write_text("Expense policy v2: hotel cap is 12000 yen.", encoding="utf-8")

            # 1. L0 プレビューを実行してマニフェスト保存
            manifest_path = root / "manifest.json"
            l0 = execute_unified_tool("curate_memory", {"directory": str(mem_dir)}, cfg)
            self.assertIn("memory_calibrate", l0.get("next_step_hint", ""))
            manifest_path.write_text(json.dumps(l0, ensure_ascii=False, indent=2), encoding="utf-8")

            # 2. MCP で確認シート抽出（dry_run=true）
            tpl_res = execute_unified_tool(
                "memory_calibrate",
                {"manifest_path": str(manifest_path), "export_template": True, "dry_run": True},
                cfg,
            )
            self.assertTrue(tpl_res["dry_run"])
            self.assertFalse(tpl_res["written"])
            self.assertEqual(tpl_res["template"]["kind"], "memory_calibration_review_template")
            self.assertGreaterEqual(len(tpl_res["template"]["records"]), 1)

            # 3. 件数不足（10 件 < 19 件）は Fail-Closed で書き込まない
            cal_out = root / "cal.json"
            small_recs = [
                {"id": f"e{i}", "risk_score": 0.1 if i < 5 else 0.9, "still_valid": i >= 5}
                for i in range(10)
            ]
            fail_res = calibrate_memory_gate(
                manifest_path=manifest_path,
                records=small_recs,
                alpha=0.05,
                out_path=cal_out,
                apply=True,
            )
            self.assertFalse(fail_res["calibrated"])
            self.assertFalse(fail_res["written"])
            self.assertEqual(fail_res["samples_needed"], 9)
            self.assertFalse(cal_out.exists())

            # 4. 20 件（>= 19 件）で dry-run → apply → 実際の curate_memory で指紋一致 L1 通過
            good_recs: List[Dict[str, Any]] = [
                {"id": f"stale_{i}", "risk_score": 0.05, "still_valid": False} for i in range(10)
            ] + [
                {"id": f"valid_{i}", "risk_score": 0.90, "still_valid": True} for i in range(10)
            ]
            preview = execute_unified_tool(
                "memory_calibrate",
                {
                    "manifest_path": str(manifest_path),
                    "records": good_recs,
                    "alpha": 0.05,
                    "out_path": str(cal_out),
                    "dry_run": True,
                },
                cfg,
            )
            self.assertTrue(preview["calibrated"])
            self.assertTrue(preview["dry_run"])
            self.assertFalse(preview["written"])
            self.assertFalse(cal_out.exists())
            self.assertLessEqual(preview["effective_threshold_lambda"], 0.50)

            applied = execute_unified_tool(
                "memory_calibrate",
                {
                    "manifest_path": str(manifest_path),
                    "records": good_recs,
                    "alpha": 0.05,
                    "out_path": str(cal_out),
                    "dry_run": False,
                },
                cfg,
            )
            self.assertTrue(applied["calibrated"])
            self.assertTrue(applied["written"])
            self.assertTrue(cal_out.is_file())

            # 生成された校正 JSON がそのまま curate_memory で指紋一致して L1 として読み込まれること
            l1 = execute_unified_tool(
                "curate_memory",
                {"directory": str(mem_dir), "calibration_path": str(cal_out)},
                cfg,
            )
            self.assertTrue(l1["stats"]["conformal"]["calibrated"])
            self.assertEqual(l1["stats"]["conformal"]["reason"], "ok")

            # 5. CLI `sys1-memory calibrate --template-out` と `sys1 memory` パススルー検証
            tpl_file = root / "sheet.json"
            rc_tpl = memory_cli_main(
                ["calibrate", "--manifest", str(manifest_path), "--template-out", str(tpl_file)]
            )
            self.assertEqual(rc_tpl, 0)
            self.assertTrue(tpl_file.is_file())

            # 6. `sys1` 統一 CLI エイリアス（doctor / memory manifest / find health）
            self.assertEqual(sys1_cli_main(["doctor", "--provider", "mock"]), 0)
            self.assertEqual(sys1_cli_main(["memory", "manifest", "--path", str(manifest_path)]), 0)
            self.assertEqual(sys1_cli_main(["find", "health", "--provider", "mock"]), 0)
            self.assertEqual(
                sys1_cli_main(["triage", "--inbox", str(mem_dir), "--target", str(root), "--provider", "mock"]),
                0,
            )

        # sanity check: compute_scoring_spec_hash & curate_memory direct API still consistent
        entries = [MemoryEntry(id="x1", text="alpha rule"), MemoryEntry(id="x2", text="beta rule")]
        direct = curate_memory(client, entries)
        expected_hash = compute_scoring_spec_hash(
            curation_policy_mode="conditional_v010",
            policy=DEFAULT_POLICY_V010,
            decider_model=direct.stats["conformal"]["decider_model"],
            stage2_batch_policy="topic_disjoint",
            calibration_scope="s1_single",
        )
        self.assertEqual(direct.stats["conformal"]["scoring_spec_hash"], expected_hash)


if __name__ == "__main__":
    unittest.main()
