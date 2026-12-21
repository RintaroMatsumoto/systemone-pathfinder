"""Layer 2 親切 UX 基盤：ローカルファイル読込・わかりやすいプレビュー整形・トランザクション Undo。

設計原則（コーディングマニフェスト準拠）:
- 専門用語（CurlRatio, LLR, Beta SPRT 等）をユーザー向け画面に出さない。
- すべてのファイル整理操作はデフォルト Dry-run（非破壊）。
- `--apply` で移動したときのみ Undo ジャーナル（`.sys1_undo_log.json`）へ記録し、
  1 コマンドで完全に元の場所へ戻せる安心設計にする。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .capabilities import ModelCapabilities
from .client import ContentPart
from .decision_filing import FilingPlan
from .decision_sort import SortItem, SortPlan
from .plan_tokens import (
    DESTINATION_INVALID,
    PLAN_MISMATCH,
    TOCTOU_MODIFIED,
    TOKEN_REQUIRED,
    IssuedPlanToken,
    PlanTokenError,
    PlanTokenPayload,
    consume_plan_token,
    issue_plan_token,
    verify_plan_token,
)
from .prerag_curator import CurationPlan
from .tree_search import DEFAULT_SKIP_DIRS, DEFAULT_MEDIA_EXTENSIONS, image_long_edge_px, make_media_content_part

SUPPORTED_TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".log", ".py", ".js", ".ts", ".tsx", ".jsx", ".html",
    ".css", ".sql", ".sh", ".ps1", ".tex", ".xml",
}

KNOWN_MEDIA_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff",
    ".pdf", ".wav", ".mp3", ".m4a", ".ogg", ".flac", ".mp4", ".mov", ".webm",
}


def scan_skipped_media(directory: Path, recursive: bool = False) -> Dict[str, int]:
    """テキスト専用ローダーでスキップされる画像・PDF・音声・動画ファイルを拡張子別に集計する。"""
    root = directory.resolve()
    if not root.exists() or not root.is_dir():
        return {}
    counts: Dict[str, int] = {}
    iterator = root.rglob("*") if recursive else root.iterdir()
    for p in sorted(iterator):
        if any(part in DEFAULT_SKIP_DIRS or part.startswith(".") for part in p.relative_to(root).parts):
            continue
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext in KNOWN_MEDIA_EXTS:
            counts[ext] = counts.get(ext, 0) + 1
    return counts


def format_skipped_media_note(
    skipped: Dict[str, int],
    *,
    include_media_requested: str = "false",
    decider_multimodal: Optional[bool] = None,
    skipped_low_resolution: Sequence[str] = (),
) -> str:
    """スキップされた非テキストメディアがある場合の親切な状況別案内を返す（0 件時は空文字）。"""
    total = sum(skipped.values())
    if total <= 0:
        return ""
    detail = ", ".join(f"{ext}×{cnt}" for ext, cnt in sorted(skipped.items()))
    low_res_note = (
        f"（うち解像度 512px 未満 {len(skipped_low_resolution)} 件は精度保護のため除外）"
        if skipped_low_resolution
        else ""
    )
    if include_media_requested == "false" and decider_multimodal is True:
        return (
            f"※ 画像・PDF・音声等の非テキストファイル {total} 件（{detail}）は、"
            "現在 `include_media='false'` のためスキップしました"
            "（`include_media='auto'` を指定すると画像・PDF も直接整理できます。"
            "添付資料の承認審査は `gate_evaluate` もご利用ください）。"
        )
    if skipped_low_resolution and len(skipped_low_resolution) >= total:
        return (
            f"※ 画像ファイル {total} 件（{detail}）は長辺 512px 未満のため精度保護でスキップしました"
            "（高解像度版を用意するか、承認審査は `gate_evaluate` をご利用ください）。"
        )
    return (
        f"※ 画像・PDF・音声等の非テキストファイル {total} 件（{detail}）{low_res_note}は、"
        "現在のテキスト専用設定では直接処理できないためスキップしました"
        "（マルチモーダルモデル＋`include_media='auto'`、ローカル OCR、または添付資料の承認審査 `gate_evaluate` をご利用ください）。"
    )


def _normalize_include_media(value: Any) -> str:
    """include_media 指定を ``auto`` / ``true`` / ``false`` へ正規化する。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    raw = str(value if value is not None else "false").strip().lower()
    if raw in ("auto", "true", "false"):
        return raw
    if raw in ("1", "yes", "on"):
        return "true"
    if raw in ("0", "no", "off", ""):
        return "false"
    raise ValueError(f"Unsupported include_media={value!r}; choose 'auto', 'true', or 'false'")


