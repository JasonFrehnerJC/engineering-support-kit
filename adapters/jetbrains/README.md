# JetBrains Adapter

JetBrains AI instructions should route to the same project contract and
canonical workflow used by other clients:

1. Validate `.engineering-support-kit/project.contract.json`.
2. Resolve the current task with `route.resolve`.
3. Open only the returned project-owned sources needed for the task.
4. Follow `docs/engineering-workflow.md`.

v0.1 provides this instruction boundary only. It does not install an IDE plugin
or depend on JetBrains APIs.

