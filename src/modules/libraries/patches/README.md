# Local divergence from upstream

Drop `<serial>-<short-name>.patch` here when the project genuinely needs a change
inside websockets. `scripts/refresh_vendor.py` applies these in filename order
after unpacking the release artefact, re-applies them on every refresh, and fails
loudly if one no longer applies - which is the point: a patch that stops applying
means upstream fixed it, or the pin moved under you.

Rules:
- The vendored tree under `websockets/` is never edited by hand. Refreshes only.
- Every patch must be upstreamed as a PR to https://github.com/python-websockets/websockets
  so it can be deleted at the next version.
- Patches here are recorded in `websockets.vendor.json` under `patches`.
