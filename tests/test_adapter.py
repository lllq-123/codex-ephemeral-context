"""Offline contract tests using only synthetic request bodies and events."""

import asyncio
from copy import deepcopy
import unittest

from ephemeral_context import Adapter, Binding, ContextError


def message(item_id, text, role="user"):
    return {
        "type": "message",
        "id": item_id,
        "role": role,
        "content": [{"type": "output_text" if role == "assistant" else "input_text", "text": text}],
    }


def request(*items, thread_id="thread", turn_id="turn", **extra):
    return {
        "client_metadata": {"thread_id": thread_id, "turn_id": turn_id},
        "input": list(items),
        **extra,
    }


def tool_pair(call_id):
    return (
        {"type": "function_call", "id": "fc_" + call_id, "call_id": call_id,
         "name": "lookup", "arguments": "{}"},
        {"type": "function_call_output", "call_id": call_id, "output": "found"},
    )


def developer(text):
    return ("developer", text)


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_waiters_cannot_overwrite_one_websocket(self):
        adapter, connection = Adapter(), object()
        adapter.prepare("thread")
        body = request(message("u", "hello"), type="response.create")
        tasks = [asyncio.create_task(adapter.project(body, connection)) for _ in range(2)]
        await asyncio.sleep(0)
        adapter.begin("thread", "turn", tail="one")
        results = await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(sum(isinstance(x, ContextError) for x in results), 1)
        self.assertEqual(sum(isinstance(x, dict) for x in results), 1)

    async def test_cancel_wakes_early_request(self):
        adapter = Adapter()
        adapter.prepare("thread")
        task = asyncio.create_task(adapter.project(request(message("u", "hello"))))
        await asyncio.sleep(0)
        adapter.cancel("thread")
        with self.assertRaises(ContextError):
            await task

    async def test_binding_cannot_shadow_a_trimmed_user(self):
        adapter = Adapter()
        adapter.restore("thread", [Binding("old", "history")])
        adapter.begin("thread", "turn", retained="note", source="epctx_x")
        for duplicate in ("old", "u"):
            wrapper = message(duplicate, "<epctx_x>note</epctx_x>", "developer")
            with self.assertRaises(ContextError):
                await adapter.project(request(wrapper, message("u", "hello")))

    async def test_resume_uses_only_the_bound_user(self):
        adapter = Adapter()
        adapter.begin("thread", "turn", retained="note", tail="temporary")
        first = message("u", "repeat")
        await adapter.project(request(first))
        binding = adapter.end("thread", "turn")
        self.assertEqual(binding, Binding("u", "note"))
        restored = Adapter()
        restored.restore("thread", [binding])
        restored.begin("thread", "next")
        after = await restored.project(request(first, message("v", "repeat"), turn_id="next"))
        self.assertEqual(len(after["input"]), 3)
        self.assertEqual(after["input"][0]["content"][0]["text"], "note")
        self.assertNotIn("temporary", str(after))


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.adapter = Adapter()

    def begin(self, *, thread_id="thread", turn_id="turn", tail="TAIL",
              retained="BACKGROUND", **options):
        self.adapter.begin(thread_id, turn_id, tail=tail, retained=retained, **options)

    def assertInput(self, projected, *expected):
        actual = []
        for item in projected["input"]:
            if item.get("role") == "developer":
                content = item["content"]
                text = content if isinstance(content, str) else "".join(p["text"] for p in content)
                actual.append(developer(text))
            else:
                actual.append(item)
        self.assertEqual(actual, list(expected))

    def finish_response(self, connection, response_id, *items):
        self.adapter.observe(
            {"type": "response.created", "response": {"id": response_id, "output": []}},
            connection,
        )
        for index, item in enumerate(items):
            self.adapter.observe(
                {"type": "response.output_item.done", "response_id": response_id,
                 "output_index": index, "item": item},
                connection,
            )
        self.adapter.observe(
            {"type": "response.completed", "response": {"id": response_id, "output": list(items)}},
            connection,
        )

    async def test_default_begin_needs_no_prepare_and_returns_deep_copy(self):
        original = request(message("msg_main", "hello"), metadata={"nested": [1]})
        before = deepcopy(original)
        self.adapter.begin("thread", "turn")
        projected = await self.adapter.project(original)
        self.assertEqual(projected, original)
        self.assertIsNot(projected, original)
        projected["input"][0]["content"][0]["text"] = "changed"
        projected["client_metadata"]["thread_id"] = "changed"
        projected["metadata"]["nested"].append(2)
        self.assertEqual(original, before)

    async def test_retries_bind_latest_user_by_id_and_return_independent_copies(self):
        old = message("msg_old", "same words")
        reply = message("msg_reply", "answer", "assistant")
        main = message("msg_main", "same words")
        original = request(old, reply, main, metadata={"nested": [1]})
        before = deepcopy(original)
        self.begin()
        first = await self.adapter.project(original)
        second = await self.adapter.project(original)
        self.assertEqual(first, second)
        self.assertInput(second, old, reply, developer("BACKGROUND"), main, developer("TAIL"))
        first["input"].clear()
        first["metadata"]["nested"].append(2)
        self.assertInput(second, old, reply, developer("BACKGROUND"), main, developer("TAIL"))
        self.assertEqual(second["metadata"], {"nested": [1]})
        self.assertEqual(original, before)

    async def test_tool_continuation_keeps_binding_and_only_filters_old_reasoning(self):
        old_user = message("msg_old", "previous question")
        old_reasoning = {"type": "reasoning", "id": "rs_old", "summary": []}
        old_call, old_output = tool_pair("old")
        main = message("msg_main", "question")
        current_reasoning = {"type": "reasoning", "id": "rs_current", "summary": []}
        call, output = tool_pair("current")
        steer = message("msg_steer", "question")
        self.begin(current_turn_only=True)
        await self.adapter.project(request(old_user, old_reasoning, old_call, old_output, main))
        original = request(old_user, old_reasoning, old_call, old_output, main,
                           current_reasoning, call, output, steer)
        before = deepcopy(original)
        projected = await self.adapter.project(original)
        self.assertInput(projected, old_user, old_call, old_output, developer("BACKGROUND"), main,
                         current_reasoning, call, output, steer, developer("TAIL"))
        self.assertEqual(original, before)

    async def test_reasoning_is_preserved_by_default(self):
        old = {"type": "reasoning", "id": "rs_old", "summary": []}
        main = message("msg_main", "hello")
        current = {"type": "reasoning", "id": "rs_current", "summary": []}
        self.begin()
        projected = await self.adapter.project(request(old, main, current))
        self.assertInput(projected, old, developer("BACKGROUND"), main, current, developer("TAIL"))

    async def test_next_turn_retains_background_by_id_and_drops_old_tail(self):
        old = message("msg_first", "same words")
        self.begin(turn_id="first", retained="BACKGROUND_1", tail="TAIL_1")
        await self.adapter.project(request(old, turn_id="first"))
        self.adapter.end("thread", "first")
        self.begin(turn_id="second", retained="BACKGROUND_2", tail="TAIL_2")
        reply = message("msg_reply", "answer", "assistant")
        main = message("msg_second", "same words")
        projected = await self.adapter.project(request(old, reply, main, turn_id="second"))
        self.assertInput(projected, developer("BACKGROUND_1"), old, reply,
                         developer("BACKGROUND_2"), main, developer("TAIL_2"))
        trimmed = await self.adapter.project(request(main, turn_id="second"))
        self.assertInput(trimmed, developer("BACKGROUND_2"), main, developer("TAIL_2"))

    async def test_known_source_wrappers_are_unwrapped_without_duplicate_background(self):
        old = message("msg_first", "first question")
        marker = message("msg_context_1", "<epctx_first>BACKGROUND_1</epctx_first>", "developer")
        self.begin(turn_id="first", retained="BACKGROUND_1", source="epctx_first", tail="TAIL_1")
        projected = await self.adapter.project(request(marker, old, turn_id="first"))
        self.assertInput(projected, developer("BACKGROUND_1"), old, developer("TAIL_1"))
        self.adapter.end("thread", "first")
        self.begin(turn_id="second", retained="BACKGROUND_2", source="epctx_second", tail="TAIL_2")
        current = message("msg_second", "next question")
        current_marker = message("msg_context_2", "<epctx_second>BACKGROUND_2</epctx_second>", "developer")
        projected = await self.adapter.project(request(marker, old, current_marker, current, turn_id="second"))
        self.assertInput(projected, developer("BACKGROUND_1"), old,
                         developer("BACKGROUND_2"), current, developer("TAIL_2"))

    async def test_either_injection_can_be_disabled(self):
        main = message("msg_main", "hello")
        for retained, tail in (("BACKGROUND", ""), ("", "TAIL")):
            with self.subTest(retained=retained, tail=tail):
                adapter = Adapter()
                adapter.begin("thread", "turn", retained=retained, tail=tail)
                projected = await adapter.project(request(main))
                expected = ([developer(retained)] if retained else []) + [main]
                if tail:
                    expected.append(developer(tail))
                self.assertInput(projected, *expected)

    async def test_duplicate_begin_and_wrong_end_preserve_the_active_turn(self):
        self.assertTrue(issubclass(ContextError, ValueError))
        self.begin()
        for turn_id in ("turn", "other"):
            with self.subTest(turn_id=turn_id), self.assertRaises(ContextError):
                self.begin(turn_id=turn_id, retained="WRONG", tail="WRONG")
        with self.assertRaises(ContextError):
            self.adapter.end("thread", "other")
        main = message("msg_main", "hello")
        self.assertInput(await self.adapter.project(request(main)),
                         developer("BACKGROUND"), main, developer("TAIL"))
        self.adapter.end("thread", "turn")

    async def test_closed_and_late_requests_are_rejected_without_poisoning_new_turn(self):
        old = message("msg_first", "first")
        self.begin(turn_id="first")
        await self.adapter.project(request(old, turn_id="first"))
        self.adapter.end("thread", "first")
        with self.assertRaises(ContextError):
            await self.adapter.project(request(old, turn_id="first"))
        self.begin(turn_id="second")
        with self.assertRaises(ContextError):
            await self.adapter.project(request(old, turn_id="first"))
        main = message("msg_second", "second")
        self.assertInput(await self.adapter.project(request(main, turn_id="second")),
                         developer("BACKGROUND"), main, developer("TAIL"))

    async def test_metadata_must_identify_the_active_thread_and_turn(self):
        self.begin()
        main = message("msg_main", "hello")
        for body in ({"input": [main]}, request(main, thread_id="unknown"),
                     request(main, turn_id="other")):
            with self.subTest(body=body), self.assertRaises(ContextError):
                await self.adapter.project(body)
        self.assertInput(await self.adapter.project(request(main)),
                         developer("BACKGROUND"), main, developer("TAIL"))

    async def test_missing_bound_user_cannot_rebind_background_to_a_steer(self):
        main = message("msg_main", "question")
        self.begin()
        await self.adapter.project(request(main))
        with self.assertRaises(ContextError):
            await self.adapter.project(request(message("msg_steer", "question")))
        self.assertInput(await self.adapter.project(request(main)),
                         developer("BACKGROUND"), main, developer("TAIL"))

    async def test_invalid_source_and_unknown_wrappers_are_rejected(self):
        with self.assertRaises(ContextError):
            self.begin(source="unowned_context")
        self.begin()
        foreign = message("msg_context", "<epctx_unknown>foreign</epctx_unknown>", "developer")
        main = message("msg_main", "hello")
        with self.assertRaises(ContextError):
            await self.adapter.project(request(foreign, main))
        self.assertInput(await self.adapter.project(request(main)),
                         developer("BACKGROUND"), main, developer("TAIL"))

    async def test_threads_with_identical_turn_and_message_ids_stay_isolated(self):
        for thread_id in ("a", "b"):
            self.begin(thread_id=thread_id, retained="BACKGROUND_" + thread_id, tail="TAIL_" + thread_id)
        main = message("msg_main", "same words")
        for thread_id in ("a", "b", "a"):
            with self.subTest(thread_id=thread_id):
                projected = await self.adapter.project(request(main, thread_id=thread_id))
                self.assertInput(projected, developer("BACKGROUND_" + thread_id), main,
                                 developer("TAIL_" + thread_id))

    async def test_ws_rebuilds_tool_continuation_and_cross_turn_history(self):
        connection = object()
        main = message("msg_first", "same words")
        self.begin(turn_id="first", retained="BACKGROUND_1", tail="TAIL_1")
        initial = request(main, turn_id="first", type="response.create")
        before = deepcopy(initial)
        self.assertInput(await self.adapter.project(initial, connection),
                         developer("BACKGROUND_1"), main, developer("TAIL_1"))
        call, output = tool_pair("lookup")
        self.finish_response(connection, "resp_first", call)
        steer = message("msg_steer", "continue")
        delta = request(output, steer, turn_id="first", type="response.create",
                        previous_response_id="resp_first")
        delta_before = deepcopy(delta)
        continued = await self.adapter.project(delta, connection)
        self.assertNotIn("previous_response_id", continued)
        self.assertEqual(continued["type"], "response.create")
        self.assertInput(continued, developer("BACKGROUND_1"), main, call,
                         output, steer, developer("TAIL_1"))
        reply = message("msg_reply", "answer", "assistant")
        self.finish_response(connection, "resp_second", reply)
        self.adapter.end("thread", "first")
        self.begin(turn_id="second", retained="BACKGROUND_2", tail="TAIL_2")
        current = message("msg_second", "same words")
        next_delta = request(current, turn_id="second", type="response.create",
                             previous_response_id="resp_second")
        next_before = deepcopy(next_delta)
        projected = await self.adapter.project(next_delta, connection)
        self.assertNotIn("previous_response_id", projected)
        self.assertInput(projected, developer("BACKGROUND_1"), main, call, output, steer,
                         reply, developer("BACKGROUND_2"), current, developer("TAIL_2"))
        self.assertEqual(initial, before)
        self.assertEqual(delta, delta_before)
        self.assertEqual(next_delta, next_before)

    async def test_ws_previous_response_must_belong_to_the_connection_and_thread(self):
        connection = object()
        self.begin()
        self.begin(thread_id="other")
        main = message("msg_main", "hello")
        await self.adapter.project(request(main, type="response.create"), connection)
        self.finish_response(connection, "resp_known")
        steer = message("msg_steer", "continue")
        for previous, channel, thread_id in (("resp_unknown", connection, "thread"),
                                              ("resp_known", object(), "thread"),
                                              ("resp_known", connection, "other")):
            with self.subTest(previous=previous, thread_id=thread_id), self.assertRaises(ContextError):
                await self.adapter.project(request(steer, thread_id=thread_id, type="response.create",
                                                   previous_response_id=previous), channel)
        projected = await self.adapter.project(request(steer, type="response.create",
                                                       previous_response_id="resp_known"), connection)
        self.assertInput(projected, developer("BACKGROUND"), main, steer, developer("TAIL"))

    async def test_ws_release_discards_the_previous_response_chain(self):
        connection = object()
        self.begin()
        main = message("msg_main", "hello")
        original = request(main, type="response.create")
        await self.adapter.project(original, connection)
        self.finish_response(connection, "resp_released", message("msg_reply", "answer", "assistant"))
        self.adapter.release(connection)
        with self.assertRaises(ContextError):
            await self.adapter.project(request(message("msg_steer", "continue"), type="response.create",
                                               previous_response_id="resp_released"), connection)
        self.assertInput(await self.adapter.project(original, connection),
                         developer("BACKGROUND"), main, developer("TAIL"))


if __name__ == "__main__":
    unittest.main()
