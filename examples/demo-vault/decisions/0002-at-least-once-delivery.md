---
keywords: [delivery, teslimat, at-least-once, en az bir kez, duplicate, yinelenen, tekrar, crash, çökme, ack, guarantee, garanti, decision, karar]
links:
  - "[[pebble-overview]]"
  - "[[research-idempotency-keys]]"
  - "[[0004-retry-backoff-with-jitter]]"
weights:
  pebble-overview: 0.5
  research-idempotency-keys: 0.9
  0004-retry-backoff-with-jitter: 0.4
---

# 0002 — At-least-once delivery

- **Date:** 2026-10-02
- **Status:** Accepted

## Context
A worker can crash after it runs a job but before it acknowledges the job. The queue then hands the job out again.

## Decision
Pebble guarantees at-least-once delivery. It does not try exactly-once. Handlers must tolerate a repeated job.

## Consequences
- No job is lost after a crash.
- A job can run twice.
- Handler authors carry the duplicate risk; the queue ships helper tools for it.
