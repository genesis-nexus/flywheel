#!/bin/sh
# Install Flywheel from a published release, then put the flywheel command on PATH.
#
#   curl -fsSL https://raw.githubusercontent.com/genesis-nexus/flywheel/release/2/scripts/install.sh | sh
#   curl -fsSL ... | sh -s -- --version v0.2.0
#
# This script only downloads, verifies and unpacks. Setup is the command it installs:
# run `flywheel setup --repo owner/repository --github-token ...` when it finishes.
set -eu

REPOSITORY="genesis-nexus/flywheel"
DOWNLOAD_URL="${FLYWHEEL_DOWNLOAD_URL:-https://github.com/$REPOSITORY/releases/download}"
INSTALL_DIR="${FLYWHEEL_INSTALL_DIR:-$HOME/.local/share/flywheel}"
LAUNCHER_DIR="${FLYWHEEL_LAUNCHER_DIR:-$HOME/.local/bin}"
VERSION=""
DRY_RUN=0

usage() {
    cat <<'USAGE'
Install Flywheel from a published release.

  --version TAG     Install this tag, for example v0.2.0. Default: the latest published release.
  --dir DIR         Unpack the release here. Default: ~/.local/share/flywheel
  --launcher-dir DIR  Put the flywheel command here. Default: ~/.local/bin
  --dry-run         Print what would be downloaded, and change nothing.
  -h, --help        Print this message.

The download is checked against the release's .sha256 file before anything is unpacked.
USAGE
}

while [ $# -gt 0 ]; do
    case "$1" in
        --version) VERSION="${2:?--version needs a tag}"; shift 2 ;;
        --dir) INSTALL_DIR="${2:?--dir needs a folder}"; shift 2 ;;
        --launcher-dir) LAUNCHER_DIR="${2:?--launcher-dir needs a folder}"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
    esac
done

fetch() {
    if command -v curl >/dev/null 2>&1; then curl -fsSL "$1"; else wget -qO- "$1"; fi
}

download() {
    if command -v curl >/dev/null 2>&1; then curl -fsSL -o "$2" "$1"; else wget -qO "$2" "$1"; fi
}

checksum() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
    else shasum -a 256 "$1" | cut -d' ' -f1
    fi
}

system=$(uname -s)
machine=$(uname -m)
case "$system/$machine" in
    Darwin/arm64) platform=macos-arm64 ;;
    Darwin/x86_64) platform=macos-x64 ;;
    Linux/x86_64) platform=linux-x64 ;;
    *)
        echo "There is no Flywheel archive for $system on $machine yet." >&2
        echo "Build from source instead: check out the release tag and follow README.md." >&2
        exit 1
        ;;
esac

if [ -z "$VERSION" ]; then
    VERSION=$(fetch "https://api.github.com/repos/$REPOSITORY/releases/latest" |
        sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -1)
    if [ -z "$VERSION" ]; then
        echo "No published release found for $REPOSITORY." >&2
        echo "Download an archive from https://github.com/$REPOSITORY/releases instead." >&2
        exit 1
    fi
fi

release=${VERSION#v}
name="flywheel-$release-$platform.tar.gz"
url="$DOWNLOAD_URL/$VERSION"

if [ "$DRY_RUN" = "1" ]; then
    echo "Would download $url/$name and $url/$name.sha256"
    echo "Would unpack into $INSTALL_DIR and put the command in $LAUNCHER_DIR"
    exit 0
fi

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT INT TERM

echo "Downloading $name from $VERSION."
download "$url/$name" "$scratch/$name"
download "$url/$name.sha256" "$scratch/$name.sha256"

expected=$(cut -d' ' -f1 < "$scratch/$name.sha256")
actual=$(checksum "$scratch/$name")
if [ "$expected" != "$actual" ]; then
    echo "$name does not match its published checksum. Nothing was installed." >&2
    exit 1
fi

mkdir -p "$INSTALL_DIR"
tar -xzf "$scratch/$name" -C "$INSTALL_DIR"
root="$INSTALL_DIR/flywheel-$release-$platform"
if [ ! -x "$root/flywheel" ]; then
    echo "The archive did not contain the flywheel command. Nothing was installed." >&2
    exit 1
fi

"$root/flywheel" install --dir "$LAUNCHER_DIR" --force
echo
echo "Next: flywheel setup --repo owner/repository --github-token \"\$GITHUB_TOKEN\""
echo "Then: flywheel status"
