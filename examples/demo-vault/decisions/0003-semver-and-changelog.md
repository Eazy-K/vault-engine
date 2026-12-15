---
keywords: [semver, versioning, sürümleme, changelog, değişiklik günlüğü, version, sürüm, breaking change, uyumsuz değişiklik, decision, karar]
links:
  - "[[pebble-release-process]]"
weights:
  pebble-release-process: 0.7
---

# 0003 — Semantic versioning with a changelog

- **Date:** 2026-10-20
- **Status:** Accepted

## Context
Users pin Pebble versions. They need to see which upgrade can break them.

## Decision
Use semantic versioning. Every pull request that changes behavior adds one line to `CHANGELOG.md`.

## Consequences
- A breaking change bumps the major version, even before 1.0 is declared stable.
- Release notes come from the changelog without extra work.
