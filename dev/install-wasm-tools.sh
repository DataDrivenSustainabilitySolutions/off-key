#!/usr/bin/env bash
set -euo pipefail

prefix=${1:?Pass the installation prefix}
version=1.264.0
has_version() {
  [[ "$("$1" --version | awk '{print $2}')" == "$version" ]]
}

if [[ -z "${GITHUB_ACTIONS:-}" && -x "$prefix/bin/wasm-tools" ]] &&
  has_version "$prefix/bin/wasm-tools"; then
  exit 0
fi

arch=$(uname -m)
case "$arch" in
  x86_64) sha256=cd8f0476b2cf39b5ea938b1617cfd26b288323049ba623db111b49da718fd4a1 ;;
  aarch64) sha256=1646cc35fb7c740c466595608588ee82e98b09f46b3976c6c79340c942df5bda ;;
  *) exec cargo install wasm-tools --locked --version "$version" --root "$prefix" ;;
esac

name="wasm-tools-$version-$arch-linux"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL --proto '=https' --max-time 60 \
  "https://github.com/bytecodealliance/wasm-tools/releases/download/v$version/$name.tar.gz" > "$tmp/archive"
echo "$sha256  $tmp/archive" | sha256sum --check -
tar -xzf "$tmp/archive" -C "$tmp" "$name/wasm-tools"
has_version "$tmp/$name/wasm-tools" || { echo "Expected wasm-tools $version" >&2; exit 1; }
install -Dm755 "$tmp/$name/wasm-tools" "$prefix/bin/wasm-tools"
