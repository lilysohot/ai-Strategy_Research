# Pi 投研重构：细颗粒度 PRD 总入口

版本：0.3 / 2026-12-08。状态：按最新docs/refactor目录及两轮确认同步的AI开发用需求/规格包；业务主干已有记录，剩余规则与技术实测仍有明确门槛，不是编码完成记录。

用户本轮要求以最新整理的文档为准，全面同步PRD各子文档与旧Spec；仅管理本次Pi重构相关内容。后端复用现有Docker PostgreSQL和Redis。已确认业务规则继续有效；技术方案、参数及工单拆分不因写成文件自动获批。本轮深化PRD与只读核查，不安装Pi、不改业务代码、不迁移数据库、不启动部署。

## 从哪些维度拆解

按“业务能力→员工可独立验收的流程”拆功能，不按前端/后端/数据库分成互相等候的孤岛。每个流程再说明身份与权限、输入和时点、操作与输出、状态与竞争、持久化审计、异常恢复、页面表现、测试及规则门槛。

共用契约集中定义跨模块不变量；纵向交付顺序规定先后；验收索引把原始确认、PR、子PRD、AC、操作、页面和端到端测试贯通。物理表、HTTP路径、类名与实现工单仍归后续Spec/工单，不冒充用户已确认的产品需求。

本目录共34份Markdown：6份父能力PRD、17份子PRD、4份共用契约、2份验收目录、1份AI交付指南，以及总入口/参数/追溯/验证记录4份管理文档。包含138条细化验收（130条业务+8条基础设施）及16个端到端场景；不是已通过测试数。

## 目录层级与阅读顺序

```text
pi-research/
├── README.md                         总入口、范围与证据优先级
├── 01-manual-runtime.md … 06-migration-acceptance.md  六个父能力与原PR编号
├── contracts/                        跨模块产品合同
│   ├── domain-and-state.md            对象、字段、状态、竞争裁决
│   ├── operations.md                  16项公开操作及失败语义
│   ├── screens.md                     9个页面及交互/空错状态
│   └── middleware-and-environments.md Docker PG/Redis/DuckDB、隔离与持久性
├── runtime/                          个人控制；请求与队列；执行与重试（3份）
├── data/                             身份时间；账户；策略回测；计算证据（4份）
├── results/                          发布；采纳历史；有效性复核（3份）
├── automation/                       触发合并；恢复补齐；阈值（3份）
├── evaluation/                       配对协议；质量覆盖（2份）
├── migration/                        Pi执行；兼容切换（2份）
├── acceptance/                       端到端场景；细化覆盖索引
├── delivery/ai-implementation-guide.md 开发阅读顺序、依赖、就绪矩阵和完成标准
├── parameters.md                     P01–P15逐项确认状态与剩余候选
├── traceability.md                   原33项PR及两轮确认逐题追溯
└── review-status.md                  分轮次记录文档检查及未实测边界
```

**AI接手先读：[交付指南](delivery/ai-implementation-guide.md) → [对象状态](contracts/domain-and-state.md) → [操作](contracts/operations.md) → [页面](contracts/screens.md) → [中间件](contracts/middleware-and-environments.md)，再进入具体子PRD。**

[17份子PRD与验收覆盖索引](acceptance/coverage-map.md) · [16个端到端场景](acceptance/end-to-end.md)。父能力入口如下，7份Spec及1份切片预览已同步至0.3，覆盖子流程、公共契约与最新确认；逻辑设计不冒称已实施或全部参数已冻结：

| 能力 | 产品需求 | 实现规格 | 候选切片 |
| --- | --- | --- | --- |
| 手动运行、归属、停止与异常 | [手动研究](01-manual-runtime.md) | [SPEC-03 运行](../../../../.scratch/pi-research-manual/spec.md) | S02、S04、S06 |
| 数据、账户、版本与固定计算 | [策略与数据](02-data-strategy.md) | [SPEC-02 策略](../../../../.scratch/pi-research-data-strategy/spec.md) | S01、S03–S05 |
| 结果、采纳、复核与有效性 | [结果管理](03-results-review.md) | [SPEC-04 结果](../../../../.scratch/pi-research-results/spec.md) | S04、S05、S07 |
| 自动事件、恢复与阈值 | [自动监控](04-monitoring-automation.md) | [SPEC-05 自动研究](../../../../.scratch/pi-research-automation/spec.md) | S08–S10 |
| 配对评价与质量覆盖 | [效果评价](05-evaluation.md) | [SPEC-06 评价](../../../../.scratch/pi-research-evaluation/spec.md) | S11 |
| Pi 替换、兼容与回退 | [迁移验收](06-migration-acceptance.md) | [SPEC-07 迁移](../../../../.scratch/pi-research-migration/spec.md) | S01、S12 |

当前规格：[SPEC-01–07编号总目录](../../../../.scratch/pi-research/README.md) · [0.3公共Spec](../../../../.scratch/pi-research/spec.md) · [逐题及验收追溯](traceability.md) · [规则参数包](parameters.md) · [0.3切片预览](../../../../.scratch/pi-research/slice-plan.md)。当前产品交付顺序见0.3交付指南，两者映射已列明，不是两套已发布工单。

本轮完成范围、静态检查及未执行事项见[审阅与验证记录](review-status.md)。Spec保存于仓库约定的本地.scratch目录，当前被Git忽略；不表示已提交或已发布工单。

