"""環境変数および .env ファイルから設定を読み込むモジュール。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ProviderName = Literal["systemone", "gemini", "openai_compat", "bedrock", "mock"]


@dataclass(frozen=True)
class PathfinderConfig:
    """デシジョンモデル接続および探索パラメータ設定。"""

    provider: ProviderName
    endpoint: str
    model: str
    api_key: str
    aws_region: str
    timeout_sec: float
    temperature: float
    prob_epsilon: float
    stop_threshold: float
    max_expansions: int
    max_depth: int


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
    if raw_provider not in ("systemone", "gemini", "openai_compat", "bedrock", "mock"):
        raise ValueError(
            f"Unsupported DECIDER_PROVIDER={raw_provider!r}. "
            "Choose from: systemone, gemini, openai_compat, bedrock, mock"
        )
    provider: ProviderName = raw_provider  # type: ignore[assignment]

    # プロバイダ別のデフォルトエンドポイント・モデル・APIキーフォールバック
    default_endpoint = {
        "systemone": "http://127.0.0.1:8001",
        "gemini": "https://generativelanguage.googleapis.com/v1beta",
        "openai_compat": "https://api.openai.com/v1",
        "bedrock": "",
        "mock": "",
    }[provider]
    default_model = {
        "systemone": "strands-decider-e2b",
        "gemini": "gemini-3.5-flash-lite",
        "openai_compat": "gpt-4o-mini",
        "bedrock": "anthropic.claude-3-5-haiku-20241022-v1:0",
        "mock": "mock",
    }[provider]

    api_key = os.getenv("DECIDER_API_KEY", "").strip()
    if not api_key:
        if provider == "gemini":
            api_key = os.getenv("GEMINI_API_KEY", "").strip()
        elif provider == "openai_compat":
            api_key = os.getenv("OPENAI_API_KEY", "").strip()

    return PathfinderConfig(
        provider=provider,
        endpoint=os.getenv("DECIDER_ENDPOINT", default_endpoint).rstrip("/"),
        model=os.getenv("DECIDER_MODEL", default_model),
        api_key=api_key,
        aws_region=os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "us-east-1")),
        timeout_sec=float(os.getenv("DECIDER_TIMEOUT_SEC", "10.0")),
        temperature=float(os.getenv("DECIDER_TEMPERATURE", "1.0")),
        prob_epsilon=float(os.getenv("DECIDER_PROB_EPSILON", "1e-6")),
        stop_threshold=float(os.getenv("DECIDER_STOP_THRESHOLD", "0.75")),
        max_expansions=int(os.getenv("DECIDER_MAX_EXPANSIONS", "30")),
        max_depth=int(os.getenv("DECIDER_MAX_DEPTH", "5")),
    )
