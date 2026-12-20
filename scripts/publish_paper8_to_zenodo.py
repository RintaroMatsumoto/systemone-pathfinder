#!/usr/bin/env python3
"""Zenodo に Paper 8「Keep-Only vs. Full-Archive Hybrid Conformal Escalation for Condition-Aware Agent Memory Curation」を登録するスクリプト（標準ライブラリのみ）。

Usage:
    py scripts/publish_paper8_to_zenodo.py --dry-run
    py scripts/publish_paper8_to_zenodo.py                # 下書き(draft)を作成してファイルアップロード
    py scripts/publish_paper8_to_zenodo.py --publish      # 公開して DOI を確定（取り消し不可）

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
    "paper/paper8_hybrid_conformal.pdf",
    "paper/paper8_hybrid_conformal.tex",
    "paper/paper8_results.tex",
    "paper/references.bib",
    "README.md",
    "README_ja.md",
    "docs/45_paper8_hybrid_conformal_and_phase_c_plan.md",
    "docs/46_paper8_hybrid_conformal_spec.md",
    "docs/47_paper8_eval_prereg.md",
    "docs/48_paper8_benchmark_report.md",
    "experiments/paper8_dataset_v3.py",
    "experiments/data/paper8/paper8_dataset_v3.json",
    "experiments/paper8_preview_samples_v3.json",
    "experiments/paper8_rate_control.py",
    "experiments/paper8_eval_v3.py",
    "experiments/paper8_preflight_v3.json",
    "experiments/paper8_freeze_v3.json",
    "experiments/paper8_calibration_s1_v010.json",
    "experiments/paper8_calibration_s1_v090.json",
    "experiments/paper8_calibration_e2e.json",
    "experiments/paper8_calibration_alpha_split.json",
    "experiments/paper8_eval_results_v3.json",
    "experiments/test_v010_hybrid_escalation.py",
    "experiments/test_paper8_rate_control.py",
    "experiments/test_paper8_eval_v3.py",
    "scripts/gen_paper8_numbers.py",
    "scripts/publish_paper8_to_zenodo.py",
]

METADATA: Dict[str, Any] = {
    "metadata": {
        "title": (
            "Keep-Only vs. Full-Archive Hybrid Conformal Escalation for Condition-Aware "
            "Agent Memory Curation: Monotonicity Guarantees, Alpha-Splitting Collapse, "
            "and Multi-Item Cluster Failure Modes"
        ),
        "version": "1.0",
        "publication_date": "2026-12-20",
        "upload_type": "publication",
        "publication_type": "preprint",
        "description": (
            "Formalizes and empirically stress-tests Hybrid Conformal Escalation from local 2B System 1 "
            "decision models (strands-decider-e2b) to cloud System 2 LLMs (gemini-3.8-flash) for condition-aware "
            "agent memory curation (systemone-pathfinder v0.10.0, Python stdlib-only). Separates three modes: "
            "(1) Keep-Only Escalation (Proposition 1: exact archive-set identity A_hyb = A_S1 and zero-recalibration "
            "marginal FAR <= alpha preservation), (2) Full-Archive E2E Single Calibration (Proposition 2a), and "
            "(3) Full-Archive Alpha-Splitting (Proposition 2b: alpha_1 + alpha_2 <= alpha). Also introduces Stage 2 "
            "responsibility purification (conditional_v010 with topic_disjoint/anchor_disjoint batching), a stdlib "
            "EscalationClient protocol with strict confidential cloud blocking, and RLock atomic claim hardening for "
            "plan-bound triage tokens. Includes the complete Rev.1.1 preregistered blind v3 bilingual dataset "
            "(1,128 synthetic entries across 10 strata including paraphrase revisions, 880 QA, 18,949-unit isolation "
            "clean, 24-sample human audit), frozen rate-control/evaluation harnesses (0 HTTP 429s, 0 QA API errors, "
            "$0.8744 total list-price spend), raw results, Cal subsampling curve (E2E 98.5%-100% vs Alpha-Split 0%), "
            "complete negative-result disclosures (formal non-confirmation under the strict 10/10 noise gate after "
            "1/10 benign noise probe passed v010 Stage 2; multi-item cluster routing precedence bug 63 -> 45 "
            "diagnosed on v3 and fixed post-v3 in v0.10.0 paper8-routing-v2). All data are synthetic; zero personal "
            "or confidential data are redistributed. GitHub: https://github.com/RintaroMatsumoto/systemone-pathfinder"
        ),
        "creators": [
            {
                "name": "Matsumoto, Rintaro",
                "affiliation": "Independent Researcher, Tokyo, Japan",
            }
        ],
        "keywords": [
            "Agent Memory",
            "Hybrid Conformal Escalation",
            "Conformal Risk Control",
            "Sleep-Time Memory Curation",
            "Conditional Memory",
            "Selective Prediction",
            "System 1 decision model",
            "Alpha Splitting",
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
            {"identifier": "10.5281/zenodo.25409766", "relation": "references", "scheme": "doi"},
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
    parser = argparse.ArgumentParser(description="Paper 8 の Zenodo 登録（既定: 下書き作成まで）")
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
