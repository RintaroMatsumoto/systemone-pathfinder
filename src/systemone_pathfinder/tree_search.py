"""System 1 デシジョンモデルを用いた階層木・グラフ経路探索エンジン。

数理的整合性:
- scoring_mode="normalized"（既定）:
    すべての内部ノード u で遷移確率和 sum_{v in C(u)} p(v|u) = 1 を統一維持する。
    - B = 1: 遷移確率 1.0（コスト 0.0、結合確率の連鎖律に厳密準拠）
    - 2 <= B <= choice_batch_size: choice 1リクエスト + 温度スケーリング
    - B > choice_batch_size: 並列 noul バッチで全子の絶対スコアを収集後、
      親ノード全体でグローバル温度正規化（命題 2 のローカル正規化バイアスと
      choice/noul 尺度混在バイアスを同時に解消）
- scoring_mode="noul_independent":
    分岐数 B によらず全エッジを一貫して独立 noul + ロジット温度スケーリングで評価。
- グラフ構造への対応:
    best_g による緩和（Relaxation）と経路内循環除外（child not in path）により
    木だけでなく DAG / 一般グラフにも対応。
- SPRT 統合および beam_width によるヒープ上限管理をサポート。
"""

from __future__ import annotations

import ast
import heapq
import logging
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Protocol, Sequence, Set, Tuple

from .calibration import (
    apply_binary_temperature_scaling,
    apply_temperature_scaling,
    clip_prob,
    prob_to_cost,
)
from .client import ContentPart, DecisionClient, StateInput
from .sprt import SPRTMonitor, SPRTStatus

logger = logging.getLogger(__name__)

ScoringMode = Literal["normalized", "noul_independent"]

DEFAULT_SKIP_DIRS: Set[str] = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "target",
    "build",
    ".gradle",
    "dist",
    "out",
    ".next",
    ".cache",
}

DEFAULT_MEDIA_EXTENSIONS: Set[str] = {".png", ".jpg", ".jpeg", ".webp", ".pdf"}
MIN_IMAGE_LONG_EDGE_PX = 512


