# Super-link 证据契约（v3）验收矩阵

| 项 | 内容 |
|---|---|
| 版本 / 日期 | v0.8 · 2026-11-27（增补真实失败与任务 03 重开）；v0.7 · 2026-11-25（v0.1 初版；v0.2 补齐恢复 Run 的 v3 准备链路并拆开"能力冻结/幂等"；v0.3 增加 §7 核销分界；v0.4 按真实完成工具修正施工项 6 的口径；v0.5 补 Single、`space_paused`、声明分支三项确定性断言；v0.6 核销正文、超时/取消与关闭窗口定向边界；v0.7 核销普通模式内核/Web 接线基线与任务 03 代码阶段收口） |
| 状态 | **2026-11-27 任务 03 因真实交付失败重开，当前未完成。** 既有版本兼容、普通基线、恢复及关闭路径定向证据保留，不能推导出多轮准备后的首次登记可达。修复清单与新验收见下方；历史环境操作不作为端测通过证据。 |
| 范围 | 正式交付的 v3 证据契约：能力版本在派发时冻结、登记输入校验、四类 Run 的工具与提示词面、恢复 Run 的复用语义 |
| 不在范围 | 真实模型端到端表现、SSE 可见输出（见 [基础通信计划](super-link-communication-foundation.md) §20）、业务库迁移与上线 |
| 相关代码 | `server/super_link/{runtime,bridge,service,contracts,management}.py`、`server/worker.py`、`server/orchestrator.py`、`workflows/_shared/handoff*.py`、`plugins/tools/super_link*.py` |

本文件只记录**可复跑的断言与命令**。每个格子要么指向已通过的测试，要么在 §5 明确标为未覆盖，
不用"已实现"代替"已验收"。

2026-11-27 增补：space `97d8435f-2cad-46bb-96b6-f496579691a0` 的 Single 正常结束但未登记，
两轮准备耗尽交接窗口的控制器序列已本地复现。F02 窗口计数已实施并通过定向回归
（`tests/test_handoff_controller.py`，63 passed；三轮探针已修：提示耗尽不关窗、
计数移到 `on_tool_result` 实际执行边界、执行身份改由内核 `execution_id` 提供）；
F01 `market_receipt` 读取器与
F03 伪工具文本纠正已实施并通过定向回归（同一文件 80 passed；F03 用现场第 14 轮 content
证明纯文本标记不执行、不伪造回执，改为一次有界协议纠正；真实循环 + 真实任务板 +
真实收尾下，标记 → 持续纯文本在 8 次调用内以 `blocked + gap` 收尾，`handoff_pending`
不再抛出，真实纯文本仍走原交接门禁）；**F03 已经用户复核核销为代码层完成**
（控制器/真实收尾/Team 原子交付/收据读取 127 passed）。
F04 正在推进：日期权威部分已实施（回执时点由宿主决定，回执类来源不再接受模型声明日期，
语料仅在 `reviewed_metadata`/`admission` basis 下取值，其余 `unknown`，
见 `tests/test_source_time_authority.py` 10 例）；包—登记行—envelope—页面四层一致性
仍需一次真实新包运行，单条语料 verified 的范围呈现归 F05 验证。
真实 Single→Team 闭环仍未验证。
见 [诊断与 F01—F06 施工指导](../../../../.scratch/super-link-evidence-delivery/issues/20261127-single-evidence-handoff-window.md)
及 [补验映射](../../../../.scratch/super-link-evidence-delivery/acceptance-map.md)。
现有成功登记测试不覆盖此序列；不能继续引用本矩阵声明任务 03 或 Single→Team 真实闭环完成。

## 1. 四类 Run 的判定

