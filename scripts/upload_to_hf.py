#!/usr/bin/env python3
"""Hugging Face に論文・技術記事をアップロードするスクリプト（systemone-pathfinder 用）。

Usage:
    pip install huggingface_hub
    # トークンは HF_TOKEN / HUGGING_FACE 環境変数、または ../ProjectBase/HUGGING_FACE.txt から読込
    py scripts/upload_to_hf.py
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ID = "RintaroMatsumoto/systemone-pathfinder-paper"


def load_hf_token(repo_root: Path) -> str | None:
    for env_key in ("HF_TOKEN", "HUGGING_FACE"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    cand = repo_root.parent / "ProjectBase" / "HUGGING_FACE.txt"
    if cand.is_file():
        raw = cand.read_text(encoding="utf-8").strip()
        for line in raw.splitlines():
            s = line.strip()
            if "=" in s:
                val = s.split("=", 1)[1].strip().strip('"').strip("'")
                if val:
                    return val
            elif s:
                return s
    return None


def main() -> None:
    try:
        from huggingface_hub import HfApi, create_repo
    except ImportError as exc:
        raise SystemExit("Install huggingface_hub first: pip install huggingface_hub") from exc

    repo_root = Path(__file__).resolve().parent.parent
    token = load_hf_token(repo_root)
    api = HfApi(token=token)

    print(f"Creating/checking repository: {REPO_ID}")
    create_repo(repo_id=REPO_ID, repo_type="model", exist_ok=True, private=False, token=token)

    uploads = [
        ("README.md", "README.md"),
        ("paper/main.tex", "paper.tex"),
        ("paper/references.bib", "references.bib"),
        ("articles-en/systemone-pathfinder-en.md", "articles/systemone-pathfinder-en.md"),
        ("experiments/revalidation_summary.json", "revalidation_summary.json"),
    ]
    for local_rel, remote_path in uploads:
        local_path = repo_root / local_rel
        if local_path.is_file():
            api.upload_file(
                path_or_fileobj=str(local_path),
                path_in_repo=remote_path,
                repo_id=REPO_ID,
                repo_type="model",
            )
            print(f"Uploaded: {local_rel} -> {remote_path}")

    print(f"Done: https://huggingface.co/{REPO_ID}")


if __name__ == "__main__":
    main()
