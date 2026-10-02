#!/usr/bin/env python3
"""Exercise the private turn/start ABI using only Python's standard library.

SSE fixtures follow openai/codex rust-v0.159.2's app-server test helpers.
This is a context-lifespan probe, not a secure-erasure test.
"""

import argparse
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import uuid


RETAINED_KEY = "chatty.private.retained_developer_context.v1"
TAIL_KEY = "chatty.private.request_only_developer_tail.v1"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sse(index):
    response_id = f"resp-probe-{index}"
    item = {
        "type": "message", "role": "assistant", "id": f"msg-probe-{index}",
        "content": [{"type": "output_text", "text": "Offline fixture complete."}],
    }
    events = [
        {"type": "response.created", "response": {"id": response_id}},
        {"type": "response.output_item.done", "item": item},
        {"type": "response.completed", "response": {
            "id": response_id, "usage": {
                "input_tokens": 0, "input_tokens_details": None,
                "output_tokens": 0, "output_tokens_details": None, "total_tokens": 0,
            },
        }},
    ]
    return "".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
        for event in events
    ).encode()


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with self.server.capture_lock:
            index = len(self.server.requests)
            self.server.requests.append(body)
            self.server.fake_auth.append(
                self.headers.get("Authorization") == "Bearer offline-probe-fake-key"
            )
        if index < 3:
            payload = sse(index)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
        else:
            self.send_error(400, "Unexpected extra model request")
            return
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class AppServer:
    def __init__(self, codex, cwd, env, stderr):
        self.process = subprocess.Popen(
            [str(codex), "app-server", "--listen", "stdio://"],
            cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=stderr, text=True, start_new_session=True,
        )
        self.messages = queue.Queue()
        self.sequence = 0
        self.reader = threading.Thread(target=self.read_stdout, daemon=True)
        self.reader.start()

    def read_stdout(self):
        try:
            for line in self.process.stdout:
                self.messages.put(json.loads(line))
        except Exception as exc:
            self.messages.put({"probeReaderError": str(exc)})
        finally:
            self.messages.put(None)

    def send(self, message):
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def receive(self, deadline):
        remaining = deadline - time.monotonic()
        require(remaining > 0, "app-server timed out; inspect app-server.stderr")
        try:
            message = self.messages.get(timeout=remaining)
        except queue.Empty:
            raise RuntimeError("app-server timed out; inspect app-server.stderr") from None
        require(message is not None, "app-server exited; inspect app-server.stderr")
        require("probeReaderError" not in message, "Invalid app-server JSON output")
        if "id" in message and "method" in message:
            self.send({"id": message["id"], "error": {
                "code": -32601, "message": "Probe does not accept server requests",
            }})
            raise RuntimeError("Unexpected app-server request")
        return message

    def call(self, method, params):
        self.sequence += 1
        request_id = self.sequence
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + 30
        while True:
            message = self.receive(deadline)
            if message.get("id") == request_id:
                require("error" not in message, f"{method} rejected: {message.get('error')}")
                return message["result"]

    def turn(self, thread_id, text, context=None):
        params = {"threadId": thread_id, "input": [{
            "type": "text", "text": text, "text_elements": [],
        }]}
        if context:
            params["additionalContext"] = {
                key: {"kind": "application", "value": value}
                for key, value in context.items()
            }
        result = self.call("turn/start", params)
        turn_id = result["turn"]["id"]
        deadline = time.monotonic() + 30
        while True:
            message = self.receive(deadline)
            if message.get("method") == "turn/completed":
                turn = message["params"]["turn"]
                require(turn["id"] == turn_id, "Completed the wrong turn")
                require(turn["status"] == "completed", f"Turn failed: {turn.get('error')}")
                return

    def stop(self):
        # Kill only the new process group, including any fixture tool child.
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait(timeout=5)
        self.process.stdin.close()
        self.reader.join(timeout=2)
        self.process.stdout.close()


