"""比較検証用のベースライン検索器（総当たり Grep / SQLite FTS5 / 軽量 TF-IDF RAG）。"""

from __future__ import annotations

import math
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Set, Tuple

from .tree_search import DEFAULT_SKIP_DIRS


@dataclass(frozen=True)
class BaselineHit:
    """ベースライン検索のヒット結果。"""

    path: str
    score: float


@dataclass(frozen=True)
class BaselineResult:
    """ベースライン検索の計測結果。"""

    method: str
    build_ms: float
    search_ms: float
    total_ms: float
    indexed_files: int
    hits: List[BaselineHit]


def collect_target_files(
    root: Path,
    skip_dirs: Set[str] | None = None,
    allowed_extensions: Set[str] | None = None,
    exclude_files: Set[str] | None = None,
) -> List[Path]:
    """対象ディレクトリ配下の検索対象ファイルを収集する（ベンチマーク汚染除外対応）。"""
    skip = skip_dirs if skip_dirs is not None else DEFAULT_SKIP_DIRS
    exts = allowed_extensions or {".md", ".txt", ".py", ".ts", ".js", ".json", ".yaml", ".yml"}
    excluded = exclude_files or set()
    files: List[Path] = []
    root_res = root.resolve()

    def _walk(cur: Path) -> None:
        try:
            entries = sorted(cur.iterdir(), key=lambda x: x.name.lower())
        except OSError:
            return
        for entry in entries:
            if entry.is_dir():
                if entry.name in skip or entry.name.startswith("."):
                    continue
                _walk(entry)
            elif entry.is_file() and entry.suffix.lower() in exts:
                if entry.name in excluded:
                    continue
                files.append(entry)

    _walk(root_res)
    return files


def tokenize_text(text: str) -> List[str]:
    """日英混在テキストを簡易トークン（英数字単語 + 日本語2-gram）へ分解する。"""
    lower = text.lower()
    words = re.findall(r"[a-z0-9_.-]{2,}", lower)
    jp_chars = re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]+", lower)
    bigrams: List[str] = []
    for seg in jp_chars:
        if len(seg) == 1:
            bigrams.append(seg)
        else:
            bigrams.extend(seg[i : i + 2] for i in range(len(seg) - 1))
    return words + bigrams


class BruteForceGrepBaseline:
    """事前インデックスなしで全ファイルを総当たり検索するベースライン。"""

    def __init__(self, root: Path, exclude_files: Set[str] | None = None) -> None:
        self._root = root
        self._exclude_files = exclude_files

    def search(self, query: str, top_k: int = 3) -> BaselineResult:
        t0 = time.perf_counter()
        files = collect_target_files(self._root, exclude_files=self._exclude_files)
        q_tokens = set(tokenize_text(query))
        scored: List[BaselineHit] = []

        for f in files:
            try:
                txt = f.read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                continue
            hits = sum(1 for tok in q_tokens if tok in txt)
            if hits > 0:
                scored.append(BaselineHit(path=str(f), score=float(hits)))

        scored.sort(key=lambda x: x.score, reverse=True)
        elapsed = (time.perf_counter() - t0) * 1000.0
        return BaselineResult(
            method="brute_force_grep",
            build_ms=0.0,
            search_ms=elapsed,
            total_ms=elapsed,
            indexed_files=len(files),
            hits=scored[:top_k],
        )


