"""Single resolution point for the websocket dependency.

The controller (Extron ControlScript) has no pip, so websockets ships inside the
project at ``modules/libraries/websockets``. The rules that keep that copy
trustworthy are documented in docs/vendoring-websockets.md and enforced by
scripts/refresh_vendor.py.

Project code should never import the vendored package directly. Use::

    from modules.libraries import websockets_api
    api = websockets_api()
    async with api.serve(...)

On a development machine or in CI, an *installed* websockets that matches the
version pinned in websockets.vendor.json is used instead of the vendored copy.
That is deliberate: the tests then exercise the real upstream package, so API
drift is caught before it is vendored onto a device that cannot update itself.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
from typing import Optional

LIBRARY_DIR = os.path.dirname(os.path.abspath(__file__))
MANIFEST_PATH = os.path.join(LIBRARY_DIR, 'websockets.vendor.json')

VENDORED_PACKAGE = 'modules.libraries.websockets'

_cache: dict = {}


def read_manifest() -> dict:
    """The record of what is vendored: version, source artefact hash and prune list."""
    try:
        with open(MANIFEST_PATH) as handle:
            return json.load(handle)
    except (OSError, ValueError) as error:
        logging.warning(f'Could not read vendor manifest {MANIFEST_PATH}: {error}')
        return {}


def installed_version() -> Optional[str]:
    try:
        from importlib.metadata import version
    except ImportError:
        return None
    try:
        return version('websockets')
    except Exception:
        return None


class WebsocketsApi:
    """The handful of upstream names this project depends on, resolved once."""

    def __init__(self, package_name: str, source: str, version: str) -> None:
        server = importlib.import_module(f'{package_name}.asyncio.server')
        exceptions = importlib.import_module(f'{package_name}.exceptions')
        client = importlib.import_module(f'{package_name}.asyncio.client')
        self.serve = server.serve
        self.ServerConnection = server.ServerConnection
        self.Request = server.Request
        self.connect = client.connect
        self.ConnectionClosed = exceptions.ConnectionClosed
        self.WebSocketException = exceptions.WebSocketException
        self.source = source          # 'vendored' or 'installed'
        self.version = version

    def __repr__(self) -> str:
        return f'WebsocketsApi(source={self.source}, version={self.version})'


def websockets_api(prefer: str = 'auto') -> WebsocketsApi:
    """Returns the websocket implementation to use.

    prefer='auto'      installed copy when it matches the pinned version
    prefer='vendored'  always the copy carried inside the project
    prefer='installed' always the pip-installed copy (raises if absent)
    """
    manifest = read_manifest()
    pinned = manifest.get('version')
    available = installed_version()
    key = (prefer, pinned, available)
    if key in _cache:
        return _cache[key]

    if prefer == 'installed':
        package, source = 'websockets', 'installed'
    elif prefer == 'vendored':
        package, source = VENDORED_PACKAGE, 'vendored'
    elif available and available == pinned:
        package, source = 'websockets', 'installed'
    else:
        package, source = VENDORED_PACKAGE, 'vendored'

    if available and source == 'vendored' and available != pinned:
        logging.warning(
            f'Installed websockets {available} does not match the pinned version {pinned}; '
            f'using the vendored copy. Align them with: pip install "websockets=={pinned}"')

    try:
        importlib.import_module(package)
        version = getattr(importlib.import_module(package), '__version__', pinned or 'unknown')
    except ImportError as error:
        raise ImportError(f'No usable websockets implementation ({prefer}): {error}') from error

    api = WebsocketsApi(package, source, version)
    _cache[key] = api
    return api
