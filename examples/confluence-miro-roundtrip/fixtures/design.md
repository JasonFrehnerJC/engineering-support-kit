# Widget Service Design

## Contents

- [Overview](#overview)
- [Runtime Flow](#runtime-flow)

## Overview

> NOTE: This page is generated from the repository Markdown.

<!-- confluence:table: layout=wide columns=40,60 -->

| Name | Value |
| --- | --- |
| Max widgets | 100 |
| Retry budget | 3 |

## Runtime Flow

```mermaid
flowchart LR
    Client --> Service
    Service --> Store
```
