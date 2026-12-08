# 需求、验收与访谈追溯矩阵

版本：0.3 / 2026-12-08。范围：12-07 MATT Q1–Q56、12-08 Q1–Q12，以及此前明确的产品范围/数据职责/反方两项原则。裸Q在旧表中仍指12-07；新轮次另表，不覆盖原始回答。

[总览](README.md) · [原话](../../raw/2026-12-07-pi-research-grill-me-record.md) · [切片预览](../../../../.scratch/pi-research/slice-plan.md)

## 0.3 细化追溯与规格同步

本页保留原33项PR/父AC与Q1–Q56的历史映射。新增17份子PRD、138条细化AC及16项端到端场景的关系见[细化覆盖索引](acceptance/coverage-map.md)；操作与页面编号见[公开操作](contracts/operations.md)、[页面合同](contracts/screens.md)。所有父PR均有子PRD覆盖，不重新编号已确认需求。

7份旧Spec与切片预览已按最新目录同步0.3；覆盖索引增加17个子流程到Spec的直接映射。当前阅读与交付依赖见[AI交付指南](delivery/ai-implementation-guide.md)，更新规格不表示编码或上线获批。

## 需求 → 验收 → Spec → 候选切片

33项需求与同后缀AC一一对应；实现切片可多对多。S01是事实研究，不能把其证据包当作功能AC通过；功能验收在对应实现及最终集成执行。

