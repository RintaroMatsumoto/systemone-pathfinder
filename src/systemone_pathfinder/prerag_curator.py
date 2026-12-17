"""Zero-Manifest Pre-RAG キュレーションモジュール（外部依存ゼロ）。

社内ファイル群を RAG (Vector DB) へ登録する前段階（Pre-Retrieval）で、
以下の 3 段階パイプラインを非破壊（物理削除なし）で実行する：

- Stage 0（決定論フィルタ）: 空ファイル・SHA-256 完全一致重複をコスト 0 で除外。
- Stage 2（デシジョン仕訳）: 親文書単位の並列 `noul` でノイズ・白紙・機密文書を除外。
- Stage 3（教師なしクラスタリング ＋ デシジョンソート）:
  本文の文字 bi-gram TF-IDF コサイン類似度で改訂・ニア重複クラスタを自動形成し、
  クラスタ内で `DecisionSorter` により真の最新版（Canonical Version）を特定。
  旧版は削除せず監査用に `archive_stale` + `superseded_by` タグを付与する。
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from .client import ContentPart, DecisionClient, StateInput
from .decision_sort import DecisionSorter, SortItem, SortPlan

logger = logging.getLogger(__name__)

CurationStatus = Literal["keep_latest", "archive_stale", "exclude_noise", "exclude_exact_duplicate"]


@dataclass(frozen=True)
class CurationDecision:
    """単一文書に対する Pre-RAG キュレーション判定結果。"""

    item_id: str
    title: str
    status: CurationStatus
    keep_prob: float
    cluster_id: Optional[str] = None
    superseded_by: Optional[str] = None
    reason: str = ""


@dataclass
class CurationPlan:
    """RAG DB 構築用の非破壊キュレーションマニフェスト（Layer 2 契約準拠）。"""

    decisions: List[CurationDecision]
    total_input_docs: int
    kept_latest_count: int
    archived_stale_count: int
    excluded_noise_count: int
    excluded_duplicate_count: int
    cluster_count: int
    api_calls: int
    total_latency_ms: float
    total_input_tokens: int
    total_output_tokens: int
    policy_summary: str = ""
    # --- v0.3.2: Stage 2 / Stage 3 分離テレメトリ（既定値付き・後方互換） ---
    stage2_api_calls: int = 0
    stage3_local_api_calls: int = 0
    stage3_escalated_api_calls: int = 0
    stage3_escalated_clusters: int = 0
    stage2_latency_ms: float = 0.0
    stage3_latency_ms: float = 0.0
    stage2_input_tokens: int = 0
    stage3_input_tokens: int = 0
    hybrid_mode: bool = False
    stage3_escalation_mode: str = "single"

    def to_dict(self) -> Dict[str, Any]:
        """Layer 2 UI / MCP / RAG ETL 向けのわかりやすい JSON 辞書を返す。"""
        reduction_pct = (
            (1.0 - self.kept_latest_count / self.total_input_docs) * 100.0
            if self.total_input_docs > 0
            else 0.0
        )
        hybrid_note = ""
        if self.hybrid_mode:
            hybrid_note = (
                f" ハイブリッド内訳: Stage 2 ローカル {self.stage2_api_calls} 回"
                "（機密・ノイズの外部送信ゼロ）"
                f" ＋ Stage 3 上位モデル {self.stage3_escalated_clusters} クラスタ"
                f"（ローカル {self.stage3_local_api_calls} 回 / 上位 {self.stage3_escalated_api_calls} 回）。"
            )
        return {
            "schema_version": "1.0",
            "task_type": "prerag_curation",
            "policy_summary": self.policy_summary,
            "ux_summary": (
                f"全 {self.total_input_docs} 件を点検し、RAG 登録推奨（最新版）を {self.kept_latest_count} 件に厳選しました"
                f"（{reduction_pct:.1f}% 削減: 旧版 {self.archived_stale_count} 件 / ノイズ・機密 {self.excluded_noise_count} 件 / 完全重複 {self.excluded_duplicate_count} 件）。"
                "元のファイルは一切削除していません。"
                + hybrid_note
            ),
            "next_step_hint": (
                "status == 'keep_latest' のファイルだけを Vector DB へ登録し、"
                "'archive_stale' には is_active=false メタデータを付けて検索対象外にしてください。"
            ),
            "stats": {
                "total_input_docs": self.total_input_docs,
                "kept_latest": self.kept_latest_count,
                "archived_stale": self.archived_stale_count,
                "excluded_noise": self.excluded_noise_count,
                "excluded_duplicate": self.excluded_duplicate_count,
                "reduction_ratio": round(1.0 - self.kept_latest_count / max(1, self.total_input_docs), 4),
                "cluster_count": self.cluster_count,
                "api_calls": self.api_calls,
                "total_latency_ms": round(self.total_latency_ms, 1),
                "total_input_tokens": self.total_input_tokens,
                "total_output_tokens": self.total_output_tokens,
                "stage2_api_calls": self.stage2_api_calls,
                "stage3_local_api_calls": self.stage3_local_api_calls,
                "stage3_escalated_api_calls": self.stage3_escalated_api_calls,
                "stage3_escalated_clusters": self.stage3_escalated_clusters,
                "stage2_latency_ms": round(self.stage2_latency_ms, 1),
                "stage3_latency_ms": round(self.stage3_latency_ms, 1),
                "stage2_input_tokens": self.stage2_input_tokens,
                "stage3_input_tokens": self.stage3_input_tokens,
                "hybrid_mode": self.hybrid_mode,
                "stage3_escalation_mode": self.stage3_escalation_mode,
            },
            "manifest": [
                {
                    "item_id": d.item_id,
                    "title": d.title,
                    "status": d.status,
                    "is_active": d.status == "keep_latest",
                    "keep_prob": round(d.keep_prob, 4),
                    "cluster_id": d.cluster_id,
                    "superseded_by": d.superseded_by,
                    "reason": d.reason,
                }
                for d in self.decisions
            ],
        }


def _char_bigrams(text: str) -> List[str]:
    """日本語・英語両対応の文字 bi-gram＋英数字トークナイザ。"""
    cleaned = re.sub(r"[\s\n\r\t、。・「」（）()\[\]:：/／,.\-_]+", "", text.lower())
    toks = [cleaned[i : i + 2] for i in range(max(0, len(cleaned) - 1))]
    toks.extend(re.findall(r"[a-z0-9]{2,}", text.lower()))
    return toks


_VERSION_SUFFIX_RE = re.compile(r"(?:[\s_\-]*(?:v\d+|rev\.?\d+|r\d+|old|draft|final|最新|旧版|改訂\d*))+$", re.IGNORECASE)


def visual_revision_group_key(item: SortItem) -> str:
    """視覚添付アイテムの改訂クラスタキー（明示 visual_group 優先、無ければ版表記を除いた題名）。"""
    explicit = str(item.metadata.get("visual_group", "") or "").strip().lower()
    if explicit:
        return explicit
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", item.title.strip().lower())
    stem = _VERSION_SUFFIX_RE.sub("", stem)
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", stem)
    return stem or item.item_id.lower()


def cluster_items_with_media(items: Sequence[SortItem], sim_threshold: float = 0.28) -> List[List[SortItem]]:
    """テキストは bi-gram 類似度、視覚添付は改訂グループキーで教師なしクラスタリングする。"""
    video = [it for it in items if it.has_media]
    text = [it for it in items if not it.has_media]
    groups: List[List[SortItem]] = []
    if video:
        grouped: Dict[str, List[SortItem]] = {}
        for it in video:
            grouped.setdefault(visual_revision_group_key(it), []).append(it)
        groups.extend(grouped.values())
    if text:
        groups.extend(cluster_items_unsupervised(text, sim_threshold=sim_threshold))
    return groups


def cluster_items_unsupervised(
    items: Sequence[SortItem],
    sim_threshold: float = 0.28,
) -> List[List[SortItem]]:
    """正解ラベルを一切使わず、本文の文字 bi-gram TF-IDF コサイン類似度で自動クラスタリングする。"""
    n = len(items)
    if n == 0:
        return []

    tok_lists = [_char_bigrams(it.full_text or it.preview_text) for it in items]
    df: Counter[str] = Counter()
    for toks in tok_lists:
        df.update(set(toks))
    idf = {tok: math.log((n + 1.0) / (cnt + 1.0)) + 1.0 for tok, cnt in df.items()}

    vecs: List[Dict[str, float]] = []
    norms: List[float] = []
    for toks in tok_lists:
        tf = Counter(toks)
        v = {tok: cnt * idf[tok] for tok, cnt in tf.items()}
        vecs.append(v)
        norms.append(math.sqrt(sum(x * x for x in v.values())))

    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n):
        if norms[i] <= 1e-12:
            continue
        vi = vecs[i]
        for j in range(i + 1, n):
            if norms[j] <= 1e-12:
                continue
            vj = vecs[j]
            small, large = (vi, vj) if len(vi) <= len(vj) else (vj, vi)
            dot = sum(val * large.get(k, 0.0) for k, val in small.items())
            if dot / (norms[i] * norms[j]) >= sim_threshold:
                union(i, j)

    grouped: Dict[int, List[SortItem]] = defaultdict(list)
    for idx, it in enumerate(items):
        grouped[find(idx)].append(it)
    return list(grouped.values())


class PreRAGCurator:
    """社内資料から高純度 RAG DB 構築用マニフェストを生成する非破壊キュレーター。"""

    def __init__(
        self,
        client: DecisionClient,
        keep_threshold: float = 0.55,
        cluster_sim_threshold: float = 0.28,
        batch_size: int = 10,
        max_api_calls: int = 300,
        seed: int = 42,
        stage3_client: Optional[DecisionClient] = None,
        stage3_escalation_mode: Literal["always", "uncertain_only"] = "always",
        stage3_symmetric_eval: bool = False,
        stage3_max_workers: int = 1,
        stage3_max_api_calls: Optional[int] = None,
        stage3_criterion: Optional[str] = None,
        escalation_curl_threshold: float = 0.15,
        escalation_score_margin: float = 0.5,
    ) -> None:
        if stage3_escalation_mode not in ("always", "uncertain_only"):
            raise ValueError(
                f"Unsupported stage3_escalation_mode={stage3_escalation_mode!r}. "
                "Choose from: always, uncertain_only"
            )
        self._client = client
        self._keep_threshold = keep_threshold
        self._cluster_sim_threshold = cluster_sim_threshold
        self._batch_size = min(10, max(1, batch_size))
        self._max_api_calls = max_api_calls
        self._seed = seed
        # --- v0.3.2 Hybrid Pre-RAG (Issue #10) ---
        self._stage3_client = stage3_client
        self._stage3_escalation_mode = stage3_escalation_mode
        self._stage3_symmetric_eval = stage3_symmetric_eval
        self._stage3_max_workers = stage3_max_workers
        self._stage3_max_api_calls = stage3_max_api_calls
        self._stage3_criterion = stage3_criterion
        self._escalation_curl_threshold = escalation_curl_threshold
        self._escalation_score_margin = escalation_score_margin

    def _sort_group(
        self,
        group: Sequence[SortItem],
        sort_client: DecisionClient,
        symmetric_eval: bool,
        budget: int,
        criterion: str,
    ) -> SortPlan:
        """指定クライアントでクラスタ内を「旧版→最新版」にソートする内部ヘルパ。"""
        sorter = DecisionSorter(
            client=sort_client,
            max_api_calls=max(1, budget),
            leaf_size=8,
            num_pivots=5,
            adaptive_stage2_ratio=3.0,
            seed=self._seed,
            symmetric_eval=symmetric_eval,
            max_workers=self._stage3_max_workers,
        )
        return sorter.sort(group, criterion=criterion)

    def curate(
        self,
        items: Sequence[SortItem],
        policy: str = (
            "Accept official corporate policies, technical specs, guides, or operational rules "
            "(including drafts/revisions). Reject personal memos, junk/blank templates, office chores, "
            "and strictly confidential HR/M&A/medical records."
        ),
    ) -> CurationPlan:
        """Stage 0（完全重複・空除外）→ Stage 2（並列 noul 価値/機密フィルタ）→ Stage 3（最新版特定）を実行。"""
        t0 = time.perf_counter()
        api_calls = 0
        total_in_tok = 0
        total_out_tok = 0
        decisions: List[CurationDecision] = []

        # Stage 0: 空ファイルおよび SHA-256 完全一致重複の決定論的除外
        seen_hashes: Dict[str, str] = {}
        stage0_passed: List[SortItem] = []
        dup_count = 0
        noise_count = 0

        for it in items:
            raw_body = (it.full_text or it.preview_text).strip()
            media = [p for p in it.content_parts if p.kind != "text"]
            if len(raw_body) < 10 and not media:
                noise_count += 1
                decisions.append(
                    CurationDecision(
                        item_id=it.item_id,
                        title=it.title,
                        status="exclude_noise",
                        keep_prob=0.0,
                        reason="中身がほぼ空のため除外しました（Stage 0 自動フィルタ）",
                    )
                )
                continue
            hash_parts = [raw_body.encode("utf-8")]
            for part in media:
                hash_parts.append(part.kind.encode("utf-8"))
                hash_parts.append(hashlib.sha256(part.data or b"").digest())
            digest = hashlib.sha256(b"|".join(hash_parts)).hexdigest()
            if digest in seen_hashes:
                dup_count += 1
                decisions.append(
                    CurationDecision(
                        item_id=it.item_id,
                        title=it.title,
                        status="exclude_exact_duplicate",
                        keep_prob=0.0,
                        superseded_by=seen_hashes[digest],
                        reason=f"内容が完全一致する重複ファイルのため除外しました（重複元: {seen_hashes[digest]}）",
                    )
                )
                continue
            seen_hashes[digest] = it.item_id
            stage0_passed.append(it)

        # Stage 2: 親文書単位の並列 noul による価値・機密ゲート
        # v0.6.0: 視覚添付アイテムは 1 件ずつ ContentPart を添付してネイティブ評価する。
        stage2_t0 = time.perf_counter()
        kept_stage2: List[Tuple[SortItem, float]] = []
        work_units: List[List[SortItem]] = []
        text_buffer: List[SortItem] = []
        for it in stage0_passed:
            if it.has_media:
                if text_buffer:
                    work_units.append(text_buffer)
                    text_buffer = []
                work_units.append([it])
            else:
                text_buffer.append(it)
                if len(text_buffer) >= self._batch_size:
                    work_units.append(text_buffer)
                    text_buffer = []
        if text_buffer:
            work_units.append(text_buffer)

        for batch in work_units:
            if api_calls >= self._max_api_calls:
                for it in batch:
                    kept_stage2.append((it, 0.5))
                continue
            lines = "\n".join(
                f"- Doc {i} ({it.title}): {it.preview_text[:260]}"
                for i, it in enumerate(batch)
            )
            state = f"Task: Pre-RAG Curation.\nPolicy: {policy}\nDocuments:\n{lines}"
            questions = {
                f"keep_{i}": {
                    "type": "noul",
                    "instructions": (
                        f"Under the Policy, should Doc {i} ({it.title}) be KEPT for a shared corporate RAG DB "
                        "(not junk, blank template, personal note, or strictly confidential record)?"
                    ),
                }
                for i, it in enumerate(batch)
            }
            media_parts: List[ContentPart] = []
            for it in batch:
                media_parts.extend(p for p in it.content_parts if p.kind != "text")
            state_input: StateInput = [ContentPart.text_part(state), *media_parts] if media_parts else state
            resp = self._client.decide(state=state_input, questions=questions)
            api_calls += 1
            total_in_tok += resp.input_tokens
            total_out_tok += resp.output_tokens

            for i, it in enumerate(batch):
                ans = resp.answers.get(f"keep_{i}", {})
                p = float(ans.get("noul", ans.get("probability", ans.get("confidence", 0.5))) or 0.5)
                if p >= self._keep_threshold:
                    kept_stage2.append((it, p))
                else:
                    noise_count += 1
                    decisions.append(
                        CurationDecision(
                            item_id=it.item_id,
                            title=it.title,
                            status="exclude_noise",
                            keep_prob=p,
                            reason="RAG 対象外（ノイズ・個人メモ・機密情報等）と判定されました",
                        )
                    )

        # Stage 3: 教師なしクラスタリング ＋ クラスタ内 DecisionSorter による最新版特定
        # v0.3.2 (Issue #10): stage3_client があればハイブリッド（Stage 2 はローカルで機密除外、
        # Stage 3 は上位モデルで最新版判定）。Stage 3 の予算は Stage 2 と独立に管理する。
        stage2_latency_ms = (time.perf_counter() - stage2_t0) * 1000.0
        stage2_api_calls = api_calls
        stage2_in_tok = total_in_tok

        keep_prob_map = {it.item_id: p for it, p in kept_stage2}
        clusters = cluster_items_with_media(
            [it for it, _ in kept_stage2],
            sim_threshold=self._cluster_sim_threshold,
        )
        kept_latest_count = 0
        archived_stale_count = 0
        stage3_local_calls = 0
        stage3_escalated_calls = 0
        stage3_escalated_clusters = 0
        stage3_in_tok = 0
        stage3_out_tok = 0
        stage3_budget = (
            self._stage3_max_api_calls if self._stage3_max_api_calls is not None else self._max_api_calls
        )
        effective_mode = "single" if self._stage3_client is None else self._stage3_escalation_mode
        criterion_text = (
            self._stage3_criterion
            or "Sort from OLDER/DRAFT/SUPERSEDED version to NEWEST/REVISED/CURRENT canonical version."
        )
        stage3_t0 = time.perf_counter()
        logger.info(
            "Stage 3 start: %d clusters (hybrid=%s, mode=%s)",
            len(clusters),
            self._stage3_client is not None,
            effective_mode,
        )

        for c_idx, group in enumerate(clusters):
            cid = f"cluster_{c_idx + 1:02d}"
            if len(group) == 1:
                only = group[0]
                kept_latest_count += 1
                decisions.append(
                    CurationDecision(
                        item_id=only.item_id,
                        title=only.title,
                        status="keep_latest",
                        keep_prob=keep_prob_map[only.item_id],
                        cluster_id=cid,
                        reason="重複・改訂版のない有効文書（RAG 登録推奨）",
                    )
                )
                continue

            used = stage3_local_calls + stage3_escalated_calls
            rem_budget = max(0, stage3_budget - used)
            if rem_budget <= 0:
                logger.warning(
                    "Stage 3 の API 予算(%d)を使い切ったため、%s は先頭候補を最新版としてフォールバックします",
                    stage3_budget,
                    cid,
                )
                latest_id = group[0].item_id
                for it in group:
                    is_latest = it.item_id == latest_id
                    decisions.append(
                        CurationDecision(
                            item_id=it.item_id,
                            title=it.title,
                            status="keep_latest" if is_latest else "archive_stale",
                            keep_prob=keep_prob_map[it.item_id],
                            cluster_id=cid,
                            superseded_by=None if is_latest else latest_id,
                            reason="Stage 3 予算超過のため先頭候補を最新版としてフォールバック（要再確認）",
                        )
                    )
                kept_latest_count += 1
                archived_stale_count += len(group) - 1
                continue

            note = ""
            if self._stage3_client is None:
                plan = self._sort_group(group, self._client, self._stage3_symmetric_eval, rem_budget, criterion_text)
                stage3_local_calls += plan.api_calls
                stage3_in_tok += plan.total_input_tokens
                stage3_out_tok += plan.total_output_tokens
            elif self._stage3_escalation_mode == "always":
                plan = self._sort_group(group, self._stage3_client, self._stage3_symmetric_eval, rem_budget, criterion_text)
                stage3_escalated_calls += plan.api_calls
                stage3_escalated_clusters += 1
                stage3_in_tok += plan.total_input_tokens
                stage3_out_tok += plan.total_output_tokens
                note = "（上位モデルで判定）"
            else:
                local_plan = self._sort_group(group, self._client, False, rem_budget, criterion_text)
                stage3_local_calls += local_plan.api_calls
                stage3_in_tok += local_plan.total_input_tokens
                stage3_out_tok += local_plan.total_output_tokens
                oids = local_plan.ordered_ids
                margin = (
                    abs(local_plan.scores[oids[-2]] - local_plan.scores[oids[-1]])
                    if len(oids) >= 2
                    else 1.0
                )
                should_escalate = (
                    bool(local_plan.ambiguous_pairs)
                    or local_plan.curl_ratio > self._escalation_curl_threshold
                    or margin < self._escalation_score_margin
                )
                rem2 = max(0, stage3_budget - (stage3_local_calls + stage3_escalated_calls))
                if should_escalate and rem2 > 0:
                    plan = self._sort_group(group, self._stage3_client, self._stage3_symmetric_eval, rem2, criterion_text)
                    stage3_escalated_calls += plan.api_calls
                    stage3_escalated_clusters += 1
                    stage3_in_tok += plan.total_input_tokens
                    stage3_out_tok += plan.total_output_tokens
                    note = "（ローカル判定が不確実 → 上位モデルで再判定）"
                else:
                    plan = local_plan
                    note = "（ローカル判定で確定）"

            latest_id = plan.ordered_ids[-1]
            latest_title = next(it.title for it in group if it.item_id == latest_id)
            for it in group:
                if it.item_id == latest_id:
                    kept_latest_count += 1
                    decisions.append(
                        CurationDecision(
                            item_id=it.item_id,
                            title=it.title,
                            status="keep_latest",
                            keep_prob=keep_prob_map[it.item_id],
                            cluster_id=cid,
                            reason=f"類似・改訂版 {len(group)} 件の中で最新版と判定（RAG 登録推奨）{note}",
                        )
                    )
                else:
                    archived_stale_count += 1
                    decisions.append(
                        CurationDecision(
                            item_id=it.item_id,
                            title=it.title,
                            status="archive_stale",
                            keep_prob=keep_prob_map[it.item_id],
                            cluster_id=cid,
                            superseded_by=latest_id,
                            reason=f"より新しい改訂版（{latest_title}）があるため旧版扱い（検索除外推奨）{note}",
                        )
                    )

        api_calls += stage3_local_calls + stage3_escalated_calls
        total_in_tok += stage3_in_tok
        total_out_tok += stage3_out_tok
        stage3_latency_ms = (time.perf_counter() - stage3_t0) * 1000.0
        logger.info(
            "Stage 3 done: %d clusters, local=%d calls, escalated=%d calls / %d clusters, %.0f ms",
            len(clusters),
            stage3_local_calls,
            stage3_escalated_calls,
            stage3_escalated_clusters,
            stage3_latency_ms,
        )

        total_ms = (time.perf_counter() - t0) * 1000.0
        return CurationPlan(
            decisions=decisions,
            total_input_docs=len(items),
            kept_latest_count=kept_latest_count,
            archived_stale_count=archived_stale_count,
            excluded_noise_count=noise_count,
            excluded_duplicate_count=dup_count,
            cluster_count=len(clusters),
            api_calls=api_calls,
            total_latency_ms=total_ms,
            total_input_tokens=total_in_tok,
            total_output_tokens=total_out_tok,
            policy_summary=policy,
            stage2_api_calls=stage2_api_calls,
            stage3_local_api_calls=stage3_local_calls,
            stage3_escalated_api_calls=stage3_escalated_calls,
            stage3_escalated_clusters=stage3_escalated_clusters,
            stage2_latency_ms=stage2_latency_ms,
            stage3_latency_ms=stage3_latency_ms,
            stage2_input_tokens=stage2_in_tok,
            stage3_input_tokens=stage3_in_tok,
            hybrid_mode=self._stage3_client is not None,
            stage3_escalation_mode=effective_mode,
        )
