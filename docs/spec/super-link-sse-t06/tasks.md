# SSE-T06 实施任务

| 项目 | 内容 |
|---|---|
| 规格 | [spec.md](spec.md) |
| 状态 | 补验证据已补齐（2026-11-21）：A05 刷新重连、同页断网、慢客户端、Redis 停机/恢复、API 重启、连接配额，A03/A04/A07，A09 审批工具轨迹/Team/停止/连续性，模型错误注入来源，A10 Caddy 2.11.9 部署代理均已归档并通过；Caddy、重启中断恢复与批量扫描饥饿缺陷均已修复并复跑。T06 已于 2026-11-21 复核通过（修复证据 `evidence/2026-11-21-restart-auto-recovery/`；批量扫描饥饿修复见 `evidence/2026-11-21-converge-sweep-fix/`）；第二 API 属首版不支持范围；SSE 保持关闭 |
| 边界 | 不改变空间事实游标/快照/预览协议；不迁移业务库；不干扰现有 8000/5173/4174 进程与共享 Redis |

## 0. 环境与边界

- [x] 向用户确认隔离 PG `apodex_biz_test`、Redis 16379、API 18000、Vite 15173、浏览器；代理先检查镜像
- [x] 确认隔离库 DSN 与迁移 head；禁止使用 `apodex`/`postgres`（仅使用 `apodex_biz_test`）
- [x] 创建并登记临时 `SERVER_RUNS_ROOT` 与测试用户（`/tmp/frontier-t06-runs`；`t06user`、`t06-user-b`）
- [x] 启动专用 Redis 容器 `127.0.0.1:16379`，确认 6379 不受影响
- [x] 确认真实模型端点与模型名可用（`.env` 端点，`deepseek-v4.1-flash`；观察到 intake 45s 超时风险）
- [x] 代理：历史 nginx 1.31.9（18080，`proxy_buffering off`、SSE 不压缩）与本轮真实 Caddy 2.11.9 容器（18081，部署 `deploy/Caddyfile` 仅改站点地址/上游）；两者的配置、响应头与日志均归档，未用简化代理冒充
- [x] 记录启动命令、环境变量、端口与清理步骤（见 spec §2.1；收口时停止进程与容器）

## 1. 观测指标

- [x] `server/super_link/observability.py`
  - [x] `sse` 计数：opened/closed/rejected/slow_closed/auth_revoked/max_age_closed/active_total
  - [x] `preview` 计数：frames/resets/dropped
  - [x] `notifier` 计数：published/failed
  - [x] `snapshot()` 纯进程内快照，无后台任务
- [x] `stream.py` 接入连接、慢关闭、预览 reset/丢弃计数
- [x] `events.py` 接入通知成功/失败计数
- [x] `GET /api/super-link/spaces/{id}/diagnostics`
  - [x] 所有者校验与 `_enabled()` 语义
  - [x] 返回 process 计数、`events.head_seq`、`unnotified_count`、最老积压年龄
  - [x] 数据库异常 503，不返回伪造零值
- [x] `tests/test_super_link_diagnostics.py`
  - [x] 所有者可见、非所有者 404
  - [x] 关闭功能 404、数据库异常 503
  - [x] 计数在通知路径上递增
- [x] 关闭原因统一计数：`stream.CloseState` 记录首个原因；`CloseState.count` 幂等，
      生成器与响应层 teardown 都可补记；响应层寿命超时记 `max_age_closed`，发送阻塞记
      `slow_closed`
- [x] 回归：数据库读取挂起时 `max_age_closed=1`；响应层在生成器无原因时补记；重复
      调用不双计；生产者与响应层同时超时只计一次
- [x] Ruff / Pyright 通过（改动文件）

## 2. 后端自动化

