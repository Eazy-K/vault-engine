---
type: task
project: pebble
status: ready
created: 2026-12-11
keywords: [dead letter queue, ölü mektup kuyruğu, dlq, failed jobs, başarısız işler, task, görev]
links:
  - "[[pebble-overview]]"
  - "[[0004-retry-backoff-with-jitter]]"
weights:
  pebble-overview: 0.5
  0004-retry-backoff-with-jitter: 0.6
---

# 0001 — Add a dead letter queue

## Goal
Move a job to a dead letter table after its last retry fails, so it stays inspectable.

## Scope
- Include: new `dead_jobs` table, `pebble dead list` and `pebble dead requeue` commands.
- Exclude: automatic requeue.
- Files not to touch: `pebble/clock.py`.

## Acceptance
```bash
python -m unittest -q
```

## Log
