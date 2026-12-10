# -*- coding: utf-8 -*-
"""Issue #5: batched Layer B verification must cut calls without changing decisions."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from systemone_pathfinder.client import MockDecisionClient
from systemone_pathfinder.decision_filing import DecisionFiler, FolderTreeAdapter
from systemone_pathfinder.ux_ops import load_directory_items


def _scorer(state: str, q_spec: dict) -> dict:
    instructions = str(q_spec.get("instructions", ""))
    if "料理" in instructions:
        return {"probability": 0.90}
    if "財務" in instructions:
        return {"probability": 0.50}
    return {"probability": 0.10}


def _flat_scorer(state: str, q_spec: dict) -> dict:
    """No early accept: every candidate must be verified (serial would call M times)."""
    instructions = str(q_spec.get("instructions", ""))
    if "料理" in instructions:
        return {"probability": 0.55}
    if "財務" in instructions:
        return {"probability": 0.50}
    return {"probability": 0.45}


def _run(batch: bool):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        target = root / "target"
        for folder in ("料理", "財務", "仕事"):
            (target / folder).mkdir(parents=True)
        (target / "料理" / "existing.txt").write_text("レシピ集", encoding="utf-8")
        inbox = root / "inbox"
        inbox.mkdir()
        (inbox / "カレー.txt").write_text("カレーの作り方メモ。", encoding="utf-8")

        items = load_directory_items(inbox, recursive=False, max_files=10)
        client = MockDecisionClient(scorer=_flat_scorer)
        adapter = FolderTreeAdapter.from_filesystem(target, view_mode="view_b_folder_summary")
        filer = DecisionFiler(
            client=client,
            adapter=adapter,
            top_m=3,
            tau_accept=0.65,
            tau_reject=0.40,
            max_api_calls=100,
            batch_layer_b=batch,
        )
        plan = filer.file_items(items, root_id=str(target), criterion="書類の種類で仕訳")
        actions = [
            (a.decision, Path(a.target_folder_id).name if a.target_folder_id else None)
            for a in plan.actions
        ]
        return client.call_count, plan.api_calls, actions, filer, items, target


class TestV031BatchFiling(unittest.TestCase):
    """Issue #5: Layer B バッチ並列検証の自動検証。"""

    def test_batched_layer_b_uses_fewer_calls_with_same_decisions(self) -> None:
        serial_calls, _, serial_actions, _, _, _ = _run(batch=False)
        batch_calls, _, batch_actions, _, _, _ = _run(batch=True)
        self.assertLess(batch_calls, serial_calls)
        self.assertEqual(batch_actions, serial_actions)

    def test_verify_memberships_batched_is_one_call_for_three_folders(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "target"
            for folder in ("料理", "財務", "仕事"):
                (target / folder).mkdir(parents=True)
            inbox = root / "inbox"
            inbox.mkdir()
            (inbox / "a.txt").write_text("メモ", encoding="utf-8")
            items = load_directory_items(inbox, recursive=False, max_files=10)
            client = MockDecisionClient(scorer=_scorer)
            adapter = FolderTreeAdapter.from_filesystem(target, view_mode="view_b_folder_summary")
            filer = DecisionFiler(client=client, adapter=adapter, top_m=3, batch_layer_b=True)
            folder_ids = [str(target / f) for f in ("料理", "財務", "仕事")]
            before = client.call_count
            probs, calls, _lat, _in_tok, _out_tok = filer._verify_memberships_batched(
                items[0], folder_ids, "書類の種類で仕訳", ""
            )
            self.assertEqual(calls, 1)
            self.assertEqual(client.call_count - before, 1)
            self.assertEqual(set(probs), set(folder_ids))
            self.assertGreater(probs[folder_ids[0]], probs[folder_ids[1]])
            self.assertGreater(probs[folder_ids[1]], probs[folder_ids[2]])


if __name__ == "__main__":
    unittest.main()
