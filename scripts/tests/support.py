from __future__ import annotations

import faulthandler
import importlib.util
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path

REAL_TIME_MODULE_RUN = 700
REAL_TIME_WATCHDOG_GRACE = 30


def end_blocked_run() -> None:
    frame = sys._current_frames().get(threading.main_thread().ident)
    while frame and not isinstance(frame.f_locals.get("self"), unittest.TestCase):
        frame = frame.f_back
    blocked = frame.f_locals["self"].id() if frame else "a step outside the tests"
    print(f"The time bound of the module ended the run, blocked in: {blocked}", file=sys.__stderr__, flush=True)
    faulthandler.dump_traceback(file=sys.__stderr__)
    os._exit(1)


def bound_module_run(seconds: float = REAL_TIME_MODULE_RUN) -> None:
    watchdog = threading.Timer(seconds, end_blocked_run)
    watchdog.daemon = True
    watchdog.start()
    unittest.addModuleCleanup(watchdog.cancel)
    faulthandler.dump_traceback_later(seconds + REAL_TIME_WATCHDOG_GRACE, exit=True, file=sys.__stderr__)
    unittest.addModuleCleanup(faulthandler.cancel_dump_traceback_later)


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def git(repository: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
