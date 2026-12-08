# 共用契约：对象、归属与状态

版本：0.3 / 2026-12-08。性质：产品行为契约；英文逻辑字段供实现规格映射，不要求同名物理表。新提出的技术表达不是新增业务授权。
[入口](../README.md) · [操作契约](operations.md) · [参数](../parameters.md)

## 1. 必须分开的对象

| 对象 | 最小逻辑数据 | 归属与不变量 |
| --- | --- | --- |
| PersonalRuntime | employee_id、desired_state、effective_state、changed_at、revision、pause_reason | 员工自己的运行意愿与实际执行能力分开；共享服务健康不写成全员个人停止 |
| AutoResearchSetting | employee_id、enabled、changed_at、reason、revision | 默认关闭；本人 Pi 停止只暂停执行，不改 enabled；最后策略停用例外 |
| ResearchRequest | request_id、employee_id、asset_id、purpose、question、origin、idempotency_key、submitted_at、disposition、linked_task_id | 每次业务请求可追踪；拒绝/队满保留输入，不伪装成已接受 Run |
| ResearchTask / Run | task_id、run_id、employee_id、origin、purpose、state、accepted_at、started_at、ended_at、failure_reason、retry_of | 待执行任务与实际执行可同表不同阶段，但事件、请求和执行不能强制一对一 |
| RunInputManifest | run_id、asset_identity、market_snapshot_id、strategy_version_ids、account_snapshot_id?、analysis_as_of、purpose、policy_versions、digest | 实际开始时固定；null 账户有明确原因；运行中事件不重写 |
| ExecutionAttempt | attempt_id、run_id、engine_ref、session_ref、attempt_no、start/end、outcome、usage、authority_revision | 同 Run 的有限瞬态重试≠崩溃后关联新 Run；旧执行者不能提交新结果 |
| Event / EventLink | event_id、source、kind、occurred_at、observed_at、source_revision、payload_ref、task/run关联、disposition | 事件保留与是否触发研究分开；重复消息不重复业务效果 |
| StrategyVersion | strategy_id、version_id、rule/parameter/schema版本、frequency、required_data、backtest_id、lifecycle | 定义和回测共用；版本内容不变 |
| EmployeeStrategySelection | employee_id、strategy_id、version_id、confirmed_at、selection_revision | 同员工同策略至多一个启用版本；原子替换，不出现可观察的全部停用中间态 |
| AccountSnapshot | snapshot_id、employee_id、confirmed_at、data_as_of、positions、cost_basis、schema_revision | 私有、不可变的已确认版本；凭据不进入此对象 |
| ResultVersion | result_version_id、run_id、employee_id、purpose、publication_kind、fixed_outputs、fixed_aggregate、pi_judgment、evidence、applicability、conditions、published_at | 原结果内容不被后续结果、决定或有效性记录改写 |
| DecisionRecord | decision_id、employee_id、result_version_id、adopt/reject、reason、created_at、supersedes_id? | 追加更正；不能用 latest-result 代替精确版本 |
| ValidityCheck | result_version_id、rule_version、input_ref、checked_at、status、reason、last_success_at | 独立于 Pi、自动开关、采纳；记录未知和中断而非假装有效 |
| ReviewNeed | need_id、employee_id、asset_id、original_result_version_id、review_purpose、required_data、state、linked_request/run、fulfilled_by? | 关联到任务不等于复核完成；不同原结果不得相互完成 |
| ThresholdVersion / Activation | employee_id、asset_id、version_id、value/direction/unit、source_run/result、basis_as_of、rule_version、effective_at、previous_ref、status、reason | 建议、校验结果、生效记录分开；一个生效指针不能擦除历史 |
| ThresholdUpdatePermission | employee_id、asset_id、threshold_scope、allowed、revision、changed_at、actor、reason | 人工停用关闭该项自动更新许可；仅本人显式重新允许后恢复，与自动开关/采纳/当前阈值值分别表达 |
| MonitoringGap | source、gap_id、start、end?、last_good_observation、recovery_generation、coverage_status | 缺口不是“期间没有事件”；恢复记录不补造整段路径 |
| EvaluationPair | run/result/input引用、fixed与Pi判断、protocol_version、eligibility、maturity、outcome、quality、usage | 不按采纳筛样本；不匹配输入不得配对 |

