#!/bin/sh
# Installs the latest meta-benchmark release into ~/.local/bin
# (or $META_BENCHMARK_INSTALL_DIR):
#   curl -fsSL https://raw.githubusercontent.com/danphillips-cloud/meta-benchmark/main/install.sh | sh
set -eu

repo=danphillips-cloud/meta-benchmark
dir=${META_BENCHMARK_INSTALL_DIR:-$HOME/.local/bin}

case "$(uname -s)" in
  Linux) os=linux ;;
  Darwin) os=darwin ;;
  *) echo "meta-benchmark runs on Linux (including WSL) and macOS. This system is $(uname -s). On Windows, install inside WSL2 with Ubuntu instead." >&2
     exit 1 ;;
esac
case "$(uname -m)" in
  x86_64 | amd64) arch=amd64 ;;
  aarch64 | arm64) arch=arm64 ;;
  *) echo "No meta-benchmark release for $(uname -m)" >&2
     exit 1 ;;
esac

archive=meta-benchmark_${os}_$arch.tar.gz
base=https://github.com/$repo/releases/latest/download
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

echo "Downloading $archive"
curl -fsSL "$base/$archive" -o "$tmp/$archive"
curl -fsSL "$base/checksums.txt" -o "$tmp/checksums.txt"
# macOS ships shasum rather than sha256sum.
if command -v sha256sum >/dev/null; then sha256="sha256sum"; else sha256="shasum -a 256"; fi
(cd "$tmp" && grep " $archive\$" checksums.txt | $sha256 -c --quiet -)
tar -xzf "$tmp/$archive" -C "$tmp" meta-benchmark

mkdir -p "$dir"
install -m 0755 "$tmp/meta-benchmark" "$dir/meta-benchmark"
echo "Installed $("$dir/meta-benchmark" --version) to $dir/meta-benchmark"

case ":$PATH:" in
  *":$dir:"*) ;;
  *) echo "Add $dir to your PATH, for example: echo 'export PATH=\"$dir:\$PATH\"' >> ~/.bashrc (or ~/.zshrc on macOS)" ;;
esac
echo "Next: run 'meta-benchmark' in a project directory."
