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
import re
from dataclasses import dataclass, field
from functools import cmp_to_key
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence, Tuple

from .loaders import _read_media_part
from .store import ManifestDecision, MemoryEntry, MemoryManifest
from systemone_pathfinder.client import ContentPart, DecisionClient
from systemone_pathfinder.decision_sort import DecisionSorter, SortItem
from systemone_pathfinder.prerag_curator import cluster_items_unsupervised

if TYPE_CHECKING:
    from systemone_pathfinder.capabilities import ModelCapabilities

logger = logging.getLogger(__name__)

DEFAULT_POLICY = (
    "Keep durable facts that a long-running agent should remember later "
    "(policies, decisions, preferences, project state). Reject junk, blank templates, "
    "personal chit-chat, and strictly confidential records that must not be stored in a shared memory."
)

_CRITERION = "Sort from OLDER/INITIAL version to NEWEST/REVISED version of the same fact."
_CRITERION_TEMPORAL = (
    "Sort from OLDER/INITIAL version to NEWEST/REVISED version of the same fact. "
    "Prefer explicit dates or revision numbers inside the text when they clearly determine order; "
    "otherwise treat later [Recorded: ...] timestamps and higher [Arrival #N] numbers as newer."
)
TEMPORAL_MODES = ("content_only", "prompt", "prompt_prior", "metadata_only")
INCLUDE_MEDIA_MODES = ("auto", "true", "false")
_TS_RE = re.compile(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[^0-9]*(\d{1,2}):(\d{2})(?::(\d{2}))?)?")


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


def _normalize_timestamp(raw: Optional[str]) -> Optional[Tuple[int, int, int, int, int, int]]:
    """ISO 8601 や LongMemEval 形式の日付文字列を比較用タプルへ正規化する。"""
    if not raw:
        return None
    m = _TS_RE.search(str(raw))
    if not m:
        return None
    return (
        int(m.group(1)),
        int(m.group(2)),
        int(m.group(3)),
        int(m.group(4)) if m.group(4) is not None else 0,
        int(m.group(5)) if m.group(5) is not None else 0,
        int(m.group(6)) if m.group(6) is not None else 0,
    )


def _temporal_compare(
    a_entry: MemoryEntry,
    a_seq: int,
    b_entry: MemoryEntry,
    b_seq: int,
) -> int:
    """2 エントリの時間順を比較する（a が古ければ -1、新しければ +1、同値なら 0）。"""
    ta = _normalize_timestamp(a_entry.valid_from)
    tb = _normalize_timestamp(b_entry.valid_from)
    if ta is not None and tb is not None and ta != tb:
        return -1 if ta < tb else 1
    if a_seq != b_seq:
        return -1 if a_seq < b_seq else 1
    return 0


def _format_temporal_header(entry: MemoryEntry, arrival_seq: int) -> str:
    """Stage 3 プロンプト先頭へ付与する記録時刻・到着順ヘッダを生成する。"""
    vf = (entry.valid_from or "").strip()
    if vf:
        return f"[Recorded: {vf} | Arrival #{arrival_seq}] "
    return f"[Arrival #{arrival_seq}] "


def _with_temporal_context(
    items: Sequence[SortItem],
    id_to_entry: Dict[str, MemoryEntry],
    seq_by_id: Dict[str, int],
) -> List[SortItem]:
    """クラスタリング後の SortItem 群へ時間メタデータヘッダを付与する。"""
    out: List[SortItem] = []
    for it in items:
        entry = id_to_entry[it.item_id]
        seq = seq_by_id[it.item_id]
        header = _format_temporal_header(entry, seq)
        out.append(
            SortItem(
                item_id=it.item_id,
                title=it.title,
                preview_text=f"{header}{it.preview_text}",
                full_text=f"{header}{it.full_text}",
                metadata={"valid_from": entry.valid_from, "arrival_seq": seq},
                content_parts=it.content_parts,
            )
        )
    return out


def _resolve_entry_media(
    entry: MemoryEntry,
    min_image_long_edge_px: int = 512,
) -> Tuple[Tuple[ContentPart, ...], Optional[str]]:
    """エントリの視覚メディア ContentPart を解決する（無ければ理由を返す）。"""
    attached = tuple(p for p in entry.content_parts if p.kind != "text")
    if attached:
        return attached, None
    if not entry.media_ref:
        return (), "no_ref"
    path = Path(entry.media_ref)
    if not path.is_file():
        return (), "missing_ref"
    part, _kind, reason = _read_media_part(path, min_image_long_edge_px=min_image_long_edge_px)
    if part is None:
        return (), reason
    return (part,), None


