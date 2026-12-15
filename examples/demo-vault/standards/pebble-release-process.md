---
keywords: [release, sürüm çıkarma, yayın, tag, etiket, publish, yayınlama, checklist, kontrol listesi, rc, release candidate, aday sürüm]
links:
  - "[[0003-semver-and-changelog]]"
  - "[[pebble-testing]]"
weights:
  0003-semver-and-changelog: 0.8
  pebble-testing: 0.4
---

# Pebble Release Process

1. Confirm `main` is green and the changelog lists every change.
2. Choose the version number by the rules in [[0003-semver-and-changelog]].
3. Tag a release candidate and install it in a clean virtual environment.
4. Run the crash tests once more against the installed package.
5. Wait two days for feedback, then tag the final version.
6. Publish and copy the changelog section into the release notes.
