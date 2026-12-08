# 细化覆盖索引

[入口](../README.md) · [原需求逐题映射](../traceability.md) · [端到端场景](end-to-end.md)

保留原33项PR与父AC；以下子AC细化而不替换原编号。每个AC完整编号为AC-子PRD编号-序号，例如AC-RUN-A-01。来源区分12-07 MATT Q1–Q56与12-08 Q1–Q12，不另造访谈事实；未回答Q13–Q21不算确认。

| 子PRD | 父需求覆盖 | 子AC后缀 | 公开操作 | 页面 | 跨模块用例 | 0.3 Spec |
| --- | --- | --- | --- | --- | --- | --- |
| [RUN-A](../runtime/personal-controls.md) | PR-RUN-01、PR-RUN-05、PR-AUTO-01 | 01–07 | OP-01/02/03 | UI-01 | E2E-03/04 | [Spec](../../../../../.scratch/pi-research-manual/spec.md) |
| [RUN-B](../runtime/request-and-queue.md) | PR-RUN-02、PR-RUN-03、PR-RUN-04、PR-AUTO-03 | 01–08 | OP-04/05/07 | UI-02/03 | E2E-01/05/08 | [Spec](../../../../../.scratch/pi-research-manual/spec.md) |
| [RUN-C](../runtime/execution-and-retry.md) | PR-RUN-03、PR-RUN-05、PR-RUN-06 | 01–08 | OP-05/06/07 | UI-03 | E2E-04/12 | [Spec](../../../../../.scratch/pi-research-manual/spec.md) |
| [DATA-A](../data/identity-and-time.md) | PR-DATA-01、PR-DATA-02 | 01–08 | OP-04/08 | UI-02/04/06 | E2E-01/11 | [Spec](../../../../../.scratch/pi-research-data-strategy/spec.md) |
| [DATA-B](../data/account-snapshots.md) | PR-DATA-05 | 01–06 | OP-10 | UI-05 | E2E-03/05 | [Spec](../../../../../.scratch/pi-research-data-strategy/spec.md) |
| [DATA-C](../data/strategy-catalog.md) | PR-DATA-03、PR-DATA-04、PR-DATA-06 | 01–08 | OP-08/09/16 | UI-04 | E2E-02/05 | [Spec](../../../../../.scratch/pi-research-data-strategy/spec.md) |
| [DATA-D](../data/calculation-and-evidence.md) | PR-DATA-04、PR-DATA-06、PR-RES-06 | 01–07 | OP-05/08/16 | UI-03/04/06 | E2E-02/16 | [Spec](../../../../../.scratch/pi-research-data-strategy/spec.md) |
| [RES-A](../results/publication.md) | PR-RES-01、PR-RES-02、PR-RES-06 | 01–07 | OP-11 | UI-01/06 | E2E-01/02/12 | [Spec](../../../../../.scratch/pi-research-results/spec.md) |
| [RES-B](../results/decisions-and-history.md) | PR-RES-03、PR-RES-04 | 01–08 | OP-11/12/13 | UI-06/07 | E2E-09/11 | [Spec](../../../../../.scratch/pi-research-results/spec.md) |
| [RES-C](../results/validity-and-review.md) | PR-RES-05、PR-RES-04、PR-AUTO-04 | 01–07 | OP-07/11/14 | UI-06/07 | E2E-07/08/10 | [Spec](../../../../../.scratch/pi-research-results/spec.md) |
| [AUTO-A](../automation/events-and-merging.md) | PR-AUTO-01、PR-AUTO-02、PR-AUTO-03 | 01–08 | OP-03/04/07/14 | UI-01/03/07 | E2E-06/08 | [Spec](../../../../../.scratch/pi-research-automation/spec.md) |
| [AUTO-B](../automation/recovery-and-review.md) | PR-AUTO-04、PR-AUTO-02、PR-RUN-06 | 01–08 | OP-07/14 | UI-03/07 | E2E-07/08/12 | [Spec](../../../../../.scratch/pi-research-automation/spec.md) |
| [AUTO-C](../automation/thresholds.md) | PR-AUTO-05、PR-AUTO-06、PR-AUTO-07、PR-AUTO-02 | 01–10 | OP-13/14 | UI-06/07 | E2E-09 | [Spec](../../../../../.scratch/pi-research-automation/spec.md) |
| [EVAL-A](../evaluation/paired-protocol.md) | PR-EVAL-01、PR-EVAL-02、PR-EVAL-03 | 01–08 | OP-15 | UI-08 | E2E-11/13 | [Spec](../../../../../.scratch/pi-research-evaluation/spec.md) |
| [EVAL-B](../evaluation/quality-and-coverage.md) | PR-EVAL-04、PR-EVAL-01 | 01–07 | OP-15 | UI-08 | E2E-13 | [Spec](../../../../../.scratch/pi-research-evaluation/spec.md) |
| [MIG-A](../migration/pi-execution.md) | PR-MIG-01 | 01–07 | OP-01/04/06 | UI-01/03/09 | E2E-01/12/16 | [Spec](../../../../../.scratch/pi-research-migration/spec.md) |
| [MIG-B](../migration/compatibility-and-rollout.md) | PR-MIG-02、PR-MIG-03、PR-MIG-04 | 01–08 | OP-01–16 | UI-01–09 | E2E-14/15 | [Spec](../../../../../.scratch/pi-research-migration/spec.md) |

共用[中间件验收](../contracts/middleware-and-environments.md)另有AC-INFRA-01至08。17个子PRD合计130条子AC，加8条基础设施AC为138条细化验收；另有16个E2E跨模块场景。编号数量仅表示覆盖目录规模，不代表测试已经执行或需求正确性已自动证明。

## 检查规则

每项PR至少映射一个子PRD；子PRD的每个AC有唯一正文；OP/UI/E2E引用必须在对应契约存在。一个子AC可以支持多个父PR，但不能仅“关联了编号”而没有对应行为。实现时逐项填证据，不能在父AC上勾选通过后省略子项。新增业务规则先标来源/候选，再更新映射，不能为了追求全绿把阻塞用例删除。