class SQLiteFTS5Baseline:
    """SQLite FTS5 全文検索インデックスを構築して BM25 で検索するベースライン。"""

    def __init__(self, root: Path, exclude_files: Set[str] | None = None) -> None:
        self._root = root
        t0 = time.perf_counter()
        self._conn = sqlite3.connect(":memory:")
        self._conn.execute("CREATE VIRTUAL TABLE docs USING fts5(path, content)")
        files = collect_target_files(self._root, exclude_files=exclude_files)
        rows: List[Tuple[str, str]] = []
        for f in files:
            try:
                content = f.read_text(encoding="utf-8", errors="replace")[:20000]
            except OSError:
                continue
            rows.append((str(f), " ".join(tokenize_text(f"{f.name} {content}"))))
        self._conn.executemany("INSERT INTO docs(path, content) VALUES (?, ?)", rows)
        self._conn.commit()
        self._indexed = len(rows)
        self._build_ms = (time.perf_counter() - t0) * 1000.0

    def search(self, query: str, top_k: int = 3) -> BaselineResult:
        t0 = time.perf_counter()
        tokens = [t.replace('"', "") for t in tokenize_text(query) if t.strip()]
        if not tokens:
            return BaselineResult("sqlite_fts5", self._build_ms, 0.0, self._build_ms, self._indexed, [])

        fts_query = " OR ".join(f'"{t}"' for t in tokens[:12])
        cur = self._conn.execute(
            "SELECT path, -bm25(docs) AS score FROM docs WHERE docs MATCH ? ORDER BY score DESC LIMIT ?",
            (fts_query, top_k),
        )
        hits = [BaselineHit(path=row[0], score=float(row[1])) for row in cur.fetchall()]
        search_ms = (time.perf_counter() - t0) * 1000.0
        return BaselineResult(
            method="sqlite_fts5",
            build_ms=self._build_ms,
            search_ms=search_ms,
            total_ms=self._build_ms + search_ms,
            indexed_files=self._indexed,
            hits=hits,
        )


class TfidfVectorBaseline:
    """チャンク分割＋TF-IDF ベクトル類似度による軽量 RAG 模擬ベースライン。"""

    def __init__(
        self,
        root: Path,
        chunk_chars: int = 1000,
        exclude_files: Set[str] | None = None,
    ) -> None:
        self._root = root
        t0 = time.perf_counter()
        files = collect_target_files(self._root, exclude_files=exclude_files)
        self._chunks: List[Tuple[str, Counter[str]]] = []
        df: Counter[str] = Counter()

        for f in files:
            try:
                txt = f.read_text(encoding="utf-8", errors="replace")[:20000]
            except OSError:
                continue
            for i in range(0, max(1, len(txt)), chunk_chars):
                seg = txt[i : i + chunk_chars]
                toks = tokenize_text(f"{f.name} {seg}")
                if not toks:
                    continue
                tf = Counter(toks)
                self._chunks.append((str(f), tf))
                df.update(tf.keys())

        n_docs = max(1, len(self._chunks))
        self._idf: Dict[str, float] = {
            t: math.log((n_docs + 1) / (cnt + 1)) + 1.0 for t, cnt in df.items()
        }
        self._norms: List[float] = []
        for _, tf in self._chunks:
            norm = math.sqrt(sum((cnt * self._idf.get(t, 1.0)) ** 2 for t, cnt in tf.items()))
            self._norms.append(norm if norm > 0 else 1.0)

        self._indexed = len(files)
        self._build_ms = (time.perf_counter() - t0) * 1000.0

    def search(self, query: str, top_k: int = 3) -> BaselineResult:
        t0 = time.perf_counter()
        q_tf = Counter(tokenize_text(query))
        q_vec = {t: cnt * self._idf.get(t, 1.0) for t, cnt in q_tf.items()}
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0

        best_by_file: Dict[str, float] = {}
        for idx, (path, tf) in enumerate(self._chunks):
            dot = sum(q_val * (tf[t] * self._idf.get(t, 1.0)) for t, q_val in q_vec.items() if t in tf)
            if dot > 0:
                sim = dot / (q_norm * self._norms[idx])
                if sim > best_by_file.get(path, 0.0):
                    best_by_file[path] = sim

        hits = [
            BaselineHit(path=p, score=s)
            for p, s in sorted(best_by_file.items(), key=lambda x: x[1], reverse=True)[:top_k]
        ]
        search_ms = (time.perf_counter() - t0) * 1000.0
        return BaselineResult(
            method="tfidf_vector_rag",
            build_ms=self._build_ms,
            search_ms=search_ms,
            total_ms=self._build_ms + search_ms,
            indexed_files=self._indexed,
            hits=hits,
        )