def _media_parts_for_file(
    path: Path,
    *,
    min_image_long_edge_px: int = 512,
) -> Tuple[Tuple[ContentPart, ...], str]:
    """単一メディアファイルを ContentPart へ変換する。戻り値は (parts, skip_reason)。"""
    ext = path.suffix.lower()
    if ext not in DEFAULT_MEDIA_EXTENSIONS:
        return (), "unsupported"
    if ext in (".png", ".jpg", ".jpeg", ".webp"):
        try:
            data = path.read_bytes()
        except OSError:
            return (), "read_error"
        if ext in (".png", ".jpg", ".jpeg"):
            edge = image_long_edge_px(data[:65536])
            if edge and edge < min_image_long_edge_px:
                return (), "low_resolution"
        return make_media_content_part(path), ""
    if ext == ".pdf":
        return make_media_content_part(path), ""
    return (), "unsupported"


def load_directory_items_report(
    directory: Path,
    recursive: bool = False,
    max_files: int = 100,
    preview_chars: int = 300,
    full_chars: int = 2400,
    *,
    include_media: Any = "false",
    capabilities: Optional[ModelCapabilities] = None,
    min_image_long_edge_px: int = 512,
) -> Tuple[List[SortItem], Dict[str, Any]]:
    """テキスト＋任意メディアを読み込み、SortItem 列と loader レポートを返す（v0.6.0）。"""
    mode = _normalize_include_media(include_media)
    decider_mm = bool(capabilities.is_multimodal) if capabilities is not None else None
    if mode == "false":
        load_media = False
    elif mode == "true":
        load_media = True
    else:  # auto
        load_media = bool(decider_mm)

    root = directory.resolve()
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"Directory not found: {root}")

    candidates: List[Path] = []
    iterator = root.rglob("*") if recursive else root.iterdir()
    media_exts = DEFAULT_MEDIA_EXTENSIONS if load_media else set()
    for p in sorted(iterator):
        if any(part in DEFAULT_SKIP_DIRS or part.startswith(".") for part in p.relative_to(root).parts):
            continue
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext in SUPPORTED_TEXT_EXTS or p.suffix == "" or ext in media_exts:
            candidates.append(p)
            if len(candidates) >= max_files:
                break

    items: List[SortItem] = []
    loaded_media = 0
    skipped_media: Dict[str, int] = {}
    skipped_low_res: List[str] = []

    for p in candidates:
        rel = p.relative_to(root).as_posix()
        ext = p.suffix.lower()
        if ext in DEFAULT_MEDIA_EXTENSIONS:
            if not load_media:
                skipped_media[ext] = skipped_media.get(ext, 0) + 1
                continue
            parts, reason = _media_parts_for_file(p, min_image_long_edge_px=min_image_long_edge_px)
            if not parts:
                skipped_media[ext] = skipped_media.get(ext, 0) + 1
                if reason == "low_resolution":
                    skipped_low_res.append(rel)
                continue
            loaded_media += 1
            kind_label = "PDF" if ext == ".pdf" else f"image {rel}"
            preview = f"[visual media {kind_label}]"
            items.append(
                SortItem(
                    item_id=str(p),
                    title=rel,
                    preview_text=preview,
                    full_text=preview,
                    metadata={
                        "path": str(p),
                        "size_bytes": p.stat().st_size,
                        "media_type": "pdf" if ext == ".pdf" else "image",
                    },
                    content_parts=tuple(parts),
                )
            )
            continue
        try:
            raw = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not raw:
            raw = "(空ファイル)"
        preview = raw[:preview_chars]
        full = raw[:full_chars] if len(raw) <= full_chars else f"{raw[: full_chars // 2]} ... {raw[-(full_chars // 2) :]}"
        items.append(
            SortItem(
                item_id=str(p),
                title=rel,
                preview_text=preview,
                full_text=full,
                metadata={"path": str(p), "size_bytes": p.stat().st_size},
            )
        )

    if not load_media:
        # テキスト専用モードでも、読み込み対象上限外のメディアも含め拡張子別に可視化する
        for ext, cnt in scan_skipped_media(root, recursive=recursive).items():
            skipped_media.setdefault(ext, cnt)

    report: Dict[str, Any] = {
        "include_media_requested": mode,
        "decider_multimodal": decider_mm,
        "media_loaded": load_media,
        "loaded_media_count": loaded_media,
        "skipped_media": skipped_media,
        "skipped_low_resolution": skipped_low_res,
    }
    return items, report


