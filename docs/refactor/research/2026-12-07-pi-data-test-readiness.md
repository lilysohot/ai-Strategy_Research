# Pi 投研：本地数据与测试就绪事实

日期：2026-12-07（Asia/Shanghai）；监听复核时读取的本机时间为 `22:18:07+08:00`。仓库 HEAD：`501e6176c99b2a6dced71f1d82eb0e32eaf505d2`，结论依据当前工作区源码，不代表部署版本。用途：为本轮 PRD / Spec 提供事实与验证入口，不实现功能、不批准规格。

## 1. 结论与证据等级

1. **已核验：实际 DuckDB 文件已找到**，位于 `/home/administrator/data/ashare/market.duckdb`；旁侧项目 `/home/administrator/ashare-data` 有指数采集、独立指数 schema 和冻结实验资料。仅验证了文件元数据、源码、报告及归档哈希，未打开数据库，不能声称当前库中指数覆盖或质量已通过。
2. **已核验：FrontierAgent 当前工具链尚未完成指数接入**。`XSHG.000001` 不走完整代码直通分支；`000001.SH` 虽能直通解析，却仍进入股票端点；监控源拒绝该指数。`1A0001` 与指数专用端点目前是用户提供的供应商核验输入，不能视为已有代码映射。
3. **已核验：PG / Redis 集成测试入口与前端先例存在；当前隔离资源未证明就绪**。PG guard 有库名保护，但夹具会迁移、清表；Redis 监控夹具固定使用 `56379/0`，本次未观察到该端口监听。运行中的其他 PG / Redis 容器不能自动当作测试资源。
4. **未核验：Pi 新闭环、真实指数工具输出、当前数据库 schema/行数/权限、部署恢复行为及研究增益**。本轮业务测试执行数为零。

本文标签含义：

| 标签 | 可以声称 | 不可以声称 |
| --- | --- | --- |
| 已核验·源码 | 本轮读取的实现、测试断言与限制确实存在 | 测试通过、部署已加载该代码 |
| 已核验·本机观测 | 当时文件/端口/容器记录或归档哈希 | 数据内容、服务健康、权限隔离已通过 |
| 用户提供 | 需求记录明确归档的用户结论 | 本轮独立复测通过 |
| 既有文档记录 | 本轮确认报告有该记载 | 历史结果仍适用于当前库或部署 |
| 未核验 | 尚未取得本轮直接证据 | 将 unknown 写成 absent |

已先读 `AGENTS.md`、`docs/agents/domain.md`、`CONTEXT.md`、相关 ADR 及指定需求/兼容性文档。遵循 research 技能的一手来源与单篇引用笔记要求；本会话无可用后台子代理工具，由当前代理完成核查。唯一主动写入为本文，保留其他代理及用户现有修改。未读取 `.env` 或运行配置密钥，未连接业务 PG、Redis 或 DuckDB，未调用行情供应商，未执行 pytest / 前端测试 / 迁移 / 清理 / 安装 / 服务启动。

## 2. 需求与架构状态不能混为事实