| 类别 | 判定依据 | 冻结的证据版本 | 关键位置 |
|---|---|---|---|
| 普通 Run | 无 `FRONTIER_SUPER_LINK_CHANNEL`；`runtime.prepare` 返回 `None`，不产生最终化行 | 无（不存在契约） | `server/orchestrator.py` `_launch`；`server/worker.py` |
| 旧版 Super-link | 有 channel 但无 `evidence_version`；最终化行 `evidence_version` 为 `NULL` 或 `0` | `0`（`_check_evidence_contract` 用 `advertised or 0`） | `server/super_link/bridge.py:57`、`runtime.py:160` |
| v3 Run | 最终化行 `evidence_version = 3`，channel 同步广告 `evidence_version: 3` | `3` | `runtime.py:92`、`bridge.py:57` |
| 恢复 Run | `handoff.task_kind == "recovery"`，`parent_run_id` 指向来源 Run，复用其归档证据 | 与普通 Run 相同，由派发时配置决定 | `management.py::_handoff_retry`、`runtime.py:128-138` |

冻结版本的语义：登记时只看该 Run 自己合同行上的版本，**不看当前全局开关**。
`package_version` 目前只有 `1`（`contracts.py:65` `Field(ge=1, le=1)`）；`declaration` 有三个合法值
（`materials_support` / `independent_verification` / `no_material_facts`），其中 `materials_support`
是登记工具在参数缺省时的默认值（`plugins/tools/super_link.py:68-70`），模型层仍为必填。

## 2. 矩阵总表

图例：`✓` 该类别有对应断言；`—` 该组合不成立；`空缺` 语义成立但尚无断言（见 §5）。

| 维度 | 普通 Run | 旧版 Super-link | v3 Run | 恢复 Run |
|---|---|---|---|---|
| 工具集合 | 无 4 个协作工具 ✓ | 登记＋收件箱；有义务才加交接 ✓ | 追加 `prepare_super_link_evidence` ✓ | 白名单过滤：副作用工具被拦，准备工具受控放行 ✓ |
| 提示词 | 无 `--prompt-addendum`、无 v3 文本 ✓ | 无 v3 文本（即使全局开关为 3）✓ | 含 v3 段落，跟随冻结版本 ✓ | 复用说明由恢复提示承载；v3 段落随冻结版本 ✓ |
| 登记前校验 | — | v3 内容被拒（`evidence_contract_not_advertised`）✓ | 参数非法稳定报错 ✓ | 双向拒绝（v3↔legacy 错配）✓ |
| 登记 | — | v1 与 v2 均成功 ✓ | 成功，含声明与包 ✓ | 成功且幂等 ✓ |
| 幂等 | — | — | 同 key 重放复用同一消息与包，不重复计费 ✓ | 同 key 重放只留一条消息 ✓ |
| 能力冻结 | — | 关闭态派发后开启也不启用 v3 ✓ | 派发后关闭仍可登记（能力兼容，**不是幂等**）✓ | 证据版本同样冻结，v3↔legacy 双向错配均拒 ✓ |
| 派发 | — | — | — | 重放不产生第二个 Run / 第二条 outbox 行 ✓ |
| 证据来源 | — | — | 包由 host 准备、只可引用 ✓ | 复制为只读输入，来源不变 ✓ |

## 3. 逐类：允许路径与拒绝路径

### 3.1 普通 Run

允许路径：普通研究工具面照常可用（本项只断言协作工具不存在，不断言其他工具清单）。

| 期望 | 测试 | 断言要点 |
|---|---|---|
| 三种 pipeline（Team／Team-report／Single）× 业务前缀开关，工具集合都不含协作工具 | `tests/test_handoff_controller.py::test_plain_profile_offers_no_collaboration_tools` | 交集为空，且工具集合非空（防空转） |
| 无 channel 时不追加任何协作工具 | `tests/test_handoff_controller.py::test_absent_channel_adds_no_tool` | `super_link_tool_names(None, ...) == []` |
| 未接入协作的 Run 完全拿不到交付提示词与通道 | `tests/test_super_link_evidence_register_tool.py::test_plain_run_gets_no_delivery_prompt_and_no_channel` | argv 无 `--prompt-addendum`、无"证据契约"文本；无 `DeliveryBridge` 实例（全局开关为 3 时同样成立） |

