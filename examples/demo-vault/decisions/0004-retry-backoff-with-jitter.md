---
keywords: [retry, yeniden deneme, backoff, jitter, exponential, üstel, failure, hata, failed job, başarısız iş, decision, karar]
links:
  - "[[0002-at-least-once-delivery]]"
  - "[[pebble-lessons]]"
  - "[[reference-error-codes]]"
weights:
  0002-at-least-once-delivery: 0.5
  pebble-lessons: 0.4
  reference-error-codes: 0.6
---

# 0004 — Retry with exponential backoff and jitter

- **Date:** 2026-11-18
- **Status:** Accepted

## Context
Failed jobs retried at a fixed delay. After an outage, all of them hit the downstream service together.

## Decision
Retry after `base * 2^attempt` seconds plus random jitter of up to 25 percent. Stop after 6 attempts by default.

## Consequences
- Load spreads out after an outage.
- A job can take several minutes to give up. Users can tune `base` and the attempt count.
- Only errors marked retryable are retried; see [[reference-error-codes]].
