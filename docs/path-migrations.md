# 文档路径迁移说明

整理日期：2026-12-08。分类入口见[文档导航](README.md)。

| 迁移前 | 迁移后 |
| --- | --- |
| `docs/prd/`、`docs/raw/`、`docs/adr/` | `docs/refactor/` 下同名目录 |
| `docs/research/2026-12-07-pi-*.md` | `docs/refactor/research/` 下同名文件 |
| 旧 OCR 调研；监控调研 | 分别进入 `docs/legacy/data/research/`、`docs/legacy/web/research/` |
| 原 `docs/README.md` 完整索引 | [docs/legacy/reference-index.md](legacy/reference-index.md) |
| 框架、工作流、CLI/TUI、评测说明及 `install/`、`assets/`、`architecture/` | `docs/legacy/framework/` 下同名文件或目录 |
| 产品、业务流程、技术架构、Web/Super-link/监控设计及 `spec/`、`tittel/` | `docs/legacy/web/` 下对应文件或目录 |
| 语料、市场数据、清洗入库资料及 `guide/`、`data_clean_dos/` | `docs/legacy/data/` 下对应文件或目录 |
| `docs/plan/README.md` | [docs/legacy/plan-index.md](legacy/plan-index.md) |
| `docs/plan/`、`docs/design/` 中各项文档 | 按主要职责进入三个旧系统的 `plan/`、`design/`；精确位置见完整映射 |
| `docs/agents/`、根目录 `CONTEXT.md`、`.scratch/<feature-slug>/` | 位置不变 |

每个旧文件的精确位置见[完整路径映射](path-migrations.json)，键为整理前路径、值为最终路径。

原始访谈中的路径是当时记录；冻结证据、日志和清单内的路径也可能属于旧位置。阅读当前工作区时按此表换算；核查历史提交的内容或哈希时，仍使用该提交与原路径，不能拿更新过链接的文档替代原始冻结字节。

`docs/legacy/web/spec/` 沿用原 `docs/spec/` 的 Git 忽略规则。本地 Pi Spec 也继续遵循 `.scratch/` 忽略规则；文件存在与链接可读不表示已经提交或发布工单。

## 本次整理检查

- 490 个文档及随附文件搬入对应目录，原有文件均可定位；其中 Pi 重构资料 46 份、旧系统资料及附件 444 份，共用 Agent 文件留在原处。
- 检查 2,970 个本地 Markdown 链接，未新增断链。另有 59 个搬迁前已失效的引用，主要指向缺失的历史实验产物；本次没有补造这些证据。
- 297 个证据及附件文件通过迁移前后 SHA-256 比对，内容未变。原始访谈正文保留当时路径，仅调整可点击链接的目标。
- 两项既有安装文档检查的断言直接执行通过，覆盖发布镜像名称、文档入口和 NVIDIA 官方链接。WSL 环境缺少 pytest，本次没有运行完整应用测试或外部模型预检；这些检查不构成业务功能验收。
