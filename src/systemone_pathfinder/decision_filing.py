"""System 1 デシジョンモデルを用いた階層デシジョン仕訳（Open-Set Filing）モジュール。

主な機能:
- 0ms オンデマンド FolderView 生成（View A: フォルダ名のみ / View B: 配下ファイル名+見出し要約）
- フォルダ名匿名化モード（H_F2 検証用: dir_001 等へ変換）
- 二層 Open-Set 仕訳:
  - Layer A: 既存 Pathfinder (scoring_mode="normalized") による相対ルーティング
  - Layer B: 絶対 noul + ロジット温度補正 + Beta SPRT による帰属検証・Open-Set 棄却
- 連続仕訳ドリフト防止のための動的 FolderView キャッシュ更新（メモリ内 FIFO）
- Dry-run 設計（shutil.move / os.rename は一切行わず FilingPlan を返す）
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Set, Tuple

from .calibration import apply_binary_temperature_scaling, clip_prob
from .client import ContentPart, DecisionClient, StateInput
from .decision_sort import SortItem
from .sprt import SPRTMonitor, SPRTStatus
from .tree_search import DEFAULT_SKIP_DIRS, Pathfinder, TreeNode

logger = logging.getLogger(__name__)

FilingDecisionType = Literal["assign", "reject_open_set", "ambiguous"]
FolderViewMode = Literal["view_a_name_only", "view_b_folder_summary"]


@dataclass(frozen=True)
class FolderView:
    """フォルダの 0ms オンデマンド表現。"""

    folder_id: str
    folder_name: str
    sample_filenames: Tuple[str, ...]
    sample_headings: Tuple[str, ...]
    view_mode: FolderViewMode


@dataclass(frozen=True)
class FilingAction:
    """単一アイテムに対する Dry-run 仕訳アクション。"""

    source_id: str
    decision: FilingDecisionType
    target_folder_id: Optional[str]
    routing_prob: float
    membership_prob: float
    sprt_status: str
    routing_path: Tuple[str, ...]
    candidate_folder_ids: Tuple[str, ...] = ()


@dataclass
class FilingPlan:
    """デシジョン仕訳全体の実行計画（Layer 1 -> Layer 2 契約）。"""

    actions: List[FilingAction]
    api_calls: int
    total_latency_ms: float
    total_input_tokens: int
    total_output_tokens: int
    criterion_summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Layer 2（UI/UX 層）向けの JSON シリアライズ可能辞書を返す。"""
        needs_clarification: List[Dict[str, Any]] = []
        plan_entries: List[Dict[str, Any]] = []

        for act in self.actions:
            if act.decision == "assign":
                status = "confident"
                target = act.target_folder_id or ""
            elif act.decision == "reject_open_set":
                status = "new_folder_suggested"
                target = "NEW_FOLDER"
                needs_clarification.append(
                    {
                        "pair_ids": [act.source_id],
                        "prompt": f"'{act.source_id}' に該当する既存フォルダが見つかりません。新規フォルダを作成しますか？",
                        "reason_code": "unknown_category",
                    }
                )
            else:
                status = "needs_review"
                target = act.target_folder_id or "UNDECIDED"
                needs_clarification.append(
                    {
                        "pair_ids": [act.source_id],
                        "prompt": f"'{act.source_id}' の仕訳先（候補: {target}）を確認してください。",
                        "reason_code": "ambiguous_order",
                    }
                )

            plan_entries.append(
                {
                    "item_id": act.source_id,
                    "rank_or_folder": target,
                    "status": status,
                    "candidate_folders": list(act.candidate_folder_ids),
                }
            )

        return {
            "schema_version": "1.0",
            "task_type": "decision_filing",
            "criterion_summary": self.criterion_summary,
            "confidence_warning": len(needs_clarification) > 0,
            "needs_user_clarification": needs_clarification,
            "plan": plan_entries,
            "metrics": {
                "api_calls": self.api_calls,
                "total_latency_ms": self.total_latency_ms,
                "total_input_tokens": self.total_input_tokens,
                "total_output_tokens": self.total_output_tokens,
            },
        }


