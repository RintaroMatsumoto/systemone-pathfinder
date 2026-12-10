"""AkinatorSearcher を用いた能動ユーザーニーズ特定・Active Tie-Break モジュール。

主な機能:
- 具体例ペア質問の生成（ソート用：前後関係 / 仕訳用：同一フォルダ帰属）
- 既存 AkinatorSearcher（情報利得最大化）をラップした最小質問回数での潜在基準特定
- 応答履歴から後段 DecisionSorter / DecisionFiler 用の基準アンカー例示を抽出
- 高 CurlRatio または曖昧ペアに対する 1 問 Active Tie-Break による HodgeRank 再計算
"""

from __future__ import annotations

import logging
import math
import random
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Literal, Sequence, Tuple

from .akinator import AkinatorResult, AkinatorSearcher, Hypothesis
from .client import DecisionClient
from .decision_sort import PairwiseEdge, SortItem, SortPlan, hodge_rank

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ElicitationResult:
    """基準特定の結果（Layer 1 -> Layer 2 / 後段エンジン接続用）。"""

    identified_hypothesis: Hypothesis
    akinator_result: AkinatorResult
    anchor_examples: List[Tuple[str, bool]]
    api_calls: int

    def to_dict(self) -> Dict[str, Any]:
        """JSON シリアライズ可能な辞書へ変換する。"""
        return {
            "schema_version": "1.0",
            "identified_id": self.identified_hypothesis.hyp_id,
            "identified_description": self.identified_hypothesis.description,
            "confidence": self.akinator_result.confidence,
            "questions_asked": self.akinator_result.questions_asked,
            "converged": self.akinator_result.converged,
            "api_calls": self.api_calls,
            "anchor_examples": [
                {"question": q, "answer_yes": ans}
                for q, ans in self.anchor_examples
            ],
        }


