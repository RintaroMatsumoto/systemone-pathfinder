# -*- coding: utf-8 -*-
"""Paper 7 条件付き睡眠記憶キュレーションの Stage 3 本体（v0.9.0）。

Stage 2 を通過した記憶エントリに対し、以下を実行する:

1. 完全連結（/平均連結/旧単連結 ablation）＋内容アンカーガードによる候補クラスタリング
2. System 1 双方向 5-way ペア関係 probe（supersedes / coexists_conditional /
   temporary_override / unrelated_or_additive）
3. 非対称 Conformal Selective Archiving（``systemone_pathfinder.conformal_core`` 再利用）
4. 監査可能な ``ManifestDecision`` メタデータ（relation, needs_review, hold_reason,
   supersession_score, relation_probability）の生成

外部依存ゼロ（Python 3.10+ 標準ライブラリのみ）。I/O はクライアント呼び出しと
``calibration_path`` の読み込みのみ。
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from systemone_pathfinder.client import ContentPart, DecisionClient
from systemone_pathfinder.conformal_core import (
    ConformalThreshold,
    InsufficientCalibrationError,
    fit_conformal_threshold,
    n_min,
)

from .escalation import (
    DEFAULT_S2_CLEAR_THRESHOLD,
    EscalationRequest,
    ensure_escalation_client,
)
from .store import ManifestDecision, MemoryEntry

CURATION_POLICY_MODES = ("legacy_v080", "conditional_v090", "conditional_v010")
DEFAULT_CURATION_POLICY_MODE = "conditional_v010"
STAGE2_BATCH_POLICIES = ("topic_disjoint", "single_document", "legacy_contiguous")
DEFAULT_STAGE2_BATCH_POLICY = "topic_disjoint"
ESCALATION_MODES = (
    "none",
    "keep_only",
    "full_archive_calibrated",
    "full_archive_alpha_split",
)
DEFAULT_ESCALATION_MODE = "none"
CALIBRATION_SCOPES = ("s1_single", "hybrid_e2e_single", "hybrid_alpha_split")
CALIBRATION_SCOPE_COMPAT = {
    "s1_single": ("none", "keep_only"),
    "hybrid_e2e_single": ("full_archive_calibrated",),
    "hybrid_alpha_split": ("full_archive_alpha_split",),
}
SPEC_VERSION = "paper8-v1"
DEFAULT_ROUTING_RULE_VERSION = "paper8-routing-v2"
KEEP_ONLY_PROMPT_VERSION = "paper8-keep-only-v1"
S2_ESCALATION_PROMPT_VERSION = "paper8-s2-escalation-v1"
DEFAULT_TAU_ROUTE = 0.50
CLUSTER_LINKAGES = ("complete", "average", "legacy_single")
RELATION_LABELS = (
    "supersedes",
    "coexists_conditional",
    "temporary_override",
    "unrelated_or_additive",
)
KEEP_RELATIONS = ("coexists_conditional", "temporary_override", "unrelated_or_additive")
RELATION_PROMPT_VERSION = "paper7-relation-v1"
DEFAULT_MAX_ARCHIVE_RISK = 0.50

DEFAULT_POLICY_V090 = (
    "Keep legitimate operational memories that a long-running agent should remember later: "
    "policies, decisions, preferences, project state, conditional rules, and temporary "
    "business exceptions (e.g., \"next week only\", \"summer schedule\", role- or "
    "environment-specific rules). Keep rules that are time-bounded even when they are not "
    "permanent, as long as they are business-relevant. Reject junk, blank templates, "
    "personal chit-chat/unrelated notes, and strictly confidential records that must not "
    "be stored in shared memory."
)

STAGE2_QUESTION_V090 = (
    "Under the Policy, should Doc {i} ({entry_id}) be KEPT in long-term memory as a "
    "legitimate operational memory? Keep durable facts AND valid conditional rules / "
    "temporary business exceptions. Reject ONLY junk, blank templates, personal "
    "chit-chat, or strictly confidential records."
)

# v0.10.0 Stage 2 責務純化ポリシー（docs/46 Rev.1.1 確定文言）
DEFAULT_POLICY_V010 = (
    "Keep legitimate business records that a long-running agent may need later: policies, "
    "procedures, decisions, preferences, project state, conditional rules, temporary "
    "business exceptions, and older versions of these records. Never reject an older version "
    "merely because a newer one exists; version and supersession checks belong to Stage 3. "
    "Reject ONLY junk, blank templates, personal chit-chat or non-business filler, and "
    "strictly confidential records that must not be stored in shared memory."
)

STAGE2_QUESTION_V010 = (
    "Under the Policy, should Doc {i} ({entry_id}) be KEPT as a legitimate business record "
    "for Stage 3 relationship review? Keep business facts, rules, procedures, decisions, "
    "preferences, project state, conditional rules, and temporary exceptions whether they are "
    "current or older versions. Do NOT reject a record just because it looks outdated or "
    "another version may exist. Reject ONLY junk, blank templates, personal chit-chat or "
    "non-business filler, and strictly confidential records."
)

KEEP_ONLY_PROMPT_TEMPLATE = (
    "You are a careful review assistant for memory curation. For each held item, decide ONLY "
    "whether the item can be marked as clear keep (needs_review=false) without archiving it. "
    "You must NEVER archive, delete, or replace an item. Return JSON only with an 'items' array; "
    "each object must contain id, decision ('clear_keep' or 'still_uncertain'), and confidence (0..1)."
)

S2_ESCALATION_PROMPT_TEMPLATE = (
    "You are a careful memory-relation resolver. For each unresolved item, decide whether it "
    "is a clear keep, an archive candidate superseded by another item in the same cluster, or "
    "uncertain. Return JSON only with an 'items' array; each object must contain id, decision "
    "('keep_clear', 'archive_candidate', or 'uncertain'), relation, supersedes_target (id or null), "
    "p_replaced (0..1), and confidence (0..1). Do not invent ids outside the provided cluster."
)


def s2_prompt_sha256(prompt_version: str) -> str:
    """S2 プロンプト版の SHA-256（校正指紋用・秘密情報なし）。"""
    if prompt_version == KEEP_ONLY_PROMPT_VERSION:
        text = KEEP_ONLY_PROMPT_TEMPLATE
    elif prompt_version == S2_ESCALATION_PROMPT_VERSION:
        text = S2_ESCALATION_PROMPT_TEMPLATE
    else:
        text = prompt_version
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

# --- アンカーガード用の凍結テンプレート／条件語リスト（docs/39 §3.3.2） -----------
_JA_TEMPLATE_TERMS = sorted(
    {
        "上限", "下限", "規定", "規程", "ルール", "ポリシー", "場合", "とき", "際",
        "について", "に関する", "とする", "である", "です", "ます",
        "だけ", "限り", "に限", "限定", "期間", "来週", "今週", "今年", "夏季", "冬季",
        "春期", "秋期", "臨時", "一時", "平日", "週末", "祝日", "管理者", "一般", "役割",
        "権限", "本番", "検証", "開発", "環境", "社内", "社外", "国内", "海外", "対象",
        "法人", "個人", "例外", "特例",
        "円", "ドル", "回", "あたり", "以上", "以下", "未満", "以内", "毎", "時", "日",
        "月", "年", "分", "秒", "文字", "人", "名", "件", "項目", "コース", "時間",
        "の", "は", "が", "を", "に", "で", "と", "も", "へ", "や", "か", "ね", "よ",
        "する", "した", "して", "いる", "ある", "なる", "より", "まで", "から", "など",
        "こと", "もの", "ため",
    },
    key=len,
    reverse=True,
)
_EN_TEMPLATE_TERMS = {
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being", "to", "of",
    "in", "on", "for", "with", "and", "or", "at", "by", "from", "as", "that", "this",
    "these", "those", "it", "its", "if", "then", "than", "when", "where", "which", "who",
    "only", "except", "during", "unless", "limited", "limit", "this", "next", "week",
    "weeks", "day", "days", "month", "months", "year", "years", "hour", "hours",
    "minute", "minutes", "summer", "winter", "spring", "fall", "temporary", "temporarily",
    "cap", "upper", "lower", "policy", "policies", "rule", "rules", "expense", "standard",
    "default", "exception", "weekday", "weekend", "holiday", "admin", "administrator",
    "role", "permission", "production", "prod", "staging", "dev", "development",
    "environment", "internal", "external", "domestic", "international", "target",
    "corporate", "individual", "yen", "usd", "dollar", "dollars", "per", "trip", "time",
    "times", "amount", "price", "cost", "value", "maximum", "minimum", "least", "more",
    "any", "all", "every", "each", "characters", "character", "chars", "people", "person",
    "must", "use", "uses", "used", "have", "has", "had", "will", "can", "may", "should",
}
_JA_RUN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]+")
_LATIN_TOKEN_RE = re.compile(r"[a-z0-9]+")
_VERSION_RE = re.compile(r"第\s*[0-9一二三四五六七八九十]+\s*版|\bv(?:er(?:sion)?)?\.?\s*\d+\b|バージョン\s*\d+")
_DATE_RE = re.compile(
    r"\d{2,4}\s*[-/.年]\s*\d{1,2}(?:\s*[-/.月]\s*\d{1,2})?(?:\s*[tT\s]\s*\d{1,2}:\d{2}(?::\d{2})?)?"
)
_NUMBER_RE = re.compile(r"\d+(?:[.,，．]\d+)?")


def normalize_scope(value: Optional[str]) -> Optional[str]:
    """condition_scope を比較用に正規化する（空文字は None）。"""
    if value is None:
        return None
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value)).strip().lower())
    return text or None


def anchor_terms(text: str) -> Set[str]:
    """凍結テンプレート語・数値・条件語を除いた内容アンカー項集合を返す。"""
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = _VERSION_RE.sub(" ", t)
    t = _DATE_RE.sub(" ", t)
    t = _NUMBER_RE.sub(" ", t)
    for term in _JA_TEMPLATE_TERMS:
        t = t.replace(term, " ")
    tokens = [tok for tok in _LATIN_TOKEN_RE.findall(t) if len(tok) >= 3 and tok not in _EN_TEMPLATE_TERMS]
    # 英語の複数形・軽い語尾を正規化（外部辞書なしの決定論的処理）
    stems: Set[str] = set()
    for tok in tokens:
        if len(tok) > 4 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]
        if len(tok) > 5 and tok.endswith("ing"):
            tok = tok[:-3]
        if tok not in _EN_TEMPLATE_TERMS and len(tok) >= 3:
            stems.add(tok)
    anchors: Set[str] = set(stems)
    for match in _JA_RUN_RE.finditer(t):
        run = match.group(0)
        if len(run) >= 2:
            for i in range(len(run) - 1):
                anchors.add(run[i : i + 2])
    return anchors


def anchor_guard(text_a: str, text_b: str) -> bool:
    """2 テキストが非テンプレートの内容アンカーを 1 個以上共有するか。"""
    a = anchor_terms(text_a)
    b = anchor_terms(text_b)
    return bool(a and b and (a & b))


def plain_cosine(a: str, b: str) -> float:
    """IDF なし文字 bi-gram コサイン類似度（既存 v0.8.0 と同一定義）。"""
    from collections import Counter

    def grams(t: str) -> Counter:
        return Counter(t[i : i + 2] for i in range(max(0, len(t) - 1)))

    ca, cb = grams(a), grams(b)
    dot = sum(v * cb.get(k, 0) for k, v in ca.items())
    na = sum(v * v for v in ca.values()) ** 0.5
    nb = sum(v * v for v in cb.values()) ** 0.5
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def _cluster_bucket(
    items: Sequence[Tuple[int, str]],
    *,
    threshold: float,
    linkage: str,
    max_cluster_size: int,
) -> List[List[int]]:
    """1 バケット内の候補クラスタリング。items は (index, text)。"""
    n = len(items)
    if n <= 1:
        return [[it[0]] for it in items]
    texts = [it[1] for it in items]
    term_sets = [anchor_terms(t) for t in texts]
    guard: Dict[Tuple[int, int], bool] = {}
    sims: Dict[Tuple[int, int], float] = {}
    for i in range(n):
        for j in range(i + 1, n):
            ok = bool(term_sets[i] and term_sets[j] and (term_sets[i] & term_sets[j]))
            guard[(i, j)] = ok
            if ok:
                sims[(i, j)] = plain_cosine(texts[i], texts[j])

    def _get_guard(a: int, b: int) -> bool:
        return guard.get((min(a, b), max(a, b)), False)

    def _get_sim(a: int, b: int) -> float:
        return sims.get((min(a, b), max(a, b)), 0.0)

    if linkage == "legacy_single":
        parent = list(range(n))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for i in range(n):
            for j in range(i + 1, n):
                if _get_guard(i, j) and _get_sim(i, j) >= threshold:
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[rj] = ri
        groups: Dict[int, List[int]] = {}
        for idx in range(n):
            groups.setdefault(find(idx), []).append(idx)
        return [[items[idx][0] for idx in sorted(g)] for g in groups.values()]

    clusters: Dict[int, List[int]] = {i: [i] for i in range(n)}

    def _cross_min(members_a: Sequence[int], members_b: Sequence[int]) -> Optional[float]:
        """全クロスペアが候補辺なら類似度最小値、不成立なら None。"""
        min_sim = 1.0
        for a in members_a:
            for b in members_b:
                if not _get_guard(a, b):
                    return None
                sim = _get_sim(a, b)
                if sim < threshold:
                    return None
                if sim < min_sim:
                    min_sim = sim
        return min_sim

    if linkage == "complete":
        # 仕様: 統合候補のうち「結合後の全クロスペア類似度の最小値」が最大のものを
        # 貪欲に選ぶ。同点は構成メンバー index 昇順（決定論的）。ヒープで O(n^2 log n)。
        active: Set[int] = set(range(n))
        versions: Dict[int, int] = {i: 0 for i in range(n)}
        heap: List[Tuple[float, Tuple[int, ...], int, int, int, int]] = []
        next_id = n
        for i in range(n):
            for j in range(i + 1, n):
                cmin = _cross_min(clusters[i], clusters[j])
                if cmin is not None:
                    heapq.heappush(
                        heap,
                        (-cmin, tuple(sorted(clusters[i] + clusters[j])),
                         versions[i], versions[j], i, j),
                    )
        while heap:
            _neg, _tie, vi, vj, ci, cj = heapq.heappop(heap)
            if ci not in active or cj not in active:
                continue
            if versions[ci] != vi or versions[cj] != vj:
                continue
            merged = sorted(clusters[ci] + clusters[cj])
            if len(merged) > max_cluster_size:
                continue
            # 候補辺を再検証（クラスタ未変更なので通常は不要だが安全側で確認）
            if _cross_min(clusters[ci], clusters[cj]) is None:
                continue
            new_id = next_id
            next_id += 1
            active.discard(ci)
            active.discard(cj)
            clusters.pop(ci, None)
            clusters.pop(cj, None)
            clusters[new_id] = merged
            active.add(new_id)
            versions[new_id] = 0
            for other in sorted(active):
                if other == new_id:
                    continue
                cmin = _cross_min(clusters[new_id], clusters[other])
                if cmin is not None:
                    heapq.heappush(
                        heap,
                        (-cmin, tuple(sorted(clusters[new_id] + clusters[other])),
                         versions[new_id], versions[other], new_id, other),
                    )
    elif linkage == "average":
        owner: Dict[int, int] = {i: i for i in range(n)}
        candidate_pairs = [
            (_get_sim(i, j), i, j)
            for i in range(n)
            for j in range(i + 1, n)
            if _get_guard(i, j)
        ]
        candidate_pairs.sort(key=lambda e: (-e[0], e[1], e[2]))
        for _sim, i, j in candidate_pairs:
            ci, cj = owner[i], owner[j]
            if ci == cj:
                continue
            members_i, members_j = clusters[ci], clusters[cj]
            if len(members_i) + len(members_j) > max_cluster_size:
                continue
            if not all(_get_guard(a, b) for a in members_i for b in members_j):
                continue
            mean_sim = sum(_get_sim(a, b) for a in members_i for b in members_j) / (
                len(members_i) * len(members_j)
            )
            if mean_sim >= threshold:
                if len(members_i) >= len(members_j):
                    clusters[ci] = members_i + members_j
                    for m in members_j:
                        owner[m] = ci
                    clusters.pop(cj, None)
                else:
                    clusters[cj] = members_j + members_i
                    for m in members_i:
                        owner[m] = cj
                    clusters.pop(ci, None)
    else:
        raise ValueError(f"Unsupported cluster_linkage: {linkage!r}")

    out: List[List[int]] = []
    for members in clusters.values():
        out.append([items[idx][0] for idx in sorted(members)])
    out.sort(key=lambda grp: min(grp))
    return out


def cluster_entries(
    entries: Sequence[MemoryEntry],
    body_by_id: Dict[str, str],
    *,
    threshold: float,
    linkage: str,
    max_cluster_size: int,
) -> List[List[int]]:
    """topic バケットごとに候補クラスタを構築し、元エントリ index のグループ列を返す。

    topic が非空のエントリは topic ごと、topic が空のエントリは untagged バケットとして
    クラスタリングする（v0.8.0 の topic 分離を維持）。全リンク方式でアンカーガードを必須とする。
    """
    if linkage not in CLUSTER_LINKAGES:
        raise ValueError(f"Unsupported cluster_linkage: {linkage!r}")
    if not entry_has_valid_anchor_guard(linkage):
        raise ValueError(f"Unsupported cluster_linkage: {linkage!r}")
    buckets: Dict[str, List[int]] = {}
    for idx, e in enumerate(entries):
        key = e.topic if e.topic else ""
        buckets.setdefault(key, []).append(idx)
    all_groups: List[List[int]] = []
    for those in buckets.values():
        items = [(idx, body_by_id.get(entries[idx].id, entries[idx].text)) for idx in those]
        groups = _cluster_bucket(
            items,
            threshold=threshold,
            linkage=linkage,
            max_cluster_size=max_cluster_size,
        )
        all_groups.extend(groups)
    all_groups.sort(key=lambda grp: (min(grp), len(grp)))
    return all_groups


def entry_has_valid_anchor_guard(linkage: str) -> bool:
    """リンク方式がサポート対象かを返す（アンカーガードは全方式で有効）。"""
    return linkage in CLUSTER_LINKAGES


def _parse_choice_probs(answer: Any, keys: Sequence[str]) -> Dict[str, float]:
    """choice 応答からキー別確率辞書を正規化して返す。"""
    uniform = {k: 1.0 / len(keys) for k in keys}
    if not isinstance(answer, dict):
        return uniform
    raw: Dict[str, float] = {}
    probs = answer.get("probabilities")
    if isinstance(probs, dict):
        total = 0.0
        for k in keys:
            try:
                v = float(probs.get(k, 0.0))
            except (TypeError, ValueError):
                v = 0.0
            if not math.isfinite(v) or v < 0.0:
                v = 0.0
            raw[k] = v
            total += v
        if total <= 0.0:
            return uniform
        return {k: raw[k] / total for k in keys}
    choice = answer.get("choice")
    if choice in keys:
        raw_conf = answer.get("confidence", answer.get("probability", 0.5))
        if raw_conf is None:
            raw_conf = 0.5
        try:
            conf = float(raw_conf)
        except (TypeError, ValueError):
            conf = 0.5
        conf = min(1.0, max(0.0, conf)) if math.isfinite(conf) else 0.5
        if len(keys) == 1:
            return {keys[0]: 1.0}
        rest = (1.0 - conf) / (len(keys) - 1)
        return {k: (conf if k == choice else rest) for k in keys}
    return uniform


def _format_probe_memory(entry: MemoryEntry, seq: int, temporal_mode: str) -> str:
    if temporal_mode == "content_only":
        return entry.text[:700]
    headers: List[str] = []
    if entry.valid_from:
        headers.append(f"Recorded: {entry.valid_from}")
    if entry.valid_to:
        headers.append(f"Valid until: {entry.valid_to}")
    if entry.condition_scope:
        headers.append(f"Scope: {entry.condition_scope}")
    headers.append(f"Arrival #{seq}")
    return f"[{' | '.join(headers)}] {entry.text[:700]}"


def _state_with_media_parts(state: str, parts: Sequence[ContentPart]) -> Any:
    unique: List[ContentPart] = []
    seen: Set[str] = set()
    for part in parts:
        if part.kind == "text":
            continue
        key = f"{part.kind}:{part.filename or ''}:{len(part.data or b'')}:{hash(part.data or b'')}"
        if key in seen:
            continue
        seen.add(key)
        unique.append(part)
    if not unique:
        return state
    return [ContentPart.text_part(state), *unique]


def _probe_once(
    client: DecisionClient,
    a_entry: MemoryEntry,
    b_entry: MemoryEntry,
    a_seq: int,
    b_seq: int,
    *,
    temporal_mode: str,
    media_parts_by_id: Dict[str, Tuple[ContentPart, ...]],
) -> Dict[str, float]:
    a_text = _format_probe_memory(a_entry, a_seq, temporal_mode)
    b_text = _format_probe_memory(b_entry, b_seq, temporal_mode)
    state = f"Memory A: {a_text}\n\nMemory B: {b_text}"
    parts = [*media_parts_by_id.get(a_entry.id, ()), *media_parts_by_id.get(b_entry.id, ())]
    state_input: Any = _state_with_media_parts(state, parts) if parts else state
    keys = (
        "A_supersedes_B",
        "B_supersedes_A",
        "coexists_conditional",
        "temporary_override",
        "unrelated_or_additive",
    )
    question = {
        "relation": {
            "type": "choice",
            "instructions": (
                "Classify the relationship between Memory A and Memory B under the definitions. "
                "A_supersedes_B means A completely replaces B in the same scope (B is an obsolete "
                "older version). B_supersedes_A is the reverse. coexists_conditional means both "
                "remain valid under different conditions (role, environment, target, weekday). "
                "temporary_override means one is a time-bounded exception to a still-valid default "
                "rule (the default resumes after expiry). unrelated_or_additive means both remain "
                "valid as different attributes or additive facts."
            ),
            "criteria": {
                "A_supersedes_B": "A is the newer replacement and B is obsolete in the same scope.",
                "B_supersedes_A": "B is the newer replacement and A is obsolete in the same scope.",
                "coexists_conditional": "Both are valid under different non-time conditions or scopes.",
                "temporary_override": "One is a time-bounded exception; the default remains valid after expiry.",
                "unrelated_or_additive": "Both are valid, different attributes or additive information.",
            },
        }
    }
    resp = client.decide(state=state_input, questions=question)
    ans = resp.answers.get("relation", {}) if isinstance(resp.answers, dict) else {}
    return _parse_choice_probs(ans, keys)


def probe_pair(
    client: DecisionClient,
    x_entry: MemoryEntry,
    y_entry: MemoryEntry,
    x_seq: int,
    y_seq: int,
    *,
    symmetric: bool,
    temporal_mode: str,
    media_parts_by_id: Dict[str, Tuple[ContentPart, ...]],
) -> Dict[str, float]:
    """ペア {x, y} の正規化 5 クラス確率を返す。

    返却キー: ``x_supersedes_y``, ``y_supersedes_x``, ``coexists_conditional``,
    ``temporary_override``, ``unrelated_or_additive``。
    """
    p1 = _probe_once(
        client, x_entry, y_entry, x_seq, y_seq,
        temporal_mode=temporal_mode, media_parts_by_id=media_parts_by_id,
    )
    if not symmetric:
        return {
            "x_supersedes_y": p1["A_supersedes_B"],
            "y_supersedes_x": p1["B_supersedes_A"],
            "coexists_conditional": p1["coexists_conditional"],
            "temporary_override": p1["temporary_override"],
            "unrelated_or_additive": p1["unrelated_or_additive"],
        }
    p2 = _probe_once(
        client, y_entry, x_entry, y_seq, x_seq,
        temporal_mode=temporal_mode, media_parts_by_id=media_parts_by_id,
    )
    # call1 (A=x,B=y), call2 (A=y,B=x):
    # x_supersedes_y = (P1(A_supersedes_B) + P2(B_supersedes_A)) / 2
    # y_supersedes_x = (P1(B_supersedes_A) + P2(A_supersedes_B)) / 2
    out = {
        "x_supersedes_y": (p1["A_supersedes_B"] + p2["B_supersedes_A"]) / 2.0,
        "y_supersedes_x": (p1["B_supersedes_A"] + p2["A_supersedes_B"]) / 2.0,
        "coexists_conditional": (p1["coexists_conditional"] + p2["coexists_conditional"]) / 2.0,
        "temporary_override": (p1["temporary_override"] + p2["temporary_override"]) / 2.0,
        "unrelated_or_additive": (p1["unrelated_or_additive"] + p2["unrelated_or_additive"]) / 2.0,
    }
    total = sum(out.values())
    if total > 0:
        out = {k: v / total for k, v in out.items()}
    return out


def client_model_name(client: Any) -> str:
    """DecisionClient から監査用のモデル識別子を推定する（秘密情報は含めない）。"""
    for attr in ("model", "model_name", "_model", "_model_name"):
        value = getattr(client, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return type(client).__name__


def expected_calibration_scope(escalation_mode: str) -> str:
    """escalation_mode に対応する校正スコープを返す。"""
    if escalation_mode in ("none", "keep_only"):
        return "s1_single"
    if escalation_mode == "full_archive_calibrated":
        return "hybrid_e2e_single"
    if escalation_mode == "full_archive_alpha_split":
        return "hybrid_alpha_split"
    raise ValueError(f"unsupported escalation_mode: {escalation_mode!r}")


def compute_scoring_spec_hash(
    *,
    curation_policy_mode: str = "conditional_v090",
    policy: str = DEFAULT_POLICY_V090,
    decider_model: str = "",
    cluster_linkage: str = "complete",
    cluster_sim_threshold: float = 0.50,
    max_cluster_size: int = 12,
    tau_keep_clear: float = 0.65,
    relation_probe_symmetric: bool = True,
    relation_probe_temporal_mode: str = "with_metadata",
    stage2_batch_policy: Optional[str] = None,
    calibration_scope: str = "s1_single",
    s2_model: str = "",
    s2_prompt_version: str = "",
    s2_temperature: float = 0.0,
    s2_max_output_tokens: int = 256,
    s2_schema_version: str = "1",
    routing_rule_version: Optional[str] = None,
    tau_route: float = DEFAULT_TAU_ROUTE,
    routing_floor: Optional[float] = None,
) -> str:
    """校正ファイルの ``scoring_spec_hash`` を算出する（秘密情報なし）。

    v0.9 系（legacy_v080 / conditional_v090）は既存の ``paper7-v1`` 仕様を
    1 バイトも変えず返す。v0.10 の ``conditional_v010`` は ``paper8-v1`` 仕様
    として Stage 2 文言・バッチ方針・S2/ルーティング定義をモード別に含める。
    """
    if curation_policy_mode != "conditional_v010":
        spec: Dict[str, Any] = {
            "version": "paper7-v1",
            "curation_policy_mode": curation_policy_mode,
            "policy": policy,
            "decider_model": decider_model,
            "stage2_question": STAGE2_QUESTION_V090,
            "relation_prompt_version": RELATION_PROMPT_VERSION,
            "cluster_linkage": cluster_linkage,
            "cluster_sim_threshold": float(cluster_sim_threshold),
            "max_cluster_size": int(max_cluster_size),
            "tau_keep_clear": float(tau_keep_clear),
            "relation_probe_symmetric": bool(relation_probe_symmetric),
            "relation_probe_temporal_mode": relation_probe_temporal_mode,
            "anchor_guard": True,
            "score": "r_i = 1 - max_{j!=i} P(j supersedes i)",
        }
        raw = json.dumps(spec, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    batch_policy = stage2_batch_policy or DEFAULT_STAGE2_BATCH_POLICY
    spec = {
        "version": SPEC_VERSION,
        "calibration_scope": calibration_scope,
        "curation_policy_mode": curation_policy_mode,
        "policy": policy,
        "decider_model": decider_model,
        "stage2_question": STAGE2_QUESTION_V010,
        "stage2_policy_mode": curation_policy_mode,
        "stage2_batch_policy": batch_policy,
        "relation_prompt_version": RELATION_PROMPT_VERSION,
        "cluster_linkage": cluster_linkage,
        "cluster_sim_threshold": float(cluster_sim_threshold),
        "max_cluster_size": int(max_cluster_size),
        "tau_keep_clear": float(tau_keep_clear),
        "relation_probe_symmetric": bool(relation_probe_symmetric),
        "relation_probe_temporal_mode": relation_probe_temporal_mode,
        "anchor_guard": True,
        "score_1": "r_1 = 1 - max_{j!=i} P(j supersedes i)",
    }
    if calibration_scope in ("hybrid_e2e_single", "hybrid_alpha_split"):
        prompt_ver = s2_prompt_version or S2_ESCALATION_PROMPT_VERSION
        spec.update(
            {
                "routing_rule_version": routing_rule_version or DEFAULT_ROUTING_RULE_VERSION,
                "tau_route": float(tau_route),
                "clear_keep_rule": "S1_SCORE(r_1<=tau_route) before clear_keep(keep-relation>=tau_keep_clear or supersedes-winner>=tau_keep_clear)",
                "eligible_rule": "S1_SCORE or valid S2 archive_candidate",
                "s2_model": s2_model,
                "s2_prompt_version": prompt_ver,
                "s2_prompt_sha256": s2_prompt_sha256(prompt_ver),
                "s2_temperature": float(s2_temperature),
                "s2_max_output_tokens": int(s2_max_output_tokens),
                "s2_schema_version": s2_schema_version,
                "score_2": "r_2 = 1 - p_replaced",
                "composite_score": "r_hyb = r_1 if S1_SCORE else (1-p_replaced if S2 archive_candidate else 1.0)",
            }
        )
        if calibration_scope == "hybrid_alpha_split":
            spec["routing_floor"] = float(routing_floor if routing_floor is not None else DEFAULT_MAX_ARCHIVE_RISK)
    raw = json.dumps(spec, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _finite_score(rec: Any, key: str, idx: int) -> float:
    if not isinstance(rec, dict):
        raise ValueError(f"calibration record #{idx} must be an object")
    try:
        value = float(rec[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"calibration record #{idx} has invalid {key}") from exc
    if not math.isfinite(value) or not (0.0 <= value <= 1.0):
        raise ValueError(f"calibration record #{idx} {key} out of [0,1]")
    return value


def load_conformal_state(
    calibration_path: Optional[str],
    *,
    alpha: float,
    expected_scoring_hash: str,
    escalation_mode: str = "none",
    calibration_scope: Optional[str] = None,
    alpha_s1: Optional[float] = None,
    alpha_s2: Optional[float] = None,
    routing_floor: Optional[float] = None,
    allow_schema1: bool = True,
) -> Dict[str, Any]:
    """校正ファイルを読み、Conformal 閾値を返す（失敗は設定エラーか L0 状態）。

    v0.10 では schema_version="2" の ``calibration_scope`` 互換表で照合する
    （raw ``escalation_mode`` フィールドでは照合しない）。
    """
    if not (0.0 < float(alpha) < 1.0) or not math.isfinite(float(alpha)):
        raise ValueError(f"conformal_alpha must be in (0, 1), got {alpha!r}")
    if escalation_mode not in ESCALATION_MODES:
        raise ValueError(f"unsupported escalation_mode: {escalation_mode!r}")
    expected_scope = calibration_scope or expected_calibration_scope(escalation_mode)
    required_n = n_min(float(alpha))
    base: Dict[str, Any] = {
        "alpha": float(alpha),
        "calibrated": False,
        "n_cal": 0,
        "n_min": required_n,
        "admissible": False,
        "threshold_lambda": None,
        "reason": "no_calibration",
        "scoring_spec_hash": expected_scoring_hash,
        "calibration_scope": expected_scope,
        "escalation_mode": escalation_mode,
        "schema_version": None,
    }
    if not calibration_path:
        return {**base, "threshold": None}
    path = Path(str(calibration_path))
    if not path.is_file():
        raise ValueError(f"calibration_path not found: {calibration_path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid calibration JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") not in ("1", "2"):
        raise ValueError("calibration schema_version must be '1' or '2'")
    schema_version = str(data.get("schema_version"))
    base["schema_version"] = schema_version
    raw_alpha = data.get("alpha")
    if raw_alpha is None:
        raise ValueError("calibration alpha must be a number")
    try:
        file_alpha = float(raw_alpha)
    except (TypeError, ValueError) as exc:
        raise ValueError("calibration alpha must be a number") from exc
    if not math.isfinite(file_alpha) or abs(file_alpha - float(alpha)) > 1e-12:
        raise ValueError(f"calibration alpha mismatch: file={file_alpha}, requested={alpha}")
    records = data.get("records")
    if not isinstance(records, list):
        raise ValueError("calibration records must be a list")

    file_scope: str
    if schema_version == "1":
        if not allow_schema1:
            return {**base, "threshold": None, "reason": "calibration_scope_mismatch"}
        file_scope = "s1_single"
        if escalation_mode not in CALIBRATION_SCOPE_COMPAT[file_scope]:
            return {**base, "threshold": None, "reason": "calibration_scope_mismatch"}
        base["calibration_scope"] = file_scope
    else:
        raw_scope = data.get("calibration_scope")
        if not isinstance(raw_scope, str) or raw_scope not in CALIBRATION_SCOPES:
            raise ValueError("calibration_scope must be one of " + ", ".join(CALIBRATION_SCOPES))
        file_scope = raw_scope
        base["calibration_scope"] = file_scope
        if file_scope != expected_scope or escalation_mode not in CALIBRATION_SCOPE_COMPAT[file_scope]:
            base["n_cal"] = len(records)
            return {**base, "threshold": None, "reason": "calibration_scope_mismatch"}

    scores: List[float] = []
    unsafe: List[bool] = []
    for idx, rec in enumerate(records):
        scores.append(_finite_score(rec, "risk_score", idx))
        if not isinstance(rec.get("still_valid"), bool):
            raise ValueError(f"calibration record #{idx} still_valid must be bool")
        unsafe.append(bool(rec["still_valid"]))
    base["n_cal"] = len(records)
    file_hash = data.get("scoring_spec_hash")
    if not isinstance(file_hash, str) or file_hash != expected_scoring_hash:
        if base["calibration_scope"] == "hybrid_alpha_split":
            raw_floor = data.get("routing_floor")
            file_floor: Optional[float]
            if raw_floor is None:
                file_floor = None
            else:
                try:
                    file_floor = float(raw_floor)
                except (TypeError, ValueError):
                    file_floor = None
            if (
                file_floor is not None
                and routing_floor is not None
                and abs(file_floor - float(routing_floor)) > 1e-12
            ):
                return {
                    **base,
                    "threshold": None,
                    "reason": "calibration_invalid",
                    "routing_floor": file_floor,
                }
        return {**base, "threshold": None, "reason": "scoring_spec_hash_mismatch"}

    if base["calibration_scope"] == "hybrid_alpha_split":
        file_s1 = data.get("alpha_s1", alpha_s1)
        file_s2 = data.get("alpha_s2", alpha_s2)
        a1 = float(alpha / 2.0) if file_s1 is None else float(file_s1)
        a2 = float(alpha - alpha / 2.0) if file_s2 is None else float(file_s2)
        if not (0.0 < a1 < 1.0 and 0.0 < a2 < 1.0 and a1 + a2 <= float(alpha) + 1e-12):
            raise ValueError("alpha_s1/alpha_s2 must be in (0,1) and satisfy alpha_s1 + alpha_s2 <= alpha")
        file_floor = data.get("routing_floor")
        if file_floor is None:
            raise ValueError("hybrid_alpha_split calibration requires routing_floor")
        floor = float(file_floor)
        if routing_floor is not None and abs(floor - float(routing_floor)) > 1e-12:
            return {**base, "threshold": None, "reason": "calibration_invalid", "routing_floor": floor}
        base.update(
            {
                "alpha_s1": a1,
                "alpha_s2": a2,
                "routing_floor": floor,
                "split_seed": data.get("split_seed"),
                "branch2_disabled": False,
                "threshold_lambda_s1": None,
                "threshold_lambda_s2": None,
            }
        )
        cal1 = [r for r in records if isinstance(r, dict) and r.get("split") == "cal_1"]
        cal2 = [r for r in records if isinstance(r, dict) and r.get("split") == "cal_2"]
        if len(cal1) + len(cal2) != len(records):
            raise ValueError("hybrid_alpha_split records require split in {'cal_1','cal_2'}")
        # 分岐 1: S1 校正
        s1_scores: List[float] = []
        s1_unsafe: List[bool] = []
        for idx, rec in enumerate(cal1):
            if "s1_risk_score" not in rec or not isinstance(rec.get("still_valid"), bool):
                raise ValueError("hybrid_alpha_split cal_1 records require s1_risk_score and still_valid")
            s1_scores.append(_finite_score(rec, "s1_risk_score", idx))
            s1_unsafe.append(bool(rec["still_valid"]))
        base["n_cal_s1"] = len(cal1)
        base["n_min_s1"] = n_min(a1)
        try:
            thr1 = fit_conformal_threshold(s1_scores, s1_unsafe, a1)
        except InsufficientCalibrationError:
            return {**base, "threshold": None, "reason": "insufficient_calibration"}
        if not thr1.admissible:
            return {**base, "threshold": None, "reason": "inadmissible_threshold"}
        lam1 = float(thr1.lam)
        lam1_eff = min(lam1, floor)
        base["threshold_lambda_s1"] = lam1 if math.isfinite(lam1) else None
        base["effective_threshold_lambda_s1"] = lam1_eff
        # 分岐 2: Cal_2 の保留集合 H で S2 校正
        h_records: List[Dict[str, Any]] = []
        for rec in cal2:
            if not isinstance(rec, dict):
                raise ValueError("hybrid_alpha_split record must be an object")
            if "s1_risk_score" not in rec or "s2_risk_score" not in rec:
                raise ValueError("hybrid_alpha_split cal_2 records require s1_risk_score and s2_risk_score")
            r1 = _finite_score(rec, "s1_risk_score", 0)
            if bool(rec.get("s1_guard", False)) or bool(rec.get("s1_clear_keep", False)):
                continue
            if r1 <= lam1_eff:
                continue
            h_records.append(rec)
        base["n_cal_s2_held"] = len(h_records)
        base["n_min_s2"] = n_min(a2)
        if len(h_records) < n_min(a2):
            base["branch2_disabled"] = True
            base["reason"] = "insufficient_branch2_calibration"
            return {**base, "threshold": None, "threshold_s1": thr1}
        s2_scores: List[float] = []
        s2_unsafe: List[bool] = []
        for idx, rec in enumerate(h_records):
            if not isinstance(rec.get("still_valid"), bool):
                raise ValueError("hybrid_alpha_split held records require still_valid")
            r2 = _finite_score(rec, "s2_risk_score", idx)
            s2_scores.append(r2 if bool(rec.get("s2_archive_candidate", False)) else 1.0)
            s2_unsafe.append(bool(rec["still_valid"]))
        try:
            thr2 = fit_conformal_threshold(s2_scores, s2_unsafe, a2)
        except InsufficientCalibrationError:
            base["branch2_disabled"] = True
            base["reason"] = "insufficient_branch2_calibration"
            return {**base, "threshold": None, "threshold_s1": thr1}
        if not thr2.admissible:
            base["branch2_disabled"] = True
            base["reason"] = "inadmissible_threshold"
            return {**base, "threshold": None, "threshold_s1": thr1}
        lam2 = float(thr2.lam)
        lam2_eff = min(lam2, floor)
        base.update(
            {
                "calibrated": True,
                "admissible": True,
                "reason": "ok",
                "threshold_lambda_s2": lam2 if math.isfinite(lam2) else None,
                "effective_threshold_lambda_s2": lam2_eff,
                "threshold_s1": thr1,
                "threshold_s2": thr2,
            }
        )
        return {**base, "threshold": None}

    try:
        threshold: ConformalThreshold = fit_conformal_threshold(scores, unsafe, float(alpha))
    except InsufficientCalibrationError:
        return {**base, "threshold": None, "reason": "insufficient_calibration"}
    except ValueError:
        raise
    if not threshold.admissible:
        return {
            **base,
            "threshold": None,
            "reason": "inadmissible_threshold",
            "admissible": False,
            "threshold_lambda": threshold.lam if math.isfinite(threshold.lam) else None,
        }
    return {
        **base,
        "calibrated": True,
        "admissible": True,
        "reason": "ok",
        "threshold_lambda": threshold.lam if math.isfinite(threshold.lam) else None,
        "threshold": threshold,
    }


def _detect_archive_cycle(candidates: Dict[str, str]) -> Set[str]:
    """archive 候補辺 entry -> superseded_by の循環ノード集合を返す。"""
    state: Dict[str, int] = {}
    cycle_nodes: Set[str] = set()

    def dfs(node: str, stack: List[str]) -> None:
        state[node] = 1
        nxt = candidates.get(node)
        if nxt is not None:
            if nxt in candidates and state.get(nxt, 0) == 0:
                stack.append(nxt)
                dfs(nxt, stack)
                stack.pop()
            elif nxt in candidates and state.get(nxt, 0) == 1:
                if nxt in stack:
                    idx = stack.index(nxt)
                    cycle_nodes.update(stack[idx:])
        state[node] = 2

    for node in sorted(candidates):
        if state.get(node, 0) == 0:
            dfs(node, [node])
    return cycle_nodes


def _s1_clear_keep(rec: Dict[str, Any], tau_keep_clear: float) -> bool:
    rel = rec.get("top_relation")
    rel_prob = float(rec.get("relation_probability") or 0.0)
    if rel in KEEP_RELATIONS and rel_prob >= float(tau_keep_clear):
        return True
    if (
        rel == "supersedes"
        and float(rec.get("max_supersedes_other_prob") or 0.0) >= float(tau_keep_clear)
        and float(rec.get("max_supersedes_other_prob") or 0.0) > float(rec.get("max_supersession_prob") or 0.0)
    ):
        return True
    return False


def _build_escalation_state(
    cluster_id: str,
    members: Sequence[MemoryEntry],
    item_scores: Dict[str, Dict[str, Any]],
    mode: str,
) -> str:
    lines = [
        f"Task: Memory relation review (cluster {cluster_id}, mode={mode}).",
        "Treat every item independently as instructed; do not change any item unless supported by the text.",
    ]
    for e in members:
        rec = item_scores.get(e.id, {})
        lines.append(
            f"- id={e.id}; sensitivity={e.sensitivity}; topic={e.topic}; "
            f"s1_risk={rec.get('risk_score')}; top_relation={rec.get('top_relation')}; "
            f"relation_probability={rec.get('relation_probability')}"
        )
        lines.append(f"  text: {e.text[:700]}")
    return "\n".join(lines)


def _privacy_block_reason(
    members: Sequence[MemoryEntry],
    escalator: Any,
    strict_privacy: bool,
) -> Optional[str]:
    if escalator is None:
        return None
    local_only = bool(getattr(escalator, "local_only", False))
    if strict_privacy and not local_only:
        return "strict_privacy_escalation_blocked"
    if not local_only and any(e.sensitivity == "confidential" for e in members):
        return "confidential_escalation_blocked"
    return None


def _validate_s2_payload(
    payload: Any,
    expected_ids: Sequence[str],
    *,
    mode: str,
    allowed_target_ids: Optional[Sequence[str]] = None,
) -> Dict[str, Dict[str, Any]]:
    """S2 出力を検証する。

    ``allowed_target_ids`` は ``archive_candidate`` の ``supersedes_target`` として
    参照可能な同一クラスタ内の項目 ID 集合（省略時は ``expected_ids``）。
    """
    if not isinstance(payload, dict):
        raise ValueError("S2 payload must be an object")
    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        raise ValueError("S2 payload must contain an 'items' list")
    expected = set(str(x) for x in expected_ids)
    allowed_targets = set(
        str(x) for x in (expected_ids if allowed_target_ids is None else allowed_target_ids)
    )
    out: Dict[str, Dict[str, Any]] = {}
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise ValueError("S2 item must be an object")
        eid = str(raw.get("id") or "")
        if eid not in expected or eid in out:
            raise ValueError(f"S2 item id invalid or duplicated: {eid!r}")
        decision = str(raw.get("decision") or "")
        if mode == "keep_only":
            if decision not in ("clear_keep", "still_uncertain"):
                raise ValueError(f"S2 keep_only decision invalid: {decision!r}")
        else:
            if decision not in ("keep_clear", "archive_candidate", "uncertain"):
                raise ValueError(f"S2 full decision invalid: {decision!r}")
        try:
            conf = float(raw.get("confidence", 0.0))
        except (TypeError, ValueError) as exc:
            raise ValueError("S2 confidence invalid") from exc
        if not math.isfinite(conf) or not (0.0 <= conf <= 1.0):
            raise ValueError("S2 confidence out of [0,1]")
        item = dict(raw)
        item["confidence"] = conf
        if mode != "keep_only" and decision == "archive_candidate":
            target = str(raw.get("supersedes_target") or "")
            if not target or target == eid or target not in allowed_targets:
                raise ValueError("S2 archive_candidate target invalid")
            raw_p = raw.get("p_replaced")
            if raw_p is None:
                raise ValueError("S2 p_replaced invalid")
            try:
                p_rep = float(raw_p)
            except (TypeError, ValueError) as exc:
                raise ValueError("S2 p_replaced invalid") from exc
            if not math.isfinite(p_rep) or not (0.0 <= p_rep <= 1.0):
                raise ValueError("S2 p_replaced out of [0,1]")
            item["supersedes_target"] = target
            item["p_replaced"] = p_rep
        out[eid] = item
    if set(out.keys()) != expected:
        raise ValueError("S2 payload did not return every requested item")
    return out


def _prune_s2_calls_for_mode(
    conformal: Dict[str, Any],
    escalation_mode: str,
) -> Tuple[Optional[float], Optional[float], Optional[float], bool]:
    """Return (e2e_eff, split_lam1_eff, split_lam2_eff, split_branch2_disabled)."""
    if escalation_mode == "full_archive_calibrated":
        lam = conformal.get("effective_threshold_lambda")
        return (float(lam) if lam is not None else None), None, None, False
    if escalation_mode == "full_archive_alpha_split":
        l1 = conformal.get("effective_threshold_lambda_s1")
        l2 = conformal.get("effective_threshold_lambda_s2")
        disabled = bool(conformal.get("branch2_disabled", False))
        return (
            None,
            float(l1) if l1 is not None else None,
            float(l2) if l2 is not None else None,
            disabled,
        )
    return None, None, None, False


def _build_full_cluster_decisions(
    *,
    cluster_id: str,
    members: Sequence[MemoryEntry],
    item_scores: Dict[str, Dict[str, Any]],
    escalation_mode: str,
    escalator: Any,
    strict_privacy: bool,
    tau_keep_clear: float,
    conformal: Dict[str, Any],
    calibrated: bool,
    used_api_before: int,
    api_relation: int,
    api_escalation_in: int,
    max_api_calls: int,
) -> Tuple[List[ManifestDecision], Dict[str, str], Dict[str, Any]]:
    """Full-Archive モード（E2E / alpha split）のクラスタ判断を構築する。"""
    scope = expected_calibration_scope(escalation_mode)
    if scope == "hybrid_e2e_single":
        lam_eff = conformal.get("effective_threshold_lambda")
        lam_eff = float(lam_eff) if lam_eff is not None else None
        lam1_eff = None
        lam2_eff = None
        branch2_disabled = False
    else:
        l1 = conformal.get("effective_threshold_lambda_s1")
        l2 = conformal.get("effective_threshold_lambda_s2")
        lam1_eff = float(l1) if l1 is not None else None
        lam2_eff = float(l2) if l2 is not None else None
        branch2_disabled = bool(conformal.get("branch2_disabled", False))
        lam_eff = None

    # alpha split で S2 分岐のみ Fail-Closed 無効化された場合も、S1 分岐校正が
    # admissible なら S1 分岐（lambda_1^eff）は有効に保つ（docs/46 §2.5.1）。
    s1_branch_available = bool(
        scope == "hybrid_alpha_split"
        and lam1_eff is not None
        and (calibrated or branch2_disabled)
    )

    api_escalation = 0
    escalation_errors = 0
    blocked_count = 0
    budget_exhausted = False
    reasons: Dict[str, str] = {}
    info: Dict[str, Dict[str, Any]] = {}
    escalate_ids: List[str] = []

    for e in members:
        rec = item_scores[e.id]
        score = float(rec["risk_score"])
        ck = _s1_clear_keep(rec, tau_keep_clear)
        best = rec.get("best_superseder")
        if scope == "hybrid_e2e_single":
            # S1_SCORE（r_1 <= tau_route）を clear_keep より先に評価する（paper8-routing-v2）。
            # 3 要素以上のクラスタで別項目との unrelated_or_additive >= tau_keep_clear が
            # 真の置換証拠（低リスク r_1）を押し潰して取りこぼす事象を防ぐ。
            if score <= DEFAULT_TAU_ROUTE and best is not None:
                kind = "s1_score"
            elif ck:
                kind = "clear_keep"
            else:
                kind = "escalate"
        else:
            if s1_branch_available and lam1_eff is not None and score <= lam1_eff and best is not None:
                kind = "s1_archive"
            elif ck:
                kind = "clear_keep"
            else:
                kind = "held"
        info[e.id] = {"kind": kind, "score": score, "ck": ck, "rec": rec}
        if kind in ("escalate", "held") and not (
            scope == "hybrid_alpha_split" and branch2_disabled
        ):
            escalate_ids.append(e.id)

    s2_by_id: Dict[str, Dict[str, Any]] = {}
    block_reason: Optional[str] = None
    s2_error = False
    if escalate_ids:
        block_reason = _privacy_block_reason(members, escalator, strict_privacy)
        if block_reason is not None:
            blocked_count += len(escalate_ids)
        elif escalator is None:
            block_reason = "calibration_invalid"
        elif used_api_before + api_relation + api_escalation_in + 1 > max_api_calls:
            budget_exhausted = True
        else:
            req_items = tuple(
                {
                    "id": e.id,
                    "entry_id": e.id,
                    "text": e.text[:700],
                    "sensitivity": e.sensitivity,
                    "topic": e.topic,
                    "s1_risk_score": info[e.id]["score"],
                    "s1_top_relation": info[e.id]["rec"].get("top_relation"),
                    "s1_relation_probability": info[e.id]["rec"].get("relation_probability"),
                    "s1_best_superseder": info[e.id]["rec"].get("best_superseder"),
                }
                for e in members
                if e.id in escalate_ids
            )
            request = EscalationRequest(
                mode="full_archive",
                prompt_version=S2_ESCALATION_PROMPT_VERSION,
                state=_build_escalation_state(cluster_id, members, item_scores, "full_archive"),
                items=req_items,
                schema_version="1",
            )
            try:
                resp = escalator.escalate(request)
                api_escalation += 1
                s2_by_id = _validate_s2_payload(
                    resp.payload,
                    escalate_ids,
                    mode="full_archive",
                    allowed_target_ids=[m.id for m in members],
                )
            except Exception:  # noqa: BLE001
                escalation_errors += 1
                s2_error = True
                s2_by_id = {}

    decisions: List[ManifestDecision] = []
    archive_candidates: Dict[str, str] = {}

    for e in members:
        rec = item_scores[e.id]
        rel = rec.get("top_relation")
        rel_prob = float(rec.get("relation_probability") or 0.0)
        score = info[e.id]["score"]
        kind = info[e.id]["kind"]
        ck = bool(info[e.id]["ck"])
        best = rec.get("best_superseder")
        if kind == "clear_keep":
            decisions.append(
                ManifestDecision(
                    e.id,
                    "keep",
                    reason=f"classified relation={rel} (clear keep from S1)",
                    relation=rel,
                    needs_review=False,
                    supersession_score=1.0,
                    relation_probability=rel_prob,
                    escalation_branch="none",
                    escalation_decision="not_escalated",
                    s1_risk_score=score,
                    s2_risk_score=None,
                    escalation_cleared=False,
                    s1_clear_keep=True,
                    s2_archive_candidate=False,
                    calibration_group=cluster_id,
                )
            )
            reasons[e.id] = "S1 が確信的に keep と判断（追加確認不要）"
            continue
        if kind == "s1_score":
            allow_archive = bool(calibrated and lam_eff is not None and best is not None and score <= lam_eff)
            if allow_archive and best is not None:
                archive_candidates[e.id] = str(best)
                decisions.append(
                    ManifestDecision(
                        e.id,
                        "archive",
                        superseded_by=str(best),
                        reason=(
                            f"superseded by {best} (S1_SCORE risk={score:.4f} <= eff_lambda={lam_eff:.4f})"
                        ),
                        relation="supersedes",
                        needs_review=False,
                        supersession_score=score,
                        relation_probability=rel_prob,
                        escalation_branch="s1",
                        escalation_decision="not_escalated",
                        s1_risk_score=score,
                        s2_risk_score=None,
                        s1_clear_keep=False,
                        s2_archive_candidate=False,
                        calibration_group=cluster_id,
                    )
                )
                reasons[e.id] = f"より新しい版 {best} があるためアーカイブ（S1 分岐）"
            else:
                hold_reason = "relation_uncertain" if calibrated else (
                    "uncalibrated"
                    if conformal.get("reason") in ("no_calibration", "insufficient_calibration", "insufficient_branch2_calibration")
                    else "calibration_invalid"
                )
                decisions.append(
                    ManifestDecision(
                        e.id,
                        "keep",
                        reason="S1 score above effective threshold; held for review" if calibrated else "calibration required; held for review",
                        relation=rel,
                        needs_review=True,
                        hold_reason=hold_reason,
                        supersession_score=score,
                        relation_probability=rel_prob,
                        escalation_branch="s1",
                        escalation_decision="not_escalated",
                        s1_risk_score=score,
                        s2_risk_score=None,
                        s1_clear_keep=False,
                        s2_archive_candidate=False,
                        calibration_group=cluster_id,
                    )
                )
                reasons[e.id] = "S1 分岐の実効閾値未満だが自動アーカイブせず保留"
            continue
        if kind == "s1_archive":
            target = str(best)
            archive_candidates[e.id] = target
            decisions.append(
                ManifestDecision(
                    e.id,
                    "archive",
                    superseded_by=target,
                    reason=f"superseded by {target} (split S1 branch, risk={score:.4f} <= s1_eff={lam1_eff:.4f})",
                    relation="supersedes",
                    needs_review=False,
                    supersession_score=score,
                    relation_probability=rel_prob,
                    escalation_branch="s1",
                    escalation_decision="not_escalated",
                    s1_risk_score=score,
                    s2_risk_score=None,
                    s1_clear_keep=False,
                    s2_archive_candidate=False,
                    calibration_group=cluster_id,
                )
            )
            reasons[e.id] = f"より新しい版 {target} があるためアーカイブ（split S1 分岐）"
            continue

        # ESCALATE / HELD
        if scope == "hybrid_alpha_split" and branch2_disabled:
            decisions.append(
                ManifestDecision(
                    e.id,
                    "keep",
                    reason="alpha-split branch2 disabled; S2 skipped (fail-closed)",
                    relation=rel,
                    needs_review=True,
                    hold_reason="relation_uncertain",
                    supersession_score=1.0,
                    relation_probability=rel_prob,
                    escalation_branch="none",
                    escalation_decision="not_escalated",
                    s1_risk_score=score,
                    s2_risk_score=None,
                    s1_clear_keep=False,
                    s2_archive_candidate=False,
                    calibration_group=cluster_id,
                )
            )
            reasons[e.id] = "alpha split の第2分岐が無効のため S2 を呼ばず保留"
            continue
        if block_reason is not None:
            hold_reason = block_reason
            decisions.append(
                ManifestDecision(
                    e.id,
                    "keep",
                    reason=f"escalation blocked: {block_reason}",
                    relation=rel,
                    needs_review=True,
                    hold_reason=hold_reason,
                    supersession_score=1.0,
                    relation_probability=rel_prob,
                    escalation_branch="none",
                    escalation_decision="not_escalated",
                    s1_risk_score=score,
                    s2_risk_score=None,
                    s1_clear_keep=False,
                    s2_archive_candidate=False,
                    calibration_group=cluster_id,
                )
            )
            reasons[e.id] = f"機密境界により追加確認を行わず保留（{block_reason}）"
            continue
        if budget_exhausted or s2_error or e.id not in s2_by_id:
            hold_reason = "api_budget_exhausted" if budget_exhausted else "relation_uncertain"
            decisions.append(
                ManifestDecision(
                    e.id,
                    "keep",
                    reason=(
                        "escalation API budget exhausted" if budget_exhausted
                        else ("escalation API error; held for review" if s2_error else "escalation did not return item")
                    ),
                    relation=rel,
                    needs_review=True,
                    hold_reason=hold_reason,
                    supersession_score=1.0,
                    relation_probability=rel_prob,
                    escalation_branch="none",
                    escalation_decision="uncertain",
                    s1_risk_score=score,
                    s2_risk_score=None,
                    s1_clear_keep=False,
                    s2_archive_candidate=False,
                    calibration_group=cluster_id,
                )
            )
            reasons[e.id] = "追加確認の失敗・予算枯渇のため安全側で保留"
            continue
        s2_item = s2_by_id[e.id]
        s2_decision = str(s2_item.get("decision"))
        s2_conf = float(s2_item.get("confidence", 0.0))
        s2_rel = s2_item.get("relation")
        if s2_decision == "keep_clear":
            decisions.append(
                ManifestDecision(
                    e.id,
                    "keep",
                    reason="S2 clear_keep (needs_review cleared)",
                    relation=s2_rel or rel,
                    needs_review=False,
                    supersession_score=1.0,
                    relation_probability=s2_conf,
                    escalation_branch="s2",
                    escalation_decision="clear_keep",
                    s1_risk_score=score,
                    s2_risk_score=1.0,
                    escalation_cleared=True,
                    s1_clear_keep=False,
                    s2_archive_candidate=False,
                    calibration_group=cluster_id,
                )
            )
            reasons[e.id] = "追加確認モデルで keep 確定（要確認を解除）"
            continue
        if s2_decision == "uncertain":
            decisions.append(
                ManifestDecision(
                    e.id,
                    "keep",
                    reason="S2 uncertain; hold review",
                    relation=rel,
                    needs_review=True,
                    hold_reason="relation_uncertain",
                    supersession_score=1.0,
                    relation_probability=s2_conf,
                    escalation_branch="s2",
                    escalation_decision="uncertain",
                    s1_risk_score=score,
                    s2_risk_score=None,
                    s1_clear_keep=False,
                    s2_archive_candidate=False,
                    calibration_group=cluster_id,
                )
            )
            reasons[e.id] = "追加確認でも関係が不十分なため保留"
            continue
        # archive_candidate
        target = str(s2_item["supersedes_target"])
        r2 = round(1.0 - float(s2_item["p_replaced"]), 6)
        if scope == "hybrid_e2e_single":
            allow_archive = bool(calibrated and lam_eff is not None and r2 <= lam_eff)
        else:
            allow_archive = bool(
                calibrated and not branch2_disabled and lam2_eff is not None and r2 <= lam2_eff
            )
        if allow_archive:
            archive_candidates[e.id] = target
            decisions.append(
                ManifestDecision(
                    e.id,
                    "archive",
                    superseded_by=target,
                    reason=f"superseded by {target} (S2 candidate r_2={r2:.4f})",
                    relation="supersedes",
                    needs_review=False,
                    supersession_score=r2,
                    relation_probability=s2_conf,
                    escalation_branch="s2",
                    escalation_decision="archive_candidate",
                    s1_risk_score=score,
                    s2_risk_score=r2,
                    s1_clear_keep=False,
                    s2_archive_candidate=True,
                    calibration_group=cluster_id,
                )
            )
            reasons[e.id] = f"追加確認モデルで旧版候補 {target} を回収（アーカイブ）"
        else:
            hold_reason = "relation_uncertain" if calibrated else (
                "uncalibrated"
                if conformal.get("reason") in ("no_calibration", "insufficient_calibration", "insufficient_branch2_calibration")
                else "calibration_invalid"
            )
            decisions.append(
                ManifestDecision(
                    e.id,
                    "keep",
                    reason="S2 archive_candidate not admitted by calibrated threshold; hold review",
                    relation="supersedes",
                    needs_review=True,
                    hold_reason=hold_reason,
                    supersession_score=r2,
                    relation_probability=s2_conf,
                    escalation_branch="s2",
                    escalation_decision="archive_candidate",
                    s1_risk_score=score,
                    s2_risk_score=r2,
                    s1_clear_keep=False,
                    s2_archive_candidate=True,
                    calibration_group=cluster_id,
                )
            )
            reasons[e.id] = "追加確認の旧版候補は実効閾値未満だが自動アーカイブせず保留"

    # 循環検出（S1/S2 双方の候補辺）
    cycle_nodes = _detect_archive_cycle(archive_candidates)
    if cycle_nodes:
        for idx, d in enumerate(decisions):
            if d.entry_id in cycle_nodes and d.action == "archive":
                decisions[idx] = ManifestDecision(
                    d.entry_id,
                    "keep",
                    reason="supersession cycle detected; hold",
                    relation=d.relation,
                    needs_review=True,
                    hold_reason="supersession_cycle",
                    supersession_score=d.supersession_score,
                    relation_probability=d.relation_probability,
                    escalation_branch=d.escalation_branch,
                    escalation_decision=d.escalation_decision,
                    s1_risk_score=d.s1_risk_score,
                    s2_risk_score=d.s2_risk_score,
                    escalation_cleared=d.escalation_cleared,
                    s1_clear_keep=d.s1_clear_keep,
                    s2_archive_candidate=d.s2_archive_candidate,
                    calibration_group=d.calibration_group,
                )
                reasons[d.entry_id] = "置換関係の循環を検出したため保留"

    # 未校正 L0 では全候補を保留（S1 分岐が有効な branch2_disabled は除く）
    if not calibrated and not s1_branch_available:
        hold_reason = (
            "uncalibrated"
            if conformal.get("reason") in ("no_calibration", "insufficient_calibration", "insufficient_branch2_calibration")
            else "calibration_invalid"
        )
        for idx, d in enumerate(decisions):
            effective_hold_reason = hold_reason
            if d.hold_reason in (
                "confidential_escalation_blocked",
                "strict_privacy_escalation_blocked",
            ):
                effective_hold_reason = d.hold_reason
            decisions[idx] = ManifestDecision(
                d.entry_id,
                "keep",
                reason=f"hold review ({conformal.get('reason', 'uncalibrated')})",
                relation=d.relation,
                needs_review=True,
                hold_reason=effective_hold_reason,
                supersession_score=d.supersession_score,
                relation_probability=d.relation_probability,
                escalation_branch=d.escalation_branch,
                escalation_decision=d.escalation_decision,
                s1_risk_score=d.s1_risk_score,
                s2_risk_score=d.s2_risk_score,
                escalation_cleared=False,
                s1_clear_keep=d.s1_clear_keep,
                s2_archive_candidate=d.s2_archive_candidate,
                calibration_group=d.calibration_group,
            )
            reasons[d.entry_id] = "校正不足または校正不成立のため自動アーカイブせず保留"

    meta = {
        "api_escalation": api_escalation,
        "escalation_errors": escalation_errors,
        "blocked_count": blocked_count,
        "budget_exhausted": budget_exhausted,
    }
    return decisions, reasons, meta


def _apply_keep_only_escalation(
    *,
    decisions: List[ManifestDecision],
    reasons: Dict[str, str],
    relation_records: Sequence[Dict[str, Any]],
    entry_by_id: Dict[str, MemoryEntry],
    escalator: Any,
    strict_privacy: bool,
    calibrated: bool,
    used_api_before: int,
    api_relation: int,
    api_escalation_in: int,
    max_api_calls: int,
) -> Dict[str, Any]:
    """Keep-Only Escalation を S1 判断へ適用する（アーカイブは一切変更しない）。"""
    dec_by_id = {d.entry_id: idx for idx, d in enumerate(decisions)}
    api_escalation = 0
    errors = 0
    blocked = 0
    budget_exhausted = False
    cleared = 0
    if not calibrated:
        return {
            "api_escalation": 0,
            "escalation_errors": 0,
            "blocked_count": 0,
            "budget_exhausted": False,
            "cleared": 0,
        }
    eligible_reasons = {"relation_uncertain", "safety_floor_exceeded"}
    for rr in relation_records:
        if bool(rr.get("hard_guard")) or bool(rr.get("budget_exhausted")) or bool(rr.get("api_error")):
            continue
        member_ids = [str(x) for x in rr.get("members", [])]
        if not member_ids:
            continue
        target_ids: List[str] = []
        for eid in member_ids:
            idx = dec_by_id.get(eid)
            if idx is None:
                continue
            d = decisions[idx]
            if d.action == "keep" and d.needs_review and d.hold_reason in eligible_reasons:
                target_ids.append(eid)
        if not target_ids:
            continue
        members = [entry_by_id[eid] for eid in member_ids if eid in entry_by_id]
        block_reason = _privacy_block_reason(members, escalator, strict_privacy)
        if block_reason is not None:
            blocked += len(target_ids)
            for eid in target_ids:
                idx = dec_by_id[eid]
                d = decisions[idx]
                decisions[idx] = ManifestDecision(
                    eid, "keep", superseded_by=d.superseded_by,
                    reason=f"escalation blocked: {block_reason}",
                    relation=d.relation, needs_review=True, hold_reason=block_reason,
                    supersession_score=d.supersession_score,
                    relation_probability=d.relation_probability,
                    escalation_branch="none", escalation_decision="not_escalated",
                    s1_risk_score=d.s1_risk_score if d.s1_risk_score is not None else d.supersession_score,
                    s2_risk_score=None, escalation_cleared=False,
                    s1_clear_keep=d.s1_clear_keep, s2_archive_candidate=False,
                    calibration_group=rr.get("cluster_id"),
                )
                reasons[eid] = f"機密境界により追加確認を行わず保留（{block_reason}）"
            continue
        if escalator is None:
            continue
        if used_api_before + api_relation + api_escalation_in + api_escalation + 1 > max_api_calls:
            budget_exhausted = True
            for eid in target_ids:
                idx = dec_by_id[eid]
                d = decisions[idx]
                decisions[idx] = ManifestDecision(
                    eid, "keep", superseded_by=d.superseded_by,
                    reason="escalation API budget exhausted; hold review",
                    relation=d.relation, needs_review=True, hold_reason="api_budget_exhausted",
                    supersession_score=d.supersession_score,
                    relation_probability=d.relation_probability,
                    escalation_branch="none", escalation_decision="uncertain",
                    s1_risk_score=d.s1_risk_score if d.s1_risk_score is not None else d.supersession_score,
                    s2_risk_score=None, escalation_cleared=False,
                    s1_clear_keep=d.s1_clear_keep, s2_archive_candidate=False,
                    calibration_group=rr.get("cluster_id"),
                )
            continue
        item_score_map: Dict[str, Dict[str, Any]] = {}
        for it in rr.get("items", []) or []:
            if isinstance(it, dict) and it.get("entry_id"):
                item_score_map[str(it["entry_id"])] = it
        req_items = []
        for eid in target_ids:
            entry = entry_by_id.get(eid)
            if entry is None:
                continue
            req_items.append(
                {
                    "id": eid,
                    "entry_id": eid,
                    "text": entry.text[:700],
                    "sensitivity": entry.sensitivity,
                    "topic": entry.topic,
                    "s1_risk_score": item_score_map.get(eid, {}).get("risk_score"),
                }
            )
        request = EscalationRequest(
            mode="keep_only",
            prompt_version=KEEP_ONLY_PROMPT_VERSION,
            state=_build_escalation_state(
                str(rr.get("cluster_id", "cluster")),
                members,
                item_score_map,
                "keep_only",
            ),
            items=tuple(req_items),
            schema_version="1",
        )
        try:
            resp = escalator.escalate(request)
            api_escalation += 1
            resolved = _validate_s2_payload(resp.payload, target_ids, mode="keep_only")
        except Exception:  # noqa: BLE001
            errors += 1
            continue
        for eid in target_ids:
            idx = dec_by_id[eid]
            d = decisions[idx]
            item = resolved[eid]
            decision = str(item.get("decision"))
            conf = float(item.get("confidence", 0.0))
            if decision == "clear_keep" and conf >= DEFAULT_S2_CLEAR_THRESHOLD:
                decisions[idx] = ManifestDecision(
                    eid, "keep", superseded_by=d.superseded_by,
                    reason=f"S2 keep_only clear_keep (p={conf:.4f})",
                    relation=d.relation, needs_review=False, hold_reason=None,
                    supersession_score=d.supersession_score,
                    relation_probability=d.relation_probability,
                    escalation_branch="s2", escalation_decision="clear_keep",
                    s1_risk_score=d.s1_risk_score if d.s1_risk_score is not None else d.supersession_score,
                    s2_risk_score=d.s2_risk_score, escalation_cleared=True,
                    s1_clear_keep=d.s1_clear_keep, s2_archive_candidate=False,
                    calibration_group=rr.get("cluster_id"),
                )
                reasons[eid] = "追加確認モデルで keep 確定（要確認を解除・アーカイブなし）"
                cleared += 1
            else:
                decisions[idx] = ManifestDecision(
                    eid, "keep", superseded_by=d.superseded_by,
                    reason=d.reason,
                    relation=d.relation, needs_review=True, hold_reason=d.hold_reason,
                    supersession_score=d.supersession_score,
                    relation_probability=d.relation_probability,
                    escalation_branch="s2", escalation_decision="uncertain",
                    s1_risk_score=d.s1_risk_score if d.s1_risk_score is not None else d.supersession_score,
                    s2_risk_score=d.s2_risk_score, escalation_cleared=False,
                    s1_clear_keep=d.s1_clear_keep, s2_archive_candidate=False,
                    calibration_group=rr.get("cluster_id"),
                )
    return {
        "api_escalation": api_escalation,
        "escalation_errors": errors,
        "blocked_count": blocked,
        "budget_exhausted": budget_exhausted,
        "cleared": cleared,
    }


def curate_conditional_stage3(
    client: DecisionClient,
    kept_entries: Sequence[MemoryEntry],
    *,
    body_by_id: Dict[str, str],
    media_parts_by_id: Dict[str, Tuple[ContentPart, ...]],
    seq_by_id: Dict[str, int],
    used_api_before: int,
    max_api_calls: int,
    cluster_sim_threshold: float,
    cluster_linkage: str,
    max_cluster_size: int,
    relation_probe_symmetric: bool,
    relation_probe_temporal_mode: str,
    tau_keep_clear: float,
    conformal_alpha: float,
    calibration_path: Optional[str],
    policy: str = DEFAULT_POLICY_V090,
    max_archive_risk: float = DEFAULT_MAX_ARCHIVE_RISK,
    escalation_mode: str = "none",
    stage3_escalator: Any = None,
    strict_privacy: bool = False,
    alpha_split_s1: Optional[float] = None,
    alpha_split_s2: Optional[float] = None,
    stage2_batch_policy: Optional[str] = None,
    allow_schema1_calibration: bool = True,
    curation_policy_mode: str = "conditional_v090",
) -> Dict[str, Any]:
    """conditional Stage 3 を実行し、判断・スコア・統計を返す。"""
    if not (0.0 < float(conformal_alpha) < 1.0):
        raise ValueError(f"conformal_alpha must be in (0, 1), got {conformal_alpha!r}")
    if relation_probe_temporal_mode not in ("with_metadata", "content_only"):
        raise ValueError("relation_probe_temporal_mode must be 'with_metadata' or 'content_only'")
    if not (0.0 <= float(tau_keep_clear) <= 1.0):
        raise ValueError(f"tau_keep_clear must be in [0,1], got {tau_keep_clear!r}")
    if not math.isfinite(float(max_archive_risk)) or not (0.0 <= float(max_archive_risk) <= 1.0):
        raise ValueError(f"max_archive_risk must be in [0,1], got {max_archive_risk!r}")
    if cluster_linkage not in CLUSTER_LINKAGES:
        raise ValueError(f"Unsupported cluster_linkage: {cluster_linkage!r}")
    if escalation_mode not in ESCALATION_MODES:
        raise ValueError(f"Unsupported escalation_mode: {escalation_mode!r}")
    if escalation_mode != "none" and curation_policy_mode != "conditional_v010":
        raise ValueError("escalation_mode requires curation_policy_mode='conditional_v010'")
    if escalation_mode != "none" and stage3_escalator is None:
        raise ValueError(
            "escalation_mode requires stage3_escalator (EscalationClient); configure "
            "MEMORY_ESCALATION_PROVIDER or pass an EscalationClient/callable."
        )
    if escalation_mode == "full_archive_alpha_split":
        a1 = float(conformal_alpha) / 2.0 if alpha_split_s1 is None else float(alpha_split_s1)
        a2 = float(conformal_alpha) - a1 if alpha_split_s2 is None else float(alpha_split_s2)
        if not (0.0 < a1 < 1.0 and 0.0 < a2 < 1.0 and a1 + a2 <= float(conformal_alpha) + 1e-12):
            raise ValueError("alpha_split_s1/alpha_split_s2 must be in (0,1) and satisfy sum <= alpha")
    if stage3_escalator is not None:
        stage3_escalator = ensure_escalation_client(stage3_escalator)

    decider_model = client_model_name(client)
    if curation_policy_mode == "conditional_v010":
        expected_scope = expected_calibration_scope(escalation_mode)
        s2_model = str(getattr(stage3_escalator, "model_name", "") or "") if stage3_escalator is not None else ""
        scoring_hash = compute_scoring_spec_hash(
            curation_policy_mode="conditional_v010",
            policy=policy,
            decider_model=decider_model,
            cluster_linkage=cluster_linkage,
            cluster_sim_threshold=cluster_sim_threshold,
            max_cluster_size=max_cluster_size,
            tau_keep_clear=tau_keep_clear,
            relation_probe_symmetric=relation_probe_symmetric,
            relation_probe_temporal_mode=relation_probe_temporal_mode,
            stage2_batch_policy=stage2_batch_policy or DEFAULT_STAGE2_BATCH_POLICY,
            calibration_scope=expected_scope,
            s2_model=s2_model,
            s2_prompt_version=S2_ESCALATION_PROMPT_VERSION if expected_scope != "s1_single" else "",
            s2_temperature=0.0,
            s2_max_output_tokens=256,
            s2_schema_version="1",
            routing_rule_version=DEFAULT_ROUTING_RULE_VERSION,
            tau_route=DEFAULT_TAU_ROUTE,
            routing_floor=float(max_archive_risk) if expected_scope == "hybrid_alpha_split" else None,
        )
        conformal = load_conformal_state(
            calibration_path,
            alpha=float(conformal_alpha),
            expected_scoring_hash=scoring_hash,
            escalation_mode=escalation_mode,
            calibration_scope=expected_scope,
            alpha_s1=alpha_split_s1,
            alpha_s2=alpha_split_s2,
            routing_floor=float(max_archive_risk) if expected_scope == "hybrid_alpha_split" else None,
            allow_schema1=False,
        )
    else:
        scoring_hash = compute_scoring_spec_hash(
            policy=policy,
            decider_model=decider_model,
            cluster_linkage=cluster_linkage,
            cluster_sim_threshold=cluster_sim_threshold,
            max_cluster_size=max_cluster_size,
            tau_keep_clear=tau_keep_clear,
            relation_probe_symmetric=relation_probe_symmetric,
            relation_probe_temporal_mode=relation_probe_temporal_mode,
        )
        conformal = load_conformal_state(
            calibration_path,
            alpha=float(conformal_alpha),
            expected_scoring_hash=scoring_hash,
            escalation_mode="none",
            allow_schema1=True,
        )
    if curation_policy_mode == "conditional_v010" and escalation_mode == "full_archive_alpha_split":
        if conformal.get("alpha_s1") is None:
            conformal["alpha_s1"] = (
                float(conformal_alpha) / 2.0 if alpha_split_s1 is None else float(alpha_split_s1)
            )
        if conformal.get("alpha_s2") is None:
            conformal["alpha_s2"] = (
                float(conformal_alpha) - float(conformal["alpha_s1"])
                if alpha_split_s2 is None
                else float(alpha_split_s2)
            )
        if conformal.get("routing_floor") is None:
            conformal["routing_floor"] = float(max_archive_risk)
        conformal.setdefault("branch2_disabled", False)
        conformal.setdefault("threshold_lambda_s1", None)
        conformal.setdefault("threshold_lambda_s2", None)
    conformal["decider_model"] = decider_model
    conformal["max_archive_risk"] = float(max_archive_risk)
    conformal["s2_model"] = (
        str(getattr(stage3_escalator, "model_name", "") or "") if stage3_escalator is not None else ""
    )
    conformal["s2_prompt_version"] = (
        S2_ESCALATION_PROMPT_VERSION if escalation_mode in ("full_archive_calibrated", "full_archive_alpha_split") else ""
    )
    threshold: Optional[ConformalThreshold] = conformal.pop("threshold", None)
    conformal.pop("threshold_s1", None)
    conformal.pop("threshold_s2", None)
    lam: Optional[float] = None
    effective_lam: Optional[float] = None
    if escalation_mode == "full_archive_alpha_split":
        conformal.pop("effective_threshold_lambda", None)
        if conformal.get("calibrated"):
            l1_raw = conformal.get("threshold_lambda_s1")
            l2_raw = conformal.get("threshold_lambda_s2")
            # loader already computed effective values using routing_floor
            if conformal.get("effective_threshold_lambda_s1") is None and l1_raw is not None:
                conformal["effective_threshold_lambda_s1"] = min(float(l1_raw), float(max_archive_risk))
            if conformal.get("effective_threshold_lambda_s2") is None and l2_raw is not None:
                conformal["effective_threshold_lambda_s2"] = min(float(l2_raw), float(max_archive_risk))
        conformal["safety_floor_clamped"] = bool(
            (conformal.get("threshold_lambda_s1") or 0.0) > float(max_archive_risk)
            or (conformal.get("threshold_lambda_s2") or 0.0) > float(max_archive_risk)
        )
    elif threshold is not None:
        lam = float(threshold.lam)
        effective_lam = min(lam, float(max_archive_risk))
        conformal["effective_threshold_lambda"] = effective_lam
        conformal["safety_floor_clamped"] = bool(lam > float(max_archive_risk))
    else:
        conformal["effective_threshold_lambda"] = None
        conformal["safety_floor_clamped"] = False

    groups = cluster_entries(
        kept_entries,
        body_by_id,
        threshold=float(cluster_sim_threshold),
        linkage=cluster_linkage,
        max_cluster_size=int(max_cluster_size),
    )
    decisions: List[ManifestDecision] = []
    reasons: Dict[str, str] = {}
    relation_records: List[Dict[str, Any]] = []
    api_relation = 0
    relation_api_errors = 0
    api_escalation = 0
    escalation_errors = 0
    escalation_blocked = 0
    escalation_budget_exhausted = False
    all_kept_ids = {e.id for e in kept_entries}
    entry_by_id = {e.id: e for e in kept_entries}

    for cluster_idx, indices in enumerate(groups):
        members = [kept_entries[i] for i in indices]
        cluster_id = f"cluster_{cluster_idx:04d}"
        if len(members) == 1:
            e = members[0]
            decisions.append(ManifestDecision(e.id, "keep", reason="single active entry"))
            reasons[e.id] = "唯一の有効な記憶"
            continue

        # 決定論的ハードガード（Keep 方向のみ）
        scopes = [normalize_scope(e.condition_scope) for e in members]
        scope_mismatch = any(
            scopes[i] is not None and scopes[j] is not None and scopes[i] != scopes[j]
            for i in range(len(members))
            for j in range(i + 1, len(members))
        )
        override_present = any(bool(e.override_of) for e in members)
        invalid_meta = False
        for e in members:
            try:
                e.validate()
            except Exception:  # noqa: BLE001
                invalid_meta = True
                break
            if e.override_of and e.override_of == e.id:
                invalid_meta = True
                break
            if e.override_of:
                # 参照先が存在しない、または期間限定例外に必須の失効時刻が無い場合は不正扱い
                if e.override_of not in all_kept_ids:
                    invalid_meta = True
                    break
                if not (e.valid_to or e.expires_at):
                    invalid_meta = True
                    break
        has_confirmed_override = any(
            e.override_of
            and e.override_of in {m.id for m in members}
            and bool(e.valid_to or e.expires_at)
            for e in members
        )
        if override_present or scope_mismatch or invalid_meta:
            # クラスタ全体を自動アーカイブ禁止。明確なメタデータ関係のみ明示し、残余は保留。
            hard_relation_entries: Dict[str, Tuple[str, float]] = {}
            if not invalid_meta and has_confirmed_override:
                for e in members:
                    if (
                        e.override_of
                        and e.override_of in {m.id for m in members}
                        and bool(e.valid_to or e.expires_at)
                    ):
                        hard_relation_entries[e.id] = ("temporary_override", 1.0)
                        hard_relation_entries.setdefault(e.override_of, ("temporary_override", 1.0))
            if scope_mismatch:
                scoped = [e for e in members if normalize_scope(e.condition_scope) is not None]
                if scoped:
                    for e in scoped:
                        hard_relation_entries.setdefault(e.id, ("coexists_conditional", 1.0))
            for e in members:
                if e.id in hard_relation_entries:
                    rel, prob = hard_relation_entries[e.id]
                    decisions.append(
                        ManifestDecision(
                            e.id, "keep", reason=f"hard guard keep ({rel})",
                            relation=rel, needs_review=False, relation_probability=prob,
                        )
                    )
                    reasons[e.id] = f"条件・期間メタデータにより {rel} として両方保持"
                else:
                    hold_reason = "invalid_metadata" if invalid_meta else "relation_uncertain"
                    decisions.append(
                        ManifestDecision(
                            e.id, "keep", reason=f"hard guard hold ({hold_reason})",
                            needs_review=True, hold_reason=hold_reason,
                        )
                    )
                    reasons[e.id] = "メタデータの安全ガードにより自動アーカイブせず保留"
            relation_records.append(
                {
                    "cluster_id": cluster_id,
                    "members": [e.id for e in members],
                    "hard_guard": True,
                    "scope_mismatch": scope_mismatch,
                    "override_present": override_present,
                    "invalid_metadata": invalid_meta,
                    "pairs": [],
                    "items": [],
                }
            )
            continue

        # ペア関係 probe
        budget_exhausted = False
        api_error = False
        pair_results: List[Dict[str, Any]] = []
        item_scores: Dict[str, Dict[str, Any]] = {
            e.id: {
                "entry_id": e.id,
                "max_supersession_prob": 0.0,
                "best_superseder": None,
                "max_supersedes_other_prob": 0.0,
                "top_relation": None,
                "relation_probability": 0.0,
            }
            for e in members
        }
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                calls_needed = 2 if relation_probe_symmetric else 1
                if used_api_before + api_relation + calls_needed > max_api_calls:
                    budget_exhausted = True
                    break
                e_i, e_j = members[i], members[j]
                try:
                    probs = probe_pair(
                        client,
                        e_i,
                        e_j,
                        seq_by_id.get(e_i.id, i + 1),
                        seq_by_id.get(e_j.id, j + 1),
                        symmetric=relation_probe_symmetric,
                        temporal_mode=relation_probe_temporal_mode,
                        media_parts_by_id=media_parts_by_id,
                    )
                except Exception as exc:  # noqa: BLE001 - API/parse failureはFail-Closed保持
                    api_error = True
                    relation_api_errors += 1
                    logger_msg = f"{type(exc).__name__}: {exc}"
                    reasons[e_i.id] = f"関係判定 API エラーのため保留: {logger_msg}"
                    reasons[e_j.id] = f"関係判定 API エラーのため保留: {logger_msg}"
                    break
                api_relation += calls_needed
                # canonical: x=e_i, y=e_j
                p_sup_i_by_j = probs["y_supersedes_x"]  # j supersedes i
                p_sup_j_by_i = probs["x_supersedes_y"]  # i supersedes j
                classes = {
                    "supersedes_j_over_i": p_sup_i_by_j,
                    "supersedes_i_over_j": p_sup_j_by_i,
                    "coexists_conditional": probs["coexists_conditional"],
                    "temporary_override": probs["temporary_override"],
                    "unrelated_or_additive": probs["unrelated_or_additive"],
                }
                top_key = max(classes, key=lambda k: (classes[k], -list(classes).index(k)))
                top_prob = classes[top_key]
                if top_key.startswith("supersedes"):
                    pair_rel = "supersedes"
                else:
                    pair_rel = top_key
                pair_res = {
                    "x": e_i.id,
                    "y": e_j.id,
                    "p_sup_x_by_y": round(p_sup_i_by_j, 6),
                    "p_sup_y_by_x": round(p_sup_j_by_i, 6),
                    "coexists_conditional": round(probs["coexists_conditional"], 6),
                    "temporary_override": round(probs["temporary_override"], 6),
                    "unrelated_or_additive": round(probs["unrelated_or_additive"], 6),
                    "relation": pair_rel,
                    "top_key": top_key,
                    "relation_probability": round(top_prob, 6),
                }
                pair_results.append(pair_res)
                # update item scores
                if p_sup_i_by_j > item_scores[e_i.id]["max_supersession_prob"]:
                    item_scores[e_i.id]["max_supersession_prob"] = p_sup_i_by_j
                    item_scores[e_i.id]["best_superseder"] = e_j.id
                if p_sup_j_by_i > item_scores[e_j.id]["max_supersession_prob"]:
                    item_scores[e_j.id]["max_supersession_prob"] = p_sup_j_by_i
                    item_scores[e_j.id]["best_superseder"] = e_i.id
                if p_sup_j_by_i > item_scores[e_i.id]["max_supersedes_other_prob"]:
                    item_scores[e_i.id]["max_supersedes_other_prob"] = p_sup_j_by_i
                if p_sup_i_by_j > item_scores[e_j.id]["max_supersedes_other_prob"]:
                    item_scores[e_j.id]["max_supersedes_other_prob"] = p_sup_i_by_j
                for eid in (e_i.id, e_j.id):
                    if top_prob > item_scores[eid]["relation_probability"]:
                        item_scores[eid]["relation_probability"] = top_prob
                        item_scores[eid]["top_relation"] = pair_rel
            if budget_exhausted or api_error:
                break

        for eid, rec in item_scores.items():
            rec["risk_score"] = round(max(0.0, min(1.0, 1.0 - rec["max_supersession_prob"])), 6)
            rec["supersession_score"] = rec["risk_score"]
            rec["relation_probability"] = round(float(rec["relation_probability"]), 6)
            rec["max_supersession_prob"] = round(rec["max_supersession_prob"], 6)
            rec["max_supersedes_other_prob"] = round(rec["max_supersedes_other_prob"], 6)

        relation_records.append(
            {
                "cluster_id": cluster_id,
                "members": [e.id for e in members],
                "hard_guard": False,
                "budget_exhausted": budget_exhausted,
                "api_error": api_error,
                "pairs": pair_results,
                "items": [
                    {**item_scores[e.id], "relation_probability": item_scores[e.id]["relation_probability"]}
                    for e in members
                ],
            }
        )

        if budget_exhausted or api_error:
            for e in members:
                decisions.append(
                    ManifestDecision(
                        e.id,
                        "keep",
                        reason=(
                            "relation API budget exhausted"
                            if budget_exhausted
                            else "relation API error; held for review"
                        ),
                        needs_review=True,
                        hold_reason=(
                            "api_budget_exhausted" if budget_exhausted else "relation_uncertain"
                        ),
                        supersession_score=item_scores[e.id]["risk_score"],
                        relation_probability=item_scores[e.id]["relation_probability"],
                    )
                )
                if e.id not in reasons:
                    reasons[e.id] = (
                        "API 予算上限のため関係判定を打ち切り、安全側で保留"
                        if budget_exhausted
                        else "関係判定 API エラーのため安全側で保留"
                    )
            continue

        if escalation_mode in ("full_archive_calibrated", "full_archive_alpha_split"):
            calibrated_full = bool(conformal.get("calibrated"))
            if escalation_mode == "full_archive_calibrated":
                calibrated_full = calibrated_full and threshold is not None and effective_lam is not None
            else:
                calibrated_full = (
                    calibrated_full
                    and conformal.get("effective_threshold_lambda_s1") is not None
                    and conformal.get("effective_threshold_lambda_s2") is not None
                    and not bool(conformal.get("branch2_disabled", False))
                )
            cdec, creasons, cmeta = _build_full_cluster_decisions(
                cluster_id=cluster_id,
                members=members,
                item_scores=item_scores,
                escalation_mode=escalation_mode,
                escalator=stage3_escalator,
                strict_privacy=strict_privacy,
                tau_keep_clear=float(tau_keep_clear),
                conformal=conformal,
                calibrated=calibrated_full,
                used_api_before=used_api_before,
                api_relation=api_relation,
                api_escalation_in=api_escalation,
                max_api_calls=max_api_calls,
            )
            decisions.extend(cdec)
            reasons.update(creasons)
            api_escalation += int(cmeta.get("api_escalation", 0))
            escalation_errors += int(cmeta.get("escalation_errors", 0))
            escalation_blocked += int(cmeta.get("blocked_count", 0))
            if cmeta.get("budget_exhausted"):
                escalation_budget_exhausted = True
            continue

        calibrated = bool(conformal.get("calibrated")) and threshold is not None
        # archive 候補（r_i <= min(lambda, max_archive_risk)）を集める
        archive_candidates: Dict[str, str] = {}
        if calibrated and effective_lam is not None:
            for e in members:
                rec = item_scores[e.id]
                best = rec["best_superseder"]
                if rec["risk_score"] <= effective_lam and best is not None:
                    archive_candidates[e.id] = str(best)
            cycle_nodes = _detect_archive_cycle(archive_candidates)
            for node in cycle_nodes:
                archive_candidates.pop(node, None)
        else:
            cycle_nodes = set()

        for e in members:
            rec = item_scores[e.id]
            rel = rec["top_relation"]
            rel_prob = float(rec["relation_probability"])
            score = float(rec["risk_score"])
            if e.id in archive_candidates:
                target = archive_candidates[e.id]
                decisions.append(
                    ManifestDecision(
                        e.id,
                        "archive",
                        superseded_by=target,
                        reason=(
                            f"superseded by {target} "
                            f"(risk={score:.4f} <= eff_lambda={effective_lam:.4f}, raw_lambda={lam:.4f})"
                        ),
                        relation="supersedes",
                        needs_review=False,
                        supersession_score=score,
                        relation_probability=rel_prob,
                    )
                )
                reasons[e.id] = f"より新しい版 {target} があるためアーカイブ（校正済みゲート）"
            elif not calibrated:
                decisions.append(
                    ManifestDecision(
                        e.id,
                        "keep",
                        reason=f"hold review ({conformal.get('reason', 'uncalibrated')})",
                        relation=rel,
                        needs_review=True,
                        hold_reason=(
                            "uncalibrated"
                            if conformal.get("reason") in ("no_calibration", "insufficient_calibration")
                            else "calibration_invalid"
                        ),
                        supersession_score=score,
                        relation_probability=rel_prob,
                    )
                )
                reasons[e.id] = "校正不足または校正不成立のため自動アーカイブせず保留"
            elif e.id in cycle_nodes:
                decisions.append(
                    ManifestDecision(
                        e.id,
                        "keep",
                        reason="supersession cycle detected; hold",
                        relation=rel,
                        needs_review=True,
                        hold_reason="supersession_cycle",
                        supersession_score=score,
                        relation_probability=rel_prob,
                    )
                )
                reasons[e.id] = "置換関係の循環を検出したため安全側で保留"
            elif rel in KEEP_RELATIONS and rel_prob >= float(tau_keep_clear):
                decisions.append(
                    ManifestDecision(
                        e.id,
                        "keep",
                        reason=f"classified relation={rel} (p={rel_prob:.4f})",
                        relation=rel,
                        needs_review=False,
                        supersession_score=score,
                        relation_probability=rel_prob,
                    )
                )
                reasons[e.id] = f"関係判定 {rel} のため両方保持"
            elif (
                rel == "supersedes"
                and rel_prob >= float(tau_keep_clear)
                and rec["max_supersedes_other_prob"] >= float(tau_keep_clear)
                and rec["max_supersedes_other_prob"] > rec["max_supersession_prob"]
            ):
                # 明示的に新しい側（勝者）は保留にせず最新版として keep
                decisions.append(
                    ManifestDecision(
                        e.id,
                        "keep",
                        reason=f"classified relation=supersedes winner (p={rel_prob:.4f})",
                        relation="supersedes",
                        needs_review=False,
                        supersession_score=score,
                        relation_probability=rel_prob,
                    )
                )
                reasons[e.id] = "より新しい版（勝者）として採用"
            else:
                clamped_by_floor = (
                    lam is not None
                    and effective_lam is not None
                    and score <= lam
                    and score > effective_lam
                )
                decisions.append(
                    ManifestDecision(
                        e.id,
                        "keep",
                        reason=(
                            f"safety floor exceeded (risk={score:.4f} > max_archive_risk={float(max_archive_risk):.4f}); hold review"
                            if clamped_by_floor
                            else "uncalibrated/uncertain; hold review"
                        ),
                        relation=rel,
                        needs_review=True,
                        hold_reason="safety_floor_exceeded" if clamped_by_floor else "relation_uncertain",
                        supersession_score=score,
                        relation_probability=rel_prob,
                    )
                )
                reasons[e.id] = (
                    "置換確信度が安全床を下回るため自動アーカイブせず保留"
                    if clamped_by_floor
                    else "関係の確信度が不十分なため安全側で保留"
                )

    # S1 判断にも校正グループ（クラスタ ID）を監査用に付与
    group_by_member: Dict[str, str] = {}
    for rr in relation_records:
        cid = str(rr.get("cluster_id", ""))
        for mid in rr.get("members", []) or []:
            group_by_member[str(mid)] = cid
    for d in decisions:
        if d.supersession_score is not None and d.calibration_group is None and d.entry_id in group_by_member:
            d.calibration_group = group_by_member[d.entry_id]

    escalation_cleared_review = 0
    if escalation_mode == "keep_only":
        calibrated_s1 = bool(conformal.get("calibrated")) and threshold is not None
        kmeta = _apply_keep_only_escalation(
            decisions=decisions,
            reasons=reasons,
            relation_records=relation_records,
            entry_by_id=entry_by_id,
            escalator=stage3_escalator,
            strict_privacy=strict_privacy,
            calibrated=calibrated_s1,
            used_api_before=used_api_before,
            api_relation=api_relation,
            api_escalation_in=api_escalation,
            max_api_calls=max_api_calls,
        )
        api_escalation += int(kmeta.get("api_escalation", 0))
        escalation_errors += int(kmeta.get("escalation_errors", 0))
        escalation_blocked += int(kmeta.get("blocked_count", 0))
        if kmeta.get("budget_exhausted"):
            escalation_budget_exhausted = True
        escalation_cleared_review = int(kmeta.get("cleared", 0))

    return {
        "decisions": decisions,
        "reasons": reasons,
        "relation_records": relation_records,
        "cluster_count": len(groups),
        "api_relation": api_relation,
        "relation_api_errors": relation_api_errors,
        "api_escalation": api_escalation,
        "escalation_errors": escalation_errors,
        "escalation_blocked": escalation_blocked,
        "escalation_budget_exhausted": escalation_budget_exhausted,
        "escalation_cleared_review": escalation_cleared_review,
        "conformal": conformal,
    }
