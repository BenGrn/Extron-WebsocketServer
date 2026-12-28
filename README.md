# Extron WebsocketServer

ControlScript project for an Extron IPCP that exposes an EvokeAV system over
WebSockets, so a front end can subscribe to device and service state and send
commands back.

- **Target device:** Extron IPCP Pro 255Q xi (part 60-1914-01), see `WebsocketServer.json`
- **Runtime:** Extron ControlScript on the controller. **There is no pip on the device**, so third-party code is vendored - see [docs/vendoring-websockets.md](docs/vendoring-websockets.md)
- **Entry point:** `src/main.py` (`code_entry_file` in `WebsocketServer.json`)

## Layout

| Path | What lives there |
|---|---|
| `src/main.py` | Entry file: reports the ControlScript platform/version, imports the project pieces, calls `system.Initialize()` |
| `src/system.py` | System-wide wiring: services, clocks, connections |
| `src/devices.py` | Device definitions only; logic belongs in `system.py` |
| `src/variables.py` | Project-wide data |
| `src/ui/`, `src/control/` | Panel UI modules and control logic, separated by concern |
| `src/modules/evokeav/core/` | The object model: `System`, `DeviceBase`, `ServiceBase`, `Event` |
| `src/modules/services/` | `WebsocketService` - the WebSocket server and its subscription handling |
| `src/modules/libraries/` | Vendored `websockets` plus the import facade |
| `scripts/refresh_vendor.py` | Rebuilds the vendored dependency from a PyPI release |
| `tests/` | Zero-dependency test scripts (see below) |
| `tools/` | Helpers that run on the controller, e.g. `device_python_probe.py` |

## The object model

`System` holds devices and services. Each exposes an `Event` that a service can
subscribe to with `+=`, and `reprJSON()` produces the PascalCase payload sent to
clients, skipping internal attributes and event objects.

```python
from modules.evokeav.core import System
from modules.devices import DeviceA

system = System('Room')
system.devices.append(DeviceA('Projector'))

service = WebsocketService('Control API')
service.register_system(system)      # subscribes system, devices and services
service.start()
```

Unsubscribing is `event -= handler` and is safe for a handler that was never
subscribed. `WebsocketService.unregister_system(system)` detaches handlers that
are no longer needed by any remaining system.

## Running the tests

No third-party test framework is required on the device or on a dev machine:

```bash
python3 tests/run_all.py              # every suite, one summary
python3 tests/test_core.py            # Event, DeviceBase/ServiceBase, serialisation
python3 tests/test_service_messages.py
python3 tests/test_http_endpoints.py
python3 tests/test_websocket_service.py   # live server, ports 50577-50581
python3 tests/test_vendor_integrity.py
```

Each file is a plain script (`test_*` functions are discovered by
`tests/harness.py`) and exits non-zero on failure, so CI is just the script
itself. If a machine does have `pytest`, the same functions are collected by it.

## The vendored dependency

`src/modules/libraries/websockets/` is an extracted PyPI release, not a working
copy, and it is never edited by hand. The full contract is in
[docs/vendoring-websockets.md](docs/vendoring-websockets.md). The short version:

```bash
python3 scripts/refresh_vendor.py            # re-vendor the pinned version
python3 scripts/refresh_vendor.py --trim     # also drop sync/ and legacy/
python3 scripts/refresh_vendor.py --check    # CI: the tree must match its manifest
```

Code imports through the facade, never the vendored path:

```python
from modules.libraries import websockets_api
api = websockets_api()
async with api.serve(handler, host, port):
    ...
```

The facade prefers an installed package when its version matches the pin in
`websockets.vendor.json`, which is how CI exercises the real upstream library.

## Development setup

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt     # the pinned upstream release, dev side only
```

`requirements-dev.txt` must stay equal to `version` in
`src/modules/libraries/websockets.vendor.json`; Dependabot opens a PR when
upstream releases something new and the vendor workflow regenerates the copy.

Dependabot cannot see the controller - it reads the dev pin and the interpreter its
own CI declares - so its proposal is a candidate, not an instruction.
`refresh_vendor.py` refuses any release whose `requires_python` exceeds
`manifest.device_python`, and `--check` fails if the vendored copy already does.

The pin is **websockets 17.4** (`requires_python >= 3.11`) against a recorded
`device_python` of **3.11**. That 3.11 is an assumption about the IPCP Pro 255Q xi
deployment, stated in `device_python_source`; it has not been read off the device.

## Deploying

`WebsocketServer-certification.dat` is the built project artefact. Deploy with
Extron Global Configurator / Software ToolWorks against the controller named in
`WebsocketServer.json` (`192.168.3.29` on LAN, `192.168.254.250` on AVLAN).
Run `tools/device_python_probe.py` on the controller once and write what it reports
into `device_python` in the manifest - that value caps which releases can be
vendored at all, and the pin currently assumes it is 3.11.

## Current state to know about

- `system.Initialize()` still starts a plain echo server on port 50555;
  `WebsocketService` is implemented and tested but is not yet wired into
  `Initialize()`.
- The server accepts any origin and answers `GET /Systems` without authentication,
  and there is no TLS. Both are open decisions, not oversights.
- `WebsocketMessage` requires `Event`, `Data` and `SystemID`; a message missing one
  of them still raises `TypeError` during deserialisation.