拒绝路径：普通 Run 不存在协作动作可被拒绝——它的"拒绝"表现为**能力面根本不存在**，由上表三行覆盖。

### 3.2 旧版 Super-link

允许路径：登记、收件箱、以及"确有义务时"的交接——旧版能力必须原样保留。

| 期望 | 测试 | 断言要点 |
|---|---|---|
| 工具集合恰为登记＋收件箱；有义务才追加交接 | `tests/test_handoff_controller.py::test_legacy_channel_keeps_its_delivery_surface_and_gains_nothing` | 两个方向的列表完全相等，不含 `prepare_super_link_evidence` |
| 旧版 Run 仍可登记 v1 与 v2 | `tests/test_super_link_evidence_pg.py::test_sl_0009_upgrades_existing_finalizations_in_place` | 升级后就地插入的旧行仍 `state='executing'`；v1 与 v2 各登记成功（消息数 2），随后的两次 v3 拒绝不改变该计数 |

拒绝路径：

| 期望 | 测试 | 断言要点 |
|---|---|---|
| 旧版 Run 拒绝 v3，且拒绝前不落库 | 同上（PG） | 连续两次 `evidence_contract_not_advertised`；消息数仍为 1（只有那条 v1）、证据行 0 |
| 关闭态派发的 Run 事后开启全局开关也不启用 v3 | `tests/test_super_link_evidence_prepare.py::test_v3_registration_is_refused_when_contract_disabled` | 冻结 `0` → 事后 `3`，仍拒绝 |
| 非法 channel 广告不降级为"无 v3"以外的能力 | `tests/test_handoff_controller.py::test_unparsable_channel_offers_no_v3_tool` | 仅登记＋收件箱 |

### 3.3 v3 Run

允许路径：

| 期望 | 测试 | 断言要点 |
|---|---|---|
| 准备 → 登记 → 发布全链路 | `tests/test_super_link_evidence_register_tool.py::test_prepare_register_publish_chain` | 包由 host 准备，登记引用三字段，发布不改写内容 |
| v3 载荷携带声明、包与缺口 | `...::test_v3_payload_carries_declaration_package_and_gaps` | `schema_version == 3`、包三字段、`gaps` 原样 |
| 缺省声明为 `materials_support` | `...::test_omitted_declaration_defaults_to_materials_support` | 省略 `declaration` 时工具补默认值 |
| Single 角色同样走完准备 → 登记 → 发布 | `...::test_single_run_prepares_registers_and_publishes_a_reply` | `role="single"` 下准备、v3 登记（收件人为 team）、发布成功；`sender_id`/`recipient_id` 正确，包状态已登记 |
| `no_material_facts` 可省略包 | `...::test_no_material_facts_may_omit_the_package` | 无包也合法 |
| 能力冻结：派发时是 v3，之后关闭全局开关仍可登记（能力兼容项，**不是幂等**） | `...::test_frozen_version_survives_a_later_disable` | 全局置 0 后登记仍 `ok` |
| 登记重放幂等 | `...::test_v3_registration_replay_reuses_the_message_and_the_package` | 同 key 两次返回同 `message_id`；消息 1 条、包 1 个、`used_attempts == 1`（重放不再准备或计费） |
| 提示词跟随冻结版本 | `...::test_prompt_addendum_follows_the_run_frozen_version_not_the_config` | 全局 0、冻结 3 → v3 段落仍在；Bridge 收到 3 |
| 工具面只追加准备工具 | `tests/test_handoff_controller.py::test_v3_channel_adds_preparation_only` | 顺序固定、无重复，不改变旧版工具 |
| 主机侧拒绝旧形态内容 | `...::test_host_rejects_legacy_content_when_contract_enabled` | `evidence_contract_required` |

拒绝路径：

