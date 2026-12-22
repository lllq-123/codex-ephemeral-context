# Codex Ephemeral Context · 阅后即焚上下文

让 Codex 在当前轮读取一份临时提醒，下一轮自然不再携带。提醒只加入发给模型的请求副本，不写进 Codex 的对话历史，也不需要事后剪 JSONL、撤回或重开会话。

[English](README.en.md) · [验证说明](VERIFICATION.md) · [离线探针](examples/README.md)

面向 **Codex app-server 集成开发者**的社区项目。现在有两种用法。

| 使用场景 | 选哪条路 | 实测范围 |
|---|---|---|
| 应用能控制发给模型的请求，希望直接使用官方程序 | [免编译 Python 适配器](#stock)，实验性 | 原版 0.177.3、0.179.0 |
| 需要原生历史配对、本地压缩和旧版撤回 | [原有 Rust 补丁](#patched) | 仅限 `rust-v0.159.2` |

<a id="stock"></a>
## 免编译快速体验

在仓库根目录运行，需要 Python 3.10+ 和一个本地 Codex 可执行文件。示例使用回环模拟模型、合成数据和独立临时目录，无需登录或模型额度。

```bash
python3 examples/stock_probe.py --codex /path/to/codex
python3 -m unittest discover -s tests -v
```

[适配器](ephemeral_context.py) 只依赖 Python 标准库。它在应用掌握的模型请求通道里工作，仅读写内存中的请求副本。应用通过独立控制通道提供本轮提醒。不要把提醒交给 `turn/start.additionalContext`，否则它会进入官方历史。仅靠终端插件或普通 hook 无法接入这个示例。

看[接线示例](examples/adapter.md)了解如何处理工具续轮、WebSocket 增量、撤回与冷恢复。公开版不包含登录、转发服务、私人配置或预编译文件。只使用你有权控制的请求通道。

## 解决什么

假设你的应用每轮都会提供当前工作模式、简短行为提醒或界面状态。若每次都把它们写入真实历史，旧提醒会不断累积；事后删除历史又会改变已存在的前缀。

这里给上下文两种明确的生命周期：

| 内容 | 当前请求 | 后续历史 |
|---|---|---|
| **request-only tail**：临时提醒 | 以 developer 消息追加到请求副本末尾 | 不保留；下一轮由调用方提供新值或省略 |
| **retained context**：与这一条用户消息绑定的背景 | 以 developer 消息放在当前 user 前 | 适配器按用户消息 ID 重建，持久化由应用管理。Rust 补丁在原生历史中配对 |

最简调用只需 tail；retained 是可选的。第一次采样的结构是：

```text
固定指令 → 已有历史 → [可选 retained] → 当前 user → 临时 tail
```

同一轮里，工具调用及结果会继续追加到真实历史。每次后续采样或请求重试，仍将同一份 tail 放到**整个请求副本的末尾**。下一真实 turn 从没有旧 tail 的历史出发。尾部变化不改写先前的历史前缀；实际缓存命中仍取决于服务端和其他请求内容，不保证固定节省比例。

**“阅后即焚”描述的是模型上下文的生命周期，不是安全擦除。** tail 会发给模型提供商；调用方日志、模型回复或工具参数仍可能记录或复述它。它不是秘密传输功能。

<a id="patched"></a>
## Rust 补丁版调用方法

先按[官方 app-server 生命周期](https://learn.chatgpt.com/docs/app-server#lifecycle-overview)完成 `initialize` → `initialized` → `thread/start`（或 `thread/resume`），然后向**打过本仓库补丁的程序**发送：

```json
{
  "id": 3,
  "method": "turn/start",
  "params": {
    "threadId": "YOUR_THREAD_ID",
    "input": [{"type": "text", "text": "请检查这次修改。", "text_elements": []}],
    "additionalContext": {
      "chatty.private.request_only_developer_tail.v1": {
        "kind": "application",
        "value": "这一轮重点检查边界条件；结论保持简短。"
      }
    }
  }
}
```

如需保存与当前 user 绑定的背景，在同一个 `additionalContext` 对象内增加：

```json
"chatty.private.retained_developer_context.v1": {
  "kind": "application",
  "value": "这条用户消息对应的构建目标是 Linux x86_64。"
}
```

- 两个 key 均为本项目自定义 ABI；保留原名是为了让公开补丁与已运行版本保持一致。
- 每项必须为非空字符串，最多 **40,000 UTF-8 字节**；`kind` 必须为 `application`，`input` 必须非空。无需 XML 包装。
- 这些内容具有 **developer 指令权限**，应由可信应用构造。不要直接把不可信网页、评论或其他用户输入提升到这里。
- 只支持 `turn/start`，`turn/steer` 会拒绝这两个 key。
- 示例采用串行调用：等 `turn/completed` 后再发下一轮。活跃轮次中的 `turn/start` 可能被当作 steering，不能据此假定已开始独立的新生命周期。
- 下一轮需要提醒就再次显式提交；不需要就省略 key。无需追加空字符串或发送清理消息。

## 为什么是四枚补丁

这里发布完整、已配套使用的补丁集，而非从中抽出尚未验证的单字段版本。它还有以下全局行为，采用前应了解：

| 顺序 | 修改 |
|---|---|
| `0001` | 两种 context 生命周期、长度/类型校验、配对压缩与历史处理；新线程省略 `historyMode` 时默认使用 `legacy` |
| `0002` | 本地压缩保留第一份指定格式的稳定 developer 前缀 |
| `0003` | **所有 provider、手动和自动压缩都走本地压缩**，以执行配对与前缀规则 |
| `0004` | 恢复 `thread/rollback` 的 legacy 运行链；拒绝 paginated history 和活跃轮次 |

稳定前缀使用 `<CHATTY_STABLE_CONTEXT abi="1">` 标记；创建和保证其唯一性由调用方负责，补丁不会自动注入它。仅使用临时 tail 不需要创建这个前缀。

retained 配对依赖私有 item-id、紧邻 user 和相同的非空 `turn_id`，不会把任意 developer 消息认成一组。旧格式的长 item-id 只在请求副本中缩短，真实历史不改写。媒体 user 经原生本地压缩后使用文本回退；压缩摘要仍可能保留此前背景的语义。`rollback` 改变可见历史，但不擦除原始日志，也不撤销文件或外部工具副作用。

## 从源码复现

当前脚本面向 **Linux x86_64**。需要 Git、Bash、Python 3、Rust/rustup，以及上游 Codex 所需的 C/C++、OpenSSL、pkg-config 等系统构建依赖。Rust 工具链固定为 `1.95.0`。完整 Rust 构建较大，请预留足够磁盘和内存；脚本限制为两个 Cargo job，测试串行执行。

```bash
git clone https://github.com/lllq-123/codex-ephemeral-context.git
cd codex-ephemeral-context
bash scripts/prepare.sh ../codex-context-source
rustup toolchain install 1.95.0 --profile minimal
bash scripts/test.sh ../codex-context-source
```

`prepare.sh` 校验补丁 SHA256、克隆固定 tag、核对它解析为 commit `ff6aec96948b70d94983af2641a6b67c94faeff5`，再依次检查并应用补丁。目标目录必须不存在；脚本保留源码与日志供检查。`test.sh` 运行相关 Rust 测试，并拒绝“过滤器没有匹配任何测试”的假通过。

构建时还需要**同版本的官方 `codex-code-mode-host`**。从[官方 0.159.2 release](https://github.com/openai/codex/releases/tag/rust-v0.159.2)下载 `codex-code-mode-host-x86_64-unknown-linux-musl.tar.gz` 并解包，或取同版本官方安装中的文件。解包后的可执行文件 SHA256 必须为：

```text
5b2c075ac2380fa04d76d7313fbc044d29c8d0a0d0b9138415acd4610211ca03
```

```bash
bash scripts/build.sh ../codex-context-source \
  /path/to/official/codex-code-mode-host ../codex-context-bundle
```

输出目录必须不存在。它包含 `codex` 和 `codex-code-mode-host`；两者需要一直放在同一目录。构建脚本不覆盖已有安装，不改配置，也不启动后台服务。没有匹配 host 时会报错退出。

然后用[离线探针](examples/README.md)验证请求和 rollout。它只连接本机模拟模型服务，使用独立工作目录与 `CODEX_HOME`，不需要真实账号或模型额度。正式集成时，身份验证、应用级日志以及 endpoint 选择仍由你的应用管理。

## 版本与维护

- 上游：[OpenAI Codex](https://github.com/openai/codex/tree/ff6aec96948b70d94983af2641a6b67c94faeff5)，固定 `rust-v0.159.2`。
- 精确补丁字节：[SHA256SUMS](patches/SHA256SUMS)。公开补丁与发布时运行版本一致。
- 验证范围、已有证据与未覆盖项：[VERIFICATION.md](VERIFICATION.md)。不宣称零 bug 或跨版本兼容。
- 升级时先移植源码，重新检查四项全局行为及 mock 请求；不要用旧偏移、静默回退原版或直接套用到最新版本。

如果使用的是 Claude Code，请看独立项目 [claude-code-ephemeral-reminders](https://github.com/lllq-123/claude-code-ephemeral-reminders)。两者目的相近，运行时与实现完全不同。

## 许可与署名

本仓库适配器、教程、脚本与补丁以 [Apache-2.0](LICENSE) 发布。补丁包含上游 Codex 的代码上下文，保留 [NOTICE](NOTICE) 与 [UPSTREAM-NOTICE](UPSTREAM-NOTICE)。官方 host 由使用者从上游取得，本仓库不分发二进制。

由 [lllq-123](https://github.com/lllq-123) 与 Chatty / Codex 整理发布。社区项目，与 OpenAI 无官方隶属关系。
