"""Layer 2 親切 UX 基盤：ローカルファイル読込・わかりやすいプレビュー整形・トランザクション Undo。

設計原則（コーディングマニフェスト準拠）:
- 専門用語（CurlRatio, LLR, Beta SPRT 等）をユーザー向け画面に出さない。
- すべてのファイル整理操作はデフォルト Dry-run（非破壊）。
- `--apply` で移動したときのみ Undo ジャーナル（`.sys1_undo_log.json`）へ記録し、
  1 コマンドで完全に元の場所へ戻せる安心設計にする。
"""

from __future__ import annotations

import datetime as _dt
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .capabilities import ModelCapabilities
from .client import ContentPart
from .decision_filing import FilingPlan
from .decision_sort import SortItem, SortPlan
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


def format_skipped_media_note(skipped: Dict[str, int]) -> str:
    """スキップされた非テキストメディアがある場合の親切な 1 行案内を返す（0 件時は空文字）。"""
    total = sum(skipped.values())
    if total <= 0:
        return ""
    detail = ", ".join(f"{ext}×{cnt}" for ext, cnt in sorted(skipped.items()))
    return (
        f"※ 画像・PDF・音声等の非テキストファイル {total} 件（{detail}）は、"
        "現在のテキスト専用整理の対象外のためスキップしました（添付資料の承認審査は `gate_evaluate` をご利用ください）。"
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
        if ext == ".png":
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


def _append_journal(journal_path: Path, tx_id: str, moves: List[Dict[str, str]]) -> None:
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
    history.append(
        {
            "transaction_id": tx_id,
            "created_at_utc": tx_id,
            "moves": moves,
            "undone": False,
        }
    )
    journal_path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")


def apply_explicit_moves(
    moves: Sequence[Dict[str, str]],
    journal_path: Path,
) -> ExplicitMoveSummary:
    """確定済みの移動指示をモデル呼び出しなしで実行し、Undo ジャーナルへ記録する。

    Args:
        moves: ``[{"src": <file_path>, "dst_dir": <existing_dir_path>}, ...]``
        journal_path: Undo ジャーナルのパス。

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
        _append_journal(journal_path, tx_id, applied)

    return ExplicitMoveSummary(
        transaction_id=tx_id,
        moved_count=len(applied),
        skipped_count=skipped,
        errors=errors,
        journal_path=str(journal_path),
        moves=applied,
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
    applied: Optional[ApplySummary] = None,
) -> str:
    """専門用語を使わずにデシジョン仕訳のプレビュー（または適用結果）をわかりやすく表示する。"""
    id_to_title = {it.item_id: it.title for it in items}
    n_assign = sum(1 for a in plan.actions if a.decision == "assign")
    n_review = sum(1 for a in plan.actions if a.decision == "ambiguous")
    n_ood = sum(1 for a in plan.actions if a.decision == "reject_open_set")

    mode_banner = (
        f"🚚 仕訳を適用しました（移動: {applied.moved_count} 件 / 復元コマンド: sys1-find undo）"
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
