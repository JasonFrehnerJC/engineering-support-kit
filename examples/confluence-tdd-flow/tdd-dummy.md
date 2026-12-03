# Notification Service Technical Design

## Contents

- [Summary](#summary)
- [System Context](#system-context)
- [Delivery Sequence](#delivery-sequence)
- [Message States](#message-states)
- [Limits And Risks](#limits-and-risks)

## Summary

> NOTE: This is a dummy design used to demonstrate the publishing flow. It
> describes no real system.

> INFO: Producers retry on any non-2xx response.

The notification service accepts messages from producers, stores them, and
delivers each one to a channel such as email or push.

<!-- confluence:table: layout=wide columns=30,50,20 -->

| Decision | Choice | Status |
| --- | --- | --- |
| Queue | Managed message queue | Proposed |
| Storage | Relational table per message | Proposed |
| Retries | Three, with backoff | Accepted |

## System Context

```mermaid
flowchart LR
    Producer --> API
    API --> Queue
    Queue --> Worker
    Worker --> Email
    Worker --> Push
    Worker --> Store[(Message Store)]
```

## Delivery Sequence

```mermaid
sequenceDiagram
    participant P as Producer
    participant A as API
    participant Q as Queue
    participant W as Worker
    P->>A: POST /messages
    A->>Q: enqueue
    A-->>P: 202 Accepted
    Q->>W: deliver
    W-->>Q: ack or retry
```

## Message States

```mermaid
stateDiagram-v2
    [*] --> Queued
    Queued --> Sending
    Sending --> Sent
    Sending --> Queued: retry
    Sending --> Failed: retries exhausted
    Sent --> [*]
    Failed --> [*]
```

## Limits And Risks

> WARNING: Delivery is at least once. Channels must tolerate duplicates.

<details markdown="1">
<summary>Open questions</summary>

- Who owns the dead-letter queue?
- Is a per-producer rate limit needed at launch?

</details>

<!-- confluence:omit:start reason="Repository-only review notes" -->
Review notes for the repository only. This text never reaches Confluence.
<!-- confluence:omit:end -->