def load_directory_items(
    directory: Path,
    recursive: bool = False,
    max_files: int = 100,
    preview_chars: int = 300,
    full_chars: int = 2400,
    *,
    include_media: Any = "false",
    capabilities: Optional[ModelCapabilities] = None,
    min_image_long_edge_px: int = 512,
) -> List[SortItem]:
    """指定ディレクトリ内のテキスト系ファイル（include_media 時は画像・PDFも）を読み込む。"""
    items, _ = load_directory_items_report(
        directory,
        recursive=recursive,
        max_files=max_files,
        preview_chars=preview_chars,
        full_chars=full_chars,
        include_media=include_media,
        capabilities=capabilities,
        min_image_long_edge_px=min_image_long_edge_px,
    )
    return items


def _unique_destination(dest_dir: Path, filename: str) -> Path:
    """移動先に同名ファイルがある場合、上書きせず `_1`, `_2` を付けて衝突回避する。"""
    candidate = dest_dir / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    counter = 1
    while True:
        alt = dest_dir / f"{stem}_{counter}{suffix}"
        if not alt.exists():
            return alt
        counter += 1


@dataclass(frozen=True)
class ApplySummary:
    """仕訳適用（実ファイル移動）の結果サマリー。"""

    transaction_id: str
    moved_count: int
    skipped_review_count: int
    skipped_open_set_count: int
    journal_path: str
    moves: List[Dict[str, str]]


def apply_filing_plan(
    plan: FilingPlan,
    journal_path: Path,
) -> ApplySummary:
    """FilingPlan のうち確信度の高い `assign` のみを安全に移動し、Undo ジャーナルへ記録する。

    `ambiguous`（迷いあり）および `reject_open_set`（既存に該当なし）は絶対に自動移動しない。
    """
    tx_id = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    moves: List[Dict[str, str]] = []
    skipped_review = 0
    skipped_ood = 0

    for act in plan.actions:
        if act.decision == "reject_open_set":
            skipped_ood += 1
            continue
        if act.decision != "assign" or not act.target_folder_id:
            skipped_review += 1
            continue

        src = Path(act.source_id)
        dst_dir = Path(act.target_folder_id)
        if not src.exists() or not src.is_file() or not dst_dir.exists() or not dst_dir.is_dir():
            skipped_review += 1
            continue
        if src.parent.resolve() == dst_dir.resolve():
            continue

        dst = _unique_destination(dst_dir, src.name)
        shutil.move(str(src), str(dst))
        moves.append({"src": str(src), "dst": str(dst)})

    journal_path.parent.mkdir(parents=True, exist_ok=True)
    history: List[Dict[str, Any]] = []
    if journal_path.exists():
        try:
            loaded = json.loads(journal_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                history = loaded
        except json.JSONDecodeError:
            history = []

    if moves:
        history.append(
            {
                "transaction_id": tx_id,
                "created_at_utc": tx_id,
                "moves": moves,
                "undone": False,
            }
        )
        journal_path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    return ApplySummary(
        transaction_id=tx_id,
        moved_count=len(moves),
        skipped_review_count=skipped_review,
        skipped_open_set_count=skipped_ood,
        journal_path=str(journal_path),
        moves=moves,
    )


@dataclass(frozen=True)
class ExplicitMoveSummary:
    """明示的な移動指示 [{src, dst_dir}] の適用結果。"""

    transaction_id: str
    moved_count: int
    skipped_count: int
    errors: List[str]
    journal_path: str
    moves: List[Dict[str, str]]
    plan_hash: Optional[str] = None
    plan_id: Optional[str] = None


def _fingerprint_source_fields(src_abs: str) -> Dict[str, Any]:
    """移動元ファイルの内容・メタデータ指紋を計算する（I/O あり）。

    Raises:
        OSError / ValueError: ファイルが存在しない・通常ファイルでない・読み取れない場合。
    """
    src_path = Path(src_abs)
    lst = src_path.lstat()
    is_symlink = stat.S_ISLNK(lst.st_mode)
    resolved = src_path.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"Source is not a regular file: {src_abs}")
    data = resolved.read_bytes()
    st = resolved.stat()
    return {
        "src_real": str(resolved),
        "src_sha256": hashlib.sha256(data).hexdigest(),
        "src_size": len(data),
        "src_mtime_ns": int(st.st_mtime_ns),
        "is_symlink": bool(is_symlink),
    }


