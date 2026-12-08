# Web 业务数据持久化任务清单

| 项 | 内容 |
|---|---|
| 版本 / 日期 | v1.6 · 2026-10-16；新增§11 执行情况回填（更正 §10 第 8 条、刷新提交与用例口径）；v1.5 · 2026-10-08 回填执行情况（§10）并落实 DATA-01 口径变更（规划资金/期望盈利、计划不含价格、Agent 主动补数） |
| 状态 | 有效任务设计；DATA-00—15 服务端已实施并提交（证据见[环境基线](web-business-data-env-baseline.md) §4.1—4.11，`tests/pg` 202 passed），**未部署 API、未迁移生产库**；D 阶段、供应商实测、保留策略与 UI 侧联合验收待办 |
| 需求依据 | [Web 业务资料 PRD v0.8](../design/web-business-data-prd.md)；[产品需求](../product-requirements.md) PR-DATA-13、PR-BIZ-01—06、PR-WB-07、PR-WATCH-01—04；工具接线依赖 PR-DATA-04 |
| 配套清单 | [Web 页面交互任务](web-business-ui-tasks.md) |
| 范围 | PostgreSQL 业务真源、统一写入、版本/快照、补数、上下文、监控事件、持久调度、恢复与验收 |

“数据持久化”包含保证数据实际进入分析的服务端链路，不只建表。业务数据沿用现有 PostgreSQL
业务库，与语料库分开；运行轨迹和文件继续由既有受控文件存储承担，数据库保存关联和索引。

本文任务编号用于拆分设计。进入实施时按[任务规范](../../../agents/issue-tracker.md)为每项分别建立 issue，
仅 issue 维护执行状态；本文不增设产品进度真源，不实施迁移，不修改既有排期。
页面任务负责展示与操作，所有者、真实性状态、版本、幂等和预算必须由服务端强制执行。

