#!/usr/bin/env python3
"""dev.to に英語記事を投稿・更新するスクリプト（systemone-pathfinder 用）。

Usage:
    # APIキーは環境変数 DEVTO_API_KEY、または ../ProjectBase/dev_to_2.txt から自動読み込み
    py scripts/publish_to_devto.py post articles-en/systemone-pathfinder-en.md
    py scripts/publish_to_devto.py post articles-en/systemone-pathfinder-en.md --publish
    py scripts/publish_to_devto.py update articles-en/systemone-pathfinder-en.md --publish
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEVTO_API_URL = "https://dev.to/api/articles"
DEVTO_ME_URL = "https://dev.to/api/articles/me/all"


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """YAML風フロントマターを簡易パースして (metadata, body) を返す。"""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
    if not m:
        return {}, text
    meta_block = m.group(1)
    body = text[m.end() :]
    meta: dict[str, str] = {}
    for line in meta_block.splitlines():
        line = line.rstrip()
        if not line or line.lstrip().startswith("#") or ":" not in line:
            continue
        key, val = line.split(":", 1)
        key = key.strip()
        val = val.strip()
        if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
            val = val[1:-1]
        meta[key] = val
    return meta, body


def build_article_payload(meta: dict[str, str], body: str, publish_override: bool | None = None) -> dict:
    """frontmatter から dev.to API ペイロードを構築する。"""
    title = meta.get("title", "").strip()
    tags_raw = meta.get("tags", "")
    tags = [t.strip().lower() for t in tags_raw.split(",") if t.strip()][:4]

    if publish_override is not None:
        published = publish_override
    else:
        published = str(meta.get("published", "false")).strip().lower() == "true"

    article: dict = {
        "title": title,
        "body_markdown": body.strip(),
        "published": published,
    }
    if tags:
        article["tags"] = tags
    if meta.get("series"):
        article["series"] = meta["series"]
    if meta.get("canonical_url"):
        article["canonical_url"] = meta["canonical_url"]
    if meta.get("description"):
        article["description"] = meta["description"]
    cover = meta.get("main_image") or meta.get("cover_image")
    if cover:
        article["main_image"] = cover
    return {"article": article}


def _request(url: str, method: str, api_key: str, payload: dict | None = None, max_retries: int = 3) -> dict | list:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    backoff = 5
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "systemone-pathfinder-devto/1.0",
                "api-key": api_key,
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(req) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code == 429 and attempt < max_retries:
                retry_after = exc.headers.get("Retry-After")
                wait = int(retry_after) if retry_after and retry_after.isdigit() else backoff
                print(f"429 rate-limited, sleeping {wait}s...", file=sys.stderr)
                time.sleep(wait)
                backoff *= 3
                continue
            print(f"HTTP {exc.code} on {method} {url}: {body}", file=sys.stderr)
            raise
    raise RuntimeError("Unexpected retry exit")


def load_api_key() -> str:
    key = os.environ.get("DEVTO_API_KEY", "").strip()
    if key:
        return key
    repo_root = Path(__file__).resolve().parent.parent
    candidates = [
        repo_root.parent / "ProjectBase" / "dev_to_2.txt",
        repo_root / ".env.devto",
    ]
    for path in candidates:
        if path.is_file():
            val = path.read_text(encoding="utf-8").strip()
            if val:
                return val
    print("Error: DEVTO_API_KEY が見つかりません（環境変数または ../ProjectBase/dev_to_2.txt）。", file=sys.stderr)
    sys.exit(1)


def fetch_my_articles(api_key: str) -> list[dict]:
    out: list[dict] = []
    page = 1
    while True:
        data = _request(f"{DEVTO_ME_URL}?page={page}&per_page=100", "GET", api_key)
        if not isinstance(data, list) or not data:
            break
        out.extend(data)
        if len(data) < 100:
            break
        page += 1
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="dev.to 記事投稿・更新")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_post = sub.add_parser("post", help="新規投稿")
    p_post.add_argument("file", help="記事ファイル (.md)")
    p_post.add_argument("--publish", action="store_true", help="公開状態で投稿")

    p_upd = sub.add_parser("update", help="既存記事を更新")
    p_upd.add_argument("file", help="記事ファイル (.md)")
    p_upd.add_argument("--id", type=int, default=None, help="dev.to article ID")
    p_upd.add_argument("--publish", action="store_true", help="公開状態に切り替え")
    p_upd.add_argument("--unpublish", action="store_true", help="ドラフトに戻す")

    args = parser.parse_args()
    api_key = load_api_key()

    text = Path(args.file).read_text(encoding="utf-8")
    meta, body = parse_frontmatter(text)

    if args.cmd == "post":
        payload = build_article_payload(meta, body, True if args.publish else None)
        res = _request(DEVTO_API_URL, "POST", api_key, payload)
    else:
        aid = args.id
        if aid is None:
            title = meta.get("title", "").strip()
            for item in fetch_my_articles(api_key):
                if item.get("title", "").strip() == title:
                    aid = item.get("id")
                    break
            if aid is None:
                raise SystemExit(f"記事が見つかりません: {title!r}")
        override = True if args.publish else (False if args.unpublish else None)
        payload = build_article_payload(meta, body, override)
        res = _request(f"{DEVTO_API_URL}/{aid}", "PUT", api_key, payload)

    print(json.dumps({"id": res.get("id"), "url": res.get("url"), "published": res.get("published")}, indent=2))


if __name__ == "__main__":
    main()
