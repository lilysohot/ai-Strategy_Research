# Pi 固定版本与 Python 宿主接入核查

读取日期：2026-12-07（Asia/Shanghai）。性质：有界、只读的官方资料核查与规格输入；**候选版本及接入方案未批准，未通过适配实测，不授权实施**。

先读取了根目录 `AGENTS.md` 和[既有底座替换核查](2026-12-07-pi-runtime-replacement-findings.md)。本记录仅补充其“固定发行版本、Python 接口、工具桥接及隔离”缺口，不重做业务研究，不覆盖既有文档。本轮仅创建本文件；未安装依赖、编写适配代码、启动服务、调用模型或运行集成测试。

## 1. 可核验的发行基线

| 项目 | 本轮核实结果 | 原始依据 |
| --- | --- | --- |
| 官方身份 | `pi.dev` 指向 `earendil-works/pi`，提供 RPC 与 SDK 接入说明 | [官网][S1]、[官方仓库][S2] |
| 当前可固定发行 | 本轮访问 `/releases/latest` 重定向至 **`v1.8.0`**；页面标为 Latest | [发行页][S3] |
| 发布时间 | `2026-12-03T12:41:14Z`，取自发行页 `relative-time` 元素 | [发行页][S3] |
| 源码固定 ref | `refs/tags/v1.8.0` → **`867444aa64f64a5dd69efe74a620530fa5fd37ea`**；发行页提交链接与只读 `git ls-remote` 结果一致 | [固定提交][S4]、[官方 Git 远端][S2] |
| 宿主包 | `@earendil-works/pi-coding-agent`，源码 manifest 版本 `1.8.0`，Node 要求 `>=22.19.0`；同仓 `pi-agent-core`、`pi-ai` 等直接依赖固定为 `1.8.0` | [固定 manifest][S5] |

**候选建议：** 后续适配验证以 `v1.8.0` 加上述完整 SHA 为基线，包版本候选为 `@earendil-works/pi-coding-agent@1.8.0`。理由是当前官方发行可定位，且所需会话协议、扩展与 MCP 文档均存在于该 ref。避免把浮动 `main`、`latest` 或仅官网安装命令作为规格锁定值。该建议不是上线决定，也不表示整个传递依赖树、发行资产或 npm tarball 的完整性已核验。

方法限制：GitHub REST `releases/latest` 请求受未认证限流；发行确认改用官方网页、其 HTML 时间字段、提交页和 Git 远端 ref。未访问第三方分析，未下载或运行发布包。下文来源均固定到上述 SHA；最初浏览 `main` 仅用于找路，不作为版本契约。这里的“当前”仅指读取日，后续发布需重新核对。

## 2. RPC 与 SDK：Python 能接什么

| 接口 | 已核实原理 | 对本项目的候选意义（推论） |
| --- | --- | --- |
| RPC | Pi 为长驻子进程，stdin/stdout 传 JSONL 命令、响应和事件；官方给出 Python `subprocess` 二进制管道示例。`RpcClient` 是另行导出的 TypeScript 子进程客户端。[RPC 文档][S6] | Python 可以直接管理 Pi 子进程并实现协议客户端，不必把原有 Python Agent 循环保留下来。 |
| SDK | `createAgentSession()` 在 Node.js/Bun 进程内创建 `AgentSession`；TypeScript 可直接配置模型、工具、资源与会话。它不是文档所称的 Python 进程内 SDK。[SDK][S7] | 如选择 SDK，Python 仍需通过另一个宿主边界连接 Node/Bun；该边界的协议、取消和鉴权需要另行定义。 |

**候选顺序：** 先验证“Python 业务宿主 → 官方 RPC → Pi”，工具通过明确选定的 MCP 服务或可信扩展接入；若需要完全显式的资源装配、直接 `customTools` 注入等能力，再比较 Node SDK 宿主。此处不预先承诺 RPC 足够，也不把自定义桥接误写为官方现成 Python API。[RPC][S6]、[SDK 配置入口][S7]、[MCP][S12]

协议客户端必须按 LF 分帧，接受 CRLF，不能把 JSON 字符串中的 U+2028/U+2029 当分隔符；持续排空 stdout、处理写入背压，stderr 单独收集。命令响应按唯一 `id` 匹配，不按返回顺序；一般会话事件没有命令 ID。因此，一个会话内的多个 prompt 不能仅靠命令 ID 当成相互独立的业务 Run。[RPC framing/correlation][S6]

## 3. 生命周期：接收、执行收束、错误与退出分别判断

