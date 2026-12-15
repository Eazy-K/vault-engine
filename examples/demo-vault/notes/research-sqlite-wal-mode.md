---
keywords: [sqlite, wal, write-ahead log, journal, günlük, concurrency, eşzamanlılık, lock, kilit, performance, performans, latency, gecikme]
links:
  - "[[0001-sqlite-storage]]"
weights:
  0001-sqlite-storage: 0.6
---

# Research: SQLite WAL Mode

- WAL mode lets readers continue while one writer commits. The default journal mode blocks them.
- Enable it once per database file with `PRAGMA journal_mode=WAL`.
- Set `busy_timeout` to 5000 ms so a second writer waits instead of failing.
- Measured on a laptop: claim latency fell from 40 ms to 6 ms with 4 workers.
- WAL needs shared memory, so it does not work on network file systems.
