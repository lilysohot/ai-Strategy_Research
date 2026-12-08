# Domain Docs

Read the [Agent documentation entry](README.md) to select the new Pi refactor or
the existing system before interpreting domain terms.

## Read the relevant vocabulary and decisions

- [CONTEXT.md](../../CONTEXT.md) remains the repository's glossary. Its first
  section defines the new research runtime; later sections retain legacy
  workbench meanings. Use the section matching the task, especially for Run,
  Strategy Version, Strategy Card, and account snapshots.
- [Pi requirements](../refactor/prd/pi-research/README.md) own new product
  behavior and source priority. [Legacy documentation](../legacy/README.md)
  describes the existing system and its historical contracts.
- Pi decisions live in `docs/refactor/adr/`. Read the applicable ADR and its
  status: [data authority](../refactor/adr/0001-research-data-authority.md) is
  proposed; [manual threshold stop authority](../refactor/adr/0002-threshold-manual-stop-authority.md)
  is accepted as a business boundary, not an implementation acceptance record.

## Maintain the domain model

Use the glossary's vocabulary in issues, specs, code explanations, and tests.
Keep business definitions in `CONTEXT.md`; requirements, implementation details,
and scheduling belong in their corresponding documents. A same-named legacy
concept does not automatically constrain the new product.

When a term is missing, check the relevant PRD and user confirmations before
proposing a definition. When a proposal conflicts with an ADR, identify that ADR
and explain the conflict explicitly; update its status only with supporting
evidence. Directory reorganization does not accept or supersede a decision.

Keep specs and tickets in `.scratch/<feature-slug>/` as described in
[the issue tracker rules](issue-tracker.md). The glossary and ADR locations above
are the actual repository layout, not a template for adding another context tree.
