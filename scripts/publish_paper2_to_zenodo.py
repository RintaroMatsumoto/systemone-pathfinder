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
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Set

ZENODO_API_BASE = "https://zenodo.org/api/deposit/depositions"
ZENODO_SANDBOX_BASE = "https://sandbox.zenodo.org/api/deposit/depositions"

DEFAULT_FILES = [
    "paper/paper2_sort_filing_prerag.pdf",
    "paper/paper2_sort_filing_prerag.tex",
    "paper/references.bib",
    "README.md",
    "experiments/phase5_synthetic_results.json",
    "experiments/phase6_sort_results_seeds10_full.json",
    "experiments/phase6_filing_results.json",
    "experiments/phase6_prerag_results.json",
    "experiments/v032_hybrid_prerag_results.json",
]

METADATA: Dict[str, Any] = {
    "metadata": {
        "title": (
            "Beyond Vectorless Retrieval: Formal Foundations and Failure Boundaries of "
            "Decision Sorting, Open-Set Filing, Active Criterion Elicitation, and "
            "Zero-Manifest Pre-RAG Curation with Calibrated System 1 Models"
        ),
        "version": "3.0",
        "publication_date": "2026-12-16",
        "upload_type": "publication",
        "publication_type": "preprint",
        "description": (
            "Rev. 3 (10-seed sorting expansion + hybrid on-prem/cloud Pre-RAG curation). "
            "Formal foundations and failure boundaries for decision sorting (pairwise HodgeRank "
            "aggregation with CurlRatio inconsistency bounds), open-set filing of documents "
            "(two-layer normalization), active criterion elicitation (information gain, "
            "Akinator-style questions), and zero-manifest pre-RAG curation with calibrated "
            "System 1 decision models. Includes five proven propositions, Phase 5 synthetic "
            "verification, Phase 6-R revalidation on real documents (10-seed Task T1/T2 sort, "
            "Open-Set filing, Pre-RAG E2E, hybrid Exp R2), compiled PDF, and primary JSON results. "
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


def _json_request(
    url: str,
    method: str,
    token: str,
    payload: Dict[str, Any] | None = None,
    attempts: int = 4,
) -> Dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    for attempt in range(attempts):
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
            with urllib.request.urlopen(req, timeout=90.0) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                wait = 3 * (attempt + 1)
                print(f"   HTTP {exc.code} on {method} {url}; retrying in {wait}s...", flush=True)
                time.sleep(wait)
                continue
            print(f"HTTP {exc.code} on {method} {url}: {body}", file=sys.stderr, flush=True)
            raise
        except (TimeoutError, OSError, urllib.error.URLError) as exc:
            if attempt < attempts - 1:
                wait = 3 * (attempt + 1)
                print(f"   Transient error ({exc}) on {method} {url}; retrying in {wait}s...", flush=True)
                time.sleep(wait)
                continue
            raise
    raise RuntimeError("unreachable")


def _upload_file(bucket_url: str, file_path: Path, token: str, attempts: int = 4) -> None:
    target_url = f"{bucket_url.rstrip('/')}/{file_path.name}"
    raw = file_path.read_bytes()
    for attempt in range(attempts):
        req = urllib.request.Request(
            target_url,
            data=raw,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/octet-stream",
            },
            method="PUT",
        )
        try:
            with urllib.request.urlopen(req, timeout=90.0) as resp:
                if 200 <= resp.status < 300:
                    return
                raise RuntimeError(f"Upload failed for {file_path}: HTTP {resp.status}")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                wait = 3 * (attempt + 1)
                print(f"   HTTP {exc.code} uploading {file_path.name}; retrying in {wait}s...", flush=True)
                time.sleep(wait)
                continue
            print(f"HTTP {exc.code} uploading {file_path.name}: {body}", file=sys.stderr, flush=True)
            raise
        except (TimeoutError, OSError, urllib.error.URLError):
            if attempt < attempts - 1:
                wait = 3 * (attempt + 1)
                print(f"   Timeout/network error uploading {file_path.name}; retrying in {wait}s...", flush=True)
                time.sleep(wait)
                continue
            raise


def _delete_deposition_file(base_url: str, dep_id: int, file_id: str, token: str, attempts: int = 4) -> None:
    """新バージョン下書きに引き継がれた旧ファイルを削除する。"""
    for attempt in range(attempts):
        req = urllib.request.Request(
            f"{base_url}/{dep_id}/files/{file_id}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            method="DELETE",
        )
        try:
            with urllib.request.urlopen(req, timeout=90.0) as resp:
                if 200 <= resp.status < 300:
                    return
                raise RuntimeError(f"Delete failed for file {file_id}: HTTP {resp.status}")
        except (TimeoutError, OSError, urllib.error.URLError) as exc:
            if attempt < attempts - 1:
                wait = 3 * (attempt + 1)
                print(f"   Transient error deleting {file_id} ({exc}); retrying in {wait}s...", flush=True)
                time.sleep(wait)
                continue
            raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Paper 2 の Zenodo 登録・新バージョン更新（下書き作成まで）")
    parser.add_argument("--sandbox", action="store_true", help="sandbox.zenodo.org を使用")
    parser.add_argument("--publish", action="store_true", help="アップロード後に正式公開し DOI を確定（不可逆）")
    parser.add_argument("--dry-run", action="store_true", help="送信せず対象ファイルとメタデータを表示")
    parser.add_argument(
        "--new-version-of",
        type=int,
        default=None,
        help="既存 Zenodo レコード ID から新バージョン下書きを作成（例: Paper 2 現行最新 = 25112442）",
    )
    parser.add_argument("--resume-draft", type=int, default=None, help="既存ドラフト ID の未アップロード分を再開")
    parser.add_argument("--pdf", type=Path, default=None, help="追加または差し替えるコンパイル済み PDF パス")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    files: List[Path] = [repo_root / rel for rel in DEFAULT_FILES]
    if args.pdf is not None:
        pdf_resolved = args.pdf.resolve()
        if pdf_resolved not in [p.resolve() for p in files]:
            files.insert(0, pdf_resolved)

    missing = [str(p) for p in files if not p.is_file()]
    if missing:
        raise SystemExit(f"Missing files: {missing}")

    if args.dry_run:
        print("[dry-run] Zenodo target:", ZENODO_SANDBOX_BASE if args.sandbox else ZENODO_API_BASE)
        if args.new_version_of is not None:
            print(f"[dry-run] Mode: newversion of existing deposition {args.new_version_of}")
        else:
            print("[dry-run] Mode: create new deposition")
        print("[dry-run] Files:", [p.name for p in files])
        print("[dry-run] Metadata:", json.dumps(METADATA, ensure_ascii=False, indent=2))
        return

    token = load_token(repo_root)
    base_url = ZENODO_SANDBOX_BASE if args.sandbox else ZENODO_API_BASE

    existing_names: Set[str] = set()
    if args.resume_draft is not None:
        print(f"1. Resuming Zenodo draft {args.resume_draft}...", flush=True)
        dep = _json_request(f"{base_url}/{args.resume_draft}", "GET", token)
        dep_id = dep["id"]
        bucket_url = dep["links"]["bucket"]
        existing_names = {str(f.get("filename")) for f in (dep.get("files") or [])}
        print(f"   Already uploaded ({len(existing_names)}): {sorted(existing_names)}", flush=True)
    elif args.new_version_of is not None:
        print(f"1. Creating new version draft from deposition {args.new_version_of}...", flush=True)
        nv = _json_request(f"{base_url}/{args.new_version_of}/actions/newversion", "POST", token)
        latest_draft_url = nv.get("links", {}).get("latest_draft")
        if not latest_draft_url:
            raise RuntimeError("latest_draft link not returned by Zenodo newversion action")
        dep = _json_request(latest_draft_url, "GET", token)
        dep_id = dep["id"]
        bucket_url = dep["links"]["bucket"]
        for old_file in dep.get("files") or []:
            _delete_deposition_file(base_url, dep_id, str(old_file["id"]), token)
        merged_meta = dict(dep.get("metadata") or {})
        merged_meta.update(METADATA["metadata"])
        dep = _json_request(f"{base_url}/{dep_id}", "PUT", token, {"metadata": merged_meta})
    else:
        print("1. Creating Zenodo deposition...", flush=True)
        dep = _json_request(base_url, "POST", token, METADATA)
        dep_id = dep["id"]
        bucket_url = dep["links"]["bucket"]

    prereserved_doi = dep.get("metadata", {}).get("prereserve_doi", {}).get("doi", "N/A")
    print(f"   Deposition ID: {dep_id} (Pre-reserved DOI: {prereserved_doi})", flush=True)

    print("2. Uploading files...", flush=True)
    for fp in files:
        if fp.name in existing_names:
            print(f"   Skipped (exists): {fp.name}", flush=True)
            continue
        _upload_file(bucket_url, fp, token)
        print(f"   Uploaded: {fp.name}", flush=True)

    if args.publish:
        print("3. Publishing deposition (minting DOI)...", flush=True)
        pub = _json_request(f"{base_url}/{dep_id}/actions/publish", "POST", token)
        doi = pub.get("doi", prereserved_doi)
        conceptdoi = pub.get("conceptdoi", "N/A")
        print(f"   Published! DOI: {doi} | Concept DOI: {conceptdoi} | URL: https://doi.org/{doi}", flush=True)
    else:
        print("3. Draft saved (not published yet). Review on Zenodo or re-run with --publish.", flush=True)
        print(f"   Draft URL: {dep.get('links', {}).get('html', '')}", flush=True)


if __name__ == "__main__":
    main()