| 期望 | 测试 | 断言要点 |
|---|---|---|
| 8 类非法 v3 输入返回稳定 `evidence_*` 错误且不写入 | `...::test_malformed_v3_input_returns_stable_errors` | 错误前缀一致、通道未被调用（`captured == []`） |
| 需要材料的声明缺包被拒绝（`materials_support` 与 `independent_verification` 各一档） | `...::test_material_declaration_without_package_is_rejected_locally[declaration]`、`...::test_host_requires_a_package_for_any_material_declaration[declaration]` | 本地工具与宿主镜像都返回 `evidence_package_required`；宿主侧消息与证据行均为 0 |
| 暂停空间在两个准备入口都被拒且零写入 | `tests/test_super_link_evidence_prepare.py::test_paused_space_refuses_prepare_and_prepare_from_worker_without_writing` | `prepare_from_worker` 与 `runtime.prepare` 均 `space_paused`；包、尝试、预算、finalization 计数为 0 |
| 包与 v1/v2 附件互斥 | `...::test_package_and_artifacts_are_mutually_exclusive` | `evidence_contract_conflict` |
| 未宣告 v3 的 Run 不出现 v3 提示词 | `...::test_prompt_addendum_stays_legacy_when_the_run_froze_v0` | 全局 3、冻结 0 → 无 v3 文本；Bridge 收到 `None` |
| 静态文本只按版本开启 | `...::test_prompt_addendum_is_gated_by_advertised_version` | `0`/`None` 返回空串 |

### 3.4 恢复 Run

允许路径：复用本方已归档成果，并把同一义务履行一次。

| 期望 | 测试 | 断言要点 |
|---|---|---|
| 归档证据按哈希复制进新 Run 的只读输入，不成为新产出 | `tests/test_super_link_handoff_boundaries.py::test_recovery_stages_verified_copies_for_the_new_run` | `inputs/recovery/<hash16>-report.md` 内容一致；新 Run 的 `outputs/` 无同名文件 |
| 成员产物经 `publish_handoff` → `submit_report` 附件链仍可用 | `...::test_recovery_member_publishes_a_file_and_submits_it_as_attachment` | 白名单不放宽也能交付 |
| 恢复 Run 的登记可走通且幂等 | `...::test_recovery_run_registration_replays_without_a_second_message` | 契约 `task_kind == "recovery"`、`parent_run_id` 指向来源；同 key 两次返回同 `message_id`；该 Run 名下消息数 1；`super_link_execution` 为 0；outbox 仍 1 行 |
| 恢复 Run 在 v3 下完成"准备 → 登记 → 幂等重放" | `...::test_recovery_run_prepares_and_registers_v3_evidence` | 白名单与观察者均放行 `prepare_super_link_evidence`；从 `inputs/recovery/` 取回归档字节装包；v3 登记成功、重放同 `message_id`；包仍 1 个、尝试预算 1 次、执行记录 0 |
| 重放不重复派发，来源不被改写 | `...::test_handoff_recovery_replays_once_and_leaves_the_origin_untouched` | 同 `idempotency_key` 返回同一结果；消息/证据/artifact 计数与状态逐项不变；来源 Run 仍 `completed`、文件字节不变；outbox 恒 1 行 |
| 交接工具本身在恢复期可用 | `...::test_recovery_blocks_business_side_effects_at_every_turn` | `register_super_link_delivery` / `resolve_super_link_handoff` / `publish_handoff` 放行 |

拒绝路径：

| 期望 | 测试 | 断言要点 |
|---|---|---|
| 副作用工具在恢复 Run 的每一轮都被拦，而非只在首轮 | `...::test_recovery_blocks_business_side_effects_at_every_turn` | `submit_watch_intents` 两次（第 1、6 轮）都 `skip_is_error`；`bash` / `run_python_code` 不在白名单 |
| 只认元数据判定恢复 | `...::test_recovery_tool_filter_reads_run_metadata` | 非恢复契约不启用过滤 |
| 归档字节被改动时拒绝复用 | `...::test_recovery_rejects_a_mutated_artifact` | `recovery_evidence_mutated` |
| 同一义务不能开第二个恢复 Run | `...::test_handoff_recovery_replays_once_and_leaves_the_origin_untouched` | 换新 key → `handoff_recovery_exists` |
| 义务过期后不得复活 | `...::test_newer_review_blocks_the_old_recovery` | `stale_handoff_obligation`，且未产生恢复行 |
| 恢复 Run 的证据版本不随全局漂移 | `...::test_recovery_run_judges_registration_by_its_own_frozen_contract` | 冻结 0 拒 v3（`evidence_contract_not_advertised`）；冻结 3 拒 v1（`evidence_contract_required`）；两种情形都不产生消息 |