def _state_with_media_parts(state: str, parts: Sequence[ContentPart]) -> Any:
    """テキスト state の後ろへ重複のない非テキスト ContentPart を添付する。"""
    unique: List[ContentPart] = []
    seen: set[str] = set()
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


def _entry_has_media_meta(entry: MemoryEntry) -> bool:
    """エントリがメディア参照・ハッシュ・ContentPart のいずれを持つか。"""
    return bool(entry.media_ref or entry.media_sha256 or entry.media_kind or entry.content_parts)


def _sort_cluster(
    sort_client: DecisionClient,
    items: Sequence[SortItem],
    *,
    max_api_calls: int,
    symmetric_eval: bool,
    max_workers: int,
    seed: int,
    criterion: str = _CRITERION,
    pair_prior_fn: Optional[Callable[[SortItem, SortItem], float]] = None,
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
        pair_prior_fn=pair_prior_fn,
    )
    return sorter.sort(items, criterion=criterion)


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
    stage3_temporal_mode: str = "prompt",
    temporal_prior_weight: float = 1.0,
    seed: int = 42,
    include_media: str = "false",
    capabilities: Optional["ModelCapabilities"] = None,
    min_image_long_edge_px: int = 512,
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
        stage3_temporal_mode: Stage 3 への時間メタデータ連携方式（content_only / prompt / prompt_prior / metadata_only）。
        temporal_prior_weight: prompt_prior モードでログオッズに加算する時間事前バイアスの重み（>= 0）。
        seed: 乱数シード。
        include_media: ``"false"``（既定・既存互換）、``"auto"``（multimodal Decider 連動・
            テキスト専用時は安全フォールバック）、``"true"``（強制添付）。
        capabilities: モデル能力プロファイル。``include_media="auto"`` の判定に使う。
        min_image_long_edge_px: 画像メディア解決時の長辺下限（既定 512 px）。

    Returns:
        MemoryCurationResult。
    """
    if stage3_escalation_mode not in ("always", "uncertain_only"):
        raise ValueError(f"bad stage3_escalation_mode: {stage3_escalation_mode!r}")
    if stage3_temporal_mode not in TEMPORAL_MODES:
        raise ValueError(f"bad stage3_temporal_mode: {stage3_temporal_mode!r}")
    if include_media not in INCLUDE_MEDIA_MODES:
        raise ValueError(f"bad include_media: {include_media!r}. Choose from auto/true/false.")
    if temporal_prior_weight < 0.0:
        raise ValueError(f"temporal_prior_weight must be >= 0: {temporal_prior_weight!r}")

    # メディア添付モードの決定（テキスト専用モデルは安全側へフォールバック）
    if include_media == "false":
        media_enabled = False
        media_mode = "disabled"
    elif include_media == "auto":
        media_enabled = bool(capabilities is not None and capabilities.is_multimodal)
        media_mode = "native_visual" if media_enabled else "text_only_fallback"
    else:  # include_media == "true"
        if capabilities is not None and not capabilities.is_multimodal:
            media_enabled = False
            media_mode = "text_only_fallback"
        else:
            media_enabled = True
            media_mode = "native_visual"

    media_parts_by_id: Dict[str, Tuple[ContentPart, ...]] = {}
    media_loaded = 0
    skipped_media = 0
    skipped_low_resolution = 0
    media_duplicates = 0
    compressed_continuous_frames = 0
    effective_sha_by_id: Dict[str, str] = {}
    for e in entries:
        if not _entry_has_media_meta(e):
            continue
        if media_enabled:
            parts, reason = _resolve_entry_media(e, min_image_long_edge_px=min_image_long_edge_px)
            if parts:
                media_parts_by_id[e.id] = parts
                media_loaded += 1
                if not e.media_sha256:
                    data0 = parts[0].data or b""
                    if data0:
                        effective_sha_by_id[e.id] = hashlib.sha256(data0).hexdigest()
            else:
                skipped_media += 1
                if reason == "low_resolution":
                    skipped_low_resolution += 1
        else:
            skipped_media += 1
        if e.media_sha256 and e.id not in effective_sha_by_id:
            effective_sha_by_id[e.id] = e.media_sha256

    seq_by_id: Dict[str, int] = {e.id: idx + 1 for idx, e in enumerate(entries)}

    decisions: List[ManifestDecision] = []
    reasons: Dict[str, str] = {}
    api_stage2 = 0
    api_stage3_local = 0
    api_escalated = 0

    def used_local() -> int:
        return api_stage2 + api_stage3_local

    # Stage 0: 空・テキスト/メディア完全重複・連続同一フレーム圧縮
    seen: Dict[str, str] = {}
    seen_media: Dict[str, str] = {}
    body_by_id: Dict[str, str] = {}
    passed: List[MemoryEntry] = []
    excluded = 0
    prev_media_sha: Optional[str] = None
    for e in entries:
        body = (e.text or "").strip()
        has_media = (e.id in media_parts_by_id) or _entry_has_media_meta(e)
        if not body and has_media:
            body = f"[{e.media_kind or 'media'}] {e.id}"
        body_by_id[e.id] = body
        effective_sha = effective_sha_by_id.get(e.id, e.media_sha256 or "")
        if not effective_sha and e.id in media_parts_by_id:
            data0 = media_parts_by_id[e.id][0].data or b""
            if data0:
                effective_sha = hashlib.sha256(data0).hexdigest()
                effective_sha_by_id[e.id] = effective_sha

        if len(body) < 10 and not has_media:
            decisions.append(ManifestDecision(e.id, "exclude", reason="blank or too short"))
            reasons[e.id] = "Stage 0: 空または短すぎる"
            excluded += 1
            prev_media_sha = None
            continue
        if effective_sha and prev_media_sha == effective_sha:
            decisions.append(ManifestDecision(e.id, "exclude", reason="consecutive duplicate frame"))
            reasons[e.id] = "Stage 0: 連続同一フレーム圧縮（直前と同一メディア）"
            excluded += 1
            compressed_continuous_frames += 1
            continue
        if effective_sha and effective_sha in seen_media:
            decisions.append(
                ManifestDecision(e.id, "exclude", reason=f"exact media duplicate of {seen_media[effective_sha]}")
            )
            reasons[e.id] = f"Stage 0: メディア完全重複（元: {seen_media[effective_sha]}）"
            excluded += 1
            media_duplicates += 1
            prev_media_sha = None
            continue
        digest_source = body + (("|" + effective_sha) if effective_sha else "")
        digest = hashlib.sha256(digest_source.encode("utf-8")).hexdigest()
        if digest in seen:
            decisions.append(ManifestDecision(e.id, "exclude", reason=f"exact duplicate of {seen[digest]}"))
            reasons[e.id] = f"Stage 0: 完全重複（元: {seen[digest]}）"
            excluded += 1
            prev_media_sha = None
            continue
        seen[digest] = e.id
        if effective_sha:
            seen_media[effective_sha] = e.id
        passed.append(e)
        prev_media_sha = effective_sha or None

    # Stage 2: 価値・機密ゲート（ローカル・任意で視覚 ContentPart 添付）
    kept: List[MemoryEntry] = []
    bs = min(10, max(1, batch_size))
    for start in range(0, len(passed), bs):
        batch = passed[start : start + bs]
        if used_local() >= max_api_calls:
            kept.extend(batch)
            continue
        lines = "\n".join(
            f"- Doc {i} ({e.id}): {body_by_id.get(e.id, e.text)[:260]}" for i, e in enumerate(batch)
        )
        state = f"Task: Memory curation.\nPolicy: {policy}\nDocuments:\n{lines}"
        batch_parts: List[ContentPart] = [
            part for e in batch for part in media_parts_by_id.get(e.id, ())
        ]
        state_input: Any = _state_with_media_parts(state, batch_parts) if batch_parts else state
        questions: Dict[str, Dict[str, Any]] = {
            f"keep_{i}": {
                "type": "noul",
                "instructions": (
                    f"Under the Policy, should Doc {i} ({e.id}) be KEPT in long-term memory "
                    "(not junk, blank template, personal note, or strictly confidential record)?"
                ),
            }
            for i, e in enumerate(batch)
        }
        resp = client.decide(state=state_input, questions=questions)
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
    items = [
        SortItem(
            item_id=e.id,
            title=e.id,
            preview_text=body_by_id.get(e.id, e.text),
            full_text=body_by_id.get(e.id, e.text),
            content_parts=media_parts_by_id.get(e.id, ()),
        )
        for e in kept
    ]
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

    # Stage 3: 最新版の特定（ハイブリッド境界 M-06 + 時間メタデータ連携）
    escalated_clusters = 0
    stage3_criterion = _CRITERION if stage3_temporal_mode == "content_only" else _CRITERION_TEMPORAL
    pair_prior_fn: Optional[Callable[[SortItem, SortItem], float]] = None
    if stage3_temporal_mode == "prompt_prior" and temporal_prior_weight > 0.0:

        def _temporal_prior(a: SortItem, b: SortItem) -> float:
            cmp_val = _temporal_compare(
                id_to_entry[a.item_id],
                seq_by_id[a.item_id],
                id_to_entry[b.item_id],
                seq_by_id[b.item_id],
            )
            # cmp_val < 0 なら a が古い (a BEFORE b) → 正のログオッズ事前バイアス
            return float(-cmp_val) * temporal_prior_weight

        pair_prior_fn = _temporal_prior

    for group in clusters:
        group_entries = [id_to_entry[it.item_id] for it in group]
        if len(group_entries) == 1:
            decisions.append(ManifestDecision(group_entries[0].id, "keep", reason="single active entry"))
            reasons[group_entries[0].id] = "唯一の有効な記憶"
            continue
        if stage3_temporal_mode == "metadata_only":
            def _cmp_entries(a: MemoryEntry, b: MemoryEntry) -> int:
                return _temporal_compare(a, seq_by_id[a.id], b, seq_by_id[b.id])

            ordered_entries = sorted(group_entries, key=cmp_to_key(_cmp_entries))
            ordered = [e.id for e in ordered_entries]
        else:
            stage3_group = (
                group
                if stage3_temporal_mode == "content_only"
                else _with_temporal_context(group, id_to_entry, seq_by_id)
            )
            budget = max(1, max_api_calls - used_local() - api_escalated)
            plan = _sort_cluster(
                client, stage3_group, max_api_calls=budget, symmetric_eval=symmetric_eval,
                max_workers=stage3_max_workers, seed=seed,
                criterion=stage3_criterion, pair_prior_fn=pair_prior_fn,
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
                        stage3_client, stage3_group, max_api_calls=budget2, symmetric_eval=symmetric_eval,
                        max_workers=stage3_max_workers, seed=seed,
                        criterion=stage3_criterion, pair_prior_fn=pair_prior_fn,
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
                    if stage3_temporal_mode == "content_only":
                        a_text = a_entry.text[:400]
                        b_text = b_entry.text[:400]
                    else:
                        a_text = f"{_format_temporal_header(a_entry, seq_by_id[a_id])}{a_entry.text[:360]}"
                        b_text = f"{_format_temporal_header(b_entry, seq_by_id[b_id])}{b_entry.text[:360]}"
                    state = f"Memory A: {a_text}\nMemory B: {b_text}"
                    pair_parts = [
                        *media_parts_by_id.get(a_id, ()),
                        *media_parts_by_id.get(b_id, ()),
                    ]
                    state = _state_with_media_parts(state, pair_parts) if pair_parts else state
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
                            "criteria": {"A": a_text[:200], "B": b_text[:200]},
                        },
                    }
                    resp = client.decide(state=state, questions=questions)
                    api_stage3_local += 1
                    asked += 1
                    p = _extract_noul(resp.answers.get("contradict", {}))
                    is_conflict = p >= contradiction_threshold
                    newer_ans = resp.answers.get("newer", {})
                    newer = str(newer_ans.get("choice", "")) if isinstance(newer_ans, dict) else ""
                    if stage3_temporal_mode == "metadata_only" or newer not in ("A", "B"):
                        cmp_ab = _temporal_compare(a_entry, seq_by_id[a_id], b_entry, seq_by_id[b_id])
                        newer = "A" if cmp_ab > 0 else "B"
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
        "stage3_temporal_mode": stage3_temporal_mode,
        "temporal_prior_weight": temporal_prior_weight if stage3_temporal_mode == "prompt_prior" else 0.0,
        "reduction_ratio": round(reduction, 4),
        "implicit_contradiction_candidates": len(implicit),
        "contradiction_checks": len(contradiction_records),
        "contradictions_confirmed": confirmed,
        "contradictions_rejected": rejected,
        "include_media": include_media,
        "media_mode": media_mode,
        "media_loaded": media_loaded,
        "skipped_media": skipped_media,
        "skipped_low_resolution": skipped_low_resolution,
        "media_duplicates": media_duplicates,
        "compressed_continuous_frames": compressed_continuous_frames,
    }
    return MemoryCurationResult(
        manifest=MemoryManifest(revision=0, decisions=decisions),
        stats=stats,
        reasons=reasons,
        implicit_contradiction_candidates=implicit,
        contradiction_records=contradiction_records,
    )
