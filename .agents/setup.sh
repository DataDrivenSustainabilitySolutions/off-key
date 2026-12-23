#!/usr/bin/env bash
set -euo pipefail

# Allow PATH and environment exports in ~/.bashrc to take effect in non-interactive shells.
if [[ -f "$HOME/.bashrc" ]]; then
  sed -i '/case \$- in/,/esac/d' "$HOME/.bashrc" 2>/dev/null || true
fi

persist_path() {
  local dir="$1"
  export PATH="$dir:$PATH"
  if [[ -f "$HOME/.bashrc" ]]; then
    local line="export PATH=\"$dir:\$PATH\""
    grep -qxF "$line" "$HOME/.bashrc" || echo "$line" >> "$HOME/.bashrc"
  fi
}

# Node.js 24 (matches docs/development/setup.md and CI)
node_major=""
if command -v node >/dev/null 2>&1; then
  node_major="$(node -p 'process.versions.node.split(".")[0]')"
fi
if [[ "$node_major" != "24" ]]; then
  nvm_dir="${NVM_DIR:-/opt/nvm}"
  if [[ -s "$nvm_dir/nvm.sh" ]]; then
    export NVM_DIR="$nvm_dir"
    # shellcheck source=/dev/null
    source "$NVM_DIR/nvm.sh"
    if ! nvm ls 24 >/dev/null 2>&1; then
      nvm install 24
    fi
    nvm alias default 24 >/dev/null
    node24_bin="$(dirname "$(nvm which 24)")"
    node24_dir="$(dirname "$node24_bin")"
    if [[ -L "$nvm_dir/current" && -w "$nvm_dir" ]]; then
      ln -sfn "$node24_dir" "$nvm_dir/current"
    fi
    persist_path "$node24_bin"
  fi
fi

# Rust wasm32 target and wasm-tools (pinned to components/Dockerfile and CI)
WASM_TOOLS_VERSION="1.264.0"
if command -v rustup >/dev/null 2>&1; then
  rustup target add wasm32-unknown-unknown
fi

current_wasm_tools=""
if command -v wasm-tools >/dev/null 2>&1; then
  current_wasm_tools="$(wasm-tools --version | awk '{print $2}')"
fi
if [[ "$current_wasm_tools" != "$WASM_TOOLS_VERSION" ]]; then
  bin_dir="${CARGO_HOME:-$HOME/.cargo}/bin"
  if [[ ! -d "$bin_dir" || ! -w "$bin_dir" ]]; then
    bin_dir="$HOME/.local/bin"
    mkdir -p "$bin_dir"
    persist_path "$bin_dir"
  fi
  arch="$(uname -m)"
  url="https://github.com/bytecodealliance/wasm-tools/releases/download/v${WASM_TOOLS_VERSION}/wasm-tools-${WASM_TOOLS_VERSION}-${arch}-linux.tar.gz"
  tmpdir="$(mktemp -d)"
  trap 'rm -rf "$tmpdir"' EXIT
  if curl -fsSL "$url" | tar -xz -C "$tmpdir"; then
    install -m 0755 "$tmpdir/wasm-tools-${WASM_TOOLS_VERSION}-${arch}-linux/wasm-tools" "$bin_dir/wasm-tools"
  else
    cargo install wasm-tools --locked --version "$WASM_TOOLS_VERSION"
  fi
  rm -rf "$tmpdir"
  trap - EXIT
fi

# Python workspaces (backend + infra) and cached pre-commit hooks
uv sync --project backend --all-packages --all-groups --frozen
uv sync --project infra --frozen
uv run --project backend pre-commit install-hooks

# Frontend dependencies
npm --prefix frontend ci

# Rust component workspace crates
if command -v cargo >/dev/null 2>&1; then
  cargo fetch --manifest-path components/Cargo.toml --locked
fi
