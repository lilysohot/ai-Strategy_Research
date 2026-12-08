# 新重构：Pi 投研运行时

[新旧总导航](../README.md) · [旧系统对照](../legacy/README.md) · [Agent 阅读规则](../agents/README.md)

本目录集中保存 2026-12 Pi 投研重构资料。目标是以 Pi 替换新研究路径的 Frontier 自研执行底座；目录归类不表示替换已经完成。

| 内容 | 入口 | 用途 |
| --- | --- | --- |
| 当前需求 | [Pi PRD 总入口](prd/pi-research/README.md) | 父能力、子 PRD、共用契约、验收与原话优先级 |
| AI 开发交接 | [实施指南](prd/pi-research/delivery/ai-implementation-guide.md) | 阅读顺序、依赖、就绪矩阵与完成标准 |
| 最新确认 | [2026-12-08 问答](raw/2026-12-08-pi-research-grill-with-docs-record.md) | 已回答 Q1–Q12 与未回答提案的边界 |
| 上一轮确认 | [MATT 问答](raw/2026-12-07-pi-research-grill-me-record.md) / [需求摘要](raw/2026-12-07-pi-research-requirements.md) | 业务来源与演变；不同轮次 Q 编号分别引用 |
| 底座核查 | [替换核查](research/2026-12-07-pi-runtime-replacement-findings.md) / [版本与接口](research/2026-12-07-pi-integration-version-check.md) | 事实、候选接入方式及未验证项 |
| 数据与环境 | [数据及测试就绪](research/2026-12-07-pi-data-test-readiness.md) / [中间件就绪](research/2026-12-07-pi-middleware-prd-readiness.md) | 数据源、PostgreSQL、Redis 与测试边界 |
| 领域决策 | [数据权威分工](adr/0001-research-data-authority.md) / [阈值人工停用权限](adr/0002-threshold-manual-stop-authority.md) | 分别保留 proposed / accepted；业务规则确认不等于实现验收 |
| 早期重构资料 | [候选 PRD](prd/investment-research-runtime-prd.md) / [兼容性评估](prd/compatibility-assessment.md) / [反方审查](research/2026-12-07-pi-research-adversarial-review.md) | 演变和核查依据，与旧项目资料分开 |

新产品行为与验收写入 `prd/pi-research/`，原始回答留在 `raw/`，技术事实写入 `research/`，领域决策写入 `adr/`。技术规格、切片和单项工单继续使用根目录 `.scratch/pi-research*/`。旧实现通过 `../legacy/` 引用，说明复用与验证边界。

接手时先核对最新原话与PRD的一致性。2026-12-08已在此最新目录下完成当前34份PRD文档、7份Spec与切片预览的0.3同步，见[审阅与验证记录](prd/pi-research/review-status.md)。同步保留各项候选、技术实测和手动核验前置，不代表实施、上线或旧项目退役批准。
