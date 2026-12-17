# -*- coding: utf-8 -*-
"""systemone-memory: エージェント記憶の睡眠型キュレーション（System 1 判定モデル）。

外部依存は systemone-pathfinder と同じくゼロ（Python 標準ライブラリのみ）。

主な API:
    from systemone_memory import curate_memory, FileMemoryStore, load_directory_entries
"""

from __future__ import annotations

from .curate import MemoryCurationResult, curate_memory
from .loaders import entries_from_texts, load_directory_entries
from .store import (
    FileMemoryStore,
    InvalidEntryError,
    ManifestDecision,
    MemoryEntry,
    MemoryManifest,
    MemoryStore,
    StoreCapabilities,
    StaleRevisionError,
    purge,
)

__version__ = "0.1.0"

__all__ = [
    "curate_memory",
    "MemoryCurationResult",
    "entries_from_texts",
    "load_directory_entries",
    "FileMemoryStore",
    "MemoryStore",
    "MemoryEntry",
    "MemoryManifest",
    "ManifestDecision",
    "StoreCapabilities",
    "InvalidEntryError",
    "StaleRevisionError",
    "purge",
    "__version__",
]
