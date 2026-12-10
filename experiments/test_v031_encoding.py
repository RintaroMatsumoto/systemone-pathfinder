# -*- coding: utf-8 -*-
"""Issue #1: MCP and CLI must stay UTF-8 safe on Windows cp932 consoles."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FILES = {
    "a.txt": "初版のメモ。用語の定義。",
    "b.txt": "応用編のメモ。実装例を追加。",
    "c.txt": "最新の改訂版。全体を再構成。",
}


def _env(encoding: str | None) -> dict:
    env = dict(os.environ)
    if encoding is None:
        env.pop("PYTHONIOENCODING", None)
    else:
        env["PYTHONIOENCODING"] = encoding
    return env


def _prepare(tmp: Path) -> list[dict]:
    notes = tmp / "notes"
    notes.mkdir()
    for name, body in FILES.items():
        (notes / name).write_text(body, encoding="utf-8")
    inbox = tmp / "inbox"
    inbox.mkdir()
    (inbox / "レシピ.txt").write_text("カレーの作り方。", encoding="utf-8")
    target = tmp / "target"
    (target / "料理").mkdir(parents=True)
    docs = tmp / "docs"
    docs.mkdir()
    (docs / "x.txt").write_text("企画書 第一版。", encoding="utf-8")
    (docs / "y.txt").write_text("企画書 最終版。", encoding="utf-8")
    return [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "0"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "sort_documents",
                "arguments": {"directory": str(notes), "criterion": "初版から最新版の順"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "triage_files",
                "arguments": {"inbox_dir": str(inbox), "target_root": str(target)},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "curate_for_rag", "arguments": {"directory": str(docs)}},
        },
    ]


class TestV031Encoding(unittest.TestCase):
    """Issue #1: cp932 環境下での UTF-8 強制安全動作テスト。"""

    def _run_mcp(self, encoding: str | None) -> None:
        with tempfile.TemporaryDirectory() as td:
            calls = _prepare(Path(td))
            payload = "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in calls)
            proc = subprocess.run(
                [sys.executable, "-m", "systemone_pathfinder.cli", "mcp", "--provider", "mock"],
                input=payload.encode("utf-8"),
                capture_output=True,
                env=_env(encoding),
                timeout=300,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
            lines = [line for line in proc.stdout.decode("utf-8").splitlines() if line.strip()]
            self.assertGreaterEqual(len(lines), 4, lines)
            for line in lines:
                obj = json.loads(line)
                self.assertNotIn("error", obj, obj)

    def test_mcp_utf8_when_pythonioencoding_unset(self) -> None:
        self._run_mcp(None)

    def test_mcp_utf8_when_pythonioencoding_cp932(self) -> None:
        self._run_mcp("cp932")

    def test_cli_cp932_does_not_raise_unicode_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for name, body in FILES.items():
                (d / name).write_text(body, encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "systemone_pathfinder.cli",
                    "sort",
                    "--dir",
                    str(d),
                    "--criterion",
                    "初版から最新版の順",
                    "--provider",
                    "mock",
                ],
                capture_output=True,
                env=_env("cp932"),
                timeout=300,
                check=False,
            )
            stderr = proc.stderr.decode("utf-8", "replace")
            self.assertEqual(proc.returncode, 0, stderr)
            self.assertNotIn("UnicodeEncodeError", stderr)


if __name__ == "__main__":
    unittest.main()
