"""Runs every test script in this folder and reports one summary.

Run from the repository root:  python3 tests/run_all.py
"""

import os
import subprocess
import sys

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(TESTS_DIR)

# Integration tests last: they bind real ports on 50577-50581 and are slower.
SUITES = [
    'test_core.py',
    'test_service_messages.py',
    'test_http_endpoints.py',
    'test_vendor_integrity.py',
    'test_websocket_service.py',
]


def main() -> int:
    results = []
    for suite in SUITES:
        path = os.path.join(TESTS_DIR, suite)
        print(f'--- {suite}')
        completed = subprocess.run([sys.executable, path], cwd=REPO, capture_output=True, text=True)
        summary = (completed.stdout + completed.stderr).strip().splitlines()
        for line in summary:
            if line.startswith(('PASS', 'FAIL', 'WARN', 'OK', 'ERROR')) or 'checks passed' in line:
                print(f'    {line}')
        results.append((suite, completed.returncode == 0))

    failed = [name for name, ok in results if not ok]
    print(f'\n{len(results) - len(failed)}/{len(results)} suites passed'
          + (f' - failed: {", ".join(failed)}' if failed else ''))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
