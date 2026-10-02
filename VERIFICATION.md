# Verification and limits

Release preparation: **2026-10-02**. Upstream base: Codex `0.159.2`, commit
`ff6aec96948b70d94983af2641a6b67c94faeff5`.

## Evidence produced for this publication

- Cloned the official pinned tag into a new source tree, verified the commit,
  and successfully checked/applied all four patches in order.
- Verified that all four patch SHA256 values match the running implementation.
  [SHA256SUMS](patches/SHA256SUMS) records the patch bytes;
  [SOURCE_SHA256SUMS](patches/SOURCE_SHA256SUMS) records the resulting 29 changed
  or added source files. The scripts check these source hashes before tests or
  a build, so this recipe intentionally rejects edits to those files.
- Ran the new [offline probe](examples/probe.py) against the corresponding
  patched `0.159.2` executable: **three ordinary completed turns, three model
  requests, no rollback between them**. Tail A was replaced by tail B, then
  omitted. Each appeared only in its own turn. Retained context preceded its
  user and survived in history; neither tail was written to rollout.
  The sanitized result is [proof.json](examples/proof.json).
- The probe used a loopback mock Responses service, dummy credentials,
  an isolated working directory and `CODEX_HOME`. No real model request or
  account was used. Child processes were stopped and the temporary test state
  was removed after preserving the sanitized result.
- Read through all public patches, documentation, and scripts for deployment
  dependencies and private data. Public examples contain synthetic text;
  no live conversations, account credentials, personal prompts, or host
  configuration are included. Shell scripts pass `bash -n`.

The ordinary-next-turn test is useful because the existing Rust integration
test rolls back before its later turn. It independently covers the no-cleanup
case without assuming that rollback caused the old tail to disappear.

## Earlier verification of the same patch bytes

The maintainer's deployment record dated 2026-09-30 records these passing
targeted Rust tests:

| Area | Recorded tests |
|---|---:|
| Retained item IDs | 2 |
| Local compaction | 10 |
| Paired rollback boundary | 1 |
| Legacy rollback core | 8 |
| App-server rollback | 3 |
| Private turn ABI | 2 |

The private turn ABI tests include a retried HTTP request and a command-tool
continuation. The patch set also contains a force-local-compaction selector
test; the public `scripts/test.sh` explicitly runs it as a separate filter.

These counts are a **previous maintainer record**, not a fresh execution in
this public checkout. Original raw build logs were not retained for this
release. The public prepare path and offline probe were run; the full Rust
build and targeted suite were **not rebuilt or rerun during publication**.
The additional force-local filter is provided for reproduction, with no new
passing runtime result claimed here.

## Scope of the new probe

The new probe checks ordinary serial `turn/start` calls, request ordering,
retained persistence, request-only replacement/omission, and rollout content.
It does not test retries, tool continuations, rollback, resume, compaction,
concurrent steering, real-provider caching, or other operating systems.
Those remain separate from the claims supported by `examples/proof.json`.

Pinned patches plus one successful probe are not a claim of zero bugs.
Upstream API or source changes require a new port and verification. A tail
can also be repeated in a model output, tool argument, or application log:
absence from the injected rollout item is not a secure-deletion guarantee.
