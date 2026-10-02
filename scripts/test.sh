#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "usage: bash scripts/test.sh PATCHED_SOURCE_DIRECTORY" >&2
  exit 2
fi
source_dir="$(cd "$1" && pwd)"
if [[ "$(git -C "$source_dir" rev-parse HEAD)" != ff6aec96948b70d94983af2641a6b67c94faeff5 ]]; then
  echo "source must be based on the pinned Codex 0.159.2 commit" >&2
  exit 3
fi
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
(
  cd "$source_dir"
  sha256sum --check "$repo_root/patches/SOURCE_SHA256SUMS"
)
export CARGO_BUILD_JOBS=2
export CARGO_INCREMENTAL=0
export RUSTUP_TOOLCHAIN=1.95.0
log_dir="$(mktemp -d "${TMPDIR:-/tmp}/codex-context-tests.XXXXXX")"
printf 'Test logs: %s\n' "$log_dir"

run_test() {
  local label="$1"
  shift
  cargo test --locked --manifest-path "$source_dir/codex-rs/Cargo.toml" \
    "$@" -- --test-threads=1 2>&1 | tee "$log_dir/$label.log"
  if ! grep -Eq '^running [1-9][0-9]* tests?$' "$log_dir/$label.log"; then
    echo "$label: filter matched no tests" >&2
    exit 4
  fi
}

run_test retained_ids -p codex-core --lib retained_developer_context::tests
run_test local_compaction -p codex-core --lib local_compaction
run_test force_local_compaction -p codex-core --lib chatty_private_binary_always_uses_local_compaction
run_test rollback_pair -p codex-core --lib \
  drop_last_n_user_turns_trims_same_turn_developer_context_before_first_user
run_test rollback_core -p codex-core --lib thread_rollback
run_test rollback_rpc -p codex-app-server --test all 'suite::v2::thread_rollback::'
run_test private_turn_abi -p codex-app-server --test all 'suite::v2::request_only_developer_tail::'