| 需求正文 | 验收 | Spec归属 | 候选切片 | 来源 |
| --- | --- | --- | --- | --- |
| [PR-RUN-01](01-manual-runtime.md#pr-run-01--个人启停与归属) | AC-RUN-01 | [手动研究与个人运行 Spec](../../../../.scratch/pi-research-manual/spec.md) | S02、S06 | Q9、Q12、Q44 |
| [PR-RUN-02](01-manual-runtime.md#pr-run-02--手动入口与资格) | AC-RUN-02 | [手动研究与个人运行 Spec](../../../../.scratch/pi-research-manual/spec.md) | S02、S04 | Q6、Q11、Q13 |
| [PR-RUN-03](01-manual-runtime.md#pr-run-03--执行输入固定) | AC-RUN-03 | [手动研究与个人运行 Spec](../../../../.scratch/pi-research-manual/spec.md) | S02、S04 | Q23、Q40、Q47；原始需求§5–7 |
| [PR-RUN-04](01-manual-runtime.md#pr-run-04--并发与排队) | AC-RUN-04 | [手动研究与个人运行 Spec](../../../../.scratch/pi-research-manual/spec.md) | S06 | Q40、Q41、Q47 |
| [PR-RUN-05](01-manual-runtime.md#pr-run-05--停止范围) | AC-RUN-05 | [手动研究与个人运行 Spec](../../../../.scratch/pi-research-manual/spec.md) | S06 | Q18、Q20、Q45、Q46 |
| [PR-RUN-06](01-manual-runtime.md#pr-run-06--异常与重试) | AC-RUN-06 | [手动研究与个人运行 Spec](../../../../.scratch/pi-research-manual/spec.md) | S06、S09 | Q25、Q46 |
| [PR-DATA-01](02-data-strategy.md#pr-data-01--标的身份与数据分工) | AC-DATA-01 | [数据、策略与账户快照 Spec](../../../../.scratch/pi-research-data-strategy/spec.md) | S01、S03 | 原始需求§6、§12–13 |
| [PR-DATA-02](02-data-strategy.md#pr-data-02--时间与适用性) | AC-DATA-02 | [数据、策略与账户快照 Spec](../../../../.scratch/pi-research-data-strategy/spec.md) | S01、S03、S07 | 原始需求§7、Q32 |
| [PR-DATA-03](02-data-strategy.md#pr-data-03--共用定义个人启用) | AC-DATA-03 | [数据、策略与账户快照 Spec](../../../../.scratch/pi-research-data-strategy/spec.md) | S03、S05 | Q10、Q13、Q22、Q23、Q56 |
| [PR-DATA-04](02-data-strategy.md#pr-data-04--三个固定基线与失败边界) | AC-DATA-04 | [数据、策略与账户快照 Spec](../../../../.scratch/pi-research-data-strategy/spec.md) | S03、S05 | Q13、Q29；原始需求§3–4 |
| [PR-DATA-05](02-data-strategy.md#pr-data-05--账户快照与隔离) | AC-DATA-05 | [数据、策略与账户快照 Spec](../../../../.scratch/pi-research-data-strategy/spec.md) | S04 | Q3、Q9、Q11；原始需求§5 |
| [PR-DATA-06](02-data-strategy.md#pr-data-06--外部资料与候选研究) | AC-DATA-06 | [数据、策略与账户快照 Spec](../../../../.scratch/pi-research-data-strategy/spec.md) | S04、S07 | 原始需求§4、§8；反方确认Q1；Q32 |
| [PR-RES-01](03-results-review.md#pr-res-01--主结论与分歧) | AC-RES-01 | [研究结果、采纳与有效性 Spec](../../../../.scratch/pi-research-results/spec.md) | S04、S05 | Q36、Q38 |
| [PR-RES-02](03-results-review.md#pr-res-02--发布与降级) | AC-RES-02 | [研究结果、采纳与有效性 Spec](../../../../.scratch/pi-research-results/spec.md) | S04、S05 | Q28、Q29、Q33 |
| [PR-RES-03](03-results-review.md#pr-res-03--完整版本采纳与更正) | AC-RES-03 | [研究结果、采纳与有效性 Spec](../../../../.scratch/pi-research-results/spec.md) | S04 | Q14、Q35 |
| [PR-RES-04](03-results-review.md#pr-res-04--后续版本与用途) | AC-RES-04 | [研究结果、采纳与有效性 Spec](../../../../.scratch/pi-research-results/spec.md) | S07 | Q26、Q32 |
| [PR-RES-05](03-results-review.md#pr-res-05--有效性独立检查) | AC-RES-05 | [研究结果、采纳与有效性 Spec](../../../../.scratch/pi-research-results/spec.md) | S07 | Q27、Q50 |
| [PR-RES-06](03-results-review.md#pr-res-06--置信与证据等级) | AC-RES-06 | [研究结果、采纳与有效性 Spec](../../../../.scratch/pi-research-results/spec.md) | S04、S05 | Q30 |
| [PR-AUTO-01](04-monitoring-automation.md#pr-auto-01--自动开关) | AC-AUTO-01 | [自动研究、恢复与价格阈值 Spec](../../../../.scratch/pi-research-automation/spec.md) | S08 | Q16、Q17、Q19、Q21、Q22、Q24、Q46 |
| [PR-AUTO-02](04-monitoring-automation.md#pr-auto-02--事件与真实跨越) | AC-AUTO-02 | [自动研究、恢复与价格阈值 Spec](../../../../.scratch/pi-research-automation/spec.md) | S08 | Q31、Q34；原始需求§2 |
| [PR-AUTO-03](04-monitoring-automation.md#pr-auto-03--排队合并与重叠去重) | AC-AUTO-03 | [自动研究、恢复与价格阈值 Spec](../../../../.scratch/pi-research-automation/spec.md) | S08 | Q41、Q47、Q48、Q49 |
| [PR-AUTO-04](04-monitoring-automation.md#pr-auto-04--恢复与数据补齐) | AC-AUTO-04 | [自动研究、恢复与价格阈值 Spec](../../../../.scratch/pi-research-automation/spec.md) | S09 | Q15、Q21、Q24、Q25、Q34 |
| [PR-AUTO-05](04-monitoring-automation.md#pr-auto-05--阈值归属与资格) | AC-AUTO-05 | [自动研究、恢复与价格阈值 Spec](../../../../.scratch/pi-research-automation/spec.md) | S10 | Q51、Q52 |
| [PR-AUTO-06](04-monitoring-automation.md#pr-auto-06--更新顺序与无可用阈值) | AC-AUTO-06 | [自动研究、恢复与价格阈值 Spec](../../../../.scratch/pi-research-automation/spec.md) | S10 | Q31、Q53、Q54 |
| [PR-AUTO-07](04-monitoring-automation.md#pr-auto-07--驳回停用与回退) | AC-AUTO-07 | [自动研究、恢复与价格阈值 Spec](../../../../.scratch/pi-research-automation/spec.md) | S10 | Q55 |
| [PR-EVAL-01](05-evaluation.md#pr-eval-01--样本纳入与覆盖) | AC-EVAL-01 | [固定策略与 Pi 的效果评价 Spec](../../../../.scratch/pi-research-evaluation/spec.md) | S11 | Q37 |
| [PR-EVAL-02](05-evaluation.md#pr-eval-02--同输入配对) | AC-EVAL-02 | [固定策略与 Pi 的效果评价 Spec](../../../../.scratch/pi-research-evaluation/spec.md) | S11 | Q39 |
| [PR-EVAL-03](05-evaluation.md#pr-eval-03--时点与历史隔离) | AC-EVAL-03 | [固定策略与 Pi 的效果评价 Spec](../../../../.scratch/pi-research-evaluation/spec.md) | S11 | Q2、Q32 |
| [PR-EVAL-04](05-evaluation.md#pr-eval-04--质量成本与验收声明) | AC-EVAL-04 | [固定策略与 Pi 的效果评价 Spec](../../../../.scratch/pi-research-evaluation/spec.md) | S11 | Q30、Q38、Q39；反方确认Q2 |
| [PR-MIG-01](06-migration-acceptance.md#pr-mig-01--真正替换-agent-底座) | AC-MIG-01 | [迁移、兼容与工程验收 Spec](../../../../.scratch/pi-research-migration/spec.md) | S01、S02 | Q42、Q43；反方确认Q1 |
| [PR-MIG-02](06-migration-acceptance.md#pr-mig-02--增量兼容与历史) | AC-MIG-02 | [迁移、兼容与工程验收 Spec](../../../../.scratch/pi-research-migration/spec.md) | S12 | 原始需求§9；Q1 |
| [PR-MIG-03](06-migration-acceptance.md#pr-mig-03--隔离真实集成测试) | AC-MIG-03 | [迁移、兼容与工程验收 Spec](../../../../.scratch/pi-research-migration/spec.md) | S01、S12 | Q5 |
| [PR-MIG-04](06-migration-acceptance.md#pr-mig-04--切换与回退) | AC-MIG-04 | [迁移、兼容与工程验收 Spec](../../../../.scratch/pi-research-migration/spec.md) | S12 | 原始需求§9；Q42 |

## 12-07 MATT逐题覆盖（保留原轮次）

Q7/Q8是纠正与质疑，不伪装成接受当时推荐；Q6没有批准完整首切片；Q41/Q52未复述部分分别由后续题收敛。相同既有规则未在后续回答复述不等于撤销，例如Q31/Q52仍约束Q54。

| 原题 | 已确认含义或澄清作用 | 本轮落点 |
| --- | --- | --- |
| Q1 | 归属及MATT颗粒度 | 治理：总览、公共Spec与G3；不是全部留在PRD目录 |
| Q2 | 当前趋势与固定评价期分开 | PR-EVAL-03 |
| Q3 | 工具共享、账户不共享 | PR-DATA-05、PR-RUN-01 |
| Q4 | 可提出参数，不自动批准 | 治理：P01–P15、G2 |
| Q5 | 公开行为与真实隔离中间件测试 | PR-MIG-03 |
| Q6 | 手动发起优先，仅此明确批准 | PR-RUN-02；S03/S04一策略先行仍为提案 |
| Q7 | 反对公共研究复杂性（纠正） | PR-RUN-01；由Q9收敛，不保留公共研究候选 |
| Q8 | 要求先解决归属（质疑） | PR-RUN-01；由Q9收敛，不视为批准协作采纳 |
| Q9 | 员工私人研究、共享工具行情 | PR-RUN-01、PR-DATA-05 |
| Q10 | 策略定义/回测共用，启用个人化 | PR-DATA-03 |
| Q11 | 按钮、可选问题、默认资料 | PR-RUN-02、PR-DATA-05 |
| Q12 | Pi未启动不接受新手动研究 | PR-RUN-01 |
| Q13 | 无启用策略不启动策略型研究 | PR-RUN-02、PR-DATA-03 |
| Q14 | 决定可更正，历史不覆盖 | PR-RES-03 |
| Q15 | 数据补齐后关联新复核 | PR-AUTO-04 |
| Q16 | 自动个人配置、默认关、策略前提 | PR-AUTO-01 |
| Q17 | 关闭自动停止新增 | PR-AUTO-01 |
| Q18 | 停止本人单Run | PR-RUN-05 |
| Q19 | 关自动取消未开始，运行中继续 | PR-AUTO-01 |
| Q20 | 停止过程不可采纳，开关不变 | PR-RUN-05、PR-RES-02 |
| Q21 | 补齐复核服从开关，可手动 | PR-AUTO-04 |
| Q22 | 停用最后策略自动关闭开关 | PR-DATA-03、PR-AUTO-01 |
| Q23 | 运行中固定策略版本，启动前查集合 | PR-RUN-03、PR-DATA-03 |
| Q24 | 重开检查最新状态及待复核，手动去重 | PR-AUTO-01、PR-AUTO-04 |
| Q25 | 异常中断不续跑，关联新Run | PR-RUN-06、PR-AUTO-04 |
| Q26 | 新旧保留，采纳不继承，按用途显示 | PR-RES-04 |
| Q27 | 关自动仍检查有效性 | PR-RES-05 |
| Q28 | 无法判断无采纳/驳回/已读流程 | PR-RES-02 |
| Q29 | 计算部分失败汇总无法判断 | PR-DATA-04、PR-RES-02 |
| Q30 | 置信等级与证据分开，未校准无百分比 | PR-RES-06 |
| Q31 | 阈值换版不算跨越 | PR-AUTO-02、PR-AUTO-06 |
| Q32 | 事后复核与当时判断评价隔离 | PR-DATA-02、PR-DATA-06、PR-EVAL-03 |
| Q33 | Pi失败不发布简化正式报告 | PR-RES-02 |
| Q34 | 缺口不补建整段历史事件 | PR-AUTO-02、PR-AUTO-04 |
| Q35 | 整体版本采纳，非逐卡 | PR-RES-03 |
| Q36 | Pi允许分歧，不改固定输出 | PR-RES-01 |
| Q37 | 不按采纳筛方向样本，覆盖分开 | PR-EVAL-01 |
| Q38 | Pi主结论，总览展示固定汇总及分歧 | PR-RES-01、PR-EVAL-04 |
| Q39 | 同输入配对、质量成本和覆盖 | PR-EVAL-02、PR-EVAL-04 |
| Q40 | 允许同指数独立并行，容量排队 | PR-RUN-04 |
| Q41 | 未开始自动任务按归属用途合并 | PR-AUTO-03 |
| Q42 | Pi替换Frontier底座 | PR-MIG-01 |
| Q43 | 明确pi.dev，旧资料为分析记录 | PR-MIG-01；资料优先级见总览 |
| Q44 | 个人启停不影响其他员工 | PR-RUN-01 |
| Q45 | 停本人Pi取消待任务、停止运行中 | PR-RUN-05 |
| Q46 | 保留自动配置但暂停，重启查最新 | PR-RUN-05、PR-AUTO-01 |
| Q47 | 新事件不修改运行中输入 | PR-RUN-03、PR-AUTO-03 |
| Q48 | 复核合并需同原结果版本及用途 | PR-AUTO-03 |
| Q49 | 等价在途复核关联，不改变任务属性 | PR-AUTO-03 |
| Q50 | 停Pi后独立检查有效性 | PR-RES-05 |
| Q51 | 阈值按员工指数隔离 | PR-AUTO-05 |
| Q52 | 完整当前研究才可自动更新阈值 | PR-AUTO-05 |
| Q53 | 调整失败保留有效旧值，无值仅停对应触发 | PR-AUTO-06 |
| Q54 | 旧数据及同时间冲突不能最后完成覆盖 | PR-AUTO-06 |
| Q55 | 驳回不撤阈值，单独停用回退需校验 | PR-AUTO-07 |
| Q56 | 同策略个人单启用版本，新版替换 | PR-DATA-03 |

## 早期已确认内容的补充覆盖

| 来源 | 内容 | 落点 |
| --- | --- | --- |
| 原始需求§2–3 | 一期上证指数、日周线、三基线、无自动交易 | 总览、PR-DATA-01、PR-DATA-04 |
| 原始需求§4–5 | 版本回测、账户只读、个人确认、无账户可一般分析 | PR-DATA-03、PR-DATA-05 |
| 原始需求§6–8 | 三种存储职责、用途适用性、自主外部检索与降级 | PR-DATA-01、PR-DATA-02、PR-DATA-06 |
| 原始需求§9 | 旧系统保留、兼容迁移 | PR-MIG-02、PR-MIG-04 |
| 反方审查后Q1 | Pi自主研究、固定计算/可靠性/发布受程序约束 | 公共Spec、PR-MIG-01 |
| 反方审查后Q2 | 工程闭环与研究增益分别验收 | PR-EVAL-04 |
| 指数补齐§13 | 标识映射、指数端点、股票回归与贯通 | PR-DATA-01、S01/S03，仍属于同一方案 |

## 12-08 Q1–Q12最新确认

原话见[本轮归档](../../raw/2026-12-08-pi-research-grill-with-docs-record.md)，状态详见[参数包](parameters.md#确认范围与剩余缺口)。

| 本轮问题 | 确认范围与限制 | PR / 文档落点 |
| --- | --- | --- |
| Q1 | 当前Pi PRD为准，历史候选不恢复为需求 | 总入口、资料优先级、迁移范围 |
| Q2 | 策略先行；未选定首策略、未批准首闭环上线 | PR-DATA-03/04、S03/S04、P05 |
| Q3 | 手动核验后再开发自动；允许先整理规格 | PR-RUN-02、PR-AUTO-01–07、交付指南、S08前置 |
| Q4 | 运行2/2、队列5/20仅隔离验证 | PR-RUN-04、RUN-B、P03 |
| Q5 | 2次/900秒/10秒为验证起点，生产费用另定 | PR-RUN-06、RUN-C、P04 |
| Q6 | 三公式可测试候选，版本化回测后发布 | PR-DATA-03/04、DATA-C、P05/P06 |
| Q7 | 汇总原则采用，完整启用子集真值表仍待定 | PR-RES-01/02、DATA-D、P06 |
| Q8 | 可机器检查条件失效，不可用为无法确认 | PR-RES-05、RES-C、P09、领域词汇 |
| Q9 | 人工停用后显式恢复自动更新许可 | PR-AUTO-07、AUTO-C、OP-13、UI-07、P12、ADR-0002 |
| Q10 | 恢复2次/至少30秒、5分钟冷却仅候选验证 | PR-AUTO-02/04、AUTO-A/B、P10 |
| Q11 | 5/20交易日、≤0.5%平区、时间外配对接受为v0 | PR-EVAL-02/03、EVAL-A、P13、领域词汇 |
| Q12 | 隔离后显式启用，回退停接收、留记录、不跨引擎续跑 | PR-MIG-04、MIG-B、P15 |

Q13–Q21未获回答；查重结论不能把助手推荐变成批准。尤其不引入“核验后才设计”、周线20/60已定、只事件检查、禁止一切经验准确率等新增约束。

## 待定不是漏项

P01–P15集中记录技术选择、算法/数据规则、数值与验收门槛；各自区分已确认原则、已接受v0、验证配置及未定细节，不因保留候选就抹去新确认。当前没有正式工单路径：G3通过后补每项真实票据引用与完成证据，不使用S编号冒充已发布ticket。
