# -*- coding: utf-8 -*-
"""記憶エントリの読み込みユーティリティ（ファイルシステム → MemoryEntry）。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Optional, Sequence, Tuple

from systemone_pathfinder.client import ContentPart

from .store import MemoryEntry

if TYPE_CHECKING:
    from systemone_pathfinder.capabilities import ModelCapabilities

_TEXT_EXTS = {".md", ".markdown", ".txt", ".rst", ".json", ".yaml", ".yml", ".csv", ".log"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
_MEDIA_EXTS = _IMAGE_EXTS | {".pdf"}
_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
INCLUDE_MEDIA_MODES = ("auto", "true", "false")


def _stable_id(rel: str) -> str:
    """相対パスからファイル名に安全で安定な ID を作る。"""
    return re.sub(r"[^0-9A-Za-z._\-\u3040-\u30ff\u4e00-\u9fff]+", "__", rel.replace("\\", "/"))


def _image_dimensions(data: bytes) -> Optional[Tuple[int, int]]:
    """PNG/JPEG/WebP の画像バイト列から (width, height) を stdlib のみで読む。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 4 <= len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            while i < len(data) and data[i] == 0xFF:
                i += 1
            if i >= len(data):
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                continue
            if marker == 0xDA:
                break
            if i + 2 > len(data):
                break
            seg_len = int.from_bytes(data[i : i + 2], "big")
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if i + 7 <= len(data):
                    height = int.from_bytes(data[i + 3 : i + 5], "big")
                    width = int.from_bytes(data[i + 5 : i + 7], "big")
                    return width, height
                break
            if seg_len < 2:
                break
            i += seg_len
        return None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and data[12:16] == b"VP8X" and len(data) >= 30:
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return width, height
    return None


def _read_media_part(
    path: Path,
    min_image_long_edge_px: int = 512,
) -> Tuple[Optional[ContentPart], str, Optional[str]]:
    """メディアファイルから ContentPart を作る。

    Returns:
        (ContentPart または None, media_kind, skip_reason)。
        画像が min_image_long_edge_px 未満・または寸法不明なら skip_reason='low_resolution'。
    """
    suffix = path.suffix.lower()
    kind = "pdf" if suffix == ".pdf" else "image"
    try:
        data = path.read_bytes()
    except OSError:
        return None, kind, "read_error"
    if not data:
        return None, kind, "empty"
    if kind == "pdf":
        return ContentPart.pdf(data, filename=path.name), kind, None
    dims = _image_dimensions(data)
    if dims is None or max(dims) < int(min_image_long_edge_px):
        return None, kind, "low_resolution"
    mime = _MIME_BY_EXT.get(suffix, "image/png")
    return ContentPart.image(data, mime_type=mime, filename=path.name), kind, None


def load_directory_entries(
    root: Path,
    recursive: bool = True,
    max_files: int = 200,
    max_chars: int = 6000,
    include_media: str = "false",
    capabilities: Optional["ModelCapabilities"] = None,
    min_image_long_edge_px: int = 512,
    report: Optional[Dict[str, int]] = None,
) -> List[MemoryEntry]:
    """ディレクトリ内のテキスト系ファイル（と任意でメディア）を記憶エントリとして読み込む。

    Args:
        root: 読み込むルートディレクトリ。
        recursive: サブディレクトリを含めるか。
        max_files: 最大ファイル数。
        max_chars: 1 エントリあたりの最大文字数（超過分は切り詰め）。
        include_media: ``"false"``（既定）はメディアを無視、``"auto"`` は
            multimodal Decider のときのみ対応メディアを読み込み、テキスト専用時は
            安全にスキップ、``"true"`` は強制的にメディアを読み込む。
        capabilities: モデル能力プロファイル（``include_media="auto"`` 時に使用）。
        min_image_long_edge_px: 画像の長辺下限（既定 512 px）。未満はスキップ。
        report: 任意の集計先辞書。``media_loaded`` / ``skipped_media`` /
            ``skipped_low_resolution`` を加算する。

    Returns:
        MemoryEntry のリスト（パス順）。
    """
    if include_media not in INCLUDE_MEDIA_MODES:
        raise ValueError(f"bad include_media: {include_media!r}. Choose from auto/true/false.")
    stats = report if report is not None else {}
    stats.setdefault("media_loaded", 0)
    stats.setdefault("skipped_media", 0)
    stats.setdefault("skipped_low_resolution", 0)

    pattern = "**/*" if recursive else "*"
    entries: List[MemoryEntry] = []
    for path in sorted(root.glob(pattern)):
        if len(entries) >= max_files:
            break
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix in _TEXT_EXTS:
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
            continue
        if suffix not in _MEDIA_EXTS or include_media == "false":
            continue

        kind = "pdf" if suffix == ".pdf" else "image"
        if include_media == "auto":
            if capabilities is None or not capabilities.is_multimodal:
                stats["skipped_media"] += 1
                continue
            if not capabilities.supports(kind):
                stats["skipped_media"] += 1
                continue

        part, media_kind, skip_reason = _read_media_part(path, min_image_long_edge_px)
        if part is None:
            stats["skipped_media"] += 1
            if skip_reason == "low_resolution":
                stats["skipped_low_resolution"] += 1
            continue
        rel = str(path.relative_to(root))
        media_sha = hashlib.sha256(part.data or b"").hexdigest()
        entries.append(
            MemoryEntry(
                id=_stable_id(rel),
                text=f"[{media_kind}] {rel}"[:max_chars],
                topic=path.parent.name if path.parent != root else "",
                source=rel,
                media_ref=str(path.resolve()),
                media_sha256=media_sha,
                media_kind=media_kind,
                content_parts=(part,),
            )
        )
        stats["media_loaded"] += 1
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