## 4. 第 1—3 项执行证据（2026-11-24）

### 4.1 `sl_0008 → sl_0009` 就地升级

- 门禁：该链走 `SL_TEST_PG_URL`（库名须含 `sl_evidence_test`），**不是** `tests/pg` 的
  `PG_INTEGRATION`／`SERVER_DATABASE_URL`；fixture 会 `DROP SCHEMA public CASCADE`。
- 隔离：新建一次性库 → 跑 → `DROP DATABASE`；未指向 `apodex`、`postgres` 或既有共享测试库。
- 结果：`tests/test_super_link_evidence_pg.py` **10 passed**（含新增的
  `test_sl_0009_upgrades_existing_finalizations_in_place`）。
- 变异：把 `register_from_worker` 改读全局配置 → 新测试失败
  （旧 Run 的 v1 登记被误判为 `evidence_contract_required`），证明测试守的是冻结版本。

### 4.2 普通／旧版工具与提示词基线

- `super_link_tool_names(...)` 从 `server/worker.py` 的内联块提取为纯函数，worker 改为调用；
  顺序、去重与"非法 channel 回退 legacy"语义不变。
- 结果：`tests/test_handoff_controller.py`（37）＋ `tests/test_super_link_handoff_boundaries.py`（17）
  ＋ `tests/test_super_link_evidence_register_tool.py`（22）＋ `tests/test_super_link_evidence_prepare.py`（14）
  = **90 passed**。

### 4.3 恢复 Run

- 结果：新增 4 条（含 1 条参数化），覆盖上表允许与拒绝两向。
- 修复（2026-11-24，P1）：`RECOVERY_ALLOWED_TOOLS` 原先缺少 `prepare_super_link_evidence`，
  导致 v3 恢复 Run 既拿不到准备工具、调用也会被观察者拦下，只能交付无包声明。
  现已在同一白名单中放行该工具；宿主的版本（channel 广告 `evidence_version >= 3` 才路由
  `prepare_evidence`）、权限（运行中、空间可写、研究未删）、来源（来源类型与哈希必须来自
  来源 Run 的归档账本）与预算（尝试次数、包数、扫描字节）门禁均未放宽。
- 变异（白名单）：删去该条目 → `test_recovery_run_prepares_and_registers_v3_evidence` 失败
  （`assert "prepare_super_link_evidence" in RECOVERY_ALLOWED_TOOLS`），说明 P1 有回归守卫。
- 变异（幂等）：把 `service.register` 的重放识别改成恒不命中 →
  `test_recovery_run_registration_replays_without_a_second_message` 失败
  （`UNIQUE constraint failed: super_link_messages.source_run_id, registration_key`），
  说明该测试真正守幂等，而非只走通。
- 全量回归（P1 修复后重跑）：`uv run pytest tests -q -k "super_link" --ignore=tests/pg`
  → **329 passed, 11 skipped**。
  `--ignore=tests/pg` 是因为 `tests/pg/test_super_link_stream.py` 与 `tests/test_super_link_stream.py`
  同名导致收集冲突，属既有问题。

## 5. 未覆盖与风险

