# -*- coding: utf-8 -*-
"""Paper 5 Stage 4 製品仕上げ（v0.6.1 スキル・doctor・MCP スキーマ）のテスト。"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import systemone_pathfinder  # noqa: E402
from systemone_pathfinder.capabilities import build_capability_report, infer_model_capabilities  # noqa: E402
from systemone_pathfinder.mcp_server import TOOLS_SCHEMA  # noqa: E402
from systemone_pathfinder.sys1_cli import main as sys1_main  # noqa: E402


class TestStage4ProductFinish(unittest.TestCase):
    """v0.6.1 のスキル・doctor・MCP 表面の一貫性を検証する。"""

    def test_version_is_080(self) -> None:
        self.assertEqual(systemone_pathfinder.__version__, "0.10.1")
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('version = "0.10.1"', pyproject)

    def test_skills_document_native_visual_and_text_only_boundary(self) -> None:
        search_skill = (ROOT / ".agents" / "skills" / "ragless-tree-search" / "SKILL.md").read_text(encoding="utf-8")
        organizer_skill = (ROOT / ".agents" / "skills" / "decision-organizer" / "SKILL.md").read_text(encoding="utf-8")
        for text in (search_skill, organizer_skill):
            self.assertIn("0.6.1", text)
            self.assertIn("include_media", text)
            self.assertIn("512", text)
            self.assertIn("skipped_media", text)
            self.assertIn("テキスト専用", text)
        self.assertIn("native_visual", search_skill)
        self.assertIn("text_only_fallback", search_skill)
        self.assertIn("視覚改訂", organizer_skill)
        self.assertIn("skipped_low_resolution", organizer_skill)

    def test_mcp_core_schemas_expose_include_media(self) -> None:
        schemas = {s["name"]: s for s in TOOLS_SCHEMA}
        for tool in ("search_tree", "sort_documents", "triage_files", "curate_for_rag"):
            props = schemas[tool]["inputSchema"]["properties"]
            self.assertIn("include_media", props, tool)
            self.assertEqual(props["include_media"].get("enum"), ["auto", "true", "false"])
            self.assertEqual(props["include_media"].get("default"), "false")

    def test_doctor_text_and_json_report_visual_support(self) -> None:
        with mock.patch.dict(
            "os.environ",
            {"DECIDER_PROVIDER": "mock", "DECIDER_MODEL": "mock", "DECIDER_ENDPOINT": ""},
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sys1_main(["doctor", "--provider", "mock", "--caller-modalities", "text,image,pdf"])
            self.assertEqual(rc, 0)
            text = buf.getvalue()
            self.assertIn("Native Vision v0.10.1: YES", text)
            self.assertIn("Visual Tools", text)
            self.assertIn("search_tree=native_visual", text)

            buf_json = io.StringIO()
            with contextlib.redirect_stdout(buf_json):
                rc_json = sys1_main(
                    ["doctor", "--provider", "mock", "--caller-modalities", "text,image,pdf", "--json"]
                )
            self.assertEqual(rc_json, 0)
            payload = json.loads(buf_json.getvalue())
            vs = payload["visual_search"]
            self.assertEqual(vs["version"], "0.10.1")
            self.assertTrue(vs["decider_native_vision"])
            self.assertEqual(vs["tools"]["curate_for_rag"], "native_visual")
            self.assertIn("text_only_boundary", vs)
            self.assertEqual(vs["include_media_modes"]["false"], "skip media and report skipped_media (default for backward compatibility)")

    def test_text_only_decider_doctor_shows_fallback_boundary(self) -> None:
        with mock.patch.dict(
            "os.environ",
            {
                "DECIDER_PROVIDER": "systemone",
                "DECIDER_MODEL": "strands-decider-e2b",
                "DECIDER_ENDPOINT": "http://127.0.0.1:8001",
            },
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sys1_main(["doctor", "--caller-modalities", "text"])
            self.assertEqual(rc, 0)
            text = buf.getvalue()
            self.assertIn("Native Vision v0.10.1: NO", text)
            self.assertIn("text-only fallback", text)
            self.assertIn("search_tree=text_only_fallback", text)

        caps = infer_model_capabilities("systemone", "strands-decider-e2b", "http://127.0.0.1:8001")
        report = build_capability_report(
            type("Cfg", (), {"provider": "systemone", "model": "strands-decider-e2b", "endpoint": "http://127.0.0.1:8001"})(),
            caller_modalities=("text",),
        )
        self.assertFalse(caps.is_multimodal)
        self.assertFalse(report["visual_search"]["decider_native_vision"])
        self.assertEqual(report["visual_search"]["tools"]["search_tree"], "text_only_fallback")


if __name__ == "__main__":
    unittest.main()