def fingerprint_move(src: str | Path, dst_dir: str | Path) -> Dict[str, Any]:
    """1 移動候補の canonical 指紋（MoveFingerprint）を計算する。

    Note:
        プレビュー時に ``src`` の実体パス・SHA-256・サイズ・mtime・symlink 判定と、
        移動先ディレクトリの実体パスを固定する。``src_path`` / ``dst_dir_path`` は
        字句的絶対パスで、TOCTOU 事由の切り分けと Undo 復元先に使う。
    """
    src_abs = os.path.abspath(os.fspath(src))
    dst_abs = os.path.abspath(os.fspath(dst_dir))
    fields = _fingerprint_source_fields(src_abs)
    dst_resolved = Path(dst_abs).resolve(strict=True)
    if not dst_resolved.is_dir():
        raise ValueError(f"Destination is not a directory: {dst_abs}")
    return {
        "src_path": src_abs,
        **fields,
        "dst_dir_path": dst_abs,
        "dst_dir_real": str(dst_resolved),
    }


def _safe_fingerprint_move(src: str, dst_dir: str) -> Optional[Dict[str, Any]]:
    """プレビュー用: 指紋計算できない候補は安全側で除外する。"""
    try:
        return fingerprint_move(src, dst_dir)
    except (OSError, ValueError):
        return None


def issue_triage_plan_token(
    filing_plan: FilingPlan,
    *,
    now: Optional[float] = None,
) -> Tuple[IssuedPlanToken, List[Dict[str, str]], List[Dict[str, str]]]:
    """FilingPlan からプレビュー指紋を計算し、単回トークンを発行する。

    Returns:
        ``(issued, ready_to_apply_moves, ambiguous_candidate_moves)``。
        ``ambiguous`` の許可先は ``candidate_folder_ids``（提示済み上位候補）のみ。
    """
    approved: List[Dict[str, Any]] = []
    ambiguous: List[Dict[str, Any]] = []
    for act in filing_plan.actions:
        if act.decision == "assign" and act.target_folder_id:
            fp = _safe_fingerprint_move(act.source_id, act.target_folder_id)
            if fp is not None:
                approved.append(fp)
        elif act.decision == "ambiguous":
            candidates: List[str] = list(getattr(act, "candidate_folder_ids", ()) or ())
            if act.target_folder_id and act.target_folder_id not in candidates:
                candidates.append(act.target_folder_id)
            seen: set[str] = set()
            for cid in candidates:
                if cid in seen:
                    continue
                seen.add(cid)
                fp = _safe_fingerprint_move(act.source_id, cid)
                if fp is not None:
                    ambiguous.append(fp)

    issued = issue_plan_token(
        approved_ready_moves=approved,
        ambiguous_allowed_targets=ambiguous,
        now=now,
    )

    def _to_moves(records: Sequence[Dict[str, Any]]) -> List[Dict[str, str]]:
        return [
            {"src": str(rec["src_path"]), "dst_dir": str(rec["dst_dir_path"])}
            for rec in records
        ]

    return issued, _to_moves(approved), _to_moves(ambiguous)


def _entry_matches_source(entry: Dict[str, Any], current: Dict[str, Any]) -> bool:
    """MoveFingerprint と現在の移動元指紋（内容系フィールド）を比較する。"""
    for key in ("src_real", "src_sha256", "src_size", "src_mtime_ns", "is_symlink"):
        if entry.get(key) != current.get(key):
            return False
    return True