| 信号或动作 | 固定版本事实 | 建议写入适配规格的规则（尚待验收） |
| --- | --- | --- |
| `prompt` ack | `success:true` 表示已接收、排队或被处理；`data.disposition` 为 `started` / `queued` / `handled`。`handled` 表示该输入被扩展命令或 input handler 消费，不能因此等待一个必定出现的 `agent_settled`；扩展自行发起的工作另算。[命令契约][S8] | ack 只转为接收状态；独立研究入口预期 `started`，对另两种结果明确处理，不直接标成功。先订阅事件再发送。 |
| `agent_end` | 仅结束一次底层 Agent run；重试、压缩恢复和队列工作可能继续。[事件契约][S9] | 不能据此发布结果或释放业务 Run。 |
| `agent_settled` | 会话级运行没有剩余自动后续工作，字段 `aborted` 表示是否因中止结束；不是业务结果质量判断。[事件契约][S9]、[实现][S10] | 仅作执行收束信号；继续检查最终消息、工具失败、业务结果完整性、取消标记和发布资格。`aborted:false` 不等于研究成功。 |
| 接收前错误 | 命令 `success:false`；JSON 解析失败是无请求 ID 的 `command:"parse"` 响应。[RPC][S6] | 区分输入拒绝、协议故障与模型执行失败。 |
| 接收后错误 | 不会再为同一请求 ID 发第二个失败 ack；模型失败或中止进入消息/事件流。最终 assistant message 有 `stopReason`，包括 `error`、`aborted`，可有 `errorMessage`；工具结果有 `isError`。[命令][S8]、[消息][S11]、[RPC 实现][S16] | 以最终消息和重试结束情况判断，不依赖所有错误都有顶层 `error` 记录；一次工具失败是否降级由业务规则决定。 |
| `abort` | RPC 等待 `session.abort()` 后才响应；会话中止当前操作并等到 idle。**剩余排队输入可能继续**；文档要求交互式清队列取消先 `clear_queue` 再 `abort`。[命令][S8]、[实现][S10]、[RPC 实现][S16] | “停止 Run”需先封闭新输入、按顺序清队列再中止，并设置宿主期限；禁止把两条异步命令无等待并发发送当作原子取消。工具侧取消传播及晚到结果丢弃另行验收。 |
| EOF / signal / exit | 关闭 stdin 请求有序 shutdown；SIGTERM/SIGHUP 也触发清理，第二个信号立即退出。实现先取消事件订阅、等待 runtime dispose，再退出；EOF 默认退出码 0，信号路径使用 143/129，SIGTERM 路径跳过 stdout flush。[RPC shutdown][S6]、[源码][S16] | 退出码 0 不能证明某个 Run 成功；shutdown 也不能保证最后一个收束事件可收到。启动失败、异常退出、管道关闭与超时均须独立兜底。 |

SDK 的 `prompt()` 对已开始的 Agent 运行会等待执行结束及自动重试；`abort()` 等待 idle。运行中输入必须选择 steer/follow-up，否则拒绝，这些是同一会话的引导或跟进语义；不能用来代表不同员工或独立研究并行。[SDK][S7]

## 4. 工具桥接与安全边界

### 已证实的接入能力

- **RPC 本身不是 Python 工具回调总线。** 固定版本 `RpcCommand` 联合类型包含 prompt、会话、模型、bash 等命令，没有通用 `register_tool` 或由宿主回送任意 `tool_result` 的命令。看到 `tool_execution_*` 是观测事件，不等于工具执行自动转交 Python。[完整命令类型][S17]、[事件][S9]
- **可信 TypeScript 扩展/SDK 工具。** 扩展用 `pi.registerTool()` 注册 schema 和 `execute(toolCallId, params, signal, onUpdate, ctx)`；SDK 有 `customTools` 配置。可据此实现调用 Python 服务的适配层，但服务传输、身份绑定和取消协议不是 Pi 替本项目提供好的部分。[扩展][S13]、[SDK][S7]
- **内置 MCP 是实际候选。** 此版本通过 stdio 或 streamable HTTP 连接 MCP 服务并暴露工具/资源，旧 SSE 不支持。CLI 加载 MCP 内置扩展；SDK 默认不加载，需显式加入 `createMcpExtension()` 等相应工厂并绑定扩展。Python 服务若满足所选 MCP 契约可成为桥接候选，但现有 Python 工具能否原样接入尚未验证。[MCP][S12]、[SDK][S7]
- **UI 子协议与执行桥区分。** RPC 支持 select/confirm/input/editor 的请求响应；`custom()` 等终端 UI 能力退化。确认取消返回 false 或 undefined。这可承载审批交互，却不是通用工具 RPC。[RPC Extension UI][S14]

