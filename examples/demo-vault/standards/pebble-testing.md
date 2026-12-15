---
keywords: [testing, test, testler, unit test, birim test, crash test, çökme testi, fake clock, sahte saat, flaky, kararsız, ci, coverage, kapsam]
links:
  - "[[pebble-code-review]]"
  - "[[pebble-lessons]]"
weights:
  pebble-code-review: 0.4
  pebble-lessons: 0.5
---

# Pebble Testing

- Run the full suite with `python -m unittest -q` before every pull request.
- Never call `time.sleep` in a test. Inject the fake clock instead.
- Every queue change needs one crash test: kill the worker mid-job and check the job runs again.
- Tests use an in-memory SQLite database unless they test file behavior.
- A flaky test is a bug. Fix it or delete it within a week.