class FolderTreeAdapter:
    """フォルダ階層を Pathfinder 用 TreeAdapter として公開するアダプタ。

    実ファイルシステム（読み取り専用）と、合成実験用のメモリ内仮想フォルダ木の双方に対応する。
    """

    def __init__(
        self,
        view_mode: FolderViewMode = "view_b_folder_summary",
        anonymize: bool = False,
        root_path: Path | None = None,
        virtual_folders: Dict[str, FolderView] | None = None,
        virtual_children: Dict[str, List[str]] | None = None,
        leaf_ids: Set[str] | None = None,
        skip_dirs: Set[str] | None = None,
        max_sample_filenames: int = 8,
        max_sample_headings: int = 3,
        heading_chars: int = 200,
    ) -> None:
        self._view_mode: FolderViewMode = view_mode
        self._anonymize = anonymize
        self._root_path = root_path.resolve() if root_path is not None else None
        self._virtual_folders = dict(virtual_folders) if virtual_folders is not None else {}
        self._virtual_children = dict(virtual_children) if virtual_children is not None else {}
        self._leaf_ids = set(leaf_ids) if leaf_ids is not None else set()
        self._skip_dirs = skip_dirs if skip_dirs is not None else DEFAULT_SKIP_DIRS
        self._max_filenames = max_sample_filenames
        self._max_headings = max_sample_headings
        self._heading_chars = heading_chars

        self._anon_map: Dict[str, str] = {}
        self._dynamic_cache: Dict[str, Tuple[List[str], List[str]]] = {}

    @classmethod
    def from_filesystem(
        cls,
        root_path: Path,
        view_mode: FolderViewMode = "view_b_folder_summary",
        anonymize: bool = False,
        skip_dirs: Set[str] | None = None,
    ) -> FolderTreeAdapter:
        """実ディレクトリから読み取り専用の FolderTreeAdapter を構築する。"""
        return cls(
            view_mode=view_mode,
            anonymize=anonymize,
            root_path=root_path,
            skip_dirs=skip_dirs,
        )

    def _display_name(self, folder_id: str, raw_name: str) -> str:
        if not self._anonymize:
            return raw_name
        if folder_id not in self._anon_map:
            self._anon_map[folder_id] = f"dir_{len(self._anon_map) + 1:03d}"
        return self._anon_map[folder_id]

    def get_folder_view(self, folder_id: str) -> FolderView:
        """指定フォルダの FolderView をオンデマンドで取得する（動的キャッシュ反映済み）。"""
        if folder_id in self._virtual_folders:
            base = self._virtual_folders[folder_id]
            disp_name = self._display_name(folder_id, base.folder_name)
            filenames = list(base.sample_filenames)
            headings = list(base.sample_headings)
        else:
            p = Path(folder_id).resolve()
            disp_name = self._display_name(str(p), p.name or str(p))
            filenames, headings = self._scan_dir_samples(p)

        if folder_id in self._dynamic_cache:
            extra_names, extra_heads = self._dynamic_cache[folder_id]
            filenames = (filenames + extra_names)[-self._max_filenames :]
            headings = (headings + extra_heads)[-self._max_headings :]

        return FolderView(
            folder_id=folder_id,
            folder_name=disp_name,
            sample_filenames=tuple(filenames[: self._max_filenames]),
            sample_headings=tuple(headings[: self._max_headings]),
            view_mode=self._view_mode,
        )

    def update_folder_view(
        self,
        folder_id: str,
        new_filename: str,
        new_heading: str,
    ) -> None:
        """バッチ仕訳確定時にメモリ内 FolderView キャッシュを FIFO 更新する。"""
        names, heads = self._dynamic_cache.get(folder_id, ([], []))
        names = (names + [new_filename])[-self._max_filenames :]
        if new_heading.strip():
            heads = (heads + [new_heading.strip()[: self._heading_chars]])[-self._max_headings :]
        self._dynamic_cache[folder_id] = (names, heads)

    def get_node(self, node_id: str) -> TreeNode:
        """TreeAdapter プロトコル実装: フォルダノード情報を返す。"""
        if self._virtual_folders:
            is_leaf = node_id in self._leaf_ids or not self._virtual_children.get(node_id)
            fv = self.get_folder_view(node_id)
            summary = self._format_summary(fv)
            return TreeNode(
                node_id=node_id,
                label=fv.folder_name,
                summary=summary,
                is_leaf=is_leaf,
            )

        p = Path(node_id).resolve()
        sub_dirs = self._list_subdirs(p)
        is_leaf = len(sub_dirs) == 0
        fv = self.get_folder_view(str(p))
        summary = self._format_summary(fv)
        return TreeNode(
            node_id=str(p),
            label=fv.folder_name,
            summary=summary,
            is_leaf=is_leaf,
        )

    def get_children(self, node_id: str) -> List[TreeNode]:
        """TreeAdapter プロトコル実装: サブフォルダ一覧を返す。"""
        if self._virtual_folders:
            child_ids = self._virtual_children.get(node_id, [])
            return [self.get_node(cid) for cid in child_ids]

        p = Path(node_id).resolve()
        return [self.get_node(str(sub)) for sub in self._list_subdirs(p)]

    def read_leaf_content(self, node_id: str, max_chars: int = 3000) -> str:
        """TreeAdapter プロトコル実装: 葉フォルダの代表要約テキストを返す。"""
        fv = self.get_folder_view(node_id)
        return self._format_summary(fv)[:max_chars]

    def _format_summary(self, fv: FolderView) -> str:
        if fv.view_mode == "view_a_name_only":
            return f"Folder: {fv.folder_name}"

        parts = [f"Folder: {fv.folder_name}"]
        if fv.sample_filenames:
            parts.append(f"Files: {', '.join(fv.sample_filenames)}")
        if fv.sample_headings:
            parts.append(f"Examples: {' | '.join(fv.sample_headings)}")
        return "\n".join(parts)

    def _list_subdirs(self, path: Path) -> List[Path]:
        if not path.is_dir():
            return []
        try:
            entries = sorted(path.iterdir(), key=lambda x: x.name.lower())
        except OSError as exc:
            logger.warning("Cannot list directory %s: %s", path, exc)
            return []
        return [
            e
            for e in entries
            if e.is_dir() and not e.name.startswith(".") and e.name not in self._skip_dirs
        ]

    def _scan_dir_samples(self, path: Path) -> Tuple[List[str], List[str]]:
        if not path.is_dir():
            return [], []
        try:
            files = [
                e
                for e in sorted(path.iterdir(), key=lambda x: x.name.lower())
                if e.is_file() and not e.name.startswith(".")
            ]
        except OSError:
            return [], []

        filenames = [f.name for f in files[: self._max_filenames]]
        headings: List[str] = []
        for f in files[: self._max_headings]:
            try:
                text = f.read_text(encoding="utf-8", errors="replace")[: self._heading_chars]
                first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
                if first_line:
                    headings.append(f"{f.name}: {first_line[: self._heading_chars]}")
            except OSError:
                continue
        return filenames, headings


