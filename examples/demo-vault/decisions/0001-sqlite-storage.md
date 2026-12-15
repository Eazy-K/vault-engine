---
keywords: [sqlite, storage, depolama, database, veritabanı, persistence, kalıcılık, broker, redis, decision, karar, adr]
links:
  - "[[pebble-overview]]"
  - "[[research-sqlite-wal-mode]]"
  - "[[research-queue-comparison]]"
weights:
  pebble-overview: 0.5
  research-sqlite-wal-mode: 0.8
  research-queue-comparison: 0.6
---

# 0001 — Store the queue in SQLite

- **Date:** 2026-09-14
- **Status:** Accepted

## Context
Pebble targets single-machine apps. A separate broker adds an install step and a failure mode that these apps do not need.

## Decision
Store all jobs in one SQLite file. Use WAL mode and short transactions.

## Consequences
- No extra service to run.
- Jobs survive a restart.
- Only one machine can use the queue file.
- Write throughput is limited to a few thousand jobs per second.