### 必须保留的限制

1. Pi 与扩展默认使用启动账号的系统权限，不逐次弹出工具许可；`cwd` 和项目 trust 都不是 OS 沙箱。官方区分“整个 Pi 隔离”与“仅内置工具隔离”，后者不约束 Pi/扩展自身。生产隔离、凭证和网络权限不能由接入 RPC 自动获得。[安全文档][S15]
2. `tool_call` handler 可阻断工具；文档声明该 handler 抛错会阻断调用，普通扩展错误则可记录后继续；`execute` 抛错或返回 `isError:true` 是工具失败，不必然终止整次研究。应由桥接服务在执行前鉴权并拒绝无法判定的请求，不能只靠 UI 或提示词。[扩展错误处理][S13]
3. `--tools` 普通白名单默认保留 MCP 工具，除非指定 MCP 选择条件；`--exclude-tools` 在其后排除，`--no-tools` 初始禁用所有工具，`--no-mcp` 禁用内置 MCP，但不影响替换它的扩展。`--no-extensions` 也仍允许显式 `-e`。配置中的“只允许研究工具”必须核对最终工具集及资源来源。[CLI][S18]
4. RPC 还有独立 `bash` 命令，不能从“模型没有 bash 工具”推导“控制协议无 shell 能力”。该命令形成 `BashExecutionMessage`，不是模型工具结果；宿主暴露给业务层的命令集需要另设白名单。[命令类型][S17]、[消息类型][S11]
5. 员工身份、Run ID、输入版本和工具权限应由宿主可信上下文绑定，并在 Python 服务端复核；模型参数不能自行指定越权身份。这是本项目候选安全要求，不是已证实的 Pi 多租户功能。扩展获得的取消 signal 是否能终止实际数据库/HTTP 工作、是否阻止已经发生的副作用，仍需适配验证。[扩展 signal 接口依据][S13]

## 5. 资源与 session 隔离

**已核实：** session 默认持久化；`SessionManager.inMemory()` 或 CLI `--no-session` 仅令会话不落盘。默认 agent directory 包含 auth、models、settings、MCP、扩展和资源；`--agent-dir` 可独立指定，`--session-dir` 则单独覆盖 session 存储/查找。`cwd` 影响工具路径、资源发现和会话归组。[SDK][S7]、[配置][S19]、[CLI][S18]

**不能遗漏的发现路径：** context files 会从 agent directory、cwd 及其父目录读取，且不受项目 trust 阻止；项目 `sessionDir` 在 trust 决定前读取。RPC 无内置交互 trust 弹窗，无其它决定时默认 ask/never 会跳过受保护项目资源。因此“空 session”“换 cwd”“拒绝项目 trust”均不能单独证明资源隔离。[配置][S19]、[安全][S15]

**SDK 可显式控制：** 官方 full-control 示例使用自定义 `ResourceLoader`、内存 settings/session、独立 agentDir 与 `ModelRuntime` auth/models 路径；凭证示例也展示运行时 key 覆盖。说明这些边界可配置，不说明共享同一 runtime 对象自然满足员工隔离。[full-control][S20]、[凭证示例][S21]

**建议写入规格的边界（推论、未批准）：** 一个独立业务 Run 使用一个独立活动会话；首轮验证可用独立进程降低事件归属歧义，并将员工凭证、Run 工作区、会话目录与只读输入分别绑定。设置 OS 级访问边界，限制继承环境与可发现资源。进程数、并发上限、CPU/内存和墙钟预算由宿主约束，本轮未证明 Pi 自动提供这些业务级配额。跨 Run 复用或跨轮连续性单独设计，不能直接把 Frontier 的旧载体当作 Pi session；Pi 的最终上下文由 SessionManager 管理，直接赋值 agent messages 不替换持久上下文。[SDK][S7]、[既有连续性约束](../../../AGENTS.md)

还需注意本次发行的明确变化：`SessionManager.open(path)` 不传 `sessionDir` 时，新建/fork/clone 会话使用所打开会话 cwd 的默认目录，而不是已打开文件所在目录；因此仅控制首次打开文件路径不足以证明派生会话落盘范围。[v1.8.0 release breaking changes][S3]

## 6. 六项适配验收候选

下表为待批准、待执行的验收输入，**本轮全部未运行**。通过时应保留固定版本清单、输入夹具、JSONL 轨迹、退出状态和业务状态断言，禁止把文档核查记成测试通过。

