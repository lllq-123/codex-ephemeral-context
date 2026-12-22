#!/usr/bin/env python3
"""Probe stock Codex 0.177.3/0.179.0 with a loopback Responses SSE fixture.

Usage: python3 examples/stock_probe.py --codex /path/to/codex
Requires Python 3.10+, the standard library, and this repository's Adapter.
Uses temporary state only; stdout contains a publishable JSON summary.
This tests context lifespan, not secure erasure or network sandboxing.
"""

import argparse
import asyncio
from contextlib import suppress
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

from probe import AppServer, position, require, sse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ephemeral_context import Adapter


ROUNDS = (
    {"user": "OFFLINE_STOCK_USER_A", "retained": "OFFLINE_STOCK_RETAINED_A",
     "tail": "OFFLINE_STOCK_TAIL_A", "source": "epctx_a"},
    {"user": "OFFLINE_STOCK_USER_B", "retained": "OFFLINE_STOCK_RETAINED_B",
     "tail": "OFFLINE_STOCK_TAIL_B", "source": "epctx_b"},
    {"user": "OFFLINE_STOCK_USER_C"},
)


class MockHandler(BaseHTTPRequestHandler):
    """Project captured raw requests locally; never forward any connection."""

    def log_message(self, *_args):
        pass

    def do_CONNECT(self):
        # This listener is also the child's rejecting proxy for non-loopback URLs.
        self.send_error(403, "External connections are disabled")

    def do_POST(self):
        future = None
        try:
            self.connection.settimeout(10)
            require(self.path == "/v1/responses", "Unsupported endpoint")
            require(self.headers.get("Content-Encoding", "identity") == "identity",
                    "Compressed requests are outside this example")
            size = int(self.headers.get("Content-Length", "0"))
            require(0 < size <= 16 * 1024 * 1024, "Invalid request size")
            body = json.loads(self.rfile.read(size))
            require(isinstance(body, dict), "Expected a JSON object")
            with self.server.capture_lock:
                index = len(self.server.raw_requests)
                require(index < len(ROUNDS), "Unexpected extra model request")
                self.server.raw_requests.append(deepcopy(body))
                self.server.fake_auth.append(
                    self.headers.get("Authorization") == "Bearer offline-probe-fake-key"
                )
            # AppServer.call runs in a worker, leaving the owner loop available to
            # begin the turn while project waits for its prepared registration.
            future = asyncio.run_coroutine_threadsafe(
                self.server.adapter.project(body), self.server.owner_loop
            )
            projected = future.result(timeout=6)
            require(isinstance(projected, dict), "Expected a projected object")
            with self.server.capture_lock:
                self.server.projected_requests.append(projected)
            payload = sse(index)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except Exception:
            if future is not None:
                future.cancel()
            with self.server.capture_lock:
                self.server.failures.append("request_rejected")
            with suppress(OSError):
                self.send_error(400, "Offline fixture rejected the request")


def fixture_config(base_url):
    return f'''model = "mock-model"
model_provider = "offline_mock"
approval_policy = "never"
sandbox_mode = "read-only"
model_auto_compact_token_limit = 100000
chatgpt_base_url = "{base_url}"
check_for_update_on_startup = false

[shell_environment_policy]
inherit = "none"
[features]
code_mode = false
code_mode_host = false
[analytics]
enabled = false
[feedback]
enabled = false

[model_providers.offline_mock]
name = "Offline loopback fixture"
base_url = "{base_url}"
env_key = "OFFLINE_PROBE_API_KEY"
requires_openai_auth = false
wire_api = "responses"
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
stream_idle_timeout_ms = 10000
'''


