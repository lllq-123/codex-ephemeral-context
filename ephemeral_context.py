"""Request-scoped context for an application-owned Codex Responses transport.

Run one Adapter per trusted client on a single asyncio loop. Do not forward a
rejected request unchanged. See the integration guide for lifecycle boundaries.
"""

from __future__ import annotations

import asyncio
import re
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Iterable


class ContextError(ValueError):
    """The adapter cannot establish the request's identity or context lifetime."""


def _check(condition, reason: str):
    if not condition:
        raise ContextError(reason)


def _id(value):
    _check(isinstance(value, str) and value, "missing identifier")
    return value


def _validate_text(value):
    _check(isinstance(value, str) and len(value.encode()) <= 40_000, "invalid context text")


def _developer(value, item_id=""):
    message = {
        "type": "message",
        "role": "developer",
        "content": [{"type": "input_text", "text": value}],
    }
    if item_id:
        message["id"] = item_id
    return message


def _wrapper(item):
    if item.get("type") == "message" and item.get("role") == "developer":
        parts = item.get("content")
        if isinstance(parts, list) and len(parts) == 1 and isinstance(parts[0], dict):
            if parts[0].get("type") == "input_text" and isinstance(parts[0].get("text"), str):
                return parts[0]["text"]
    return ""


@dataclass(frozen=True)
class Binding:
    """Application-owned mapping. Persist only for the associated thread and user."""

    user_id: str
    retained: str = field(repr=False)
    context_id: str = ""


@dataclass
class _Turn:
    turn_id: str
    tail: str = field(repr=False)
    retained: str = field(repr=False)
    source: str
    current_turn_only: bool
    user_id: str = ""


@dataclass
class _Socket:
    thread: str = ""
    last_id: str = ""
    history: list = field(default_factory=list, repr=False)
    pending: list | None = field(default=None, repr=False)
    created: str = ""


