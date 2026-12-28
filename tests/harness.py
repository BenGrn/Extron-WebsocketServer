"""Zero-dependency test harness.

Every tests/test_*.py is a plain script:  python3 tests/test_core.py
Each test_* function in the module is discovered and run in name order. Async
tests are run with asyncio.run. The same functions are collected by pytest if a
machine happens to have it installed, so nothing here needs to be rewritten
later.

A test reports itself by raising AssertionError; the harness records it and
carries on, so one broken behaviour does not hide the rest.
"""

import asyncio
import inspect
import os
import sys
import traceback

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)


def run_module(module):
    """Run every test_* function in an imported module. Returns the exit code."""
    tests = sorted(
        (name, fn) for name, fn in vars(module).items()
        if name.startswith('test_') and callable(fn)
    )
    passed, failed = 0, []

    for name, fn in tests:
        try:
            if inspect.iscoroutinefunction(fn):
                asyncio.run(fn())
            else:
                fn()
            print(f'PASS  {name}')
            passed += 1
        except AssertionError as error:
            print(f'FAIL  {name} - {error}')
            failed.append(name)
        except Exception as error:
            print(f'FAIL  {name} - {type(error).__name__}: {error}')
            traceback.print_exc(limit=2)
            failed.append(name)

    total = passed + len(failed)
    print(f'\n{passed}/{total} checks passed' + (f' - failed: {", ".join(failed)}' if failed else ''))
    return 1 if failed else 0


def main(entry_file, module_name=None):
    """Entry point used by tests/test_*.py scripts."""
    here = os.path.dirname(os.path.abspath(entry_file))
    sys.path.insert(0, here)
    module = __import__(module_name or os.path.splitext(os.path.basename(entry_file))[0])
    return run_module(module)
