#!/bin/sh
# Install actionlint, pinned by version and SHA-256 (CHB-265). One copy of the pin for the sandbox
# image (Dockerfile) and CI (the `backend` job). Official release archives from rhysd/actionlint;
# the SHA-256 values come from actionlint_<version>_checksums.txt of that release.
# Usage: install-actionlint.sh DEST_DIR
set -eu
VERSION=1.7.12
SHA256_AMD64=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
SHA256_ARM64=325e971b6ba9bfa504672e29be93c24981eeb1c07576d730e9f7c8805afff0c6

dest=${1:?usage: install-actionlint.sh DEST_DIR}
case "$(uname -m)" in
    x86_64 | amd64) arch=amd64 sha=$SHA256_AMD64 ;;
    aarch64 | arm64) arch=arm64 sha=$SHA256_ARM64 ;;
    *) echo "unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
curl -fsSL -o "$archive" \
    "https://github.com/rhysd/actionlint/releases/download/v${VERSION}/actionlint_${VERSION}_linux_${arch}.tar.gz"
echo "$sha  $archive" | sha256sum -c -
tar -xzOf "$archive" actionlint > "$dest/actionlint"
chmod 0755 "$dest/actionlint"
"$dest/actionlint" -version
