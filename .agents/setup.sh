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

if command -v rustup >/dev/null 2>&1; then
  rustup target add wasm32-unknown-unknown
fi
prefix="${CARGO_HOME:-$HOME/.cargo}"
if [[ ! -w "$prefix/bin" ]]; then
  prefix="$HOME/.local"
  persist_path "$prefix/bin"
fi
bash dev/install-wasm-tools.sh "$prefix"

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
