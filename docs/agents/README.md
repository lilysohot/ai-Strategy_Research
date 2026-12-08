# Agent 文档阅读与维护入口

[新旧总导航](../README.md) · [仓库指引](../../AGENTS.md)

## 按任务选择资料

1. **Pi 重构、新投研功能或迁移设计**：先读[重构入口](../refactor/README.md)、[PRD 总入口](../refactor/prd/pi-research/README.md)和[AI 交接指南](../refactor/prd/pi-research/delivery/ai-implementation-guide.md)，再查模块对应的最新确认、共用契约、子 PRD、验收和 ADR。
2. **现有系统维护、回归或历史问题**：从[旧项目入口](../legacy/README.md)选择 `framework/`（框架）、`web/`（Web/Super-link）或 `data/`（语料数据），再核对源码和证据。
3. **跨新旧迁移**：同时读取新需求和[兼容性评估](../refactor/prd/compatibility-assessment.md)，记录复用、改造、兼容保留与退役候选；以验证证据确定实现状态。

最新明确的用户确认在其适用范围内优先。原始访谈、PRD、候选参数、技术核查和测试记录有不同作用；冲突时标出来源及范围，更新对应权威页。目录归档不构成实施、测试、上线或退役批准。

## 领域、规格和工单

- [领域说明](domain.md)：根目录 `CONTEXT.md` 分别保留新旧业务语义；Pi ADR 在 `docs/refactor/adr/`，逐份读取状态。
- [本地工单规则](issue-tracker.md)：Spec 与独立工单保留在 `.scratch/<feature-slug>/`。Pi 规格位于 `.scratch/pi-research*/`，须核对是否跟上 PRD。
- [分诊标签](triage-labels.md)：沿用五种角色标签。

## 更新完成条件

- 新需求、调研和决策落在 `docs/refactor/`；旧系统维护记录按归属落在 `docs/legacy/framework/`、`docs/legacy/web/` 或 `docs/legacy/data/`；共用 Agent 约定落在 `docs/agents/`。
- 移动文件时同步总导航、目录入口、链接、Agent 指引，以及实际读取路径的配置或检查脚本。
- 原始证据与冻结清单保留内容；历史路径通过[迁移说明](../path-migrations.md)查找。历史操作记录不作为本轮待执行指令。
- 交付时区分文档检查、未执行的运行验证和既有缺口；不因搬迁更改验收结论。