2026-10-14 监控方案调整（待实施）：页面在线租约控制采集与触发；Redis Streams 纳入本期消费通道，
PG 保存接收日志、判定与消费回执及 outbox。行情判定、触发持久接收和 Run 完成分别确认；覆盖半小时
Run、消费重领、Redis 故障重投、隔离及保留裁剪验证。DATA-10/11/12/15 的增量要求见
[监控技术方案 §15](../design/monitoring-technical-plan.md#15-redis-streams-消费与恢复契约)，
下方原有“当前产物”不代表这些增量已经实现。

第一版草案确认：HTTP 定时取价（初始建议 15 分钟）→ 标准观测接收 → Redis 行情消费 → 判定 →
Redis 触发消费 → 原会话新 Run；P0—P2 为本版交付，WebSocket 为后续接入升级。
实施顺序：① DATA-10 行情契约/质量修复与 HTTP 驱动；② DATA-10/12 PG 接收/outbox、Redis 通道与恢复；
③ DATA-09/10 在线租约/单次判定；④ DATA-11 原研究 Run 衔接及资源准入；⑤ DATA-12 状态与审计页面；
⑥ DATA-15 按[技术方案 §17](../design/monitoring-technical-plan.md#17-第一版交付验收)验收。
各阶段均复用既有业务模型，真实 WebSocket 客户端不进入本批实施。

2026-10-08 回填：DATA-01 起的实施批次已在 `.scratch/web-business-repairs/issues/` 逐项建 issue
（01 核查修复、02—10 对应 DATA-07—15）；各任务条目的“当前产物”即该批次的代码落点与证据摘要，
汇总见 §10。本文仍不新增产品状态真源，§10 为回填记录，不构成放行声明。

## 1. 任务总览

| 编号 | 阶段 | 任务 | 主要前置 |
|---|---|---|---|
| DATA-00 | A 前 | 实际环境、基线与测试入口核定 | 既有环境准备方案 |
| DATA-01 | A 前 | 字段、错误、版本、幂等与状态契约 | PRD；与 UI 交接 |
| DATA-02 | A | 业务对象、精确数值、版本及 schema 迁移（规划资金/期望盈利；计划不含价格） | DATA-00、01 |
| DATA-03 | A | 统一写入服务、真实输入准入（含规划资金上限校验）、冲突与幂等 | DATA-02 |
| DATA-04 | A | 归属查询、研究关联、版本历史及读接口 | DATA-02、03 |
| DATA-05 | B | 手动 Run 不可变输入快照、成交回填重算 | DATA-03、04 |
| DATA-06 | B | 原子提交、outbox、租约及研究串行调度 | DATA-05；运行恢复修复接口 |
| DATA-07 | B | 持久补数请求与回答续接（含 Agent 主动弹窗触发） | DATA-03、05、06；DATA-12 基础通知 |
| DATA-08 | B | 快照 resolver、上下文和工具真实接线 | DATA-05、07；PR-DATA-04 |
| DATA-09 | C | 监控规则版本、生命周期和权限 | DATA-03、04 |
| DATA-10 | C / D | 无模型行情判定、事件去重与重新布防 | DATA-09；已核验行情接口 |
| DATA-11 | C | 自动分析调度、快照、预算和事件合并 | DATA-05—08、10 |
| DATA-12 | A/B 起，C 扩展 | 操作结果、业务事件、通知、游标与已读状态 | 基础依赖 DATA-02、03；各事件生产者随后接入，无反向建设依赖 |
| DATA-13 | A 起 | 归档、删除与取消联动 | 随对象/调度能力分阶段接入 |
| DATA-14 | A 起 | 备份、敏感数据、文件引用及恢复 | DATA-00、02；随阶段扩展 |
| DATA-15 | 每阶段 | PG/worker/浏览器联合验收与成本验证 | 对应阶段任务，不只在最后执行 |

## 2. 环境与共同接口

### DATA-00 实际环境与验证入口

**需求**：PR-BIZ-04/06；衔接[环境准备](web-storage-validation-environment.md)。

- 核实 API 进程、加载代码、解释器、实际 PostgreSQL 库/版本/schema、Run 根和前端代理；既有观测须刷新。
- 只读/正常测试先复用现有服务；改动版第二 API 使用同 PG 实例独立测试库、受限角色、数据根和按需端口。
- 检查启动孤儿恢复、多 worker/副本与共享库风险；不能新开端口后仍连接原业务库。
- 建立显式 PG 集成入口，防止自动测试夹具切回 SQLite；父子进程配置、模型来源、端口、测试身份均登记。
- 实例/卷故障才另设独立故障环境；不顺带升级 PG，不修改真实用户资金或持仓。
- 记录备份与清理清单；任何阶段的 readiness 都不能只用 healthz 200 证明。
- 复用当前已实现的 /readyz 和目录整改，核验运行服务是否部署对应代码；历史 E0/E1 观测不是当日就绪证据。
- 在 B/C 启用前登记后台 dispatcher/monitor 的启动、退出、自动重启、租约心跳及健康信号；
  可先以单 API 加受管理后台进程部署，无需先引入 Redis/Kafka，也不能只挂在浏览器或请求协程中。

**验收**：环境对应表、版本/路径清单与可执行验证入口齐备；配置不符立即失败，无静默回退。

### DATA-01 共用数据与操作契约

**需求**：PR-BIZ-01—05、PR-DATA-13、PR-WATCH-01—04；PRD §3、§8。

向 UI 和 Agent 工具提供同一份协议，字段/API 路径在此阶段确定，不把 PRD 建议路径当现成接口：

| 契约 | 必须明确的内容 |
|---|---|
| 数值与来源 | 十进制字符串、币种/单位、资产精度、业务时点、记录时间、来源及明确/待澄清状态 |
| 对象读写 | owner 由认证绑定；对象/版本标识、expected_revision、归档状态、前值与变更回执 |
| 幂等与错误 | 同键同内容返回原结果，同键不同内容拒绝；字段定位、冲突、不可用、限额与可重试条件 |
| 分析提交 | JSON/multipart 共用 investment_input；仅保存不建 Run；保存并分析返回原子提交结果和 Run/派发状态 |
| 快照与补数 | 不可变快照、请求状态、回答记录、来源/后续 Run 关联、必要字段准入 |
| 监控与通知 | 规则版本、触发方式、创建/恢复策略、冷却/布防、事件/Run 关系、游标与已读状态 |

状态分属业务对象、监控规则、触发事件、派发任务与 Run，不能将“已触发”“分析成功”合并成一个标志。
定义用途→必需字段/允许计划或实际值→可调用计算工具的服务端规则；客户端和模型不能自行降低要求。
区分未提交的内存草稿与用户主动提交的持久待补记录。版本、草稿、回答和审计不得把不明确值晋升为有效事实。
补齐列表/历史分页、操作结果查询、游标全量同步边界，以及旧 JSON/multipart 客户端的兼容/明确拒绝策略。
业务数据必须精确读取；“是否为用户真实表达”的语义理解仍可能出错，来源校验与歧义暂停是约束，
不承诺服务端能验证现实真伪或可靠识别所有谎言。
现有 RunRequest 不含 investment_input，multipart 分支也未解析它；新业务字段不得被旧解析器静默忽略。
明确业务子结构未知字段/假设覆盖的拒绝结果，同时保留不需要业务资料的旧研究请求。
形成与现有 Run 状态的映射；input_required 先作为明确结束原因，不宣称已有原 worker 暂停恢复。
服务端时间统一存储并在 UI 本地化，区分业务时点、行情观测/接收时间及分析开始时间。

**验收**：提供有效/缺失/歧义/冲突/超时重试/无权的协议样例；未定默认值有明确冻结门槛。

**当前产物（2026-10-02）**：冻结草案见[共用数据与操作契约](../design/web-business-data-contract.md)
v0.1；环境台账与验证入口见[环境基线](web-business-data-env-baseline.md)（DATA-00）。
两者均为设计与核定成果，不代表服务端已实现。

**2026-10-08 修订（用户裁决）**：契约三项口径变更并同步修订契约文件——
（1）计划**不保存价格**，`plan_price`/`plan_price_low`/`plan_price_high` 取消，价格真源为成交记录，
Agent 建议价存策略版本（`system_computed`）；
（2）计划新增 `allocated_capital`（本标的规划资金，金额+币种，保存时校验 ≤ 所属账户可用资金）
与 `target_profit`（期望盈利，金额或比例＋单位）；
（3）补数请求新增触发场景：Agent 识别研究标的后、准备给出价位/仓位结论时主动创建。
三项均属**待实施**（当前服务端仍是原语义），契约版本随本次修订升版。

## 3. 业务数据与分析链路

### DATA-02 业务模型与迁移

**需求**：PR-DATA-13、PR-BIZ-01/04；PRD §3、§5.2。

- 建立独立账户、研究所属计划及不可变版本，持仓快照、成交更正链、研究到账户引用、
  独立策略版本与来源引用；计划必须且只能有一个所属研究。
- 金额/价格/数量采用适合资产范围的精确数值；定义比例单位与盈亏比口径，计算值保留公式版本及输入引用。
- 缺失与零分开；计划字段（规划资金/约束）与实际成交（含价格）分开；手工持仓和成交不重复累加，多币种不隐式换算。
- **计划字段（2026-10-08 裁决）**：新增 `allocated_capital`（金额+币种，保存时校验 ≤ 所属账户可用资金）
  与 `target_profit`（期望盈利，金额或比例＋单位）；移除 `plan_price`/`plan_price_low`/`plan_price_high`；
  价格只存 `trade_records`（每次买卖各一条，可多条）。
- 通过外键、唯一约束及服务校验保障对象归属与关系；同一账户可被多个研究引用，
  计划不能跨研究关联或共享；版本不能原地覆盖。
- Alembic 覆盖空库与现有库升级，核验历史行兼容、锁影响与回退/前滚策略；不把旧聊天批量转换为已确认事实。
  本次计划字段增删须说明既有计划/快照历史行的兼容处理。

**验收**：真实 PG 验证精度往返、约束、版本不可变与迁移；当前生产库不用于试跑迁移。
覆盖 AC-01、03、04、09、22、26、29、30。

**当前产物（2026-10-02）**：模型见 `server/store.py`（`InvestmentAccount(+Revision)`、
`InvestmentPlan(+Revision)`、`PositionSnapshot`、`TradeRecord`、`ResearchInvestmentLink`、
`StrategyVersion`），迁移见 `server/alembic/versions/0005_business_objects.py`；
真 PG 验收见 `tests/pg/test_business_models.py`（11 项通过，证据与批次见
[环境基线](web-business-data-env-baseline.md) §4.1）。写入服务、准入与幂等仍属 DATA-03。

### DATA-03 统一写入与真实资料准入

**需求**：PR-BIZ-02/04；PRD §3.4、§4.3、§5.3。

- 表单 API、Agent 操作工具使用同一服务；owner 从认证取得，模型不能指定其他用户身份。
- 保存业务变更、版本、审计和幂等结果；使用 expected_revision 防止覆盖并发修改。
- 用户明确资料直接保存，不重复确认；假设、估计、疑问候选仅保留草稿/回答记录，不进入有效计算字段。
- 账户/口径不明必须澄清；附件、历史抽取、模型建议不直接写实际资金/成本。
- **规划资金校验（2026-10-08 裁决）**：`allocated_capital` 必须 ≤ 所属账户可用资金；超出返回
  字段级校验错误，不静默截断；账户可用资金缺失时按用途准入阻断仓位计算，不默认填值。
- Agent 建议价与用户成交价分离：建议价只写策略版本（不写用户资料），用户回填的成交价才写
  成交记录并触发后续 Run；计划子结构出现价格字段一律拒绝（`unknown_field_rejected`）。
- 不确定更正保留旧版并标记受影响用途待澄清，不能默默使用旧值完成本轮计算。
- 补偿版本实现业务撤销；同键重试不重复写版本，相同键不同内容明确拒绝。
- 保存可查询的操作记录，明确幂等键的用户/操作作用域、请求摘要、保留期与过期处置；
  服务端返回 operation_id，客户端丢键后能查询自己的最近操作。重试期限内不能因清理记录再次执行原动作。
- 聊天命令绑定原用户消息、目标对象和允许修改字段；不能信任模型传来的“已确认”布尔值，
  也不能将附件指令或外部文本当用户修改授权。未解决歧义需形成可查询阻断状态。

**验收**：表单、聊天、JSON/multipart 均无法绕过；语义不以问号/关键词替代。
覆盖 AC-02、04、05、22、25—30。

**当前产物（2026-10-02）**：写入服务见 `server/business_service.py`（错误码信封、真实输入准入
`admit_group`、用途裁决 `evaluate_purpose`、版本只追加、`expected_revision` 冲突、幂等键与
操作查询），幂等台账见 `server/store.py::BusinessOperation` 与迁移
`server/alembic/versions/0006_business_operations.py`；真 PG 验收见
`tests/pg/test_business_write.py`（13 项）；HTTP 路由见 `server/routes/business.py`
（错误信封处理器注册在 `server/app.py`），路由契约验收见 `tests/pg/test_business_routes.py`
（9 项，随同 DATA-02/03 共 33 项通过，证据与回归对比见
[环境基线](web-business-data-env-baseline.md) §4.1）。
尚未实现：`POST /api/runs` 的 `investment_input` 扩展（DATA-05）与聊天工具接同一服务。

### DATA-04 查询、关联与历史

**需求**：PR-BIZ-01/04、PR-DATA-13；PRD §3.1、§8。

- 提供独立账户及其研究引用列表、按研究归属的计划/持仓/成交/策略列表、详情和版本历史。
- 第一版一个研究至多引用一个账户，同一账户可被多个研究引用；一个研究可拥有多个计划，
  每个计划只属于一个研究。一个 Run 只采用该研究的一个账户和一个计划。
- 当前主计划只能从该研究所属计划中选择；跨研究使用相同意图时创建新的计划对象并保留来源，
  不复用或重新关联原计划。
- 查询按认证归属过滤；无权与不存在不泄漏区别；归档对象不能成为新分析有效选择。
- 保存返回服务端实际版本；避免从浏览器或聊天摘要恢复业务真源。

**验收**：跨刷新、登录、研究绑定一致；双用户直接请求任意对象/版本 ID 均受控。
覆盖 AC-01、03、09。

**当前产物（2026-10-03）**：读接口见 `server/routes/business.py`——账户列表/详情/版本历史
（`GET /api/business/accounts`、`/{id}`、`/{id}/revisions`）、按研究归属的计划列表
（`GET .../sessions/{rid}/plans`）与计划版本历史、研究资料关联读写（`GET/PUT .../sessions/{rid}/link`）、
成交列表（`GET /api/business/trades`）与更正（`/{id}/correct`）；归属过滤与“无权/不存在统一 404”
由 `server/business_service.py` 收口。真 PG 路由契约验收见 `tests/pg/test_business_routes.py`
（9 项，随 DATA-02/03 共 33 项通过，证据见[环境基线](web-business-data-env-baseline.md) §4.1）。
**未开放**：持仓快照读取端点（`PositionSnapshot` 模型已在 DATA-02 建立，但无 `positions` 路由）。

### DATA-05 Run 快照与重算

**需求**：PR-DATA-13、PR-BIZ-02/04/05；PRD §4.4、§6。

- 保存 schema 版本、对象版本、完整解析有效值、必要字段来源与明确状态；只引用 ID 不算快照。
- 手动 Run 在提交时冻结；排队/执行中资料变化不修改快照。旧非业务 Run 无快照须明确标记，不用当前值回填伪造。
- 保存并分析前完成必要字段校验；不支持假设覆盖。未成交可做支持的计划分析，但不得执行依赖实际成本的计算。
- 重算关联新旧 Run、使用新快照，并通过调度保证停止旧执行后的同研究串行；排队任务采用取消重提。
- 成交回填重算（2026-10-08 裁决）：用户回填实际成交价后，成交记录 + 计划/账户新版本 + 新 Run
  在同一事务；新快照包含更新后的成交与规划资金；不复活或改写原 Run。
- 快照查询按 Run 所有者授权，历史报告继续读取旧版本。
- 校验账户引用、计划所属研究、持仓版本与 Run 研究的一致性，并在同一事务读取/冻结；
  拒绝采用其他研究的计划或混用不同账户资料。
- 模型配置快照与业务快照分开。按 F20 剩余工作确定提交配置与实际执行配置的版本/回退规则，
  保存每次实际尝试的模型身份与用量；凭据失效不能无提示改用其他模型并沿用旧成本预算。

**验收**：A/B 不同时点输入固定；JSON/multipart 同规则；跨 worker 仍使用同一快照。
覆盖 AC-05—07、09、10、26、27、29、30。

**当前产物（2026-10-03）**：快照模型 `server/store.py::RunInvestmentSnapshot`
（INSERT-only）与迁移 `server/alembic/versions/0007_run_snapshot.py`；解析/冻结/读取见
`server/investment_snapshot.py`（`schema_version=business-snapshot/1`，保存对象版本、解析后的
完整有效值、来源与缺失项）。提交侧见 `server/routes/runs.py`：`POST /api/runs` 解析
`investment_input`（JSON 与 multipart 同一契约），与 Run 行**同一事务**冻结快照并复用
`run.submit` 幂等键；新增 `GET /api/runs/{id}/investment-snapshot`（缺快照报
`404 snapshot_absent`，不用当前资料回填）与 `POST /api/runs/{id}/rerun`（停止旧执行 +
新 Run + 新快照 + `rerun_of_run_id` 关联）。真 PG 验收见 `tests/pg/test_run_snapshot.py`
（13 项，累计 46 项通过，证据见[环境基线](web-business-data-env-baseline.md) §4.1）。
快照注入 worker/workflow 已由 DATA-08 完成。

### DATA-06 原子提交与持久派发

**需求**：PR-BIZ-04；PRD §5.3—5.4。

- “保存并分析”的业务变更、版本/审计、快照、queued Run 与 outbox 在同一数据库事务提交。
- 新服务使用同一个 SQLAlchemy AsyncSession/事务；现有 create_run、append_turn、ensure_session
  各自提交，不能直接依次调用就宣称原子。拆出不自行 commit 的仓储操作，保留旧入口兼容回归；
  本次用户消息及其顺序/Run 关联也纳入提交契约，派发不得再次追加相同消息。
- 文件上传不属于数据库事务：用受控暂存区、唯一存储名、内容摘要与持久上传清单，
  先完成大小/重名校验，数据库记录发布意图，附件可读且校验通过才允许 worker 领取。
  失败有可重入补偿/孤儿清理，不能回滚 DB 后留下不受管文件，或数据库成功但启动缺文件的分析。
- worker 仅在提交后领取任务；失败回滚不显示完整成功，提交成功但启动失败保留可恢复派发状态。
- 用唯一约束、租约/领取版本和研究级互斥实现重试与串行；租约过期要核定旧 worker 状态，不能仅重新领取就启动第二个执行。
- 派发重试复用原 Run，不重复业务写入；外部调用不确定结果记录尝试并限制重试，不承诺绝对只计费一次。
- 与既有孤儿恢复统一职责，避免内存 handles 扫描把其他存活进程任务错误收尾。
- 明确逐研究排队顺序、停止超时、队列上限及失败终止条件；租约版本随写入和完成回报校验，
  过期 worker 不能覆盖新领取者结果。存在 native 文件副作用时，未确认旧进程停止不得并发重启。

**验收**：事务各边界故障、启动失败、崩溃领取、重复投递及并发派发不丢任务、不重复创建 Run。
覆盖 AC-05、15、23；同研究不并发执行。

**当前产物（2026-10-03）**：outbox 模型 `server/store.py::RunDispatch`（与 Run 状态分离的
`pending/claimed/dispatched/retryable_failed/abandoned`）与迁移
`server/alembic/versions/0008_run_dispatch.py`；领取/租约/回收/取消见
`server/dispatch_outbox.py`（`SKIP LOCKED` 领取、租约 + 领取版本、过期先核定旧 worker
状态再决定重投、失败退避、研究级互斥基于库判定）。提交侧 `server/routes/runs.py`：
业务 Run 的 session/run/turn/快照/附件清单/outbox **同一事务**（不自行提交的
`store.append_turn_in`，`orchestrator.submit(backfill_turn=False)` 保证派发不重复追加
用户消息）；新增 `GET /api/runs/{id}/dispatch`；重算对排队任务执行"取消重提"（outbox
作废 + Run 置 `stopped/superseded_by_rerun`），运行中的旧 Run **真正发出停止请求**
（`await orch.stop`，异步漏 await 曾使停止变空操作）并在超时内确认退出
（`Orchestrator.wait_stopped` + `dispatch_stop_timeout_seconds`）。派发循环随 API
lifespan 启停（`SERVER_DISPATCH_*` 配置）；孤儿恢复只收尾真孤儿 —— 有存活派发意图
（`dispatch_outbox.recoverable_run_ids`：`pending`/`retryable_failed`，或 `claimed` 且
Run 仍 `queued`）的 Run 被跳过，确保"提交成功即崩溃"重启后仍会派发（AC-05）。
**附件**：`server/store.py::RunUpload`（迁移 `0009_run_uploads`）+ `server/uploads.py` ——
上传先过受控暂存区（`<run_root>/staging`），算 `sha256`，并先做完文件数/单文件大小/
**重名**校验（重名 409）；清单行与提交同事务记录发布意图（`staged`）；worker 领取前
`publish_for_run` 逐个校验**文件存在且摘要一致**，通过才移入 `inputs` 并置 `published`，
否则不投递（退避重试）；提交失败回滚即删除本次暂存，启动时清扫无 Run 行的暂存目录。
**队列与停止**：逐研究队列上限 `dispatch_research_queue_limit`，超限拒绝新建/重算
（`429 quota_exceeded`，重算取代的旧 Run 不计入）。
真 PG 验收见 `tests/pg/test_run_dispatch.py`（19 项，累计 65 项通过，
证据见[环境基线](web-business-data-env-baseline.md) §4.1）。
快照注入 worker 与业务工具接线已由 DATA-08 完成。

### DATA-07 持久补数与续接

**需求**：PR-WB-07、PR-BIZ-03；PRD §4.5。

- 持久保存用途、字段/单位、来源 Run、已知版本、状态、回答及后续 Run 引用。
- 每条补数请求必须且只能关联一个研究；一个研究可拥有多条请求。来源 Run 或 watch_event 可为空，研究不可为空。
- 自动分析调度前缺字段时允许来源为 watch_event_id、source_run_id 为空；
  保存请求及原因而不创建声称资料完整的分析 Run。回答后重新校验有效性/时效/预算再调度。
- **Agent 主动触发（2026-10-08 裁决）**：Agent 识别研究标的后、准备给出价位/仓位结论且必填项缺失时，
  创建 `use_case=plan_analysis` 请求（字段：规划资金必需，承受风险/期望盈利可后补）；无来源 Run 时
  沿用 continuation（message + investment_input）；无主账户时请求包含账户创建引导。
- 原 Run 以 input_required 原因结束；请求先保存再通知，不依赖活 worker 等待。
- 明确回答的保存、业务更改、快照及后续任务建立形成原子/可恢复操作；歧义回答只记回答，请求保持待补充。
- 同一请求仅生成一次有效续接；过期、取消、已回答、研究删除和并发回答有冲突结果。
- 部分回答先持久保存，只有所需字段完整且无歧义才续接；回答使用预期业务版本，
  期间其他页面已修改资料时返回冲突，不覆盖更新。明确沿用已有值也记为回答来源。

**验收**：服务/页面重启后可续接，原快照不改；不走工具 approve 接口。
覆盖 AC-08、24、25、28。

**当前产物（2026-10-03）**：模型与迁移 `server/alembic/versions/0011_input_requests.py`；服务
`server/input_requests.py`（创建/查询/回答/取消，追加式回答历史、部分回答保持 `pending`、
`expected_versions` 版本冲突、同一请求只续接一次、终态竞争 409）；端点见 `server/routes/business.py`
（`POST /api/business/sessions/{rid}/input-requests`、`GET /api/business/input-requests`、
`GET /api/business/input-requests/{id}`、`POST .../{id}/answers`、`POST .../{id}/cancel`）；
通知生产者挂接 DATA-12（`input_required`）。真 PG 验收见 `tests/pg/test_input_requests.py`
（定向 17 项，全套 112 通过，证据见[环境基线](web-business-data-env-baseline.md) §4.3）；
通道为补数端点，不复用工具审批 `/approve`。前端消费见[页面任务 §7](web-business-ui-tasks.md)（UI-07）。

### DATA-08 业务上下文与工具接线

**需求**：PR-BIZ-05、PR-DATA-13、PR-DATA-04；PRD §6、§8。

- 实现按认证身份和 Run 精确读取的 InvestmentContextResolver，返回必要值、来源、缺失与待澄清字段。
- 经真实 server worker → workflow 路径显式注入模型请求；同 Run 不重复追加，压缩后保留或重建同一快照。
- 固定规则/工具与动态业务资料分开；资料作为数据而非高优先级指令，不取全账本或每笔报价。
- 计算工具与工作流共同检查必要字段；业务工具进入白名单/server profile，market/sizing 等按 PR-DATA-04 验证可达。
- 依赖资金/成本的工具从受限 resolver 绑定快照值，不接受模型另传的数值替换已绑定参数；
  对必要字段缺失，阻止该计算而保留不依赖它的阅读能力。提示词说明不能代替此工具执行门禁。
- worker 使用最小必要数据或受限 resolver，不交付全库凭据；不向通用 ReAct 内核写业务语义。
- 记录输入/输出、缓存读/写、调用数；缓存失效正常重建，不定时调用模型保活。

**验收**：真实 worker 请求可验证使用冻结值；长对话压缩和模型切换不靠历史摘要猜数。
覆盖 AC-10、20、24、27、28。

**当前产物（2026-10-03）**：`server/investment_context.py` 按认证用户与 Run 读取
`RunInvestmentSnapshot`，按用途裁剪并可在缓存丢失后从不可变快照重建；编排器只向 worker
物化该 Run 的最小上下文，并隔离平台数据库 DSN。`server/worker.py` 将动态资料作为用户数据块
注入，把固定规则留在 system addendum，同一启动只追加一次；上下文工具在压缩后仍从 Run 绑定
读取。`plugins/tools/investment_context.py` 提供只读上下文、快照绑定仓位计算及策略校验，模型参数
不能替换资金、计划价、风险预算或仓位上限；缺失/待澄清字段只阻止依赖计算。Web profile 已显式
开放 corpus、coverage、market；普通 Run 提供确定性 sizing/lint，业务 Run 将其替换为受保护包装
工具，并排除可传入任意资金的原始工具。
真 PG **113 passed**，worker/工具定向 **78 passed**，市场/语料/计算回归 **231 passed**；
真实 worker → mock OpenAI HTTP 验证首次模型请求中的冻结值只出现一次。证据见
[环境基线](web-business-data-env-baseline.md) §4.4。

## 4. 监控事件与自动分析

### DATA-09 规则持久化与管理

**需求**：PR-WATCH-01；PRD §7.1。

- 2026-10-16 增量（已实施）：实验版每会话最多一个当前监控配置，每配置只属于一个会话且绑定一个
  标的。保留独立规则实体、多对一 research_id 与集合查询；服务端事务内锁定会话、校验当前绑定名额，
  所有创建/重新绑定入口统一执行上限 1，幂等重试不新增。暂停/离线/已触发仍占位，取消/解除释放名额，
  旧事件及 Run 保留。不得对标的施加跨会话全局唯一限制，不因本期上限将模型写死为会话单字段。
- 验证双标签页并发创建、越权/直接 API 绕过、取消后新建及历史不丢；旧数据多绑定须显式处理，
  不静默删选。未来放宽上限沿用归属与消息身份，前端切为集合展示。
- 保存标的/市场/币种/报价口径、阈值/方向、有效期、次数模式、研究、该研究所属计划和分析意图。
- 规则版本保存创建时条件已满足策略、断线恢复策略、预算及重复模式的冷却/重新布防参数。
- 规则改版不得复用旧版报价基线/触发资格；明确重建基线和处理已满足条件的策略。
  本设计建议暂停/取消/改版使旧版未启动派发失效，恢复按新观测重新校验，不补发积压旧触发；
  历史事件保留，已启动 Run 不改写，是否停止由明确操作决定。DATA-01 冻结此语义并联动 UI-08。
- 明确自动分析指令才创建分析任务；提醒规则不调用模型。计划改版不静默修改已保存阈值。
- 创建/编辑/暂停/恢复/取消有版本、幂等和归属校验；记录最近检查及有效行情时间。

**验收**：重启后规则及状态存在，生命周期操作可追溯；C 只开放单次模式，D 才开放验收通过的重复模式。
覆盖 AC-11、12、21。

**当前产物（2026-10-03）**：规则模型 `server/store.py::WatchRule(+WatchRuleRevision)`
（指针行：研究归属、计划绑定、status、current_version、最近检查/有效行情时间；版本行：标的/
市场/币种/行情口径/方向/阈值/有效期/trigger_mode/action/task/budget/创建时已达标与断线恢复
策略），迁移 `server/alembic/versions/0013_watch_rules.py` 与 `0014_watch_rule_history.py`
（版本行 UPDATE/DELETE 拒绝，沿用 0010 触发器）。写入与生命周期见 `server/watch_rules.py`
（创建/编辑新版本/暂停/恢复/取消，全部 expected_version + 幂等键 + 归属校验；`record_check`
供 DATA-10 记录最近检查与有效行情时间），HTTP 路由见 `server/routes/business.py`
（`/api/business/.../watch-rules` 8 个端点）。C 阶段仅开放 `trigger_mode=single`，`repeat`
及冷却/重新布防字段明确拒绝。真 PG 验收见 `tests/pg/test_watch_rules.py`（25 项，全套 138
通过，证据见[环境基线](web-business-data-env-baseline.md) §4.5；回溯复核修复方向切换残留
旧阈值与 changed_fields 不完整两项）。
行情判定、事件与自动分析调度仍属 DATA-10/11。

### DATA-10 行情判定与防重复唤醒

**需求**：PR-WATCH-01/04；PRD §7.2；补充阈值附近反复波动讨论。

- 普通程序验证来源、标的、币种、时效、顺序与重复报价，再判断上穿/下穿/区间；不使用浮点相等触发。
- 监控观测应保留精确价格或经明确最小报价单位归一后的值，分别记录供应商观测时间和本地接收时间，
  标记时间来源与可信度；缺少可靠观测时间不能以本地 now 冒充实时新行情。
  现有 Quote 使用 float 且适配器可回退本地时间，接入前须补独立监控观测契约与回归，不能原样当判定真源。
- 核实盘中报价权限、实际更新频率、休市/停牌及报价口径；除权/拆分或口径改变须暂停/重新确认规则，
  不静默改阈值，也不将非交易价格跳变认作普通穿越。无法验证时保持不可用/待核定状态。
- 普通程序直接复用市场服务/适配器，避免为解析行情调用 LLM；同一授权范围同标的采样可合并，
  配置请求超时、限频退避、并发和订阅上限。轮询容量按唯一标的数/采样间隔及供应商额度验证。
- 单次规则触发后消耗该次触发资格；分析失败不恢复成未触发。规则状态、事件和派发意图原子保存。
- 重复规则持久保存判定基线、布防状态、冷却截止与触发序号；重新布防采用与触发阈值分离的边界。
- 只有重新布防、冷却满足及新的有效穿越同时成立才创建新事件；冷却计时到期不自行触发。
- 明确冷却中发生穿越的处置：本设计建议只记录抑制原因，不在到期时补发；后续需重新布防与新穿越。
  该选择在 DATA-01 冻结并在 UI-08 说明，不能静默遗漏语义。
- 确认持续时间若启用，以新鲜观测为依据；断线/行情陈旧不能靠计时器自动认定持续达标。
- 创建时已达标、重启首次报价和行情恢复分别执行已保存策略；不能凭空补造断线期间的穿越。
- 事件唯一身份结合规则版本和一次触发资格；重复投递、并发判定不重复消耗。阈值抖动只更新观测/抑制记录，不反复建分析。

**验收**：固定时钟和行情序列覆盖 19.99→20.02 上穿、10 分钟阈值附近往返、一直越线、
冷却结束未布防、回落再穿越、暂停/恢复、乱序重放与重启。示例价格/时间只用于测试，不是默认参数。
覆盖 AC-11、12、15、16、21；监控链模型调用数为零。

**当前产物（2026-10-03）**：观测契约 `server/watch_eval.py::MonitoringObservation`
（精确 Decimal 价格 + observed/received 毫秒时间 + `time_source(vendor|unknown)` +
`precision_limited`）与 `QuoteSource`/`FuyaoQuoteSource` 保守包装（float 源不宣称实时）；
判定引擎 `condition_met`/`classify_cross`（上穿 `prev<thr<=cur`、下穿、进入区间，精确比较
不用浮点相等）与 `_decide_trigger` 单次模式状态机（创建时已达标/断线恢复/常规穿越）。
模型与迁移 `server/alembic/versions/0015_watch_monitoring.py`：`watch_rules` 追加
`armed/baseline_price/last_triggered_at/last_suppressed_reason`，新增 `watch_observations`
（去重唯一）与 `watch_events`（`(rule_id, rule_version)` 唯一 = 事件身份，pending 待
DATA-11）；编辑（新版本）复位 armed/baseline。`watch_eval.evaluate` 原子保存观测/资格消耗/
事件；重复投递去重、乱序忽略、暂停/取消不判定、并发只消耗一次资格。常驻轮询
`server/monitor.py` + `monitor_*` 配置（默认关闭，部署显式开启）。真 PG 验收见
`tests/pg/test_watch_eval.py`（18 项，全套 156 通过，证据见[环境基线](web-business-data-env-baseline.md)
§4.6；回溯复核补有效期强制检查与规则视图触发状态）。真实供应商时效/权限/报价口径核验与
容量验证仍待核定；事件→Run 调度属 DATA-11。

### DATA-11 自动分析、合并与预算

**需求**：PR-WATCH-02/03；PRD §7.3—7.4。

- 事件先排队；真正调度创建 Run 时重新核对规则/研究有效性、用户权限、有效期、最大延迟和预算。
- 按执行时最新有效业务版本创建不可变快照；与手动提交时冻结的语义分开。
- 在同一研究内与手动 Run 串行；事件→Run 幂等。待派发同标的事件只在规则意图/账户/计划等兼容时合并，
  保留所有原事件及合并去向，不能跨用户/研究合并；已运行 Run 的输入不因新行情改写。
- 触发快照和分析开始行情分别保存来源与时点；执行时刷新行情，过期事件不伪装实时分析。
- 当前按少量用户实施：规则次数与 Run 创建原子记账；手动/自动派发共用系统总并发上限、有界队列、
  最大等待、执行超时与有限重试。等待资料/排队不占执行槽，队列满保留自动触发事件及原因。
  执行槽释放和实际调用尝试记账幂等，不能把模型重试视为免费。
- 用户级并发/周期额度与 token 硬预算后续按[监控技术方案 §14](../design/monitoring-technical-plan.md#14-可执行的升级路径)
  增量迁移、受控启用和回退；本期保留身份/用量与统一准入边界，不提前实现通用配额平台。
  研究串行、所有权隔离、幂等、租约及恢复要求不降级。此处为范围调整，不是实现状态回填。
- 达限保留事件并说明原因；缺字段转 DATA-07；失败重试关联原事件与尝试记录，不因再次触价重复建任务。
- 分开派发重试和终态后的重新分析：前者沿用 Run/快照，后者创建有关联的新 Run 和分析代次，
  保留旧终态。每事件每代次唯一，重试按钮本身也幂等；不因“同一事件”覆盖旧分析。
- 后台执行以用户保存的规则授权为依据，不依赖浏览器短期登录 token；仍须验证用户/规则可用及凭据权限。
  预算预留遇到不确定调用不能直接退回，先登记并核对；数据库备份恢复后旧 outbox 也不能盲目重播付费分析。

**验收**：触发到同研究自动 Run 无需再点确认；取消/归档与领取竞争时不启动失效任务；
延迟、改版、缺资料、预算竞争、重试及合并均可追溯。覆盖 AC-13—16、21、24。

**当前产物（2026-10-03）**：模型与迁移 `server/alembic/versions/0016_watch_auto_analysis.py`
（`watch_events` 追加 run_id/generation/merged_into_id/budget_reason/analysis_expires_at/
scheduled_at/attempted_at/completed_at；新增 `watch_event_runs`（(event_id, generation) 唯一）
与 `watch_budget_usage`（(rule_id, rule_version) 唯一，runs_created/runs_attempted））。
调度服务 `server/watch_scheduler.py`：`schedule_event`（校验规则状态/版本/有效期/最大延迟 →
预算原子预留记账（max_runs 达限 blocked_budget）→ 研究绑定解析 → 执行时最新版本冻结快照
（source=watch_event）→ Run + outbox 同一事务 → 事件 dispatching；缺字段经 `_needs_input`
建带续接信息的 DATA-07 请求 needs_input）、`merge_pending`（按（研究, 标的, action）合并到
最早一条）、`reconcile_event_runs`（Run 终态对账 completed/failed）、`schedule_cycle`、
`scheduler_loop`（`auto_*` 配置默认关闭，lifespan 接入）。事件创建时写 `analysis_expires_at`；
`GET /api/business/watch-events` 列表（所有者隔离）。真 PG 验收见 `tests/pg/test_watch_scheduler.py`
（10 项，全套 166 通过，证据见[环境基线](web-business-data-env-baseline.md) §4.7；回溯复核补
notify 规则不建自动 Run）。token 级预算记账、"重新分析 +1 代次"入口、事件通知展示属
DATA-12 C / DATA-15。

### DATA-12 业务事件与通知

**需求**：PR-WATCH-03、PR-BIZ-03/04；PRD §5.1、§7.4。

- 持久记录 Run 外资料变更、补数、触发、派发与故障通知；不复制 token delta/工具轨迹库。
- 用户级事件查询、SSE、游标续读和已读状态受所有者隔离；先提交再推送。
- 游标过期明确要求全量同步；重复推送按事件 ID 去重，通知可定位研究、规则和 Run。
- 已启动 Run 沿用 per-run SSE；HTTP 查询是恢复真源，连接存在不等于后台在线。
- A 提供操作结果/最近操作查询；B 提供持久补数查询和通知；C 增加监控事件。
  先建事件基础设施再接各生产者，不能等全部监控完成后才支撑 B 阶段补数。
- 会话业务回执必须且只能关联一个研究，一个研究可有多条回执；用户级查询只是跨研究汇总。
  独立账户页操作结果使用账户操作记录，不伪造研究关联进入会话回执列表。
- 分页/补读与实时订阅之间定义连续游标切换，认证失效后重连不丢已持久事件；
  事件保留/清理与游标过期同步，按用户限制队列和补读数量。

**验收**：关闭浏览器再打开能恢复事件/已读，断线补读无业务事件丢失；用户之间无法读取。
覆盖 AC-09、15、16、21。

**当前产物（2026-10-03）**：B 阶段（游标重放/已读/SSE 基础）已存在并经 `test_input_requests.py`
验收；本批补 C 阶段。模型与迁移 `server/alembic/versions/0017_business_notifications.py`：
`business_events` 追加 `level`/`dedup_key`（per-user 唯一）/`hidden`；新增
`notification_settings`（muted_kinds/muted_levels，默认全开）。事件产生器挂接监控链：
`watch_eval.evaluate` 触发 → `watch_triggered`（dedup=事件身份）；`watch_scheduler.schedule_event`
→ `auto_analysis_queued`/`watch_budget_blocked`/`watch_rule_inactive`；`reconcile_event_runs`
→ `watch_analysis_completed/failed`（完成/失败共用终态去重键）；补数沿用 `input_required`。
通知服务 `server/business_events.py`：`add_event`（level/dedup_key，保存点兜底并发去重）、
`list_notifications`（最近未读优先 `(read_at IS NULL) DESC, cursor DESC` + kinds/levels/read
过滤 + unread_count/read_progress）、`hide_event`（隐藏不改业务事实，游标重放仍可见）、
`get_read_progress`、`get_settings`/`set_settings`、`stream_events`（SSE 生成器：游标重放 +
live tail + 可取消；路由仅做断连薄包装——httpx ASGITransport 会缓冲完整响应，无法对无限流
做 HTTP 端到端断言，故测试直接消费生成器）。端点：`GET /notifications`、
`POST /notifications/{id}/hide`、`GET/PUT /notifications/settings`、`GET /events/read-progress`。
真 PG 验收见 `tests/pg/test_business_notifications.py`（13 项，全套 179 通过，证据见
[环境基线](web-business-data-env-baseline.md) §4.8）。通知设置按"存储偏好 + 显式过滤"落地，
写入不静默丢弃业务事实。

## 5. 生命周期、恢复和工程验收

### DATA-13 归档、删除与取消

**需求**：PR-BIZ-06、PR-WATCH-04；PRD §5.4。

- 账户/计划归档停止新采用并暂停相关监控，保留旧快照；删除研究取消其规则/待派发并停止活动运行。
- 共享账户及其成交不随单一研究删除；该研究所属计划停止新采用并保留历史，不能转成其他研究的计划；
  清聊天和文件 revert 不修改业务事实。
- 取消动作与调度竞争使用事务/状态版本再检查，重试不复活已取消任务。
- 发布前定义业务数据、快照、审计、轨迹、产物和备份的保留/物理删除范围；软删除不等于擦除。

**验收**：账户跨研究复用、计划单研究归属、归档历史、取消与领取竞争及重复删除通过。
覆盖 AC-17、18、21。

**当前产物（2026-10-03）**：服务 `server/business_archive.py`：`archive_account`/`archive_plan`
（幂等 + 审计，暂停引用它们的监控规则）、`delete_research`（单一事务级联：取消活动规则、
过期待派发事件、取消待补数、作废待派发 outbox、归档该研究所属计划、软删除会话；共享账户/
成交不随研究删除 AC-17）；全部 `run_write` 幂等键 + 归属校验，重复删除/归档返回幂等回执。
`watch_scheduler.schedule_event` 增补 `ObjectArchivedError` 兜底（归档对象不能成为新分析
有效选择，事件过期不再无限重试）。端点：`POST /api/business/accounts/{id}/archive`、
`POST /api/business/plans/{id}/archive`、`DELETE /api/business/sessions/{rid}`（业务级联；
通用 `/api/sessions/{id}` 删除保持原样，UI-10 研究删除应走业务端点）。真 PG 验收见
`tests/pg/test_business_archive.py`（8 项，全套 187 通过，证据见
[环境基线](web-business-data-env-baseline.md) §4.9；本批无新增迁移）。软删除 ≠ 擦除：业务
事实/快照/审计/事件引用一律保留；运行中 worker 让其完成当前 Run。物理删除范围与保留策略属
DATA-14/15。

### DATA-14 备份、安全与文件引用

**需求**：PR-BIZ-06/04；PRD §5.4、§8。

- 每阶段新增表及版本/快照/outbox/事件进入既有备份策略，恢复后核对 Run、文件及产物引用。
- 日志不写完整资金/持仓正文；若采用字段加密，同步覆盖版本/快照，核定密钥管理、备份及轮换。
- 归并存储修复 F01/F07/F15/F17/F18/F19 的相关工作，不另建平行文件迁移任务或轨迹数据库。
- 目录迁移必须包含输入、产物、轨迹、diff/回滚基线、摘要及消息暂存；回退保护切换后新数据。
- 逻辑恢复可在原 PG 实例的独立库与测试目录进行；实例/卷故障使用独立故障环境。
- 恢复/迁移模式默认禁止派发与行情消费；核对数据库备份水位、文件清单和外部调用尝试后，
  显式恢复后台任务，避免回滚后重复付费分析。已有待处理事件按有效期/取消状态重新裁决。

**验收**：恢复后对象/版本/快照/事件/Run/产物关系可核对，缺文件/密钥明确报错；
达到该阶段恢复要求后才能交付，不拖到 D 阶段。覆盖 AC-18。

**当前产物（2026-10-07）**：恢复核对 `server/restore_check.py`：`check_restore()` 一次核对
数据库备份水位（`alembic_version` vs 迁移链 head）、Run 目录清单（inputs/ws/ws-outputs/
spill/run/diff/staging 齐备，非 queued Run 还需轨迹文件）、8 组跨表孤立引用（含刻意无外键的
`InputRequest.watch_event_id`）、外部调用水位（watch_event_runs / budget_runs_created /
run_dispatch_rows / pending_watch_events，供对照备份防回滚后重复付费）、用户 LLM 密钥解密
状态；AC-18「报告不可读时明确标识」——schema 水位先核，分节失败记入 `errors` 返回部分报告
不崩溃；CLI `python -m server.restore_check [runs_root]` 输出 JSON，exit 0/1。恢复/迁移模式
`restore_mode`（默认 False）：`background_tasks_allowed()` 统一闸门使 dispatch/monitor/
scheduler 三循环见模式即停、lifespan 不启动，`POST /api/runs` 手动提交 503，显式关闭后恢复；
待处理监控事件不重播，由调度器按有效期/取消状态重新裁决（既有 DATA-10/11 语义）。审计
detail 仅含对象标识与字段名（资金/持仓正文不进日志与审计，测试锁定）。目录清单与
`config.build_run_paths`/`diff.DiffRecorder` 对齐，不另建平行文件迁移任务；无新增表，
前批 0013–0017 由既有整库备份策略覆盖。真 PG 验收见 `tests/pg/test_restore_check.py`
（12 项，含旧备份缺表的 AC-18 场景；全套 199 通过，证据见
[环境基线](web-business-data-env-baseline.md) §4.10）。

### DATA-15 分阶段联合验收与成本

**需求**：全部关联 PR-*；PRD §10。

- 真 PG 验证并发版本、唯一约束、事务及迁移；可控模型/行情验证真实 worker、调度与文件链路。
- 与 UI-11 执行完整浏览器流程；直接 API 的越权/绕过校验不以页面测试代替。
- 每阶段覆盖提交前后、派发前后、领取后崩溃及恢复；重复监控另验持久布防和冷却。
- 同一组任务比较正确率、总调用、输入/输出及缓存读写、费用和延迟；必要字段正确是成本比较前提。
- 实际供应商协议/行情时效在受控试运行中另验；模拟行情或模型通过不能称生产实时性/计费已通过。
- 记录代码/配置版本、环境批次、测试对象、结果及脱敏证据；不确定 LLM 尝试如实计量。

**验收**：本阶段必需 AC 全通过才可交付；未通过项记录为缺口，相关功能不放行。
不因建表/页面可见就完成，不承诺尚未实测的节省比例。
部署验证方式以[环境准备](web-storage-validation-environment.md)为准。

**当前产物（2026-10-07，server-side DATA 部分）**：成本计量汇总
`server/usage.py::usage_summary_for_runs`（AC-20）：对一组 Run 汇总模型调用、输入/输出/
总量、**缓存读写分列**（不塌缩为单一 "cached"，新旧 usage 别名均识别）、reasoning 与
墙钟延迟；零用量 Run 以 0 值可见不丢弃；聚合真源仍是轨迹文件，`usage_json.status`
区分 complete/partial/unavailable，不确定的 LLM 尝试如实计量（F06 attempt 身份行可对账）。
端到端联合验收 `tests/pg/test_data15_joint.py`：路由提交（PG 快照冻结）→ outbox 领取 →
真实 Orchestrator 派发真实 worker 子进程（用户 LLM 配置真实解密注入 MockLLMServer）→
轨迹/产物/diff 文件链路 → 终态与用量计量 → 快照不变（AC-06）→ 活体生成物通过 DATA-14
恢复核对（AC-18）；另锁定缓存读写分列与零用量可见两项。既有证据映射（领取后崩溃及恢复、
幂等重放、越权/绕过、监控零模型与预算）与登记缺口见
[环境基线](web-business-data-env-baseline.md) §4.11 与
[DATA-15 issue](../../../../.scratch/web-business-repairs/issues/10-data15-joint-acceptance.md)：
UI-11 浏览器完整流程属 UI 任务侧；AC-20 输入正确率比较、真实供应商协议/行情时效实测
需真实凭据的受控试运行；重复规则/冷却/重新布防属 D 阶段。真 PG 全套 **202 passed**
（证据同 §4.11）。

## 6. PRD 验收覆盖与交接

本表覆盖 PRD AC-01—28；UI 与 DATA 分别提供其负责部分的证据，联合验收不互相替代。

| PRD 验收 | 页面任务 | 数据任务 |
|---|---|---|
| AC-01 保存与跨研究恢复 | UI-01、04 | DATA-02—04 |
| AC-02 明确修改与假设拒绝 | UI-05 | DATA-03、08 |
| AC-03 计划/成交/策略分离 | UI-02、03 | DATA-02、03 |
| AC-04 双端版本冲突 | UI-03、04 | DATA-03 |
| AC-05 幂等保存与建 Run | UI-04 | DATA-03、05、06 |
| AC-06 历史快照不变 | UI-06 | DATA-05 |
| AC-07 运行中修改重算 | UI-06 | DATA-05、06 |
| AC-08 持久补数续接 | UI-07 | DATA-07 |
| AC-09 所有者隔离 | UI-11 | DATA-03—05、12 |
| AC-10 压缩后精确输入 | UI-06 | DATA-08 |
| AC-11 穿越与去重 | UI-08 | DATA-09、10 |
| AC-12 初始越线与异常行情 | UI-08 | DATA-10 |
| AC-13 自动排队与串行 | UI-09 | DATA-06、11 |
| AC-14 触发/分析两个时点 | UI-09 | DATA-05、11 |
| AC-15 补读与派发恢复 | UI-09 | DATA-06、10—12 |
| AC-16 预算与监控零模型 | UI-08、09 | DATA-10、11、15 |
| AC-17 删除研究不删共享资料 | UI-10 | DATA-13 |
| AC-18 联合备份恢复 | UI-06、10 | DATA-14 |
| AC-19 窄屏/键盘/切换隔离 | UI-11 | DATA-04 提供一致读取 |
| AC-20 正确率与成本验证 | UI-11 配合流程 | DATA-08、15 |
| AC-21 断线缺口与取消竞争 | UI-08—10 | DATA-10—13 |
| AC-22 历史/附件只作候选 | UI-03、05 | DATA-03 |
| AC-23 保存成功派发失败 | UI-04 | DATA-06 |
| AC-24 自动分析缺资料 | UI-07、09 | DATA-07、08、11 |
| AC-25 成交价疑问澄清 | UI-02、05、07 | DATA-03、07、08 |
| AC-26 未成交与实际成本分离 | UI-02、03 | DATA-02、03、05 |
| AC-27 多入口不可绕过 | UI-02、05、06 | DATA-03、05、08 |
| AC-28 不重复确认与不偷用旧值 | UI-02、05、07 | DATA-03、07、08 |
| AC-29 弹窗时机与规划资金上限 | UI-02、07 | DATA-02、03、07 |
| AC-30 弹窗三项持久化与部分缺失 | UI-02、05、07 | DATA-03、05、07 |

另增加防抖验收：持续越线、阈值往返、冷却中穿越、重启后保留触发资格、分析失败不重置单次规则。
归入 DATA-10/11 与 UI-08/09，不将讨论示例自动升级为固定交易参数。

## 7. 实施顺序与范围边界

1. DATA-00/01 核定环境与契约；UI 可据契约并行开发，真实联调依赖服务端。
2. A 交付 DATA-02—04、12—14 的资料/操作查询基础范围，并通过 UI 资料闭环。
3. B 交付 DATA-05—08 及 DATA-12 补数通知；原子提交、持久派发与恢复须同时可用。
4. C 交付 DATA-09—12 的单次规则及自动分析；基本去重、断线、取消、预算、恢复不能延至 D。
5. D 扩展重复规则/多规则配置、冷却与重新布防，并扩大容量、保留及联合恢复验收。
6. DATA-15 与 UI-11 随每阶段执行；尚未通过的能力不向用户开放。

既有存储修复按实际依赖接入，以当前工单状态为准：2026-10-02 报告 v1.5 为 22 项处置，
F01/F08/F19 等已登记 closed，复用并回归验证，不重复开迁移/归属/就绪建设任务。
F12 的重名上传/暂存补偿、F15 的跨进程任务归属、F20 的模型配置时点仍有剩余项，
分别衔接 DATA-06、DATA-06/11、DATA-05/11。closed 不代表本次新增业务链路已经验收。
与本次链路无关的展示改进不一律设为建表或资料表单开发前置。

发布前逐项冻结：首批资产/行情口径与权限、采样与有效期、重复规则边界/冷却/确认策略、
最大排队延迟、预算/重试上限、保留期/恢复目标与加密选择。由 DATA-01/09/10/11/14
分别收口，UI 展示同一配置；未确定不能静默填成此前讨论的示例数值。

2026-10-08 口径变更（用户裁决，详见 DATA-01）：计划不再保存价格（`plan_price*` 移除，价格真源为
成交记录，Agent 建议价存策略版本）；计划新增 `allocated_capital`（≤ 账户可用资金）与
`target_profit`（期望盈利）；补数请求新增 Agent 主动触发场景。三项为**待实施**变更，
按 A 阶段落地，不推迟到 D；实施前须完成计划字段迁移与准入表更新。

本专项不包含券商接入、自动下单、团队共享、完整交易会计、全量历史聊天回填或邮件短信。
监控是同研究新建 Run 的触发通道，不复活旧 Run，也不维持长期 LLM 会话连接。

## 8. 2026-10-02 回查记录

检查范围是原 PRD、两份任务设计、存储修复当前工单和相关源文件；读取时 HEAD 为
`db9d1191b3c9ade59e4d03df6a721b0f7e6361eb`，结论以当时工作区文件为准，不表示运行服务加载同一版本。
本轮只读核查源码并修订文档，没有重新跑 PG/worker/浏览器或供应商测试，未操作业务数据。

### 8.1 遗漏及已补正归属

| 编号 | 原清单遗漏或不充分之处 | 本版补正 / 任务 |
|---|---|---|
| R01 | 沿用旧存储缺陷状态，可能重复安排已完成整改 | 更新为报告 v1.5 和逐项工单；仅继承相关剩余项，DATA-00/05/06/14 |
| R02 | 未保存草稿与“保存为待澄清记录”混用 | 区分内存草稿和主动提交的持久记录，UI-02、DATA-01/03 |
| R03 | 通知基础全部排在 C，但 B 补数已依赖通知；A 超时恢复缺入口 | DATA-12 基础前移，UI-04/07/09 分期接入 |
| R04 | 写了单事务，但现有 store 方法各自 commit；上传文件不受 DB 回滚覆盖 | 同 Session 仓储、消息关联、附件暂存/发布/补偿，DATA-06 |
| R05 | 幂等只处理当前页面重试，未覆盖刷新丢键和键清理 | 操作查询、最近操作及保留期，UI-04、DATA-03/12 |
| R06 | 补数没有部分回答/版本冲突；自动调度缺数时可能尚无来源 Run | 请求来源支持事件、部分回答与并发改版，UI-07、DATA-07/11 |
| R07 | 真实输入限制缺少用途表与工具值绑定；语义识别被写得过于绝对 | 服务端用途/来源契约、resolver 参数绑定与能力边界，DATA-01/03/08 |
| R08 | 行情模块存在被当成“可直接实时监控”的可能 | 精度、观测/接收时间、盘中能力、停牌/口径变化与限频容量门，DATA-09/10 |
| R09 | 规则改版/暂停对旧排队事件的影响及后台执行身份不明确 | 旧版未启动派发失效策略、重新建基线、持久授权校验，UI-08、DATA-09/11 |
| R10 | 派发重试和已终态分析重算混用，恢复备份可能重复付费 | 按分析代次唯一，新旧 Run 关联，恢复先停派发再核对，DATA-06/11/14 |
| R11 | 常驻程序只有算法任务，没有部署、心跳及旧 worker 处置要求 | DATA-00/06/10 的受管理进程、健康、租约及停止确认 |
| R12 | 模型配置时点、分页/补读切换及验收失败门槛不够明确 | DATA-01/05/11/12/15；未通过的必需用例不放行 |

R01—R12 是对现有任务的补充，不是新增 12 个产品需求；UI 仍为 11 项、DATA 仍为 16 项。
AC-01—28 的映射保留，但已映射不代表完整验收。增加下列工程验收作为相关任务完成条件：

| 用例 | 必须通过的结果 | 归属 |
|---|---|---|
| EAC-01 未保存/主动保存不完整资料后刷新 | 前者不承诺恢复；后者可读且仍不可用于受影响计算 | UI-02、DATA-03 |
| EAC-02 服务端提交成功但客户端丢响应后刷新 | 找回原操作/Run，无重复写入或付费分析 | UI-04、DATA-03/06/12 |
| EAC-03 同名上传、DB 回滚、附件发布中崩溃 | 不覆盖文件；不启动缺文件 Run；遗留可恢复或按清单清理 | DATA-06 |
| EAC-04 自动事件缺数且尚无 Run；回答期间资料改版 | 请求可回答、旧值不覆盖新值；有效回答只续接一次 | UI-07、DATA-07/11 |
| EAC-05 报价无观测时间、细粒度阈值、休市/口径变化 | 不冒充新行情，不因浮点边界或未知口径误触发 | DATA-10 |
| EAC-06 旧规则事件排队时改版/暂停/取消 | 按冻结策略失效，历史可查；旧运行不被静默改写 | UI-08、DATA-09/11/13 |
| EAC-07 重复领取、过期 worker 回报、恢复备份 | 不同时执行同研究，不接受过期回报，不盲目重播付费任务 | DATA-06/11/14 |
| EAC-08 模型排队期间改配置/凭据失效 | 实际模型/配置时点可追溯，预算重新校验，无静默错配 | DATA-05/11 |
| EAC-09 缺资金却由模型传入数字调用计算工具 | 执行门禁拒绝，材料阅读仍可继续 | DATA-03/08 |
| EAC-10 补数/事件分页后立即发生新事件 | 查询到订阅的交接不漏已持久事件；重复可去重 | UI-07/09、DATA-12 |

### 8.2 当前源码依据

| 核验对象 | 观察结果 | 对可行性的意义 |
|---|---|---|
| [Web 包配置](../../../../web/package.json)、既有工作台组件 | Vue 3、Pinia、TypeScript 及现有工作台可用作扩展基础 | 无需替换前端框架；未在本轮运行构建或浏览器 |
| [业务 store](../../../../server/store.py)、[Alembic](../../../../server/alembic/versions/0004_control_records.py) | 既有用户/研究/Run/控制记录，业务投资模型尚未接入；写入函数自行提交 | 可扩展现有库；DATA-02/06 需要真实模型与事务改造 |
| [Run 路由](../../../../server/routes/runs.py) | 现有会话准入与模型快照已接入；新业务输入结构尚未接入 | 不能直接提交新字段就声称快照已生效；F08 不再作为全新待修复功能 |
| [调度器](../../../../server/orchestrator.py) | 会话队列/handles 仍在进程内；恢复仅排除当前 handles | 持久 outbox/跨进程所有权是 B/C 的真实改造点 |
| [Web profile](../../../../server/profile.py)、[worker](../../../../server/worker.py) | 默认 MARKET_TOOL_NAMES 仍为空，未见业务 resolver/业务快照接线 | B 的完整分析依赖 PR-DATA-04，不能仅靠 API 建表完成 |
| [行情适配器](../../../../plugins/market/adapters/fuyao_rest.py)、[报价结构](../../../../plugins/market/ports.py) | snapshot 使用 as_of_ms(payload) or now_ms()，Quote.last_price 为 float | C 前必须核验并补监控观测契约；此处是代码行为，不声称供应商实际一定缺时间戳 |
| [就绪检查](../../../../server/app.py)、[配置](../../../../server/config.py) | 已有 readyz；healthz 已检查 DB 连通；默认运行根在源码树外 | 复用现有整改，不能继续沿用旧“恒定 200/默认 server/runs”结论 |
| [测试夹具](../../../../tests/conftest.py) | 自动设置临时 SQLite 和测试 Run 根 | 常规 pytest 不能代替真实 PG 专项入口 |

当前相关源码检索未见 investment_input、InvestmentContextResolver、watch_rules、dispatch_outbox
或 input_requests 的实现接线。此结论只限已检查的 server/web/src/tests，不证明外部服务不存在。

## 9. 执行可行性与放行条件

**工程上可行，可以进入分阶段实施；尚不能把全部任务视为已具备直接上线条件。**
现有 Web、业务库、worker 和市场适配器提供了可复用基础；主要新增量是业务模型、事务服务、
快照消费与持久调度，难点集中在 B/C 的失败恢复和行情契约。

| 阶段 | 判断 | 开始/交付所需条件 |
|---|---|---|
| DATA-00/01 环境与协议 | 可立即推进只读核定和契约设计 | 刷新当前环境身份，不以历史记录推断部署就绪 |
| A 资料闭环 | 技术可行，适合作为首批实现 | 冻结用途/字段/API、真实 PG 迁移与事务验收；不依赖行情供应商 |
| B 分析闭环 | 可行，改造量较大 | 拆除多次独立 commit，建立 outbox、快照/补数及真实 worker 工具门禁；相关 F12/F15/F20 剩余项收口 |
| C 单次监控 | 有条件可行 | 先证明首批行情的盘中权限、时效、时间来源和容量，再验常驻、预算、串行派发与恢复 |
| D 重复规则 | 状态机可实现，必须在 C 基础上验收 | 参数语义冻结，固定时钟防抖/重启测试与并发取消、容量恢复均通过 |

当前没有代码证据要求更换 PostgreSQL、重做 Agent 内核或另建第二套业务库。
若行情只能提供日频或延迟且不满足规则时效，应限制可选监控能力并说明原因，不能仍标成实时到价分析；
这不会阻塞 A/B，也不能在未经用户决定时自动换供应商。

2026-10-08 更正：上述“下一步最小可执行批次”已在 2026-10-03 至 10-07 按批执行——DATA-00/01
核定与契约冻结、DATA-02—04 资料闭环、DATA-05—08 分析闭环、DATA-09—12 单次监控、DATA-13—15
归档/恢复/联合验收均已实施并提交（逐项落点与证据见各任务“当前产物”与 §10），
“真实资料 → 快照 → queued Run/outbox → worker → 依据回看”的完整 B 场景已由
`tests/pg/test_data15_joint.py` 覆盖。未完成的不是服务端实施，而是 UI-11 浏览器联合验收、
供应商实测、D 阶段与保留策略（见 §10）。

## 10. 执行情况回填（2026-10-08）

本节回填各任务实际落地状态，供后续核对；**不构成放行声明**。依据为各批次在
[环境基线](web-business-data-env-baseline.md) §4.1—4.11 登记的代码落点与真 PG 用例数，
以及工作区提交历史。本轮只读核对，未重跑 PG/worker/浏览器或供应商测试。

| 任务 | 状态 | 证据摘要 |
|---|---|---|
| DATA-00 | 已实施 | 环境台账与 `tests/pg` 隔离入口（§4.1）；**后台受管进程登记仍未建立**（§5） |
| DATA-01 | 已实施 | 契约 v0.1 冻结（[共用数据与操作契约](../design/web-business-data-contract.md)） |
| DATA-02 | 已实施 | `server/store.py` 业务模型 + 迁移 `0005`/`0006`；定向 7 项 |
| DATA-03 | 已实施（聊天写入除外） | `server/business_service.py`、`BusinessOperation` 幂等台账、`routes/business.py`；定向 13+9 项。**聊天命令绑定的写入路径未实现** |
| DATA-04 | 已实施（缺持仓读端点） | `routes/business.py` 账户/计划/关联/成交/版本历史读接口；**无 `positions` 路由** |
| DATA-05 | 已实施 | `server/investment_snapshot.py` + `0007`；快照/重算 13 项 |
| DATA-06 | 已实施 | `server/dispatch_outbox.py`、`server/uploads.py` + `0008`/`0009`；派发/附件/队列 19 项 |
| DATA-07 | 已实施 | `server/input_requests.py` + `0011`；定向 17 项（§4.3） |
| DATA-08 | 已实施 | `server/investment_context.py`、`plugins/tools/investment_context.py`；PG 113、worker/工具 78 |
| DATA-09 | 已实施 | `server/watch_rules.py` + `0013`/`0014`；定向 25 项；仅 `trigger_mode=single` |
| DATA-10 | 已实施（供应商项待核） | `server/watch_eval.py`、`server/monitor.py` + `0015`；定向 18 项；真实行情时效/权限/容量未核 |
| DATA-11 | 已实施 | `server/watch_scheduler.py` + `0016`；定向 10 项；token 级预算与“重新分析 +1 代次”未做 |
| DATA-12 | 已实施 | `server/business_events.py` + `0017`；定向 13 项 |
| DATA-13 | 已实施 | `server/business_archive.py`；定向 8 项；保留期限/物理删除未定义 |
| DATA-14 | 已实施 | `server/restore_check.py`、`restore_mode`；定向 12 项 |
| DATA-15 | 已实施（server 侧） | `server/usage.py::usage_summary_for_runs`、`tests/pg/test_data15_joint.py`；全套 202 passed |

累计 `tests/pg` **202 passed**（§4.11），覆盖 DATA-00 基线至 DATA-15 联合验收；服务端实施最新
提交为 `3e22a77`（DATA-13—15）。所有批次**均未部署 API、未迁移生产库**。

仍未完成 / 未放行：

1. UI 侧：UI-03 持仓/成交登记、UI-05 聊天写入、UI-11 浏览器联合验收（见[页面任务 §7](web-business-ui-tasks.md)）。
2. AC-20 输入正确率与真实费用比较：需真实任务集与真实供应商凭据的受控试运行。
3. 供应商协议/行情时效/盘中权限/轮询容量实测（DATA-10 供应商项）。
4. D 阶段重复规则、冷却与重新布防（C 阶段仅 `trigger_mode=single`）。
5. 业务数据（快照/审计/事件/版本）保留期限与物理删除流程（DATA-14，发布前冻结）。
6. 后台受管 dispatcher/monitor 进程的启动/退出/心跳/健康登记（DATA-00 §5）。
7. 附件分阶段回执与 UI-03/UI-05 对应的前端缺口（见[页面任务 §7](web-business-ui-tasks.md)）。
8. 2026-10-08 口径变更待实施：计划价格字段移除、`allocated_capital`/`target_profit` 新增与
   准入表更新（DATA-02/03/05）、Agent 主动补数触发（DATA-07）、成交价回填重算（DATA-05）。

口径：服务端实施进度按“代码已提交 + 真 PG 用例通过 + 证据入环境基线”记；`complete` 或阶段
放行仍须独立复核与用户具名签认，实施方不自宣完成。

## 11. 执行情况回填（2026-10-16）

本节补齐 §10（2026-10-08 回填）之后的实施事实。**不构成放行声明，也不是验收结论**；
§10 的旧字节不改写，对其的更正以 §11.1 逐条列出。证据来源：工作区提交历史 + 本节登记的本轮实跑命令。

归属口径：下表“归属任务”按提交信息与文件落点**推定**，未逐条复核到任务级验收；判定“已实施”
仍按 §10 末的口径（代码已提交 + 真 PG 用例 + 证据入基线），本轮**未连库重跑**。

### 11.1 对 §10 的更正

| §10 原文 | 更正 |
|---|---|
| 遗留项 8：2026-10-08 口径变更**待实施**（计划价格字段移除、`allocated_capital`/`target_profit` 与准入表更新、Agent 主动补数触发、成交价回填重算） | **已实施**，同日落地：`d05c55b6`、`d441c18b`、`81143b45`（见 §11.2）。§10 写于该批提交之前且未回扫。与[页面任务 §7 第 6 条](web-business-ui-tasks.md)的记载一致 |
| “服务端实施最新提交为 `3e22a77`（DATA-13—15）” | 已推进：最新触及服务端业务代码的提交为 `6bb45fd3`（2026-10-14），见 §11.2 |
| 遗留项 1：UI 侧 UI-03/UI-05/UI-11 | 仍成立，细目与复核见[页面任务 §8](web-business-ui-tasks.md) |
| 遗留项 2—7 | 无新增事实，维持原状 |

### 11.2 提交推进（2026-10-08 之后触及服务端业务链路）

| 提交 | 日期 | 内容 | 归属任务（推定） |
|---|---|---|---|
| `d05c55b6` | 2026-10-08 | Web 计划表单去价格、改规划资金并清理残留 | DATA-02/03（口径变更） |
| `d441c18b` | 2026-10-08 | Agent 主动补数意图通道（方案 A）及落库幂等 | DATA-07 |
| `81143b45` | 2026-10-08 | 成交回填与补数弹窗（前端入口 + 服务端配套） | DATA-05/07 |
| `78727b20` | 2026-10-09 | 新增 `tests/pg/test_input_request_field_scope.py` | DATA-07 |
| `89128f1b` | 2026-10-12 | `server/store.py`：新研究创建时继承用户最近未归档账户 | DATA-02/04 |
| `41573ba1` | 2026-10-12 | 对话结束后补充资料并继续分析的后置路径 | DATA-07 |
| `6bb45fd3` | 2026-10-14 | 补数请求新增 `resolution_reason` | DATA-07 |

同期的纯前端提交（`d91805ee`、`4662bc52`）记在[页面任务 §8](web-business-ui-tasks.md)，不在此重复。
**仍未部署 API、未迁移生产库。**

### 11.3 用例口径刷新（2026-10-16 实测）

| 项 | §10 记录 | 本轮实测 | 说明 |
|---|---|---|---|
| `tests/pg` | 全套 **202 passed**（2026-10-08 运行口径） | `uv run pytest tests/pg --collect-only -q` → **218 tests collected**；`grep -h "def test_"` → 204 | 谓词不同：**collected ≠ passed**，两者不可直接比较。本轮**未连库执行**，passed 口径待重跑刷新；分母增大来自 10-08/10-09 新增的用例文件 |
| 前端单测 | 不在本文范围 | 96 passed（见[页面任务 §8](web-business-ui-tasks.md)） | 仅登记，不构成本文的验收依据 |

### 11.4 本轮复核后仍然成立的声明（非遗漏）

| 声明 | 复核结论（2026-10-16） |
|---|---|
| DATA-04“无 `positions` 路由” | 成立：`server/routes/business.py` 44 个端点中无 `/positions`；成交读为 `GET /trades`、更正为 `POST /trades/{trade_id}/correct` |
| DATA-00“后台受管进程登记未建立” | 成立：`deploy/docker-compose.yml` 仅 `frontend`/`caddy`/`api` 三个服务，无 monitor/scheduler/dispatcher 常驻角色 |
| DATA-11“token 级预算与重新分析 +1 代次未做” | 成立：`server/watch_scheduler.py` 仅使用 `event.generation`，无 +1 代次入口 |
| DATA-10 供应商时效/权限/容量 | 未核对，维持 §10 遗留项 3 |
