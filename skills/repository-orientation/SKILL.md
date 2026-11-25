---
name: repository-orientation
description: Orient repository work through the project-owned engineering support contract before broad inspection or changes.
---

# Repository Orientation

Use this skill at the beginning of repository work when the consuming project
has `.engineering-support-kit/project.contract.json`.

## Workflow

1. Read the project-owned root entry point.
2. Run `project.validate` with the kit's command, for example
   `python3 tools/engineering-support-kit/scripts/support-kit --project
   .engineering-support-kit/project.contract.json project.validate`.
3. Classify the task as one owned seam or cross-project/cross-system work.
4. Run `route.resolve` with the task and any named path or symbol.
5. Read only the returned project-owned canonical sources needed for the task.
6. Use `owner.lookup` or `seam.locate` when ownership remains ambiguous.
7. Follow `tools/engineering-support-kit/docs/engineering-workflow.md` (the
   kit's workflow, wherever the consuming project mounts the kit).
8. Keep engineering decisions and project writes subject to explicit human
   review.

## Guardrails

- Project sources named by the contract remain authoritative.
- Do not scan `private_paths`, `generated_paths`, or `prohibited_paths`.
- Do not infer permission for external access or project writes from this skill.
- Do not restate project architecture, commands, or policy inside this skill.
- Report validation evidence, uncertainty, and the next human decision.

