# -*- coding: utf-8 -*-
"""記憶エントリの読み込みユーティリティ（ファイルシステム → MemoryEntry）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Sequence

from .store import MemoryEntry

_TEXT_EXTS = {".md", ".markdown", ".txt", ".rst", ".json", ".yaml", ".yml", ".csv", ".log"}


def _stable_id(rel: str) -> str:
    """相対パスからファイル名に安全で安定な ID を作る。"""
    return re.sub(r"[^0-9A-Za-z._\-\u3040-\u30ff\u4e00-\u9fff]+", "__", rel.replace("\\", "/"))


def load_directory_entries(
    root: Path,
    recursive: bool = True,
    max_files: int = 200,
    max_chars: int = 6000,
) -> List[MemoryEntry]:
    """ディレクトリ内のテキスト系ファイルを記憶エントリとして読み込む。

    Args:
        root: 読み込むルートディレクトリ。
        recursive: サブディレクトリを含めるか。
        max_files: 最大ファイル数。
        max_chars: 1 エントリあたりの最大文字数（超過分は切り詰め）。

    Returns:
        MemoryEntry のリスト（パス順）。
    """
    pattern = "**/*" if recursive else "*"
    entries: List[MemoryEntry] = []
    for path in sorted(root.glob(pattern)):
        if len(entries) >= max_files:
            break
        if not path.is_file() or path.suffix.lower() not in _TEXT_EXTS:
            continue
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            continue
        rel = str(path.relative_to(root))
        entries.append(
            MemoryEntry(
                id=_stable_id(rel),
                text=text[:max_chars],
                topic=path.parent.name if path.parent != root else "",
                source=rel,
            )
        )
    return entries


def entries_from_texts(texts: Sequence[str], topic: str = "") -> List[MemoryEntry]:
    """文字列の列を記憶エントリへ変換する（テストや MCP 入力用）。"""
    return [
        MemoryEntry(id=f"mem_{i:03d}", text=t, topic=topic)
        for i, t in enumerate(texts)
        if (t or "").strip()
    ]


def group_by_topic(entries: Sequence[MemoryEntry]) -> Dict[str, List[MemoryEntry]]:
    """topic ごとにまとめる（空 topic は無視）。"""
    out: Dict[str, List[MemoryEntry]] = {}
    for e in entries:
        if e.topic:
            out.setdefault(e.topic, []).append(e)
    return out
