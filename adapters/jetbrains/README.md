# JetBrains Adapter

JetBrains AI instructions should route to the same project contract and
canonical workflow used by other clients:

1. Validate `.engineering-support-kit/project.contract.json`.
2. Resolve the current task with `route.resolve`.
3. Open only the returned project-owned sources needed for the task.
4. Follow `tools/engineering-support-kit/docs/engineering-workflow.md`.

The instruction adapter remains dependency-free. The optional private/local
Rider plugin lives in `session-monitor-rider-plugin/` and consumes only the
session monitor's sanitized loopback contract. Its build and JetBrains API
dependencies stay isolated from the shared core and instruction adapter.
