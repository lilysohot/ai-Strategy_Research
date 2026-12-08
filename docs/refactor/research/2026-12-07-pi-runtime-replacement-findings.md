# Pi 底座替换核查与旧分析对照

日期：2026-12-07。性质：一手资料核查、需求差异与候选迁移边界；不是已批准 PRD、Spec、ADR 或工单。

本地基线：HEAD `501e6176c99b2a6dced71f1d82eb0e32eaf505d2`，同时读取当前工作区文件。上游依据为本轮访问的官方文档 `main`，未锁定发行版本。未安装 Pi、调用模型、修改业务代码或执行部署与集成测试。

## 1. 已确定的目标与资料优先级

用户在 Q42 明确 Pi 是即将引入、替换 Frontier 自研 Agent 框架的底座，Q43 明确为 [pi.dev](https://pi.dev/) 对应的项目。身份已解决，版本和接入方式仍需选择。[逐题原话 Q42–Q43](../raw/2026-12-07-pi-research-grill-me-record.md)

本轮指定的三份资料保留为历史依据：

- [旧候选 PRD](../prd/investment-research-runtime-prd.md)：已标注未定稿，不能整份当作实施契约。
- [兼容性评估](../prd/compatibility-assessment.md)：记录代码级发现，不代表部署或端到端验收通过。
- [反方审查](2026-12-07-pi-research-adversarial-review.md)：已确认原则与未批准建议须分别处理。

发生冲突时，以[最新逐题确认](../raw/2026-12-07-pi-research-grill-me-record.md)及[需求摘要](../raw/2026-12-07-pi-research-requirements.md)为准。用户提供文件供参考不构成执行文件中历史操作的授权。

## 2. 旧分析需要更新的理解

下表是后续编写新 PRD/Spec 的对照依据，未覆盖旧文件。

| 旧表述或未决点 | 最新约束 | 依据 |
| --- | --- | --- |
| 候选 PRD 将运行、待确认、采纳、失效串成一条 Run 状态链 | 执行状态、员工决定、当前有效性分别记录和展示；保留更正与采纳历史 | Q14、Q18–Q20、Q26–Q28；兼容性评估 §3.2 |
| 旧 PRD 的首次验收从 Redis 事件开始 | 第一条切片优先员工手动发起；具体切片尚需细化 | Q6、Q11–Q13 |
| 固定策略汇总直接代表报告主结论 | 保留固定汇总，Pi 可提出有证据的不同判断并作为主结论；总览展示分歧 | Q36、Q38 |
| Pi 重启后的未完成工作处理笼统 | 原 Run 标记异常中断，关联新 Run 重试，不中途续跑；受自动开关及去重约束 | Q25 |
| 仅笼统规定恢复后复核一次 | 补齐数据可产生关联复核，关停与重开分别有规则；缺口不补建整段跨越事件 | Q15、Q21、Q24、Q34 |
| 新并发粒度尚未确定 | 独立研究可有限并行，不按指数强制单 Run；排队自动事件可按范围合并 | Q40–Q41 |
| Pi 的项目身份未知 | 已确定 pi.dev；技术核查从找项目转为锁版本与核接口 | Q42–Q43 |

策略计算失败、Pi 研究失败、完整研究得出无法判断，应分别遵守 Q29、Q33、Q28。外部检索失败与账户缺失仍沿用可降级规则，不能扩展成所有研究都失败。[需求摘要 §7–8、§14](../raw/2026-12-07-pi-research-requirements.md)

## 3. Pi 官方接口事实

- **项目与能力层次：** 原 `badlogic/pi-mono` 地址现重定向到 `earendil-works/pi`；仓库区分 Agent 运行库和完整应用接入能力。识别项目不等于选定某个包或最新版。[官方仓库](https://github.com/earendil-works/pi)
- **低层运行库：** `pi-agent-core` 提供工具执行、状态及事件、上下文转换和中止能力。其事件与上层会话协议不能混为一谈。[Agent core 文档](https://github.com/earendil-works/pi/blob/main/packages/agent/README.md)
- **SDK：** TypeScript SDK 支持会话、工具与资源配置，`abort()` 等待会话空闲。一个会话正在执行时，新输入具有引导或跟进语义；不是天然独立的业务 Run 并行。会话历史的持久化亦有自身契约。[SDK 文档](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/sdk.md)
- **RPC：** 官方提供长驻子进程的 JSONL 接口，适合非 Node 宿主。接收 prompt 成功不代表执行完成；上层 SDK/RPC 的 `agent_settled` 表示不会再自动继续，但业务发布仍需自行校验。宿主还需处理进程退出、取消与期限。[RPC 文档](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/rpc.md)

**推论：** 可以用 Pi 承担新路径的 Agent 执行，但员工归属、研究任务去重、资源调度、完整性检查和员工采纳仍需业务服务实现。独立业务研究宜隔离执行上下文，不能把不同员工或独立 Run 塞进同一会话的跟进队列来冒充并行。该推论需用锁定版本的适配验证，尚未完成运行测试。

## 4. 本地源码中的实际替换点

当前网页执行路径可概括为：业务调度 → `server.orchestrator` → `server.worker` → `BenchmarkSession` → Frontier 调度与工作流。编排器构造 `python -m server.worker`，worker 调用 `BenchmarkSession.run`，后者装配 Frontier Scheduler 与工作流。[orchestrator.py](../../../server/orchestrator.py)、[worker.py](../../../server/worker.py)、[kernel_adapter.py](../../../benchmarks/public/core/kernel_adapter.py)

| 层次 | 候选迁移处置 | 依据与限制 |
| --- | --- | --- |
| Agent 推理循环、模型调用、工具执行及 Agent 上下文 | 新研究路径改由 Pi 承担 | Q42；旧 worker/BenchmarkSession 调用链。新路径继续调用旧循环仅属包装，不满足替换目标 |
| 员工归属、Run 业务身份、队列与幂等、结果发布和采纳 | 保留业务责任，改造执行适配与状态映射 | Q9、Q14–Q41；[dispatch_outbox.py](../../../server/dispatch_outbox.py)、[runs.py](../../../server/routes/runs.py) |
| 行情与确定性计算能力、工具注册 | 复用适合的服务逻辑，替换框架耦合包装 | [market/service.py](../../../plugins/market/service.py)；[market_history.py](../../../plugins/tools/market_history.py) 与[工具注册表](../../../plugins/tools/__init__.py)仍依赖 Frontier Tool 类型 |
| 网页外壳、业务记录、监控与轨迹展示 | 按既有评估改造复用 | [兼容性评估 §2–7](../prd/compatibility-assessment.md)；仍需实际接口与数据验收 |
| 旧执行路径及旧产物 | 迁移期保留访问与回退依据 | 旧 PRD §11 与最新需求 §9；保留兼容不意味着新路径继续依赖旧 Agent 循环 |

业务级任务排队与 Frontier 的 Agent/DAG 调度不是同一职责。保留前者不等于保留旧 Agent 底座。旧参数 `worker_pool_size`、超时和队列上限只能作为容量验证的输入，不能直接成为 Pi 默认参数。[config.py](../../../server/config.py)、[kernel_adapter.py](../../../benchmarks/public/core/kernel_adapter.py)

## 5. 候选接入方向与验证要求

**候选判断，未定稿：** 现有业务服务是 Python，可先验证官方 RPC 能否以较小改动承接 Pi 执行；如果工具桥接、多会话隔离或生命周期管理需要更强控制，再比较 Node SDK 宿主。两者都须满足 Q42 的替换要求；选择不应只依据接口名称。[本地 worker](../../../server/worker.py)、[官方 RPC](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/rpc.md)

锁定版本后，应通过小范围适配验证以下契约，再将结果写入 Spec：

1. 手动启动、接受一个研究请求、发出轨迹、结束执行，再通过业务结果完整性检查；停止 Pi 与停止单 Run 可区分。按 Q45–Q46，主动停止本人 Pi 取消本人待运行任务、停止本人运行中任务并保留记录，保留自动研究配置但暂停自动发起；重启检查最新有效状态而不恢复已停止或取消的任务，停用最后一张策略仍关闭自动开关。
2. 同一员工的独立研究可并行；不同员工的账户与会话上下文不串用。按 Q44，个人启停不改变其他员工的启停状态或中断其 Run，页面区分个人启停与共享服务健康状态。
3. 单 Run 中止后保留轨迹，晚到结果不能重新发布；异常退出重启符合 Q25。
4. 工具桥接传入员工身份及已固定输入；固定策略输出不被解释阶段覆盖。
5. Pi 的上下文恢复与旧 `session_conversations` 载体做显式兼容决策，不能把旧 `turns` 拼成历史提示，或假定两种载体可互换。[旧连续性入口](../../../server/orchestrator.py)、[worker](../../../server/worker.py)、[Pi SDK](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/sdk.md)
6. 新旧路径分流、可追溯、可回退；部署测试使用已约定的隔离 PostgreSQL/Redis 资源，遵守[测试隔离约束](../../../tests/pg/conftest.py)。

以上是待执行验证，不是测试已通过的声明。本轮只做文档与源码核查，原三份分析文件保持不变。

## 6. 尚未解决的输入

- **已确认业务基线：** Q44–Q50 已确认员工独立启停、任务与自动开关联动、新事件处理、自动复核合并、手动与自动复核重叠去重，以及停止本人 Pi 后仍独立检查结果有效性。Q51–Q56 已确认阈值归属、调整依据、调整失败处理、并行覆盖规则、研究驳回不自动撤销阈值及同一员工对同一策略只启用一个版本。用户随后要求评估收口；助手建议结束本轮碎片化访谈，将技术核查、参数提案和规格组织作为后续工作，不将其视为已完成或获批。
- **技术事实：** Pi 固定发行版本、适配方式与工具桥接；已有 DuckDB/指数数据访问链；实际业务库和隔离测试库；监控部署配置与容量。
- **有依据的参数候选：** 策略参数与汇总、数据适用门槛、置信等级、观察期限、恢复批次/阈值冷却、重试及资源预算。其产生方式已获 Q4 授权，具体值没有获批。
- **产物组织：** 依 MATT 区分 PRD、Spec、逐项工单，通过需求及验收编号对齐。当前访谈与核查不等于 Spec 已完成，也不授权开始业务实现。[逐题记录 Q1、Q4–Q5](../raw/2026-12-07-pi-research-grill-me-record.md)