def image_long_edge_px(data: bytes) -> int:
    """PNG/JPEG バイト列から長辺ピクセル数を stdlib のみで抽出する（不明時は 0）。"""
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        width, height = struct.unpack(">II", data[16:24])
        return max(int(width), int(height))
    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        idx = 2
        while idx + 9 < len(data):
            if data[idx] != 0xFF:
                idx += 1
                continue
            marker = data[idx + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                height, width = struct.unpack(">HH", data[idx + 5 : idx + 9])
                return max(int(width), int(height))
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                idx += 2
                continue
            seg_len = struct.unpack(">H", data[idx + 2 : idx + 4])[0] if idx + 4 <= len(data) else 0
            if seg_len <= 0:
                return 0
            idx += 2 + seg_len
    return 0


def make_media_content_part(path: Path) -> Tuple[ContentPart, ...]:
    """画像/PDF ファイルを ContentPart へ変換する（失敗時は空タプル）。"""
    try:
        data = path.read_bytes()
    except OSError:
        return ()
    ext = path.suffix.lower()
    if ext == ".pdf":
        return (ContentPart.pdf(data, filename=path.name),)
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(
        ext, "application/octet-stream"
    )
    return (ContentPart.image(data, mime_type=mime, filename=path.name),)


@dataclass(frozen=True)
class TreeNode:
    """探索対象の抽象ノード。"""

    node_id: str
    label: str
    summary: str
    is_leaf: bool


class TreeAdapter(Protocol):
    """任意の階層木・グラフを探索器へ接続するためのアダプタプロトコル。"""

    def get_node(self, node_id: str) -> TreeNode:
        """ノード情報を返す。"""
        ...

    def get_children(self, node_id: str) -> List[TreeNode]:
        """子ノード一覧を返す。"""
        ...

    def read_leaf_content(self, node_id: str, max_chars: int = 3000) -> str:
        """葉ノードの本文プレビューを返す。"""
        ...


@dataclass(frozen=True)
class FoundTarget:
    """十分性判定を通過した到達ノード。"""

    node: TreeNode
    cumulative_cost: float
    cumulative_prob: float
    sufficiency_prob: float
    path: Tuple[str, ...]


@dataclass(frozen=True)
class TraceStep:
    """探索 1 ステップの記録。"""

    step: int
    expanded_node_id: str
    cumulative_cost: float
    children_count: int
    api_latency_ms: float
    selected_top: List[Tuple[str, float, float]]


@dataclass
class SearchResult:
    """探索全体の実行結果。"""

    query: str
    targets: List[FoundTarget] = field(default_factory=list)
    expansions: int = 0
    leaf_checks: int = 0
    api_calls: int = 0
    total_latency_ms: float = 0.0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    stopped_by_sprt: bool = False
    trace: List[TraceStep] = field(default_factory=list)


class FileSystemTreeAdapter:
    """ローカルファイルシステムを TreeAdapter として公開するアダプタ。"""

    def __init__(
        self,
        root_path: Path,
        skip_dirs: Set[str] | None = None,
        allowed_extensions: Set[str] | None = None,
        exclude_files: Set[str] | None = None,
        preview_chars: int = 160,
        include_media: bool = False,
        min_image_long_edge_px: int = MIN_IMAGE_LONG_EDGE_PX,
    ) -> None:
        self._root = root_path.resolve()
        self._skip_dirs = skip_dirs if skip_dirs is not None else DEFAULT_SKIP_DIRS
        self._allowed_ext = allowed_extensions or {
            ".md",
            ".txt",
            ".py",
            ".ts",
            ".js",
            ".json",
            ".yaml",
            ".yml",
        }
        self._exclude_files: Set[str] = exclude_files or set()
        self._preview_chars = preview_chars
        self._include_media = include_media
        self._min_image_long_edge_px = max(0, int(min_image_long_edge_px))
        self.skipped_low_res: List[str] = []
        self.media_leaf_count = 0

    def get_node(self, node_id: str) -> TreeNode:
        """ファイル/ディレクトリパスから TreeNode を構築する。"""
        p = Path(node_id).resolve()
        is_leaf = p.is_file()
        summary = self._summarize_path(p, is_leaf)
        return TreeNode(
            node_id=str(p),
            label=p.name or str(p),
            summary=summary,
            is_leaf=is_leaf,
        )

    def get_children(self, node_id: str) -> List[TreeNode]:
        """ディレクトリ直下の子要素（スキップ・除外対象を除く）を返す。"""
        p = Path(node_id).resolve()
        if not p.is_dir():
            return []

        children: List[TreeNode] = []
        try:
            entries = sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
        except OSError as exc:
            logger.warning("Cannot list directory %s: %s", p, exc)
            return []

        for entry in entries:
            if entry.is_dir():
                if entry.name in self._skip_dirs or entry.name.startswith("."):
                    continue
                children.append(self.get_node(str(entry)))
            elif entry.is_file():
                if entry.name in self._exclude_files:
                    continue
                ext = entry.suffix.lower()
                if ext in self._allowed_ext:
                    children.append(self.get_node(str(entry)))
                elif self._include_media and ext in DEFAULT_MEDIA_EXTENSIONS:
                    if ext in (".png", ".jpg", ".jpeg", ".webp"):
                        try:
                            dims = image_long_edge_px(entry.read_bytes()[:65536])
                        except OSError:
                            dims = 0
                        if dims and dims < self._min_image_long_edge_px:
                            self.skipped_low_res.append(entry.name)
                            continue
                    children.append(self.get_node(str(entry)))
        return children

    def read_leaf_content(self, node_id: str, max_chars: int = 3000) -> str:
        """ファイルの先頭 max_chars 文字を安全に読み込む（視覚メディアは説明プレースホルダ）。"""
        p = Path(node_id)
        if not p.is_file():
            return ""
        if p.suffix.lower() in DEFAULT_MEDIA_EXTENSIONS:
            return self._summarize_path(p, True)[:max_chars]
        try:
            return p.read_text(encoding="utf-8", errors="replace")[:max_chars]
        except OSError as exc:
            logger.warning("Failed reading %s: %s", p, exc)
            return ""

    def leaf_content_parts(self, node_id: str) -> Tuple[ContentPart, ...]:
        """視覚葉ノード（PNG/PDF）の ContentPart を返す（include_media=False では空）。"""
        if not self._include_media:
            return ()
        p = Path(node_id)
        if not p.is_file() or p.suffix.lower() not in DEFAULT_MEDIA_EXTENSIONS:
            return ()
        self.media_leaf_count += 1
        return make_media_content_part(p)

    def _summarize_path(self, path: Path, is_leaf: bool) -> str:
        """ディレクトリまたはファイルの短い説明文を生成する。"""
        if is_leaf:
            ext = path.suffix.lower()
            if ext in DEFAULT_MEDIA_EXTENSIONS:
                if ext == ".pdf":
                    return f"File {path.name}: [visual PDF document]"
                try:
                    data = path.read_bytes()[:65536]
                    edge = image_long_edge_px(data)
                except OSError:
                    edge = 0
                size_note = f" {edge}px" if edge else ""
                return f"File {path.name}: [visual image{size_note}]"
            head = self._first_non_empty_line(path)
            return f"File {path.name}: {head}" if head else f"File {path.name}"

        for doc_name in ("README.md", "AGENTS.md", "CLAUDE.md"):
            doc_path = path / doc_name
            if doc_path.is_file() and doc_name not in self._exclude_files:
                head = self._first_non_empty_line(doc_path)
                if head:
                    return f"Dir {path.name} ({doc_name}: {head})"
        try:
            sample = [
                e.name
                for e in sorted(path.iterdir(), key=lambda x: x.name.lower())
                if not e.name.startswith(".")
                and e.name not in self._skip_dirs
                and e.name not in self._exclude_files
            ][:5]
            if sample:
                return f"Dir {path.name} [contains: {', '.join(sample)}]"
        except OSError:
            pass
        return f"Dir {path.name}"

    def _first_non_empty_line(self, path: Path) -> str:
        """ファイルの最初の非空行をプレビュー長で切り出して返す。"""
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for _ in range(10):
                    line = fh.readline()
                    if not line:
                        break
                    cleaned = line.strip().lstrip("#").strip()
                    if cleaned:
                        return cleaned[: self._preview_chars]
        except OSError:
            pass
        return ""


class AstSummaryTreeAdapter(FileSystemTreeAdapter):
    """Python ファイルのモジュール docstring とトップレベル定義をオンデマンド抽出する木アダプタ。

    事前インデックス構築は一切行わず（構築時間 0 ms）、ノード訪問時に ast.parse のみで要約を生成する。
    """

    def _summarize_path(self, path: Path, is_leaf: bool) -> str:
        """ファイル（.py）またはディレクトリの AST ベース構造要約を返す。"""
        if is_leaf:
            if path.suffix.lower() != ".py":
                return super()._summarize_path(path, is_leaf)
            try:
                source = path.read_text(encoding="utf-8", errors="replace")
                tree = ast.parse(source)
            except (SyntaxError, OSError, ValueError):
                return super()._summarize_path(path, is_leaf)

            raw_doc = ast.get_docstring(tree) or ""
            doc_line = ""
            for ln in raw_doc.splitlines():
                stripped = ln.strip()
                if stripped:
                    doc_line = stripped[: self._preview_chars]
                    break

            syms: List[str] = []
            for node in tree.body:
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    syms.append(node.name)
                    if len(syms) >= 3:
                        break

            if doc_line and syms:
                return f"File {path.name}: {doc_line} [symbols: {', '.join(syms)}]"
            if doc_line:
                return f"File {path.name}: {doc_line}"
            if syms:
                return f"File {path.name}: [symbols: {', '.join(syms)}]"
            return super()._summarize_path(path, is_leaf)

        init_doc = ""
        init_path = path / "__init__.py"
        if init_path.is_file() and "__init__.py" not in self._exclude_files:
            try:
                init_tree = ast.parse(init_path.read_text(encoding="utf-8", errors="replace"))
                raw_init_doc = ast.get_docstring(init_tree) or ""
                for ln in raw_init_doc.splitlines():
                    stripped = ln.strip()
                    if stripped:
                        init_doc = stripped[: self._preview_chars]
                        break
            except (SyntaxError, OSError, ValueError):
                init_doc = ""

        try:
            sample = [
                e.name
                for e in sorted(path.iterdir(), key=lambda x: x.name.lower())
                if not e.name.startswith(".")
                and e.name not in self._skip_dirs
                and e.name not in self._exclude_files
            ][:5]
        except OSError:
            sample = []

        if init_doc and sample:
            return f"Dir {path.name}: {init_doc} [contains: {', '.join(sample)}]"
        if init_doc:
            return f"Dir {path.name}: {init_doc}"
        if sample:
            return f"Dir {path.name} [contains: {', '.join(sample)}]"
        return super()._summarize_path(path, is_leaf)


class Pathfinder:
    """-log(p) 累積コストと Min-Heap を用いた階層木・グラフ経路探索エンジン。"""

    def __init__(
        self,
        client: DecisionClient,
        adapter: TreeAdapter,
        temperature: float = 1.0,
        prob_epsilon: float = 1e-6,
        stop_threshold: float = 0.75,
        max_expansions: int = 30,
        max_depth: int = 5,
        choice_batch_size: int = 12,
        noul_batch_size: int = 10,
        scoring_mode: ScoringMode = "normalized",
        beam_width: int | None = None,
        heuristic_fn: Callable[[str, TreeNode], float] | None = None,
        sprt_monitor: SPRTMonitor | None = None,
        max_leaf_checks: int | None = None,
        sprt_leaf_only: bool = False,
        sprt_min_observations: int = 4,
    ) -> None:
        if scoring_mode not in ("normalized", "noul_independent"):
            raise ValueError(f"Unsupported scoring_mode: {scoring_mode}")
        if beam_width is not None and beam_width < 1:
            raise ValueError("beam_width must be >= 1")
        if max_leaf_checks is not None and max_leaf_checks < 1:
            raise ValueError("max_leaf_checks must be >= 1")
        if sprt_min_observations < 1:
            raise ValueError("sprt_min_observations must be >= 1")
        self._client = client
        self._adapter = adapter
        self._temperature = temperature
        self._epsilon = prob_epsilon
        self._stop_threshold = stop_threshold
        self._max_expansions = max_expansions
        self._max_depth = max_depth
        self._batch_size = choice_batch_size
        self._noul_batch_size = noul_batch_size
        self._scoring_mode: ScoringMode = scoring_mode
        self._beam_width = beam_width
        self._heuristic_fn = heuristic_fn
        self._sprt_monitor = sprt_monitor
        self._max_leaf_checks = max_leaf_checks
        self._sprt_leaf_only = bool(sprt_leaf_only)
        self._sprt_min_observations = int(sprt_min_observations)

    def search(self, query: str, root_id: str, top_k: int = 1) -> SearchResult:
        """クエリに最も合致する葉ノードを経路探索（Dijkstra / Heuristic Best-First）で特定する。

        Args:
            query: 探索クエリ文字列。
            root_id: 探索開始ルートノード ID。
            top_k: 収集する十分性通過ターゲットの最大数。

        Returns:
            SearchResult インスタンス。
        """
        result = SearchResult(query=query)
        root_node = self._adapter.get_node(root_id)

        if self._sprt_monitor is not None:
            self._sprt_monitor.reset()

        # ヒープ要素: (f_cost, g_cost, depth, node_id, path)
        heap: List[Tuple[float, float, int, str, Tuple[str, ...]]] = [
            (0.0, 0.0, 0, root_node.node_id, (root_node.node_id,))
        ]
        # グラフ緩和用: 各ノードの既知最小 g_cost を保持（DAG・グラフ対応）
        best_g: Dict[str, float] = {root_node.node_id: 0.0}
        checked_leaves: Set[str] = set()
        token_acc = [0, 0]
        sprt_observations = 0

        while heap and result.expansions < self._max_expansions and len(result.targets) < top_k:
            _, g_cost, depth, node_id, path = heapq.heappop(heap)
            # より低いコストの経路で既に更新済みの古いヒープエントリをスキップ
            if g_cost > best_g.get(node_id, float("inf")) + 1e-12:
                continue

            node = self._adapter.get_node(node_id)
            if node.is_leaf:
                if node_id in checked_leaves:
                    continue
                if self._max_leaf_checks is not None and result.leaf_checks >= self._max_leaf_checks:
                    break
                checked_leaves.add(node_id)
                suff_prob, lat = self._check_leaf_sufficiency(query, node, token_acc=token_acc)
                result.leaf_checks += 1
                result.api_calls += 1
                result.total_latency_ms += lat

                if suff_prob >= self._stop_threshold:
                    cum_prob = clip_prob(math.exp(-g_cost), self._epsilon)
                    result.targets.append(
                        FoundTarget(
                            node=node,
                            cumulative_cost=g_cost,
                            cumulative_prob=cum_prob,
                            sufficiency_prob=suff_prob,
                            path=path,
                        )
                    )

                # SPRT 早期打ち切り統合: 未発見状態で H0（負例）が統計的に採択されたら探索中止。
                # v0.6.1: 葉ノード限定契約 (sprt_leaf_only) と最小観測数 (sprt_min_observations) を
                # 後方互換追加。既定値 (False, 4) でも既存の葉観測の動作を維持しつつ、視覚探索では
                # sprt_leaf_only=True を明示して非関連枝の早期打ち切りを防止する。
                if self._sprt_monitor is not None and not result.targets and (self._sprt_leaf_only or node.is_leaf):
                    status = self._sprt_monitor.update(suff_prob)
                    sprt_observations += 1
                    if status == SPRTStatus.ACCEPT_H0 and sprt_observations >= self._sprt_min_observations:
                        result.stopped_by_sprt = True
                        break
                continue

            if depth >= self._max_depth:
                continue

            children = self._adapter.get_children(node_id)
            if not children:
                continue

            result.expansions += 1
            probs_by_id, call_count, lat = self._score_children(query, node, children, token_acc=token_acc)
            result.api_calls += call_count
            result.total_latency_ms += lat

            scored_summary: List[Tuple[str, float, float]] = []
            for child in children:
                if child.node_id in path:
                    # サイクル防止
                    continue
                p = probs_by_id.get(child.node_id, self._epsilon)
                edge_cost = 0.0 if p >= 1.0 else prob_to_cost(p, self._epsilon)
                next_g = g_cost + edge_cost
                # 葉ノードでは h=0 を強制し、ゴール残余コスト整合性を保証
                h = (
                    0.0
                    if (child.is_leaf or self._heuristic_fn is None)
                    else max(0.0, float(self._heuristic_fn(query, child)))
                )
                next_f = next_g + h
                scored_summary.append((child.label, p, next_g))

                if next_g + 1e-12 < best_g.get(child.node_id, float("inf")):
                    best_g[child.node_id] = next_g
                    heapq.heappush(
                        heap,
                        (next_f, next_g, depth + 1, child.node_id, path + (child.node_id,)),
                    )

            if self._beam_width is not None and len(heap) > self._beam_width:
                heap = heapq.nsmallest(self._beam_width, heap)
                heapq.heapify(heap)

            scored_summary.sort(key=lambda x: x[1], reverse=True)
            result.trace.append(
                TraceStep(
                    step=result.expansions,
                    expanded_node_id=node_id,
                    cumulative_cost=g_cost,
                    children_count=len(children),
                    api_latency_ms=lat,
                    selected_top=scored_summary[:3],
                )
            )

        result.total_input_tokens = token_acc[0]
        result.total_output_tokens = token_acc[1]
        return result

    def _score_children(
        self,
        query: str,
        parent: TreeNode,
        children: Sequence[TreeNode],
        token_acc: List[int] | None = None,
    ) -> Tuple[Dict[str, float], int, float]:
        """子ノード群を統一された確率尺度で評価し、ノード ID -> 確率マップを返す。"""
        if self._scoring_mode == "noul_independent":
            raw_scores, calls, total_lat = self._score_children_noul_raw(
                query, parent, children, token_acc=token_acc
            )
            scaled = {
                nid: apply_binary_temperature_scaling(p, self._temperature, self._epsilon)
                for nid, p in raw_scores.items()
            }
            return scaled, calls, total_lat

        # scoring_mode == "normalized": すべての親ノードで和=1 の遷移確率尺度を維持する
        if len(children) == 1:
            # 唯一の遷移先なので条件付き遷移確率 P(v | u) = 1.0（エッジコスト 0.0）
            return {children[0].node_id: 1.0}, 0, 0.0

        if len(children) > self._batch_size:
            # 大規模分岐: 並列 noul で全子の絶対関連度を収集した後、親ノード全体でグローバル正規化
            raw_scores, calls, total_lat = self._score_children_noul_raw(
                query, parent, children, token_acc=token_acc
            )
            normalized = apply_temperature_scaling(
                raw_scores,
                temperature=self._temperature,
                epsilon=self._epsilon,
            )
            return normalized, calls, total_lat

        # 2 <= len(children) <= choice_batch_size: choice 1リクエスト + 温度スケーリング
        criteria = {f"c_{i}": child.summary for i, child in enumerate(children)}
        state = f"Query: {query}\nCurrent Node: {parent.label} ({parent.summary})"
        questions = {
            "next_branch": {
                "type": "choice",
                "instructions": "Select the branch most likely to contain the answer to the Query.",
                "criteria": criteria,
            }
        }
        resp = self._client.decide(state=state, questions=questions)
        if token_acc is not None:
            token_acc[0] += getattr(resp, "input_tokens", 0)
            token_acc[1] += getattr(resp, "output_tokens", 0)
        ans = resp.answers.get("next_branch", {})
        raw_probs = ans.get("probabilities", {})
        scaled = apply_temperature_scaling(
            {k: float(raw_probs.get(k, self._epsilon)) for k in criteria},
            temperature=self._temperature,
            epsilon=self._epsilon,
        )
        all_probs = {
            child.node_id: scaled.get(f"c_{i}", self._epsilon)
            for i, child in enumerate(children)
        }
        return all_probs, 1, resp.latency_ms

    def _score_children_noul_raw(
        self,
        query: str,
        parent: TreeNode,
        children: Sequence[TreeNode],
        token_acc: List[int] | None = None,
    ) -> Tuple[Dict[str, float], int, float]:
        """複数 noul 質問を並列バッチで評価し、各子ノードの生の独立関連確率を返す。"""
        all_probs: Dict[str, float] = {}
        calls = 0
        total_lat = 0.0

        for start in range(0, len(children), self._noul_batch_size):
            batch = children[start : start + self._noul_batch_size]
            lines = [f"- {i}: {child.summary}" for i, child in enumerate(batch)]
            state = (
                f"Query: {query}\nCurrent Node: {parent.label}\n"
                f"Candidates:\n" + "\n".join(lines)
            )
            questions = {
                f"rel_{i}": {
                    "type": "noul",
                    "instructions": f"Is candidate {i} ({child.label}) relevant to answering the Query?",
                }
                for i, child in enumerate(batch)
            }
            resp = self._client.decide(state=state, questions=questions)
            if token_acc is not None:
                token_acc[0] += getattr(resp, "input_tokens", 0)
                token_acc[1] += getattr(resp, "output_tokens", 0)
            calls += 1
            total_lat += resp.latency_ms

            for i, child in enumerate(batch):
                ans = resp.answers.get(f"rel_{i}", {})
                raw_p = self._extract_noul_prob(ans, default=self._epsilon)
                all_probs[child.node_id] = clip_prob(raw_p, self._epsilon)

        return all_probs, calls, total_lat

    def _check_leaf_sufficiency(
        self,
        query: str,
        leaf: TreeNode,
        token_acc: List[int] | None = None,
    ) -> Tuple[float, float]:
        """葉ノードの本文がクエリに答える十分性を持つか noul で判定する。"""
        content = self._adapter.read_leaf_content(leaf.node_id)
        state = f"Query: {query}\nDocument: {leaf.label}\nContent:\n{content}"
        questions = {
            "is_sufficient": {
                "type": "noul",
                "instructions": "Does this document contain relevant evidence to answer the Query?",
            }
        }
        media_fn = getattr(self._adapter, "leaf_content_parts", None)
        media_parts: Tuple[ContentPart, ...] = ()
        if callable(media_fn):
            media_parts = tuple(media_fn(leaf.node_id) or ())
        state_input: StateInput = (
            [ContentPart.text_part(state), *media_parts] if media_parts else state
        )
        resp = self._client.decide(state=state_input, questions=questions)
        if token_acc is not None:
            token_acc[0] += getattr(resp, "input_tokens", 0)
            token_acc[1] += getattr(resp, "output_tokens", 0)
        ans = resp.answers.get("is_sufficient", {})
        prob = self._extract_noul_prob(ans, default=0.0)
        return clip_prob(prob, self._epsilon), resp.latency_ms

    @staticmethod
    def _extract_noul_prob(ans: Dict[str, Any], default: float = 0.0) -> float:
        """System One / strands-decider の noul レスポンスから確率値を安全に取り出す。"""
        for key in ("noul", "probability", "confidence"):
            if key in ans and ans[key] is not None:
                return float(ans[key])
        return default