def fixture_environment(root, base_url):
    home, codex_home, cwd, temporary = [
        root / name for name in ("home", "codex-home", "work", "tmp")
    ]
    for path in (home, codex_home, cwd, temporary):
        path.mkdir()
    (codex_home / "config.toml").write_text(fixture_config(base_url), encoding="utf-8")
    # No os.environ copy: account keys, proxy settings, hooks and config paths
    # from the calling shell never enter the child environment.
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home),
        "CODEX_HOME": str(codex_home), "TMPDIR": str(temporary),
        "XDG_CONFIG_HOME": str(home / "xdg-config"),
        "XDG_DATA_HOME": str(home / "xdg-data"),
        "XDG_CACHE_HOME": str(home / "xdg-cache"),
        "CODEX_APP_SERVER_MANAGED_CONFIG_PATH": str(codex_home / "managed_config.toml"),
        "OFFLINE_PROBE_API_KEY": "offline-probe-fake-key",
        "OPENAI_BASE_URL": base_url, "RUST_LOG": "warn", "LANG": "C.UTF-8",
        "OTEL_SDK_DISABLED": "true",
        "NO_PROXY": "127.0.0.1,localhost,::1",
        "no_proxy": "127.0.0.1,localhost,::1",
    }
    proxy_url = base_url.removesuffix("/v1")
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                "http_proxy", "https_proxy", "all_proxy"):
        env[key] = proxy_url
    return codex_home, cwd, env


def completed_turn(app, thread_id, turn_id):
    deadline = time.monotonic() + 30
    while True:
        message = app.receive(deadline)
        if message.get("method") == "turn/completed":
            params = message["params"]
            require(params["threadId"] == thread_id, "Completed the wrong thread")
            turn = params["turn"]
            require(turn["id"] == turn_id, "Completed the wrong turn")
            return turn["status"]


def close_app(app):
    """Prefer stdio EOF; retain the shared process-group cleanup as a fallback."""
    app.process.stdin.close()
    try:
        app.process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        app.stop()
        return False
    app.reader.join(timeout=2)
    app.process.stdout.close()
    return app.process.returncode == 0 and not app.reader.is_alive()


def wrapped(round_):
    return f"<{round_['source']}>{round_['retained']}</{round_['source']}>"


def verify(server, rollout):
    require(not server.failures, "A mock request was rejected")
    require(len(server.raw_requests) == len(server.projected_requests) == len(ROUNDS),
            "Expected three raw and projected requests")
    require(all(server.fake_auth), "Mock must receive only the fake key")
    tails = [round_["tail"] for round_ in ROUNDS if "tail" in round_]
    for index, (raw, projected) in enumerate(
        zip(server.raw_requests, server.projected_requests)
    ):
        raw_text, projected_text = json.dumps(raw), json.dumps(projected)
        require(all(tail not in raw_text for tail in tails), "Tail entered a raw request")
        for earlier in ROUNDS[:index + 1]:
            user_at = position(projected["input"], "user", earlier["user"])
            if "retained" in earlier:
                raw_at = position(raw["input"], "developer", wrapped(earlier))
                require(raw_at + 1 == position(raw["input"], "user", earlier["user"]),
                        "Raw retained wrapper must precede its user")
                require(position(projected["input"], "developer", earlier["retained"])
                        + 1 == user_at, "Projected retained context must precede its user")
                require(wrapped(earlier) not in projected_text, "Wrapper was not projected")
        current = ROUNDS[index].get("tail", "")
        for tail in tails:
            require((tail in projected_text) == (tail == current),
                    "Projected request contains a stale or missing tail")
        if current:
            require(projected_text.count(current) == 1, "Tail appeared more than once")
            require(position(projected["input"], "developer", current)
                    == len(projected["input"]) - 1, "Tail is not last")
    durable = rollout.read_text(encoding="utf-8")
    require(all(tail not in durable for tail in tails), "Tail persisted to rollout")
    items = [row["payload"] for line in durable.splitlines()
             if (row := json.loads(line)).get("type") == "response_item"]
    for round_ in ROUNDS:
        if "retained" in round_:
            require(position(items, "developer", wrapped(round_))
                    + 1 == position(items, "user", round_["user"]),
                    "Retained additionalContext did not persist beside its user")


