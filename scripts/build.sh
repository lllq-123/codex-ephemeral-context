#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 3 ]]; then
  echo "usage: bash scripts/build.sh PATCHED_SOURCE_DIRECTORY OFFICIAL_CODE_MODE_HOST NEW_BUNDLE_DIRECTORY" >&2
  exit 2
fi
source_dir="$(cd "$1" && pwd)"
host_path="$2"
bundle_dir="$3"
expected_host_sha=5b2c075ac2380fa04d76d7313fbc044d29c8d0a0d0b9138415acd4610211ca03
if [[ "$(uname -s)" != Linux || "$(uname -m)" != x86_64 ]]; then
  echo "this build recipe is verified only for Linux x86_64" >&2
  exit 2
fi
if [[ -e "$bundle_dir" || -L "$bundle_dir" ]]; then
  echo "refusing to overwrite an existing bundle: $bundle_dir" >&2
  exit 2
fi
if [[ ! -x "$host_path" ]] || [[ "$(sha256sum "$host_path" | cut -d ' ' -f 1)" != "$expected_host_sha" ]]; then
  echo "provide the official 0.159.2 Linux x86_64 musl code-mode host with the documented SHA256" >&2
  exit 3
fi
if [[ "$(git -C "$source_dir" rev-parse HEAD)" != ff6aec96948b70d94983af2641a6b67c94faeff5 ]]; then
  echo "source must be based on the pinned Codex 0.159.2 commit" >&2
  exit 3
fi
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
(
  cd "$source_dir"
  sha256sum --check "$repo_root/patches/SOURCE_SHA256SUMS"
)
export RUSTUP_TOOLCHAIN=1.95.0
export CARGO_BUILD_JOBS=2
export CARGO_INCREMENTAL=0
export CARGO_TARGET_DIR="$source_dir/target-context"
export CARGO_PROFILE_RELEASE_LTO=false
export CARGO_PROFILE_RELEASE_DEBUG=none
export CARGO_PROFILE_RELEASE_STRIP=symbols
cargo build --locked --manifest-path "$source_dir/codex-rs/Cargo.toml" \
  -p codex-cli --release
mkdir -p "$(dirname "$bundle_dir")"
mkdir "$bundle_dir"
install -m 0755 "$CARGO_TARGET_DIR/release/codex" "$bundle_dir/codex"
install -m 0755 "$host_path" "$bundle_dir/codex-code-mode-host"
sha256sum "$bundle_dir/codex" "$bundle_dir/codex-code-mode-host"
printf 'Built bundle: %s\n' "$bundle_dir"
