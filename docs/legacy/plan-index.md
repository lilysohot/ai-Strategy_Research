# 投研平台计划与设计索引

本页属于[旧系统资料](README.md)。下文“当前有效”指旧系统对应工作线，不表示 Pi 重构的实施优先级；新路径见[Pi 重构入口](../refactor/README.md)。

本索引汇总三个旧系统的实施设计、执行顺序和进度记录；正文分别保存在对应子目录。产品范围、状态语义与验收口径分别以
[产品需求基线](web/product-requirements.md) 和 [业务流程](web/business-process.md) 为准。

## 当前有效计划

| 文档 | 当前职责 |
|---|---|
| [Super-link 角色动态与专属输出实施计划](web/plan/super-link-agent-studio-output.md) | 2026-11-22 v0.1，待实施；整理角色接线、任务分轮、Team 成员输出、核查边界、审批状态、动画及归档恢复的实施顺序与验收要求；保留现有接口，不替代 SSE 执行台账 |
| [Super-link 基础通信与 SSE 执行计划](web/plan/super-link-communication-foundation.md) | 2026-11-20 v0.6，PR-SL-01；§12—§19 保存通信、入口、控制及启停证据；§20 是 SSE-T01—T07 的唯一执行台账，T01 契约与来源盘点设计完成，T02—T07 待开始；不自动启动服务或迁移业务库 |
| [Super-link 证据契约（v3）验收矩阵](web/plan/super-link-evidence-acceptance.md) | 2026-11-24 v0.1，任务 03 进行中；按普通／旧版／v3／恢复四类 Run 分列允许与拒绝路径及对应测试；第 1 项 sl_0009 就地升级、第 2 项工具与提示词基线、第 3 项恢复复用与幂等已定向通过；未做端到端、未部署、未迁移业务库 |
| [corpus_search 与 corpus_fetch 上下文精简](data/plan/corpus-context-and-report-delivery-optimization.md) | 2026-11-11 v2.2，待实施；PR-DATA-01/12、PR-OUT-06/07。首阶段仅裁切元数据，不强制新增 fetch；明确存储和原文读取链路，纳入轻量性能对比，导航模式按场景验证后启用 |
| [search 与 fetch 内容保留优化讨论稿](data/plan/corpus-search-evidence-delivery-redesign.md) | v1.4；2026-10-23 查询相关展示选择已本地实现，129 项回归及固定句柄回放通过；未重启服务，直接证据交付与上下文索引仍待实施，Claims/items 暂缓 |
| [资料库研究链路改造](data/plan/corpus-research-chain-redesign.md) | 较早的完整架构讨论，非本轮实施清单；当前范围以 search/fetch 讨论稿为准，Claims/items 与团队改造暂缓 |
| [Web 同一研究逐轮切换 Agent 模式](web/plan/web-agent-team-run-mode.md) | 2026-10-24 v3.10，PR-RUN-08；§19 简单单轮/停止通过，§20 复杂工具任务尚未通过；T03 输入截断标记、T04 bwrap DNS/uv 运行环境已修复并经真实工具局部验收，T01/T02/T05—T08 及完整发布链仍待完成。近期先补齐复杂单轮，再验收 §16 跨轮连续性；账户/计划继续暂缓，既有服务团队执行开关保持关闭 |
| [研报上下文向量检索小样本实施方案](data/plan/corpus-contextual-vector-retrieval-pilot.md) | §29 保留历史隔离检索验收；2026-10-22 原生混合检索已正式发布。§30 是后续上下文感知策略与执行入口：对象、关系、时间、条件及索引/返回两处接入，主验收为 search 内容充分性；本节待实施，Claims/items 暂缓 |
| [研究材料 × 同花顺数据 × 分析总计划](data/plan/claims-market-closed-loop-plan.md) | 当前唯一跨层进度真源；I0 细任务台账已回填：守卫已放行、I0A-1～5 与 I0-B 完成（M1/M2 达成），I1-1～I1-9 完成、F1—F7/R1—R6 整改收口后当前候选 i1-r3，**M4 已独立复核放行并由 U 签认（2026-09-16）**；I0-C（M3）待执行、I2 not_ready。R2 历史失败保留，R3 未开始 |
| [语料清洗、切块、入库与索引重构草案](data/plan/corpus-ingestion-rebuild-architecture.md) | 唯一当前基础链路候选设计 v1.1；I0-A/B/C 门后才冻结物理架构，I4 另核最新备份；强制零模型，I0-A/B 已完成、I0-C 待执行，业务新链未落地、未清库 |
| [语料重构任务分解](data/plan/corpus-ingestion-rebuild-tasks.md) | 执行分解 v1.1，含守卫、消费者接线、最终重验和条件切换；页首新增状态导航与每轮回填规则，状态裁决仍归总计划，不凭文件存在勾选完成 |
| [三类研报清洗与 R2 收口方案](data/plan/research-report-cleaning-scope-plan.md) | 公司/行业/宏观范围及 R2 语义交付设计，纪要退出默认处理及验收；来源到索引的细节与执行顺序以重构设计为准，不再将基础 PG 验证放在模型试验之后；功能未实施、模型预算未授权 |
| [清洗与入库回溯诊断](../../.scratch/corpus-evidence-pipeline/cleaning-ingestion-diagnosis-report.md) | 只读诊断：内容去重阻止重清洗发布、解析双路径、状态/定位及恢复缺口；建议局部重设计版本/准入/发布，不更换 PG，不以重入库代替 R2 修复；未实施 |
| [R2 局部重设计与 CLI 闭环计划](data/plan/r2-local-redesign-cli-closure-plan.md) | plan-v13阶段记录：P3-I人工通过，P4调用1/5后协议失败；最新边界与主链归并方向见总计划及下列归因评估，旧实验表/入口不要求永久兼容 |
| [P4归因与旧流程重整评估](../../.scratch/corpus-evidence-pipeline/r2-p4-root-cause-and-legacy-review.md) | 已完成诊断：实际模型错误、gold依赖、P2/P4接线断裂、G2/G6反例及旧模块/实验数据库重整范围；不表示已完成重构或业务验收 |
| [排除纪要后的测试结论](../../.scratch/corpus-evidence-pipeline/r2-nonminutes-report-v1.md) | 非纪要范围仍未通过：v13重评分24/25；当前P4为24义务、4合法/4非法/16未评估；55项基础工程测试通过，1项PG跳过，新增模型调用0 |
| [R2 P1 Interface 与验收契约](data/plan/r2-p1-interface-contract.md) | P1 前瞻设计冻结：有限候选不冒充已验证原子命题；终态、容量、运行时/开发评分分离；不是生产验收 |
| [Web 平台加固计划](web/plan/web-platform-hardening.md) | 历史实施与后续加固范围保留；2026-09-14 用户决定 Web 后续工作暂缓，先打通 CLI 数据链路 |
| [Web 业务页面交互任务清单](web/plan/web-business-ui-tasks.md) | v1.8 有效任务设计；2026-10-16 回填（§8）＋2026-10-14 回填（§7）：UI-01、02、04、06—10 已落地接真实 API，UI-03 部分（成交回填已通，列表/更正/建议价采纳未做）、UI-05 部分（无聊天写入路径）、UI-11 未验收；前端单测 96 passed、typecheck 通过 |
| [Web 业务数据持久化任务清单](web/plan/web-business-persistence-tasks.md) | v1.6 有效任务设计；2026-10-16 回填（§11，更正 §10“变更待实施”为已实施）＋2026-10-08 回填（§10）：DATA-00—15 服务端已实施并提交、最新业务提交 `6bb45fd3`（2026-10-14）；`tests/pg` 218 collected（2026-10-08 运行口径为 202 passed，两者谓词不同）；未部署 API、未迁移生产库 |
| [Web 运行存储与轨迹追溯缺陷修复报告](web/plan/web-runtime-trace-repair-report.md) | 2026-10-02 v1.5 批次收口；22 项中 19 项 closed，F12/F15/F20 主体已有实现、剩余项转后续；具体状态/证据以逐项工单为准，不等于新业务功能验收 |
| [Web 存储验证环境准备](web/plan/web-storage-validation-environment.md) | 优先复用现有服务；第二 API 用独立测试库，实例故障才另建实例/卷；配置、浏览器、真实 worker、清理及迁移门槛，尚未完成真实链路验收 |
| [Web 业务资料环境基线](web/plan/web-business-data-env-baseline.md) | DATA-00 台账（2026-10-02 只读核定：WSL API/前端、PG 18.6 `apodex`、运行根）、隔离规则、`tests/pg` 显式 PG 集成入口与后台 dispatcher/monitor 登记要求；独立测试库与受限角色已建立并逐批复用（§4.1—4.11），**后台受管进程仍未建立** |
| [Web 存储链路全面复核](web/plan/web-storage-chain-audit.md) | 17 层覆盖矩阵、源码证据、隔离复现与验收缺口；新增 29 个契约检查 26 失败/3 通过，已有相关回归 57 通过；不是生产验收 |

