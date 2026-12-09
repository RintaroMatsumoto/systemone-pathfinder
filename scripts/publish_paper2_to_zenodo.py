#!/usr/bin/env python3
"""Zenodo に Paper 2（Decision Sorting / Open-Set Filing / Pre-RAG Curation）を登録するスクリプト（標準ライブラリのみ）。

Usage:
    # トークンは環境変数 ZENODO_ACCESS_TOKEN、または ../ProjectBase/zenodo_DOI_AccessToken.txt から読込
    py scripts/publish_paper2_to_zenodo.py --dry-run
    py scripts/publish_paper2_to_zenodo.py                # 下書き(draft)を作成してファイルアップロード
    py scripts/publish_paper2_to_zenodo.py --publish      # 公開して DOI を確定発行（取り消し不可）

Note:
    Paper 1 用の publish_to_zenodo.py には手を入れていない。--publish は不可逆なので、
    まずは下書き作成までで止め、Zenodo 上で内容を確認してから公開する。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

ZENODO_API_BASE = "https://zenodo.org/api/deposit/depositions"
ZENODO_SANDBOX_BASE = "https://sandbox.zenodo.org/api/deposit/depositions"

DEFAULT_FILES = [
    "paper/paper2_sort_filing_prerag.tex",
    "paper/references.bib",
    "README.md",
    "experiments/phase5_synthetic_results.json",
    "experiments/phase6_sort_results.json",
    "experiments/phase6_filing_results.json",
    "experiments/phase6_prerag_results.json",
]

METADATA: Dict[str, Any] = {
    "metadata": {
        "title": (
            "Beyond Vectorless Retrieval: Formal Foundations and Failure Boundaries of "
            "Decision Sorting, Open-Set Filing, Active Criterion Elicitation, and "
            "Zero-Manifest Pre-RAG Curation with Calibrated System 1 Models"
        ),
        "upload_type": "publication",
        "publication_type": "preprint",
        "description": (
            "Formal foundations and failure boundaries for decision sorting (pairwise HodgeRank "
            "aggregation with CurlRatio inconsistency bounds), open-set filing of documents "
            "(two-layer normalization), active criterion elicitation (information gain, "
            "Akinator-style questions), and zero-manifest pre-RAG curation with calibrated "
            "System 1 decision models. Includes five proven propositions, Phase 5 synthetic "
            "verification, Phase 6-R revalidation on real documents (sort / filing / pre-RAG "
            "end-to-end), and the primary JSON results. "
            "GitHub: https://github.com/RintaroMatsumoto/systemone-pathfinder"
        ),
        "creators": [
            {
                "name": "Matsumoto, Rintaro",
                "affiliation": "Independent Researcher, Tokyo, Japan",
            }
        ],
        "keywords": [
            "System 1 decision model",
            "Decision Sorting",
            "HodgeRank",
            "Open-Set Filing",
            "Pre-RAG Curation",
            "Active Criterion Elicitation",
        ],
        "license": "cc-by-4.0",
        "related_identifiers": [
            {
                "identifier": "https://github.com/RintaroMatsumoto/systemone-pathfinder",
                "relation": "isSupplementTo",
                "scheme": "url",
            }
        ],
    }
}


def load_token(repo_root: Path) -> str:
    token = os.environ.get("ZENODO_ACCESS_TOKEN", "").strip()
    if token:
        return token
    candidates = [
        repo_root.parent / "ProjectBase" / "zenodo_DOI_AccessToken.txt",
        repo_root / ".env.zenodo",
    ]
    for path in candidates:
        if path.is_file():
            raw = path.read_text(encoding="utf-8").strip()
            for line in raw.splitlines():
                s = line.strip()
                if s.startswith("access_token="):
                    val = s.split("=", 1)[1].strip()
                    if val:
                        return val
            if raw and "\n" not in raw:
                return raw
    print(
        "Error: ZENODO_ACCESS_TOKEN が見つかりません（環境変数または ../ProjectBase/zenodo_DOI_AccessToken.txt）。",
        file=sys.stderr,
    )
    sys.exit(1)


def _json_request(url: str, method: str, token: str, payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"HTTP {exc.code} on {method} {url}: {body}", file=sys.stderr)
        raise


def _upload_file(bucket_url: str, file_path: Path, token: str) -> None:
    target_url = f"{bucket_url.rstrip('/')}/{file_path.name}"
    raw = file_path.read_bytes()
    req = urllib.request.Request(
        target_url,
        data=raw,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/octet-stream",
        },
        method="PUT",
    )
    with urllib.request.urlopen(req, timeout=60.0) as resp:
        if not (200 <= resp.status < 300):
            raise RuntimeError(f"Upload failed for {file_path}: HTTP {resp.status}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Paper 2 の Zenodo 登録（下書き作成まで）")
    parser.add_argument("--sandbox", action="store_true", help="sandbox.zenodo.org を使用")
    parser.add_argument("--publish", action="store_true", help="アップロード後に正式公開し DOI を確定（不可逆）")
    parser.add_argument("--dry-run", action="store_true", help="送信せず対象ファイルとメタデータを表示")
    parser.add_argument("--pdf", type=Path, default=None, help="コンパイル済み paper2.pdf がある場合に追加")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    files: List[Path] = [repo_root / rel for rel in DEFAULT_FILES]
    if args.pdf is not None:
        files.insert(0, args.pdf.resolve())

    missing = [str(p) for p in files if not p.is_file()]
    if missing:
        raise SystemExit(f"Missing files: {missing}")

    if args.dry_run:
        print("[dry-run] Zenodo target:", ZENODO_SANDBOX_BASE if args.sandbox else ZENODO_API_BASE)
        print("[dry-run] Files:", [p.name for p in files])
        print("[dry-run] Metadata:", json.dumps(METADATA, ensure_ascii=False, indent=2))
        return

    token = load_token(repo_root)
    base_url = ZENODO_SANDBOX_BASE if args.sandbox else ZENODO_API_BASE

    print("1. Creating Zenodo deposition...")
    dep = _json_request(base_url, "POST", token, METADATA)
    dep_id = dep["id"]
    bucket_url = dep["links"]["bucket"]
    prereserved_doi = dep.get("metadata", {}).get("prereserve_doi", {}).get("doi", "N/A")
    print(f"   Deposition ID: {dep_id} (Pre-reserved DOI: {prereserved_doi})")

    print("2. Uploading files...")
    for fp in files:
        _upload_file(bucket_url, fp, token)
        print(f"   Uploaded: {fp.name}")

    if args.publish:
        print("3. Publishing deposition (minting DOI)...")
        pub = _json_request(f"{base_url}/{dep_id}/actions/publish", "POST", token)
        doi = pub.get("doi", prereserved_doi)
        print(f"   Published! DOI: {doi} | URL: https://doi.org/{doi}")
    else:
        print("3. Draft saved (not published yet). Review on Zenodo or re-run with --publish.")
        print(f"   Draft URL: {dep.get('links', {}).get('html', '')}")


if __name__ == "__main__":
    main()