字段可经引用保存而非重复拷贝，但历史引用必须稳定、可解析。业务 UUID、来源事件 ID、Pi session ID、Redis delivery ID 各司其职，不互相替代。

## 2. 状态轴与显示规则

| 轴 | 产品状态 | 禁止混淆 |
| --- | --- | --- |
| 个人运行 | 未启动、启动中、已启动、停止中、异常 | 共享进程活着不代表本人启动 |
| 自动设置 | 关闭 / 开启；另有可执行 / 暂停及原因 | 不把暂停写成用户关闭 |
| 请求/待任务 | 已拒绝、排队中、已关联、已取消、已开始 | “已关联”不代表目标成功 |
| Run 执行 | 准备输入、研究中、收束校验、已完成、研究失败、停止中、已停止、异常中断 | 已完成不等于可采纳，更不等于已采纳 |
| 发布资格 | 过程记录、无法判断结果、完整明确判断 | 停止/失败的草稿不得显示待采纳 |
| 员工决定 | 未决定、已采纳、已驳回（附全部历史） | 只适用于完整明确结果；无法判断无此流程 |
| 当前有效性 | 尚未检查、当前有效、已失效、当前有效性无法确认 | 未检查不显示“有效”；中断同时显示最后检查时间 |
| 复核需求 | 待数据、待发起、已关联任务、已完成 | 失败/停止/取消关联任务不将需求完成 |
| 阈值 | 建议未生效、生效中、已替换、已停用、无可用阈值 | 被驳回报告不自动撤销阈值 |
| 阈值自动更新许可 | 允许 / 人工停用后待显式恢复 | 重开自动研究、Pi启动、采纳不恢复许可；允许也不代表建议已生效 |

以上“准备输入/收束校验”等是面向实现的阶段建议，允许技术映射简化，但用户可观察的差异必须保留。条件判断/历史复核是用途或适用范围，不增加买卖方向枚举。

## 3. 状态转移及竞争裁决

1. 接受请求成功后必须能在 PostgreSQL 中找回请求及处置。Redis 通知失败不回滚成“从未接受”。
2. 取任务时再次校验个人运行、策略集合及自动任务的自动开关；冻结快照与取得执行权作为一个可校验的启动边界。未真正开始不产生假轨迹。
3. 自动关闭与启动竞争：关闭先提交则待自动任务取消；启动先提交则该运行继续。手动任务不受此操作影响。
4. 个人停止先封闭新请求及发布权限，再取消待任务、停止运行；收到停止回执后，旧执行者不能发布。若结果先已成功发布，保留该完整历史，停止不撤销它。
5. 发布、终态及其审计必须一致：不能“报告已正式发布，但任务仍因重投可再次发布”。原子事务/唯一约束/执行权版本是实现候选，必须达到这一外部效果。
6. 终态不回到运行中。人工重试、恢复研究产生关联新 Run；正常瞬态重试在未终结的同 Run 内计数。
7. 决定更正与有效性变化各自追加；“已采纳 / 当前已失效”可以同时成立。用户更正决定不清除失效事实。
8. 同时完成的阈值建议按数据时点及冲突规则处理，不按最后提交者覆盖；操作必须校验所见生效版本，冲突给明确回执。
9. 网络重连通过持久状态校正页面；客户端收到事件顺序不作为最终事实顺序。
10. 阈值人工停用与自动生效须校验阈值及许可版本：停用先提交则旧许可下建议无生效权；生效先提交则保留该历史，随后停用仍停止当前触发并关闭许可。显式恢复只改变许可，不直接激活旧建议；历史回退不隐含恢复自动更新授权。

## 4. 公共字段约定

时间使用带时区的可比较值，页面默认 Asia/Shanghai；日期、交易日、周归属分别保存。未知时间为 null/unknown 加原因，不写当前时间代替。价格使用明确精度及单位，不混元、点、百分比；展示四舍五入不改变比较输入。版本、来源和规则摘要可追到完整内容。列表排序须有稳定并列键；分页刷新不能跨员工或重复创建对象。

字段长度、分页上限、文本大小、保留期属于实施配置；应在 Spec 中冻结并测边界，未批准的成本/业务数值见参数包。日志和页面不能泄漏连接密码、模型密钥或其他员工资料。
