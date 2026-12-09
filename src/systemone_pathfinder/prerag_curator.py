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
import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from .client import DecisionClient
from .decision_sort import DecisionSorter, SortItem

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

    def to_dict(self) -> Dict[str, Any]:
        """Layer 2 UI / MCP / RAG ETL 向けのわかりやすい JSON 辞書を返す。"""
        reduction_pct = (
            (1.0 - self.kept_latest_count / self.total_input_docs) * 100.0
            if self.total_input_docs > 0
            else 0.0
        )
        return {
            "schema_version": "1.0",
            "task_type": "prerag_curation",
            "policy_summary": self.policy_summary,
            "ux_summary": (
                f"全 {self.total_input_docs} 件を点検し、RAG 登録推奨（最新版）を {self.kept_latest_count} 件に厳選しました"
                f"（{reduction_pct:.1f}% 削減: 旧版 {self.archived_stale_count} 件 / ノイズ・機密 {self.excluded_noise_count} 件 / 完全重複 {self.excluded_duplicate_count} 件）。"
                "元のファイルは一切削除していません。"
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
    ) -> None:
        self._client = client
        self._keep_threshold = keep_threshold
        self._cluster_sim_threshold = cluster_sim_threshold
        self._batch_size = min(10, max(1, batch_size))
        self._max_api_calls = max_api_calls
        self._seed = seed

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
            if len(raw_body) < 10:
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
            digest = hashlib.sha256(raw_body.encode("utf-8")).hexdigest()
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
        kept_stage2: List[Tuple[SortItem, float]] = []
        for start in range(0, len(stage0_passed), self._batch_size):
            batch = stage0_passed[start : start + self._batch_size]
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
            resp = self._client.decide(state=state, questions=questions)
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
        keep_prob_map = {it.item_id: p for it, p in kept_stage2}
        clusters = cluster_items_unsupervised(
            [it for it, _ in kept_stage2],
            sim_threshold=self._cluster_sim_threshold,
        )
        kept_latest_count = 0
        archived_stale_count = 0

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

            rem_budget = max(1, self._max_api_calls - api_calls)
            sorter = DecisionSorter(
                client=self._client,
                max_api_calls=rem_budget,
                leaf_size=8,
                num_pivots=5,
                adaptive_stage2_ratio=3.0,
                seed=self._seed,
            )
            plan = sorter.sort(
                group,
                criterion="Sort from OLDER/DRAFT/SUPERSEDED version to NEWEST/REVISED/CURRENT canonical version.",
            )
            api_calls += plan.api_calls
            total_in_tok += plan.total_input_tokens
            total_out_tok += plan.total_output_tokens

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
                            reason=f"類似・改訂版 {len(group)} 件の中で最新版と判定（RAG 登録推奨）",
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
                            reason=f"より新しい改訂版（{latest_title}）があるため旧版扱い（検索除外推奨）",
                        )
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
        )
