---
keywords: [code review, kod incelemesi, review, inceleme, pull request, pr, checklist, kontrol listesi, standard, standart, how we work, çalışma şekli]
links:
  - "[[pebble-testing]]"
  - "[[pebble-release-process]]"
weights:
  pebble-testing: 0.6
  pebble-release-process: 0.3
---

# Pebble Code Review

- Every change goes through a pull request. Nobody pushes to `main`.
- One reviewer approves; the author never merges their own change without approval.
- Keep a pull request under 400 changed lines. Split larger work.
- The reviewer checks that tests cover the change ([[pebble-testing]]).
- The reviewer checks that a changelog line exists for any behavior change.
- Review comments say what to change and why, in one or two sentences.
