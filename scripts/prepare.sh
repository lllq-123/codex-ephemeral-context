#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "usage: bash scripts/prepare.sh NEW_SOURCE_DIRECTORY" >&2
  exit 2
fi
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source_dir="$1"
base_commit=ff6aec96948b70d94983af2641a6b67c94faeff5
if [[ -e "$source_dir" || -L "$source_dir" ]]; then
  echo "refusing to overwrite an existing source directory: $source_dir" >&2
  exit 2
fi
(
  cd "$repo_root/patches"
  sha256sum --check SHA256SUMS
)
git clone --depth 1 --branch rust-v0.159.2 \
  https://github.com/openai/codex.git "$source_dir"
if [[ "$(git -C "$source_dir" rev-parse HEAD)" != "$base_commit" ]]; then
  echo "upstream tag does not resolve to the pinned commit" >&2
  exit 3
fi
while read -r digest patch_file; do
  [[ -n "$digest" ]] || continue
  git -C "$source_dir" apply --check "$repo_root/patches/$patch_file"
  git -C "$source_dir" apply "$repo_root/patches/$patch_file"
done < "$repo_root/patches/SHA256SUMS"
(
  cd "$source_dir"
  sha256sum --check "$repo_root/patches/SOURCE_SHA256SUMS"
)
printf 'Prepared Codex 0.159.2 with all four patches: %s\n' "$source_dir"