def position(items, role, text):
    matches = [i for i, item in enumerate(items)
               if item.get("role") == role and any(
                   span.get("type") == "input_text" and span.get("text") == text
                   for span in item.get("content", []))]
    require(len(matches) == 1, f"Expected exactly one {role} marker")
    return matches[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True, type=Path,
                        help="Patched codex executable with matching host beside it")
    parser.add_argument("--work-dir", required=True, type=Path,
                        help="Explicit empty directory; retains isolated diagnostics")
    args = parser.parse_args()
    codex = args.codex.resolve(strict=True)
    require(codex.is_file() and os.access(codex, os.X_OK), "codex must be executable")
    host = codex.parent / "codex-code-mode-host"
    require(host.is_file() and os.access(host, os.X_OK), "Matching host must be beside codex")
    root = args.work_dir.absolute()
    require(not root.is_symlink(), "work-dir cannot be a symlink")
    require(root.resolve() == root, "work-dir cannot traverse symlinks or '..'")
    root.mkdir(parents=True, exist_ok=True)
    require(root.is_dir() and not any(root.iterdir()), "work-dir must be empty")
    home, cwd, temporary = [root / name for name in ("codex-home", "work", "tmp")]
    for path in (home, cwd, temporary):
        path.mkdir()
    marker = "OFFLINE_PROBE_" + uuid.uuid4().hex
    user, retained, tail, updated, new_tail, omitted = [
        marker + "_" + name for name in
        ("USER", "RETAINED", "TAIL", "UPDATED", "NEW_TAIL", "OMITTED")
    ]
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    server.daemon_threads = True
    server.requests, server.fake_auth = [], []
    server.capture_lock = threading.Lock()
    base_url = f"http://127.0.0.1:{server.server_port}/v1"
    (home / "config.toml").write_text(f'''model = "mock-model"
model_provider = "offline_mock"
approval_policy = "never"
sandbox_mode = "danger-full-access"
model_auto_compact_token_limit = 100000
chatgpt_base_url = "{base_url}"
check_for_update_on_startup = false

[features]
unified_exec = true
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
''', encoding="utf-8")
    # Build a fresh environment: never inherit login keys, account config or hooks.
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home),
        "CODEX_HOME": str(home), "TMPDIR": str(temporary),
        "XDG_CONFIG_HOME": str(home / "xdg-config"),
        "XDG_DATA_HOME": str(home / "xdg-data"),
        "XDG_CACHE_HOME": str(home / "xdg-cache"),
        "CODEX_APP_SERVER_MANAGED_CONFIG_PATH": str(home / "managed_config.toml"),
        "OFFLINE_PROBE_API_KEY": "offline-probe-fake-key",
        "OPENAI_BASE_URL": base_url, "RUST_LOG": "warn",
        "LANG": "C.UTF-8", "NO_PROXY": "127.0.0.1,localhost,::1",
        "no_proxy": "127.0.0.1,localhost,::1",
    }
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                "http_proxy", "https_proxy", "all_proxy"):
        env[key] = "http://127.0.0.1:8889"
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    app = None
    try:
        with (root / "app-server.stderr").open("w", encoding="utf-8") as stderr:
            app = AppServer(codex, cwd, env, stderr)
            app.call("initialize", {
                "clientInfo": {"name": "offline-context-probe", "version": "1"},
                "capabilities": {"experimentalApi": True},
            })
            app.send({"method": "initialized"})
            thread = app.call("thread/start", {
                "model": "mock-model", "modelProvider": "offline_mock",
                "cwd": str(cwd), "approvalPolicy": "never",
                "sandbox": "danger-full-access", "historyMode": "legacy",
            })["thread"]
            rollout = Path(thread["path"]).resolve()
            require(rollout.is_relative_to(home), "Rollout escaped isolated CODEX_HOME")
            app.turn(thread["id"], user, {RETAINED_KEY: retained, TAIL_KEY: tail})
            app.turn(thread["id"], updated, {TAIL_KEY: new_tail})
            app.turn(thread["id"], omitted)
            app.stop()
            app = None
        requests = server.requests
        require(len(requests) == 3, "Expected exactly three ordinary turn requests")
        require(all(server.fake_auth), "Mock must receive only the fake API key")
        items = requests[0]["input"]
        b = position(items, "developer", retained)
        c = position(items, "user", user)
        d = position(items, "developer", tail)
        require(b < c < d == len(items) - 1, "Incorrect retained/user/tail order")
        require(b + 1 == c, "Retained context is not adjacent to its user")
        require(len(items[b].get("id", "")) in range(1, 65), "Invalid retained item ID length")
        for request in requests[1:]:
            require(tail not in json.dumps(request["input"]), "Old tail leaked into a later turn")
            position(request["input"], "developer", retained)
        require(new_tail not in json.dumps(requests[0]["input"]), "New tail appeared early")
        items = requests[1]["input"]
        require(position(items, "user", updated) < position(items, "developer", new_tail)
                == len(items) - 1, "Updated tail has incorrect order")
        require(new_tail not in json.dumps(requests[2]["input"]), "Omitted tail leaked")
        position(requests[2]["input"], "user", omitted)
        durable = rollout.read_text(encoding="utf-8")
        require(tail not in durable and new_tail not in durable, "Tail persisted to rollout")
        rows = [json.loads(line) for line in durable.splitlines()]
        persisted = [row["payload"] for row in rows if row.get("type") == "response_item"]
        r = persisted[position(persisted, "developer", retained)]
        u = persisted[position(persisted, "user", user)]
        retained_metadata = r.get("internal_chat_message_metadata_passthrough") or {}
        user_metadata = u.get("internal_chat_message_metadata_passthrough") or {}
        require(retained_metadata.get("turn_id")
                and retained_metadata["turn_id"] == user_metadata.get("turn_id"),
                "Retained/user persisted turn IDs differ")
        summary = {
            "passed": True, "turns": 3, "responses_requests": 3,
            "retained_before_user": True, "tail_last": True,
            "later_turn_drops_old_tail": True, "tail_update_and_omission": True,
            "retained_persists": True, "retained_user_share_turn_id": True,
            "rollout_excludes_tails": True, "fake_auth_only": True,
            "app_server_stopped": True,
            "not_covered": ["retry", "tool_continuation", "rollback", "resume",
                            "compaction", "secure_erasure"],
        }
        (root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary))
    finally:
        if app is not None:
            app.stop()
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Probe failed: {exc}", file=sys.stderr)
        sys.exit(1)