def _validate_one_move(
    src: str,
    dst_dir: str,
    entries: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, Any], str]:
    """1 要求移動をプレビュー指紋と照合し、(採択エントリ, src_real) を返す。"""
    req_src_abs = os.path.abspath(src)
    req_dst_abs = os.path.abspath(dst_dir)
    path_entries = [e for e in entries if e.get("src_path") == req_src_abs]
    try:
        current = _fingerprint_source_fields(req_src_abs)
    except (OSError, ValueError) as exc:
        if path_entries:
            raise PlanTokenError(
                TOCTOU_MODIFIED,
                f"Source file changed or is missing since preview: {req_src_abs}",
                details={"src": req_src_abs},
            ) from exc
        raise PlanTokenError(
            PLAN_MISMATCH,
            f"Move source is not part of the previewed plan: {req_src_abs}",
            details={"src": req_src_abs},
        ) from exc

    if path_entries:
        source_entries = [e for e in path_entries if _entry_matches_source(e, current)]
        if not source_entries:
            raise PlanTokenError(
                TOCTOU_MODIFIED,
                f"Source file changed since preview (TOCTOU): {req_src_abs}",
                details={"src": req_src_abs},
            )
    else:
        real_entries = [e for e in entries if e.get("src_real") == current["src_real"]]
        if not real_entries:
            raise PlanTokenError(
                PLAN_MISMATCH,
                f"Move source is not part of the previewed plan: {req_src_abs}",
                details={"src": req_src_abs},
            )
        source_entries = [e for e in real_entries if _entry_matches_source(e, current)]
        if not source_entries:
            raise PlanTokenError(
                TOCTOU_MODIFIED,
                f"Source file changed since preview (TOCTOU): {req_src_abs}",
                details={"src": req_src_abs},
            )

    exact_dst = [e for e in source_entries if e.get("dst_dir_path") == req_dst_abs]
    if exact_dst:
        entry = exact_dst[0]
        try:
            dst_resolved = Path(req_dst_abs).resolve(strict=True)
        except OSError as exc:
            raise PlanTokenError(
                DESTINATION_INVALID,
                f"Destination folder is missing or unreadable: {req_dst_abs}",
                details={"dst_dir": req_dst_abs},
            ) from exc
        if not dst_resolved.is_dir() or str(dst_resolved) != str(entry.get("dst_dir_real")):
            raise PlanTokenError(
                DESTINATION_INVALID,
                f"Destination folder changed since preview: {req_dst_abs}",
                details={"dst_dir": req_dst_abs},
            )
    else:
        dst_path = Path(req_dst_abs)
        try:
            dst_resolved = dst_path.resolve(strict=True)
        except OSError as exc:
            raise PlanTokenError(
                PLAN_MISMATCH,
                f"Destination is not part of the previewed plan: {req_dst_abs}",
                details={"dst_dir": req_dst_abs},
            ) from exc
        if not dst_resolved.is_dir():
            raise PlanTokenError(
                PLAN_MISMATCH,
                f"Destination is not an approved folder: {req_dst_abs}",
                details={"dst_dir": req_dst_abs},
            )
        matching_dst = [e for e in source_entries if e.get("dst_dir_real") == str(dst_resolved)]
        if not matching_dst:
            raise PlanTokenError(
                PLAN_MISMATCH,
                f"Destination is not approved for this source: {req_dst_abs}",
                details={"dst_dir": req_dst_abs},
            )
        entry = matching_dst[0]

    return entry, str(current["src_real"])


def validate_plan_moves(
    payload: PlanTokenPayload,
    moves: Any,
) -> List[Dict[str, str]]:
    """要求 ``moves`` を検証済みプランの許可集合と照合する（ファイルは動かさない）。

    許可集合は ``approved_ready_moves``（assign）と ``ambiguous_allowed_targets``
    （曖昧候補の提示済み上位フォルダ）の和。部分集合は許可し、未提示の移動先・
    ``reject_open_set`` の混入・重複は ``PLAN_MISMATCH``、内容改変は
    ``TOCTOU_MODIFIED``、移動先消失・symlink 先変更は ``DESTINATION_INVALID``。

    Returns:
        プレビュー時に束縛された ``{"src": src_path, "dst_dir": dst_dir_path}`` 列。
    """
    if not isinstance(moves, (list, tuple)):
        raise PlanTokenError(PLAN_MISMATCH, "moves must be a list of {src, dst_dir}.")
    entries = list(payload.approved_ready_moves) + list(payload.ambiguous_allowed_targets)
    normalized: List[Dict[str, str]] = []
    seen_sources: set[str] = set()
    for idx, move in enumerate(moves):
        if not isinstance(move, dict):
            raise PlanTokenError(PLAN_MISMATCH, f"moves[{idx}] must be an object with src and dst_dir.")
        raw_src = move.get("src")
        raw_dst = move.get("dst_dir")
        if not isinstance(raw_src, str) or not raw_src.strip():
            raise PlanTokenError(PLAN_MISMATCH, f"moves[{idx}].src must be a non-empty string.")
        if not isinstance(raw_dst, str) or not raw_dst.strip():
            raise PlanTokenError(PLAN_MISMATCH, f"moves[{idx}].dst_dir must be a non-empty string.")
        entry, src_real = _validate_one_move(raw_src.strip(), raw_dst.strip(), entries)
        if src_real in seen_sources:
            raise PlanTokenError(
                PLAN_MISMATCH,
                f"Duplicate source in moves (each file can be moved at most once): {raw_src}",
                details={"src": raw_src},
            )
        seen_sources.add(src_real)
        normalized.append(
            {
                "src": str(entry["src_path"]),
                "dst_dir": str(entry["dst_dir_path"]),
            }
        )
    return normalized