class CriterionElicitor:
    """既存 AkinatorSearcher をラップし、具体例ペアから潜在基準を特定するエンジン。"""

    def __init__(
        self,
        client: DecisionClient,
        stop_confidence: float = 0.85,
        max_api_calls: int = 500,
        seed: int = 42,
    ) -> None:
        self._client = client
        self._searcher = AkinatorSearcher(client=client, stop_confidence=stop_confidence)
        self._max_api_calls = max_api_calls
        self._seed = seed

    def generate_sort_question_entries(
        self,
        items: Sequence[SortItem],
        max_pairs: int = 12,
    ) -> List[Dict[str, str]]:
        """ソート用の具体例ペア質問を安定した pair_id 付きで生成する。

        pair_id は比較対象 2 文書の item_id を ``|`` で連結したもの。質問文が
        再生成で微妙に変わっても回答を照合できるようにするための識別子。
        """
        pairs = self._sample_diverse_pairs(items, max_pairs=max_pairs)
        return [
            {
                "pair_id": f"{a.item_id}|{b.item_id}",
                "question": (
                    f"Should '{a.title}' ({a.preview_text[:120]}) come BEFORE "
                    f"'{b.title}' ({b.preview_text[:120]})?"
                ),
            }
            for a, b in pairs
        ]

    def generate_sort_questions(
        self,
        items: Sequence[SortItem],
        max_pairs: int = 12,
    ) -> List[str]:
        """ソート用の具体例ペア質問列を生成する。"""
        return [
            entry["question"]
            for entry in self.generate_sort_question_entries(items, max_pairs=max_pairs)
        ]

    def generate_filing_questions(
        self,
        items: Sequence[SortItem],
        max_pairs: int = 12,
    ) -> List[str]:
        """仕訳用の具体例ペア質問列を生成する。"""
        pairs = self._sample_diverse_pairs(items, max_pairs=max_pairs)
        return [
            f"Should '{a.title}' and '{b.title}' be placed in the SAME folder?"
            for a, b in pairs
        ]

    def elicit(
        self,
        hypotheses: Sequence[Hypothesis],
        items: Sequence[SortItem],
        oracle_fn: Callable[[str], bool],
        task_type: Literal["sort", "filing"] = "sort",
        max_questions: int = 8,
        candidate_questions: Sequence[str] | None = None,
    ) -> ElicitationResult:
        """具体例ペア質問で潜在基準を特定し、アンカー例示を返す。

        Args:
            hypotheses: 候補基準の Hypothesis 列。
            items: 具体例生成用の SortItem 列。
            oracle_fn: 質問文字列を受け取り bool を返す仮想オラクル。
            task_type: "sort" または "filing"。
            max_questions: 最大質問回数。
            candidate_questions: 事前指定の質問列（省略時は items から自動生成）。

        Returns:
            ElicitationResult インスタンス。
        """
        if not hypotheses:
            raise ValueError("hypotheses must not be empty")
        if len(hypotheses) > self._max_api_calls:
            raise RuntimeError(
                f"max_api_calls ({self._max_api_calls}) exceeded by hypotheses count ({len(hypotheses)})"
            )

        if candidate_questions is not None:
            questions = list(candidate_questions)
        elif task_type == "sort":
            questions = self.generate_sort_questions(items)
        else:
            questions = self.generate_filing_questions(items)

        if not questions:
            raise ValueError("candidate_questions must not be empty")

        session_cache: Dict[str, bool] = {}

        def cached_oracle(q: str) -> bool:
            if q not in session_cache:
                session_cache[q] = bool(oracle_fn(q))
            return session_cache[q]

        res = self._searcher.run(
            hypotheses=hypotheses,
            candidate_questions=questions,
            oracle_fn=cached_oracle,
            max_questions=max_questions,
        )
        hyp_map = {h.hyp_id: h for h in hypotheses}
        identified = hyp_map[res.identified_id]
        anchors = [(step.question, step.answer_yes) for step in res.trace]

        return ElicitationResult(
            identified_hypothesis=identified,
            akinator_result=res,
            anchor_examples=anchors,
            api_calls=len(hypotheses),
        )

    def active_tie_break(
        self,
        sort_plan: SortPlan,
        items: Sequence[SortItem],
        edges: Sequence[PairwiseEdge],
        oracle_fn: Callable[[str], bool],
        curl_threshold: float = 0.15,
    ) -> SortPlan:
        """高 Curl または曖昧ペアに対し 1 問だけオラクル確認を行い HodgeRank を再計算する。

        Args:
            sort_plan: 既存の SortPlan。
            items: 全 SortItem 列。
            edges: 観測済み PairwiseEdge 列。
            oracle_fn: 1 問確認用の仮想オラクル。
            curl_threshold: Active Tie-Break を発動する CurlRatio 閾値。

        Returns:
            更新された SortPlan インスタンス。
        """
        if sort_plan.curl_ratio <= curl_threshold and not sort_plan.ambiguous_pairs:
            return sort_plan
        if not items or not edges:
            return sort_plan

        analysis = hodge_rank(len(items), edges)
        target_i, target_j = -1, -1
        if analysis.high_curl_edges:
            target_i, target_j, _ = analysis.high_curl_edges[0]
        elif sort_plan.ambiguous_pairs:
            id_to_idx = {it.item_id: idx for idx, it in enumerate(items)}
            id_a, id_b, _ = sort_plan.ambiguous_pairs[0]
            if id_a in id_to_idx and id_b in id_to_idx:
                target_i, target_j = id_to_idx[id_a], id_to_idx[id_b]

        if target_i < 0 or target_j < 0 or target_i == target_j:
            return sort_plan

        item_i = items[target_i]
        item_j = items[target_j]
        q = (
            f"Should '{item_i.title}' ({item_i.preview_text[:120]}) "
            f"come BEFORE '{item_j.title}' ({item_j.preview_text[:120]})?"
        )
        ans_yes = bool(oracle_fn(q))
        p_override = 0.99 if ans_yes else 0.01
        log_odds_override = math.log(p_override / (1.0 - p_override))

        updated_edges: List[PairwiseEdge] = []
        replaced = False
        for e in edges:
            if (e.i == target_i and e.j == target_j) or (e.i == target_j and e.j == target_i):
                if not replaced:
                    updated_edges.append(
                        PairwiseEdge(
                            i=target_i,
                            j=target_j,
                            prob_i_before_j=p_override,
                            log_odds=log_odds_override,
                            stage_used=2,
                        )
                    )
                    replaced = True
            else:
                updated_edges.append(e)

        if not replaced:
            updated_edges.append(
                PairwiseEdge(
                    i=target_i,
                    j=target_j,
                    prob_i_before_j=p_override,
                    log_odds=log_odds_override,
                    stage_used=2,
                )
            )

        new_analysis = hodge_rank(len(items), updated_edges)
        new_scores = {items[idx].item_id: new_analysis.scores[idx] for idx in range(len(items))}
        new_order = [
            it.item_id
            for it, _ in sorted(
                zip(items, new_analysis.scores),
                key=lambda x: x[1],
                reverse=True,
            )
        ]

        return SortPlan(
            ordered_ids=new_order,
            scores=new_scores,
            curl_ratio=new_analysis.curl_ratio,
            ambiguous_pairs=[
                pair
                for pair in sort_plan.ambiguous_pairs
                if {pair[0], pair[1]} != {item_i.item_id, item_j.item_id}
            ],
            api_calls=sort_plan.api_calls,
            rtt_rounds=sort_plan.rtt_rounds,
            stage2_escalations=sort_plan.stage2_escalations,
            total_latency_ms=sort_plan.total_latency_ms,
            total_input_tokens=sort_plan.total_input_tokens,
            total_output_tokens=sort_plan.total_output_tokens,
            criterion_summary=sort_plan.criterion_summary,
        )

    def _sample_diverse_pairs(
        self,
        items: Sequence[SortItem],
        max_pairs: int = 12,
    ) -> List[Tuple[SortItem, SortItem]]:
        n = len(items)
        if n < 2:
            return []
        rng = random.Random(self._seed)
        sample_size = min(n, 8)
        sampled = rng.sample(list(items), sample_size)
        all_pairs = [
            (sampled[i], sampled[j])
            for i in range(len(sampled))
            for j in range(i + 1, len(sampled))
        ]
        if len(all_pairs) <= max_pairs:
            return all_pairs
        return rng.sample(all_pairs, max_pairs)
