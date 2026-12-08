# 旧项目：现有 FrontierAgent 系统资料

[新旧总导航](../README.md) · [Pi 重构目标](../refactor/README.md) · [原完整索引](reference-index.md)

这里保存 Pi 重构前的系统文档，分别存入 [framework/](framework/README.md)、[web/](web/README.md)、[data/](data/README.md) 三个目录。每个目录内部保留适用的 `plan/`、`design/` 等分类；跨系统计划通过[统一计划索引](plan-index.md)引用，正文只保留一份。

| 旧系统工作线 | 主要入口 |
| --- | --- |
| FrontierAgent 框架、工作流、CLI/TUI 与评测 | [框架](framework/framework.md)、[工作流](framework/workflows.md)、[安装](framework/install/README.md)、[TUI 中文指南](framework/tui-user-guide.zh-CN.md)、[评测](framework/eval.md) |
| 投研 Web、业务流程、Super-link 与监控 | [产品需求](web/product-requirements.md)、[业务流程](web/business-process.md)、[技术架构](web/tech-stack.md)、[Super-link](web/design/super-link-prd.md)、[计划索引](plan-index.md) |
| 语料、研究材料与数据链路 | [语料检索](data/corpus-retrieval.md)、[入库操作](data/corpus-ingestion-operations.md)、[数据闭环计划](data/plan/claims-market-closed-loop-plan.md)、[语料重构设计](data/plan/corpus-ingestion-rebuild-architecture.md)、[清洗与验证](data/data_clean_dos/README.md) |

这些资料用于维护现有代码、解释历史结果，以及评估新路径的复用和兼容性。`legacy` 不意味着功能已下线，也不把原来有效的旧系统维护约束作废。

文档中的“当前有效”“唯一真源”“已完成”保留原工作线、记录日期和验收范围。维护旧系统时核对源码与证据；实现 Pi 新路径时采用[重构 PRD](../refactor/prd/pi-research/README.md)中的对应要求，逐项判断旧契约是否适用。

证据文件、清单和日志保留原始字节，其中可能仍写有迁移前路径。按[路径迁移说明](../path-migrations.md)定位；复核历史提交时使用该提交中的原路径。