def _append_journal(
    journal_path: Path,
    tx_id: str,
    moves: List[Dict[str, str]],
    *,
    plan_hash: Optional[str] = None,
    plan_id: Optional[str] = None,
) -> None:
    """移動履歴を Undo ジャーナルへ追記する（既存の undo_last_transaction と互換）。"""
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    history: List[Dict[str, Any]] = []
    if journal_path.exists():
        try:
            loaded = json.loads(journal_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                history = loaded
        except json.JSONDecodeError:
            history = []
    entry: Dict[str, Any] = {
        "transaction_id": tx_id,
        "created_at_utc": tx_id,
        "moves": moves,
        "undone": False,
    }
    if plan_hash is not None:
        entry["plan_hash"] = plan_hash
    if plan_id is not None:
        entry["plan_id"] = plan_id
    history.append(entry)
    journal_path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")


def apply_explicit_moves(
    moves: Sequence[Dict[str, str]],
    journal_path: Path,
    *,
    plan_hash: Optional[str] = None,
    plan_id: Optional[str] = None,
) -> ExplicitMoveSummary:
    """確定済みの移動指示をモデル呼び出しなしで実行し、Undo ジャーナルへ記録する。

    Args:
        moves: ``[{"src": <file_path>, "dst_dir": <existing_dir_path>}, ...]``
        journal_path: Undo ジャーナルのパス。
        plan_hash: トークン由来のプラン指紋（監査用・任意）。
        plan_id: トークン由来のプラン ID（監査用・任意）。

    Notes:
        - 移動元がファイルでない・移動先がディレクトリでない場合は移動せず ``errors`` に記録する。
        - 同名ファイルが既にある場合は上書きせず ``_unique_destination`` で衝突回避する。
        - 実際に移動したものだけをジャーナルに記録するので ``undo_last_transaction`` で復元できる。
    """
    tx_id = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    applied: List[Dict[str, str]] = []
    errors: List[str] = []
    skipped = 0

    for move in moves:
        src = Path(str(move.get("src", "")))
        dst_dir = Path(str(move.get("dst_dir", "")))
        if not src.exists() or not src.is_file():
            errors.append(f"移動元が見つかりません（スキップ）: {src}")
            skipped += 1
            continue
        if not dst_dir.exists() or not dst_dir.is_dir():
            errors.append(f"移動先フォルダが見つかりません（スキップ）: {dst_dir}")
            skipped += 1
            continue
        if src.parent.resolve() == dst_dir.resolve():
            skipped += 1
            continue
        dst = _unique_destination(dst_dir, src.name)
        try:
            shutil.move(str(src), str(dst))
        except OSError as exc:
            errors.append(f"移動に失敗しました: {src} -> {dst}: {exc}")
            skipped += 1
            continue
        applied.append({"src": str(src), "dst": str(dst)})

    if applied:
        _append_journal(
            journal_path,
            tx_id,
            applied,
            plan_hash=plan_hash,
            plan_id=plan_id,
        )

    return ExplicitMoveSummary(
        transaction_id=tx_id,
        moved_count=len(applied),
        skipped_count=skipped,
        errors=errors,
        journal_path=str(journal_path),
        moves=applied,
        plan_hash=plan_hash,
        plan_id=plan_id,
    )


def apply_triage_moves_with_token(
    moves: Any,
    plan_token: Any,
    journal_path: Path,
    *,
    now: Optional[float] = None,
) -> ExplicitMoveSummary:
    """単回トークンを検証・消費し、束縛済みの移動だけを Fail-Closed で適用する。

    処理順序:
      1. plan_token の必須チェック・署名/ストア/期限/未消費検証
      2. 要求 moves の部分集合・曖昧候補範囲・TOCTOU・移動先検証
      3. トークンの原子的消費（ここで失敗したら 1 ファイルも動かさない）
      4. ``apply_explicit_moves`` 実行と ``plan_hash`` 付きジャーナル記録

    Raises:
        PlanTokenError: 検証失敗時（ファイルは 1 件も移動していない）。
    """
    if not isinstance(plan_token, str) or not plan_token.strip():
        raise PlanTokenError(
            TOKEN_REQUIRED,
            "plan_token is required. Call triage_files(apply=false) first and pass its plan_token.",
        )
    payload = verify_plan_token(plan_token, now=now)
    normalized = validate_plan_moves(payload, moves)
    consumed = consume_plan_token(plan_token, now=now)
    return apply_explicit_moves(
        normalized,
        journal_path,
        plan_hash=consumed.plan_hash,
        plan_id=consumed.plan_id,
    )


def undo_last_transaction(journal_path: Path) -> Dict[str, Any]:
    """Undo ジャーナルから直近の未取消トランザクションを完全に元の場所へ戻す。"""
    if not journal_path.exists():
        return {"ok": False, "restored_count": 0, "message": f"復元ログが見つかりません: {journal_path}"}

    try:
        history = json.loads(journal_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {"ok": False, "restored_count": 0, "message": f"復元ログの読み込みに失敗しました: {exc}"}

    if not isinstance(history, list):
        return {"ok": False, "restored_count": 0, "message": "復元ログの形式が不正です。"}

    target_tx: Optional[Dict[str, Any]] = None
    for tx in reversed(history):
        if isinstance(tx, dict) and not tx.get("undone", False):
            target_tx = tx
            break

    if target_tx is None:
        return {"ok": False, "restored_count": 0, "message": "元に戻せる未取消のファイル移動履歴はありません。"}

    restored = 0
    errors: List[str] = []
    for mv in reversed(target_tx.get("moves", [])):
        dst = Path(mv["dst"])
        src = Path(mv["src"])
        if not dst.exists():
            errors.append(f"移動後ファイルが見つかりません: {dst}")
            continue
        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dst), str(src))
        restored += 1

    target_tx["undone"] = True
    target_tx["undone_at_utc"] = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    journal_path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "ok": len(errors) == 0,
        "transaction_id": target_tx.get("transaction_id", ""),
        "restored_count": restored,
        "errors": errors,
        "message": (
            f"✅ {restored} 件のファイルを元のフォルダへ復元しました（操作ID: {target_tx.get('transaction_id', '')}）。"
            if not errors
            else f"⚠️ {restored} 件を復元しましたが、{len(errors)} 件で警告がありました。"
        ),
    }


