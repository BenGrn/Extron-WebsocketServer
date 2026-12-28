"""Run once on the controller to record the facts the vendor manifest needs.

Load this as a temporary ControlScript project entry file (or paste the body into
main.py, deploy, read the program log, then remove it). The Python version the
device reports is the ceiling for the websockets pin: scripts/refresh_vendor.py
may not vend a release whose requires_python the controller cannot satisfy.

Record the values in src/modules/libraries/websockets.vendor.json under
"device_python", and set the version band in requirements-dev.txt to match.
"""

import platform, sys

try:
    from extronlib import Platform, Version
    print(f'[probe] ControlScript platform={Platform()} version={Version()}')
except ImportError:
    print('[probe] extronlib not available (running off-device)')

print(f'[probe] python={sys.version}')
print(f'[probe] python_version={platform.python_version()}')
print(f'[probe] executable={sys.executable}')

# The runtime features the vendored websockets copy depends on.
for module in ('asyncio', 'ssl', 'http', 'hashlib', 'secrets', 'zlib', 'uuid'):
    try:
        __import__(module)
        print(f'[probe] module {module}=ok')
    except Exception as error:
        print(f'[probe] module {module}=MISSING ({error})')
