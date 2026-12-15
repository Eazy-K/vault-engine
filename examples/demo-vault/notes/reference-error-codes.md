---
keywords: [error codes, hata kodları, errors, hatalar, exception, istisna, retryable, yeniden denenebilir, reference, referans, failure, başarısızlık]
links:
  - "[[0004-retry-backoff-with-jitter]]"
weights:
  0004-retry-backoff-with-jitter: 0.5
---

# Reference: Pebble Error Codes

| Code | Meaning | Retried |
|------|---------|---------|
| PBL-100 | Handler raised an exception | yes |
| PBL-101 | Handler timed out | yes |
| PBL-200 | Job payload is not valid JSON | no |
| PBL-201 | Unknown handler name | no |
| PBL-300 | Queue file is locked | yes |

- Every error message includes the job id.
