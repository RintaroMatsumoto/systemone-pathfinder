"""OpenCode の memory.db（読み取り専用）を階層木として探索する TreeAdapter。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Dict, List

from .tree_search import TreeNode


class MemoryTreeAdapter:
    """directory -> session の 2階層木を SQLite (read-only) から動的に提供する。

    Vector 埋め込みや FTS5 インデックスは一切参照せず、
    プロジェクト名とセッションタイトル／カード要約のみで経路探索を行う。

    Note:
        max_sessions_per_dir=None（既定）とすることで古いセッションの切り捨てによる
        到達不能交絡を防ぐ。
    """

    ROOT_ID = "mem://root"

    def __init__(self, db_path: Path, max_sessions_per_dir: int | None = None) -> None:
        self._db_uri = f"file:{db_path.as_posix()}?mode=ro"
        self._max_sessions = max_sessions_per_dir
        self._conn = sqlite3.connect(self._db_uri, uri=True)
        self._nodes: Dict[str, TreeNode] = {
            self.ROOT_ID: TreeNode(
                node_id=self.ROOT_ID,
                label="OpenCode Memory Root",
                summary="All project session histories",
                is_leaf=False,
            )
        }
        self._dir_list: List[str] = []
        self._load_directories()

    def close(self) -> None:
        """DB 接続を閉じる。"""
        self._conn.close()

    def _load_directories(self) -> None:
        rows = self._conn.execute(
            """
            SELECT directory, COUNT(*) AS cnt
            FROM sessions
            WHERE directory IS NOT NULL AND directory != ''
            GROUP BY directory
            ORDER BY cnt DESC
            """
        ).fetchall()
        for directory, cnt in rows:
            node_id = f"dir://{directory}"
            short_name = directory.rstrip("/").split("/")[-1] or directory
            self._dir_list.append(node_id)
            self._nodes[node_id] = TreeNode(
                node_id=node_id,
                label=short_name,
                summary=f"Project {short_name} ({cnt} sessions, path={directory})",
                is_leaf=False,
            )

    def get_node(self, node_id: str) -> TreeNode:
        """ノード情報を返す。"""
        if node_id in self._nodes:
            return self._nodes[node_id]
        if node_id.startswith("ses://"):
            sid = node_id[6:]
            row = self._conn.execute(
                "SELECT title, directory FROM sessions WHERE session_id = ?",
                (sid,),
            ).fetchone()
            title = row[0] if row and row[0] else sid
            node = TreeNode(node_id=node_id, label=sid, summary=f"Session: {title}", is_leaf=True)
            self._nodes[node_id] = node
            return node
        raise KeyError(f"Unknown node_id: {node_id}")

    def get_children(self, node_id: str) -> List[TreeNode]:
        """子ノード一覧を返す。"""
        if node_id == self.ROOT_ID:
            return [self._nodes[nid] for nid in self._dir_list]

        if node_id.startswith("dir://"):
            directory = node_id[6:]
            base_sql = """
                SELECT s.session_id, s.title, substr(COALESCE(c.text, ''), 1, 140)
                FROM sessions s
                LEFT JOIN chunks c ON c.session_id = s.session_id AND c.kind = 'card'
                WHERE s.directory = ?
                ORDER BY s.time_updated DESC
            """
            if self._max_sessions is not None:
                rows = self._conn.execute(base_sql + " LIMIT ?", (directory, self._max_sessions)).fetchall()
            else:
                rows = self._conn.execute(base_sql, (directory,)).fetchall()

            children: List[TreeNode] = []
            for sid, title, card_preview in rows:
                nid = f"ses://{sid}"
                clean_title = (title or sid).replace("\n", " ")
                clean_preview = (card_preview or "").replace("\n", " ").strip()
                summary = f"Session {clean_title}: {clean_preview}" if clean_preview else f"Session {clean_title}"
                node = TreeNode(node_id=nid, label=sid, summary=summary[:200], is_leaf=True)
                self._nodes[nid] = node
                children.append(node)
            return children

        return []

    def read_leaf_content(self, node_id: str, max_chars: int = 3000) -> str:
        """セッションカードと主要ターンを結合して葉本文として返す。"""
        if not node_id.startswith("ses://"):
            return ""
        sid = node_id[6:]
        rows = self._conn.execute(
            """
            SELECT kind, text
            FROM chunks
            WHERE session_id = ?
            ORDER BY CASE WHEN kind = 'card' THEN 0 ELSE 1 END, seq_start ASC
            LIMIT 6
            """,
            (sid,),
        ).fetchall()
        combined = "\n---\n".join(f"[{kind}] {txt}" for kind, txt in rows if txt)
        return combined[:max_chars]
