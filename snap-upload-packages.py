#!/usr/bin/env python3
"""
snap-upload-packages.py
Uploads .snap and .assert files from a local directory to an HTTP file store.
Files already present are skipped.

Usage: snap-upload-packages.py <source-dir> <store-url>

Credentials (optional): STORE_USER and STORE_PASS environment variables.
Files are uploaded via HTTP PUT, so the store must accept unauthenticated
PUT requests if credentials are not provided.

Requires: Python 3.10+
"""

import argparse
import concurrent.futures
import os
import sys
import urllib.request
from base64 import b64encode
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request

WORKERS = 4


def _headers() -> dict[str, str]:
    user = os.environ.get("STORE_USER", "")
    password = os.environ.get("STORE_PASS", "")
    if not user:
        return {}
    token = b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def file_exists(url: str, headers: dict[str, str]) -> bool:
    req = Request(url, headers=headers, method="HEAD")
    try:
        urllib.request.urlopen(req)
        return True
    except URLError:
        return False


def upload_file(file: Path, store_url: str, headers: dict[str, str]) -> tuple[str, str]:
    """Upload a single file. Returns (filename, status) where status is
    'pushed', 'skipped', or 'failed: <reason>'."""
    url = f"{store_url}/{file.name}"

    if file_exists(url, headers):
        return file.name, "skipped"

    with file.open("rb") as fh:
        data = fh.read()

    req = Request(url, data=data, headers=headers, method="PUT")
    try:
        urllib.request.urlopen(req)
        return file.name, "pushed"
    except URLError as exc:
        return file.name, f"failed: {exc}"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Upload .snap and .assert files to an HTTP file store.",
        epilog="Optional credentials are read from STORE_USER and STORE_PASS.",
    )
    parser.add_argument(
        "source_dir",
        metavar="source-dir",
        help="Directory containing .snap and .assert files",
    )
    parser.add_argument(
        "store_url",
        metavar="store-url",
        help="Base URL of the file store (e.g. http://nexus.example.com/repository/snaps)",
    )
    args = parser.parse_args()

    store_url = args.store_url.rstrip("/")
    source_dir = Path(args.source_dir)
    if not source_dir.is_dir():
        sys.exit(f"error: directory not found: {source_dir}")

    files = sorted(
        f for f in source_dir.iterdir()
        if f.suffix in {".snap", ".assert"} and f.is_file()
    )

    if not files:
        sys.exit(f"error: no .snap or .assert files found in {source_dir}")

    headers = _headers()

    print(f"Source dir : {source_dir}")
    print(f"Store URL  : {store_url}")
    print(f"Auth       : {'yes' if headers else 'none'}")
    print(f"Files      : {len(files)}")
    print("───────────────────────────────────────")

    pushed = skipped = failed = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(upload_file, f, store_url, headers): f for f in files}
        for future in concurrent.futures.as_completed(futures):
            name, status = future.result()
            if status == "pushed":
                print(f"  push   {name}")
                pushed += 1
            elif status == "skipped":
                print(f"  skip   {name} (already present)")
                skipped += 1
            else:
                print(f"  FAIL   {name} - {status}", file=sys.stderr)
                failed += 1

    print("───────────────────────────────────────")
    print(f"Done. Pushed {pushed}, skipped {skipped}, failed {failed}.")

    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
