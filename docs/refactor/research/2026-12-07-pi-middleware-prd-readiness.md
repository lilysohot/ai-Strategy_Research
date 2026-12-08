# Pi PRD：中间件事实与就绪边界

2026-12-07；基线 HEAD `501e6176c99b2a6dced71f1d82eb0e32eaf505d2`，以当前工作区源码为准。沿用 research 的 primary-source 方法，仅静态阅读部署、启动、迁移、测试代码及一次 `docker ps`。未读取 `.env`、展开秘密配置、连接业务 PG/Redis、运行测试、启动或修改服务；本轮唯一写入为本文。此前数据研究见[数据与测试笔记](2026-12-07-pi-data-test-readiness.md)。

**结论：已有 PG 业务持久化、Redis 投递及隔离测试基础，可以进入 PRD 的复用分析；当前部署配置、持久卷、备份恢复和测试资源尚未验收，不能写成“Pi 中间件已就绪”。** 以下明确区分本机观测、源码事实、既有运维文档与待核验项。

## 1. 当前容器与产品用途

| 本轮 `docker ps` 观测 | 产品用途依据与限制 |
| --- | --- |
| `pg`：宿主 `5432`，绑定 IPv4/IPv6 全地址 | 部署文档记载同实例内 `apodex` 为业务库、`postgres` 为语料库；源码分别使用两套连接入口。**用途为文档/代码证据，未连接确认当前库内容或角色权限**。[部署说明:121–135](../../../deploy/README.md#L121) |
| `frontier-monitor-redis`：`127.0.0.1:6379` | 名称与监控用途相符；仓库确有 Redis Streams 监控实现，但仅凭名称/端口不能证明容器由所读 compose 创建或正在被该代码使用。[监控代码:1–5](../../../server/monitor_pipeline.py#L1) |
| `image_system_postgres`：`15432`；`image_system_redis`：`16379`；`image_system_minio`：`9000–9001`，均 loopback | 仅确认这些容器在运行；本仓库依据不足以确认其产品归属，不列作 Pi 可复用测试资源。 |

本轮 Docker 列表没有显示 `56379` 的 Redis 映射，也没有 API/monitor 容器；这不证明宿主进程不存在或测试库不存在。本轮未检查宿主监听；前一笔记的监听结果只是前次观测。

**compose 的范围不能混用：** 根 `compose.yaml` 定义 agent/eval 和运行目录卷，不定义 PG/Redis；`deploy/docker-compose.yml` 定义 Web/API，连接外部 PG；`docker/docker-compose.yml` 定义名为 `corpus-db` 的语料隔离目标，并注明与原 `pg:5432` 并存，端口变量默认值为 **543（不是 5432）**。不能将它当作当前 `pg` 容器的部署凭证或业务测试库入口。[根 compose:1、43、79](../../../compose.yaml#L1)、[Web compose:65–114](../../../deploy/docker-compose.yml#L65)、[语料 compose:10–28](../../../docker/docker-compose.yml#L10)

## 2. 连接配置与启动职责

仅记录变量名和代码声明，不记录有效连接串或秘密值。

| 用途 | 变量名 / 装配来源 | 一手依据 |
| --- | --- | --- |
| 业务 PG | `SERVER_DATABASE_URL`；容器 compose 从 `SERVER_DATABASE_URL_DOCKER` 覆盖 | [Web compose:84–88](../../../deploy/docker-compose.yml#L84)、[monitor compose:39](../../../deploy/docker-compose.monitor.yml#L39) |
| 语料 PG | `CORPUS_DSN`；容器来源 `CORPUS_DSN_DOCKER`；组件式后备 `CORPUS_DB_HOST/PORT/NAME/USER/PASSWORD` | [Web compose:80–83](../../../deploy/docker-compose.yml#L80)、[CorpusService:354–384](../../../plugins/corpus/service.py#L354) |
| 语料隔离容器初始化 | `CORPUS_DB_NAME/USER/PASSWORD` 映射到 `POSTGRES_DB/USER/PASSWORD`；发布端口 `CORPUS_DB_ISOLATED_PORT` | [语料 compose:15–23](../../../docker/docker-compose.yml#L15) |
| 监控 Redis | `SERVER_MONITOR_REDIS_URL`、`SERVER_MONITOR_STREAM_PREFIX`；compose 地址使用服务名 `monitor-redis` | [config.py:145–165](../../../server/config.py#L145)、[monitor compose:3–9](../../../deploy/docker-compose.monitor.yml#L3) |
| 可选 Super-link Redis | `SERVER_SUPER_LINK_REDIS_URL`、`SERVER_SUPER_LINK_NAMESPACE`、`SERVER_SUPER_LINK_EVENT_ENV` | [config.py:76–89](../../../server/config.py#L76) |
| 后台与存储 | `SERVER_MONITOR_ENABLED`、`SERVER_MONITOR_STREAMS_ENABLED`、`SERVER_AUTO_ENABLED`；`SERVER_RUNS_ROOT`、`SERVER_RESTORE_MODE` | [monitor compose:38–48](../../../deploy/docker-compose.monitor.yml#L38)、[config.py:179](../../../server/config.py#L179) |

`ServerConfig` 使用 `SERVER_` 前缀，源码声明读取仓库 `.env`；默认业务库仍为 SQLite，不能据默认值推断本机部署。[config.py:59–61](../../../server/config.py#L59)、[193](../../../server/config.py#L193) 容器内 localhost 指容器自身；monitor overlay 只显式覆盖监控 Redis URL，**没有替 Super-link 覆盖 Redis URL**，启用后者时须单独核对网络目标。共享服务开关也不是已确认需求中的“员工个人 Pi/自动研究开关”。

## 3. 迁移、启动与持久化

- **业务迁移**：`server/alembic.ini → server/alembic/env.py → server/alembic/versions/`，URL 优先来自运行配置；源码迁移链末端为 `0025_session_cash_link`。Docker 镜像 CMD 调 `entrypoint.web.sh`，先 Alembic upgrade head，成功才启动 API；非零迁移阻断启动。**这是代码行为，未查询部署库版本。** [env.py:24–29、49–58](../../../server/alembic/env.py#L24)、[0025:6–7](../../../server/alembic/versions/0025_session_cash_link.py#L6)、[Dockerfile:62–69](../../../deploy/Dockerfile.web#L62)、[启动脚本:16–28](../../../deploy/entrypoint.web.sh#L16)
- **两种启动路径**：systemd API 模板明确将迁移留作独立发布步骤；monitor compose 用 `command` 替换镜像 CMD，直接运行 `server.monitor_worker`，等待 API/Redis healthcheck；worker 自己检查 schema/storage 后才工作，并不执行迁移。非 Streams 模式则由 API lifespan 启动旧监控/调度循环。[API unit:1–17](../../../deploy/frontier-api.service.example#L1)、[monitor compose:27–37](../../../deploy/docker-compose.monitor.yml#L27)、[worker:43–84](../../../server/monitor_worker.py#L43)、[app.py:108–135](../../../server/app.py#L108)
- **可选 Super-link 独立迁移**：使用 `server/super_link/alembic.ini`、同业务 URL、独立版本表 `super_link_alembic_version`，链末端 `sl_0010_correction_resume`；普通 Web 启动脚本只调用主迁移，不会顺带升级它。[可选 env:15–30](../../../server/super_link/alembic/env.py#L15)、[sl_0010:12–13](../../../server/super_link/alembic/versions/sl_0010_correction_resume.py#L12)
- **语料初始化不是业务 Alembic**：`docker/initdb` 只在新数据卷首次初始化执行扩展及语料表；既有库不会因为重启重跑。不要用语料容器初始化代替业务 schema 升级。[00-extensions.sql:1–18](../../../docker/initdb/00-extensions.sql#L1)、[01-schema.sql:1–10](../../../docker/initdb/01-schema.sql#L1)
- **声明的持久化**：语料 compose 的 `pgdata` 挂 `/var/lib/postgresql`；Web 的 `agent_data` 挂 `/var/lib/frontier-agent/web`，保存 Run 文件；monitor Redis 声明 `monitor_redis_data:/data`、AOF、每秒 fsync、128 MB、noeviction。当前 `pg`/`frontier-monitor-redis` 的实际挂载、启动参数、容量及恢复效果均未核验。[语料 compose:24–36](../../../docker/docker-compose.yml#L24)、[Web compose:91–114](../../../deploy/docker-compose.yml#L91)、[monitor compose:11–22](../../../deploy/docker-compose.monitor.yml#L11)
- **备份/迁移脚本限制**：`scripts/web_backup.py` 做 PG dump、目录可写检查、`pg_restore --list`、哈希清单及保留清理；能列出备份内容不证明实际恢复、Run 文件或 Redis 已联合恢复。`migrate_sqlite_to_pg.py` 是旧 SQLite 数据复制脚本，会写目标 PG、临时设置 replication role、逐表提交，并非新 Pi schema 迁移或无副作用就绪检查。[备份:4–24](../../../scripts/web_backup.py#L4)、[数据复制:188–223](../../../scripts/migrate_sqlite_to_pg.py#L188)

两项应登记到发布核查：启动脚本第 20 行会输出完整 `SERVER_DATABASE_URL`，存在凭据进入日志的路径，本轮未读取该日志；`/readyz` 会查询数据库并实际创建/删除探针文件，本轮未调用。API 启动还会初始化表、对账孤儿 Run，因此启动第二 API 不是只读检查。非 debug readiness 失败会阻断，debug 则降为告警。[entrypoint:20](../../../deploy/entrypoint.web.sh#L20)、[readiness:163–190](../../../server/readiness.py#L163)、[347–368](../../../server/readiness.py#L347)、[app.py:78–105](../../../server/app.py#L78)

## 4. 队列和恢复语义

| 路径 | 当前源码语义 | PRD 不应过度承诺 |
| --- | --- | --- |
| Run outbox | Run/快照/待派发意图事务提交；数据库领取锁、租约及 claim_version；失败有限重试复用原 Run；已启动或终态不直接重投。[dispatch_outbox.py:1–19](../../../server/dispatch_outbox.py#L1)、[273–347](../../../server/dispatch_outbox.py#L273) | 旧研究级串行不能自动成为新员工并发规则；不是跨 PG/Redis/Pi 的恰好执行一次证明 |
| 监控 Streams | PG `MonitorMessage` 为正文，Redis `quotes/triggers` 只传 UUID；pending 消息按重投时间重发；消费组 reclaim 后处理，之后 ACK/删除；精确 MAXLEN 受 queue_limit 控制。[pipeline:247–322](../../../server/monitor_pipeline.py#L247) | Redis 不是完整事件档案；队列裁剪不等于业务事实删除；重复投递须靠持久幂等消化 |
| 失败与保留 | 重试退避上限 300 秒；达到次数阈值隔离，人工 retry 保留原消息 ID；prune 仅删超过保留期的 completed 投递正文。[pipeline:398–436](../../../server/monitor_pipeline.py#L398)、[506–518](../../../server/monitor_pipeline.py#L506) | 默认重投 60 秒、次数 5、队列 10000、正文 7 天是旧配置值，不是新 PRD 已批准参数。[config:159–162](../../../server/config.py#L159) |
| Super-link | 独立 Streams outbox，同样投消息 ID，接收事务提交后 ACK；另有 Redis Pub/Sub 发事件 head 提示，权威事件仍在 PG。[transport:49–115](../../../server/super_link/transport.py#L49)、[events:672–718](../../../server/super_link/events.py#L672) | Pub/Sub 提示、Streams 投递、持久事件和员工可见 SSE 不能混成一条“永久消息队列” |

源码仍有需要后续验证的运行限制：监控 relay 在数据库事务及行锁内等待 XADD；Super-link relay 则明确在数据库事务外执行 Redis I/O，二者不能笼统描述为“网络调用均不持锁”。AOF 声明不证明零丢失；待投递消息重放不等于已实现新需求的“一个恢复批次仅一次关联复核”。[监控:265–292](../../../server/monitor_pipeline.py#L265)、[Super-link:69–80](../../../server/super_link/transport.py#L69)

## 5. 测试隔离复用与最小待核验清单

- **可复用 PG 入口**：`PG_INTEGRATION=1` + `PG_BUSINESS_TEST_DB` + `SERVER_DATABASE_URL`，校验 PostgreSQL、登记库名一致、拒绝业务/系统受保护库、限定 test 命名；保留临时 `SERVER_RUNS_ROOT`、关闭后台。随后夹具会迁移并 TRUNCATE public 业务表，因此必须先登记可清空专用库及受限角色，不能靠试跑确认隔离。guard 不验证实例归属/真实权限，配置对象处只再次检查 dialect，父子进程目标仍需核对。[PG conftest:40–137](../../../tests/pg/conftest.py#L40)、[192–240](../../../tests/pg/conftest.py#L192)
- **可复用 Redis 入口**：监控夹具固定 loopback `56379/0`，随机 `test:monitor:<uuid>` 前缀，只删本例键；Super-link 用 `SUPER_LINK_TEST_REDIS_URL`，缺省 skip，加随机命名空间。两者都没有与 PG 同等级的受保护实例拒绝校验；随机前缀不能代替专用实例/权限确认。不得改用业务 `6379` 或其他项目 `16379` 来绕过缺口。[监控测试:23–35](../../../tests/pg/test_monitor_pipeline.py#L23)、[Super-link 测试:100–113](../../../tests/pg/test_super_link.py#L100)
- **验收先例**：`test_monitor_pipeline` 验证真实 PG/Redis 提交后重复消费与 stream 丢失重投，但行情是合成 Source、执行器默认桩；删除测试 stream 不等于实际服务掉线/重启。可复用机制，不能宣称 Pi 恢复已通过。[用例:38–58、83–123](../../../tests/pg/test_monitor_pipeline.py#L38)、[默认编排桩:140–184](../../../tests/pg/conftest.py#L140)

后续顺序：①核对部署归属、脱敏连接目标、专用测试库/角色/Redis 与独立文件根；②核对主/可选 schema 及实际持久卷、备份恢复和日志脱敏；③只在隔离资源执行公开接口事务/去重与真实 Streams 验收；④再验员工个人启停、Pi 重启、恢复复核和页面状态。具体恢复目标、队列上限/保留期、部署模式及降级规则仍须在 PRD/Spec 明确。以上均未执行；本文不修改 PRD 主线或其他代理文件。