| 编号 | 最小验收场景 | 判定要求 |
| --- | --- | --- |
| PI-A1 版本与协议 | 在目标隔离环境运行候选固定发行；覆盖中文、U+2028/U+2029、分段读取、快速完成及大量输出 | 记录包/二进制摘要、完整 SHA 和实际运行时版本；命令 ID 正确配对，无丢事件、错误分帧或管道死锁。 |
| PI-A2 状态与错误 | 覆盖 prompt 的 started/queued/handled、接收前拒绝、接收后 provider 错误、重试耗尽、压缩恢复及工具失败 | ack 不当成功，agent_end 不提前结束，handled 不永久等待；收束后业务校验才决定是否发布，保留降级和失败差别。 |
| PI-A3 停止与退出 | 在 preflight、模型流、工具执行、重试、排队输入各阶段取消；另测 stdin EOF、SIGTERM、强制退出及启动失败 | 拒绝新增输入，清队列后中止；宿主期限到期可收敛异常状态；晚到结果不发布、不复活；异常中断关联新 Run 重试，不中途续跑。 |
| PI-A4 Python 工具桥 | 选定 MCP 或可信扩展的一条实际链路，覆盖结构化参数/结果、错误、超时、取消、并发和身份伪造 | 真正由 Pi 发起工具调用；员工/Run/固定输入版本可信绑定，服务端拒绝越权，失败可追踪；确定性策略输出不被解释阶段覆盖。 |
| PI-A5 会话与安全隔离 | 两员工及同员工两个独立 Run 并发；加入恶意项目资源、父目录指令、额外 MCP、跨目录 session/fork 和越权路径 | 无凭证/历史/资源串用；核实实际工具与 RPC 命令白名单；OS 边界阻止越权；停止一人的任务不影响他人。 |
| PI-A6 连续性与资源回收 | 多轮会话、压缩、session replacement、进程异常后重建，持续循环启动/释放 | 监听绑定正确，旧事件不污染新 Run；旧历史兼容策略显式可追溯；无残留子进程/连接或无界资源增长；停止与研究成功在业务状态上分离。 |

验收业务约束来自[既有研究 §5](2026-12-07-pi-runtime-replacement-findings.md)，协议触发场景来自本记录固定版来源；不是本轮新增的用户决定。

## 7. 未证实项与后续决策边界

- npm 实际发布 tarball 与 GitHub 二进制资产的 SHA、签名/证明、构建可复现性及完整传递依赖锁：未检查。源码 manifest 版本与 release ref 已核实，二者不替代制品验真。
- 现有 Python 工具应采用 MCP 还是扩展桥、桥接协议和运行拓扑：未选择、未实现；未证实有可直接复用的官方 Python SDK。
- 本地模型供应商兼容性、取消传播、真实错误事件序列、退出清理时限、成本、并发容量和隔离有效性：无运行证据。
- 任意第三方扩展、MCP 服务或同进程共享对象的安全性：本轮未审计；不能从官方接口能力推导它们可靠。
- Frontier 连续性载体到 Pi SessionManager 的迁移、事件到业务 Run 的最终状态映射：仍需显式规格；不建议用拼接旧 transcript 的方式绕过这项决定。
- 最终版本、接入方式、预算与验收阈值仍待批准。本记录只提供候选及证据，不批准安装、编码、部署或上线。

## 官方来源索引

除官网、仓库入口与 release 页面外，以下文件均固定到核实的完整提交；均读取于 2026-12-07。正文的事实旁引用对应原始 URL。

[S1]: https://pi.dev/
[S2]: https://github.com/earendil-works/pi
[S3]: https://github.com/earendil-works/pi/releases/tag/v1.8.0
[S4]: https://github.com/earendil-works/pi/commit/867444aa64f64a5dd69efe74a620530fa5fd37ea
[S5]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/package.json
[S6]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/rpc.md
[S7]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/sdk.md
[S8]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/rpc-commands.md
[S9]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/json.md
[S10]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/core/agent-session.ts
[S11]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/message-types.md
[S12]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/mcp.md
[S13]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/extensions.md
[S14]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/rpc-extension-ui.md
[S15]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/security.md
[S16]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/modes/rpc/rpc-mode.ts
[S17]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/modes/rpc/rpc-types.ts
[S18]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/cli.md
[S19]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/configuration.md
[S20]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/examples/sdk/12-full-control.ts
[S21]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/examples/sdk/09-api-keys-and-oauth.ts
