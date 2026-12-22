# Offline request probes

For an **unmodified Codex 0.177.3 or 0.179.0**, use
[stock_probe.py](stock_probe.py) with Python 3.10+. Start with the
[adapter guide](adapter.md) and [recorded results](stock-proof.json).

## Original patch probe · 0.159.2

Python 3.9+ and a patched Codex executable are required. Keep the matching
`codex-code-mode-host` executable beside `codex`. No Python packages, login,
account files, or real model endpoint are needed. The published run was on
Linux with `/bin/sh` available; other platforms have not been verified.

```sh
python3 examples/probe.py \
  --codex /absolute/path/to/patched-bundle/codex \
  --work-dir /tmp/tg-context-probe
```

`--work-dir` must be absent or an empty directory. The probe creates its own
working directory, `CODEX_HOME`, configuration, fake key, and loopback Responses
SSE server. It launches `codex app-server --listen stdio://` as a standalone
process and stops its process group on completion or failure. It does not use an
existing daemon or thread. No command tools execute.

The mock is the only configured model endpoint. Child proxy variables use
`http://127.0.0.1:8889`; only loopback addresses bypass the proxy. No actual model
is called. The child environment does not inherit credentials or user config.

Three ordinary turns produce three captured HTTP requests: tail A, tail B, then
no tail. Each turn finishes before the next starts, with no rollback between
them. Assertions verify retained context immediately before its user, the tail
last in the request, retained context in later requests, replacement and omission
of the tail, and retained/user pairing in rollout without either tail. A failing check
exits nonzero. Success prints a path-free JSON summary and saves `summary.json`.
`app-server.stderr` and the isolated rollout remain in the work directory for
inspection. Remove that exact directory when finished, after the probe exits.

This demonstrates **context lifespan**, not secure erasure: captured requests,
process memory, diagnostics, provider logs, and backups can retain submitted
content. Retry, tool continuation, rollback, resume, and compaction are outside
this example's coverage; the patch's Rust tests cover retry and continuation.
An executed run against a patched 0.159.2 bundle is recorded in
[`proof.json`](proof.json); its three turns and three requests passed.
The SSE fixtures follow the [upstream 0.159.2 app-server helpers](https://github.com/openai/codex/blob/rust-v0.159.2/codex-rs/app-server/tests/common/responses.rs)
and [core event helpers](https://github.com/openai/codex/blob/rust-v0.159.2/codex-rs/core/tests/common/responses.rs).
