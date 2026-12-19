# -*- coding: utf-8 -*-
"""M-02: 記憶ストア抽象化の契約（5 メソッド）とファイル型実装。

C5（パッケージ配置）が未確定のため、まずは experiments/ に置く。
判断層（キュレーション）はこの契約だけに依存し、ストレージ形式はアダプタで差し替える。

ファイル型の保存形式:
    <root>/entries/<id>.md   … 先頭の --- で囲んだ JSON メタデータ＋本文
    <root>/manifest.json     … 状態（status / superseded_by）と tombstone・revision
    <root>/.sys1_undo_log.json … 適用前後の記録（既存 Undo ジャーナルと同じ発想）
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Optional, Protocol, Tuple, runtime_checkable

if TYPE_CHECKING:
    from systemone_pathfinder.client import ContentPart

SCHEMA_VERSION = "1"
MemoryStatus = Literal["active", "archived", "excluded", "quarantined"]
ManifestAction = Literal["keep", "archive", "exclude", "quarantine"]
_SENSITIVITY = {"public", "internal", "confidential", "personal"}
_TS_RE = re.compile(
    r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[^0-9]*(\d{1,2}):(\d{2})(?::(\d{2}))?)?"
)


def parse_timestamp_utc(raw: Any) -> Optional[datetime]:
    """ISO 8601 および既存の日付表記を UTC aware datetime へ正規化する。

    既存の v0.8.0 データには ``YYYY/MM/DD (Day) HH:MM`` 形式の valid_from も
    含まれるため、ISO 8601 を優先しつつ後方互換の正規表現フォールバックを行う。
    解釈不能な非空文字列は ``ValueError``、None/空文字は None を返す。
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    iso = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        m = _TS_RE.search(text)
        if not m:
            raise ValueError(f"Invalid timestamp: {raw!r}")
        dt = datetime(
            int(m.group(1)),
            int(m.group(2)),
            int(m.group(3)),
            int(m.group(4)) if m.group(4) is not None else 0,
            int(m.group(5)) if m.group(5) is not None else 0,
            int(m.group(6)) if m.group(6) is not None else 0,
            tzinfo=timezone.utc,
        )
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def entry_time_active(entry: "MemoryEntry", as_of: Any) -> bool:
    """半開区間 ``[valid_from, valid_to)`` で as_of 時点の時間有効性を返す。"""
    at = parse_timestamp_utc(as_of)
    if at is None:
        raise ValueError("as_of must be a valid timestamp")
    start = parse_timestamp_utc(entry.valid_from)
    end = parse_timestamp_utc(entry.valid_to) or parse_timestamp_utc(entry.expires_at)
    if start is not None and at < start:
        return False
    if end is not None and at >= end:
        return False
    return True


class MemoryStoreError(Exception):
    """記憶ストアの共通例外。"""


class InvalidEntryError(MemoryStoreError):
    """必須フィールド欠落など、エントリが不正。"""


class StaleRevisionError(MemoryStoreError):
    """楽観ロックの競合（マニフェストの revision が古い）。"""


class CycleError(MemoryStoreError):
    """derived_from が DAG になっていない。"""


