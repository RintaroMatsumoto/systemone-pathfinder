# -*- coding: utf-8 -*-
"""M-05: 睡眠型記憶キュレーションの Layer 1（純粋アルゴリズム・I/O なし）。

入力: 記憶エントリの列と DecisionClient（確率を返す判定モデル）
出力: MemoryManifest（keep / archive / exclude）と統計

パイプライン:
  Stage 0 : 空・SHA-256 完全重複を除外（決定論・0 ms）
  Stage 2 : 価値・機密ゲート（バッチ noul。ローカル優先で外部送信ゼロ）
  Clustering: 話題の同一性でクラスタ化
  Stage 3 : クラスタ内で現在版を特定（DecisionSorter。必要時のみ上位モデル）
  Manifest : keep_latest / archive_stale(superseded_by) / exclude_noise

保存はしない（Layer 2 のアダプタが擔う）。
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from memory_store_contract import ManifestDecision, MemoryEntry, MemoryManifest
from systemone_pathfinder.client import DecisionClient
from systemone_pathfinder.decision_sort import DecisionSorter, SortItem
from systemone_pathfinder.prerag_curator import cluster_items_unsupervised

logger = logging.getLogger(__name__)

DEFAULT_POLICY = (
    "Keep durable facts that a long-running agent should remember later "
    "(policies, decisions, preferences, project state). Reject junk, blank templates, "
    "personal chit-chat, and strictly confidential records that must not be stored in a shared memory."
)

_CRITERION = "Sort from OLDER/INITIAL version to NEWEST/REVISED version of the same fact."


@dataclass
class MemoryCurationResult:
    """キュレーションの結果（マニフェスト＋統計＋理由）。

    Attributes:
        manifest: ストアへ適用する判断。
        stats: 集計値（Stage 2/3 の分離、クラスタ数、削減率など）。
        reasons: entry_id -> 判断理由。
        implicit_contradiction_candidates: 同一話題で別クラスタに残ったペア（要確認）。
    """

    manifest: MemoryManifest
    stats: Dict[str, Any] = field(default_factory=dict)
    reasons: Dict[str, str] = field(default_factory=dict)
    implicit_contradiction_candidates: List[Tuple[str, str]] = field(default_factory=list)
    contradiction_records: List[Dict[str, Any]] = field(default_factory=list)


def _extract_noul(answer: Dict[str, Any]) -> float:
    """noul 応答から確率を取り出す。"""
    for key in ("noul", "probability", "confidence"):
        if key in answer and answer[key] is not None:
            return float(answer[key])
    return 0.5


def _sort_cluster(
    sort_client: DecisionClient,
    items: Sequence[SortItem],
    *,
    max_api_calls: int,
    symmetric_eval: bool,
    max_workers: int,
    seed: int,
):
    """DecisionSorter でクラスタ内を並べる。"""
    sorter = DecisionSorter(
        client=sort_client,
        max_api_calls=max(1, max_api_calls),
        leaf_size=8,
        num_pivots=5,
        adaptive_stage2_ratio=3.0,
        seed=seed,
        symmetric_eval=symmetric_eval,
        max_workers=max_workers,
    )
    return sorter.sort(items, criterion=_CRITERION)


def _plain_cosine(a: str, b: str) -> float:
    """IDF を使わない素の文字 bi-gram コサイン類似度。"""
    from collections import Counter

    def grams(t: str) -> Counter:
        return Counter(t[i : i + 2] for i in range(max(0, len(t) - 1)))

    ca, cb = grams(a), grams(b)
    dot = sum(v * cb.get(k, 0) for k, v in ca.items())
    na = sum(v * v for v in ca.values()) ** 0.5
    nb = sum(v * v for v in cb.values()) ** 0.5
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def _split_revisions(items: Sequence[SortItem], threshold: float) -> List[List[SortItem]]:
    """素のコサイン類似度で改訂グループへ分割する（閾値未満のペアは別グループ）。"""
    n = len(items)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(n):
        for j in range(i + 1, n):
            if _plain_cosine(items[i].full_text or items[i].preview_text, items[j].full_text or items[j].preview_text) >= threshold:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
    groups: Dict[int, List[SortItem]] = {}
    for idx, it in enumerate(items):
        groups.setdefault(find(idx), []).append(it)
    return list(groups.values())


def curate_memory(
    client: DecisionClient,
    entries: Sequence[MemoryEntry],
    *,
    policy: str = DEFAULT_POLICY,
    keep_threshold: float = 0.55,
    cluster_sim_threshold: float = 0.28,
    topic_sim_threshold: float = 0.3,
    revision_min_sim: float = 0.5,
    batch_size: int = 10,
    max_api_calls: int = 300,
    stage3_client: Optional[DecisionClient] = None,
    stage3_escalation_mode: str = "always",
    symmetric_eval: bool = False,
    stage3_max_workers: int = 1,
    escalation_curl_threshold: float = 0.15,
    escalation_score_margin: float = 0.5,
    confirm_contradictions: bool = False,
    contradiction_threshold: float = 0.6,
    max_contradiction_pairs_per_topic: int = 4,
    seed: int = 42,
) -> MemoryCurationResult:
    """記憶を整理し、適用可能なマニフェストを返す（非破壊）。

    Args:
        client: Stage 2 と（上位が無い場合の）Stage 3 に使う判定モデル。
        entries: 対象の記憶エントリ。
        policy: 価値・機密の判断方針（自然言語）。
        keep_threshold: Stage 2 で残す確率の下限。
        cluster_sim_threshold: クラスタリングの類似度しきい値。
        topic_sim_threshold: topic 既知グループ内の粗い類似度しきい値（外側で話題が分かれているので緩め）。
        revision_min_sim: 改訂とみなす最小類似度（これ未満のペアは暗黙矛盾の候補として扱う）。
        batch_size: Stage 2 のバッチサイズ（最大 10）。
        max_api_calls: Stage 2/ローカル Stage 3 の予算。
        stage3_client: 上位モデル（ハイブリッド時）。
        stage3_escalation_mode: always / uncertain_only。
        symmetric_eval: 両方向評価。
        stage3_max_workers: 並列数。
        escalation_curl_threshold: uncertain_only の CurlRatio しきい値。
        escalation_score_margin: uncertain_only のスコア差しきい値。
        confirm_contradictions: 同一 topic の別クラスタ間で「矛盾するか」を判定モデルに直接確認する。
        contradiction_threshold: 矛盾と確認する確率の下限。
        max_contradiction_pairs_per_topic: 1 話題あたりの確認ペア上限（コスト制御）。
        seed: 乱数シード。

    Returns:
        MemoryCurationResult。
    """
    if stage3_escalation_mode not in ("always", "uncertain_only"):
        raise ValueError(f"bad stage3_escalation_mode: {stage3_escalation_mode!r}")

    decisions: List[ManifestDecision] = []
    reasons: Dict[str, str] = {}
    api_stage2 = 0
    api_stage3_local = 0
    api_escalated = 0

    def used_local() -> int:
        return api_stage2 + api_stage3_local

    # Stage 0: 空・完全重複
    seen: Dict[str, str] = {}
    passed: List[MemoryEntry] = []
    excluded = 0
    for e in entries:
        body = (e.text or "").strip()
        if len(body) < 10:
            decisions.append(ManifestDecision(e.id, "exclude", reason="blank or too short"))
            reasons[e.id] = "Stage 0: 空または短すぎる"
            excluded += 1
            continue
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        if digest in seen:
            decisions.append(ManifestDecision(e.id, "exclude", reason=f"exact duplicate of {seen[digest]}"))
            reasons[e.id] = f"Stage 0: 完全重複（元: {seen[digest]}）"
            excluded += 1
            continue
        seen[digest] = e.id
        passed.append(e)

    # Stage 2: 価値・機密ゲート（ローカル）
    kept: List[MemoryEntry] = []
    bs = min(10, max(1, batch_size))
    for start in range(0, len(passed), bs):
        batch = passed[start : start + bs]
        if used_local() >= max_api_calls:
            kept.extend(batch)
            continue
        lines = "\n".join(f"- Doc {i} ({e.id}): {e.text[:260]}" for i, e in enumerate(batch))
        state = f"Task: Memory curation.\nPolicy: {policy}\nDocuments:\n{lines}"
        questions = {
            f"keep_{i}": {
                "type": "noul",
                "instructions": (
                    f"Under the Policy, should Doc {i} ({e.id}) be KEPT in long-term memory "
                    "(not junk, blank template, personal note, or strictly confidential record)?"
                ),
            }
            for i, e in enumerate(batch)
        }
        resp = client.decide(state=state, questions=questions)
        api_stage2 += 1
        for i, e in enumerate(batch):
            p = _extract_noul(resp.answers.get(f"keep_{i}", {}))
            if p >= keep_threshold:
                kept.append(e)
            else:
                decisions.append(ManifestDecision(e.id, "exclude", reason="rejected by value/confidentiality gate"))
                reasons[e.id] = "Stage 2: RAG/記憶の対象外（ノイズ・個人メモ・機密など）"
                excluded += 1

    # クラスタリング（話題の同一性）
    # 記憶は書き込み時に topic を持つことが多い。短文では文字 n-gram だけでは別話題が
    # 融合しやすいため、topic が分かっているものは topic 内でクラスタ化する。
    items = [SortItem(item_id=e.id, title=e.id, preview_text=e.text, full_text=e.text) for e in kept]
    id_to_entry = {e.id: e for e in kept}
    clusters: List[List[SortItem]] = []
    by_topic: Dict[str, List[SortItem]] = {}
    untagged: List[SortItem] = []
    for it in items:
        tp = id_to_entry[it.item_id].topic
        if tp:
            by_topic.setdefault(tp, []).append(it)
        else:
            untagged.append(it)
    for its in by_topic.values():
        for coarse in cluster_items_unsupervised(its, sim_threshold=topic_sim_threshold):
            if len(coarse) == 1:
                clusters.append(coarse)
                continue
            # 粗いグループは「関連はある」だけ。改訂と言えるほど似ているかで分ける。
            for sub in _split_revisions(coarse, revision_min_sim):
                clusters.append(sub)
    if untagged:
        clusters.extend(cluster_items_unsupervised(untagged, sim_threshold=cluster_sim_threshold))

    # Stage 3: 最新版の特定（ハイブリッド境界 M-06）
    escalated_clusters = 0
    for group in clusters:
        group_entries = [id_to_entry[it.item_id] for it in group]
        if len(group_entries) == 1:
            decisions.append(ManifestDecision(group_entries[0].id, "keep", reason="single active entry"))
            reasons[group_entries[0].id] = "唯一の有効な記憶"
            continue
        budget = max(1, max_api_calls - used_local() - api_escalated)
        plan = _sort_cluster(
            client, group, max_api_calls=budget, symmetric_eval=symmetric_eval,
            max_workers=stage3_max_workers, seed=seed,
        )
        api_stage3_local += plan.api_calls
        if stage3_client is not None:
            escalate = stage3_escalation_mode == "always"
            if stage3_escalation_mode == "uncertain_only":
                margin = (
                    abs(plan.scores[plan.ordered_ids[-2]] - plan.scores[plan.ordered_ids[-1]])
                    if len(plan.ordered_ids) >= 2
                    else 1.0
                )
                escalate = (
                    bool(plan.ambiguous_pairs)
                    or plan.curl_ratio > escalation_curl_threshold
                    or margin < escalation_score_margin
                )
            if escalate:
                budget2 = max(1, max_api_calls - used_local() - api_escalated)
                plan = _sort_cluster(
                    stage3_client, group, max_api_calls=budget2, symmetric_eval=symmetric_eval,
                    max_workers=stage3_max_workers, seed=seed,
                )
                api_escalated += plan.api_calls
                escalated_clusters += 1
        ordered = list(plan.ordered_ids)
        latest = ordered[-1]
        for eid in ordered:
            if eid == latest:
                decisions.append(ManifestDecision(eid, "keep", reason="canonical latest version"))
                reasons[eid] = "クラスタ内で最新版と判定"
            else:
                decisions.append(ManifestDecision(eid, "archive", superseded_by=latest, reason="superseded revision"))
                reasons[eid] = f"より新しい版 {latest} があるためアーカイブ"

    # 暗黙矛盾の候補: 同じ topic なのに別クラスタに残ったもの
    implicit: List[Tuple[str, str]] = []
    topic_to_clusters: Dict[str, Dict[int, List[str]]] = {}
    for c_idx, cluster in enumerate(clusters):
        for it in cluster:
            tp = id_to_entry[it.item_id].topic
            if tp:
                topic_to_clusters.setdefault(tp, {}).setdefault(c_idx, []).append(it.item_id)
    for tp, groups in topic_to_clusters.items():
        idxs = sorted(groups)
        for i in range(len(idxs)):
            for j in range(i + 1, len(idxs)):
                implicit.append((groups[idxs[i]][-1], groups[idxs[j]][-1]))

    # 暗黙矛盾の直接確認（任意）: 「同時に真になれないか」を判定モデルに聞く
    contradiction_records: List[Dict[str, Any]] = []
    confirmed = rejected = 0
    if confirm_contradictions:
        dec_by_id = {d.entry_id: d for d in decisions}
        for tp, groups in topic_to_clusters.items():
            idxs = sorted(groups)
            asked = 0
            for i in range(len(idxs)):
                for j in range(i + 1, len(idxs)):
                    if asked >= max_contradiction_pairs_per_topic:
                        break
                    if used_local() + api_escalated >= max_api_calls:
                        break
                    a_id, b_id = groups[idxs[i]][-1], groups[idxs[j]][-1]
                    a_entry, b_entry = id_to_entry.get(a_id), id_to_entry.get(b_id)
                    if a_entry is None or b_entry is None:
                        continue
                    state = f"Memory A: {a_entry.text[:400]}\nMemory B: {b_entry.text[:400]}"
                    questions = {
                        "contradict": {
                            "type": "noul",
                            "instructions": (
                                "Can these two memories not both be true at the same time "
                                "(they contradict each other)?"
                            ),
                        },
                        "newer": {
                            "type": "choice",
                            "instructions": "Which memory is more recent or supersedes the other?",
                            "criteria": {"A": a_entry.text[:200], "B": b_entry.text[:200]},
                        },
                    }
                    resp = client.decide(state=state, questions=questions)
                    api_stage3_local += 1
                    asked += 1
                    p = _extract_noul(resp.answers.get("contradict", {}))
                    is_conflict = p >= contradiction_threshold
                    newer_ans = resp.answers.get("newer", {})
                    newer = str(newer_ans.get("choice", "")) if isinstance(newer_ans, dict) else ""
                    newer_id, older_id = (a_id, b_id) if newer == "A" else (b_id, a_id)
                    if is_conflict:
                        confirmed += 1
                        old_dec = dec_by_id.get(older_id)
                        if old_dec is not None and old_dec.action == "keep":
                            decisions.remove(old_dec)
                            new_dec = ManifestDecision(
                                older_id, "archive", superseded_by=newer_id,
                                reason=f"contradicted by newer fact (p={p:.2f})",
                            )
                            decisions.append(new_dec)
                            reasons[older_id] = f"矛盾を確認: より新しい {newer_id} に置き換え"
                            dec_by_id[older_id] = new_dec
                    else:
                        rejected += 1
                    contradiction_records.append(
                        {"a": a_id, "b": b_id, "p_contradict": round(p, 4), "newer": newer, "confirmed": is_conflict}
                    )

    kept_ids = {d.entry_id for d in decisions if d.action == "keep"}
    reduction = 1.0 - len(kept_ids) / max(1, len(entries))
    stats = {
        "total_input": len(entries),
        "kept": len(kept_ids),
        "archived": sum(1 for d in decisions if d.action == "archive"),
        "excluded": excluded,
        "cluster_count": len(clusters),
        "stage2_api_calls": api_stage2,
        "stage3_local_api_calls": api_stage3_local,
        "stage3_escalated_api_calls": api_escalated,
        "stage3_escalated_clusters": escalated_clusters,
        "hybrid_mode": stage3_client is not None,
        "stage3_escalation_mode": stage3_escalation_mode if stage3_client is not None else "single",
        "reduction_ratio": round(reduction, 4),
        "implicit_contradiction_candidates": len(implicit),
        "contradiction_checks": len(contradiction_records),
        "contradictions_confirmed": confirmed,
        "contradictions_rejected": rejected,
    }
    return MemoryCurationResult(
        manifest=MemoryManifest(revision=0, decisions=decisions),
        stats=stats,
        reasons=reasons,
        implicit_contradiction_candidates=implicit,
        contradiction_records=contradiction_records,
    )
