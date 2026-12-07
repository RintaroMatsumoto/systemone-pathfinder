"""環境変数および .env ファイルから設定を読み込むモジュール。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PathfinderConfig:
    """デシジョンモデル接続および探索パラメータ設定。"""

    endpoint: str
    model: str
    api_key: str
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
        project_root: .env を探索するルートディレクトリ。未指定時はカレントの親等を参照。

    Returns:
        PathfinderConfig インスタンス。
    """
    if project_root is not None:
        load_dotenv(project_root / ".env")
    else:
        load_dotenv(Path.cwd() / ".env")

    return PathfinderConfig(
        endpoint=os.getenv("DECIDER_ENDPOINT", "http://127.0.0.1:8001").rstrip("/"),
        model=os.getenv("DECIDER_MODEL", "strands-decider-e2b"),
        api_key=os.getenv("DECIDER_API_KEY", ""),
        timeout_sec=float(os.getenv("DECIDER_TIMEOUT_SEC", "5.0")),
        temperature=float(os.getenv("DECIDER_TEMPERATURE", "1.0")),
        prob_epsilon=float(os.getenv("DECIDER_PROB_EPSILON", "1e-6")),
        stop_threshold=float(os.getenv("DECIDER_STOP_THRESHOLD", "0.75")),
        max_expansions=int(os.getenv("DECIDER_MAX_EXPANSIONS", "30")),
        max_depth=int(os.getenv("DECIDER_MAX_DEPTH", "5")),
    )
