#!/usr/bin/env python3
"""Zenodo に Paper 4「Multimodal Calibrated Decision Gatekeeper」を登録するスクリプト（標準ライブラリのみ）。

Usage:
    py scripts/publish_paper4_to_zenodo.py --dry-run
    py scripts/publish_paper4_to_zenodo.py                # 下書き(draft)を作成してファイルアップロード
    py scripts/publish_paper4_to_zenodo.py --publish      # 公開して DOI を確定（取り消し不可）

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
    "paper/paper4_multimodal_gatekeeper.pdf",
    "paper/paper4_multimodal_gatekeeper.tex",
    "paper/paper4_results.tex",
    "paper/references.bib",
    "README.md",
    "docs/22_multimodal_research_plan.md",
    "docs/22b_multimodal_pilot_report.md",
    "docs/22c_p4_g0_synthetic_report.md",
    "docs/23_paper4_multimodal_gatekeeper_spec.md",
    "docs/24_paper4_eval_prereg.md",
    "docs/25_paper4_benchmark_report.md",
    "experiments/pilot_media_generator.py",
    "experiments/exp_p4_stage0_pilot.py",
    "experiments/p4_stage0_pilot_results.json",
    "experiments/exp_p4_g0_synthetic.py",
    "experiments/p4_main_media_generator.py",
    "experiments/exp_p4_stage3_main.py",
    "experiments/p4_stage3_api.py",
    "experiments/p4_stage3_estimate.json",
    "experiments/p4_stage3_stats_summary.json",
    "experiments/p4_stage3_cumulative_audit.json",
    "scripts/analyze_paper4_results.py",
    "scripts/gen_paper4_numbers.py",
    "experiments/p4_g0_synthetic_results.json",
    "experiments/p4_g1_static_results.json",
    "experiments/p4_g2_cleansing_privacy_results.json",
    "experiments/p4_g3_drift_results.json",
    "experiments/p4_g4_boundary_results.json",
    "experiments/p4_xvendor_luna_results.json",
    "experiments/p4_stage3_latency_results.json",
    "experiments/p4_stage3_api_usage.json",
    "experiments/p4_leak_check_results.json",
]

METADATA: Dict[str, Any] = {
    "metadata": {
        "title": (
            "Multimodal Calibrated Decision Gatekeeper: Asymmetric Conformal Risk Control, "
            "Progressive Modality Escalation, and Automatic Contraction for Approval Gates"
        ),
        "version": "1.0",
        "publication_date": "2026-12-17",
        "upload_type": "publication",
        "publication_type": "preprint",
        "description": (
            "A calibrated multimodal approval gatekeeper combining a zero-output-token System 1 decision model "
            "(gemini-decision-2), a System 2 VLM escalation path (gemini-3.8-flash), asymmetric conformal risk "
            "control with finite-sample false-approval bounds, evidence curation, three-layer privacy boundaries, "
            "and Beta-Density SPRT automatic demotion with transition bisection. Includes pre-registered "
            "evaluation, synthetic pilot, source code, and primary JSON results (all evaluation data are synthetic; "
            "no confidential organizational data are redistributed). "
            "GitHub: https://github.com/RintaroMatsumoto/systemone-pathfinder"
        ),
        "creators": [
            {
                "name": "Matsumoto, Rintaro",
                "affiliation": "Independent Researcher, Tokyo, Japan",
            }
        ],
        "keywords": [
            "Multimodal Decision Gatekeeper",
            "Conformal Risk Control",
            "System 1 decision model",
            "Calibration",
            "Automatic Contraction",
            "Multimodal RAG",
            "Privacy Boundary",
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
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                wait = 3 * (attempt + 1)
                print(f"   HTTP {exc.code} on {method}; retrying in {wait}s...", flush=True)
                time.sleep(wait)
                continue
            print(f"HTTP {exc.code} on {method}: {body[:300]}", file=sys.stderr, flush=True)
            raise
        except (TimeoutError, OSError, urllib.error.URLError) as exc:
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
    parser = argparse.ArgumentParser(description="Paper 4 の Zenodo 登録（既定: 下書き作成まで）")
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
    existing_names = {f.get("filename") for f in existing} if isinstance(existing, list) else set()
    for rel, p in zip(DEFAULT_FILES, files):
        if p.name in existing_names:
            print(f"  skip existing: {rel}")
            continue
        _upload_file(bucket_url, p, token)
        print(f"  uploaded: {rel}")

    if args.publish:
        published = _json_request(f"{api_base}/{draft_id}/actions/publish", "POST", token)
        print(f"PUBLISHED DOI: {published.get('doi')} (record id={draft_id})")
    else:
        print(f"Draft ready (not published): record id={draft_id}")
        print("Run with --publish only after explicit user approval.")


if __name__ == "__main__":
    main()
