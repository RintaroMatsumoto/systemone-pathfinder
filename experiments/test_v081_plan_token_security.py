# -*- coding: utf-8 -*-
"""v0.8.1 Plan-Bound 単回トークン契約の敵対的テスト群。

正常系（全件・部分集合・曖昧候補承認＋Undo 往復）と、トークン欠落・改ざん・
差し替え・OOD 混入・期限切れ・再利用・TOCTOU（内容改変・symlink 差し替え・
移動先消失/非ディレクトリ/リンク先変更）・未プレビュー適用拒否とオプトイン・
CLI 同一経路・秘密情報非漏洩をオフライン（MockDecisionClient）で検証する。
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest import mock

from systemone_pathfinder import plan_tokens
from systemone_pathfinder.cli import main as cli_main
from systemone_pathfinder.config import PathfinderConfig
from systemone_pathfinder.decision_filing import FilingAction, FilingPlan
from systemone_pathfinder.mcp_server import TOOLS_SCHEMA, handle_jsonrpc_message
from systemone_pathfinder.ux_ops import issue_triage_plan_token


def _cfg() -> PathfinderConfig:
    return PathfinderConfig(
        provider="mock",
        endpoint="",
        model="mock",
        api_key="",
        timeout_sec=5.0,
        temperature=1.0,
        prob_epsilon=1e-6,
        stop_threshold=0.75,
        max_expansions=10,
        max_depth=4,
    )


def _call(cfg: PathfinderConfig, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    resp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        cfg,
    )
    assert resp is not None
    if "error" in resp:
        raise AssertionError(f"JSON-RPC error: {resp['error']}")
    return json.loads(resp["result"]["content"][0]["text"])


def _make_layout(root: Path, files: Dict[str, str], folders: Tuple[str, ...] = ("料理",)) -> Tuple[Path, Path]:
    inbox = root / "inbox"
    target = root / "target"
    inbox.mkdir(parents=True, exist_ok=True)
    target.mkdir(parents=True, exist_ok=True)
    for folder in folders:
        (target / folder).mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (inbox / name).write_text(body, encoding="utf-8")
    return inbox, target


def _preview(
    cfg: PathfinderConfig,
    inbox: Path,
    target: Path,
    journal: Path,
    **extra: Any,
) -> Dict[str, Any]:
    args: Dict[str, Any] = {
        "inbox_dir": str(inbox),
        "target_root": str(target),
        "journal_path": str(journal),
    }
    args.update(extra)
    return _call(cfg, "triage_files", args)


class TestV081PlanTokenSecurity(unittest.TestCase):
    """Plan-Bound トークンの正常系・異常系・TOCTOU・ホスト境界。"""

    # ------------------------------------------------------------------ 正常系
    def test_preview_issues_plan_token_and_bound_fingerprints(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            body = "カレーの作り方。玉ねぎを炒める。"
            inbox, target = _make_layout(root, {"a.txt": body})
            f = inbox / "a.txt"
            out = _preview(cfg, inbox, target, root / "journal.json")
            for key in ("plan_token", "plan_hash", "plan_id", "plan_expires_at_utc"):
                self.assertIn(key, out)
                self.assertTrue(out[key])
            self.assertEqual(out["applied"], False)
            self.assertEqual(len(out["ready_to_apply_moves"]), 1)
            self.assertEqual(out["ambiguous_candidate_moves"], [])

            payload = plan_tokens.verify_plan_token(out["plan_token"])
            self.assertEqual(payload.plan_hash, out["plan_hash"])
            self.assertEqual(len(payload.approved_ready_moves), 1)
            move = payload.approved_ready_moves[0]
            for key in (
                "src_path",
                "src_real",
                "src_sha256",
                "src_size",
                "src_mtime_ns",
                "is_symlink",
                "dst_dir_path",
                "dst_dir_real",
            ):
                self.assertIn(key, move)
            self.assertEqual(move["src_real"], str(f.resolve()))
            self.assertEqual(move["src_sha256"], hashlib.sha256(body.encode("utf-8")).hexdigest())
            self.assertEqual(move["src_size"], len(body.encode("utf-8")))
            self.assertEqual(move["src_mtime_ns"], f.stat().st_mtime_ns)
            self.assertFalse(move["is_symlink"])
            self.assertEqual(move["dst_dir_real"], str((target / "料理").resolve()))
            self.assertEqual(Path(out["plan"][0]["candidate_folders"][0]).resolve(), (target / "料理").resolve())

    def test_full_apply_then_undo_roundtrip_records_plan_hash(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            preview = _preview(cfg, inbox, target, journal)
            out = _call(
                cfg,
                "apply_triage_moves",
                {
                    "moves": preview["ready_to_apply_moves"],
                    "plan_token": preview["plan_token"],
                    "journal_path": str(journal),
                },
            )
            self.assertTrue(out["ok"])
            self.assertTrue(out["applied"])
            self.assertEqual(out["moved_count"], 1)
            self.assertEqual(out["plan_hash"], preview["plan_hash"])
            self.assertFalse((inbox / "a.txt").exists())
            self.assertTrue((target / "料理" / "a.txt").exists())
            history = json.loads(journal.read_text(encoding="utf-8"))
            self.assertEqual(history[-1]["plan_hash"], preview["plan_hash"])
            self.assertEqual(history[-1]["plan_id"], preview["plan_id"])

            undone = _call(cfg, "undo_triage", {"journal_path": str(journal)})
            self.assertTrue(undone["ok"])
            self.assertEqual(undone["restored_count"], 1)
            self.assertTrue((inbox / "a.txt").exists())
            self.assertFalse((target / "料理" / "a.txt").exists())
            history2 = json.loads(journal.read_text(encoding="utf-8"))
            self.assertTrue(history2[-1]["undone"])

    def test_partial_subset_apply_is_allowed(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(
                root,
                {"a.txt": "カレーの作り方。", "b.txt": "シチューの作り方。"},
            )
            journal = root / "journal.json"
            preview = _preview(cfg, inbox, target, journal)
            moves = preview["ready_to_apply_moves"]
            self.assertEqual(len(moves), 2)
            out = _call(
                cfg,
                "apply_triage_moves",
                {"moves": [moves[0]], "plan_token": preview["plan_token"], "journal_path": str(journal)},
            )
            self.assertEqual(out["moved_count"], 1)
            self.assertFalse(Path(moves[0]["src"]).exists())
            self.assertTrue(Path(moves[1]["src"]).exists())
            history = json.loads(journal.read_text(encoding="utf-8"))
            self.assertEqual(len(history[-1]["moves"]), 1)

            # 部分適用でもトークンは消費済み（残りは再プレビューが必要）
            again = _call(
                cfg,
                "apply_triage_moves",
                {"moves": [moves[1]], "plan_token": preview["plan_token"], "journal_path": str(journal)},
            )
            self.assertEqual(again["error_code"], plan_tokens.TOKEN_REUSED)
            self.assertEqual(again["moved_count"], 0)
            self.assertTrue(Path(moves[1]["src"]).exists())

    def test_ambiguous_candidate_within_previewed_range_and_undo(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"f.txt": "迷いメモ。"}, folders=("A", "B"))
            f = inbox / "f.txt"
            a_dir = target / "A"
            b_dir = target / "B"
            plan = FilingPlan(
                actions=[
                    FilingAction(
                        str(f),
                        "ambiguous",
                        str(a_dir),
                        0.5,
                        0.5,
                        "continue",
                        (str(a_dir),),
                        candidate_folder_ids=(str(a_dir), str(b_dir)),
                    )
                ],
                api_calls=1,
                total_latency_ms=0.0,
                total_input_tokens=0,
                total_output_tokens=0,
            )
            self.assertEqual(plan.to_dict()["plan"][0]["candidate_folders"], [str(a_dir), str(b_dir)])
            issued, ready, ambiguous = issue_triage_plan_token(plan)
            self.assertEqual(ready, [])
            self.assertEqual(len(ambiguous), 2)
            journal = root / "journal.json"

            out = _call(
                cfg,
                "apply_triage_moves",
                {
                    "moves": [{"src": str(f), "dst_dir": str(b_dir)}],
                    "plan_token": issued.token,
                    "journal_path": str(journal),
                },
            )
            self.assertEqual(out["moved_count"], 1)
            self.assertTrue((b_dir / "f.txt").exists())
            undone = _call(cfg, "undo_triage", {"journal_path": str(journal)})
            self.assertTrue(undone["ok"])
            self.assertTrue(f.exists())

            # 候補外フォルダへの差し替えは PLAN_MISMATCH（トークンは未消費のまま）
            outside = target / "outside"
            outside.mkdir()
            issued2, _r2, _a2 = issue_triage_plan_token(plan)
            bad = _call(
                cfg,
                "apply_triage_moves",
                {
                    "moves": [{"src": str(f), "dst_dir": str(outside)}],
                    "plan_token": issued2.token,
                    "journal_path": str(journal),
                },
            )
            self.assertEqual(bad["error_code"], plan_tokens.PLAN_MISMATCH)
            self.assertEqual(bad["moved_count"], 0)
            self.assertTrue(f.exists())
            # 失敗した検証では消費していないので、同じトークンで候補内なら適用できる
            ok = _call(
                cfg,
                "apply_triage_moves",
                {
                    "moves": [{"src": str(f), "dst_dir": str(a_dir)}],
                    "plan_token": issued2.token,
                    "journal_path": str(journal),
                },
            )
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["moved_count"], 1)
            self.assertTrue((a_dir / "f.txt").exists())

    def test_schema_requires_plan_token_and_describes_boundary(self) -> None:
        schemas = {s["name"]: s for s in TOOLS_SCHEMA}
        apply_schema = schemas["apply_triage_moves"]
        self.assertIn("plan_token", apply_schema["inputSchema"]["properties"])
        self.assertIn("plan_token", apply_schema["inputSchema"]["required"])
        desc = apply_schema["description"]
        for word in ("Purpose:", "Inputs:", "Outputs:", "Constraints:", "Errors:", "Example:"):
            self.assertIn(word, desc)
        self.assertIn("human consent", desc)
        self.assertIn("shell", desc)
        triage_desc = schemas["triage_files"]["description"]
        self.assertIn("UNPREVIEWED_APPLY_DISABLED", triage_desc)
        self.assertIn("human consent", triage_desc)

    # ------------------------------------------------------------ トークン異常系
    def test_missing_or_empty_token_returns_token_required(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            preview = _preview(cfg, inbox, target, journal)
            for args in (
                {"moves": preview["ready_to_apply_moves"], "journal_path": str(journal)},
                {"moves": preview["ready_to_apply_moves"], "plan_token": "", "journal_path": str(journal)},
                {"moves": preview["ready_to_apply_moves"], "plan_token": "   ", "journal_path": str(journal)},
            ):
                out = _call(cfg, "apply_triage_moves", args)
                self.assertEqual(out["error_code"], plan_tokens.TOKEN_REQUIRED)
                self.assertFalse(out["ok"])
                self.assertEqual(out["moved_count"], 0)
                self.assertTrue((inbox / "a.txt").exists())
                self.assertFalse(journal.exists())

    def test_tampered_unknown_and_wrong_prefix_tokens_are_invalid(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            preview = _preview(cfg, inbox, target, journal)
            token = preview["plan_token"]
            parts = token.split(".")
            self.assertEqual(len(parts), 3)
            flipped = "A" if parts[2][0] != "A" else "B"
            bad_sig = f"{parts[0]}.{parts[1]}.{flipped}{parts[2][1:]}"
            bad_payload_char = "A" if parts[1][0] != "A" else "B"
            bad_payload = f"{parts[0]}.{bad_payload_char}{parts[1][1:]}.{parts[2]}"
            for bad in (bad_sig, bad_payload, "s1pt1.aaaa.bbbb", "not-a-token", "v0.aaaa.bbbb"):
                out = _call(
                    cfg,
                    "apply_triage_moves",
                    {
                        "moves": preview["ready_to_apply_moves"],
                        "plan_token": bad,
                        "journal_path": str(journal),
                    },
                )
                self.assertEqual(out["error_code"], plan_tokens.TOKEN_INVALID)
                self.assertEqual(out["moved_count"], 0)
                self.assertTrue((inbox / "a.txt").exists())
                self.assertFalse(journal.exists())

    def test_expired_token_is_rejected(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            with mock.patch.dict(os.environ, {plan_tokens.PLAN_TOKEN_TTL_ENV: "0"}):
                preview = _preview(cfg, inbox, target, journal)
            out = _call(
                cfg,
                "apply_triage_moves",
                {
                    "moves": preview["ready_to_apply_moves"],
                    "plan_token": preview["plan_token"],
                    "journal_path": str(journal),
                },
            )
            self.assertEqual(out["error_code"], plan_tokens.TOKEN_EXPIRED)
            self.assertEqual(out["moved_count"], 0)
            self.assertTrue((inbox / "a.txt").exists())
            self.assertFalse(journal.exists())

    def test_reused_token_is_rejected_and_no_second_move(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            preview = _preview(cfg, inbox, target, journal)
            args = {
                "moves": preview["ready_to_apply_moves"],
                "plan_token": preview["plan_token"],
                "journal_path": str(journal),
            }
            first = _call(cfg, "apply_triage_moves", args)
            self.assertEqual(first["moved_count"], 1)
            second = _call(cfg, "apply_triage_moves", args)
            self.assertEqual(second["error_code"], plan_tokens.TOKEN_REUSED)
            self.assertEqual(second["moved_count"], 0)
            history = json.loads(journal.read_text(encoding="utf-8"))
            self.assertEqual(len(history), 1)

    def test_plan_mismatch_for_destination_swap_duplicate_and_malformed(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            preview = _preview(cfg, inbox, target, journal)
            move = preview["ready_to_apply_moves"][0]
            # プレビュー後に作った未提示フォルダへの差し替え
            wrong = target / "別フォルダ"
            wrong.mkdir()
            cases = [([{"src": move["src"], "dst_dir": str(wrong)}], preview["plan_token"])]
            for moves in (
                [move, move],
                [{"src": move["src"]}],
                [{"src": "", "dst_dir": move["dst_dir"]}],
                "not-a-list",
            ):
                fresh = _preview(cfg, inbox, target, journal)
                cases.append((moves, fresh["plan_token"]))
            for moves, token in cases:
                out = _call(
                    cfg,
                    "apply_triage_moves",
                    {"moves": moves, "plan_token": token, "journal_path": str(journal)},
                )
                self.assertEqual(out["error_code"], plan_tokens.PLAN_MISMATCH)
                self.assertEqual(out["moved_count"], 0)
                self.assertTrue((inbox / "a.txt").exists())
                self.assertFalse(journal.exists())

    def test_reject_open_set_file_cannot_be_mixed_into_apply(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"ok.txt": "カレーの作り方。", "ood.txt": "未知の個人メモ。"})
            ok_file = inbox / "ok.txt"
            ood_file = inbox / "ood.txt"
            folder = target / "料理"
            plan = FilingPlan(
                actions=[
                    FilingAction(str(ok_file), "assign", str(folder), 0.9, 0.9, "accept_h1", (str(folder),)),
                    FilingAction(str(ood_file), "reject_open_set", None, 0.1, 0.1, "accept_h0", ()),
                ],
                api_calls=1,
                total_latency_ms=0.0,
                total_input_tokens=0,
                total_output_tokens=0,
            )
            issued, ready, ambiguous = issue_triage_plan_token(plan)
            self.assertEqual(len(ready), 1)
            self.assertEqual(ambiguous, [])
            journal = root / "journal.json"
            out = _call(
                cfg,
                "apply_triage_moves",
                {
                    "moves": [{"src": str(ood_file), "dst_dir": str(folder)}],
                    "plan_token": issued.token,
                    "journal_path": str(journal),
                },
            )
            self.assertEqual(out["error_code"], plan_tokens.PLAN_MISMATCH)
            self.assertEqual(out["moved_count"], 0)
            self.assertTrue(ood_file.exists())
            self.assertTrue(ok_file.exists())
            self.assertFalse(journal.exists())

    # ------------------------------------------------------------------ TOCTOU
    def test_toctou_content_modification_is_rejected(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            preview = _preview(cfg, inbox, target, journal)
            (inbox / "a.txt").write_text("別の資料に書き換えられた。", encoding="utf-8")
            out = _call(
                cfg,
                "apply_triage_moves",
                {
                    "moves": preview["ready_to_apply_moves"],
                    "plan_token": preview["plan_token"],
                    "journal_path": str(journal),
                },
            )
            self.assertEqual(out["error_code"], plan_tokens.TOCTOU_MODIFIED)
            self.assertEqual(out["moved_count"], 0)
            self.assertTrue((inbox / "a.txt").exists())
            self.assertFalse((target / "料理" / "a.txt").exists())
            self.assertFalse(journal.exists())

    def test_toctou_symlink_swap_is_rejected(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            preview = _preview(cfg, inbox, target, journal)
            f = inbox / "a.txt"
            other = root / "other.txt"
            other.write_text("カレーの作り方。", encoding="utf-8")
            symlink_created = False
            try:
                f.unlink()
                os.symlink(other, f)
                symlink_created = True
            except (OSError, NotImplementedError):
                # Windows 非特権環境では symlink を作れないため、同じパスで
                # lstat が symlink を返した場合を人工的に再現して検証する。
                if not f.exists():
                    f.write_text("カレーの作り方。", encoding="utf-8")
            if symlink_created:
                out = _call(
                    cfg,
                    "apply_triage_moves",
                    {
                        "moves": preview["ready_to_apply_moves"],
                        "plan_token": preview["plan_token"],
                        "journal_path": str(journal),
                    },
                )
            else:
                approved = plan_tokens.verify_plan_token(preview["plan_token"]).approved_ready_moves[0]
                fake = {k: approved[k] for k in ("src_real", "src_sha256", "src_size", "src_mtime_ns")}
                fake["is_symlink"] = True
                with mock.patch(
                    "systemone_pathfinder.ux_ops._fingerprint_source_fields",
                    return_value=fake,
                ):
                    out = _call(
                        cfg,
                        "apply_triage_moves",
                        {
                            "moves": preview["ready_to_apply_moves"],
                            "plan_token": preview["plan_token"],
                            "journal_path": str(journal),
                        },
                    )
            self.assertEqual(out["error_code"], plan_tokens.TOCTOU_MODIFIED)
            self.assertEqual(out["moved_count"], 0)
            self.assertTrue(f.exists())
            self.assertFalse((target / "料理" / "a.txt").exists())
            self.assertFalse(journal.exists())

    def test_toctou_missing_source_is_rejected(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            preview = _preview(cfg, inbox, target, journal)
            (inbox / "a.txt").unlink()
            out = _call(
                cfg,
                "apply_triage_moves",
                {
                    "moves": preview["ready_to_apply_moves"],
                    "plan_token": preview["plan_token"],
                    "journal_path": str(journal),
                },
            )
            self.assertEqual(out["error_code"], plan_tokens.TOCTOU_MODIFIED)
            self.assertEqual(out["moved_count"], 0)
            self.assertFalse(journal.exists())

    def test_destination_deleted_or_replaced_or_link_retargeted_is_invalid(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            journal = root / "journal.json"

            # 1) 移動先ディレクトリ消失
            inbox1, target1 = _make_layout(root / "case1", {"a.txt": "カレーの作り方。"})
            preview1 = _preview(cfg, inbox1, target1, journal)
            shutil.rmtree(target1 / "料理")
            out1 = _call(
                cfg,
                "apply_triage_moves",
                {
                    "moves": preview1["ready_to_apply_moves"],
                    "plan_token": preview1["plan_token"],
                    "journal_path": str(journal),
                },
            )
            self.assertEqual(out1["error_code"], plan_tokens.DESTINATION_INVALID)
            self.assertTrue((inbox1 / "a.txt").exists())

            # 2) 移動先パスがファイルへ置換
            inbox2, target2 = _make_layout(root / "case2", {"a.txt": "カレーの作り方。"})
            preview2 = _preview(cfg, inbox2, target2, journal)
            shutil.rmtree(target2 / "料理")
            (target2 / "料理").write_text("not a directory", encoding="utf-8")
            out2 = _call(
                cfg,
                "apply_triage_moves",
                {
                    "moves": preview2["ready_to_apply_moves"],
                    "plan_token": preview2["plan_token"],
                    "journal_path": str(journal),
                },
            )
            self.assertEqual(out2["error_code"], plan_tokens.DESTINATION_INVALID)
            self.assertTrue((inbox2 / "a.txt").exists())

            # 3) 移動先 symlink の解決先が変わった場合（resolve の変化を再現）
            inbox3, target3 = _make_layout(root / "case3", {"a.txt": "カレーの作り方。"})
            preview3 = _preview(cfg, inbox3, target3, journal)
            dst_dir = target3 / "料理"
            retarget = target3 / "retarget"
            retarget.mkdir()
            real_resolve = Path.resolve

            def _fake_resolve(self: Path, strict: bool = False) -> Path:
                if os.path.abspath(str(self)) == os.path.abspath(str(dst_dir)):
                    return retarget.resolve(strict=strict)
                return real_resolve(self, strict=strict)

            with mock.patch.object(Path, "resolve", _fake_resolve):
                out3 = _call(
                    cfg,
                    "apply_triage_moves",
                    {
                        "moves": preview3["ready_to_apply_moves"],
                        "plan_token": preview3["plan_token"],
                        "journal_path": str(journal),
                    },
                )
            self.assertEqual(out3["error_code"], plan_tokens.DESTINATION_INVALID)
            self.assertTrue((inbox3 / "a.txt").exists())
            self.assertFalse(journal.exists())

    # ------------------------------------------- 未プレビュー apply=true 境界
    def test_unpreviewed_apply_truthy_is_disabled_by_default(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ, {plan_tokens.UNPREVIEWED_APPLY_ENV: "0"}
        ):
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            with mock.patch("systemone_pathfinder.mcp_server.DecisionFiler") as filer_cls:
                out = _call(
                    cfg,
                    "triage_files",
                    {
                        "inbox_dir": str(inbox),
                        "target_root": str(target),
                        "journal_path": str(journal),
                        "apply": True,
                    },
                )
            self.assertEqual(out["error_code"], plan_tokens.UNPREVIEWED_APPLY_DISABLED)
            self.assertFalse(out["ok"])
            self.assertFalse(out["applied"])
            self.assertEqual(out["moved_count"], 0)
            self.assertFalse(filer_cls.called)
            self.assertTrue((inbox / "a.txt").exists())
            self.assertFalse(journal.exists())

    def test_unpreviewed_apply_opt_in_uses_same_journal_path(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ, {plan_tokens.UNPREVIEWED_APPLY_ENV: "1"}
        ):
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            out = _call(
                cfg,
                "triage_files",
                {
                    "inbox_dir": str(inbox),
                    "target_root": str(target),
                    "journal_path": str(journal),
                    "apply": True,
                },
            )
            self.assertTrue(out["applied"])
            self.assertEqual(out["transaction"]["moved_count"], 1)
            self.assertTrue(out["transaction"]["plan_hash"])
            self.assertFalse((inbox / "a.txt").exists())
            history = json.loads(journal.read_text(encoding="utf-8"))
            self.assertEqual(history[-1]["plan_hash"], out["transaction"]["plan_hash"])
            undone = _call(cfg, "undo_triage", {"journal_path": str(journal)})
            self.assertTrue(undone["ok"])
            self.assertTrue((inbox / "a.txt").exists())

    # -------------------------------------------------------- CLI 同一経路・秘密
    def test_cli_apply_goes_through_plan_token_and_journal(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ, {plan_tokens.UNPREVIEWED_APPLY_ENV: "0"}
        ):
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(
                    [
                        "triage",
                        "--inbox",
                        str(inbox),
                        "--target",
                        str(target),
                        "--journal",
                        str(journal),
                        "--provider",
                        "mock",
                        "--apply",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertTrue(out["applied"])
            self.assertEqual(out["transaction"]["moved_count"], 1)
            self.assertTrue(out["transaction"]["plan_hash"])
            history = json.loads(journal.read_text(encoding="utf-8"))
            self.assertEqual(history[-1]["plan_hash"], out["transaction"]["plan_hash"])
            self.assertFalse((inbox / "a.txt").exists())
            undone = _call(cfg, "undo_triage", {"journal_path": str(journal)})
            self.assertTrue(undone["ok"])
            self.assertTrue((inbox / "a.txt").exists())

    def test_token_secret_and_token_string_do_not_leak_to_outputs_or_journal(self) -> None:
        cfg = _cfg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox, target = _make_layout(root, {"a.txt": "カレーの作り方。"})
            journal = root / "journal.json"
            preview = _preview(cfg, inbox, target, journal)
            out = _call(
                cfg,
                "apply_triage_moves",
                {
                    "moves": preview["ready_to_apply_moves"],
                    "plan_token": preview["plan_token"],
                    "journal_path": str(journal),
                },
            )
            secret_hex = plan_tokens._SECRET_KEY.hex()  # noqa: SLF001 (test-only leak check)
            blob = json.dumps({"preview": preview, "apply": out}, ensure_ascii=False)
            self.assertNotIn(secret_hex, blob)
            journal_text = journal.read_text(encoding="utf-8")
            self.assertNotIn(secret_hex, journal_text)
            self.assertNotIn(preview["plan_token"], journal_text)
            self.assertIn(preview["plan_hash"], journal_text)


if __name__ == "__main__":
    unittest.main()
