#!/usr/bin/env python3
"""Refresh and verify the vendored websockets dependency.

The ControlScript runtime on the controller has no pip, so websockets ships
inside the project. That only stays safe if the vendored tree is always a copy
of a *release artefact* whose hash is recorded in the manifest - never a
hand-copied working tree. This script needs nothing but the standard library,
so it runs the same way on a dev box, in CI, and on a build server.

Usage
    python3 scripts/refresh_vendor.py --check              CI: verify tree matches manifest
    python3 scripts/refresh_vendor.py                      Refresh to the pinned version
    python3 scripts/refresh_vendor.py --to 14.1            Re-pin to another release, then refresh
    python3 scripts/refresh_vendor.py --to 15.0 --trim     Also drop sync/ and legacy/ subpackages
    python3 scripts/refresh_vendor.py --test               Refresh (or check) then run the test suite
"""

from __future__ import annotations

import argparse, hashlib, io, json, os, re, subprocess, sys, tarfile, tempfile, urllib.request
from datetime import datetime, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, 'src')
VENDOR_PARENT = os.path.join(SRC, 'modules', 'libraries')
VENDOR_DIR = os.path.join(VENDOR_PARENT, 'websockets')
MANIFEST = os.path.join(VENDOR_PARENT, 'websockets.vendor.json')
PATCH_DIR = os.path.join(VENDOR_PARENT, 'patches')
PYPI_JSON = 'https://pypi.org/pypi/{package}/json'
PYPI_VERSION_JSON = 'https://pypi.org/pypi/{package}/{version}/json'

PACKAGE = 'websockets'

# Files that are never loaded at runtime on the controller: build inputs, type
# stubs, CLI entry point, and the upstream test/docs tree.
DEFAULT_PRUNE = [
    '__pycache__', '*.pyc', '*.pyo', '*.c', '*.pyx', '*.pyi', 'py.typed',
    '__main__.py', 'cli.py', 'tests', 'docs', 'examples', '*.md',
]
# Optional deeper trim: websockets.asyncio does not import these, but the trim
# is only accepted if the smoke test in step 4 still imports what the project uses.
# 'sync'/'legacy' are the retired API; 'trio' is the other backend and imports
# the third-party trio package, which the controller cannot install.
TRIM_PACKAGES = ['sync', 'legacy', 'trio']


def log(msg: str) -> None:
    print(msg)


def fail(msg: str) -> None:
    print(f'ERROR: {msg}')
    sys.exit(1)


# --------------------------------------------------------------------------- #
# PyPI access
# --------------------------------------------------------------------------- #
DEVICE_PYTHON_TODO = 'TODO: record sys.version from the controller (tools/device_python_probe.py)'


def device_ceiling(manifest: dict) -> tuple | None:
    """The controller's Python as (major, minor), or None when it is not recorded.

    Kept lenient because the field also carries a TODO string and may later read
    like "3.11 (probed 2026-12-28)" - only the first X.Y in it is used.
    """
    match = re.search(r'\d+\.\d+', str(manifest.get('device_python') or ''))
    return tuple(int(part) for part in match.group(0).split('.')) if match else None


def requires_python_version(requires: str) -> tuple | None:
    """The minimum interpreter a release asks for, from a specifier like ">=3.11"."""
    match = re.search(r'>=\s*(\d+\.\d+)', requires or '')
    return tuple(int(part) for part in match.group(1).split('.')) if match else None


def exceeds_device_ceiling(requires: str, manifest: dict) -> bool:
    ceiling = device_ceiling(manifest)
    minimum = requires_python_version(requires)
    return bool(ceiling and minimum and minimum > ceiling)


def manifest_ceiling_or_todo(manifest: dict) -> str:
    ceiling = device_ceiling(manifest)
    return '.'.join(str(part) for part in ceiling) if ceiling else 'unrecorded'


def license_of(info: dict) -> str:
    """PyPI moved the licence out of `license`: newer releases expose it as
    `license_expression`, or only through the classifiers."""
    expression = info.get('license_expression') or info.get('license')
    if expression:
        return str(expression).strip()
    for classifier in info.get('classifiers') or []:
        if classifier.startswith('License ::'):
            return classifier.split(' :: ')[-1].strip()
    return ''


def release_info(version: str | None) -> dict:
    url = PYPI_VERSION_JSON.format(package=PACKAGE, version=version) if version else PYPI_JSON.format(package=PACKAGE)
    with urllib.request.urlopen(url, timeout=30) as response:
        data = json.load(response)
    info = data['info']
    files = data['urls']
    sdist = next((f for f in files if f['packagetype'] == 'sdist'), None)
    if sdist is None:
        fail(f'no sdist published for {PACKAGE} {info["version"]}')
    return {
        'version': info['version'],
        'requires_python': info.get('requires_python') or '',
        'license': license_of(info),
        'filename': sdist['filename'],
        'url': sdist['url'],
        'sha256': sdist['digests']['sha256'],
        'released_on': sdist['upload_time'][:10],
    }