- [x] 隔离 PG：`tests/pg/test_super_link_events.py`、`tests/pg/test_super_link_stream.py`（8 passed；该步骤 TRUNCATE 清空隔离库运行时数据）
- [x] 定向非 PG：输出、流、事件、诊断、运行时、notifier（112 passed）
- [x] 定向非 PG：上下文继承、派发恢复（含普通 single/team、停止与连续性共 143 passed）
- [x] 定向 Ruff / Pyright
- [x] 记录命令、计数与环境（见计划 §20.12）

## 3. 真实 Worker 与输出链路

- [x] 确认真实模型端点可用，记录模型名、延迟与是否返回 reasoning（返回 reasoning；首轮 Team intake 曾 45s 超时）
- [x] Single：真实 Worker 输出，校验预览帧成员/块/序号，最终文本与 trace 一致（Run `f89cd68c8fb140b7b5c0ad4bce7a5aa7`）
- [x] Team：至少一次多成员输出，校验成员归属、交错与空间流不断（空间 2，协调者 + 2 成员，1658 帧预览）
- [x] 无 reasoning 的输出不生成思考块（映射单测覆盖；本次端点返回 reasoning，未复现实测）
- [x] 模型错误：独立 API/Worker 指向不可达端点，运行失败与连接故障可区分（Run `f82e9755...` failed `llm_error`，engine.log 记录 attempt 1/3..3/3 共 3 次 `Connection error`，`/healthz` 仍 200；脱敏启动参数与日志见 `evidence/2026-11-21-model-error/`）
- [x] 记录 Run ID、模型端点、是否真实模型及未覆盖项（见计划 §20.12）

## 4. 浏览器验收

- [x] 登录隔离测试用户，创建或打开空间
- [x] 多成员实时展示与归档替换（空间 2；`agent_cards.jpg`、`final_status.jpg`）
- [x] A03：关闭/离开页面期间完成运行与交付，返回后状态准确、无重复 Run（事件 18..329 连续，无重复派发）
- [x] A04：两个标签页同时操作；重复暂停/停止与旧版本；刷新不显示假终态（捕获“正在停止”→“已停止”）
- [x] A05 断线：刷新/断网后重连，新 epoch、归档补齐、预览不残留（刷新后新连接、新 `output_epoch`、cursor seq 3→8、单 Run、事件链无缺口已确认；P1 ID 修复后重跑见 `evidence/2026-11-21-preview-fix/`：预览刷新前后可见、run_id 全为 UUID、终态清空、最终归档替换；同页真实断网见 `evidence/2026-11-21-network-cut/`：旧连接关闭、自动重连、预览清空/恢复、断网事实 28/29 补读、无重复 Run）
- [x] 审批与补充指令：提交、采纳、刷新恢复（A09 审批 Run `b43f3808...`：429 events、tool_started/finished=8/8、approval_requested/resolved=2/2、产物 sha256 一致；Team `f8aaf67b...` completed，主轨迹 16 turns/16 calls、两个子 Agent 18/25 与 15/23 turns/calls；Team stop 在 running 时 200→stopped；连续性“蓝色海豚”两轮 completed。证据 `evidence/2026-11-21-a09-remaining/`）
- [x] 页面状态、接口响应与诊断数值归档到 `docs/spec/super-link-sse-t06/evidence/`
      （A03/A04/A05 连接配额/A07/A09/A10/模型错误的原始 JSON、截图与驱动均已归档，见 `evidence/manifest.json`）

## 5. 代理链路

