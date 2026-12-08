# 旧 FrontierAgent 完整文档索引

[新旧总导航](../README.md) · [旧系统分项入口](README.md) · [Pi 重构资料](../refactor/README.md)

以下保留旧系统的完整导航和职责说明。“当前”“canonical”等措辞限于对应旧系统工作线及记录日期；新 Pi 路径的需求以重构入口为准。

Use this page as the map for the repository documentation. Pick the section
that matches what you are trying to do; files listed as **reference** are most
useful when changing that subsystem rather than when getting started.

## Start here

| Goal | Read this |
|---|---|
| Understand the project and run a first task | [Project README](../../README.md#quick-start) |
| Run the TUI with an existing LLM endpoint | [English quickstart](framework/install/tui-endpoint-quickstart.md) / [中文教程](framework/install/tui-endpoint-quickstart.zh-CN.md) |
| Learn the TUI panes, previews, approvals, and live steering | [English user guide](framework/tui-user-guide.md) / [中文使用教程](framework/tui-user-guide.zh-CN.md) |
| Install on any environment | [Installation and deployment](#installation-and-deployment) |
| Run FrontierAgent from a container | [Docker and Compose](framework/install/docker.md) |
| Run or configure a local NVIDIA/SGLang model | [GPU and SGLang](#gpu-and-sglang) |
| Understand ReAct versus Agent Team | [Workflow implementations](#workflow-implementations) |
| Run benchmark evaluation | [Evaluation guide](framework/eval.md) |
| Evaluate team coordination and evidence handoff | [Team workflow evaluation](../../benchmarks/team_workflow/README.md) |
| Extend the framework | [Developer guides](#developer-guides) |
| Understand the investment-research product requirements | [Product requirements](web/product-requirements.md) |
| Understand the current and target research process | [Business process](web/business-process.md) |
| Understand how corpus retrieval enters Agent context and what is wired today | [Corpus retrieval and context wiring](data/corpus-retrieval.md) |
| Search by first successful ingestion date independently of report publication dates | [入库时间检索](data/corpus-ingestion-search.md) |
| Ingest new reports and publish them to the running Web service | [研报入库与 Web 发布操作规程](data/corpus-ingestion-operations.md#日常增量) |
| Recover the unfinished 20261117 ingestion batch | [执行复核与补救清单](data/corpus-ingestion-20261117-review.md) — pending work, not a release record |
| Operate production OCR for report preparation and Agent PDF reading | [本地 OCR 生产接入](data/guide/local-ocr-production.md) |

## Product and business design

The Pi-based replacement has a separate, review-stage baseline: [Pi research PRD suite and AI implementation handoff](../refactor/prd/pi-research/README.md). Version 0.2 expands the confirmed Q1–Q56 interview into 17 detailed sub-PRDs, shared state/operation/UI/middleware contracts, and acceptance coverage. It is not an implementation or deployment record and does not silently replace the existing workbench's historical contracts; the earlier Specs remain separately linked for synchronization.

The investment-research Web product has two canonical product documents:

| Question | Canonical document |
|---|---|
| What must the product do, what is available now, and what remains? | [Product requirements](web/product-requirements.md) |
| How do user runs, evidence, decisions, and review connect? | [Business process](web/business-process.md) |
| How does the Agent retrieve corpus evidence, and which entry points are actually wired? | [Corpus retrieval and context wiring](data/corpus-retrieval.md) |
| What comes next for research materials, structured data, and analysis? | [Unified execution plan](data/plan/claims-market-closed-loop-plan.md) |
| What is the proposed source-to-index rebuild, and what must be verified before freezing it? | [Corpus preparation rebuild draft](data/plan/corpus-ingestion-rebuild-architecture.md) — candidate design, not implemented; authority and historical documents in §0 |
| How is the approved Web experience expressed? | [Investment research workbench interaction spec](web/design/investment-research-workbench-prd.md) |
| How should Web business data, versioned inputs, and price-triggered analysis work? | [Web business data and persistence specification](web/design/web-business-data-prd.md) — planning draft; scope/status live in product requirements §4.7 |
| How should the monitoring layer collect quotes, trigger events, recover, and upgrade? | [HTTP monitoring V1 draft](web/design/monitoring-technical-plan.md) — HTTP + Redis Streams + PostgreSQL, acquisition isolation and WebSocket upgrade path; pending implementation and acceptance |
| How should Agent analysis populate and maintain price monitors? | [Agent-driven price monitoring](web/design/agent-driven-price-monitoring.md) — v0.4 implemented, tested and deployed to local WSL; three targets, one signal per session per 15-minute round, FIFO consumption, offline suspension |
| How should independent Team and Single conversations collaborate autonomously? | [Super-link requirements](web/design/super-link-prd.md) v0.17 / [technical framework](web/design/super-link-technical-design.md) v0.18 — communication, independent UI and controls have implementation evidence; SSE contract and source inventory complete, implementation pending; research-quality acceptance and A2A compatibility remain outside those results |
| What is the current Super-link execution plan? | [Communication foundation plan](web/plan/super-link-communication-foundation.md) — v0.6; implementation and service-operation records in §12–§19; §20 owns SSE-T01–T07: T01 design complete, T02–T07 pending, with dependencies and acceptance gates |
| How should pixel agents show their work and dedicated output? | [Agent studio output implementation plan](web/plan/super-link-agent-studio-output.md) — v0.1, pending implementation; role/run mapping, per-agent output, animation states, inspector limits and recovery acceptance; preserves existing API contracts |
| How could Super-link validate trading hypotheses beyond research quality? | [Cross-domain strategy validation supplement](web/design/super-link-strategy-validation-notes.md) — hypothesis testing, point-in-time evidence, costs, portfolio risk and prospective evaluation; proposals with primary sources, no validated profitability or live-trading authorization |
| How should Super-link push live updates and recover the client view? | [SSE state synchronization design notes](web/design/super-link-sse-design-notes.md) — v0.3; design rationale and risks; implementation contract in technical framework §11, execution status in communication plan §20; not an implementation record |
| How is the Web business-data work split into tasks? | [Web interaction tasks](web/plan/web-business-ui-tasks.md) v1.8 and [data persistence tasks](web/plan/web-business-persistence-tasks.md) v1.6 — implementation evidence and remaining gaps live in their backfill sections |
| How is it implemented? | [Technical architecture](web/tech-stack.md) |
| How does the business system connect to Super-link, and where does data flow? | [业务系统与 Super-link 架构 / 数据流总图](web/tech-stack.md#11-业务系统与-super-link系统架构--数据流总图) — code-based view as of 2026-11-25; deployment and business acceptance remain separate |
| What is the status of Web storage and traceability repairs? | [Web runtime and trace repair report](web/plan/web-runtime-trace-repair-report.md) — v1.5 batch closure: 19 closed, 3 with remaining work (F12/F15/F20); individual issues govern status; [storage-chain audit](web/plan/web-storage-chain-audit.md) retains historical evidence and coverage limits |
| How should the Web storage validation environment be prepared? | [Environment preparation](web/plan/web-storage-validation-environment.md) — reuse existing services first; separate test database for a second API, separate instance for instance faults; real-chain acceptance pending |

`requirements-user-layer.md` is retained only as a compatibility link to the
integrated requirements. Files under each legacy subsystem's `plan/` directory are implementation plans and
progress ledgers; they do not redefine product scope. Files under `docs/legacy/web/tittel/`
are research or historical design inputs unless a canonical page explicitly says
otherwise.

## Installation and deployment

Start with the [installation chooser](framework/install/README.md). It routes by operating
model—hosted endpoint, Docker GPU host, custom cloud image, or an existing GPU
container—instead of asking you to guess from the operating system alone.

| Environment | Canonical guide |
|---|---|
| macOS or Linux, fastest hosted-endpoint TUI setup | [English quickstart](framework/install/tui-endpoint-quickstart.md) / [中文教程](framework/install/tui-endpoint-quickstart.zh-CN.md) |
| macOS, hosted or remote endpoint | [macOS](framework/install/macos.md) / [中文详细版](framework/install/macos.zh-CN.md) |
| Linux, hosted or remote endpoint | [Linux](framework/install/linux.md) |
| Windows | [WSL2 section in the Linux guide](framework/install/linux.md#windows-and-wsl2) |
| Any host with Docker, no local Python | [Docker and Compose](framework/install/docker.md) |
| Linux NVIDIA host with Docker | [Docker SGLang](framework/install/linux-nvidia.md) |
| Existing Linux GPU environment without nested Docker | [Native SGLang](framework/install/linux-nvidia-native.md) |
| GPU cloud or custom OCI image | [GPU platforms](framework/install/gpu-platforms.md) |

## GPU and SGLang

Read these in order when bringing up a local model:

1. [GPU compatibility](framework/install/gpu-compatibility.md) explains supported runtime
   tracks and what must be recorded when certifying hardware.
2. Choose the matching deployment guide from the table above.
3. [SGLang configuration reference](../../config/sglang/README.md) documents every
   `.env.sglang` setting, safe tuning order, and upstream references.

The files under `config/sglang/*.env.example` are runnable templates; their
comments and the SGLang reference are the source of truth for those variables.

## Using FrontierAgent

| Topic | Document |
|---|---|
| TUI panes, keyboard workflow, previews, approvals, and Agent Team intervention | [English user guide](framework/tui-user-guide.md) / [中文使用教程](framework/tui-user-guide.zh-CN.md) |
| CLI, TUI, themes, slash commands, approvals, and terminal internals | [`apodex/README.md`](../../apodex/README.md) **(reference)** |
| High-level architecture and sandbox boundaries | [Framework architecture](framework/framework.md) |
| Security policy and vulnerability reporting | [Security policy](../../SECURITY.md) |

The root README's job is the product overview, a short quick start, and results.
Detailed operational behavior belongs in the focused documents above, so new
instructions go there rather than into a second copy.

## Workflow implementations

| Workflow | Use it for | Configuration reference |
|---|---|---|
| Stateful ReAct | One stateful agent doing sequential research and file work | [Workflow README](../../workflows/stateful_react_agent/README.md) |
| Agent Team | Coordinator plus parallel sub-agents and optional reporter | [Workflow README](../../workflows/agent_team/README.md) |

Those READMEs own profile selection and workflow-specific configuration. To
create a new workflow plugin, use [Writing a workflow](framework/workflows.md) instead.

## Evaluation

- [Evaluation guide](framework/eval.md): installation, judge configuration, dataset
  downloads, execution, filesystem contract, results, and progress.
- [FrontierSearchBench evaluation](framework/eval-frontier-search.md): the one benchmark
  with an external cross-query scorer — isolation requirement, collect / export /
  score workflow, and scorer options.
- [Benchmark registry](../../benchmarks/README.md): supported dataset keys,
  default pipelines, scoring implementations, repository layout, and how to
  add a benchmark.

`docs/legacy/framework/eval.md` is the operator guide for everything the benchmarks share;
`docs/legacy/framework/eval-frontier-search.md` carries only what is specific to
FrontierSearchBench. `benchmarks/README.md` is the registry and extension
reference; keeping those roles separate avoids duplicating setup instructions.

## Developer guides

| Task | Document |
|---|---|
| Understand runtime flow, observers, teams, and package boundaries | [Framework architecture](framework/framework.md) |
| Understand product scope and delivery status | [Product requirements](web/product-requirements.md) |
| Understand the evidence-to-decision business flow | [Business process](web/business-process.md) |
| Understand corpus search/fetch, Agent context assembly, and Web wiring status | [Corpus retrieval and context wiring](data/corpus-retrieval.md) |
| Author and register a workflow plugin | [Writing a workflow](framework/workflows.md) |
| Develop and submit changes | [Contributing](../../CONTRIBUTING.md) |
| Understand the frozen Textual + Rich decision | [TUI framework decision](framework/python_terminal_tui_ai_agent_guide.md) **(design record, Chinese)** |
| Compare context-offloading changes with an A/B run | [Tool-result truncation A/B](framework/tool-result-truncation-ab.md) |
| Pick up the deferred context-offloading work | [Context offloading follow-ups](framework/context-offloading-followups.md) |
| Replicate the CLI/TUI panes and workflows in the web app | [CLI → Web parity](web/plan/cli-web-parity.md) **(design record, Chinese)** |
| Switch Web agent modes while preserving research context | [Per-run modes and context continuity](web/plan/web-agent-team-run-mode.md) **(v3.2; MiniDAG/streaming compatibility assessment and 25 acceptance groups, implementation pending)** |
| Bring 同花顺 market data into the research chain | [同花顺数据接入](data/plan/ths-market-data.md) **(Chinese, 需求与设计)** |
| Decompose research claims by document domain (company / industry / macro) and add a corpus audit layer | [D2 Claims 设计](data/plan/d2-claims-design.md) **(Chinese, 需求与设计)** |
| Continue the active Claims release validation and hardening work | [D2 Claims 优化执行计划](data/plan/d2-claims-optimization-plan.md) **(active plan, Chinese)** |
| Close the Claims × market evidence and comparison loop | [Claims × 同花顺闭环计划](data/plan/claims-market-closed-loop-plan.md) **(active plan, Chinese)** |
| Find the active implementation plan or a historical design record | [Plan and design index](plan-index.md) |
| Pick up the next web-platform hardening task | [Web platform hardening](web/plan/web-platform-hardening.md) **(task list, Chinese)** |
| Review the SQLite → PostgreSQL corpus migration results | [Corpus PG migration report](data/corpus-pg-migration-report.md) **(Chinese)** |
| Understand why retrieval recall broke after that migration and how it was recalibrated | [Recall calibration guide](data/guide-recall-calibration.md) **(tutorial, Chinese, beginner-friendly)** |
| Inspect release-facing changes | [Changelog](../../CHANGELOG.md) |

Subsystem READMEs live beside their code when they are primarily useful to
maintainers: [`apodex/`](../../apodex/README.md),
[`benchmarks/`](../../benchmarks/README.md),
[`deploy/huggingface/`](../../deploy/huggingface/README.md), and
[`tools/golden/`](../../tools/golden/README.md). Publishing the public demo Space
has a condensed Chinese walkthrough in
[`README.zh-CN.md`](../../deploy/huggingface/README.zh-CN.md),
with that directory's English `README.md` as the authoritative version;
`README.space.md` beside them is the Space's own landing page, not repository
documentation.

## Documentation ownership

When updating documentation, change the canonical page instead of copying a
second set of commands:

- root `README.md`: product story, capabilities, short quick start, and results;
- `docs/legacy/web/product-requirements.md`: the single source of truth for investment-research product scope, requirement status, priorities, and acceptance;
- `docs/legacy/web/business-process.md`: the single source of truth for current/target business stages, decision branches, and completion criteria;
- `docs/legacy/data/corpus-retrieval.md`: the single source of truth for the current corpus retrieval protocol, Agent context wiring, retrieval limits, and CLI/TUI versus Web status;
- `CONTEXT.md`: domain glossary only; it must not contain implementation or planning details;
- `docs/legacy/web/design/investment-research-workbench-prd.md`: Web interaction expression of approved requirements, not a second product backlog;
- `docs/legacy/web/design/web-business-data-prd.md`: delegated interaction, persistence contracts, and acceptance detail for product requirements §4.7; no separate scope/status ledger;
- `docs/legacy/web/design/monitoring-technical-plan.md`: monitoring production architecture, module interfaces, research experiments, and release gates; product behavior remains owned by the PRD;
- `docs/legacy/{framework,web,data}/plan/`: implementation sequence and progress only; plans must link to requirement IDs rather than redefining them;
- `docs/legacy/plan-index.md`: status index for active, implemented, historical, and invalidated plans;
- `docs/legacy/framework/install/`: environment-specific installation and deployment;
- `docs/legacy/framework/install/docker.md`: Compose, image pinning, `docker run`, and cloud
  deployment of the CPU agent container;
- `.env.example`: the runtime agent, web-tool, and document-reader variables,
  documented by its own comments;
- `config/sglang/README.md`: SGLang variables and tuning;
- workflow READMEs: workflow behavior and profiles;
- `docs/legacy/framework/eval.md`: running and interpreting evaluations, including datasets and
  the eval-only credentials that are not in `.env.example`;
- `docs/legacy/framework/eval-frontier-search.md`: FrontierSearchBench's external scorer,
  isolation requirement, and three-step workflow;
- `benchmarks/README.md`: benchmark registry and extension points;
- `apodex/README.md`: CLI/TUI subsystem reference;
- `docs/legacy/framework/framework.md` and `docs/legacy/framework/workflows.md`: framework development.

Prefer linking to a canonical section over repeating it. A small command that
gets a reader started is fine; a second complete setup or troubleshooting guide
usually is not.
