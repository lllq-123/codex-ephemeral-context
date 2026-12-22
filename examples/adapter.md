# Stock Codex adapter · 免编译适配器

[中文首页](../README.md) · [English home](../README.en.md) · [HTTP probe](stock_probe.py) · [Tests](../tests/test_adapter.py)

## 先试三轮 / Run the three-turn probe

```bash
python3 examples/stock_probe.py --codex /path/to/codex
python3 -m unittest discover -s tests -v
```

从仓库根目录运行。示例启动原版 app-server，发往本机模拟服务。第一轮带提醒 A，第二轮换成 B，第三轮省略。检查标准是原始请求和存档都不含提醒，在适配器处理后的输入里，每轮只有自己的提醒。前两轮的持久背景仍跟着各自的用户消息。结果见[运行记录](stock-proof.json)。

Run from the repository root. The probe starts the stock app-server and a local mock. It checks A → B → no reminder, comparing raw input, projected input and the saved rollout. It uses synthetic data and a dummy key. The mock is the final destination and never forwards traffic. See the [recorded results](stock-proof.json).

## 最小示例 / Smallest example

Python 3.10+，标准库即可。把以下示例放在仓库根目录运行。真实应用应使用服务器分配的线程、轮次、消息编号。

Use Python 3.10+ with the repository root on your import path. Replace the synthetic IDs with the actual server-assigned IDs in an integration.

```python
import asyncio
from ephemeral_context import Adapter


async def main():
    adapter = Adapter()
    sid, tid = "thread-1", "turn-1"
    user = {"type": "message", "id": "msg-1", "role": "user",
            "content": [{"type": "input_text", "text": "Compare the two plans."}]}
    raw = {"client_metadata": {"thread_id": sid, "turn_id": tid}, "input": [user]}
    adapter.begin(sid, tid, tail="Use a short table.", retained="Budget is fixed.")
    try:
        projected = await adapter.project(raw)
        assert [x["role"] for x in projected["input"]] == ["developer", "user", "developer"]
        assert raw["input"] == [user]
    finally:
        binding = adapter.end(sid, tid)
    assert binding.user_id == "msg-1"


asyncio.run(main())
```

## 接入应用 / Integrate with a host

```text
trusted host   ── prepare / begin / end ────────────┐
                                                     ▼
app-server     ── Responses request ──► Adapter.project ──► your provider
               ◄── response events ─── Adapter.observe ◄──┘  (WebSocket)
```

1. **控制通道。** 每个可信客户端各建一个 `Adapter`，所有操作都在同一 asyncio 事件循环里执行。发 `turn/start` 前先 `prepare(sid)`。拿到返回的 turn ID 后立即 `begin(sid, tid, tail=...)`。抢先到达的模型请求最多等 5 秒。启动失败调用 `cancel(sid)`。不要把 tail 写进 app-server 参数、历史或日志。
2. **请求通道。** 在应用自己控制的 Responses 请求发送点调用 `await adapter.project(body)`，发送返回的新副本。每次重试从原始输入开始。只接受已登记的真实轮次，校验失败应停止发送。不要把投影结果再次交给适配器。
3. **结束和恢复。** 同一轮的工具调用和追加共用一个 tid。收到相应的 `turn/completed` 后调用 `end(sid, tid)`，失败或打断也要清理。上一轮结束以后再开下一轮。保留返回的 `Binding` 时要按线程隔离。恢复、撤回或整理后，从权威历史按仍有效的消息 ID 重建，调用 `restore(sid, bindings)`。退役时调用 `forget(sid)`。
4. **长连接。** 每个 WebSocket 用独立的 `connection = object()`。出站用 `await adapter.project(body, connection)`，入站先按原顺序执行 `adapter.observe(event, connection)` 再交给客户端。在连接关闭或出错时执行 `adapter.release(connection)`。只能串行生成。恢复或换窗应关闭旧连接，用完整输入重新起步。

The host must own both the app-server lifecycle and the outgoing Responses transport. Use one adapter per trusted client on a single asyncio loop. The module opens no ports and does not implement authentication. It cannot change a request by observing app-server notifications alone.

- **Control.** Call `prepare(sid)` before `turn/start`, then `begin(sid, tid, tail=...)` once its result gives you the turn ID. Early model requests wait up to five seconds. Use `cancel(sid)` on admission failure. Supply the tail out of band.
- **Requests.** Send the result of `await adapter.project(body)` on the HTTP path. Project each retry from raw input. On validation failure, stop the request. Never fall back to forwarding an unvalidated body.
- **Lifetime.** Allow one active turn per thread. Tool calls and steering stay in that turn. End it on the matching `turn/completed`, including failed or interrupted turns. Keep any returned `Binding` in a trusted per-thread store. Use `restore(sid, bindings)` on an idle thread after a cold start or history edit. Supply only bindings belonging to surviving users. Use `forget(sid)` when retiring the thread.
- **WebSocket.** Pass a unique `connection = object()` to `await adapter.project(body, connection)`. Call `adapter.observe(event, connection)` for each server event in order before delivering it to the client. Always call `adapter.release(connection)` on disconnect or protocol error. Serialize generations per socket. On a history reset, reconnect with full input.

## 持久背景 / Retained input

`retained` 单独使用时，配对只存在适配器内存。需要官方存档保留背景时，为每句话生成独立键，通过下列两个通道分别提交。真实的应用必须从可信索引恢复绑定。不要把网页或用户可控内容直接提升为 developer 指令。

With `retained` alone, the adapter owns an in-memory pair. To also persist the background in stock history, submit it on both channels as shown below. Use a new `epctx_` key for each message. Never turn untrusted input into developer instructions.

```python
# Integration fragment. Supply params to turn/start, then use its returned tid.
source, background = "epctx_example_001", "The project runs on Linux."
params["additionalContext"] = {source: {"kind": "application", "value": background}}
adapter.begin(sid, tid, source=source, retained=background, tail="Mention the test command.")
```

## 边界 / Limits

- `tail` 和 `retained` 各限 40,000 UTF-8 字节，空值表示不用。请求需有 `client_metadata.thread_id` 和 `turn_id`。首次采样中，最后一条 user 必须是本轮主消息，且有唯一 ID。之后按 ID 绑定。历史换了编号，需要应用重新建立来源关系。
- WebSocket 需要完整的 `response.created`、`response.output_item.done` 和 `response.completed` 事件流。适配器根据原始输入和已观察到的输出还原增量，去掉 `previous_response_id`，重新发送完整请求。长窗可能增加内存和传输量。它不会改写原生压缩摘要或提供安全擦除。
- Each context string is limited to 40,000 UTF-8 bytes. Empty strings disable injection. Require `client_metadata.thread_id` and `turn_id`. On the first sample, the final user item must be the current primary message with a unique ID. If history changes IDs, the host must rebuild the mapping.
- WebSocket reconstruction needs ordered `response.created`, `response.output_item.done` and `response.completed` events. It reconstructs the raw baseline, drops `previous_response_id` and sends full input. Budget for memory and bandwidth. Unsupported event shapes or missing history require a fresh baseline.
- Optional `current_turn_only=True` removes reasoning items before the bound user in the outgoing copy. It does not change stored data. The adapter does not implement native compaction, rollback or secure deletion. A provider, assistant reply, tool call or application log can still contain the reminder.
