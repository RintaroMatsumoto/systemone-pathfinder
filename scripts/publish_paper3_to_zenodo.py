#!/usr/bin/env python3
"""Zenodo に Paper 3（Sleep-Time Memory Curation）を登録するスクリプト（標準ライブラリのみ）。

Usage:
    # トークンは環境変数 ZENODO_ACCESS_TOKEN、または ../ProjectBase/zenodo_DOI_AccessToken.txt から読込
    py scripts/publish_paper3_to_zenodo.py --dry-run
    py scripts/publish_paper3_to_zenodo.py                # 下書き(draft)を作成してファイルアップロード
    py scripts/publish_paper3_to_zenodo.py --publish      # 公開して DOI を確定発行（取り消し不可）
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
    "paper/paper3_sleep_memory.pdf",
    "paper/paper3_sleep_memory.tex",
    "paper/references.bib",
    "README.md",
    "docs/17_sleep_memory_curation_spec.md",
    "docs/18_sleep_memory_eval_prereg.md",
    "docs/20_memoryagentbench_report.md",
    "docs/21_longmemeval_condition_comparison.md",
    "experiments/longmemeval_68_rule_qa.json",
    "experiments/longmemeval_68_systemone.json",
    "experiments/longmemeval_68_hybrid_uncertain_qa.json",
    "experiments/longmemeval_68_gemini_qa_offset10.json",
    "experiments/longmemeval_68_systemone_temporal_meta_qa.json",
    "experiments/mab_rule_all.json",
    "experiments/mab_e2b_sh_6k.json",
    "experiments/mab_e2b_sh_6k_nogate_prompt.json",
    "experiments/mab_none_sh_6k_qa50.json",
    "experiments/mab_rule_sh_6k_qa50.json",
    "experiments/mab_e2b_sh_6k_qa50.json",
    "experiments/mab_gemini_sh_6k_qa50.json",
    "experiments/stage3_temporal_reversal_e2b.json",
    "experiments/stage3_temporal_reversal_e2b_sym.json",
]

METADATA: Dict[str, Any] = {
    "metadata": {
        "title": (
            "Sleep-Time Memory Curation: Cheap Calibrated Decisions "
            "for Auditable, Deletable Agent Memory"
        ),
        "version": "1.0",
        "publication_date": "2026-12-16",
        "upload_type": "publication",
        "publication_type": "preprint",
        "description": (
            "Offline, non-destructive sleep-time memory curation using calibrated zero-output-token "
            "System 1 decision models, an auditable manifest with undo journaling, and explicit "
            "logical/physical deletion semantics over derived_from DAGs. Evaluated across a labelled "
            "synthetic multi-session corpus, LongMemEval (68 held-out knowledge-update questions + QA), "
            "MemoryAgentBench Conflict Resolution (8 conditions up to 262k tokens + 50-question QA "
            "and Stage 2/3 error decomposition), and a reversed-arrival retroactive-import failure-boundary "
            "test. Includes compiled PDF, LaTeX source, pre-registration log, and primary JSON results "
            "(benchmark datasets are never redistributed). "
            "GitHub: https://github.com/RintaroMatsumoto/systemone-pathfinder"
        ),
        "creators": [
            {
                "name": "Matsumoto, Rintaro",
                "affiliation": "Independent Researcher, Tokyo, Japan",
            }
        ],
        "keywords": [
            "Agent Memory",
            "Sleep-Time Memory Curation",
            "System 1 decision model",
            "LongMemEval",
            "MemoryAgentBench",
            "Conflict Resolution",
            "Auditable Memory",
            "Deletion Semantics",
        ],
        "license": "cc-by-4.0",
        "related_identifiers": [
            {
                "identifier": "https://github.com/RintaroMatsumoto/systemone-pathfinder",
                "relation": "isSupplementTo",
                "scheme": "url",
            },
            {
                "identifier": "10.5281/zenodo.24972909",
                "relation": "references",
                "scheme": "doi",
            },
            {
                "identifier": "10.5281/zenodo.25001970",
                "relation": "references",
                "scheme": "doi",
            },
        ],
    }
}


def load_token(repo_root: Path) -> str:
    """環境変数または ../ProjectBase/zenodo_DOI_AccessToken.txt からトークンを読み込む。"""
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
    """Zenodo REST API へ JSON リクエストを送信する（一時エラー・タイムアウト時は再試行）。"""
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
    """Zenodo bucket へファイルを PUT アップロードする（タイムアウト時は再試行）。"""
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


def main() -> None:
    """CLI エントリーポイント。"""
    parser = argparse.ArgumentParser(description="Paper 3 の Zenodo 登録（既定は下書き作成まで）")
    parser.add_argument("--sandbox", action="store_true", help="sandbox.zenodo.org を使用")
    parser.add_argument("--publish", action="store_true", help="アップロード後に正式公開し DOI を確定（不可逆）")
    parser.add_argument("--dry-run", action="store_true", help="送信せず対象ファイルとメタデータを表示")
    parser.add_argument("--resume-draft", type=int, default=None, help="既存の未公開ドラフト ID を引き継いで未アップロード分のみ送信")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    files: List[Path] = [repo_root / rel for rel in DEFAULT_FILES]

    missing = [str(p) for p in files if not p.is_file()]
    if missing:
        raise SystemExit(f"Missing files: {missing}")

    if args.dry_run:
        print("[dry-run] Zenodo target:", ZENODO_SANDBOX_BASE if args.sandbox else ZENODO_API_BASE)
        print("[dry-run] Files:", [p.name for p in files])
        print("[dry-run] Total size (KB):", round(sum(p.stat().st_size for p in files) / 1024, 1))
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
