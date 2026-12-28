# Vendoring websockets

The target device (IPCP Pro 255Q xi, ControlScript) has no pip, so the dependency
ships inside the project. Vendoring is the right call. What makes it safe is a
contract around it, and that contract has four parts.

## 1. Only release artefacts, never working trees

`src/modules/libraries/websockets/` is always an extracted copy of a published
sdist from PyPI. It is never copied from a clone of the upstream repo and never
hand-edited. `version.py` in an unpacked release says `released = True`; if you
ever see `released = False`, someone vendored a development checkout, which is
unattributable and unauditable.

Before this process existed, the vendored copy claimed 14.0 while carrying an
unreleased upstream snapshot: 15 of its 44 files differed from the 14.0 sdist, and
28 compiled `.pyc` files for CPython 3.12/3.14 were committed alongside it.

## 2. The manifest is the record

`src/modules/libraries/websockets.vendor.json` holds the version, the source URL,
the sha256 of the sdist, its release date, `requires_python`, the prune list, the
patches applied, a hash of the resulting tree, and the controller's own Python
version (`device_python`). Refresh it only through the script, so the record can
never drift from the bytes it describes.

## 3. Refresh with the script, on the dev side

```bash
python3 scripts/refresh_vendor.py --list-versions     # what upstream has published
python3 scripts/refresh_vendor.py                     # re-vendor the pinned version
python3 scripts/refresh_vendor.py --to 15.0 --trim    # re-pin, and drop unused subpackages
python3 scripts/refresh_vendor.py --check             # CI: tree must match the manifest
```

Standard library only - no pip required, so it behaves identically on a laptop, in
CI, or on a build server. `--to` downloads the sdist, verifies its sha256 against
PyPI, extracts `src/websockets/`, applies the prune list and any patches in
`src/modules/libraries/patches/`, smoke-tests the imports this project actually
uses, stages the result, and only then replaces the vendor tree.

The prune list keeps the device copy small: 632 KB / 44 files full, 360 KB / 29
files with `--trim` (drops `sync/` and `legacy/`, which `websockets.asyncio` never
imports). Trim is verified by the smoke test, not assumed.

## 4. Dependabot finds the update, CI proves it

`requirements-dev.txt` pins `websockets==14.0` on the dev side and must equal the
manifest `version`. Dependabot (`.github/dependabot.yml`) opens a PR when upstream
releases something new; `websockets-vendor.yml` then runs `--check`, the functional
suite and the integrity suite. Because the dev pin installs the *real* package and
the facade prefers it (see below), a PR that breaks the API fails there, before a
new version is ever pushed onto a device that cannot update itself.

Bumping across majors needs care: `websockets.legacy` was deprecated/removed in 14
and `serve` now lives in `websockets.asyncio`. `process_request` / `Request.respond`
behaviour is re-tested at each major rather than assumed.

## The version ceiling is the device, not PyPI

Upstream 17.4 requires Python >= 3.11; 14.0 requires >= 3.9. Track the newest
release the controller can actually import, not the newest release. Run
`tools/device_python_probe.py` on the device once, write the reported version into
`device_python`, and cap the band in `requirements-dev.txt` accordingly.

## Import through the facade

```python
from modules.libraries import websockets_api
api = websockets_api()
async with api.serve(...)
```

`src/modules/libraries/__init__.py` prefers an installed package when its version
matches the pin (dev machines, CI) and falls back to the vendored copy otherwise,
warning when an installed copy disagrees with the pin. That is the single switch
point if the device ever gains a package manager, and it is what makes "tests run
against the real upstream library" the default on the dev side.