- [x] Caddy 2.11.9 实测（18081）：用 `deploy/Caddyfile` 仅改站点地址与上游（`api:8000 → host.docker.internal:18000`），保留 `encode gzip zstd`、`flush_interval -1`、transport 超时与 SPA fallback；静态 SPA 与 `/api` 代理均可达
- [x] `18081 → Caddy → API 18000` 打开空间并建流（浏览器与 raw socket 双路径；Vite dev proxy 不传播 SSE 上游关闭的历史证据见 `evidence/2026-11-21-a10-proxy/vite-close-test/`）
- [x] 验证响应头：`200 text/event-stream`、无 `content-encoding`、`Cache-Control: no-store, no-cache`、`Via: 1.1 Caddy`、`transfer-encoding: chunked`
- [x] 15 秒心跳与预览帧增量到达：809 帧预览跨 23,280ms，首个预览早于 Run 终态；观察窗内 2 个心跳（间隔 27.1s，预览持续输出期间心跳顺延）
- [x] 停止 API（SIGKILL）：直连 18000 关闭、代理返回 502，已建立 SSE 在 0.512s 内 EOF；页面显示连接故障而非运行失败（浏览器链路另见 `a10-caddy-browser.json`）
- [x] 重启 API：200 重连并从游标补读合成 probe `seq=34`；无重复 Run
- [x] 结论：A10 Caddy 部署代理 `pass`。修复部署配置缺陷：站点级 `encode` 会压缩 SSE，gzip 客户端首字节延迟 8.43s、103 帧同一时刻到达、40s 无心跳（`attempt-gzip-buffered/`）；`deploy/Caddyfile` 已按 `/api/runs/*/events`、`/api/super-link/spaces/*/events`、`/api/business/events/stream` 排除压缩并复跑通过。历史 nginx 1.31.9 证据保留，gzip+SSE EOF 作为代理特定缺陷不适用于修复后的 Caddy

## 6. 故障注入

- [x] 慢客户端：30 秒不读，连接有界关闭并释放配额；其他客户端不受影响（`slow_closed=1`、`active_total` 1→0，正常客户端 300 条事实+876 帧预览；证据 `evidence/2026-11-21-a05-faults/a05-slow-client.json`）
- [x] 高并发连接：每用户上限触发 429 与 `Retry-After`（8 条原始 socket SSE 同时 200；第 9 条 429 `Retry-After: 5`；诊断 `active_for_user` 0→8→8→7→8→0、`rejected=1`、`closed=9`；证据 `evidence/2026-11-21-a05-quota/a05-connection-quota.json`）
- [x] Redis 停止/恢复：事实落库、通知积压、恢复补发；诊断数值变化（pause 331/332 约 1.54s 到达，积压 2/最老 2.019s→0，resume 2 条；证据 `a05-redis-outage.json`）
- [x] API 重启：事实与归档可读、预览清空、无重复 Run（11/11 检查通过；证据 `a05-api-restart.json` 与 `a05-api-restart-before.json`）
- [x] 跨用户/跨空间：快照、事件、诊断、交付均 404；garbage/篡改 token 401；owner snapshot 200（证据 `evidence/2026-11-21-a07-auth/a07-auth.json`）
- [x] 令牌失效或用户停用：已建立的 SSE 收到 terminal 帧 `{"reason":"auth_lost"}` 并关闭，诊断 `auth_revoked=3`、active=0
- [ ] 第二实例：记录首版约束与保护行为，不标为多实例通过（未启动第二实例；单所有者约束见计划 §20.12）

## 7. 普通模式回归

- [x] 普通 single：输入、流式输出、工具、产物、停止（输入/流式/停止通过；工具与产物已由 A09 补验）
- [x] 普通 team：成员并行、汇总、停止（重试成功，含两个成员轨迹；首次 intake 超时失败记为模型风险）
- [x] 普通审批：批准/拒绝/超时（真实 UI 完成“仅本次”批准、附替代指令拒绝、300 秒超时；工具与产物另见 §4）
- [x] 上下文连续性：同一普通会话追加提问可读历史（`57b98f0f...` → `b831a364...`）
- [x] `tests/test_run_modes.py`、`tests/test_context_inheritance.py`、
      `tests/test_web_dispatch_recovery.py`、相关审批/停止测试（定向 143 passed）

## 8. 前端与收口

