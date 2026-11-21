# SSE-T06 故障、兼容与观测验收规格

| 项目 | 内容 |
|---|---|
| 版本 / 日期 | v1.10 · 2026-11-21（T06 复核通过；重启自动收敛与批量扫描饥饿修复及回归；P2 第二实例/断线判定指令修正；容器记录改 `.txt`） |
| 状态 | 补验证据已补齐，T06 已复核通过（2026-11-21）：A05 刷新重连/同页断网/慢客户端/Redis/API 重启/连接配额、A03/A04/A07、A09 审批工具轨迹/Team/停止/连续性、模型错误注入来源、A10 Caddy 2.11.9 均有持久原始证据并通过；Caddy SSE 压缩缺陷已修复。原阻塞项——运行中途 SIGKILL 后 finalization 停在 `executing` 永久阻塞同会话后续 Run——已修复并复跑通过（重启健康后 0.243s 收敛、后续 Run 2.127s 启动、dispatch attempt=1、无重复 Run/派发），证据 `evidence/2026-11-21-restart-auto-recovery/`。复核发现的批量扫描饥饿（固定 `run_id` 排序 `LIMIT 50` 饿死第 51 条）已改为 keyset 游标分页并补回归，证据 `evidence/2026-11-21-converge-sweep-fix/`。SSE 保持关闭；第二 API 属首版不支持范围，作为单 API 发布门槛。 |
| 上游依据 | [建设计划 §20.2/§20.4/§20.5](../../plan/super-link-communication-foundation.md#202-执行任务及依赖)；[技术框架 §11.6—§11.9](../../design/super-link-technical-design.md#116-运行输出与持久事实的区别)；[T05 规格 §10](../super-link-sse-t05/spec.md#10-退出条件与移交) |
| 前置 | SSE-T01—T05 已复核收口（T05：2026-11-21） |
| 范围 | 真实浏览器、反向代理、真实 Worker、隔离 PG/Redis、故障注入、观测指标与普通模式回归；不含 T07 发布启用 |

## 1. 目标

在不改变本批协议、游标语义和普通模式行为的前提下，用真实链路证明 T01—T05 的
设计在浏览器、代理、Worker 和故障条件下成立，并留下可复核证据。

必须达到：

1. Team/Single 的可见输出在真实浏览器中按成员、轮次和块归属展示；运行结束后由
   归档内容替换，最终文本与保存轨迹一致。
2. 页面断线、刷新、多标签页和重连后，状态以快照与事实补读恢复；不重复提交、不重复
   派发、不把断线显示成业务失败。
3. 反向代理开启常见缓冲/压缩配置时，SSE 心跳与预览帧仍按增量到达；代理退出和恢复
   可被页面区分为连接问题而非运行结果。
4. Redis 中断、API 重启、非所有者实例和慢客户端下，业务执行不被展示阻塞；关键事实
   可从 PostgreSQL 补读；预览缺失不伪造状态。
5. 连接数、缓冲、预览队列和事件积压有可观察数值与上限；慢连接和超限连接不拖垮
   其他用户。
6. 普通 single/team、审批、停止、补充指令和上下文连续性无回归。
7. 每项证据注明环境、注入点、预期/实际、结果与限制。未支持的多实例、离线监控或
   真实研究质量不得标为通过。

不做：

- 不新增编排引擎、A2A 接入、跨实例输出路由或逐 token 持久化。
- 不改变 `sl1` 游标、事件信封、快照协议、预览帧字段或普通模式运行流。
- 不实现多实例高可用或所有权接管；首版按单 API 所有者验收，第二实例的约束单独
  记录。
- 不迁移、不清空、不写入业务库；不使用共享 Redis 的生产命名空间注入故障。
- 不验收研究内容质量；脚本模型只验证流协议与运行生命周期。

## 2. 环境与安全边界

### 2.1 隔离拓扑

| 组件 | T06 取值 | 约束 |
|---|---|---|
| 业务数据库 | 隔离库 `apodex_biz_test` | 通过 `PG_INTEGRATION=1`、`PG_BUSINESS_TEST_DB=apodex_biz_test` 与对应 DSN 使用；禁止 `apodex`/`postgres` |
| Redis | 专用容器 `127.0.0.1:16379`，逻辑库 15 | 不停止、不写入共享的 `frontier-monitor-redis`（6379）；只清理 `super-link:t06` 前缀 |
| API | `127.0.0.1:18000` | 独立进程与临时 `SERVER_RUNS_ROOT`；不重启或干扰现有 8000/5173/4174 进程 |
| 脚本模型 | 不使用；沿用 `.env` 中的真实端点 | 只验证流协议与运行生命周期；内容质量、成本和延迟不纳入验收 |
| 前端 | 生产构建 `web/dist` 由 nginx 18080 静态服务（A10）；Vite 开发服务 `127.0.0.1:15173` 仅用于直连场景 | Vite dev proxy 不传播 SSE 上游关闭，A10 停止/重连改用 nginx 同源拓扑 |
| 反向代理 | nginx 1.31.9，监听 `127.0.0.1:18080`，静态 SPA + `/api/` → API 18000 | 代理配置归档在 `evidence/2026-11-21-a10-proxy/nginx.conf`；未用自写代理冒充 |
| 浏览器 | Playwright Chromium headless（`chromium_headless_shell-1248`，本地依赖解包） | 仅访问上述隔离端口；登录隔离库中新建的测试用户 |

启动 API 的关键覆盖项：

```
SERVER_DATABASE_URL=postgresql+asyncpg://...@127.0.0.1:5432/apodex_biz_test
SERVER_SUPER_LINK_ENABLED=true
SERVER_SUPER_LINK_REDIS_URL=redis://127.0.0.1:16379/15
SERVER_SUPER_LINK_NAMESPACE=super-link:t06
SERVER_SUPER_LINK_EVENT_ENV=test:t06
SERVER_RUNS_ROOT=<临时目录>
SERVER_MONITOR_ENABLED=false
SERVER_AUTO_ENABLED=false
```

说明：

- `SERVER_SUPER_LINK_EVENT_ENV` 让通知频道为 `test:t06:super-link:t06:ui-events:v1`，
  与共享 Redis 上的生产频道隔离。
- 业务库迁移只在隔离库执行；不根据历史记录假定业务库版本。
- 真实模型端点沿用 `.env`，不覆盖 `OPENAI_BASE_URL`；模型错误通过单独启动一个指向
  不可达本地端点的 API/Worker 注入，恢复后重跑正常链路。
- 若 Worker 启动检查要求语料只读挂载，使用现有只读挂载或测试替身，不查询业务语料库。

### 2.2 执行前确认

本轮已确认：

1. 使用隔离 PG `apodex_biz_test`、Redis 16379/库 15、API 18000、Vite 15173 与临时
   runs 根；不触碰现有 8000/5173/4174 进程、业务库与共享 Redis。
2. 允许使用内置浏览器访问隔离端口。
3. 真实 Worker 只使用 `.env` 中的真实模型端点，不使用脚本模型。

执行结论：

- 已取得真实 nginx 1.31.9（从镜像根文件系统解包运行），在 18080 直接服务
  `web/dist` 并代理 `/api/` 到 18000，完成 A10 核心场景：响应头、SSE 不压缩、
  预览增量、15s 心跳节拍、API 停止时 502/页面断连、重启后自动重连并从游标补读、
  无重复 Run、最终归档。证据见 `evidence/2026-11-21-a10-proxy/`。
- gzip 压缩 `text/event-stream` 时 nginx 不传播上游 EOF，浏览器无法感知 API 停止；
  该缺陷单独归档在 `gzip-incremental-attempt/`，当前配置排除 SSE 压缩。
- 第二 API 实例不在首版支持范围，作为单 API 发布门槛；上述历史 nginx 记录当时记
  `partial`，已由 Caddy 2.11.9 复跑取代（见 §8.1 第 1 项）。

### 2.3 代理限制与处理

- 不自行编写简化代理冒充 Caddy/nginx；A10 使用真实 nginx 1.31.9 与 Caddy 2.11.9，配置与日志随证据归档。
- Vite 15173 不传播 SSE 上游关闭，开发链路不用于停止/重连验收；该限制归档在
  `vite-close-test/`。
- Caddy 站点级 `encode` 会压缩 SSE；gzip 客户端实测首字节延迟 8.43s、预览帧成批到达
  且无心跳。`deploy/Caddyfile` 已按 `/api/runs/*/events`、`/api/super-link/spaces/*/events`、
  `/api/business/events/stream` 排除压缩，复跑通过；nginx 的 gzip+SSE EOF 作为代理特定
  历史缺陷保留。T07 部署约束仍需写明 SSE 不压缩或代理冲刷压缩尾块。

## 3. 观测指标与诊断接口

T01 要求把事件积压监测纳入 T06；T03/T05 已有连接与预览上限，但没有可读取的数值。
本规格新增最小观测面，不引入 Prometheus 或后台聚合服务。

### 3.1 进程内计数

新增 `server/super_link/observability.py`：

- `sse`: `opened`、`closed`、`rejected`（配额）、`slow_closed`（缓冲超时）、
  `auth_revoked`、`max_age_closed`、`active_total`。
- `preview`: `frames`、`resets`、`dropped`（写不进连接缓冲）。
- `notifier`: `published`（成功发布的批次）、`failed`（发布异常或 Redis 不可用）。
- `snapshot()` 返回普通 dict，供诊断接口与测试读取；无定时器、无 Redis、无后台任务。

计数只表示本进程，不跨实例汇总；诊断响应必须标明 `scope: "process"`。

### 3.2 空间诊断接口

新增 `GET /api/super-link/spaces/{space_id}/diagnostics`：

- 与现有空间路由相同的 `_enabled()`、用户状态与所有者校验；非所有者 404。
- 只读，不写事件、不推进游标、不改变连接状态。
- 数据库不可用时返回 503 `event_chain_unavailable`，不返回伪造零值。

响应字段：

| 字段 | 含义 |
|---|---|
| `schema_version` | 固定 `1` |
| `scope` | `"process"` |
| `generated_at` | 服务端时间 |
| `process.sse.*` | 3.1 的连接计数与当前用户 `active_for_user`、`limit` |
| `process.preview.*` | 预览帧、reset、丢弃计数 |
| `process.notifier.*` | 发布成功/失败计数 |
| `events.stream_epoch` | 当前事件头 epoch |
| `events.head_seq` | 当前事件头序号 |
| `events.unnotified_count` | 该空间尚未通知的事件数 |
| `events.oldest_unnotified_age_seconds` | 最老未通知事件的年龄；无积压为 `0` |

计数接入点：

- `stream.event_stream()`：获取/释放连接、配额拒绝、慢连接关闭、权限撤销、寿命关闭。
- 关闭原因由连接级 `CloseState` 记录，首个原因生效；`CloseState.count` 幂等，生成器
  与响应层 teardown 都可补记，生产者超时、响应层寿命超时和权限撤销不会对同一连接
  重复计数。
- `stream._produce_previews()`：预览帧发送、reset 发送、入队失败丢弃。
- `events.EventNotifier.publish_once()`：成功批次与异常。

不新增前端页面；指标通过接口与日志读取。

## 4. 验收场景

编号沿用计划 §20.4。T06 负责或需补充证据的部分如下。A01/A02 以隔离 PG 重跑作为
回归，不再扩展新语义。

### 4.1 A03 断线期间完成收尾与交接

1. 浏览器打开空间详情，触发一个 Single 运行；关闭标签页或停止网络读取。
2. 在无 SSE 客户端期间让运行完成，并触发一次交付或审批事实。
3. 重新打开页面，读取快照与补读事件。

预期：运行状态、交付和审批与数据库一致；只有一个目标 Run；归档完整；没有因重连
重新执行模型或重复派发。快照 `cursor` 与后续事件衔接无空隙。

### 4.2 A04 控制幂等与双标签页

1. 用同一幂等键重复提交暂停/停止，模拟首个响应丢失。
2. 用过期 `control_version` 提交一次。
3. 两个浏览器标签页同时对同一空间操作；其中一个先提交。
4. 在停止请求被接受后、真实终态前刷新页面。

预期：原键返回原结果；旧版本 409；只有真实收尾完成后才显示“已停止”；刷新期间
显示“正在停止”而不是伪造终态；不产生第二个 Run。

### 4.3 A05 高速输出、慢客户端、Redis 与 API 故障

| 注入 | 操作 | 预期 |
|---|---|---|
| 高速多成员/长文本 | 真实模型输出较长内容，连续展示 | 预览按成员/块归属；事实可读；执行不被展示阻塞 |
| 慢客户端 | 一个 SSE 客户端 30 秒不读取 | 该连接缓冲有界，超时关闭并释放配额；其他客户端与运行继续；诊断计数增加 |
| SSE 断开 | 浏览器断网/刷新，运行继续 | 重连获得新 `output_epoch`；预览清空并以归档补齐；运行不失败 |
| Redis 中断 | 停止 16379 容器，运行提交事件与控制 | 业务事实仍落库；通知延迟；诊断显示未通知积压；恢复后补发 |
| API 重启 | 运行结束后重启 API | 快照/归档可读；预览消失；无重复 Run、无重复工具执行 |
| 运行中途 API 重启 | 运行中 SIGKILL API 后重启 | 启动恢复把 Run 标为 `failed`；仅在确认 Worker 进程组消失后把 finalization 收敛为 `failed`（`worker_exit_unobserved`）并释放 FIFO；Worker 仍存活或身份无法确认时保持阻断并给出 `worker_exit_unverified`；后续 Run 正常启动，不重复派发、不发布中断运行的交付 |
| 模型错误 | 单独启动指向不可达本地端点的 API/Worker | 页面显示运行失败（业务故障），不是连接断开；事实可补读 |

### 4.4 A07 跨用户、跨空间与令牌失效

1. 用户 B 尝试读取用户 A 的空间快照、事件、诊断与交付：全部 404，不泄露存在性。
2. 使用过期/签名错误的令牌建流：401，不建立长连接。
3. 建流后停用该用户：最长一个权限复核间隔内收到 `sl.auth_required` 并关闭。
4. 源审批记录保存失败注入：不产生已持久化审批事实，不显示可批准入口。

### 4.5 A09 普通模式回归

在 Super-link 启用、空间 SSE 活跃的同一 API 上：

1. 普通 single 运行：输入、流式输出、工具、产物与停止行为不变。
2. 普通 team 运行：成员并行、汇总、停止与恢复不变。
3. 普通审批：批准/拒绝/超时路径不变。
4. 上下文连续性：同一普通会话追加提问能读取本方历史；Super-link 运行不写入普通
   会话的当前 Run 状态。
5. 现有定向回归测试通过。

### 4.6 A10 代理与实例路由

1. 浏览器经 `15173 → Caddy 18081 → API 18000` 打开空间并建流。
2. 验证响应头含 `Cache-Control: no-cache` 与 `X-Accel-Buffering: no`；Caddy 启用
   gzip/zstd 但对三条流式路径排除压缩时，15 秒心跳与预览帧仍按增量到达（站点级压缩
   SSE 的缺陷见 §2.3）。
3. 停止 API：浏览器显示连接中断/重连提示，不因断线自行推断运行失败；实际 Run 终态
   以持久化结果为准（Worker 被终止时运行可能真实失败）；Caddy 返回 5xx 或断开。
4. 重启 API：页面重连、重新快照并补读；不重复执行。
5. 第二个 API 实例：不得通过“关闭 Super-link 后对同一业务库启动第二实例”来验证——
   启动孤儿回收与 Super-link 开关无关，第二实例会把首实例活跃 Run 写成
   `failed/stopped`。改用隔离库或不执行 lifespan 恢复的只读工具核对事实/归档。
   首版不支持多实例同时启用；若缺少所有权锁，记录为发布约束，不能标为多实例通过。

执行状态（2026-11-21，Caddy）：第 1—4 项已用真实 Caddy 2.11.9 容器（18081）复跑。
Caddy 用部署 `deploy/Caddyfile`，仅把站点地址改为 `:80`、上游 `api:8000` 改为
`host.docker.internal:18000`。原始 socket 与真实浏览器均验证：SPA 由 Caddy 服务、
`/api` 可达；SSE 200 `text/event-stream`、无 `content-encoding`、`Cache-Control:
no-store, no-cache`、`Via: 1.1 Caddy`；Run 完成，809 个预览帧跨 23,280ms、首个预览早于
终态；观察窗 2 个心跳；SIGKILL API 后直连关闭、代理 502、已建立 SSE 在 0.512s 内 EOF；
重启后 200 重连并从游标补读 probe `seq=34`，无重复 Run；浏览器冒烟无 pageerror
（`evidence/2026-11-21-a10-caddy/`）。
修复前同一链路确认缺陷：站点级 `encode gzip zstd` 压缩 SSE 时，首字节在 8.43s 后才到达，
103 个预览帧在 0ms 内成批读出，40s 观察窗 0 心跳；修复为按三条 SSE 路径排除压缩
（`attempt-gzip-buffered/` 保留修复前证据）。
历史 nginx 1.31.9 证据（`evidence/2026-11-21-a10-proxy/`）保留；其 gzip+SSE EOF 缺陷
是 nginx 特定路径，修复后的 Caddy 不再复现。第 5 项第二 API 不在首版支持范围，作为
单 API 发布门槛，不计入 A10 通过项。

## 5. 故障判定与降级

| 现象 | 分类 | 页面/证据要求 |
|---|---|---|
| SSE 断开、代理 5xx、心跳超时 | 展示链路故障 | 显示连接状态与重试；运行事实仍从快照读取 |
| Redis 通知失败 | 通知延迟 | 诊断显示未通知积压；恢复后补发；不改写业务结果 |
| PostgreSQL 不可用 | 事实链路故障 | 503/连接错误；不显示新事实；不伪造成功 |
| Worker 退出、模型 5xx | 业务执行故障 | 运行终态 `failed` 与脱敏错误；与连接故障分开 |
| 预览队列/连接缓冲溢出 | 展示降级 | 受影响 Run 收到 reset；客户端以归档校正；事实不丢 |
| 非所有者实例 | 首版能力降级 | 无实时预览；事实与归档可用；不声称多实例通过 |
| 用户撤权/令牌过期 | 权限故障 | 关闭连接并提示重新登录；不继续发送内容 |

## 6. 证据与判定

每项证据记录：

- 环境：日期、隔离 PG/Redis、API/前端/代理端口、真实模型端点和模型名。
- 注入点：停止的组件、断线方式、重复请求键、慢客户端行为。
- 预期/实际：可观察结果，不用“应该”描述代替。
- 结果：`pass` / `fail` / `blocked`，附失败原因或阻断条件。
- 限制：未覆盖的浏览器、代理、实例或模型组合。

原始证据（JSON、日志、截图与命令输出）统一归档在
`docs/spec/super-link-sse-t06/evidence/` 并随仓库提交；`/tmp`、临时 runs 根和容器内
文件不作为可复核证据。

判定规则：

- 单元/集成测试通过不能替代浏览器与代理证据；浏览器证据也不能替代故障注入。
- 同一场景多次执行时记录重复次数与是否出现乱序、重复或假终态。
- 未支持的多实例、离线监控、真实研究质量标为“未验收”，不能因为其他场景通过而
  整体通过。
- 发现缺陷时先在 T06 记录，再单独修复并复跑受影响场景；不把修复混入验收结论。
- 正式启用仍由 T07 核对迁移、配置、备份与回退后另行执行。

## 7. 测试与命令

自动化（隔离 PG）：

```
PG_INTEGRATION=1 PG_BUSINESS_TEST_DB=apodex_biz_test \
SERVER_DATABASE_URL=<隔离库 DSN> \
uv run pytest tests/pg/test_super_link_events.py tests/pg/test_super_link_stream.py -q
```

定向后端：

```
uv run pytest tests/test_super_link_output.py tests/test_super_link_stream.py \
  tests/test_super_link_events.py tests/test_super_link_diagnostics.py \
  tests/test_context_inheritance.py tests/test_web_dispatch_recovery.py -q
uv run ruff check server/super_link server/routes/super_link.py tests/test_super_link_diagnostics.py
uv run pyright server/super_link server/routes/super_link.py
```

前端：

```
cd web && npm test && npm run typecheck && npm run build
```

真实链路：

- 真实模型 + 真实 Worker：Single 跑通分片、思考（如端点返回）、工具、终态与归档替换；
  Team 至少一次多成员输出，记录成员归属与交错顺序。模型失败通过独立启动的不可达
  端点注入，不修改正常运行的 API 配置。
- 浏览器：A03、A04、A05 断线；A10 已用真实 Caddy 2.11.9（部署 Caddyfile）与历史 nginx
  1.31.9 执行核心场景。每个场景保留页面状态与接口/诊断响应。
- 故障注入：Redis 停止/恢复、API 重启、慢客户端、连接配额、令牌失效。
- 普通模式：single、team、审批、停止、连续性各一次。

不执行 T07 的业务库迁移、备份恢复或正式启用。

## 8. 退出条件与移交

T06 收口需同时满足：

- 计划 §20.4 中 T06 负责场景有可复核的 `pass` 或明确的 `blocked` 证据，且证据已按
  §6 持久归档；
- 连接/发布/积压指标可读，且慢客户端与超限连接有界；
- 运行展示故障与业务执行故障可区分；
- 普通 single/team、审批、停止和连续性回归通过；
- 真实浏览器、代理与 Worker 链路至少各有一组成功证据；
- 未支持边界（多实例、离线监控、研究质量）明确记录，未被标记为通过。

T06 补录完成后曾因重启中断恢复缺陷记 `partial`；该缺陷已修复并复跑通过。复核又发现
批量收敛扫描的窗口饥饿，已改为 keyset 游标分页并补回归。T06 已于 2026-11-21 复核通过；
第二 API 属首版不支持范围，作为单 API 发布门槛；SSE 仍保持关闭。

### 8.1 T07 启用前补验门槛

以下项目必须在 T07 正式启用前保持成立；未复核确认前不得宣称 T06 通过或 SSE 可启用：

1. **A10 代理链路**：已用真实 Caddy 2.11.9 容器（18081，部署 `deploy/Caddyfile`，仅改站点
   地址与上游）执行 §4.6 第 1—4 项：SPA/`/api` 可达、SSE 200 未压缩、809 预览帧跨
   23.28s、2 心跳、SIGKILL 后 0.512s EOF 与代理 502、重启后游标补读 probe、无重复 Run；
   浏览器冒烟通过（`evidence/2026-11-21-a10-caddy/`）。修复前站点级 gzip 压缩 SSE 会
   缓冲预览/心跳，证据保存在 `attempt-gzip-buffered/`；`deploy/Caddyfile` 已按三条 SSE
   路径排除压缩。历史 nginx 1.31.9 证据保留，其 gzip+SSE EOF 为 nginx 特定缺陷。
   第二 API 属首版不支持范围，不计入 A10 通过项。
2. **A05 浏览器断线与故障注入**：刷新重连、同页真实断网、慢客户端、Redis 停机/恢复、
   API 重启、连接配额（8 条活跃、第 9 条 429 + `Retry-After: 5`、关闭后释放）均已通过；
   证据见 `evidence/2026-11-21-rerun/a05/`、`preview-fix/`、`network-cut/`、
   `a05-faults/`、`a05-quota/`。
3. **A09 普通审批与回归**：审批 Run `b43f3808...`（429 events、工具 8/8、审批 2/2、产物
   哈希一致）、Team Run `f8aaf67b...`（主轨迹 16 turns/16 calls、两子 Agent 18/25 与
   15/23 turns/calls）、Team stop（running→200→stopped）、连续性“蓝色海豚”均通过；
   证据见 `evidence/2026-11-21-a09-remaining/`。
4. **A05 模型错误**：不可达端点 `http://127.0.0.1:9/v1` 注入，Run `f82e9755...`
   `failed llm_error`，engine.log 记录 attempt 1/3..3/3 共 3 次 `Connection error`，
   `/healthz` 保持 200；脱敏启动参数与日志见 `evidence/2026-11-21-model-error/`。
5. **证据补录**：A05 连接配额、A03（离线 Single/Team 交付）、A04、A07、A09 剩余、
   模型错误、A10 Caddy 已全部归档到 `docs/spec/super-link-sse-t06/evidence/`；
   `rerecord_required` 已清零。历史 `/tmp` 丢失项由新驱动的新证据取代，`/tmp` 不作为证据位置。
6. **重启中断恢复（已修复复跑）**：新增 `converge_orphan_finalizations`，仅在确认旧 Worker
   进程组已消失后把停留在 `executing` 的 finalization 置为 `failed`
   （`worker_exit_unobserved`），记录 `sl.finalization.changed` 并释放 FIFO；Worker 仍存活或
   身份无法确认时保持 `executing` 并记录 `worker_exit_unverified`，不发布交付、不因
   `Run.failed` 直接跳过收敛。隔离环境实测（Run `62c56ded...` 运行中 SIGKILL API）：
   重启健康后 0.243s finalization 收敛、`worker_exited_at` 仍为空、后续 Run
   `dfc6fe56...` 在 2.127s 内启动、dispatch attempt=1、Run/派发均只有一行；证据
   `evidence/2026-11-21-restart-auto-recovery/restart-auto-recovery.json`。
   批量扫描改为 `run_id` keyset 游标分页（页大小 50），前 50 条持续阻断不会再让第 51 条
   永久不被检查；回归构造 50 条身份缺失记录 + 第 51 条进程组已消失记录，断言同一轮收敛、
   FIFO 释放、阻塞行保留 `worker_exit_unverified` 且下一轮重检无重复事件；证据
   `evidence/2026-11-21-converge-sweep-fix/`。T06 已于 2026-11-21 复核通过；SSE 保持关闭。

移交 T07：

- 部署清单需包含 `super_link_alembic_version` 当前版本、`sl_0006_events` 与
  `sl_0005_controls` 顺序、隔离库验证结果、Redis 频道/命名空间与连接上限配置。
- 若 T06 发现所有权锁缺失，T07 必须把“单 API 实例”写入部署约束，或另行实现
  所有权保护后再评估多实例。
- 保留数据回退、功能关闭、备份恢复后 epoch 更换与客户端强制重新同步的检查项。
