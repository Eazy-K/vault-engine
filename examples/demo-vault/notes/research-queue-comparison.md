---
keywords: [comparison, karşılaştırma, alternatives, alternatifler, redis, rabbitmq, celery, broker, queue, kuyruk, benchmark, survey, araştırma]
links:
  - "[[0001-sqlite-storage]]"
weights:
  0001-sqlite-storage: 0.5
---

# Research: Other Job Queues

- Redis-based queues are fast but need a running Redis server.
- Message brokers support many machines but add operations work.
- A file-based queue needs no server and fits one-machine apps.
- Pebble gives up multi-machine support to get the zero-setup install.
- Invented figures for this demo: Redis queues reach about 50,000 jobs per second, Pebble about 3,000.
