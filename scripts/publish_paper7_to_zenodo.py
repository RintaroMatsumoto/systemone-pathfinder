#!/usr/bin/env python3
"""Zenodo に Paper 7「Condition-Aware Sleep-Time Memory Curation: Calibrated System 1 Relation Probes and Asymmetric Conformal Selective Archiving」を登録するスクリプト（標準ライブラリのみ）。

Usage:
    py scripts/publish_paper7_to_zenodo.py --dry-run
    py scripts/publish_paper7_to_zenodo.py                # 下書き(draft)を作成してファイルアップロード
    py scripts/publish_paper7_to_zenodo.py --publish      # 公開して DOI を確定（取り消し不可）

- トークンは環境変数 ZENODO_ACCESS_TOKEN、またはリポジトリ内 .env.zenodo / ../ProjectBase/zenodo_DOI_AccessToken.txt から読み込む。
- --publish は明示指定時のみ。ユーザー承認なしに実行しないこと。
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
from typing import Any, Dict, List

ZENODO_API_BASE = "https://zenodo.org/api/deposit/depositions"
ZENODO_SANDBOX_BASE = "https://sandbox.zenodo.org/api/deposit/depositions"

DEFAULT_FILES = [
    "paper/paper7_conditional_memory.pdf",
    "paper/paper7_conditional_memory.tex",
    "paper/paper7_results.tex",
    "paper/references.bib",
    "README.md",
    "README_ja.md",
    "docs/37_feedback_driven_roadmap.md",
    "docs/38_v081_plan_token_contract_spec.md",
    "docs/39_paper7_conditional_memory_spec.md",
    "docs/40_paper7_eval_prereg.md",
    "docs/41_paper7_benchmark_report.md",
    "docs/42_paper7_primary_local_report.md",
    "docs/43_paper7_v2_benchmark_report.md",
    "experiments/exp_coexist_micro.py",
    "experiments/exp_coexist_micro_results.json",
    "experiments/paper7_dataset_v2.py",
    "experiments/paper7_eval_v2.py",
    "experiments/paper7_v2_freeze_p7_local.json",
    "experiments/paper7_v2_calibration_p7_local_alpha005.json",
    "experiments/paper7_v2_vertex_embedding_probe.json",
    "experiments/paper7_v2_eval_results_local.json",
    "experiments/test_v081_plan_token_security.py",
    "experiments/test_v09_conditional_memory.py",
    "scripts/gen_paper7_numbers.py",
    "scripts/publish_paper7_to_zenodo.py",
]

METADATA: Dict[str, Any] = {
    "metadata": {
        "title": "Condition-Aware Sleep-Time Memory Curation: Calibrated System 1 Relation Probes and Asymmetric Conformal Selective Archiving",
        "version": "1.0",
        "publication_date": "2026-12-19",
        "upload_type": "publication",
        "publication_type": "preprint",
        "description": (
            "A feedback-driven, condition-aware sleep-time memory curation workflow (systemone-pathfinder v0.9.0) "
            "built on calibrated zero-output-token System 1 relation probes and asymmetric Conformal Selective Archiving "
            "with a monotone safety floor (max_archive_risk=0.50, effective_threshold=min(lambda, 0.50)). "
            "Distinguishes true revisions (supersedes) from conditional coexistence (coexists_conditional), "
            "temporary overrides (temporary_override with as_of automatic default restoration), and additive facts, "
            "failing closed to hold_review (L0) whenever calibration is absent, under-sized (n_cal < n_min), or mismatched. "
            "Includes the frozen specification, Rev.2 preregistration, quarantined v1 synthetic audit records, "
            "blind Rev.2 v2 bilingual benchmark (1,000 synthetic entries across 9 strata, 840 QA) with local 2B "
            "strands-decider-e2b ($0 curation), complete negative-result disclosures (P2' Stage 2 stale pre-exclusion, "
            "P3'(b) ITT QA 429 impact, 41.15% hold-review rate vs cloud System 2), and the companion v0.8.1 Plan-Bound "
            "Single-Use Token triage execution contract. All evaluation data are synthetic; zero personal or confidential "
            "data are redistributed. GitHub: https://github.com/RintaroMatsumoto/systemone-pathfinder"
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
            "Conditional Memory",
            "Conformal Risk Control",
            "Selective Prediction",
            "System 1 decision model",
            "Temporary Overrides",
            "Plan-Bound Execution Safety",
        ],
        "license": "cc-by-4.0",
        "related_identifiers": [
            {
                "identifier": "https://github.com/RintaroMatsumoto/systemone-pathfinder",
                "relation": "isSupplementTo",
                "scheme": "url",
            },
            {"identifier": "10.5281/zenodo.24972909", "relation": "references", "scheme": "doi"},
            {"identifier": "10.5281/zenodo.25001970", "relation": "references", "scheme": "doi"},
            {"identifier": "10.5281/zenodo.25267409", "relation": "references", "scheme": "doi"},
            {"identifier": "10.5281/zenodo.25314795", "relation": "references", "scheme": "doi"},
            {"identifier": "10.5281/zenodo.25317402", "relation": "references", "scheme": "doi"},
            {"identifier": "10.5281/zenodo.25331938", "relation": "references", "scheme": "doi"},
        ],
    }
}


def load_token(repo_root: Path) -> str:
    """環境変数またはローカルファイルから Zenodo トークンを読み込む（値は出力しない）。"""
    token = os.environ.get("ZENODO_ACCESS_TOKEN", "").strip()
    if token:
        return token
    candidates = [
        repo_root / ".env.zenodo",
        repo_root.parent / "ProjectBase" / "zenodo_DOI_AccessToken.txt",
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
    print("Error: ZENODO_ACCESS_TOKEN が見つかりません（環境変数または .env.zenodo）。", file=sys.stderr)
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
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                wait = 3 * (attempt + 1)
                print(f"   HTTP {exc.code} on {method}; retrying in {wait}s...", flush=True)
                time.sleep(wait)
                continue
            print(f"HTTP {exc.code} on {method}: {body[:300]}", file=sys.stderr, flush=True)
            raise
        except (TimeoutError, OSError, urllib.error.URLError):
            if attempt < attempts - 1:
                wait = 3 * (attempt + 1)
                print(f"   Transient error on {method}; retrying in {wait}s...", flush=True)
                time.sleep(wait)
                continue
            raise
    raise RuntimeError("unreachable")


def _upload_file(bucket_url: str, file_path: Path, token: str, attempts: int = 4) -> None:
    """Zenodo bucket へファイルを PUT アップロードする。"""
    target_url = f"{bucket_url.rstrip('/')}/{file_path.name}"
    raw = file_path.read_bytes()
    for attempt in range(attempts):
        req = urllib.request.Request(
            target_url,
            data=raw,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream"},
            method="PUT",
        )
        try:
            with urllib.request.urlopen(req, timeout=90.0) as resp:
                if 200 <= resp.status < 300:
                    return
                raise RuntimeError(f"Upload failed for {file_path.name}: HTTP {resp.status}")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                wait = 3 * (attempt + 1)
                print(f"   HTTP {exc.code} uploading {file_path.name}; retrying in {wait}s...", flush=True)
                time.sleep(wait)
                continue
            print(f"HTTP {exc.code} uploading {file_path.name}: {body[:300]}", file=sys.stderr, flush=True)
            raise
        except (TimeoutError, OSError, urllib.error.URLError):
            if attempt < attempts - 1:
                wait = 3 * (attempt + 1)
                print(f"   Timeout uploading {file_path.name}; retrying in {wait}s...", flush=True)
                time.sleep(wait)
                continue
            raise


def main() -> None:
    """CLI エントリーポイント（既定: 下書き作成まで。--publish は明示時のみ）。"""
    parser = argparse.ArgumentParser(description="Paper 7 の Zenodo 登録（既定: 下書き作成まで）")
    parser.add_argument("--sandbox", action="store_true", help="sandbox.zenodo.org を使用")
    parser.add_argument("--publish", action="store_true", help="アップロード後に正式公開し DOI を確定（取消不可）")
    parser.add_argument("--dry-run", action="store_true", help="送信せず対象ファイルとメタデータを表示")
    parser.add_argument("--resume-draft", type=int, default=None, help="既存の未公開ドラフト ID を引き継いで不足ファイルのみ送信")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    files: List[Path] = [repo_root / rel for rel in DEFAULT_FILES]
    missing = [rel for rel, p in zip(DEFAULT_FILES, files) if not p.is_file()]
    if missing:
        print("Error: 必須ファイルが見つかりません:", file=sys.stderr)
        for rel in missing:
            print(f"  - {rel}", file=sys.stderr)
        sys.exit(1)
    if args.dry_run:
        print("=== DRY RUN (送信しません) ===")
        print(f"API: {'sandbox' if args.sandbox else 'production'}")
        print(f"Title: {METADATA['metadata']['title']}")
        print(f"Version: {METADATA['metadata']['version']} / Date: {METADATA['metadata']['publication_date']}")
        print(f"Files ({len(files)}):")
        total = 0
        for rel, p in zip(DEFAULT_FILES, files):
            size = p.stat().st_size
            total += size
            print(f"  - {rel} ({size:,} bytes)")
        print(f"Total: {total:,} bytes")
        print("--publish を指定しない限り公開されません。無断実行しないでください。")
        return

    token = load_token(repo_root)
    api_base = ZENODO_SANDBOX_BASE if args.sandbox else ZENODO_API_BASE
    draft_id = args.resume_draft
    if draft_id is None:
        draft = _json_request(api_base, "POST", token, METADATA)
        draft_id = int(draft["id"])
        bucket_url = draft["links"]["bucket"]
        print(f"Draft created: id={draft_id} (unpublished)")
    else:
        draft = _json_request(f"{api_base}/{draft_id}", "GET", token)
        bucket_url = draft["links"]["bucket"]
        print(f"Resuming draft: id={draft_id}")

    existing = _json_request(f"{api_base}/{draft_id}/files", "GET", token)
    existing_list = existing if isinstance(existing, list) else []
    existing_names = {f.get("filename") for f in existing_list}
    for rel, p in zip(DEFAULT_FILES, files):
        if p.name in existing_names:
            print(f"  skip existing: {rel}")
            continue
        _upload_file(bucket_url, p, token)
        print(f"  uploaded: {rel}")

    if args.publish:
        published = _json_request(f"{api_base}/{draft_id}/actions/publish", "POST", token)
        print(f"PUBLISHED DOI: {published.get('doi')} (conceptdoi={published.get('conceptdoi')}, record id={draft_id})")
    else:
        print(f"Draft ready (not published): record id={draft_id}")
        print("Run with --publish only after explicit user approval.")


if __name__ == "__main__":
    main()