## 已实施的设计与决策记录

| 文档 | 读取目的 |
|---|---|
| [数据层架构](data/plan/data-layer-architecture.md) | 已有 PostgreSQL/zhparser 选型与历史实施记录；旧 schema/零调用方改动不约束本轮重构，新草案不冒充已实现 |
| [PostgreSQL 迁移记录](data/plan/pg-migration.md) | 已完成迁移、排序校准和回归过程 |
| [D2 Claims 设计](data/plan/d2-claims-design.md) | 已实施的 company/industry/macro 抽取基线 |
| [D2 Claims 优化记录](data/plan/d2-claims-optimization-plan.md) | 旧规则/金标与发布验收历史；剩余任务已迁移到当前总计划，不再维护第二套优先级 |
| [宏观契约专项记录](data/plan/corpus-macro-contract-implementation.md) | M1 模型、M2 适配器的实现记录；BLS 真实验收暂缓，原 M3—M6 不再作为研报主线 |
| [同花顺数据接入](data/plan/ths-market-data.md) | 已实施市场工具的边界、供应商契约与已知限制 |
| [CLI → Web 复刻](web/plan/cli-web-parity.md) | 已完成的实时、可观测、steer、审批和 revert 实施记录 |

## 历史计划与需求输入

这些文档可解释设计演进，但其“当前状态”和优先级不得覆盖产品需求基线：

