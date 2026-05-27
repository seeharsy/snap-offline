#!/usr/bin/env python3
"""
snap-install-packages.py
Installs snaps listed in a package file from a local directory or an HTTP
file store (Nexus raw repo, nginx/Apache autoindex, etc.).

Usage: snap-install-packages.py -s <source> [-f <package-file>] [snap ...]

  -f  Package file - snap names one per line, optional snap install flags
      after the name (e.g. "vlc --classic"). Same format as
      snap-download-packages.sh.
  -s  Source - local directory path OR base HTTP URL:
        /mnt/usb/snaps
        http://nexus.example.com/repository/snaps

A package file, one or more snap names as arguments, or both may be given.
Per-package flags (e.g. --classic) are only supported via the package file.

The HTTP source must serve an HTML directory listing (anonymous access).
Classic confinement is detected automatically - no need to specify --classic
in the package file unless snap install requires it for another reason.

Requires: snap, unsquashfs (squashfs-tools)
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urljoin


# ── Package file ──────────────────────────────────────────────────────────────

def read_package_file(path: Path) -> list[tuple[str, list[str]]]:
    """Return [(snap_name, [extra_install_flags]), ...] from the package file."""
    packages = []
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        packages.append((parts[0], parts[1:]))
    return packages


# ── Source backends ───────────────────────────────────────────────────────────

class LocalSource:
    def __init__(self, directory: Path):
        self.directory = directory

    def peek_revision(self, name: str) -> int | None:
        candidates = sorted(
            self.directory.glob(f"{name}_*.snap"),
            key=lambda p: int(p.stem.rsplit("_", 1)[-1]),
        )
        return int(candidates[-1].stem.rsplit("_", 1)[-1]) if candidates else None

    def resolve(self, name: str) -> tuple[Path, Path | None]:
        """Return (snap_path, assert_path|None) for the highest local revision."""
        candidates = sorted(
            self.directory.glob(f"{name}_*.snap"),
            key=lambda p: int(p.stem.rsplit("_", 1)[-1]),
        )
        if not candidates:
            raise FileNotFoundError(f"no snap found for '{name}' in {self.directory}")
        snap = candidates[-1]
        assert_file = snap.with_suffix(".assert")
        return snap, assert_file if assert_file.exists() else None


class _LinkParser(HTMLParser):
    """Extract href values from an HTML directory listing."""
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            for attr, val in attrs:
                if attr == "href" and val:
                    self.links.append(val)


class HttpSource:
    def __init__(self, url: str):
        self.base_url = url.rstrip("/") + "/"
        self._index: dict[str, dict[str, Any]] = {}  # snap_name -> {revision, snap_url, assert_url}

    def _build_index(self) -> None:
        try:
            with urllib.request.urlopen(self.base_url) as resp:
                html = resp.read().decode(errors="replace")
        except URLError as exc:
            sys.exit(f"error: could not reach {self.base_url} - {exc}")

        parser = _LinkParser()
        parser.feed(html)

        for href in parser.links:
            filename = href.split("/")[-1].split("?")[0]  # strip path/query if present
            if filename.endswith(".snap"):
                stem = filename[:-5]
                parts = stem.rsplit("_", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    snap_name, rev = parts[0], int(parts[1])
                    existing_rev = self._index.get(snap_name, {}).get("revision", -1)
                    if rev > existing_rev:
                        self._index.setdefault(snap_name, {}).update({
                            "revision": rev,
                            "snap_url": urljoin(self.base_url, filename),
                            "assert_url": urljoin(self.base_url, f"{stem}.assert"),
                        })

    def peek_revision(self, name: str) -> int | None:
        if not self._index:
            print("Fetching directory listing...", flush=True)
            self._build_index()
        return self._index.get(name, {}).get("revision")

    def resolve(self, name: str, dest_dir: Path) -> tuple[Path, Path | None]:
        """Download snap (and assert if available) to dest_dir."""
        if not self._index:
            self._build_index()

        if name not in self._index:
            raise FileNotFoundError(f"'{name}' not found at {self.base_url}")

        meta = self._index[name]
        rev = meta["revision"]
        snap_path = dest_dir / f"{name}_{rev}.snap"
        assert_dest = dest_dir / f"{name}_{rev}.assert"
        assert_path: Path | None = assert_dest

        _download(meta["snap_url"], snap_path)
        try:
            _download(meta["assert_url"], assert_dest)
        except URLError:
            assert_path = None  # assert is optional

        return snap_path, assert_path if assert_path and assert_path.exists() else None


def _download(url: str, dest: Path) -> None:
    try:
        with urllib.request.urlopen(url) as resp, dest.open("wb") as fh:
            shutil.copyfileobj(resp, fh)
    except URLError as exc:
        raise URLError(f"download failed for {url}: {exc}") from exc


# ── Snap helpers ──────────────────────────────────────────────────────────────

def is_classic(snap_file: Path) -> bool:
    result = subprocess.run(
        ["unsquashfs", "-quiet", "-cat", str(snap_file), "meta/snap.yaml"],
        capture_output=True, text=True,
    )
    for line in result.stdout.splitlines():
        if line.startswith("confinement:"):
            return line.split(":", 1)[1].strip() == "classic"
    return False


def get_installed_revision(name: str) -> int | None:
    """Return installed snap revision number, or None if not installed."""
    result = subprocess.run(["snap", "list", name], capture_output=True, text=True)
    if result.returncode != 0:
        return None
    lines = result.stdout.splitlines()
    if len(lines) < 2:
        return None
    parts = lines[1].split()
    return int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else None


# ── Install ───────────────────────────────────────────────────────────────────

def install_snaps(queue: list[tuple[Path, Path | None, list[str]]]) -> None:
    """Acknowledge all assertions then install with a retry loop for ordering."""
    for _, assert_file, _ in queue:
        if assert_file:
            subprocess.run(["snap", "ack", str(assert_file)], check=True)

    pending = list(queue)
    while pending:
        progress = False
        next_pending = []
        for snap_file, assert_file, flags in pending:
            cmd = ["snap", "install"]
            if not assert_file:
                cmd.append("--dangerous")
            if is_classic(snap_file):
                cmd.append("--classic")
            cmd.extend(flags)
            cmd.append(str(snap_file))

            if subprocess.run(cmd, capture_output=True).returncode == 0:
                print(f"  installed  {snap_file.stem}")
                progress = True
            else:
                next_pending.append((snap_file, assert_file, flags))

        if not progress:
            print("error: could not install the following snaps:", file=sys.stderr)
            for snap_file, assert_file, flags in next_pending:
                cmd = ["snap", "install"]
                if not assert_file:
                    cmd.append("--dangerous")
                cmd.append(str(snap_file))
                result = subprocess.run(cmd, capture_output=True, text=True)
                print(f"  {snap_file.name}: {result.stderr.strip()}", file=sys.stderr)
            sys.exit(1)

        pending = next_pending


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Install snaps from a local directory or HTTP file store.",
        epilog=(
            "Specify packages via -f, as positional arguments, or both.\n"
            "Per-package flags (e.g. --classic) are only supported via -f."
        ),
    )
    parser.add_argument("-f", "--file", help="Package file")
    parser.add_argument("-s", "--source", required=True, help="Local path or HTTP URL")
    parser.add_argument("packages", nargs="*", metavar="snap", help="Snap name(s)")
    args = parser.parse_args()

    if not args.file and not args.packages:
        parser.error("provide a package file (-f) and/or snap name(s) as arguments")

    for cmd in ("snap", "unsquashfs"):
        if not shutil.which(cmd):
            sys.exit(f"error: '{cmd}' not found - install snapd and squashfs-tools")

    packages: list[tuple[str, list[str]]] = []
    if args.file:
        package_file = Path(args.file)
        if not package_file.is_file():
            sys.exit(f"error: package file not found: {package_file}")
        packages.extend(read_package_file(package_file))

    # Positional args - no per-package flags
    packages.extend((name, []) for name in args.packages)

    # Deduplicate while preserving order and first-seen flags
    seen: set[str] = set()
    deduped: list[tuple[str, list[str]]] = []
    for n, f in packages:
        if n not in seen:
            seen.add(n)
            deduped.append((n, f))
    packages = deduped

    if not packages:
        sys.exit("error: no packages to install")

    is_remote = args.source.startswith(("http://", "https://"))
    source: LocalSource | HttpSource = (
        HttpSource(args.source) if is_remote else LocalSource(Path(args.source))
    )

    if not is_remote and not Path(args.source).is_dir():
        sys.exit(f"error: source directory not found: {args.source}")

    source_label = f"File: {args.file} + CLI args" if args.file and args.packages else (args.file or "CLI args")
    print(f"Packages     : {source_label}")
    print(f"Source       : {args.source}")
    print("───────────────────────────────────────")

    tmp = Path(tempfile.mkdtemp(prefix="snap-install-")) if is_remote else None
    try:
        n_updated = 0
        queue: list[tuple[Path, Path | None, list[str]]] = []
        for name, flags in packages:
            installed_rev = get_installed_revision(name)
            is_update = False
            if installed_rev is not None:
                available_rev = source.peek_revision(name)
                if available_rev is None or available_rev <= installed_rev:
                    print(f"  skip   {name} (revision {installed_rev}, up to date)")
                    continue
                print(f"  update {name} (revision {installed_rev} -> {available_rev})")
                is_update = True
            else:
                print(f"  fetch  {name}")
            try:
                if isinstance(source, HttpSource):
                    assert tmp is not None
                    snap_file, assert_file = source.resolve(name, tmp)
                else:
                    snap_file, assert_file = source.resolve(name)
            except FileNotFoundError as exc:
                print(f"  !!     {exc}", file=sys.stderr)
                continue
            queue.append((snap_file, assert_file, flags))
            if is_update:
                n_updated += 1

        if queue:
            print("───────────────────────────────────────")
            print("Installing...")
            install_snaps(queue)

        print("───────────────────────────────────────")
        n_processed = len(queue)
        n_installed = n_processed - n_updated
        n_skipped = len(packages) - n_processed
        print(f"Done. Installed {n_installed}, updated {n_updated}, skipped {n_skipped}.")
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
