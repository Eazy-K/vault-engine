---
entry: true
keywords: [pebble, status, durum, progress, ilerleme, roadmap, yol haritası, next step, sonraki adım, release, sürüm]
links:
  - "[[pebble-overview]]"
  - "[[pebble-lessons]]"
  - "[[0001-pebble-dead-letter-queue]]"
weights:
  pebble-overview: 0.8
  pebble-lessons: 0.6
  0001-pebble-dead-letter-queue: 0.7
---

# Pebble Status

Pebble 0.4 is in release candidate state. The core queue is stable.

## Where we are
- 2026-12-12: Release candidate 0.4.0-rc1 tagged; the release checklist in [[pebble-release-process]] passed.
- 2026-12-10: Retry with exponential backoff and jitter merged ([[0004-retry-backoff-with-jitter]]).
- 2026-12-05: Worker polling now uses WAL mode; claim latency dropped from 40 ms to 6 ms ([[research-sqlite-wal-mode]]).
- 2026-11-28: Command line tool can list and retry failed jobs.
- 2026-11-20: Duplicate delivery after a crash reproduced and documented ([[0002-at-least-once-delivery]]).

## Open work
- Dead letter queue for jobs that fail every retry: [[0001-pebble-dead-letter-queue]].
- Retry settings need user documentation: [[0002-pebble-document-retry-config]].

## Next step
Ship 0.4.0 after the dead letter queue lands.