- [Web 团队模式 v1.4](web/plan/web-agent-team-run-mode-v1-history.md)：双工作流与中性交接的历史方案，原存储设计、验收及工期不直接适用于 v3.0。
- [Web 固定主 Agent v2.1](web/plan/web-agent-team-run-mode-v2-history.md)：顺序团队研究阶段及灵活性评估的历史候选；用户澄清上下文标准后已由 v3.0 替代。
- [早期 Web 平台里程碑](data/plan/plan.md)：M0–M3 历史台账；M4 已迁移到新需求和闭环计划。
- [P0 投研内核](data/plan/p0-research-kernel.md)：早期最小资料库验收记录；页内进度为当时快照，已停止维护。
- [P1 语料规模化](data/plan/p1-corpus-scaleup.md) 与 [每日增量](data/plan/p1-daily-incremental.md)：历史数据运营输入，页内待办与状态不再维护。
- [投研双数据链路优化报告](data/plan/research-data-closed-loop-optimization-report.md)：形成闭环计划前的评审输入。
- [Web 语料库接入方案](web/plan/web-corpus-integration.md)：产品诉求已归并到 `PR-DATA-04`，原状态不再作为现状判断。

## 已失效

- [D2 Claims 质量加固旧清单](data/plan/d2-claims-quality-hardening-失效.md)
- [D2 Claims v2 旧设计](data/plan/d2-claims-v2-design-失效.md)

新增计划必须引用 `PR-*` 需求编号，并在页首声明“有效 / 已实施记录 / 历史 / 已失效”之一。计划完成后保留验证记录，但将后续工作迁移到新的唯一有效计划，避免同时维护多个待办真源。

2026-09-13：材料中的数字属于来源论据，不能自动成为数据层观测；政府数据和行情由用户确认的同花顺接口承担。
网页逐条复核不再是材料理解的前置。产品范围见 PR-DATA-09—12、PR-OUT-06—07。