- [x] `cd web && npm test`（170 passed）
- [x] `cd web && npm run typecheck`（通过）
- [x] `cd web && npm run build`（通过，仅 chunk 体积警告）
- [x] 汇总证据：环境、注入点、预期/实际、结果、限制（计划 §20.12）
- [x] 原始运行时证据归档到 `docs/spec/super-link-sse-t06/evidence/`，不以 `/tmp` 为准
      （新增 A05 连接配额、A03 离线 Single/Team 交付、A04 控制、A07 鉴权、A09 剩余、
      模型错误注入、A10 Caddy 代理与浏览器冒烟；关闭原因修复、A05 刷新重连/同页断网/
      慢客户端/Redis/API 重启、epoch 轮换等历史证据保留，见 `evidence/manifest.json`）
- [x] 更新计划 §20.2 T06 状态与 §20.12 完成记录
- [x] 记录移交 T07 的部署约束、未支持边界与残留风险（计划 §20.12）
- [x] 清理：停止 T06 进程与容器，删除临时 runs 根，专用 Redis 容器整体移除（未触碰 6379）

## 9. T07 启用前补验门槛

补录与缺陷修复已完成，T06 已复核通过（2026-11-21）；以下项目在 T07 正式启用前必须保持
通过；SSE 启用仍需完成 T07 发布核对并由用户指令确认。

- [x] A10 代理链路：真实 Caddy 2.11.9（部署 Caddyfile）与历史 nginx 1.31.9 均验响应头、SSE 不压缩、预览/心跳增量、API 停止与重启；Caddy 的站点级压缩 SSE 缺陷已修复并复跑通过。第二 API 仍属首版不支持范围
- [x] A05 浏览器断网/刷新重连：新 `output_epoch`、预览清空、归档补齐（刷新与同页真实断网均通过；断网期间事实 28/29 在重连后补读）
- [x] A05 其余故障注入：慢客户端、Redis 停机/恢复、API 重启、连接配额均通过，证据 `evidence/2026-11-21-a05-faults/` 与 `evidence/2026-11-21-a05-quota/`
- [x] A09 普通审批 UI：批准/拒绝/超时；工具与产物、普通 Team、停止、连续性均有持久证据（`evidence/2026-11-21-a09-remaining/`）
- [x] A05 模型错误：独立不可达端点实例，业务失败与连接故障可区分，脱敏启动参数与 engine 日志已归档（`evidence/2026-11-21-model-error/`）
- [x] 证据补录到 `docs/spec/super-link-sse-t06/evidence/`：A03/A04/A05 连接配额/A07/A09/A10/模型错误均已按新驱动重跑并归档；历史 `/tmp` 丢失项由新证据取代，不再列为 `rerecord_required`
- [x] 按 spec §6 重新判定 A03/A04/A07：A03 离线完成与 Team 交付、A04 幂等/旧版本/双标签/停止中、A07 跨用户与撤权均通过（只以持久归档证据为准）
- [x] 修复 API 重启恢复缺陷并复跑：新增 `converge_orphan_finalizations`，仅在确认 Worker 进程组消失后收敛 `executing` finalization（`worker_exit_unobserved`）并释放 FIFO；存活/身份不明时保持阻断并记录 `worker_exit_unverified`。运行中途 SIGKILL 实测：重启健康后 0.243s 收敛、后续 Run 2.127s 启动、dispatch attempt=1、无重复派发（`evidence/2026-11-21-restart-auto-recovery/restart-auto-recovery.json`）
- [x] 修复批量收敛扫描饥饿（复核 P2）：原固定 `run_id` 排序 `LIMIT 50`，前 50 条持续阻断会饿死后续可恢复行；改为 keyset 游标逐页推进，阻塞行下一轮重检。回归 `test_convergence_sweeps_past_a_full_page_of_blocked_rows` 覆盖“前 50 条阻断、第 51 条可恢复”、FIFO 释放与无重复事件；定向 15 passed、Ruff、Pyright（`evidence/2026-11-21-converge-sweep-fix/`）
