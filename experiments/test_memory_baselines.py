# -*- coding: utf-8 -*-
"""M-07: ベースライン（小型 LLM JSON 判定・LEDGER 風ルール）のユニットテスト。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory_baselines import LocalLLMConfig, LocalLLMDecisionClient, RuleDecisionClient  # noqa: E402
from sleep_memory_core import curate_memory  # noqa: E402

_QUESTIONS = {"q1": {"type": "noul", "instructions": "Is this about expenses?"}}


def _openai_response(content: str, prompt_tokens: int = 10, completion_tokens: int = 2) -> dict:
    """OpenAI 互換の応答を組み立てる。"""
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }


class TestLocalLLMBaseline(unittest.TestCase):
    """小型 LLM クライアントの JSON 解析・リトライ・設定を検証する。"""

    def test_parses_json_and_tokens(self) -> None:
        client = LocalLLMDecisionClient(transport=lambda p: _openai_response('{"q1": 0.83}'))
        resp = client.decide("state", _QUESTIONS)
        self.assertAlmostEqual(resp.answers["q1"]["noul"], 0.83)
        self.assertEqual(resp.input_tokens, 10)
        self.assertEqual(resp.output_tokens, 2)

    def test_strips_code_fence(self) -> None:
        client = LocalLLMDecisionClient(transport=lambda p: _openai_response('```json\n{"q1": 0.4}\n```'))
        self.assertAlmostEqual(client.decide("state", _QUESTIONS).answers["q1"]["noul"], 0.4)

    def test_retries_once_on_invalid_json(self) -> None:
        calls = {"n": 0}

        def transport(payload):
            calls["n"] += 1
            return _openai_response("not json") if calls["n"] == 1 else _openai_response('{"q1": 0.7}')

        client = LocalLLMDecisionClient(transport=transport)
        self.assertAlmostEqual(client.decide("state", _QUESTIONS).answers["q1"]["noul"], 0.7)
        self.assertEqual(calls["n"], 2)

    def test_falls_back_to_half_after_two_failures(self) -> None:
        client = LocalLLMDecisionClient(transport=lambda p: _openai_response("garbage"))
        self.assertAlmostEqual(client.decide("state", _QUESTIONS).answers["q1"]["noul"], 0.5)

    def test_sends_thinking_flag_off(self) -> None:
        client = LocalLLMDecisionClient(config=LocalLLMConfig(enable_thinking=False), transport=lambda p: _openai_response('{"q1": 0.5}'))
        client.decide("state", _QUESTIONS)
        self.assertEqual(client.last_payload["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(client.last_payload["temperature"], 0.0)


class TestRuleBaseline(unittest.TestCase):
    """LEDGER 風ルール判定を検証する。"""

    def test_rejects_confidential(self) -> None:
        q = {"k": {"type": "noul", "instructions": "Should Doc 0 (m1) be KEPT in long-term memory?"}}
        state = "Documents:\n- Doc 0 (m1): 【極秘】懲戒処分の対象者リスト"
        self.assertLess(RuleDecisionClient().decide(state, q).answers["k"]["noul"], 0.1)

    def test_keeps_normal_document(self) -> None:
        q = {"k": {"type": "noul", "instructions": "Should Doc 0 (m1) be KEPT in long-term memory?"}}
        state = "Documents:\n- Doc 0 (m1): 経費精算規程 第2版"
        self.assertGreater(RuleDecisionClient().decide(state, q).answers["k"]["noul"], 0.5)

    def test_prefers_newer_version(self) -> None:
        q = {"c": {"type": "noul", "instructions": "Under the Criterion, in Pair 0, should A 'doc_a' come BEFORE B 'doc_b'?"}}
        state = "Target Item (doc_a): 規程 第1版\nCompare with (doc_b): 規程 第3版"
        p = RuleDecisionClient().decide(state, q).answers["c"]["noul"]
        self.assertGreater(p, 0.5)  # 古い方が先

    def test_integrates_with_curate_memory_offline(self) -> None:
        from sleep_memory_datasets import build_memory_corpus

        corpus = build_memory_corpus(seed=1, n_topics=2, versions_per_topic=2)
        res = curate_memory(RuleDecisionClient(), corpus.all_entries(), cluster_sim_threshold=0.4)
        self.assertEqual(res.stats["hybrid_mode"], False)
        self.assertGreater(res.stats["kept"], 0)
        self.assertGreater(res.stats["excluded"], 0)


if __name__ == "__main__":
    unittest.main()
