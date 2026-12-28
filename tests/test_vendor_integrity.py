"""Checks on the vendored websockets copy itself.

Run from the repository root:  python3 tests/test_vendor_integrity.py
"""

import json, os, re, subprocess, sys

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

    # The pin must be something the controller can actually import. The version
    # is a fact only a run on the device can supply; until then it is an
    # assumption, and refresh_vendor.py refuses anything above it.
    sys.path.insert(0, os.path.join(REPO, 'scripts'))
    import importlib.util as spec_loader
    spec = spec_loader.spec_from_file_location('refresh_vendor', os.path.join(REPO, 'scripts', 'refresh_vendor.py'))
    refresh_vendor = spec_loader.module_from_spec(spec)
    spec.loader.exec_module(refresh_vendor)

    ceiling = refresh_vendor.device_ceiling(manifest)
    check('manifest records a device Python version', ceiling is not None,
          str(manifest.get('device_python', '')))
    check('pinned release is importable on the controller\'s Python',
          not refresh_vendor.exceeds_device_ceiling(manifest.get('requires_python', ''), manifest),
          f'pin requires {manifest.get("requires_python")}, controller is {manifest.get("device_python")}')
    for version, requires in (('14.0', '>=3.9'), ('17.4', '>=3.11')):
        check(f'guard allows {version} ({requires}) on the recorded controller',
              not refresh_vendor.exceeds_device_ceiling(requires, manifest),
              f'controller {refresh_vendor.manifest_ceiling_or_todo(manifest)}')
    check('guard refuses a release above the controller',
          refresh_vendor.exceeds_device_ceiling('>=3.12', manifest),
          f'a >=3.12 release must not be vendored onto {manifest.get("device_python")}')

    # CI must not claim coverage of an interpreter the device cannot run: the
    # matrix floor is the controller's version, not upstream's floor.
    workflow = os.path.join(REPO, '.github', 'workflows', 'tests.yml')
    if ceiling and os.path.exists(workflow):
        matrix = re.search(r'python-version:\s*\[([^\]]+)\]', open(workflow).read())
        versions = sorted(tuple(int(p) for p in re.search(r'\d+\.\d+', v).group(0).split('.'))
                          for v in re.findall(r'"[^"]+"', matrix.group(1))) if matrix else []
        check('CI matrix does not test below the controller\'s Python',
              bool(versions) and versions[0] >= ceiling,
              f'matrix {[".".join(map(str, v)) for v in versions]} vs controller {refresh_vendor.manifest_ceiling_or_todo(manifest)}')
    else:
        print('WARN  no CI matrix to compare against the recorded device_python')

    if not manifest.get('device_python_source'):
        print('WARN  manifest.device_python has no source note - record where the version came from')

    failures = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failures)}/{len(results)} checks passed")
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
