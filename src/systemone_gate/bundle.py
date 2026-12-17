"""Paper 4 軽量バンドル JSON のシリアライズ・検証（純粋コア）。

- 秘密情報フィールドを拒否する（API キー・トークン等の値は書かない）。
- canonical JSON（sort_keys, UTF-8, 区切り固定）と SHA-256 ハッシュで差分監査可能。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List

BUNDLE_VERSION = "p4-bundle-1.0"
_REQUIRED_KEYS = (
    "bundle_version",
    "bundle_id",
    "rules",
    "checklist",
    "evidence_manifest",
    "conformal",
    "maturity",
    "providers",
    "pricing",
)
_SECRET_KEY_NAMES = {
    "api_key",
    "apikey",
    "secret",
    "token",
    "access_token",
    "accesstoken",
    "password",
    "authorization",
    "credentials",
}


class BundleValidationError(ValueError):
    """バンドル JSON のスキーマ違反・ハッシュ不一致・秘密情報混入。"""


def _check_no_secrets(value: Any, path: str = "$") -> None:
    """秘密情報を意味するキーが含まれていないか再帰検査する。"""
    if isinstance(value, dict):
        for key, child in value.items():
            key_l = str(key).lower()
            if key_l in _SECRET_KEY_NAMES or key_l.endswith("_api_key") or key_l.endswith("_secret"):
                raise BundleValidationError(f"Secret-like field is not allowed in bundle: {path}.{key}")
            _check_no_secrets(child, f"{path}.{key}")
    elif isinstance(value, list):
        for i, child in enumerate(value):
            _check_no_secrets(child, f"{path}[{i}]")


def canonical_json(data: Any) -> str:
    """決定的な canonical JSON 文字列を返す。"""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def compute_bundle_hash(data: Dict[str, Any]) -> str:
    """``bundle_hash`` フィールドを除いた canonical JSON の SHA-256 を返す。"""
    payload = dict(data)
    payload.pop("bundle_hash", None)
    digest = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


@dataclass
class GateBundle:
    """ゲートキーパー軽量バンドル（決定論ルール・チェックリスト・根拠・較正・成熟度）。"""

    bundle_version: str = BUNDLE_VERSION
    bundle_id: str = "default"
    created_at_utc: str = ""
    rules: List[Dict[str, Any]] = field(default_factory=list)
    checklist: Dict[str, Any] = field(default_factory=dict)
    evidence_manifest: Dict[str, Any] = field(default_factory=lambda: {"entries": []})
    conformal: Dict[str, Any] = field(default_factory=dict)
    maturity: Dict[str, Any] = field(default_factory=dict)
    providers: Dict[str, Any] = field(default_factory=dict)
    pricing: Dict[str, Any] = field(default_factory=dict)
    bundle_hash: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """JSON 化可能な辞書へ変換する。"""
        return {
            "bundle_version": self.bundle_version,
            "bundle_id": self.bundle_id,
            "created_at_utc": self.created_at_utc,
            "rules": self.rules,
            "checklist": self.checklist,
            "evidence_manifest": self.evidence_manifest,
            "conformal": self.conformal,
            "maturity": self.maturity,
            "providers": self.providers,
            "pricing": self.pricing,
            "bundle_hash": self.bundle_hash,
        }

    @classmethod
    def default(cls, bundle_id: str = "default") -> "GateBundle":
        """最小の有効バンドルを返す（テスト・サンプル用）。"""
        return cls(
            bundle_id=bundle_id,
            evidence_manifest={"entries": []},
            conformal={"alpha_primary": 0.05, "alpha_secondary": 0.01, "thresholds": {}, "n_calibration": 0},
            maturity={"level": "L1_SHADOW", "policy": {}},
            providers={"decision": "mock", "system2": "mock", "env_refs": []},
            pricing={},
        )

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "GateBundle":
        """辞書から復元し、必須キー・秘密情報・ハッシュを検証する。"""
        if not isinstance(data, dict):
            raise BundleValidationError("bundle must be a JSON object")
        _check_no_secrets(data)
        missing = [k for k in _REQUIRED_KEYS if k not in data]
        if missing:
            raise BundleValidationError(f"Missing required bundle keys: {missing}")
        if not isinstance(data.get("rules"), list):
            raise BundleValidationError("rules must be a list")
        for key in ("checklist", "evidence_manifest", "conformal", "maturity", "providers", "pricing"):
            if not isinstance(data.get(key), dict):
                raise BundleValidationError(f"{key} must be an object")
        version = str(data.get("bundle_version", ""))
        if not version.startswith("p4-bundle-"):
            raise BundleValidationError(f"Unsupported bundle_version: {version!r}")
        bundle_hash = str(data.get("bundle_hash", "") or "")
        if bundle_hash and bundle_hash != compute_bundle_hash(data):
            raise BundleValidationError("bundle_hash mismatch")
        return cls(
            bundle_version=version,
            bundle_id=str(data.get("bundle_id", "default")),
            created_at_utc=str(data.get("created_at_utc", "")),
            rules=list(data["rules"]),
            checklist=dict(data["checklist"]),
            evidence_manifest=dict(data["evidence_manifest"]),
            conformal=dict(data["conformal"]),
            maturity=dict(data["maturity"]),
            providers=dict(data["providers"]),
            pricing=dict(data["pricing"]),
            bundle_hash=bundle_hash,
        )


def serialize_bundle(bundle: GateBundle) -> str:
    """バンドルへ ``bundle_hash`` を付与し canonical JSON 文字列を返す。"""
    data = bundle.to_dict()
    data["bundle_hash"] = compute_bundle_hash(data)
    return canonical_json(data)


def parse_bundle(text: str) -> GateBundle:
    """canonical JSON 文字列から GateBundle を復元・検証する。"""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise BundleValidationError(f"Invalid bundle JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise BundleValidationError("bundle must be a JSON object")
    bundle_hash = str(data.get("bundle_hash", "") or "")
    if not bundle_hash:
        raise BundleValidationError("bundle_hash is required when parsing a serialized bundle")
    if bundle_hash != compute_bundle_hash(data):
        raise BundleValidationError("bundle_hash mismatch")
    return GateBundle.from_dict(data)


def finalize_bundle(bundle: GateBundle) -> GateBundle:
    """``bundle_hash`` を計算してセットした新しい GateBundle を返す。"""
    data = bundle.to_dict()
    data["bundle_hash"] = compute_bundle_hash(data)
    return GateBundle.from_dict(data)