@dataclass
class MemoryEntry:
    """1 記憶（原子的な事実）。A4 の最小メタデータ。

    Attributes:
        id: 安定 ID（不変）。
        text: 記憶の本文。
        topic: 話題ラベル。
        valid_from: この事実が真になった時刻（ISO 8601）。
        valid_to: 偽になった時刻。None は現在も有効。
        source: 出典（セッション ID 等）。
        sensitivity: public / internal / confidential / personal。
        supersedes: この記憶が置き換える旧記憶 ID。
        derived_from: 派生元の記憶 ID（削除伝播に必須）。
        extra: 拡張領域。
        schema_version: 形式バージョン。
        status: ストアが管理する現在状態。
        media_ref: メディア参照パス（任意・後方互換）。
        media_sha256: メディアの SHA-256（任意）。
        media_kind: メディア種別（image / pdf 等、任意）。
        frame_index: 動画・連続画面のフレーム番号（任意）。
        content_parts: 実行時添付用の ContentPart 列（JSON には保存しない）。
        condition_scope: 有効な条件・役割・環境・対象の正規化テキスト（任意）。
        override_of: 期間限定で上書きする既定記憶の ID（任意）。
        expires_at: 期間限定記憶の失効時刻（ISO 8601、valid_to と統一、任意）。
    """

    id: str
    text: str
    topic: str = ""
    valid_from: Optional[str] = None
    valid_to: Optional[str] = None
    source: str = ""
    sensitivity: str = "internal"
    supersedes: List[str] = field(default_factory=list)
    derived_from: List[str] = field(default_factory=list)
    extra: Dict[str, Any] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION
    status: MemoryStatus = "active"
    media_ref: Optional[str] = None
    media_sha256: str = ""
    media_kind: str = ""
    frame_index: Optional[int] = None
    content_parts: Tuple["ContentPart", ...] = field(default_factory=tuple, repr=False, compare=False)
    condition_scope: Optional[str] = None
    override_of: Optional[str] = None
    expires_at: Optional[str] = None

    def validate(self) -> None:
        """必須フィールド・値域・自己参照・時間メタデータを検査する。

        Raises:
            InvalidEntryError: 不正な場合。
        """
        if not self.id or not self.text:
            raise InvalidEntryError("id and text are required")
        if self.sensitivity not in _SENSITIVITY:
            raise InvalidEntryError(f"unknown sensitivity: {self.sensitivity!r}")
        if self.id in self.derived_from:
            raise CycleError(f"entry {self.id!r} derives from itself")
        if self.override_of is not None and self.override_of == self.id:
            raise InvalidEntryError("override_of must not reference the entry itself")
        for field_name in ("valid_from", "valid_to", "expires_at"):
            value = getattr(self, field_name)
            if value is None:
                continue
            try:
                parse_timestamp_utc(value)
            except ValueError as exc:
                raise InvalidEntryError(f"invalid {field_name}: {value!r}") from exc
        if self.valid_to is not None and self.expires_at is not None:
            if parse_timestamp_utc(self.valid_to) != parse_timestamp_utc(self.expires_at):
                raise InvalidEntryError("valid_to and expires_at disagree")

    def to_dict(self) -> Dict[str, Any]:
        """JSON 化可能な辞書へ変換する。"""
        return {
            "schema_version": self.schema_version,
            "id": self.id,
            "text": self.text,
            "topic": self.topic,
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
            "source": self.source,
            "sensitivity": self.sensitivity,
            "supersedes": list(self.supersedes),
            "derived_from": list(self.derived_from),
            "extra": dict(self.extra),
            "status": self.status,
            "media_ref": self.media_ref,
            "media_sha256": self.media_sha256,
            "media_kind": self.media_kind,
            "frame_index": self.frame_index,
            "condition_scope": self.condition_scope,
            "override_of": self.override_of,
            "expires_at": self.expires_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MemoryEntry":
        """辞書から復元する（未知キーは無視）。"""
        return cls(
            id=str(data["id"]),
            text=str(data["text"]),
            topic=str(data.get("topic", "")),
            valid_from=data.get("valid_from"),
            valid_to=data.get("valid_to"),
            source=str(data.get("source", "")),
            sensitivity=str(data.get("sensitivity", "internal")),
            supersedes=list(data.get("supersedes") or []),
            derived_from=list(data.get("derived_from") or []),
            extra=dict(data.get("extra") or {}),
            schema_version=str(data.get("schema_version", SCHEMA_VERSION)),
            status=data.get("status", "active"),
            media_ref=str(data["media_ref"]) if data.get("media_ref") is not None else None,
            media_sha256=str(data.get("media_sha256", "") or ""),
            media_kind=str(data.get("media_kind", "") or ""),
            frame_index=(
                int(data["frame_index"]) if data.get("frame_index") is not None else None
            ),
            condition_scope=(
                str(data["condition_scope"]) if data.get("condition_scope") is not None else None
            ),
            override_of=(
                str(data["override_of"]) if data.get("override_of") is not None else None
            ),
            expires_at=(
                str(data["expires_at"]) if data.get("expires_at") is not None else None
            ),
        )


@dataclass
class ManifestDecision:
    """マニフェストの 1 判断（keep / archive / exclude / quarantine）。"""

    entry_id: str
    action: ManifestAction
    superseded_by: Optional[str] = None
    reason: str = ""
    relation: Optional[str] = None
    needs_review: bool = False
    hold_reason: Optional[str] = None
    supersession_score: Optional[float] = None
    relation_probability: Optional[float] = None
    # v0.10.0 optional audit metadata（旧 JSON は未知キー無視、既定 None/False）
    escalation_branch: Optional[str] = None
    escalation_decision: Optional[str] = None
    s1_risk_score: Optional[float] = None
    s2_risk_score: Optional[float] = None
    escalation_cleared: bool = False
    s1_clear_keep: Optional[bool] = None
    s2_archive_candidate: Optional[bool] = None
    calibration_group: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """JSON 化可能な辞書へ変換する。"""
        return {
            "entry_id": self.entry_id,
            "action": self.action,
            "superseded_by": self.superseded_by,
            "reason": self.reason,
            "relation": self.relation,
            "needs_review": self.needs_review,
            "hold_reason": self.hold_reason,
            "supersession_score": self.supersession_score,
            "relation_probability": self.relation_probability,
            "escalation_branch": self.escalation_branch,
            "escalation_decision": self.escalation_decision,
            "s1_risk_score": self.s1_risk_score,
            "s2_risk_score": self.s2_risk_score,
            "escalation_cleared": self.escalation_cleared,
            "s1_clear_keep": self.s1_clear_keep,
            "s2_archive_candidate": self.s2_archive_candidate,
            "calibration_group": self.calibration_group,
        }


@dataclass
class MemoryManifest:
    """ストアへ適用する判断の指示書。"""

    revision: int
    decisions: List[ManifestDecision]

    def to_dict(self) -> Dict[str, Any]:
        """JSON 化可能な辞書へ変換する。"""
        return {
            "revision": self.revision,
            "decisions": [d.to_dict() for d in self.decisions],
        }


@dataclass(frozen=True)
class StoreCapabilities:
    """ストアが何を保証できるか（アダプタの自己申告）。"""

    bitemporal: bool
    physical_delete: bool
    transactional_apply: bool
    max_entries: Optional[int] = None


@runtime_checkable
class MemoryStore(Protocol):
    """記憶ストアの最小契約（5 メソッド）。

    キュレーション層はこの契約だけに依存する。
    """

    def list_entries(self, include_inactive: bool = False) -> List[MemoryEntry]:
        """現在のエントリ一覧を返す（既定は active のみ）。"""
        ...

    def read(self, entry_id: str) -> Optional[MemoryEntry]:
        """ID 指定で 1 件読む。存在しなければ None。"""
        ...

    def apply(self, manifest: MemoryManifest) -> Dict[str, Any]:
        """マニフェストを適用し、適用サマリを返す。

        Raises:
            StaleRevisionError: revision が現在値と一致しない。
        """
        ...

    def delete(self, entry_id: str, physical: bool = False) -> Dict[str, Any]:
        """削除する。既定は論理削除、physical=True は derived_from の子孫にも伝播する。"""
        ...

    def capabilities(self) -> StoreCapabilities:
        """このストアの保証範囲を返す。"""
        ...


class FileMemoryStore:
    """Markdown＋マニフェスト JSON のファイル型ストア（MVP ネイティブ実装）。

    書き込みは一時ファイル→os.replace の原子置換で行い、適用前にジャーナルへ記録する。
    """

    def __init__(self, root: Path) -> None:
        """ルートディレクトリを初期化する。

        Args:
            root: ストアのルート。entries/ と manifest.json を作成する。
        """
        self._root = Path(root)
        self._entries_dir = self._root / "entries"
        self._manifest_path = self._root / "manifest.json"
        self._journal_path = self._root / ".sys1_undo_log.json"
        self._entries_dir.mkdir(parents=True, exist_ok=True)
        if not self._manifest_path.exists():
            self._save_manifest(
                {"schema_version": SCHEMA_VERSION, "revision": 0, "status": {}, "tombstones": {}}
            )

    # --- 内部ヘルパ -------------------------------------------------
    def _load_manifest(self) -> Dict[str, Any]:
        return json.loads(self._manifest_path.read_text(encoding="utf-8"))

    def _save_manifest(self, manifest: Dict[str, Any]) -> None:
        fd, tmp = self._atomic_tmp(self._manifest_path)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self._manifest_path)

    def _atomic_tmp(self, target: Path) -> Tuple[int, str]:
        import tempfile

        return tempfile.mkstemp(dir=str(target.parent), prefix=target.name + ".", suffix=".tmp")

    def _entry_path(self, entry_id: str) -> Path:
        return self._entries_dir / f"{entry_id}.md"

    def _write_entry(self, entry: MemoryEntry) -> None:
        path = self._entry_path(entry.id)
        fd, tmp = self._atomic_tmp(path)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("---\n")
            fh.write(json.dumps(entry.to_dict(), ensure_ascii=False))
            fh.write("\n---\n\n")
            fh.write(entry.text)
        os.replace(tmp, path)

    def _parse_entry_file(self, path: Path) -> MemoryEntry:
        raw = path.read_text(encoding="utf-8")
        if not raw.startswith("---\n"):
            raise InvalidEntryError(f"missing metadata header: {path.name}")
        _, meta, body = raw.split("---", 2)
        data = json.loads(meta)
        data.setdefault("text", body.strip())
        entry = MemoryEntry.from_dict(data)
        entry.validate()
        return entry

    def _journal(self, record: Dict[str, Any]) -> None:
        log = json.loads(self._journal_path.read_text(encoding="utf-8")) if self._journal_path.exists() else []
        log.append(record)
        self._journal_path.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")

    def _unlink(self, path: Path) -> None:
        """ファイルを削除する（テストから差し替え可能なフック）。"""
        path.unlink()

    def recover(self) -> Dict[str, Any]:
        """未完了のトランザクションから整合状態へ復旧する。

        物理削除は「マニフェスト保存 → ファイル削除」の順で行うため、
        途中で落ちても削除の続きを再実行できる（冪等）。マニフェスト保存前の
        適用はディスク上に何も残していないので、そのまま何もしない。

        Returns:
            復旧内容のサマリ。
        """
        if not self._journal_path.exists():
            return {"completed_deletes": 0, "discarded_apply_records": 0}
        log = json.loads(self._journal_path.read_text(encoding="utf-8"))
        manifest = self._load_manifest()
        completed = 0
        discarded = 0
        for rec in log:
            if rec.get("op") == "physical_delete":
                if int(manifest["revision"]) >= int(rec["revision_after"]):
                    for aid in rec.get("affected", []):
                        path = self._entry_path(aid)
                        if path.exists():
                            self._unlink(path)
                            completed += 1
                # マニフェスト保存前なら何も削除されていない（no-op）
            elif rec.get("op") == "apply" and int(manifest["revision"]) == int(rec["revision_before"]):
                # マニフェスト保存前に落ちた適用 → ディスク上は未変更
                discarded += 1
        return {"completed_deletes": completed, "discarded_apply_records": discarded}

    def undo_last_apply(self) -> Dict[str, Any]:
        """直近のマニフェスト適用を巻き戻す（物理削除は対象外）。

        Returns:
            復元件数と新しい revision。
        """
        if not self._journal_path.exists():
            return {"restored": 0, "reason": "no journal"}
        log = json.loads(self._journal_path.read_text(encoding="utf-8"))
        last = next((rec for rec in reversed(log) if rec.get("op") == "apply"), None)
        if last is None:
            return {"restored": 0, "reason": "no apply record"}
        manifest = self._load_manifest()
        if int(manifest["revision"]) != int(last["revision_after"]):
            return {"restored": 0, "reason": "journal is not at the current revision"}
        restored = len(last.get("status_after", {}))
        manifest["status"] = last["status_before"]
        manifest["revision"] = int(manifest["revision"]) + 1
        self._save_manifest(manifest)
        return {"restored": restored, "revision": manifest["revision"]}

    def put(self, entry: MemoryEntry) -> None:
        """エントリを書き込む補助メソッド（契約外・ハーネスやテスト用）。"""
        entry.validate()
        existing = {e.id: e for e in self.list_entries(include_inactive=True)}
        if entry.id in existing:
            raise InvalidEntryError(f"entry already exists: {entry.id}")
        # DAG 検査（祖先を辿って循環を検出）
        ancestors: set = set()
        stack = list(entry.derived_from)
        while stack:
            cur = stack.pop()
            if cur == entry.id:
                raise CycleError(f"cycle detected via {cur!r}")
            if cur in ancestors:
                continue
            ancestors.add(cur)
            parent = existing.get(cur)
            if parent:
                stack.extend(parent.derived_from)
        self._write_entry(entry)

    # --- 契約 5 メソッド ---------------------------------------------
    def list_entries(
        self,
        include_inactive: bool = False,
        as_of: Optional[str] = None,
        include_overridden: bool = False,
    ) -> List[MemoryEntry]:
        """エントリ一覧（既定は active のみ）を返す。

        ``as_of`` 指定時は半開区間 ``[valid_from, valid_to)`` の時間有効ビューを返し、
        期限内の期間限定例外（override_of）がある場合は、既定エントリを隠して
        例外側を有効として返す（``include_overridden=True`` は監査用に両方返す）。
        """
        as_of_dt = parse_timestamp_utc(as_of) if as_of is not None else None
        manifest = self._load_manifest()
        out: List[MemoryEntry] = []
        for path in sorted(self._entries_dir.glob("*.md")):
            entry = self._parse_entry_file(path)
            status = manifest["status"].get(entry.id, {}).get("status", "active")
            entry.status = status
            if not include_inactive and status != "active":
                continue
            if as_of_dt is not None:
                if status != "active":
                    continue
                try:
                    if not entry_time_active(entry, as_of_dt):
                        continue
                except ValueError:
                    continue
            out.append(entry)

        if as_of_dt is not None:
            ids_now = {e.id for e in out}
            # 参照先が不在・自己参照の override は有効ビューで無視する（ストアは変更しない）
            out = [
                e
                for e in out
                if not e.override_of or (e.override_of != e.id and e.override_of in ids_now)
            ]
        if as_of_dt is not None and not include_overridden:
            ids = {e.id for e in out}
            overridden: set[str] = set()
            for e in out:
                if e.override_of and e.override_of != e.id and e.override_of in ids:
                    overridden.add(e.override_of)
            if overridden:
                out = [e for e in out if e.id not in overridden]
        return out

    def list_entries_as_of(
        self,
        as_of: str,
        *,
        include_overridden: bool = False,
    ) -> List[MemoryEntry]:
        """``as_of`` 時点の有効ビューを返す便利メソッド。"""
        return self.list_entries(as_of=as_of, include_overridden=include_overridden)

    def read(self, entry_id: str) -> Optional[MemoryEntry]:
        """ID 指定で 1 件読む（状態に関係なく）。"""
        path = self._entry_path(entry_id)
        if not path.exists():
            return None
        entry = self._parse_entry_file(path)
        manifest = self._load_manifest()
        entry.status = manifest["status"].get(entry.id, {}).get("status", "active")
        return entry

    def apply(self, manifest: MemoryManifest) -> Dict[str, Any]:
        """マニフェストを適用する（楽観ロック＋ジャーナル）。"""
        current = self._load_manifest()
        if manifest.revision != int(current["revision"]):
            raise StaleRevisionError(
                f"revision mismatch: expected {manifest.revision}, store has {current['revision']}"
            )
        before = json.loads(json.dumps(current))
        counts: Dict[str, int] = {}
        for dec in manifest.decisions:
            if self.read(dec.entry_id) is None:
                continue
            status = {"keep": "active", "archive": "archived", "exclude": "excluded", "quarantine": "quarantined"}[dec.action]
            current["status"][dec.entry_id] = {
                "status": status,
                "superseded_by": dec.superseded_by,
                "reason": dec.reason,
                "relation": dec.relation,
                "needs_review": bool(dec.needs_review),
                "hold_reason": dec.hold_reason,
                "supersession_score": dec.supersession_score,
                "relation_probability": dec.relation_probability,
                "escalation_branch": getattr(dec, "escalation_branch", None),
                "escalation_decision": getattr(dec, "escalation_decision", None),
                "s1_risk_score": getattr(dec, "s1_risk_score", None),
                "s2_risk_score": getattr(dec, "s2_risk_score", None),
                "escalation_cleared": bool(getattr(dec, "escalation_cleared", False)),
                "s1_clear_keep": getattr(dec, "s1_clear_keep", None),
                "s2_archive_candidate": getattr(dec, "s2_archive_candidate", None),
                "calibration_group": getattr(dec, "calibration_group", None),
            }
            counts[dec.action] = counts.get(dec.action, 0) + 1
        current["revision"] = int(current["revision"]) + 1
        self._journal(
            {"op": "apply", "revision_before": before["revision"], "revision_after": current["revision"],
             "status_before": before["status"], "status_after": current["status"]}
        )
        self._save_manifest(current)
        return {"applied": sum(counts.values()), "by_action": counts, "revision": current["revision"]}

    def delete(self, entry_id: str, physical: bool = False) -> Dict[str, Any]:
        """削除する。既定は論理削除（検索・注入から除外、本文は残す）。"""
        manifest = self._load_manifest()
        entry = self.read(entry_id)
        if entry is None:
            return {"deleted": 0, "reason": "not found"}
        if not physical:
            manifest["status"][entry_id] = {"status": "excluded", "superseded_by": None, "reason": "logical delete"}
            manifest["revision"] = int(manifest["revision"]) + 1
            self._journal({"op": "logical_delete", "id": entry_id})
            self._save_manifest(manifest)
            return {"deleted": 1, "physical": False, "cascade": []}

        # 物理削除: derived_from の逆辺を BFS して子孫を集める
        children: Dict[str, List[str]] = {}
        for it in self.list_entries(include_inactive=True):
            for parent in it.derived_from:
                children.setdefault(parent, []).append(it.id)
        affected: List[str] = []
        queue, seen = [entry_id], set()
        while queue:
            cur = queue.pop(0)
            if cur in seen:
                continue
            seen.add(cur)
            affected.append(cur)
            queue.extend(children.get(cur, []))

        manifest_before = json.loads(json.dumps(manifest))
        for aid in affected:
            manifest["status"].pop(aid, None)
            manifest["tombstones"][aid] = {"deleted_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"), "reason": "physical delete", "root": entry_id}
        manifest["revision"] = int(manifest["revision"]) + 1
        self._journal({"op": "physical_delete", "root": entry_id, "affected": affected,
                       "revision_before": manifest_before["revision"], "revision_after": manifest["revision"]})
        # マニフェストを先に確定させる（途中で落ちても recover() が削除を再実行できる）
        self._save_manifest(manifest)
        for aid in affected:
            path = self._entry_path(aid)
            if path.exists():
                self._unlink(path)
        return {
            "deleted": len(affected),
            "physical": True,
            "cascade": affected[1:],
            "affected": affected,
            "deleted_ids": affected,
            "remaining_descendants": 0,
            "irreversible": True,
        }

    def purge(self, entry_id: str, dry_run: bool = True) -> Dict[str, Any]:
        """``purge(self, entry_id, dry_run)`` への委譲メソッド。"""
        return purge(self, entry_id, dry_run=dry_run)

    def capabilities(self) -> StoreCapabilities:
        """ファイル型は双時間・物理削除・トランザクション適用をサポートする。"""
        return StoreCapabilities(bitemporal=True, physical_delete=True, transactional_apply=True)