def available_versions() -> list[str]:
    with urllib.request.urlopen(PYPI_JSON.format(package=PACKAGE), timeout=30) as response:
        data = json.load(response)
    releases = [v for v, files in data['releases'].items() if files]
    def key(v):
        parts = []
        for chunk in v.replace('-', '.').split('.'):
            parts.append(int(chunk) if chunk.isdigit() else 0)
        return parts
    return sorted(releases, key=key)


# --------------------------------------------------------------------------- #
# Sdist -> vendored file map
# --------------------------------------------------------------------------- #
def download(url: str, expected_sha256: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:
        data = response.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        fail(f'sha256 mismatch for {url}: expected {expected_sha256}, got {digest}')
    return data


def sdist_files(blob: bytes) -> dict[str, bytes]:
    """Returns {relative_path: content} for the package's runtime tree."""
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        for member in tar:
            if not member.isfile():
                continue
            name = member.name
            if '/src/websockets/' in name:
                out[name.split('/src/websockets/', 1)[1]] = tar.extractfile(member).read()
            elif name.endswith('/LICENSE'):
                out['LICENSE'] = tar.extractfile(member).read()
    if not out:
        fail('sdist contained no src/websockets tree')
    return out


def matches(name: str, patterns: list[str]) -> bool:
    import fnmatch
    parts = name.split('/')
    for pattern in patterns:
        if fnmatch.fnmatch(name, pattern) or any(fnmatch.fnmatch(part, pattern) for part in parts):
            return True
    return False


def prune(files: dict[str, bytes], patterns: list[str], trim: list[str]) -> dict[str, bytes]:
    keep = {}
    for name, content in files.items():
        if name == 'LICENSE':
            keep[name] = content
            continue
        if matches(name, patterns):
            continue
        if trim and (name.split('/')[0] in trim):
            continue
        keep[name] = content
    return keep


def tree_digest(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(name.encode('utf-8'))
        digest.update(hashlib.sha256(files[name]).hexdigest().encode('utf-8'))
    return digest.hexdigest()


def read_tree(directory: str) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for root, dirs, names in os.walk(directory):
        dirs[:] = [d for d in dirs if d != '__pycache__']
        for name in names:
            if name.endswith(('.pyc', '.pyo')):
                continue
            path = os.path.join(root, name)
            out[os.path.relpath(path, directory)] = open(path, 'rb').read()
    return out


def apply_patches(files: dict[str, bytes]) -> tuple[dict[str, bytes], list[str]]:
    """Patches are the only sanctioned way to diverge from a release artefact."""
    if not os.path.isdir(PATCH_DIR):
        return dict(files), []
    patches = sorted(p for p in os.listdir(PATCH_DIR) if p.endswith('.patch'))
    if not patches:
        return dict(files), []
    with tempfile.TemporaryDirectory() as tmp:
        staging = os.path.join(tmp, PACKAGE)
        os.makedirs(staging)
        for name, content in files.items():
            target = os.path.join(staging, name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            open(target, 'wb').write(content)
        for patch in patches:
            result = subprocess.run(
                ['patch', '-p1', '-i', os.path.join(PATCH_DIR, patch), '-d', staging],
                capture_output=True, text=True)
            if result.returncode != 0:
                fail(f'patch {patch} failed to apply:\n{result.stdout}\n{result.stderr}')
            log(f'  applied patch {patch}')
        return read_tree(staging), patches


# --------------------------------------------------------------------------- #
# Smoke test: the imports the project actually performs
# --------------------------------------------------------------------------- #
SMOKE_IMPORTS = [
    ('websockets.asyncio.server', ['serve', 'ServerConnection', 'Request']),
    ('websockets.exceptions', ['ConnectionClosed', 'WebSocketException']),
    ('websockets.extensions.permessage_deflate', ['PerMessageDeflate', 'ServerPerMessageDeflateFactory']),
]


def smoke_test(vendor_parent: str) -> list[str]:
    sys.path.insert(0, vendor_parent)
    problems = []
    try:
        for module_name, attributes in SMOKE_IMPORTS:
            module = __import__(module_name, fromlist=['__name__'])
            for attribute in attributes:
                if not hasattr(module, attribute):
                    problems.append(f'{module_name} has no {attribute}')
    except Exception as error:
        problems.append(f'import failed: {error!r}')
    sys.path.pop(0)
    return problems


# --------------------------------------------------------------------------- #
# Manifest
# --------------------------------------------------------------------------- #
def load_manifest() -> dict:
    if not os.path.exists(MANIFEST):
        return {}
    return json.load(open(MANIFEST))


def write_manifest(manifest: dict) -> None:
    with open(MANIFEST, 'w') as handle:
        json.dump(manifest, handle, indent=2)
        handle.write('\n')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--to', metavar='VERSION', help='pin to this release and refresh')
    parser.add_argument('--check', action='store_true', help='verify the vendored tree matches the manifest')
    parser.add_argument('--trim', action='store_true', help=f'also drop {", ".join(TRIM_PACKAGES)} subpackages')
    parser.add_argument('--list-versions', action='store_true', help='list available releases')
    parser.add_argument('--test', action='store_true', help='run tests/<test suite> afterwards')
    parser.add_argument('--ignore-device-ceiling', action='store_true',
                        help=f'allow a release whose requires_python the controller cannot satisfy (default: refuse). '
                             f'The ceiling is manifest.device_python, currently {manifest_ceiling_or_todo(load_manifest())}')
    args = parser.parse_args()

    if args.list_versions:
        log('\n'.join(available_versions()))
        return 0

    manifest = load_manifest()
    pin = args.to or manifest.get('version')

    if args.check:
        if not manifest:
            fail(f'no manifest at {MANIFEST}')
        tree = read_tree(VENDOR_DIR)
        digest = tree_digest(tree)
        if digest != manifest.get('tree_sha256'):
            log(f'ERROR: vendored tree does not match the manifest.')
            log(f'  manifest tree_sha256 : {manifest.get("tree_sha256")}')
            log(f'  current tree_sha256  : {digest}')
            log('  The vendored tree must only change through this script (or a patch in modules/libraries/patches).')
            log('  Refresh with: python3 scripts/refresh_vendor.py --to <version>')
            return 1
        problems = smoke_test(VENDOR_PARENT)
        if problems:
            fail('vendored tree is incomplete:\n  ' + '\n  '.join(problems))
        if exceeds_device_ceiling(manifest.get('requires_python', ''), manifest):
            fail(f'websockets {manifest["version"]} requires Python {manifest["requires_python"]}, but '
                 f'manifest.device_python is {manifest_ceiling_or_todo(manifest)}. The controller cannot run '
                 f'this copy; re-pin to a release the device satisfies.')
        log(f'OK: websockets {manifest["version"]} matches manifest ({len(tree)} files, {digest[:12]}...)')
        return 0

    info = release_info(pin)
    if exceeds_device_ceiling(info['requires_python'], manifest):
        message = (f'{PACKAGE} {info["version"]} requires Python {info["requires_python"]}, but the controller '
                   f'reports Python {manifest_ceiling_or_todo(manifest)} (manifest.device_python). '
                   f'Refuse to vendor a copy the device cannot import.')
        if args.ignore_device_ceiling:
            log(f'WARN: {message} - continuing because --ignore-device-ceiling was given.')
        else:
            fail(message + ' Override with --ignore-device-ceiling if the recorded version is wrong.')
    log(f'Downloading {info["filename"]} (sha256 {info["sha256"][:12]}...)')
    blob = download(info['url'], info['sha256'])
    files = sdist_files(blob)
    patterns = list(manifest.get('prune') or DEFAULT_PRUNE)
    kept = prune(files, patterns, TRIM_PACKAGES if args.trim else [])
    files, patch_names = apply_patches(kept)
    digest = tree_digest(files)

    # Stage the candidate tree, verify it, and only then replace the vendor tree,
    # so a failed refresh can never leave a half-written dependency behind.
    with tempfile.TemporaryDirectory() as staging_parent:
        staging = os.path.join(staging_parent, PACKAGE)
        os.makedirs(staging)
        for name, content in files.items():
            target = os.path.join(staging, name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            open(target, 'wb').write(content)

        problems = smoke_test(staging_parent)
        if problems:
            hint = '\nRe-run without --trim.' if args.trim else ''
            fail(f'vendored tree failed the smoke test{" (--trim)" if args.trim else ""}:\n  ' +
                 '\n  '.join(problems) + hint)

        for name, content in files.items():
            target = os.path.join(VENDOR_DIR, name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            open(target, 'wb').write(content)
    # Remove files the new release no longer ships, then any directories left empty.
    stale = [name for name in read_tree(VENDOR_DIR) if name not in files]
    for name in stale:
        os.remove(os.path.join(VENDOR_DIR, name))
    for root, dirs, _names in os.walk(VENDOR_DIR, topdown=False):
        for name in dirs:
            path = os.path.join(root, name)
            if not os.listdir(path):
                os.rmdir(path)

    manifest.update({
        'package': PACKAGE,
        'version': info['version'],
        'requires_python': info['requires_python'],
        'license': info['license'],
        'license_file': 'websockets/LICENSE',
        'source_url': info['url'],
        'sdist_sha256': info['sha256'],
        'released_on': info['released_on'],
        'prune': patterns,
        'trim': TRIM_PACKAGES if args.trim else manifest.get('trim', []),
        'patches': patch_names,
        'files': len(files),
        'tree_sha256': digest,
        'refreshed_on': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
        'device_python': manifest.get('device_python') or 'TODO: record sys.version from the controller (tools/device_python_probe.py)',
        'notes': manifest.get('notes') or 'Vendored pure-Python copy. Never edit by hand: refresh with scripts/refresh_vendor.py.',
    })
    write_manifest(manifest)
    log(f'Vendored {PACKAGE} {info["version"]}: {len(files)} files, tree_sha256 {digest[:12]}...')
    log(f'Manifest written to {os.path.relpath(MANIFEST, REPO)}')

    if args.test:
        return subprocess.run([sys.executable, os.path.join(REPO, 'tests', 'test_websocket_service.py')]).returncode
    return 0


if __name__ == '__main__':
    sys.exit(main())
