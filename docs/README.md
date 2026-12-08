# 文档导航：新重构与旧项目

先选择工作对象，再阅读对应目录中的需求、设计和状态记录。

| 工作对象 | 入口 | 适用范围 |
| --- | --- | --- |
| **新重构：Pi 投研运行时** | [重构资料](refactor/README.md) | 用户原话、PRD、技术核查、ADR 和 AI 开发交接；描述迁移目标，不代表已实现或上线 |
| **旧项目：现有 FrontierAgent 系统** | [旧项目资料](legacy/README.md) | 框架与 CLI/TUI、投研 Web/Super-link、语料与数据链路的文档、计划及证据 |
| **Agent 协作约定** | [Agent 阅读入口](agents/README.md) | 新旧资料选择、领域词汇、规格与工单位置、状态判定 |

```text
docs/
├── README.md          新旧总导航
├── refactor/          Pi 投研重构
│   ├── prd/           当前需求包与早期候选稿
│   ├── raw/           原始需求、逐题确认
│   ├── research/      技术与环境核查
│   └── adr/           领域决策，逐份保留原状态
├── legacy/            三个旧系统的资料
│   ├── reference-index.md  原完整文档索引
│   ├── plan-index.md  旧系统跨项目计划索引
│   ├── framework/    FrontierAgent 框架、CLI/TUI、工作流及评测
│   ├── web/          投研 Web、Super-link、业务与监控
│   └── data/         语料、研究材料、清洗入库与数据链路
└── agents/            共用的 Agent 协作约定
```

`legacy` 表示相对于 Pi 重构的旧系统，不表示代码已退役、资料全部失效或旧功能已停止运行。旧语料文档中也有“重构”字样，它们仍属于旧系统工作线；`refactor` 专指 Pi 投研重构。

重构内部也有早期草稿：[当前 PRD 总入口](refactor/prd/pi-research/README.md)说明最新确认、旧稿和候选规则的优先级。旧系统的“当前”“唯一真源”只在对应子系统及记录日期内成立。

规格和工单继续放在 `.scratch/<feature-slug>/`，领域词汇继续放在根目录 [CONTEXT.md](../CONTEXT.md)。整理不改变 PRD、Spec、工单的职责，也不改变批准、测试或部署状态。旧路径查询见[路径迁移说明](path-migrations.md)。
