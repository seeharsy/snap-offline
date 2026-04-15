#!/usr/bin/env bash
# snap-download-packages.sh
# Downloads snaps (and their dependencies) from a package list file.
#
# Usage: snap-download-packages.sh -f <package-file> -d <target-dir>
#
# Requires: snap, squashfs-tools (unsquashfs >= 4.4)

set -euo pipefail

PACKAGE_FILE=""
TARGET_DIR=""
declare -A DOWNLOADED

# ── Helpers ──────────────────────────────────────────────────────────────────

usage() {
    cat <<EOF
Usage: $(basename "$0") -f <package-file> -d <target-dir>

Downloads snaps and their dependencies to <target-dir>.

  -f  File containing snap names (one per line; # comments supported)
        Each line may include snap download flags after the name, e.g.:
          firefox
          vlc --classic
          chromium --channel=candidate
  -d  Target directory for .snap and .assert files

Snaps already present in <target-dir> are skipped (idempotent re-runs).

Dependencies are resolved by inspecting each downloaded snap's meta/snap.yaml:
  - base:  the rootfs snap (e.g. core22, core20)
  - plugs: content-interface default-providers (e.g. gnome-42-2204)
EOF
    exit 1
}

check_deps() {
    local missing=()
    for cmd in snap unsquashfs; do
        command -v "$cmd" &>/dev/null || missing+=("$cmd")
    done
    if [[ ${#missing[@]} -gt 0 ]]; then
        echo "error: missing required commands: ${missing[*]}" >&2
        echo "       install with: sudo apt install snapd squashfs-tools" >&2
        exit 1
    fi
}

# Query the store for the latest revision on a given channel.
# Outputs the revision number only, or empty string on failure.
store_revision() {
    local name="$1" channel="${2:-latest/stable}"
    # Normalise short form: "candidate" -> "latest/candidate"
    [[ "$channel" != */* ]] && channel="latest/$channel"
    snap info "$name" 2>/dev/null \
        | awk -v ch="${channel}:" '$1 == ch { gsub(/[()]/,"",$4); print $4; exit }'
}

# Read a single field from meta/snap.yaml inside a .snap (SquashFS) file.
snap_yaml_field() {
    local snap_file="$1" field="$2"
    unsquashfs -quiet -cat "$snap_file" meta/snap.yaml 2>/dev/null \
        | grep "^${field}:" \
        | awk '{print $2}'
}

# Extract content-interface default-providers from plugs section.
# Handles both inline (default-provider: snapname:slot) and block YAML forms.
snap_content_deps() {
    local snap_file="$1"
    unsquashfs -quiet -cat "$snap_file" meta/snap.yaml 2>/dev/null \
        | awk '/^plugs:/{in_plugs=1} in_plugs && /default-provider:/{print $2}' \
        | sed 's/:.*//'   # strip slot suffix: "gtk-common-themes:gtk-3-themes" -> "gtk-common-themes"
}

# ── Core download logic ───────────────────────────────────────────────────────

download_snap() {
    local name="$1" indent="${2:-}" extra_flags="${3:-}"

    # Skip if already queued/downloaded this session.
    if [[ -n "${DOWNLOADED[$name]+_}" ]]; then
        echo "${indent}  (already downloaded: $name)"
        return 0
    fi
    DOWNLOADED[$name]=1

    # Determine the channel from flags (default: latest/stable).
    local channel="latest/stable"
    if [[ "$extra_flags" =~ --channel[[:space:]=]([^[:space:]]+) ]]; then
        channel="${BASH_REMATCH[1]}"
    fi

    # Ask the store for the current revision on that channel.
    local store_rev snap_file=""
    store_rev=$(store_revision "$name" "$channel")

    if [[ -n "$store_rev" && -f "$TARGET_DIR/${name}_${store_rev}.snap" ]]; then
        echo "${indent}-> $name (revision ${store_rev} already present, skipping)"
        snap_file="$TARGET_DIR/${name}_${store_rev}.snap"
    else
        [[ -n "$store_rev" ]] \
            && echo "${indent}-> $name (store revision ${store_rev})" \
            || echo "${indent}-> $name"
        local -a snap_args=()
        [[ -n "$extra_flags" ]] && read -ra snap_args <<< "$extra_flags"
        if ! (cd "$TARGET_DIR" && timeout 300 snap download "${snap_args[@]}" "$name"); then
            echo "${indent}   !! snap download failed for: $name" >&2
            return 1
        fi
        snap_file=$(find "$TARGET_DIR" -maxdepth 1 -name "${name}_*.snap" 2>/dev/null | sort -V | tail -1)
        if [[ -z "$snap_file" ]]; then
            echo "${indent}   warning: could not locate downloaded file for $name" >&2
            return 0
        fi
    fi

    # Recurse: base snap.
    local base
    base=$(snap_yaml_field "$snap_file" base || true)
    if [[ -n "$base" && "$base" != "none" ]]; then
        echo "${indent}   [base dep] $name -> $base"
        download_snap "$base" "${indent}   "
    fi

    # Recurse: content-interface snaps.
    local dep
    while IFS= read -r dep; do
        [[ -z "$dep" ]] && continue
        echo "${indent}   [content dep] $name -> $dep"
        download_snap "$dep" "${indent}   "
    done < <(snap_content_deps "$snap_file" || true)
}

# ── Argument parsing ──────────────────────────────────────────────────────────

while getopts "f:d:h" opt; do
    case $opt in
        f) PACKAGE_FILE="$OPTARG" ;;
        d) TARGET_DIR="$OPTARG"   ;;
        h) usage ;;
        *) usage ;;
    esac
done

[[ -z "$PACKAGE_FILE" || -z "$TARGET_DIR" ]] && usage

if [[ ! -f "$PACKAGE_FILE" ]]; then
    echo "error: package file not found: $PACKAGE_FILE" >&2
    exit 1
fi

check_deps
mkdir -p "$TARGET_DIR"

echo "Package file : $PACKAGE_FILE"
echo "Target dir   : $TARGET_DIR"
echo "───────────────────────────────────────"

# ── Main loop ─────────────────────────────────────────────────────────────────

while IFS= read -r line <&3; do
    line="${line%%#*}"                          # strip inline comments
    line="${line#"${line%%[![:space:]]*}"}"     # ltrim
    line="${line%"${line##*[![:space:]]}"}"     # rtrim
    [[ -z "$line" ]] && continue
    read -r pkg extra_flags <<< "$line"        # first word = name; rest = flags
    download_snap "$pkg" "" "$extra_flags"
done 3< "$PACKAGE_FILE"

echo "───────────────────────────────────────"
echo "Done. Downloaded ${#DOWNLOADED[@]} snap(s) to $TARGET_DIR"
