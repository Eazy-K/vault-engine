---
keywords: [idempotency key, dedupe token, tekrar önleme anahtarı, idempotent, eş etkili]
links:
  - "[[0002-at-least-once-delivery]]"
weights:
  0002-at-least-once-delivery: 0.5
---

# Research: Idempotency Keys

- Give every job a unique key when it is enqueued.
- A handler stores the key with its result in the same transaction as the side effect.
- On a repeat, the handler finds the key and returns the stored result without redoing the work.
- Pebble passes `job.key` to every handler for this purpose.
- Keys older than 7 days can be deleted. A job rarely repeats later than that.