| 项 | 状态 | 说明 |
|---|---|---|
| 恢复 Run × v3 成功登记（带包） | 已覆盖（2026-11-24） | 见 §3.4 `test_recovery_run_prepares_and_registers_v3_evidence`；此前的"未覆盖"实为白名单缺口，已修 |
| `sl_0009` 进入 CI | 未覆盖 | 依赖可选的 `SL_TEST_PG_URL`；无该变量时整文件 skip |
| 真实 worker 子进程的工具注入 | 未覆盖 | 目前以纯函数单测＋`_launch` argv 断言代替，未起真实子进程观察工具解析 |
| 真实模型端到端 | 未覆盖 | 本轮全部为确定性测试，不能代表模型行为 |
| 双进程并发（PG 行锁） | 部分覆盖 | `tests/test_super_link_evidence_pg.py` 有并发档，但本轮未全部复跑 |
| `restore_mode` 下的恢复拒绝 | 已覆盖（既有） | `tests/test_super_link_recovery.py::test_owner_api_status_privacy_recovery_and_disabled_isolation` |

## 6. 复跑命令

```bash
# 第 1 项：只能在一次性库上跑（会清空 public schema）
docker exec <pg> psql -U postgres -c "CREATE DATABASE sl_evidence_test_<ts>"
SL_TEST_PG_URL="postgresql+asyncpg://<user>:<pwd>@localhost:5432/sl_evidence_test_<ts>" \
  uv run pytest tests/test_super_link_evidence_pg.py -q
docker exec <pg> psql -U postgres -c "DROP DATABASE sl_evidence_test_<ts>"

# 第 2、3 项
uv run pytest tests/test_handoff_controller.py \
  tests/test_super_link_handoff_boundaries.py \
  tests/test_super_link_evidence_register_tool.py \
  tests/test_super_link_evidence_prepare.py -q

# 更宽的回归
uv run pytest tests -q -k "super_link" --ignore=tests/pg
```

状态裁决：任务 03 仍为进行中。本文档通过只表示上述定向断言可复跑，
不代表端到端、部署或业务库迁移已验证。

## 7. 与任务 03 核销的分界（2026-11-24）

任务 03 的核销表按 13 项汇总（原清单最后两条合并为第 13 项），本文档只覆盖其中**有可复跑断言**的部分。
逐项判定记录在 `.scratch/super-link-evidence-delivery/issues/03-workflow-and-registration.md` §核销，
此处只留结论：

| 结论 | 条目 |
|---|---|
| 已满足（12，代码层定向范围） | 1 正文保真、2 超预算、3 内核及 Web 接线差分、4 专属契约、6 完成条件、7 登记、8 超时/取消与关闭窗口、9 恢复、10 Single 回复、11 兼容、12 声明、13 正文与重试修订 |
| 部分满足（1） | 5 受控来源前置已验，E01 实际完成路径归任务 06 |
| 无已确认未实施项 | 施工项 6 已落地（见下）；其余补测仍可能暴露实现问题 |
| 归任务 06（不另计施工项） | E01 真实模型完成路径；E03 普通 Team/Single 工作流内部整体回归及无 schema 部署验证。定向差分不替代这些端测 |

施工项 6 的完成条件不是提示词摆字，而是 `HandoffController` 与真实完成工具的行为：
`_completion_note()` 只在该 Run 冻结 `evidence_version >= 3` 且本轮必须交付时追加
"选材 → 准备 → 登记"；`_available_tools()` 在准备被预算/暂停拒绝后撤下该工具；
`HandoffObserver.on_tool_result` 记录停止原因并拒绝重复准备。
**停止准备不是完成凭据**：`agent_team.delivery` 与观察者都只认 `resolved`/`exhausted`，
停止后必须由宿主确认结束/异议，或走有界耗尽并在看板留下 `blocked` 缺口。
停止后的引导由 `stopped_guidance()` 单一来源生成，窗口提示与重复调用的 `skip_with_result`
共用同一段；它不会因准备被拒而建议改用 `no_material_facts`。
"自动进入耗尽"由既有 `test_deadline_clamps_handoff_and_restores_final_answer_reserve` 覆盖，
本矩阵只声称"耗尽之后"的行为。

