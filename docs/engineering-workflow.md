# Engineering Workflow

## Purpose

Use this workflow to keep engineering work narrow, evidence-based, resumable,
and accountable without copying project truth into tools or prompts.

## Lifecycle

```text
Orient → Investigate → Plan → Implement → Verify → Summarize
```

### Orient

- Identify the task seam.
- Validate the project contract.
- Resolve the smallest relevant project-owned sources.
- Confirm private, generated, and prohibited boundaries.

### Investigate

- Inspect source, tests, documentation, and history as evidence requires.
- Distinguish verified facts from inference.
- Resolve ownership before broad changes.
- Prefer deterministic lookup over repeated manual scanning.

### Plan

- State the desired outcome and stopping point.
- Identify files, owners, validation, risks, and unresolved decisions.
- Split work when it crosses independent owners or change categories.
- Obtain human approval before expanding authority or making external changes.

### Implement

- Make the smallest durable change that satisfies the approved contract.
- Keep project behavior and project truth in the project.
- Keep stable shared mechanics in the kit.
- Keep client bindings in adapters.

### Verify

- Run deterministic checks appropriate to the change.
- Record what passed, what failed, and what was not run.
- State what validation cannot prove.
- Preserve explicit human judgment at engineering decision boundaries.

### Summarize

Report:

- verified facts;
- inferred conclusions;
- proposed or approved decisions;
- changed files;
- validation results;
- remaining risks;
- and the next required human decision.

## Durable Mechanism Rule

```text
Durable knowledge                 → Document
Repeated deterministic work      → Script or validator
Repeated judgment-based workflow → Skill
Bounded independent work         → Sub-agent guidance
Persistent specialist role       → Agent
Approved external access         → Integration or MCP
```

Use the smallest mechanism justified by demonstrated repetition. Do not
automate unresolved judgment.

## Authority Rule

The kit may define a capability such as `owner.lookup`. The consuming project
defines its owners and canonical sources. A client adapter decides how a
specific tool invokes the capability.

```text
Stable contract → shared implementation → project truth → client adapter
```

Skills, prompts, generated files, and installed copies must route to canonical
guidance instead of restating it as competing policy.

