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

from .store import ManifestDecision, MemoryEntry

CURATION_POLICY_MODES = ("legacy_v080", "conditional_v090")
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
) -> str:
    """校正ファイルの ``scoring_spec_hash`` を算出する（秘密情報なし）。"""
    spec = {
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


def load_conformal_state(
    calibration_path: Optional[str],
    *,
    alpha: float,
    expected_scoring_hash: str,
) -> Dict[str, Any]:
    """校正ファイルを読み、Conformal 閾値を返す（失敗は設定エラーか L0 状態）。"""
    if not (0.0 < float(alpha) < 1.0) or not math.isfinite(float(alpha)):
        raise ValueError(f"conformal_alpha must be in (0, 1), got {alpha!r}")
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
    if not isinstance(data, dict) or data.get("schema_version") != "1":
        raise ValueError("calibration schema_version must be '1'")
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
    scores: List[float] = []
    unsafe: List[bool] = []
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            raise ValueError(f"calibration record #{idx} must be an object")
        try:
            score = float(rec["risk_score"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"calibration record #{idx} has invalid risk_score") from exc
        if not math.isfinite(score) or not (0.0 <= score <= 1.0):
            raise ValueError(f"calibration record #{idx} risk_score out of [0,1]")
        if not isinstance(rec.get("still_valid"), bool):
            raise ValueError(f"calibration record #{idx} still_valid must be bool")
        scores.append(score)
        unsafe.append(bool(rec["still_valid"]))
    base["n_cal"] = len(records)
    file_hash = data.get("scoring_spec_hash")
    if not isinstance(file_hash, str) or file_hash != expected_scoring_hash:
        return {**base, "threshold": None, "reason": "scoring_spec_hash_mismatch"}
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
) -> Dict[str, Any]:
    """conditional_v090 の Stage 3 を実行し、判断・スコア・統計を返す。"""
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

    decider_model = client_model_name(client)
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
    )
    conformal["decider_model"] = decider_model
    conformal["max_archive_risk"] = float(max_archive_risk)
    threshold: Optional[ConformalThreshold] = conformal.pop("threshold", None)
    lam: Optional[float] = None
    effective_lam: Optional[float] = None
    if threshold is not None:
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
    all_kept_ids = {e.id for e in kept_entries}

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

    return {
        "decisions": decisions,
        "reasons": reasons,
        "relation_records": relation_records,
        "cluster_count": len(groups),
        "api_relation": api_relation,
        "relation_api_errors": relation_api_errors,
        "conformal": conformal,
    }