覆盖：`test_v3_completion_condition_names_preparation_and_registration`、
`test_legacy_completion_condition_is_byte_identical`、
`test_delivery_completion_needs_registration_not_preparation`、
`test_prepare_refusal_closes_the_preparation_window`，以及真实工具的
`test_team_delivery_refuses_while_the_obligation_is_pending`、
`test_stopped_preparation_does_not_unlock_team_delivery`、
`test_bounded_exhaustion_allows_prose_and_stays_unconfirmed`、
`test_host_confirmed_end_unlocks_team_delivery`、
`test_single_window_closes_on_a_confirmed_receipt`。
施工项 6 已按复核结论记为"代码层复核通过"；其耗尽结论只覆盖"截止时间已过 → `offer()`
自动进入耗尽"，不等同于宿主网络不可达的故障注入。

因此本文档**不能**被引用为"任务 03 验收通过"；它证明的是版本冻结、四类 Run 的能力面、
恢复复用与幂等这些定向边界。端测与普通模式调用基线仍待任务 06。


## 8. 正文与关闭路径复核（2026-11-24）

| 边界 | 复跑用例与断言 |
|---|---|
| 正文保真 | `tests/test_super_link_evidence_register_tool.py::test_registered_body_is_preserved_byte_for_byte`：提交、落库、解析、重放的 UTF-8 字节相同；多一个尾随空格拒绝重放 |
| 超时与外部取消 | `tests/test_super_link_evidence_hardening.py::test_timeout_aborts_work_and_leaves_no_package` 与 `tests/test_super_link_evidence_review2.py::test_external_cancel_stops_work_and_cleans_up`：阶段二工作线程收敛后无包/目录，attempt 为 timeout/prepare_timeout 或 rejected/prepare_cancelled，finished_at 非空、额度保留 1 |
| 登记窗口关闭 | hardening 中 `test_registration_closed_keeps_committed_package_and_message` 与 `test_wind_down_refuses_registration_and_keeps_committed_facts`：分别改变前置，拒绝新登记；消息/证据/包数量及包绑定、消息状态、outbox 不变 |
| 发布前置独立 | hardening 中 `test_wind_down_leaves_each_publication_precondition_independent`：退出见证、运行终态、连续性分别失效时返回对应错误，消息仍 registered，无 outbox/receipt |
| Single 正式回复 | register_tool 中 `test_single_reply_registers_the_package_and_certifies_the_handoff`：原始交付接收、回复契约、in_reply_to/request_id、宿主回执与包绑定；此前已复核，不表示事实核查通过 |

复核方执行上述 hardening、review2、register_tool 三文件：**56 passed in 13.31s**。
本轮未独立复跑 464 项宽回归或 PG。没有生产代码改动、业务库操作或部署；
任务 03 继续进行中，不能据此宣称真实 Worker、模型或上线验收通过。


## 9. 真实宿主历史读取与暂存（2026-11-25）

新增 `test_plain_run_wiring_baseline.py::test_host_stages_the_session_carrier_without_turns_under_both_settings`：
同一 session 同时保存合法连续性载体和独特 turns 标记，经真实 `_spawn → _launch` 读取、暂存；
在子进程创建边界验证 `prior_conversation.json` 与载体逐字节相同，文件与 argv 均无 turns 标记，
无协作 channel，两种开关观测相同，普通 Run completed 且原载体 head 不变。
测试不替换历史读取/暂存/普通入库函数；仅模拟外部进程、凭据与监控 socket。

复跑：

```bash
uv run pytest tests/test_plain_run_baseline.py tests/test_plain_run_wiring_baseline.py tests/test_super_link_evidence_register_tool.py tests/test_context_inheritance.py -q
```

**120 passed in 6.74s**；Ruff check / format --check 通过。进程内注入额外 turns 文本到暂存结果，
新增用例在字节相等处按预期失败；恢复后通过，未修改生产代码。
旧收尾用例中的 `_ingest_conversation` 被 mock，只证明调用选择；不得写成其真实入库已执行。
施工项 3 的约定内核/接线差分已核销；普通 Team/Single 工作流内部、真实模型和无 schema 部署
仍待任务 06。任务 03 未标记整体完成，未访问业务库、未部署。