def format_sort_plan_friendly(plan: SortPlan, items: Sequence[SortItem]) -> str:
    """専門用語を使わずにデシジョンソート結果をわかりやすく表示する。"""
    id_to_title = {it.item_id: it.title for it in items}
    amb_ids = {a for a, _, _ in plan.ambiguous_pairs} | {b for _, b, _ in plan.ambiguous_pairs}

    usage_note = (
        f"入力 {plan.total_input_tokens} / 出力 {plan.total_output_tokens} トークン"
        if plan.total_input_tokens
        else f"出力トークン: {plan.total_output_tokens}（usage 未提供）"
    )
    lines = [
        f"📋 並び替え結果（基準: {plan.criterion_summary}）",
        f"   対象: {len(plan.ordered_ids)} 件 / 所要時間: {plan.total_latency_ms:.0f} ms（{usage_note}）",
        "-" * 60,
    ]
    for rank, item_id in enumerate(plan.ordered_ids, start=1):
        title = id_to_title.get(item_id, item_id)
        badge = "⚠️ 要確認" if item_id in amb_ids else "✅ 自信あり"
        lines.append(f"  {rank:2d}. [{badge}] {title}")

    if plan.ambiguous_pairs:
        lines.append("-" * 60)
        lines.append("💡 AI が少し迷った組み合わせ（必要なら人間が確認してください）:")
        for a, b, _ in plan.ambiguous_pairs[:3]:
            lines.append(f"   ・『{id_to_title.get(a, a)}』 と 『{id_to_title.get(b, b)}』 の前後関係")
    return "\n".join(lines)


