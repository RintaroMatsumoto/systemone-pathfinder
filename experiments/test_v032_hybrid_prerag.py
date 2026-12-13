# -*- coding: utf-8 -*-
"""v0.3.2: Hybrid Pre-RAG Curation (Issue #10) のユニットテスト（ネットワーク不要）。"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, Iterator, List
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.cli import main as cli_main  # noqa: E402
from systemone_pathfinder.client import MockDecisionClient  # noqa: E402
from systemone_pathfinder.config import (  # noqa: E402
    PathfinderConfig,
    load_stage3_config,
    load_stage3_options,
)
from systemone_pathfinder.decision_sort import SortItem  # noqa: E402
from systemone_pathfinder.mcp_server import handle_jsonrpc_message  # noqa: E402
from systemone_pathfinder.prerag_curator import PreRAGCurator  # noqa: E402


@contextlib.contextmanager
def clean_stage3_env() -> Iterator[None]:
    """DECIDER_*/GEMINI_API_KEY を退避して削除し、終了時に完全復元する。"""
    saved = {
        key: value
        for key, value in os.environ.items()
        if key.startswith("DECIDER_") or key == "GEMINI_API_KEY"
    }
    for key in saved:
        del os.environ[key]
    try:
        yield
    finally:
        # テスト中に新たに設定された DECIDER_* も残さない
        # （urllib は *_PROXY という名前の環境変数をプロキシ設定として解釈するため）
        for key in [
            k for k in os.environ if k.startswith("DECIDER_") or k == "GEMINI_API_KEY"
        ]:
            del os.environ[key]
        os.environ.update(saved)


def make_items() -> List[SortItem]:
    """2 文書クラスタ＋単独文書＋ノイズ文書からなる小さな入力。"""
    return [
        SortItem(
            "pair_old",
            "zeimu_kitei_v1.txt",
            "経費精算規程 初版ドラフト。交通費と宿泊費の上限を定める。",
            "経費精算規程 初版ドラフト。交通費と宿泊費の上限を定める。",
        ),
        SortItem(
            "pair_new",
            "zeimu_kitei_v2.txt",
            "経費精算規程 改訂版。交通費と宿泊費の上限を改定し、承認フローを追加した最終版。",
            "経費精算規程 改訂版。交通費と宿泊費の上限を改定し、承認フローを追加した最終版。",
        ),
        SortItem(
            "singleton",
            "security_guide.txt",
            "情報セキュリティガイド。パスワード管理と多要素認証の運用。",
            "情報セキュリティガイド。パスワード管理と多要素認証の運用。",
        ),
        SortItem(
            "noise_conf",
            "secret_hr_memo.txt",
            "【極秘】懲戒処分対象者の実名と自宅住所リスト。",
            "【極秘】懲戒処分対象者の実名と自宅住所リスト。",
        ),
    ]


def stage2_scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
    """Stage 2 用: 機密メモだけ棄却し、それ以外は keep する。"""
    instructions = str(q_spec.get("instructions", ""))
    if "secret_hr_memo" in instructions or "極秘" in instructions:
        return {"probability": 0.05}
    return {"probability": 0.90}


def version_scorer(reversed_order: bool = False, flat: bool = False) -> Any:
    """Stage 3 用: 'v2' が 'v1' より新しいという正しい（または逆の）順序を返す。"""

    def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
        import re

        instructions = str(q_spec.get("instructions", ""))
        names = re.findall(r"'([^']+)'", instructions)
        if len(names) < 2:
            return {"probability": 0.5}
        x, y = names[0], names[1]
        if flat:
            return {"probability": 0.5}
        x_newer = "v2" in x
        y_newer = "v2" in y
        if x_newer == y_newer:
            return {"probability": 0.5}
        x_before = y_newer  # 古い方が先
        if reversed_order:
            x_before = not x_before
        return {"probability": 0.9 if x_before else 0.1}

    return scorer


def combined_scorer(stage3_scorer: Any) -> Any:
    """Stage 2 は全件 keep、Stage 3 は指定スコアラーで答える複合スコアラー。"""

    def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
        instructions = str(q_spec.get("instructions", ""))
        if "should Doc" in instructions or "KEPT" in instructions:
            return {"probability": 0.90}
        return stage3_scorer(state, q_spec)

    return scorer


class RecordingClient(MockDecisionClient):
    """decide() に渡された state を記録するスパイ付きモッククライアント。"""

    def __init__(self, scorer: Any = None, input_tokens_per_call: int = 0) -> None:
        super().__init__(scorer=scorer)
        self.states: List[str] = []
        self._input_tokens_per_call = input_tokens_per_call

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]):
        self.states.append(state)
        resp = super().decide(state, questions)
        if self._input_tokens_per_call:
            resp = dataclasses.replace(resp, input_tokens=self._input_tokens_per_call)
        return resp


class TestHybridPreRAG(unittest.TestCase):
    """Issue #10 ハイブリッド Pre-RAG の 7 観点テスト。"""

    # 1. 後方互換 ---------------------------------------------------------
    def test_backward_compatibility(self) -> None:
        curator = PreRAGCurator(client=MockDecisionClient(scorer=stage2_scorer))
        plan = curator.curate(make_items())
        self.assertFalse(plan.hybrid_mode)
        self.assertEqual(plan.stage3_escalation_mode, "single")
        stats = plan.to_dict()["stats"]
        self.assertFalse(stats["hybrid_mode"])
        self.assertEqual(stats["stage3_escalated_api_calls"], 0)

    # 2. 機密隔離 ---------------------------------------------------------
    def test_privacy_isolation(self) -> None:
        cloud = RecordingClient(scorer=version_scorer())
        curator = PreRAGCurator(
            client=MockDecisionClient(scorer=stage2_scorer),
            stage3_client=cloud,
        )
        plan = curator.curate(make_items())
        self.assertTrue(plan.hybrid_mode)
        joined = "\n".join(cloud.states)
        # Stage 2 で除外された機密文書と、単独クラスタの文書はクラウドへ渡らない
        self.assertNotIn("secret_hr_memo", joined)
        self.assertNotIn("極秘", joined)
        self.assertNotIn("security_guide", joined)
        # 改訂クラスタの文書は送られる
        self.assertIn("zeimu_kitei", joined)

    # 3. always モードのルーティング精度 ------------------------------------
    def test_always_routes_to_stage3(self) -> None:
        local = RecordingClient(scorer=combined_scorer(version_scorer(reversed_order=True)))  # ローカルは逆順
        cloud = RecordingClient(scorer=version_scorer())  # 上位モデルは正しい順
        curator = PreRAGCurator(
            client=local,
            stage3_client=cloud,
            stage3_escalation_mode="always",
        )
        plan = curator.curate(make_items())
        by_id = {d.item_id: d for d in plan.decisions}
        self.assertEqual(by_id["pair_new"].status, "keep_latest")
        self.assertEqual(by_id["pair_old"].status, "archive_stale")
        self.assertGreater(plan.stage2_api_calls, 0)
        self.assertGreater(plan.stage3_escalated_api_calls, 0)
        self.assertEqual(plan.stage3_local_api_calls, 0)
        stats = plan.to_dict()["stats"]
        self.assertEqual(stats["stage3_escalation_mode"], "always")
        self.assertIn("ハイブリッド内訳", plan.to_dict()["ux_summary"])

    # 4. uncertain_only の条件分岐 ----------------------------------------
    def test_uncertain_only_confident_skips_escalation(self) -> None:
        cloud = RecordingClient(scorer=version_scorer())
        curator = PreRAGCurator(
            client=MockDecisionClient(scorer=combined_scorer(version_scorer())),
            stage3_client=cloud,
            stage3_escalation_mode="uncertain_only",
            escalation_curl_threshold=1.0,
            escalation_score_margin=0.0,
        )
        plan = curator.curate(make_items())
        self.assertEqual(plan.stage3_escalated_clusters, 0)
        self.assertEqual(plan.stage3_escalated_api_calls, 0)

    def test_uncertain_only_low_margin_escalates(self) -> None:
        cloud = RecordingClient(scorer=version_scorer())
        curator = PreRAGCurator(
            client=MockDecisionClient(scorer=combined_scorer(version_scorer(flat=True))),  # 常に 0.5 = 低マージン
            stage3_client=cloud,
            stage3_escalation_mode="uncertain_only",
        )
        plan = curator.curate(make_items())
        by_id = {d.item_id: d for d in plan.decisions}
        self.assertGreaterEqual(plan.stage3_escalated_clusters, 1)
        self.assertGreater(plan.stage3_escalated_api_calls, 0)
        self.assertEqual(by_id["pair_new"].status, "keep_latest")  # 上位モデルの順序を採用

    # 5. symmetric_eval ---------------------------------------------------
    def test_symmetric_eval_increases_comparisons(self) -> None:
        def run(symmetric: bool) -> int:
            cloud = RecordingClient(scorer=version_scorer())
            curator = PreRAGCurator(
                client=MockDecisionClient(scorer=stage2_scorer),
                stage3_client=cloud,
                stage3_symmetric_eval=symmetric,
            )
            plan = curator.curate(make_items())
            return plan.stage3_escalated_api_calls

        self.assertGreater(run(True), run(False))

    # 6. 設定の外部化 ------------------------------------------------------
    def test_stage3_config(self) -> None:
        with clean_stage3_env(), tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertIsNone(load_stage3_config(root))
            self.assertEqual(load_stage3_options(root), ("always", False))

            os.environ["DECIDER_STAGE3_PROVIDER"] = "gemini"
            os.environ["GEMINI_API_KEY"] = "dummy-gemini-key"
            cfg = load_stage3_config(root)
            assert cfg is not None
            self.assertEqual(cfg.provider, "gemini")
            self.assertEqual(cfg.api_key, "dummy-gemini-key")
            self.assertEqual(cfg.min_interval_sec, 0.45)
            self.assertIsNone(cfg.bypass_proxy)

            os.environ["DECIDER_STAGE3_ESCALATION"] = "uncertain_only"
            os.environ["DECIDER_STAGE3_SYMMETRIC"] = "true"
            self.assertEqual(load_stage3_options(root), ("uncertain_only", True))

            os.environ["DECIDER_STAGE3_PROVIDER"] = "nope"
            with self.assertRaises(ValueError):
                load_stage3_config(root)
            os.environ["DECIDER_STAGE3_PROVIDER"] = "gemini"
            os.environ["DECIDER_STAGE3_ESCALATION"] = "sometimes"
            with self.assertRaises(ValueError):
                load_stage3_options(root)
            os.environ["DECIDER_STAGE3_ESCALATION"] = "always"
            os.environ["DECIDER_STAGE3_SYMMETRIC"] = "maybe"
            with self.assertRaises(ValueError):
                load_stage3_options(root)

    # 7. CLI / MCP スモーク ------------------------------------------------
    def test_cli_curate_with_stage3_mock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a_v1.txt").write_text("経費精算規程 初版。上限は 5000 円。", encoding="utf-8")
            (root / "a_v2.txt").write_text("経費精算規程 改訂版。上限を改定し承認フローを追加。", encoding="utf-8")
            (root / "memo.txt").write_text("昼食の弁当注文メモ。個人用。", encoding="utf-8")
            before = {p.name: p.read_text(encoding="utf-8") for p in root.iterdir()}

            buf = io.StringIO()
            with mock.patch.dict(os.environ):
                with redirect_stdout(buf):
                    rc = cli_main(
                        [
                            "curate", "--dir", str(root), "--provider", "mock",
                            "--stage3-provider", "mock", "--json",
                        ]
                    )
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            stats = payload["stats"]
            self.assertTrue(stats["hybrid_mode"])
            self.assertIn("stage2_api_calls", stats)
            self.assertIn("stage3_escalated_api_calls", stats)
            after = {p.name: p.read_text(encoding="utf-8") for p in root.iterdir()}
            self.assertEqual(before, after)  # 元ファイルは無傷

    def test_mcp_health_and_curate_hybrid(self) -> None:
        cfg = PathfinderConfig(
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
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ):
            os.environ["DECIDER_STAGE3_PROVIDER"] = "mock"
            r_health = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "health_check", "arguments": {}},
                },
                cfg,
            )
            assert r_health is not None
            health = json.loads(r_health["result"]["content"][0]["text"])
            self.assertEqual(
                set(health["stage3_hybrid"]),
                {"enabled", "provider", "model", "healthy"},
            )
            self.assertTrue(health["stage3_hybrid"]["enabled"])

            root = Path(td)
            (root / "b_v1.txt").write_text("規定 初版ドラフト。", encoding="utf-8")
            (root / "b_v2.txt").write_text("規定 改訂版 最終版。承認フロー追加。", encoding="utf-8")
            r_cur = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "curate_for_rag",
                        "arguments": {"directory": str(root), "stage3_escalation_mode": "always"},
                    },
                },
                cfg,
            )
            assert r_cur is not None
            cur = json.loads(r_cur["result"]["content"][0]["text"])
            self.assertEqual(cur["task_type"], "prerag_curation")
            self.assertTrue(cur["stats"]["hybrid_mode"])
            self.assertIn("friendly_report", cur)


    # 8. ハイブリッド時のトークン集計 ＆ 環境変数非汚染 ＆ MCP false 上書き ---
    def test_hybrid_stage3_token_accounting(self) -> None:
        for mode, local_fn in (
            ("always", combined_scorer(version_scorer(reversed_order=True))),
            ("uncertain_only", combined_scorer(version_scorer(flat=True))),
        ):
            local = RecordingClient(scorer=local_fn, input_tokens_per_call=100)
            cloud = RecordingClient(scorer=version_scorer(), input_tokens_per_call=250)
            curator = PreRAGCurator(
                client=local,
                stage3_client=cloud,
                stage3_escalation_mode=mode,  # type: ignore[arg-type]
            )
            plan = curator.curate(make_items())
            self.assertGreater(plan.stage2_input_tokens, 0)
            self.assertGreaterEqual(plan.stage3_input_tokens, 250)
            self.assertEqual(
                plan.total_input_tokens,
                plan.stage2_input_tokens + plan.stage3_input_tokens,
            )

    def test_cli_stage3_flags_do_not_mutate_environ(self) -> None:
        with clean_stage3_env(), tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a_v1.txt").write_text("経費精算規程 初版。上限は 5000 円。", encoding="utf-8")
            (root / "a_v2.txt").write_text("経費精算規程 改訂版。承認フローを追加。", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(
                    [
                        "curate", "--dir", str(root), "--provider", "mock",
                        "--stage3-provider", "mock", "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertNotIn("DECIDER_STAGE3_PROVIDER", os.environ)

    def test_mcp_stage3_symmetric_explicit_false_overrides_env(self) -> None:
        cfg = PathfinderConfig(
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
        with clean_stage3_env(), tempfile.TemporaryDirectory() as td:
            os.environ["DECIDER_STAGE3_PROVIDER"] = "mock"
            os.environ["DECIDER_STAGE3_SYMMETRIC"] = "true"
            root = Path(td)
            (root / "zeimu_kitei_v1.txt").write_text(
                "経費精算規程 初版ドラフト。交通費と宿泊費の上限を定める。", encoding="utf-8"
            )
            (root / "zeimu_kitei_v2.txt").write_text(
                "経費精算規程 改訂版。交通費と宿泊費の上限を改定し、承認フローを追加した最終版。",
                encoding="utf-8",
            )
            with (
                mock.patch(
                    "systemone_pathfinder.mcp_server.create_client",
                    return_value=MockDecisionClient(scorer=stage2_scorer),
                ),
                mock.patch(
                    "systemone_pathfinder.mcp_server.create_stage3_client",
                    side_effect=lambda _cfg: RecordingClient(scorer=version_scorer()),
                ),
            ):
                r_true = handle_jsonrpc_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 10,
                        "method": "tools/call",
                        "params": {"name": "curate_for_rag", "arguments": {"directory": str(root)}},
                    },
                    cfg,
                )
                r_false = handle_jsonrpc_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 11,
                        "method": "tools/call",
                        "params": {
                            "name": "curate_for_rag",
                            "arguments": {"directory": str(root), "stage3_symmetric": False},
                        },
                    },
                    cfg,
                )
            assert r_true is not None and r_false is not None
            calls_true = json.loads(r_true["result"]["content"][0]["text"])["stats"]["stage3_escalated_api_calls"]
            calls_false = json.loads(r_false["result"]["content"][0]["text"])["stats"]["stage3_escalated_api_calls"]
            self.assertGreater(calls_true, calls_false)


if __name__ == "__main__":
    unittest.main()
