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

The prune list keeps the device copy small. For 17.4: 28 files / 384 KB with
`--trim`, which drops `sync/`, `legacy/` and `trio/` (the trio backend imports the
third-party `trio` package the controller cannot install) plus the `cli.py` command
line entry. Trim is verified by the smoke test, not assumed.

## 4. Dependabot finds the update, CI proves it

`requirements-dev.txt` pins `websockets==17.4` on the dev side and must equal the
manifest `version`. Dependabot (`.github/dependabot.yml`) opens a PR when upstream
releases something new; `websockets-vendor.yml` then runs `--check`, the functional
suite and the integrity suite. Because the dev pin installs the *real* package and
the facade prefers it (see below), a PR that breaks the API fails there, before a
new version is ever pushed onto a device that cannot update itself.

Dependabot reads `requirements-dev.txt` and the interpreter its own CI declares -
it has no view of the controller, so it proposes whatever upstream just released.
That makes a Dependabot bump a candidate, not an instruction. The ceiling is
enforced here instead: `--check` and every refresh compare the release's
`requires_python` against `manifest.device_python` and refuse to vendor past it.

Bumping across majors needs care: `websockets.legacy` was deprecated/removed in 14
and `serve` now lives in `websockets.asyncio`. `process_request` / `Request.respond`
behaviour is re-tested at each major rather than assumed.

## The version ceiling is the device, not PyPI

`device_python` is recorded as **3.11** on the assumption that the IPCP Pro 255Q xi
deployment targets that version; `device_python_source` in the manifest says it is
an assumption, and `tools/device_python_probe.py` on the controller should confirm
it before the ceiling is ever raised.

| Release | requires_python | Status |
|---|---|---|
| 14.0 | >= 3.9 | previous pin |
| 17.4 | >= 3.11 | current pin |
| any future >= 3.12 release | >= 3.12 | refused by the guard |

Track the newest release the controller can actually import, not the newest release.
If the probe reports a different version, change `device_python` first and let the
guard decide what may be vendored.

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
