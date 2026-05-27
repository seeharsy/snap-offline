# snap-offline

A pair of scripts for downloading snaps and their dependencies on an internet-connected machine, then installing them on a machine that has limited or no internet access.

## Scripts

### snap-download-packages.sh

Downloads snaps and their dependencies from the Snap Store to a local directory. For each snap it resolves:

- the base snap (e.g. `core24`)
- any content-interface snaps declared as `default-provider` in `plugs`

Dependencies are resolved recursively and the script is idempotent -- if the store revision is already present in the target directory it is skipped.

**Requirements:** `snapd`, `squashfs-tools`

```
Usage: snap-download-packages.sh -f <package-file> -d <target-dir>

  -f  File containing snap names (one per line, # comments supported)
  -d  Target directory for .snap and .assert files
```

The package file supports `snap download` flags after the snap name:

```
firefox
chromium --channel=candidate
```

---

### snap-install-packages.py

Installs snaps from a local directory or an HTTP file store. The source can be a USB drive, an NFS mount, a Nexus raw hosted repository, or any HTTP server that serves a plain directory listing.

The script handles both fresh installs and updates. For each snap it compares the installed revision against the highest revision available in the source, and only installs if the source is newer. Already up-to-date snaps are skipped without touching the system.

Classic confinement is detected automatically from each snap's metadata -- no need to specify `--classic` in the package file.

**Requirements:** Python 3.10+, `snapd`, `squashfs-tools`

```
Usage: snap-install-packages.py -s <source> [-f <package-file>] [snap ...]

  -s  Local directory path or HTTP base URL
  -f  Package file (same format as snap-download-packages.sh)
```

A package file, one or more snap names as positional arguments, or both can be provided. Per-package `snap install` flags are only supported via the package file.

```sh
# Install from a local directory
sudo python3 snap-install-packages.py -s /mnt/usb/snaps -f packages.txt

# Install a single snap by name
sudo python3 snap-install-packages.py -s /mnt/usb/snaps firefox

# Install from an HTTP file store
sudo python3 snap-install-packages.py -s http://files.example.com/snaps -f packages.txt
```

**Note:** The HTTP source is assumed to allow anonymous access. Authentication is not supported.

## Typical workflow

1. On an internet-connected machine, create a package file listing the snaps you need.
2. Run `snap-download-packages.sh` to download them and their dependencies.
3. Copy the output directory to the target machine (USB, NFS, HTTP server, etc.).
4. Run `snap-install-packages.py` on the target machine pointing at that directory.

## Package file format

One snap per line. Lines starting with `#` and inline comments are ignored.

```
# Browsers
firefox
chromium --channel=candidate

# Productivity
mattermost-desktop
```

Flags in the package file are passed to `snap download` (download script) or `snap install` (install script). It is the caller's responsibility to use flags valid for each command.
