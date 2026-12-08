# 旧系统二：投研 Web、Super-link 与监控

[旧项目总入口](../README.md) · [跨项目计划](../plan-index.md) · [Pi 重构](../../refactor/README.md)

本目录覆盖现有投研工作台、业务流程、前后端交互、Super-link、行情监控与持久化设计，以及对应规格和历史验收证据。

- [产品需求](product-requirements.md)、[业务流程](business-process.md)、[技术架构](tech-stack.md)。
- [工作台交互](design/investment-research-workbench-prd.md)、[Web 业务数据](design/web-business-data-prd.md)。
- [Super-link 需求](design/super-link-prd.md)、[技术设计](design/super-link-technical-design.md)、[通信实施计划](plan/super-link-communication-foundation.md)。
- [监控技术方案](design/monitoring-technical-plan.md)、[Agent 价格监控](design/agent-driven-price-monitoring.md)。

`spec/` 保存旧 Super-link 规格及本地证据，沿用既有 Git 忽略规则。新 Pi 的结果、归属、启停与恢复要求见重构 PRD，旧页面和交易字段不自动成为新产品约束。
