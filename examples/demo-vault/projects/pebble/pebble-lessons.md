---
keywords: [pebble, lessons, dersler, lesson, ders, mistakes, hatalar, learned, öğrenilen, retrospective, geriye bakış]
links:
  - "[[pebble-status]]"
  - "[[pebble-testing]]"
  - "[[research-sqlite-wal-mode]]"
weights:
  pebble-status: 0.5
  pebble-testing: 0.7
  research-sqlite-wal-mode: 0.5
---

# Pebble Lessons

- Lesson: a crash test that kills the worker mid-job found the duplicate delivery bug. Unit tests with mocks never found it.
- Lesson: sleeping in tests made the suite slow and flaky. A fake clock fixed both ([[pebble-testing]]).
- Lesson: the default SQLite journal mode blocked readers during writes. Switching to WAL fixed the stalls ([[research-sqlite-wal-mode]]).
- Lesson: retries without jitter made every failed job retry at the same second. Add jitter from the start.
- Lesson: error messages without the job id cost hours of log searching. Include the job id in every error.
