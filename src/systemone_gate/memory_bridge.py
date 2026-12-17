"""Paper 3 ``systemone_memory`` との接続契約（Paper 4 §6.7）。

- 根拠読出し: active・有効期間内・非機密のみを現在版根拠として採用する。
- 赤入れ（Rationale）: ``MemoryEntry``（source / extra.rationale）と
  ``MemoryManifest``（keep / archive / exclude / quarantine）へ変換する。
- 矛盾検知: ``CurlRatio`` 閾値超過で人間確認フラグを立てる。
- Undo: 既存 ``FileMemoryStore.undo_last_apply`` へ委譲する薄いアダプタ。

純粋関数部分は I/O を持たない。ストア操作は呼び出し側から注入する。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from systemone_memory.store import ManifestDecision, MemoryEntry, MemoryManifest

DEFAULT_CURL_THRESHOLD = 0.15
_EXTERNAL_OK = ("public", "internal")


def _in_valid_range(entry: MemoryEntry, decision_time_iso: Optional[str]) -> bool:
    """双時間メタデータ上、decision_time 時点で有効かを判定する。"""
    if entry.valid_from and decision_time_iso and entry.valid_from > decision_time_iso:
        return False
    if entry.valid_to and decision_time_iso and entry.valid_to <= decision_time_iso:
        return False
    return True


def active_evidence_entries(
    entries: Sequence[MemoryEntry],
    *,
    decision_time_iso: Optional[str] = None,
    strict_privacy: bool = True,
    topic: Optional[str] = None,
) -> List[MemoryEntry]:
    """ゲートキーパーの根拠として使える現在版・非機密エントリのみを返す。

    - ``status == "active"`` かつ有効期間内（``valid_from`` / ``valid_to``）のみ。
    - 他の active エントリの ``supersedes`` に含まれる旧版 ID を除外する。
    - ``strict_privacy=True`` では sensitivity が public/internal 以外を除外する。
    """
    list_entries = list(entries)
    superseded: set[str] = set()
    for entry in list_entries:
        if entry.status == "active":
            superseded.update(entry.supersedes)
    out: List[MemoryEntry] = []
    for entry in list_entries:
        if entry.status != "active":
            continue
        if entry.id in superseded:
            continue
        if not _in_valid_range(entry, decision_time_iso):
            continue
        if strict_privacy and entry.sensitivity not in _EXTERNAL_OK:
            continue
        if topic is not None and entry.topic != topic:
            continue
        out.append(entry)
    return out


def build_teach_entry(
    *,
    entry_id: str,
    text: str,
    rationale: str,
    source: str,
    topic: str = "",
    sensitivity: str = "internal",
    valid_from: Optional[str] = None,
    valid_to: Optional[str] = None,
    supersedes: Optional[Sequence[str]] = None,
) -> MemoryEntry:
    """人間の一言理由（RART）付き赤入れを MemoryEntry へ変換する。"""
    entry = MemoryEntry(
        id=str(entry_id),
        text=str(text),
        topic=topic,
        valid_from=valid_from,
        valid_to=valid_to,
        source=source,
        sensitivity=sensitivity,
        supersedes=list(supersedes or []),
        derived_from=[],
        extra={"rationale": str(rationale), "kind": "gate_rationale"},
        status="active",
    )
    entry.validate()
    return entry


def build_manifest_decisions(
    decisions: Sequence[Dict[str, Any]],
) -> List[ManifestDecision]:
    """辞書列 ``{entry_id, action, superseded_by?, reason?}`` を ManifestDecision へ変換する。"""
    out: List[ManifestDecision] = []
    for d in decisions:
        action = str(d.get("action", "keep"))
        if action not in ("keep", "archive", "exclude", "quarantine"):
            raise ValueError(f"Unsupported manifest action: {action!r}")
        out.append(
            ManifestDecision(
                entry_id=str(d["entry_id"]),
                action=action,  # type: ignore[arg-type]
                superseded_by=d.get("superseded_by"),
                reason=str(d.get("reason", "")),
            )
        )
    return out


def build_trust_manifest(revision: int, decisions: Sequence[Dict[str, Any]]) -> MemoryManifest:
    """ゲートキーパーの赤入れ・アーカイブ指示を ``MemoryManifest`` へ変換する。"""
    if int(revision) < 0:
        raise ValueError("revision must be non-negative")
    return MemoryManifest(revision=int(revision), decisions=build_manifest_decisions(decisions))


def detect_contradiction(curl_ratio: float, threshold: float = DEFAULT_CURL_THRESHOLD) -> bool:
    """``CurlRatio > threshold`` を人間確認対象の矛盾フラグとして返す。"""
    return float(curl_ratio) > float(threshold)


def apply_to_store(store: Any, manifest: MemoryManifest) -> Dict[str, Any]:
    """注入された MemoryStore へマニフェストを適用する（楽観ロックは store 側）。"""
    return dict(store.apply(manifest))


def undo_last_apply(store: Any) -> Dict[str, Any]:
    """FileMemoryStore の Undo ジャーナルを巻き戻す。"""
    undo_fn = getattr(store, "undo_last_apply", None)
    if undo_fn is None:
        raise AttributeError("store does not support undo_last_apply")
    return dict(undo_fn())
