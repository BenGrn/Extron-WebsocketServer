"""Checks on the vendored websockets copy itself.

Run from the repository root:  python3 tests/test_vendor_integrity.py
"""

import json, os, subprocess, sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, 'src')
LIB = os.path.join(SRC, 'modules', 'libraries')
MANIFEST = os.path.join(LIB, 'websockets.vendor.json')
VENDOR = os.path.join(LIB, 'websockets')

REQUIRED_FIELDS = [
    'package', 'version', 'requires_python', 'license', 'source_url',
    'sdist_sha256', 'released_on', 'prune', 'files', 'tree_sha256',
    'refreshed_on', 'device_python',
]

results = []


def check(name, condition, detail=''):
    results.append((name, bool(condition), detail))
    print(f"{'PASS' if condition else 'FAIL'}  {name}{(' - ' + detail) if detail else ''}")


def main() -> int:
    # 1. The manifest exists and declares where the bytes came from.
    if not os.path.exists(MANIFEST):
        check('manifest exists', False, MANIFEST)
        return 1
    manifest = json.load(open(MANIFEST))
    missing = [f for f in REQUIRED_FIELDS if not manifest.get(f)]
    check('manifest records version, artefact hash and provenance', not missing, f'missing: {missing}')

    # 2. The vendored tree still matches the manifest byte for byte.
    result = subprocess.run([sys.executable, os.path.join(REPO, 'scripts', 'refresh_vendor.py'), '--check'],
                            capture_output=True, text=True)
    check('vendored tree matches manifest (no hand edits)', result.returncode == 0,
          (result.stdout or result.stderr).strip().splitlines()[-1] if result.returncode else '')

    # 3. The tree contains nothing that cannot run on the controller.
    strays = []
    for root, dirs, names in os.walk(VENDOR):
        dirs[:] = [d for d in dirs if d != '__pycache__']
        for name in names:
            if name.endswith(('.pyc', '.pyo', '.c', '.pyi')) or name in ('py.typed', '__main__.py'):
                strays.append(os.path.relpath(os.path.join(root, name), VENDOR))
    check('no build artefacts or non-runtime files vendored', not strays, ', '.join(strays[:6]))
    check('license file shipped with the vendored copy', os.path.exists(os.path.join(VENDOR, 'LICENSE')))

    # 4. Only the facade may reach the vendored package.
    offenders = []
    for root, dirs, names in os.walk(SRC):
        dirs[:] = [d for d in dirs if d not in ('__pycache__', 'libraries')]
        for name in names:
            if not name.endswith('.py'):
                continue
            path = os.path.join(root, name)
            text = open(path).read()
            if 'modules.libraries.websockets' in text:
                offenders.append(os.path.relpath(path, REPO))
    check('project code imports through the facade, not the vendored path', not offenders, ', '.join(offenders))

    # 5. The facade resolves and reports which implementation it picked.
    sys.path.insert(0, SRC)
    from modules.libraries import websockets_api
    api = websockets_api()
    check('facade resolves serve/Request/ConnectionClosed',
          all(getattr(api, attr, None) is not None for attr in ('serve', 'Request', 'ConnectionClosed')),
          repr(api))
    check('facade version matches the pinned version', api.version == manifest['version'],
          f'facade {api.version} vs manifest {manifest["version"]}')

    # Advisory, not a failure: the controller's Python version is a fact only a
    # run on the device can supply, and it caps how far the pin may be bumped.
    if str(manifest.get('device_python', '')).startswith('TODO'):
        print('WARN  manifest.device_python is not recorded yet - run tools/device_python_probe.py on the controller')

    failures = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failures)}/{len(results)} checks passed")
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