def _derived_descendants(store: MemoryStore, entry_id: str) -> List[str]:
    """entry_id を祖先とする derived_from 子孫 ID を BFS 順で返す（重複なし）。"""
    children: Dict[str, List[str]] = {}
    for it in store.list_entries(include_inactive=True):
        for parent in it.derived_from:
            children.setdefault(parent, []).append(it.id)
    descendants: List[str] = []
    queue: List[str] = []
    seen: set[str] = {entry_id}
    for child in children.get(entry_id, []):
        if child not in seen:
            seen.add(child)
            queue.append(child)
    while queue:
        cur = queue.pop(0)
        descendants.append(cur)
        for child in children.get(cur, []):
            if child not in seen:
                seen.add(child)
                queue.append(child)
    return descendants


def purge(store: MemoryStore, entry_id: str, dry_run: bool = True) -> Dict[str, Any]:
    """エントリを物理削除し、derived_from DAG の全派生ノードへ伝播する。

    Args:
        store: 対象の記憶ストア。
        entry_id: 削除対象のルートエントリ ID。
        dry_run: True（既定）は削除計画のみを返しファイルを変更しない。
            False のときのみ物理削除を実行する（復元不能）。

    Returns:
        dry_run 計画または物理削除結果の辞書。物理削除は irreversible=True を明示する。
    """
    root = store.read(entry_id)
    warning = (
        "dry_run: no files were changed. Physical purge is irreversible and cascades to all "
        "derived_from descendants; pass dry_run=false / --apply to execute."
    )
    if root is None:
        return {
            "found": False,
            "entry_id": entry_id,
            "dry_run": bool(dry_run),
            "target_ids": [],
            "descendant_ids": [],
            "would_delete": 0,
            "deleted": 0,
            "deleted_ids": [],
            "remaining_descendants": 0,
            "irreversible": True,
            "warning": warning,
        }
    descendants = _derived_descendants(store, entry_id)
    target_ids = [entry_id, *descendants]
    if dry_run:
        return {
            "found": True,
            "entry_id": entry_id,
            "dry_run": True,
            "target_ids": target_ids,
            "descendant_ids": descendants,
            "would_delete": len(target_ids),
            "deleted": 0,
            "deleted_ids": [],
            "remaining_descendants": len(descendants),
            "irreversible": True,
            "warning": warning,
        }

    res = store.delete(entry_id, physical=True)
    deleted_ids = list(res.get("affected") or [entry_id, *res.get("cascade", [])])
    remaining = sum(1 for d in descendants if store.read(d) is not None)
    return {
        "found": True,
        "entry_id": entry_id,
        "dry_run": False,
        "target_ids": target_ids,
        "descendant_ids": descendants,
        "would_delete": len(target_ids),
        "deleted": len(deleted_ids),
        "deleted_ids": deleted_ids,
        "remaining_descendants": remaining,
        "irreversible": True,
        "warning": (
            "Physical deletion executed. This operation is irreversible and cascaded to all "
            "derived_from descendants."
        ),
    }