class DecisionFiler:
    """相対ルーティング＋絶対 noul/Beta SPRT 二層 Open-Set 仕訳エンジン。"""

    def __init__(
        self,
        client: DecisionClient,
        adapter: FolderTreeAdapter,
        top_m: int = 5,
        tau_accept: float = 0.65,
        tau_reject: float = 0.40,
        routing_temperature: float = 1.0,
        membership_temperature: float = 1.0,
        sprt_theta0: float = 0.20,
        sprt_theta1: float = 0.70,
        sprt_alpha: float = 0.05,
        sprt_beta: float = 0.10,
        dynamic_view_update: bool = False,
        two_layer: bool = True,
        batch_layer_b: bool = True,
        max_api_calls: int = 500,
        prob_epsilon: float = 1e-4,
    ) -> None:
        self._client = client
        self._adapter = adapter
        self._top_m = top_m
        self._tau_accept = tau_accept
        self._tau_reject = tau_reject
        self._routing_temp = routing_temperature
        self._membership_temp = membership_temperature
        self._sprt_theta0 = sprt_theta0
        self._sprt_theta1 = sprt_theta1
        self._sprt_alpha = sprt_alpha
        self._sprt_beta = sprt_beta
        self._dynamic_view_update = dynamic_view_update
        self._two_layer = two_layer
        self._batch_layer_b = batch_layer_b
        self._max_api_calls = max_api_calls
        self._epsilon = prob_epsilon

        self._membership_cache: Dict[Tuple[str, str], float] = {}

    def file_items(
        self,
        items: Sequence[SortItem],
        root_id: str,
        criterion: str = "",
        anchor_examples: Sequence[Tuple[str, bool]] = (),
    ) -> FilingPlan:
        """アイテム群に対して Dry-run の仕訳計画（FilingPlan）を生成する。

        Args:
            items: 仕訳対象 SortItem 列。
            root_id: ルートフォルダ ID。
            criterion: 仕訳基準（自然言語）。
            anchor_examples: CriterionElicitor 由来の例示アンカー。

        Returns:
            FilingPlan インスタンス（実ファイルは一切移動しない）。
        """
        self._membership_cache.clear()
        actions: List[FilingAction] = []
        total_api_calls = 0
        total_latency_ms = 0.0
        total_in_tokens = 0
        total_out_tokens = 0

        anchors_text = self._format_anchors(anchor_examples)

        for item in items:
            if total_api_calls >= self._max_api_calls:
                actions.append(
                    FilingAction(
                        source_id=item.item_id,
                        decision="ambiguous",
                        target_folder_id=None,
                        routing_prob=0.0,
                        membership_prob=0.0,
                        sprt_status="budget_exhausted",
                        routing_path=(),
                    )
                )
                continue

            # Layer A: 相対ルーティング（既存 Pathfinder の反転利用）
            pathfinder = Pathfinder(
                client=self._client,
                adapter=self._adapter,
                temperature=self._routing_temp,
                prob_epsilon=self._epsilon,
                stop_threshold=0.0,
                max_expansions=max(30, self._top_m * 6),
                scoring_mode="normalized",
            )
            query_text = (
                f"Criterion: {criterion}\n{anchors_text}"
                f"File: {item.title}\nPreview: {item.preview_text[:300]}"
            )
            search_res = pathfinder.search(query=query_text, root_id=root_id, top_k=self._top_m)
            total_api_calls += search_res.api_calls
            total_latency_ms += search_res.total_latency_ms
            total_in_tokens += search_res.total_input_tokens
            total_out_tokens += search_res.total_output_tokens

            if not search_res.targets:
                actions.append(
                    FilingAction(
                        source_id=item.item_id,
                        decision="reject_open_set",
                        target_folder_id=None,
                        routing_prob=0.0,
                        membership_prob=0.0,
                        sprt_status=SPRTStatus.ACCEPT_H0.value,
                        routing_path=(),
                    )
                )
                continue

            # 単層モード（H_F1 対照群：normalized ルーティングのみ）
            if not self._two_layer:
                best = search_res.targets[0]
                act = FilingAction(
                    source_id=item.item_id,
                    decision="assign",
                    target_folder_id=best.node.node_id,
                    routing_prob=best.cumulative_prob,
                    membership_prob=best.cumulative_prob,
                    sprt_status="single_layer_skip",
                    routing_path=best.path,
                )
                actions.append(act)
                if self._dynamic_view_update:
                    self._adapter.update_folder_view(
                        best.node.node_id, item.title, item.preview_text
                    )
                continue

            # Layer B: 絶対 noul ＋ 温度補正 ＋ Beta SPRT による Open-Set 検証
            sprt = SPRTMonitor(
                theta0=self._sprt_theta0,
                theta1=self._sprt_theta1,
                alpha=self._sprt_alpha,
                beta=self._sprt_beta,
                mode="beta_density",
                prob_epsilon=self._epsilon,
            )

            best_candidate_id: Optional[str] = None
            best_routing_prob = 0.0
            best_membership_prob = -1.0
            best_path: Tuple[str, ...] = ()
            final_decision: FilingDecisionType = "ambiguous"
            final_sprt_status = SPRTStatus.CONTINUE.value

            targets = search_res.targets[: self._top_m]
            candidate_folder_ids = tuple(t.node.node_id for t in targets)
            batch_probs: Dict[str, float] = {}
            if self._batch_layer_b and targets and total_api_calls < self._max_api_calls:
                batch_probs, calls, lat, in_tok, out_tok = self._verify_memberships_batched(
                    item, [t.node.node_id for t in targets], criterion, anchors_text
                )
                total_api_calls += calls
                total_latency_ms += lat
                total_in_tokens += in_tok
                total_out_tokens += out_tok

            for target in targets:
                folder_id = target.node.node_id
                if folder_id in batch_probs:
                    p_member = batch_probs[folder_id]
                else:
                    if total_api_calls >= self._max_api_calls:
                        break
                    p_member, calls, lat, in_tok, out_tok = self._verify_membership(
                        item, folder_id, criterion, anchors_text
                    )
                    total_api_calls += calls
                    total_latency_ms += lat
                    total_in_tokens += in_tok
                    total_out_tokens += out_tok

                if p_member > best_membership_prob:
                    best_membership_prob = p_member
                    best_candidate_id = folder_id
                    best_routing_prob = target.cumulative_prob
                    best_path = target.path

                sprt_state = sprt.update(p_member)
                final_sprt_status = sprt_state.value

                if p_member >= self._tau_accept:
                    final_decision = "assign"
                    best_candidate_id = folder_id
                    best_routing_prob = target.cumulative_prob
                    best_membership_prob = p_member
                    best_path = target.path
                    break

                if sprt_state == SPRTStatus.ACCEPT_H0:
                    final_decision = "reject_open_set"
                    best_candidate_id = None
                    break

            if final_decision != "assign" and final_decision != "reject_open_set":
                if best_membership_prob < self._tau_reject:
                    final_decision = "reject_open_set"
                    best_candidate_id = None
                else:
                    final_decision = "ambiguous"

            act = FilingAction(
                source_id=item.item_id,
                decision=final_decision,
                target_folder_id=best_candidate_id if final_decision == "assign" else (
                    best_candidate_id if final_decision == "ambiguous" else None
                ),
                routing_prob=best_routing_prob,
                membership_prob=max(0.0, best_membership_prob),
                sprt_status=final_sprt_status,
                routing_path=best_path,
                candidate_folder_ids=candidate_folder_ids,
            )
            actions.append(act)

            if self._dynamic_view_update and final_decision == "assign" and best_candidate_id:
                self._adapter.update_folder_view(
                    best_candidate_id, item.title, item.preview_text
                )

        return FilingPlan(
            actions=actions,
            api_calls=total_api_calls,
            total_latency_ms=total_latency_ms,
            total_input_tokens=total_in_tokens,
            total_output_tokens=total_out_tokens,
            criterion_summary=criterion,
        )

    def _verify_membership(
        self,
        item: SortItem,
        folder_id: str,
        criterion: str,
        anchors_text: str,
    ) -> Tuple[float, int, float, int, int]:
        cache_key = (item.item_id, folder_id)
        if cache_key in self._membership_cache:
            return self._membership_cache[cache_key], 0, 0.0, 0, 0

        fv = self._adapter.get_folder_view(folder_id)
        folder_summary = self._adapter.read_leaf_content(folder_id)
        state = (
            f"Criterion: {criterion}\n{anchors_text}"
            f"Target File ({item.title}): {item.preview_text[:300]}\n"
            f"Candidate Folder ({fv.folder_name}):\n{folder_summary}"
        )
        questions = {
            "belongs_to_folder": {
                "type": "noul",
                "instructions": (
                    f"Does Target File '{item.title}' strictly belong to the same category "
                    f"as Candidate Folder '{fv.folder_name}'?"
                ),
            }
        }
        resp = self._client.decide(state=self._attach_media(state, item), questions=questions)
        ans = resp.answers.get("belongs_to_folder", {})
        raw_p = self._extract_noul(ans)
        prob = clip_prob(raw_p, self._epsilon)
        if not math.isclose(self._membership_temp, 1.0, rel_tol=1e-9):
            prob = apply_binary_temperature_scaling(prob, self._membership_temp, self._epsilon)

        self._membership_cache[cache_key] = prob
        return (
            prob,
            1,
            getattr(resp, "latency_ms", 0.0),
            getattr(resp, "input_tokens", 0),
            getattr(resp, "output_tokens", 0),
        )

    def _verify_memberships_batched(
        self,
        item: SortItem,
        folder_ids: Sequence[str],
        criterion: str,
        anchors_text: str,
    ) -> Tuple[Dict[str, float], int, float, int, int]:
        """Top-M 候補フォルダの帰属確率を 1 リクエストの並列 noul で取得する。

        Returns:
            (folder_id -> probability, api_calls, latency_ms, input_tokens, output_tokens)
        """
        probs: Dict[str, float] = {}
        pending: List[str] = []
        for folder_id in folder_ids:
            cache_key = (item.item_id, folder_id)
            if cache_key in self._membership_cache:
                probs[folder_id] = self._membership_cache[cache_key]
            elif folder_id not in pending:
                pending.append(folder_id)

        if not pending:
            return probs, 0, 0.0, 0, 0

        pending = pending[:10]
        state_parts = [
            f"Criterion: {criterion}\n{anchors_text}",
            f"Target File ({item.title}): {item.preview_text[:300]}",
        ]
        questions: Dict[str, Dict[str, Any]] = {}
        names: Dict[str, str] = {}
        for idx, folder_id in enumerate(pending):
            fv = self._adapter.get_folder_view(folder_id)
            folder_summary = self._adapter.read_leaf_content(folder_id)
            names[folder_id] = fv.folder_name
            state_parts.append(f"Candidate Folder {idx} ({fv.folder_name}):\n{folder_summary}")
            questions[f"belongs_{idx}"] = {
                "type": "noul",
                "instructions": (
                    f"Does Target File '{item.title}' strictly belong to the same category "
                    f"as Candidate Folder {idx} ('{fv.folder_name}')?"
                ),
            }

        resp = self._client.decide(
            state=self._attach_media("\n".join(state_parts), item), questions=questions
        )
        for idx, folder_id in enumerate(pending):
            ans = resp.answers.get(f"belongs_{idx}", {})
            prob = clip_prob(self._extract_noul(ans), self._epsilon)
            if not math.isclose(self._membership_temp, 1.0, rel_tol=1e-9):
                prob = apply_binary_temperature_scaling(prob, self._membership_temp, self._epsilon)
            self._membership_cache[(item.item_id, folder_id)] = prob
            probs[folder_id] = prob

        return (
            probs,
            1,
            getattr(resp, "latency_ms", 0.0),
            getattr(resp, "input_tokens", 0),
            getattr(resp, "output_tokens", 0),
        )

    @staticmethod
    def _attach_media(state: str, item: SortItem) -> StateInput:
        """視覚 ContentPart を持つアイテムでは state へ添付してマルチモーダル判定する。"""
        media = [p for p in item.content_parts if p.kind != "text"]
        if not media:
            return state
        return [ContentPart.text_part(state), *media]

    @staticmethod
    def _format_anchors(anchor_examples: Sequence[Tuple[str, bool]]) -> str:
        if not anchor_examples:
            return ""
        lines = [
            f"- {q} -> {'YES' if ans else 'NO'}"
            for q, ans in anchor_examples[:5]
        ]
        return "User Criterion Examples:\n" + "\n".join(lines) + "\n"

    @staticmethod
    def _extract_noul(ans: Dict[str, Any]) -> float:
        for key in ("noul", "probability", "confidence"):
            if key in ans and ans[key] is not None:
                return float(ans[key])
        return 0.5
