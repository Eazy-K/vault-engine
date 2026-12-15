---
entry: true
keywords: [pebble, job queue, iş kuyruğu, overview, genel bakış, library, kütüphane, background jobs, arka plan işleri, worker, scope, kapsam]
links:
  - "[[pebble-status]]"
  - "[[0001-sqlite-storage]]"
  - "[[0002-at-least-once-delivery]]"
  - "[[pebble-code-review]]"
weights:
  pebble-status: 0.9
  0001-sqlite-storage: 0.7
  0002-at-least-once-delivery: 0.7
  pebble-code-review: 0.4
---

# Pebble Overview

Pebble is an invented demo project: a small job queue library for single-machine apps.

## Purpose
- Run background jobs without a separate broker such as Redis.
- Keep the whole queue in one SQLite file.
- Stay small: under 2,000 lines of code, no runtime dependencies beyond the standard library.

## Main parts
- `pebble.queue`: enqueue, claim, ack and fail jobs.
- `pebble.worker`: polls the queue and runs handlers.
- `pebble.cli`: inspect and retry jobs from a terminal.

## Out of scope
- Multi-machine clustering.
- Priority scheduling beyond three fixed levels.

## Where to read next
- Current state: [[pebble-status]].
- Why it works this way: [[0001-sqlite-storage]] and [[0002-at-least-once-delivery]].
- How we review and test: [[pebble-code-review]].
