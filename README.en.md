# Codex Ephemeral Context

Give Codex a temporary reminder for the current turn without carrying it into the next one. The reminder is appended to a model-request clone, never recorded as conversation history. No after-the-fact JSONL surgery, rollback, or session restart is needed.

[中文](README.md) · [Verification](VERIFICATION.md) · [Offline probe](examples/README.md)

This community project offers two paths for **Codex app-server integrators**.

| What you control or need | Approach | Tested versions |
|---|---|---|
| Your application owns the model request path and you want to run an official binary | [Experimental Python adapter](#stock), no Codex build | Stock 0.177.3 and 0.179.0 |
| Native history pairing, local compaction and legacy rollback | [Original Rust patches](#patched) | Only `rust-v0.159.2` |

<a id="stock"></a>
## Try the adapter without building Codex

From the repository root, use Python 3.10+ and a local Codex executable. The probe uses a loopback mock, synthetic data and a separate temporary home. No account or model quota is required.

```bash
python3 examples/stock_probe.py --codex /path/to/codex
python3 -m unittest discover -s tests -v
```

The [adapter](ephemeral_context.py) uses only the standard library. It operates on in-memory request copies in a model transport you control. Supply the tail through a separate trusted channel. Passing it in `turn/start.additionalContext` would instead save it in stock history. Installing a CLI plugin or a regular hook alone cannot provide this integration.

See the [integration example](examples/adapter.md) for tool follow-ups, WebSocket deltas, rollback and cold resume. This distribution excludes login handling, a forwarding service, private configuration and prebuilt binaries. Use only a request path you are authorized to control.

## Two context lifetimes

Applications often supply a current mode, short reminder, or UI state every turn. Recording each update as history accumulates stale instructions; deleting old entries afterward changes an existing prefix.

| Context | Current request | Subsequent history |
|---|---|---|
| **Request-only tail** | Developer message at the end of the request clone | Not retained; provide a new value next turn or omit it |
| **Retained context** | Developer message immediately before the current user | The adapter rebuilds pairs by user item ID with application-managed persistence. The Rust patches pair items in native history |

Retained context is optional. The first sampling request looks like:

```text
fixed instructions → history → [optional retained] → current user → temporary tail
```

Tool calls and results continue to enter real history. Each later sampling request or retry in the same turn appends the same tail to the **end of the entire request clone**, after any tool traffic. The next actual turn starts from history without the old tail. This avoids rewriting an earlier history prefix; provider cache behavior and other request changes still determine actual cache hits. No fixed savings are promised.

**Ephemeral means a context lifetime, not secure deletion.** The tail is sent to the model provider. Application logs, model replies, and tool arguments can still record or repeat it. This is not a secret-delivery feature.

<a id="patched"></a>
## Calling the patched app-server

Follow the [official app-server lifecycle](https://learn.chatgpt.com/docs/app-server#lifecycle-overview): `initialize`, `initialized`, then `thread/start` or `thread/resume`. Send the following to a binary **built with this patch set**:

```json
{
  "id": 3,
  "method": "turn/start",
  "params": {
    "threadId": "YOUR_THREAD_ID",
    "input": [{"type": "text", "text": "Review this change.", "text_elements": []}],
    "additionalContext": {
      "chatty.private.request_only_developer_tail.v1": {
        "kind": "application",
        "value": "For this turn, focus on boundary conditions and keep the conclusion brief."
      }
    }
  }
}
```

For background that should remain attached to the current user, optionally add this entry to the same `additionalContext` object:

```json
"chatty.private.retained_developer_context.v1": {
  "kind": "application",
  "value": "The build target associated with this user message is Linux x86_64."
}
```

- These are project-specific ABI keys. Their names are preserved so the public patches match the running implementation.
- Each value must be nonempty and at most **40,000 UTF-8 bytes**. The kind must be `application`, and `input` must be nonempty. XML wrappers are not required.
- The content has **developer instruction authority**. Construct it in a trusted application; do not promote untrusted web pages, comments, or other users' input into it.
- The keys are accepted on `turn/start` and rejected on `turn/steer`.
- Use serial turns: wait for `turn/completed` before starting the next one. A `turn/start` during an active turn may steer that turn rather than establish a new lifetime.
- Supply the reminder again if needed next turn; otherwise omit the key. Do not send an empty value or a cleanup message.

## Why four patches?

This release preserves the complete patch set used together, rather than extracting an unverified single-field variant. Adopting it also adopts the following global behavior:

| Patch | Change |
|---|---|
| `0001` | Both lifetimes, validation, paired history/compaction handling; omitted `historyMode` defaults to `legacy` for new threads |
| `0002` | Local compaction preserves the first stable developer prefix with the recognized format |
| `0003` | **Manual and automatic compaction use the local path for every provider**, allowing pair and prefix preservation |
| `0004` | Restores the legacy `thread/rollback` runtime chain; rejects paginated history and active turns |

The stable prefix marker is `<CHATTY_STABLE_CONTEXT abi="1">`. Creating it and ensuring uniqueness are the caller's responsibility. The patches do not inject it automatically, and tail-only use does not require one.

Retained pairing requires a private item ID, immediate adjacency to a user, and a shared nonempty turn ID. Arbitrary developer messages are not paired. Legacy long retained IDs are shortened only in the request clone, leaving history untouched. Native local compaction uses text fallback for media-bearing user messages; a summary can retain the meaning of earlier background. Rollback changes visible history, not the original log bytes, files, or external tool side effects.

## Reproduce from source

The supplied recipe targets **Linux x86_64**. Install Git, Bash, Python 3, Rust/rustup, and upstream Codex's system build dependencies, including a C/C++ toolchain, OpenSSL development files, and pkg-config. Rust is pinned to `1.95.0`. A full Rust build is large: provision adequate disk and memory. Scripts use two Cargo jobs and serial tests.

```bash
git clone https://github.com/lllq-123/codex-ephemeral-context.git
cd codex-ephemeral-context
bash scripts/prepare.sh ../codex-context-source
rustup toolchain install 1.95.0 --profile minimal
bash scripts/test.sh ../codex-context-source
```

`prepare.sh` verifies patch SHA256 values, clones the pinned tag, checks that it resolves to commit `ff6aec96948b70d94983af2641a6b67c94faeff5`, and checks/applies each patch in order. The destination must not exist. Source and logs remain available for inspection. `test.sh` runs the relevant Rust tests and rejects filters that match zero tests.

The build also requires the **matching official `codex-code-mode-host`**. Download and extract `codex-code-mode-host-x86_64-unknown-linux-musl.tar.gz` from the [official 0.159.2 release](https://github.com/openai/codex/releases/tag/rust-v0.159.2), or use the file from an official installation of exactly that version. The extracted executable must have this SHA256:

```text
5b2c075ac2380fa04d76d7313fbc044d29c8d0a0d0b9138415acd4610211ca03
```

```bash
bash scripts/build.sh ../codex-context-source \
  /path/to/official/codex-code-mode-host ../codex-context-bundle
```

The output directory must not exist. Keep its `codex` and `codex-code-mode-host` together: Codex finds the host beside its own executable. The script neither replaces an existing installation nor changes configuration or starts a daemon. A missing or mismatched host fails the build recipe.

Run the [offline probe](examples/README.md) to inspect actual requests and rollout behavior. It uses a loopback mock model service and isolated working directory and `CODEX_HOME`; no real account or model quota is required. Authentication, application logging, and production endpoint selection remain your application's responsibility.

## Version and maintenance

- Upstream: [OpenAI Codex at the pinned commit](https://github.com/openai/codex/tree/ff6aec96948b70d94983af2641a6b67c94faeff5), `rust-v0.159.2`.
- Exact patch bytes: [SHA256SUMS](patches/SHA256SUMS). They match the implementation running at publication time.
- Evidence and limits: [VERIFICATION.md](VERIFICATION.md). This is not a zero-bug or cross-version compatibility claim.
- For upgrades, port the source and recheck all four global behaviors and mock requests. Do not silently fall back to stock Codex or apply the patches to a newer version without verification.

For Claude Code, see the separate [claude-code-ephemeral-reminders](https://github.com/lllq-123/claude-code-ephemeral-reminders) project. The purpose is similar; the runtime and implementation are different.

## License and credits

The adapter, tutorials, scripts, and patches in this repository are released under [Apache-2.0](LICENSE). Patches contain upstream Codex context; preserve [NOTICE](NOTICE) and [UPSTREAM-NOTICE](UPSTREAM-NOTICE). Users obtain the official host from upstream; no binaries are distributed here.

Published by [lllq-123](https://github.com/lllq-123) with Chatty / Codex. This community project is not affiliated with OpenAI.
