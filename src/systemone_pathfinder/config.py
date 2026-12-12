"""環境変数および .env ファイルから設定を読み込むモジュール。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ProviderName = Literal["systemone", "gemini", "mock"]


@dataclass(frozen=True)
class PathfinderConfig:
    """デシジョンモデル接続および探索パラメータ設定。"""

    provider: ProviderName
    endpoint: str
    model: str
    api_key: str
    timeout_sec: float
    temperature: float
    prob_epsilon: float
    stop_threshold: float
    max_expansions: int
    max_depth: int
    bypass_proxy: bool | None = None
    min_interval_sec: float = 0.0


def load_dotenv(env_path: Path) -> None:
    """指定された .env ファイルを読み込み、未設定の環境変数へ反映する。

    Args:
        env_path: 読み込む .env ファイルのパス。
    """
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _parse_bool_env(raw: str, name: str) -> bool | None:
    """環境変数の真偽値を解析する（空文字は None を返す）。"""
    val = raw.strip().lower()
    if val == "":
        return None
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"Invalid {name}={raw!r}. Use 1/true/yes/on or 0/false/no/off.")


def _stage3_defaults(provider: ProviderName) -> tuple[str, str]:
    """Stage 3 のプロバイダ別既定 (endpoint, model) を返す。"""
    endpoint = {
        "systemone": "http://127.0.0.1:8001",
        "gemini": "https://generativelanguage.googleapis.com/v1beta",
        "mock": "",
    }[provider]
    model = {
        "systemone": "strands-decider-e2b",
        "gemini": "gemini-decision-1",
        "mock": "mock",
    }[provider]
    return endpoint, model


def load_stage3_config(
    project_root: Path | None = None,
    *,
    provider_override: str | None = None,
    endpoint_override: str | None = None,
    model_override: str | None = None,
) -> PathfinderConfig | None:
    """Stage 3（上位モデル）用の設定を環境変数から読み込む。

    `DECIDER_STAGE3_PROVIDER`（または `provider_override`）が未設定なら None（ハイブリッド無効）を返す。

    Args:
        project_root: .env を探索するルートディレクトリ。未指定時はカレントを参照。
        provider_override: CLI 引数等によるプロバイダ上書き（環境変数は変更しない）。
        endpoint_override: CLI 引数等による接続先 URL 上書き。
        model_override: CLI 引数等によるモデル名上書き。

    Returns:
        Stage 3 用の PathfinderConfig。未設定時は None。
    """
    if project_root is not None:
        load_dotenv(project_root / ".env")
    else:
        load_dotenv(Path.cwd() / ".env")

    raw_provider = (
        provider_override if provider_override is not None else os.getenv("DECIDER_STAGE3_PROVIDER", "")
    ).strip().lower()
    if not raw_provider:
        return None
    if raw_provider not in ("systemone", "gemini", "mock"):
        raise ValueError(
            f"Unsupported DECIDER_STAGE3_PROVIDER={raw_provider!r}. "
            "Choose from: systemone, gemini, mock"
        )
    provider: ProviderName = raw_provider  # type: ignore[assignment]
    default_endpoint, default_model = _stage3_defaults(provider)

    api_key = os.getenv("DECIDER_STAGE3_API_KEY", "").strip()
    if not api_key and provider == "gemini":
        api_key = os.getenv("GEMINI_API_KEY", "").strip()

    raw_bypass = os.getenv("DECIDER_STAGE3_BYPASS_PROXY", "")
    if raw_bypass.strip() == "":
        bypass_proxy = _parse_bool_env(os.getenv("DECIDER_BYPASS_PROXY", ""), "DECIDER_BYPASS_PROXY")
    else:
        bypass_proxy = _parse_bool_env(raw_bypass, "DECIDER_STAGE3_BYPASS_PROXY")

    raw_interval = os.getenv("DECIDER_STAGE3_MIN_INTERVAL_SEC", "").strip()
    if raw_interval == "":
        min_interval_sec = 0.45 if provider == "gemini" else 0.0
    else:
        min_interval_sec = float(raw_interval)
        if min_interval_sec < 0:
            raise ValueError(
                f"Invalid DECIDER_STAGE3_MIN_INTERVAL_SEC={raw_interval!r}. Must be >= 0."
            )

    timeout_raw = os.getenv("DECIDER_STAGE3_TIMEOUT_SEC", "").strip() or os.getenv(
        "DECIDER_TIMEOUT_SEC", "20.0"
    )

    endpoint = endpoint_override or os.getenv("DECIDER_STAGE3_ENDPOINT") or default_endpoint
    model = model_override or os.getenv("DECIDER_STAGE3_MODEL") or default_model

    return PathfinderConfig(
        provider=provider,
        endpoint=endpoint.rstrip("/"),
        model=model,
        api_key=api_key,
        timeout_sec=float(timeout_raw),
        temperature=float(os.getenv("DECIDER_TEMPERATURE", "1.0")),
        prob_epsilon=float(os.getenv("DECIDER_PROB_EPSILON", "1e-6")),
        stop_threshold=float(os.getenv("DECIDER_STOP_THRESHOLD", "0.75")),
        max_expansions=int(os.getenv("DECIDER_MAX_EXPANSIONS", "30")),
        max_depth=int(os.getenv("DECIDER_MAX_DEPTH", "5")),
        bypass_proxy=bypass_proxy,
        min_interval_sec=min_interval_sec,
    )


def load_stage3_options(
    project_root: Path | None = None,
) -> tuple[Literal["always", "uncertain_only"], bool]:
    """Stage 3 のエスカレーション方式と対称評価フラグを環境変数から読み込む。

    Args:
        project_root: .env を探索するルートディレクトリ。未指定時はカレントを参照。

    Returns:
        (escalation_mode, symmetric_eval)。既定は ("always", False)。
    """
    if project_root is not None:
        load_dotenv(project_root / ".env")
    else:
        load_dotenv(Path.cwd() / ".env")

    raw_mode = os.getenv("DECIDER_STAGE3_ESCALATION", "").strip().lower() or "always"
    if raw_mode not in ("always", "uncertain_only"):
        raise ValueError(
            f"Invalid DECIDER_STAGE3_ESCALATION={raw_mode!r}. Choose from: always, uncertain_only"
        )
    escalation_mode: Literal["always", "uncertain_only"] = raw_mode  # type: ignore[assignment]

    symmetric = _parse_bool_env(os.getenv("DECIDER_STAGE3_SYMMETRIC", ""), "DECIDER_STAGE3_SYMMETRIC")
    return escalation_mode, bool(symmetric)


def load_config(project_root: Path | None = None) -> PathfinderConfig:
    """設定を環境変数（および .env）から構築して返す。

    Args:
        project_root: .env を探索するルートディレクトリ。未指定時はカレントを参照。

    Returns:
        PathfinderConfig インスタンス。
    """
    if project_root is not None:
        load_dotenv(project_root / ".env")
    else:
        load_dotenv(Path.cwd() / ".env")

    raw_provider = os.getenv("DECIDER_PROVIDER", "systemone").strip().lower()
    if raw_provider not in ("systemone", "gemini", "mock"):
        raise ValueError(
            f"Unsupported DECIDER_PROVIDER={raw_provider!r}. "
            "Choose from: systemone, gemini, mock"
        )
    provider: ProviderName = raw_provider  # type: ignore[assignment]

    # プロバイダ別のデフォルトエンドポイント・モデル・APIキーフォールバック
    default_endpoint = {
        "systemone": "http://127.0.0.1:8001",
        "gemini": "https://generativelanguage.googleapis.com/v1beta",
        "mock": "",
    }[provider]
    default_model = {
        "systemone": "strands-decider-e2b",
        "gemini": "gemini-decision-1",
        "mock": "mock",
    }[provider]

    api_key = os.getenv("DECIDER_API_KEY", "").strip()
    if not api_key and provider == "gemini":
        api_key = os.getenv("GEMINI_API_KEY", "").strip()

    # プロキシ迂回: 未設定は自動判定（None のまま create_client に任せる）
    raw_bypass = os.getenv("DECIDER_BYPASS_PROXY", "").strip().lower()
    if raw_bypass == "":
        bypass_proxy: bool | None = None
    elif raw_bypass in ("1", "true", "yes", "on"):
        bypass_proxy = True
    elif raw_bypass in ("0", "false", "no", "off"):
        bypass_proxy = False
    else:
        raise ValueError(
            f"Invalid DECIDER_BYPASS_PROXY={raw_bypass!r}. Use 1/true/yes/on or 0/false/no/off."
        )

    # 最小呼び出し間隔: 未設定は gemini のみ 0.45 秒（QPS 制限対策）
    raw_interval = os.getenv("DECIDER_MIN_INTERVAL_SEC", "").strip()
    if raw_interval == "":
        min_interval_sec = 0.45 if provider == "gemini" else 0.0
    else:
        min_interval_sec = float(raw_interval)
        if min_interval_sec < 0:
            raise ValueError(
                f"Invalid DECIDER_MIN_INTERVAL_SEC={raw_interval!r}. Must be >= 0."
            )

    return PathfinderConfig(
        provider=provider,
        endpoint=os.getenv("DECIDER_ENDPOINT", default_endpoint).rstrip("/"),
        model=os.getenv("DECIDER_MODEL", default_model),
        api_key=api_key,
        timeout_sec=float(os.getenv("DECIDER_TIMEOUT_SEC", "20.0")),
        temperature=float(os.getenv("DECIDER_TEMPERATURE", "1.0")),
        prob_epsilon=float(os.getenv("DECIDER_PROB_EPSILON", "1e-6")),
        stop_threshold=float(os.getenv("DECIDER_STOP_THRESHOLD", "0.75")),
        max_expansions=int(os.getenv("DECIDER_MAX_EXPANSIONS", "30")),
        max_depth=int(os.getenv("DECIDER_MAX_DEPTH", "5")),
        bypass_proxy=bypass_proxy,
        min_interval_sec=min_interval_sec,
    )