- **用户提供的需求**：DuckDB 存完整行情与回测输入；PG 存 Run、账户快照、结果、确认及版本引用；Redis 保留监控与通知职责，不要求完整行情复制进 PG。已有 DuckDB 数据的陈述不得被仓库检索否定。[原始需求:83–95](../raw/2026-12-07-pi-research-requirements.md#L83)
- **最新验收要求**：员工可见行为与服务公开接口为主要边界，使用既有 Docker PG / Redis 的隔离资源；首切片优先员工手动研究。不能把旧候选的“先固定回放”顺序当成最新批准的产品切片。[原始需求:169–177](../raw/2026-12-07-pi-research-requirements.md#L169)、[兼容性评估的旧建议:183–192](../prd/compatibility-assessment.md#L183)
- ADR-0001 仍是 **proposed**，只记录数据职责方向，未成为已完成技术评估的 accepted 决定；本文发现外部文件，不改变该状态。[ADR:3–9](../adr/0001-research-data-authority.md#L3)
- 工程闭环与研究增益分开验收；现有测试和历史实验均不能替代新判断的效果评价。[原始需求:153–157](../raw/2026-12-07-pi-research-requirements.md#L153)

## 3. 指数标识、工具与时间链

### 3.1 用户提供的供应商映射

| 含义 | 用户提供值 | 本轮状态 |
| --- | --- | --- |
| 原始指数标识 | `XSHG.000001` | 已确认需求记录；旁侧项目源码也定义为上证指数 |
| 规范标识 | `000001.SH` | 用户提供；当前解析器接受该格式，未确认资产类型 |
| 资产类型 | `a-share-index` | 用户提供；当前默认解析偏好仍为 `a-share` |
| Provider ticker | `1A0001` | 用户提供；未独立请求供应商验证 |
| 快照 / 历史端点 | `/api/a-share-index/prices/snapshot` / `/api/a-share-index/prices/historical` | 用户提供；现有适配器没有按此路由 |

来源：[原始需求:161–167](../raw/2026-12-07-pi-research-requirements.md#L161)、[用户抽检归档:188–204](2026-12-07-pi-research-adversarial-review.md#L188)。归档记录“近一年 242 条日线、无重复且有序、OHLC/量额无空值、与日历及快照一致”，是**用户提供的那次 Fuyao 样本结论**；不是本轮抽检，也不是当前实时行情或本地 Sina DuckDB 数据的质量结论。不能仅做字符串替换，更不能把 `1A0001` 无条件塞进要求 `thscode` 的请求字段。

### 3.2 当前代码可证明的断点

| 环节 | 已核验·源码事实 | 对 Spec 的约束 / 缺口 |
| --- | --- | --- |
| Agent 工具注册 | `market_resolve/quote/history/index_activity/financials` 已在 allowlist 中。[工具注册:107–111](../../../plugins/tools/__init__.py#L107) | 工具名称存在不代表指数能力已实现 |
| 解析 | 正则只接受六位数字加交易所后缀；完整代码直接返回，不查资产类型。`XSHG.000001` 会走供应商 search；默认偏好 `a-share`。[service.py:36–40](../../../plugins/market/service.py#L36)、[103–145](../../../plugins/market/service.py#L103) | 不能声称原始标识必然查不到，但代码没有显式映射；`000001.SH` 直通不证明指数身份；同数字的 `000001.SZ` 等必须隔离 |
| 身份传递 | 搜索候选含 `ticker/asset_type`，但 `resolve_or_error` 最终只返回 `thscode`。[候选字段:75–82](../../../plugins/market/service.py#L75)、[factory.py:69–83](../../../plugins/market/factory.py#L69) | 需要明确资产身份与 Provider 标识如何进入后续路由 |
| 快照 / 历史 | 常量固定为股票 `/api/a-share/...`；快照传 `thscodes`，历史传 `thscode`。[fuyao_rest.py:31–35](../../../plugins/market/adapters/fuyao_rest.py#L31)、[88–101](../../../plugins/market/adapters/fuyao_rest.py#L88)、[143–174](../../../plugins/market/adapters/fuyao_rest.py#L143) | 当前传入指数规范代码仍走股票路径，不能只修正解析正则 |
| 服务装配 | 工厂只装配 `MarketTransport → FuyaoRestAdapter → MarketService`。[factory.py:86–103](../../../plugins/market/factory.py#L86) | 所检查的 FrontierAgent `plugins/server/config/scripts` 代码未发现 DuckDB 接入；外部库存在与工具已接通是两个结论 |
| 监控 | `HttpPriceSource` 仅接受 CN/CNY、last 类价格及 `6xxxxx.SH` / `[03]xxxxx.SZ`，故 `000001.SH` 被拒绝；请求仍是股票快照。它还检查返回代码唯一、Decimal 价格及可信时间。[monitor_source.py:27–72](../../../server/monitor_source.py#L27) | 指数适配须保持标的、价格与时间检查，不仅放宽白名单 |
| 时间 | 通用适配 `as_of_ms` 只接受数值 `data.timestamp`，快照缺时间会回退本机时钟；历史读取数值 `date_ms`。[base.py:30–45](../../../plugins/market/adapters/base.py#L30)、[fuyao_rest.py:97–101](../../../plugins/market/adapters/fuyao_rest.py#L97)、[163–174](../../../plugins/market/adapters/fuyao_rest.py#L163) | 必须验证指数真实字段与时间单位；接收时点不能冒充报价时点。监控源另有保守实现，不会采用这个本机兜底 |
| 日线完整性 / 回放 | `local_date` 只识别 `.SH/.SZ/.BJ`；仅早于今天的日期被标为 closed，当日仍 provisional。工具历史窗口来自 `time.time()`。[temporal.py:8–39](../../../plugins/market/temporal.py#L8)、[market_history.py:75–95](../../../plugins/tools/market_history.py#L75)、[market_index_activity.py:82–108](../../../plugins/tools/market_index_activity.py#L82) | 映射应早于日期处理；收盘确认、交易日历、周线和固定研究时点仍需验证，不随标识修复自动解决 |

现有指数工具测试把解析结果强制设为 `000001.SH`，同时替换服务与日线标注，故它不能证明映射、真实指数端点或 DuckDB 贯通。[test_market_index_activity.py:62–89](../../../tests/test_market_index_activity.py#L62)

## 4. DuckDB 实际位置与两条独立数据证据链

### 4.1 本机观测 O1：文件存在

本轮通过有限路径枚举、`stat`、`readlink -f` 核验：

| 对象 | 观测值 | 证据边界 |
| --- | --- | --- |
| 主文件 | `/home/administrator/data/ashare/market.duckdb`；regular file；7,119,581,184 bytes | 没有打开文件执行 SQL |
| 修改时间 | `2026-12-07 17:09:14.846364484 +0800` | 文件 mtime 不是行情最新日期、发布日期或数据版本 |
| 解析后路径 | `/home/administrator/data/ashare/market.duckdb` | 不证明挂载 UUID、底层盘或读写锁状态已验收 |
| 旁侧源码 | `/home/administrator/ashare-data` | 独立项目，未修改；不是 FrontierAgent 工具实现 |

路径与该项目 [README:5–14](/home/administrator/ashare-data/README.md:5) 一致；README 还记载 Windows 数据盘 `E:\WSLData\ashare.vhdx`，该 Windows 映射本轮未独立验证。检索范围为 `/home/administrator` 下有限深度文件名与已发现项目；`data/ashare/lost+found` 返回权限拒绝。未扫描整机所有磁盘/容器卷；未发现其他连接不能证明其他数据不存在。

### 4.2 已核验·外部源码，不等于当前库 schema 已核验

- [store.py:52–82](/home/administrator/ashare-data/src/ashare_data/store.py:52) 使用 `root / market.duckdb`，支持 `read_only`，进入时先做存储 guard，再取 `.access.lock` 的非阻塞共享/排他锁。**不要为了查看状态直接运行该项目 CLI**：本轮没有调用任何会进入 Store 的程序，也未确认当前锁占用。
- [index_data.py:20–25](/home/administrator/ashare-data/src/ashare_data/index_data.py:20) 定义 `XSHG.000001` 为上证指数；[sina_index_worker.py:45–51](/home/administrator/ashare-data/src/ashare_data/sina_index_worker.py:45) 将它转换为新浪 `sh000001`，调用 `index_zh_daily_sina`。这是 **Sina 路由，不是 Fuyao 的 `1A0001` 路由**。
- [schema.py:327–374](/home/administrator/ashare-data/src/ashare_data/schema.py:327) 定义 V7 的 `index_observations`、修订与来源选择记录、`index_daily_bars` 和 `index_coverage`；含 source、batch、observed_at、交易日与价格单位等字段。源码有这些定义不能证明当前文件已应用 V7 或已入库该指数。
- [index_data.py:110–146](/home/administrator/ashare-data/src/ashare_data/index_data.py:110) 明确价格单位为指数点、成交量单位 `upstream_unverified`、成交额不可得；[README:592–598](/home/administrator/ashare-data/README.md:592) 说明成交额缺失保留 NULL。不能用用户提供的 Fuyao“量额无空值”结论替换此来源合同，也不能将 NULL 补成零。

### 4.3 既有冻结实验及本轮哈希核验 O2

旁侧项目 [2026-11-23 实验协议:11–20](/home/administrator/ashare-data/reports/daily-pilot/20261123-sse-index-anomaly-validation-v1/protocol.md:11) 记载：`XSHG.000001`、Sina 来源、30 个交易日窗口 `2026-10-08—2026-11-18`、来源获取时间 `2026-11-19T03:48:37.502451+00:00`，当时未导入生产库，使用独立冻结文件；缺成交额且成交量单位未验证。

报告 [conclusion.md:7–26](/home/administrator/ashare-data/reports/daily-pilot/20261123-sse-index-anomaly-validation-v1/conclusion.md:7) 记载该实验 pass 和历史工程回归通过；这是**既有报告记录，非本轮测试结果，也不证明 12 月当前库状态**。其任务是固定规则的走势/异动解释，不能充当 Pi 三策略回测或预测增益证据。

本轮用文件 SHA-256 与 [manifest.json:1](/home/administrator/ashare-data/reports/daily-pilot/20261123-sse-index-30d-anomaly-v1/manifest.json:1) 比对，以下三项均一致，根目录为 `/home/administrator/ashare-data/reports/daily-pilot/20261123-sse-index-30d-anomaly-v1/`：

| 文件 | SHA-256（本轮重算） |
| --- | --- |
| evidence.json | `10ecd099c1d4a9fa9818e615a5a751b734bf9aab3470ee953fcbf43eff5c6421` |
| experiment.json | `ff33e98a37bb3507bf8d3093729143cc87e233fda7e0b886fcf20e4bdc50171e` |
| facts.json | `88cb38549a68d8b526086f178cf531732c8f5863b9cee605fecd5ca9759cae58` |

此核验只证明这些文件与现有 manifest 一致，未重算数据质量/策略结果，未认证 manifest 本身。可作为后续固定回放的候选输入，不能默认为当前行情。旧仓库计划中“SDK 自带 marketdb/DuckDB”的描述也只是方案资料，不证明该 SDK 缓存就是已发现的 ashare 文件。[旧市场方案:172、205](../../legacy/data/plan/ths-market-data.md#L172)

## 5. PG / Redis 测试入口与安全 guard

### 5.1 PostgreSQL

| 入口 / guard | 已核验·源码行为 | 使用边界 |
| --- | --- | --- |
| 常规 `tests/` | 默认每例切临时 SQLite 与 runs_root；禁用后台监控/自动研究/Super-link；将 runs_root 导出给子进程。[tests/conftest.py:60–113](../../../tests/conftest.py#L60) | 不能据此验收 PG NUMERIC、并发和事务语义；也不是通用网络隔离沙箱 |
| `tests/pg/` | `_entry_dsn` 要求 `PG_INTEGRATION=1`、PostgreSQL DSN、库名匹配 `PG_BUSINESS_TEST_DB`；拒绝 `apodex/postgres/template0/template1`；库名须 `_test` 结尾或 `test_` 开头。[PG conftest:40–100](../../../tests/pg/conftest.py#L40) | “登记”是环境变量声明，不能独立证明角色权限、实例归属或库内没有业务数据；未启用通过 fixture skip，不应解读为模块完全不导入 |
| PG 替换夹具 | 不回退 SQLite；保留临时 runs_root 与后台禁用。[PG conftest:103–137](../../../tests/pg/conftest.py#L103) | 该处只检查 `cfg.database_url` 的 PostgreSQL 前缀，未再次比对完整 DSN 与已校验值；后续应核对缓存配置和父子进程实际目标一致 |
| 写入副作用 | `pg_migrated` 执行 Alembic upgrade head；`pg_clean` 对 public 下除两个迁移版本表外的表执行 TRUNCATE RESTART IDENTITY CASCADE。[PG conftest:192–240](../../../tests/pg/conftest.py#L192) | 基线测试也不是只读探测；必须先确认可清空的专用库，不能试跑来“检测是否安全” |
| 编排与模型 | 默认 StubOrchestrator 不启动 worker；根夹具设 `FRONTIER_LLM_LOCAL_ONLY=1`。[PG conftest:140–184](../../../tests/pg/conftest.py#L140)、[根夹具:116–127](../../../tests/conftest.py#L116) | 个别联合测试显式换回真实 worker；该开关防真实 LLM 外呼，不自动封锁所有行情/OCR/其他网络路径 |

既有环境台账曾在 2026-10-02 登记同一 `pg:5432` 实例中的 `apodex_biz_test` / `biz_test`，记录权限限制与历史测试结果。[环境基线:106–119](../../legacy/web/plan/web-business-data-env-baseline.md#L106) **本轮没有连接数据库确认它们仍存在、权限仍正确或迁移到 head。** 后续不能直接复用旧密码、历史端口或台账里的 passed 数当作当前验收。

### 5.2 Redis

- 监控真实流夹具固定 `redis://127.0.0.1:56379/0`，每例使用 `test:monitor:<uuid>` 前缀，仅删除该例 quotes/triggers 键；测试还会删除该例 trigger stream 模拟丢失。[test_monitor_pipeline.py:23–35](../../../tests/pg/test_monitor_pipeline.py#L23)、[83–115](../../../tests/pg/test_monitor_pipeline.py#L83)
- Super-link 先例通过 `SUPER_LINK_TEST_REDIS_URL` 显式指定地址，缺省跳过，另用 `test:super-link:<uuid>` 命名空间，结束删除自己的 stream。[test_super_link.py:100–113](../../../tests/pg/test_super_link.py#L100)
- **guard 限制**：上述 Redis 夹具均未验证实例归属/凭据权限；固定非默认端口或随机前缀不等于确认实例专用。监控夹具没有同等级的受保护目标拒绝规则。不能把本机 `6379` 或 `16379` 改填进去就视为安全。
- 在本轮检查的 `tests/scripts/web/tests` 源文件中未找到 FLUSHDB/FLUSHALL 调用；这是有界检索结果，不是全系统保证。本轮未发送 Redis 命令。
- 现有传输发的是持久 `MonitorMessage.id`，消费者解析 UUID 后回 PG 读取正文；任意事件 JSON 不会自动成为研究。[monitor_pipeline.py:284–344](../../../server/monitor_pipeline.py#L284) 后续可控事件必须通过约定的服务边界先形成有效持久消息，不能把直接 XADD 任意 JSON 当作新业务验收。

### 5.3 本机观测 O3：服务名与端口

仅执行 `docker ps --format '{{.Names}}\t{{.Ports}}'` 和只读监听列表，未 inspect 环境、未 exec 进入容器、未访问数据库：

| 运行容器 | 显示的宿主端口 |
| --- | --- |
| pg | `0.0.0.0:5432`、`[::]:5432` → 5432 |
| frontier-monitor-redis | `127.0.0.1:6379` → 6379 |
| image_system_postgres | `127.0.0.1:15432` → 5432 |
| image_system_redis | `127.0.0.1:16379` → 6379 |
| image_system_minio | `127.0.0.1:9000–9001` |

`ss -ltnH sport = :56379` 返回空；当时未发现此测试监听。完整监听表另有 `127.0.0.1:55432`，未确认进程/数据库身份，不推断为可用测试 PG。Docker 列表不展示同一 PG 实例里的数据库，因此不能推断 `apodex_biz_test` 不存在；容器运行也不证明服务可连接、健康或隔离。其他项目服务不在本任务测试资源范围内。

## 6. 可复用测试先例及其证明边界

以下均为**本轮已阅读的测试实现，未执行**。优先复用公开契约与员工可见断言，不复制旧产品约束。

| 先例 | 可复用内容 | 不能据此认定 |
| --- | --- | --- |
| [test_business_routes.py:44–157](../../../tests/pg/test_business_routes.py#L44) | httpx ASGITransport 调真实 app 路由与 PG：回执、幂等键、重复请求、409 版本冲突、跨员工 404 | ASGI 进程内测试不是部署网络/浏览器验收；seed 用户和数据直接写库，并非全程黑盒 |
| [test_run_snapshot.py:124–166](../../../tests/pg/test_run_snapshot.py#L124)、[390–429](../../../tests/pg/test_run_snapshot.py#L390) | HTTP 提交及查询、快照不变、同键同 Run、其他员工不可读取 | 旧测试在“提交时”冻结；新 Run 开始时固定输入需新的排队时序验收；旧计划必填不得照搬 |
| [test_watch_scheduler.py:222](../../../tests/pg/test_watch_scheduler.py#L222)、[532–546](../../../tests/pg/test_watch_scheduler.py#L532) | 事件幂等与查询归属 | 大部分调度直接调内部服务，不能单独替代新公开 API 验收 |
| [test_monitor_pipeline.py:83–123](../../../tests/pg/test_monitor_pipeline.py#L83) | 真实 PG + Redis，提交后重复消费、stream 丢失后重投、调度两次只建一 Run | Source 为合成行情，worker 为桩；删除 stream 不是实际 Redis 断连/重启，也不是新“恢复批次关联复核”已实现 |
| [test_monitor_longterm.py:14–59](../../../tests/pg/test_monitor_longterm.py#L14) | 在 PG 重用行为用例并测并发容量、重复采集只产生一信号 | 不依赖真实 Redis/行情；旧浏览器在线、离线队列语义需按新需求重新判断 |
| [test_data15_joint.py:100–170](../../../tests/pg/test_data15_joint.py#L100) | 显式恢复真实 Orchestrator，HTTP → outbox → worker → loopback MockLLM → 终态/用量 | 当前是旧 Frontier worker，不是 Pi；它会启动子进程/本地 mock，不能在本轮运行 |
| [test_market_adapter.py:35–151](../../../tests/test_market_adapter.py#L35)、[test_market_service.py:82–159](../../../tests/test_market_service.py#L82)、[test_monitor_source.py:11–53](../../../tests/test_monitor_source.py#L11) | MockTransport / MockAdapter 的参数、消歧、字段、Decimal 与时间校验 | 是离线契约先例，不能证明供应商当前返回或数据覆盖 |

### 前端

- [web/package.json:7–15](../../../web/package.json#L7)：已有 `npm test`（Node 原生测试 + TypeScript strip-types），Node 要求 `>=22.6.0`；另有 typecheck/build。[package.json:25–31](../../../web/package.json#L25) 有 Playwright 开发依赖。这是声明，不是本机依赖可用/已跑通的证据。
- [runSubmission.test.ts:5–24](../../../web/src/utils/runSubmission.test.ts#L5) 覆盖 JSON / multipart 的模式与研究归属；[runStatus.test.ts:6–18](../../../web/src/utils/runStatus.test.ts#L6) 覆盖终态权威与旧响应不能复活任务。适合扩展新入口载荷与状态呈现。
- [monitor.test.ts:6–42](../../../web/src/utils/monitor.test.ts#L6) 同时含可复用的 crossing 标签断言和**旧账户+资本计划要求**；后一部分不能成为新“无账户仍可一般指数研究”的验收标准。
- [web/tests/queued-stop.cjs:18–69](../../../web/tests/queued-stop.cjs#L18) 使用真实浏览器/组件与拦截的 HTTP：停止、409 兼容、503 失败仍显示排队、SSE 静默后状态恢复、切换研究的迟到响应。它证明的目标是页面行为，后端是 mock。
- [web/tests/monitor-real.cjs:7–20](../../../web/tests/monitor-real.cjs#L7)、[42–84](../../../web/tests/monitor-real.cjs#L42) 是真实 API 浏览器先例：创建/暂停/恢复/修改/取消监控及会话隔离。脚本会启动 Vite、创建测试资料并写截图；URL 可配置但脚本自身不证明 API 背后数据库隔离，不能运行来“试探环境”。
- `npm test` 的匹配范围是 `src/**/*.test.ts`，**不包含** `web/tests/*.cjs`；前端单测、typecheck/build、浏览器 mock 和真实 API 浏览器验收须分别记录，不能用一次 npm test 代称全部通过。[package.json:7–12](../../../web/package.json#L7)

## 7. 后续最小验证顺序（未执行，不是本轮操作授权）

1. **先登记可验证输入与隔离资源。** 延续员工手动研究优先，冻结测试需求/验收编号；记录 PG 专用库与受限角色、有效配置和父子进程一致性、独立 Run/产物根、Redis 专用目标与唯一命名空间。当前只确认容器和端口；补证前不运行 PG 基线，因为它同样会迁移和清表。不把 6379 当 56379 的自动替代，不使用 FLUSHDB/FLUSHALL。
2. **固定一份数据证据。** 在后续明确允许的数据核验范围内确认 DuckDB schema 版本、指数实际覆盖、来源/单位/空值、交易日与版本引用；优先登记已存在冻结材料或受控不可变导出，明确与活动采集的锁关系。记录内容哈希、获取时间、数据截止日；不要仅保存可覆盖的 market.duckdb 路径或 mtime。Sina 与 Fuyao 分来源验收。
3. **先验证标识和离线端点契约。** `XSHG.000001` 与 `000001.SH` 指向同一指数，保留资产类型及 Provider ticker；同数字其他市场/股票不混入；指数快照/历史走专用接口，既有股票仍走原路径。固定时间样本覆盖缺时点、错误单位、未来时点、当日收盘、日/周线和历史回放。复用 MockTransport，但不把 mock 成功写成供应商成功。
4. **隔离 PG 的最小公开接口切片。** 先核对目标与迁移，再验证员工手动研究的启停前提、同请求去重、跨员工不可见、排队到实际开始时冻结策略/行情/可选账户、停止与失败不发布完整结果。复用 ASGI 路由先例与桩执行器；旧计划必填、提交冻结和浏览器在线约束不能移植为新规则。
5. **隔离 Redis + PG 的真实投递。** 通过约定服务入口形成持久消息，再验证投递/重复消费/提交与 ACK 顺序、任务合并和去重。随后单独安排受控断连恢复及“数据补齐关联复核”；删除一条测试 stream 通过不等于恢复批次语义通过。
6. **Pi 与员工页面闭环。** 先用受控 Pi 执行适配/loopback 模型验证轨迹与结果契约，再运行隔离 API 上的浏览器手动研究、停止、结果/数据时间展示、采纳历史及所有者隔离；分别记录单测、真实接口、真实浏览器的证据。最后另行验证真实供应商指数时间语义和新鲜度。工程验收通过后，研究增益继续按配对数据、固定版本和事先确定的评价规则单独评价。

上述顺序用于把候选 Spec 变成可验证切片；没有暗中批准新的服务安装/启动、数据库连接、迁移或测试执行。仍未核验的事实应在 PRD / Spec 标注为技术前置条件，不写成“本地数据或集成测试已经就绪”。