class Adapter:
    """Transform requests without writing prompts, opening sockets or managing login."""

    def __init__(self):
        self._live: dict[str, _Turn] = {}
        self._starting: dict[str, asyncio.Event] = {}
        self._memory: dict[str, dict[str, Binding]] = {}
        self._sockets: dict[object, _Socket] = {}

    def _idle(self, thread_id):
        _check(_id(thread_id) not in self._live and thread_id not in self._starting, "thread busy")

    def prepare(self, thread_id: str):
        """Call before turn/start if the first model request can race its result."""
        self._idle(thread_id)
        self._starting[thread_id] = asyncio.Event()

    def cancel(self, thread_id: str):
        """Release waiters if turn/start failed before returning a turn ID."""
        _check(thread_id in self._starting, "thread is not starting")
        self._starting.pop(thread_id).set()

    def begin(
        self,
        thread_id: str,
        turn_id: str,
        *,
        tail: str = "",
        retained: str = "",
        source: str = "",
        current_turn_only: bool = False,
    ):
        """Supply trusted context out of band once the server assigns a turn ID."""
        _check(_id(thread_id) not in self._live, "thread busy")
        _validate_text(tail)
        _validate_text(retained)
        _check(type(current_turn_only) is bool, "invalid filter setting")
        _check(
            isinstance(source, str)
            and (not source or (retained and re.fullmatch(r"epctx_[A-Za-z0-9_]+", source))),
            "invalid source",
        )
        self._live[thread_id] = _Turn(_id(turn_id), tail, retained, source, current_turn_only)
        if thread_id in self._starting:
            self._starting.pop(thread_id).set()

    def _turn(self, thread_id, turn_id):
        active = self._live.get(thread_id)
        _check(active is not None and active.turn_id == turn_id, "unknown or stale turn")
        return active

    def end(self, thread_id: str, turn_id: str) -> Binding | None:
        """Drop the tail at turn completion, including failed or interrupted turns."""
        turn = self._turn(thread_id, turn_id)
        del self._live[thread_id]
        return self._memory.get(thread_id, {}).get(turn.user_id)

    def restore(self, thread_id: str, bindings: Iterable[Binding]):
        """Replace the idle thread's bindings from an authoritative application index."""
        self._idle(thread_id)
        users, contexts = {}, set()
        for entry in bindings:
            _check(isinstance(entry, Binding), "invalid binding")
            _validate_text(entry.retained)
            _check(entry.retained and _id(entry.user_id) not in users, "empty or duplicate binding")
            _check(isinstance(entry.context_id, str), "invalid context ID")
            if entry.context_id:
                _check(entry.context_id not in contexts, "duplicate context ID")
                contexts.add(entry.context_id)
            users[entry.user_id] = entry
        _check(not contexts.intersection(users), "overlapping item IDs")
        self._memory[thread_id] = users
        for connection, socket in list(self._sockets.items()):
            if socket.thread == thread_id:
                self.release(connection)

    def forget(self, thread_id: str):
        """Evict a retired thread and invalidate its WebSocket baselines."""
        self.restore(thread_id, ())
        self._memory.pop(thread_id)

    async def project(self, body: dict, connection: object | None = None) -> dict:
        """Return a new provider request. Use a separate connection key per WebSocket."""
        _check(isinstance(body, dict), "expected a request object")
        if connection is not None:
            socket = self._sockets.setdefault(connection, _Socket())
            if body.get("type") == "response.interrupt":
                _check(
                    set(body) == {"type", "response_id", "mode"}
                    and socket.created
                    and body["response_id"] == socket.created
                    and body["mode"] == "discard_partial_items",
                    "unmatched interruption",
                )
                return dict(body)
            _check(
                body.get("type") == "response.create" and socket.pending is None,
                "expected one response.create at a time",
            )
        else:
            socket = None

        items = body.get("input")
        _check(isinstance(items, list) and all(isinstance(x, dict) for x in items), "invalid input")
        previous = body.get("previous_response_id")
        if body.get("generate") is False:
            _check(
                socket is not None and not items and not previous,
                "only empty WebSocket warmups supported",
            )
            socket.pending = []
            return deepcopy(body)

        meta = body.get("client_metadata")
        _check(isinstance(meta, dict), "missing client metadata")
        sid, tid = _id(meta.get("thread_id")), _id(meta.get("turn_id"))
        if sid in self._starting:
            try:
                await asyncio.wait_for(self._starting[sid].wait(), 5)
            except asyncio.TimeoutError:
                raise ContextError("turn registration timed out") from None

        turn = self._turn(sid, tid)
        # Registration can suspend this coroutine. The connection may have
        # closed, or another waiter may already have submitted its request.
        if socket is not None:
            _check(
                self._sockets.get(connection) is socket and socket.pending is None,
                "connection closed or busy",
            )
        if previous is not None:
            _check(
                socket is not None
                and _id(previous) == socket.last_id
                and (not socket.history or sid == socket.thread),
                "unknown previous response",
            )
            # Append the delta to client-side history, never to the augmented prompt.
            items = socket.history + items
        result = dict(body)
        result.pop("previous_response_id", None)
        result["input"] = self._decorate(sid, turn, items)
        if socket is not None:
            socket.thread, socket.pending = sid, deepcopy(items)
        return deepcopy(result)

    def _decorate(self, sid, turn, items):
        users = [
            (i, x.get("id"))
            for i, x in enumerate(items)
            if x.get("type") == "message" and x.get("role") == "user"
        ]
        ids = [_id(uid) for _, uid in users if uid is not None]
        _check(len(ids) == len(set(ids)), "duplicate user IDs")
        memory = self._memory.get(sid, {})
        user_id = turn.user_id
        if not user_id:
            _check(users, "missing current user")
            index, user_id = users[-1]
            _check(_id(user_id) not in memory, "reused user ID")
            context_id = ""
            if turn.source:
                expected = f"<{turn.source}>{turn.retained}</{turn.source}>"
                _check(
                    index > 0 and _wrapper(items[index - 1]) == expected,
                    "context does not match user",
                )
                context_id = _id(items[index - 1].get("id"))
                _check(context_id not in memory and context_id not in ids, "overlapping item IDs")
                _check(
                    all(v.context_id != context_id for v in memory.values()), "reused context ID"
                )
            if turn.retained:
                memory = {**memory, user_id: Binding(user_id, turn.retained, context_id)}
        _check(user_id in ids, "current user missing from continuation")

        # A history trim can separate or drop either half of a pair. Rebuild only
        # from trusted bindings whose user is present, without matching chat text.
        wrappers = {v.context_id for v in memory.values() if v.context_id}
        _check(not wrappers.intersection(ids), "overlapping item IDs")
        output = []
        before_user = True
        for item in items:
            marker = item.get("id")
            if marker is not None:
                _id(marker)
            if marker in wrappers:
                _check(item.get("role") == "developer", "unexpected context owner")
                continue
            _check(not _wrapper(item).startswith("<epctx_"), "missing retained binding")
            if before_user and turn.current_turn_only and item.get("type") == "reasoning":
                continue
            if item.get("type") == "message" and item.get("role") == "user":
                if marker == user_id:
                    before_user = False
                if marker in memory:
                    entry = memory[marker]
                    output.append(_developer(entry.retained, entry.context_id))
            output.append(item)
        if turn.tail:
            output.append(_developer(turn.tail))
        turn.user_id = user_id
        self._memory[sid] = memory
        return output

    def observe(self, event: dict, connection: object):
        """Observe ordered Responses events before delivering them to the client."""
        socket = self._sockets.get(connection)
        _check(socket is not None and isinstance(event, dict), "unknown socket or invalid event")
        kind = event.get("type")
        response = event.get("response")
        if kind in ("response.created", "response.completed"):
            _check(isinstance(response, dict), "missing response object")
        if kind in ("response.failed", "response.incomplete", "error"):
            self.release(connection)
        elif kind == "response.created":
            _check(socket.pending is not None and not socket.created, "unexpected response.created")
            socket.created = _id(response.get("id"))
        elif kind == "response.output_item.done":
            _check(
                socket.created
                and socket.pending is not None
                and isinstance(event.get("item"), dict),
                "unexpected output item",
            )
            socket.pending.append(deepcopy(event["item"]))
        elif kind == "response.completed":
            _check(
                socket.pending is not None
                and socket.created
                and socket.created == response.get("id"),
                "response mismatch",
            )
            socket.last_id, socket.history = socket.created, socket.pending
            socket.created, socket.pending = "", None

    def release(self, connection: object):
        """Call in the WebSocket handler's finally block, including on protocol errors."""
        self._sockets.pop(connection, None)
