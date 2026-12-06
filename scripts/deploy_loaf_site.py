#!/usr/bin/env python3
"""Publish site/ (the page a gift loaf's sticker opens) to Netlify.

    python3 scripts/deploy_loaf_site.py          # publish
    python3 scripts/deploy_loaf_site.py --check  # say what would go, send nothing

The site is static and holds no data: what a loaf's page shows travels in the
sticker's link, after the "#", which no browser sends to any server. It is
published by hand, as an approved batch, the way the owner's other Netlify
site is; nothing here runs on a push.

Netlify publishes a whole site at once, and the site also holds the gift
photos the notebook publishes (`loaf/p/*.jpg`, app/services/gift_photo.py),
which are not in site/. So this sends Netlify the list of every file by its
digest, site/ as it is here plus the photos already up, and uploads only the
files Netlify does not have. Publishing the page never takes a photo down.

The token is the Netlify CLI's own login (`netlify login`, kept in
~/Library/Preferences/netlify/config.json or ~/.config/netlify/config.json),
or NETLIFY_AUTH_TOKEN. It is only ever sent to api.netlify.com, never printed.
Plain urllib: no dependency.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SITE_ID = "d87b9c34-43af-4d31-a7db-139521ae5c76"  # zakvaska-loaf
SITE_URL = "https://zakvaska-loaf.netlify.app"
API = "https://api.netlify.com/api/v1"
ROOT = Path(__file__).resolve().parent.parent / "site"
#: Files on the site that are not in site/ and are kept: the gift photos.
KEPT = "/loaf/p/"


def token() -> str:
    if os.environ.get("NETLIFY_AUTH_TOKEN"):
        return os.environ["NETLIFY_AUTH_TOKEN"]
    for path in (Path.home() / "Library/Preferences/netlify/config.json", Path.home() / ".config/netlify/config.json"):
        if path.is_file():
            config = json.loads(path.read_text())
            user = config.get("users", {}).get(config.get("userId", ""), {})
            found = user.get("auth", {}).get("token")
            if found:
                return found
    sys.exit("No Netlify login: run `netlify login`, or set NETLIFY_AUTH_TOKEN.")


def local_files() -> dict[str, Path]:
    return {
        "/" + path.relative_to(ROOT).as_posix(): path
        for path in sorted(ROOT.rglob("*"))
        if path.is_file() and not path.name.startswith(".")
    }


def sha1(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()  # noqa: S324 - Netlify's digest


def call(method: str, path: str, body: bytes | None = None, ctype: str = "application/json"):
    req = urllib.request.Request(
        API + path, data=body, method=method,
        headers={"Authorization": "Bearer " + token(), "Content-Type": ctype, "User-Agent": "zakvaska-deploy"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as answer:
            return json.loads(answer.read() or b"{}")
    except urllib.error.HTTPError as err:
        sys.exit(f"Netlify said {err.code}: {err.read().decode(errors='replace')[:300]}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="list what would be published and stop")
    args = ap.parse_args()
    local = local_files()
    print(f"{len(local)} files from {ROOT}: {', '.join(p.lstrip('/') for p in local)}")
    if args.check:
        return
    up = call("GET", f"/sites/{SITE_ID}/files")
    kept = {f["path"]: f["sha"] for f in up if f.get("path", "").startswith(KEPT) and f.get("sha")}
    files = {**kept, **{path: sha1(file) for path, file in local.items()}}
    print(f"keeping {len(kept)} published gift photo(s)")
    deploy = call("POST", f"/sites/{SITE_ID}/deploys", json.dumps({"files": files}).encode())
    required = set(deploy.get("required") or [])
    for path, file in local.items():
        if files[path] in required:
            call("PUT", f"/deploys/{deploy['id']}/files{path}", file.read_bytes(), "application/octet-stream")
    for _ in range(60):
        if deploy.get("state") in ("ready", "error"):
            break
        time.sleep(1)
        deploy = call("GET", f"/deploys/{deploy['id']}")
    if deploy.get("state") != "ready":
        sys.exit(f"Deploy {deploy.get('id')} is {deploy.get('state')}: {deploy.get('error_message') or ''}")
    print(f"Published: {SITE_URL}/loaf/  (deploy {deploy['id']})")


if __name__ == "__main__":
    main()
