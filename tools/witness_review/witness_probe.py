"""pytest plugin loaded by `witness-review verify` (with -p witness_probe). It records, per test, which functions of
the project the test calls, and which tests fail. It needs nothing but pytest and is never imported by Witness itself.

Environment: WITNESS_ROOT (the project copy), WITNESS_OUT (where to write the JSON), WITNESS_TRACE=1 to record calls.
"""
import json
import os
import sys

import pytest

_ROOT = os.path.realpath(os.environ.get("WITNESS_ROOT", ".")) + os.sep
_OUT = os.environ.get("WITNESS_OUT")
_TRACE = os.environ.get("WITNESS_TRACE") == "1"
_calls, _failed, _passed, _real = {}, set(), set(), {}


def pytest_configure(config):
    # Same inputs on every run, and no time limit: a planted bug that only makes code slower is not a caught bug.
    try:
        from hypothesis import settings
        settings.register_profile("witness", derandomize=True, deadline=None, database=None)
        settings.load_profile("witness")
    except Exception:  # noqa: BLE001 - hypothesis settings are optional; probes run with its defaults
        pass


def _rel(filename):
    r = _real.get(filename)
    if r is None:
        p = os.path.realpath(filename)
        r = _real[filename] = p[len(_ROOT):].replace(os.sep, "/") if p.startswith(_ROOT) else ""
    return r


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    if not _TRACE:
        yield
        return
    seen = set()

    def prof(frame, event, arg):
        if event == "call":
            rel = _rel(frame.f_code.co_filename)
            if rel:
                seen.add((rel, frame.f_code.co_firstlineno))
    sys.setprofile(prof)
    try:
        yield
    finally:
        sys.setprofile(None)
        _calls[item.nodeid] = sorted(seen)


def pytest_runtest_logreport(report):
    if report.failed:
        _failed.add(report.nodeid)
    elif report.when == "call" and report.passed:
        _passed.add(report.nodeid)


def pytest_collectreport(report):
    if report.failed:
        _failed.add("collect::" + report.nodeid)


def pytest_sessionfinish(session, exitstatus):
    if _OUT:
        with open(_OUT, "w") as fh:
            json.dump({"calls": _calls, "failed": sorted(_failed), "passed": sorted(_passed - _failed),
                       "exit": int(exitstatus)}, fh)