PRD 负责“用户需要什么、如何验收”；Spec 负责“模块职责、Interface、状态与失败契约”；单项工单负责“一次可交付的完整行为及其阻塞关系”。多对多映射不是重复复制三套需求，也不是每个 PRD 必须恰好对应一张工单。

## 产品目标与一期范围

让员工启动本人的 Pi 研究运行，围绕上证指数开展手动或受控自动研究，得到带时点、证据、策略版本、分歧及失效条件的可解释判断，并保存采纳历史。

- 标的：上证指数，日线/周线研究及实时价格监控；指数标识映射和工具接入属于同一方案，不另开产品路线。
- 首期先完成手动研究并核验，再开发自动研究；自动规格可以提前整理。“策略先行”已确认，具体首策略与一策略首闭环上线未获批准。
- 工具/行情和策略定义、回测可共用；账户、研究、结果、启用选择、自动开关及阈值按员工归属。
- Pi 替换新路径的 Frontier Agent 执行底座；确定性计算、可靠任务、授权与结果发布由业务程序约束。
- Pi 主结论与固定汇总并列可见，保留研究增益尚未验证标记；工程闭环不证明方向有效性。

一期非目标：自动交易、具体下单数量/价格、ETF 映射、高频交易、跨员工研究分享、协作审批、角色等级建设、Agent 自行发布启用策略、全量补建监控缺口跨越事件、异常 Run 中途续跑、立即删除旧系统。

## 资料优先级与历史关系

1. 用户最新逐题确认：[2026-12-08 本轮 Q1–Q12 及查重记录](../../raw/2026-12-08-pi-research-grill-with-docs-record.md)，结合[2026-12-07 MATT Q1–Q56 原话](../../raw/2026-12-07-pi-research-grill-me-record.md)、[需求摘要](../../raw/2026-12-07-pi-research-requirements.md)使用。两轮编号分别引用；本轮 Q13–Q21 是未回答提案。新确认按明确范围优先，不能继续把已确认部分一概标为候选，也不能将验证用配置提升为生产批准。
2. 本目录将确认内容转为编号基线；出现不一致时回查原话，不能用新文档覆盖用户选择。
3. 技术事实：[底座替换核查](../../research/2026-12-07-pi-runtime-replacement-findings.md)、[Pi 版本与接口核查](../../research/2026-12-07-pi-integration-version-check.md)、[数据与测试就绪核查](../../research/2026-12-07-pi-data-test-readiness.md)。
4. [旧候选 PRD](../investment-research-runtime-prd.md)、[兼容性评估](../compatibility-assessment.md)、[反方审查](../../research/2026-12-07-pi-research-adversarial-review.md)继续保留为历史及证据，未经重新确认的建议不自动生效。
5. [领域词汇](../../../../CONTEXT.md)只描述业务语言；旧工作台词汇不强加给新路径。[数据 ADR](../../adr/0001-research-data-authority.md)仍是 proposed，本轮未将其升级 accepted。

2026-12-08 领域同步：[人工停用阈值后的许可边界](../../adr/0002-threshold-manual-stop-authority.md)已记录为 accepted；有效性无法确认、阈值自动更新许可、效果观察协议已纳入词汇。最新用户明确“手动研究核验后再开发自动研究”；本次已同步参数包、全部子PRD、公共契约、验收及旧Spec；旧轮次的待决标签保留为历史，不作为用户尚未回答的证据。

旧稿的事件优先、单链 Run/采纳状态、未完成任务自动恢复、固定汇总作为唯一主结论均以本轮明确规则修正。历史环境描述不当成今天状态：例如旧“未找到 Node”不足以证明没有安装。

## 三道门槛

| 门槛 | 关闭条件 | 谁处理 | 不满足时 |
| --- | --- | --- | --- |
| G1 技术就绪 | 固定 Pi ref/依赖及实际接口；验证指数/DuckDB访问与身份时间；登记隔离 PG/Redis 及安全故障域 | 助手调查并给证据 | 可继续规格、夹具和受控验证；不得声称实际链路可运行 |
| G2 规则参数 | P01–P15 按所属能力提出依据、测试与代价；业务/成本参数集中确认；影响范围受控 | 助手提案，用户确认必要选择 | 未确定部分显式标候选，不以默认值偷偷投产 |
| G3 工单与切换 | 先批准切片粒度与依赖再发布工单；上线前完成真实验收、回退演练及放量决定 | 本轮先提交拆分审阅 | 不创建可领取实施工单、不部署 |

G3 的“切片批准”与“上线批准”是不同检查点：批准工单拆分不代表允许立即上线。每项工作只被实际相关门槛阻塞，不让全部参数阻塞无关的只读研究。

## 开发就绪与下一阶段

业务访谈不再逐题延伸。按[就绪矩阵](delivery/ai-implementation-guide.md)核实技术与剩余规则；可测试公式、已确认汇总/失效/许可原则及v0评价协议不再整包追问，只集中审阅未定真值表、回测假设、条件细则、阈值护栏与生产预算。未确认项只阻塞相关正式能力，不阻止独立的状态、版本、授权与受控测试开发。

本轮产物为34份PRD文档、7份同步Spec及1份切片预览，未发布工单。通过拆分关卡后，逐项工单写入对应.scratch/pi-research-<feature>/issues/NN-<slug>.md；不在docs/refactor/prd混入实现工单，也不生成一个大tickets.md冒充独立任务。