def format_filing_plan_friendly(
    plan: FilingPlan,
    items: Sequence[SortItem],
    target_root: Path,
    applied: Optional[ApplySummary | ExplicitMoveSummary] = None,
    *,
    channel: str = "cli",
) -> str:
    """専門用語を使わずにデシジョン仕訳のプレビュー（または適用結果）をわかりやすく表示する。"""
    id_to_title = {it.item_id: it.title for it in items}
    n_assign = sum(1 for a in plan.actions if a.decision == "assign")
    n_review = sum(1 for a in plan.actions if a.decision == "ambiguous")
    n_ood = sum(1 for a in plan.actions if a.decision == "reject_open_set")

    undo_label = "undo_triage" if channel == "mcp" else "sys1-find undo"
    mode_banner = (
        f"🚚 仕訳を適用しました（移動: {applied.moved_count} 件 / 復元: {undo_label}）"
        if applied
        else "🔍 仕訳プレビュー（Dry-run：まだファイルは 1 つも動かしていません）"
    )
    lines = [
        mode_banner,
        f"   結果内訳: ✅ 振り分け候補 {n_assign} 件 / ⚠️ 要確認 {n_review} 件 / 🆕 既存に該当なし {n_ood} 件",
        "-" * 64,
    ]
    for act in plan.actions:
        title = id_to_title.get(act.source_id, Path(act.source_id).name)
        if act.decision == "assign" and act.target_folder_id:
            try:
                rel_dst = Path(act.target_folder_id).resolve().relative_to(target_root.resolve()).as_posix()
            except ValueError:
                rel_dst = act.target_folder_id
            lines.append(f"  ✅ {title}  -->  📁 {rel_dst}/")
        elif act.decision == "reject_open_set":
            lines.append(f"  🆕 {title}  -->  （既存フォルダに該当なし：そのまま保持）")
        else:
            lines.append(f"  ⚠️ {title}  -->  （迷いあり：安全のため自動移動しません）")

    if not applied:
        lines.append("-" * 64)
        if channel == "mcp":
            lines.append(
                "💡 問題なければ、承認済みの移動リストと `plan_token` を `apply_triage_moves` へ渡して移動できます"
                "（API 0 回・いつでも `undo_triage` で元に戻せます）。"
            )
        else:
            lines.append("💡 問題なければ `--apply` を付けて実行すると移動できます（いつでも `sys1-find undo` で元に戻せます）。")
    return "\n".join(lines)


def format_curation_plan_friendly(plan: CurationPlan) -> str:
    """Pre-RAG キュレーション結果をわかりやすく表示する。"""
    red_pct = (1.0 - plan.kept_latest_count / max(1, plan.total_input_docs)) * 100.0
    lines = [
        "🧹 RAG DB 構築前のお掃除（Pre-RAG キュレーション）結果",
        f"   全 {plan.total_input_docs} 件 → 📌 最新版（登録推奨）{plan.kept_latest_count} 件（{red_pct:.1f}% 削減）",
        f"   内訳: 🗄️ 旧版 {plan.archived_stale_count} 件 / 🚫 ノイズ・機密 {plan.excluded_noise_count} 件 / ♻️ 完全重複 {plan.excluded_duplicate_count} 件",
    ]
    if plan.hybrid_mode:
        lines.append(
            f"   🔀 ハイブリッド: Stage 2 ローカル {plan.stage2_api_calls} 回（機密・ノイズは外部送信ゼロ）"
            f" ＋ Stage 3 上位モデル {plan.stage3_escalated_clusters} クラスタ"
            f"（ローカル {plan.stage3_local_api_calls} 回 / 上位 {plan.stage3_escalated_api_calls} 回）"
        )
    lines.append("-" * 64)
    icons = {
        "keep_latest": "📌 登録推奨",
        "archive_stale": "🗄️ 旧版除外",
        "exclude_noise": "🚫 対象外  ",
        "exclude_exact_duplicate": "♻️ 完全重複",
    }
    for dec in plan.decisions:
        lines.append(f"  [{icons[dec.status]}] {dec.title}  — {dec.reason}")
    lines.append("-" * 64)
    lines.append("💡 元のファイルは削除していません。`--out-manifest` で JSON を保存すると RAG パイプラインへそのまま渡せます。")
    return "\n".join(lines)