async def run(codex, root):
    adapter = Adapter()
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    server.daemon_threads = True
    server.capture_lock = threading.Lock()
    server.raw_requests, server.projected_requests = [], []
    server.fake_auth, server.failures = [], []
    server.adapter, server.owner_loop = adapter, asyncio.get_running_loop()
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    app = None
    try:
        base_url = f"http://127.0.0.1:{server.server_port}/v1"
        codex_home, cwd, env = fixture_environment(root, base_url)
        with (root / "app-server.stderr").open("w", encoding="utf-8") as stderr:
            app = AppServer(codex, cwd, env, stderr)
            initialized = await asyncio.to_thread(app.call, "initialize", {
                "clientInfo": {"name": "offline-stock-probe", "version": "1"},
                "capabilities": {"experimentalApi": True},
            })
            match = re.search(r"\b(\d+\.\d+\.\d+)\b", initialized.get("userAgent", ""))
            version = match.group(1) if match else "unknown"
            require(version in {"0.177.3", "0.179.0"}, "Unsupported fixture version")
            app.send({"method": "initialized"})
            thread = (await asyncio.to_thread(app.call, "thread/start", {
                "model": "mock-model", "modelProvider": "offline_mock",
                "cwd": str(cwd), "approvalPolicy": "never", "sandbox": "read-only",
                "baseInstructions": "Offline fixture. Reply briefly without tools.",
                "developerInstructions": "", "personality": "none",
                "ephemeral": False, "historyMode": "paginated",
            }))["thread"]
            thread_id = thread["id"]
            rollout = Path(thread["path"]).resolve()
            require(rollout.is_relative_to(codex_home), "Rollout escaped temporary state")
            for round_ in ROUNDS:
                adapter.prepare(thread_id)
                params = {"threadId": thread_id, "input": [{
                    "type": "text", "text": round_["user"], "text_elements": [],
                }], "effort": "low", "summary": "none"}
                if "retained" in round_:
                    params["additionalContext"] = {round_["source"]: {
                        "kind": "application", "value": round_["retained"],
                    }}
                try:
                    result = await asyncio.to_thread(app.call, "turn/start", params)
                except Exception:
                    adapter.cancel(thread_id)
                    raise
                turn_id = result["turn"]["id"]
                context = {key: round_[key] for key in ("tail", "retained", "source")
                           if key in round_}
                adapter.begin(thread_id, turn_id, **context)
                status = await asyncio.to_thread(completed_turn, app, thread_id, turn_id)
                adapter.end(thread_id, turn_id)
                require(status == "completed", "Fixture turn failed")
            stopped = await asyncio.to_thread(close_app, app)
            app = None
            require(stopped, "App-server did not exit cleanly after stdio EOF")
        verify(server, rollout)
        return {
            "passed": True, "codex_version": version, "transport": "http",
            "turns": 3, "responses_requests": 3, "raw_requests_exclude_tails": True,
            "projected_tail_last": True, "tail_replacement_and_omission": True,
            "retained_before_user": True, "retained_persists": True,
            "rollout_excludes_tails": True, "fake_auth_only": True,
            "isolated_temporary_state": True, "app_server_stopped": True,
            "not_covered": ["websocket", "retry", "tool_continuation", "rollback",
                            "resume", "compaction", "secure_erasure"],
        }
    finally:
        try:
            if app is not None:
                await asyncio.to_thread(close_app, app)
        finally:
            await asyncio.to_thread(server.shutdown)
            server.server_close()
            await asyncio.to_thread(worker.join, 2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True, type=Path,
                        help="Unmodified Codex 0.177.3 or 0.179.0 executable")
    args = parser.parse_args()
    codex = args.codex.resolve(strict=True)
    require(codex.is_file() and os.access(codex, os.X_OK), "codex must be executable")
    with tempfile.TemporaryDirectory(prefix="codex-stock-probe-") as directory:
        summary = asyncio.run(run(codex, Path(directory)))
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Do not publish raw app-server errors, temporary paths, IDs or payloads.
        print(json.dumps({"passed": False, "error": "offline_probe_failed"}))
        sys.exit(1)
