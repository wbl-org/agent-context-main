#!/usr/bin/env python3
"""What `run_checks.py` keeps on this machine between runs of its unit tests.

Both live in the machine-wide state directory of `machine_lock.py`, outside
every checkout, so all clones and worktrees share them:

- `UnitCache`, under `check-cache/`: the passing result of each unit-test
  unit, keyed by the Git tree checked, the unit, the Python that ran it, and
  the distributions installed for it. The tree covers every script and test,
  so a hit means the same unit already passed on the same files;
  `run_checks.py` uses it only for a clean checkout, whose files are that
  tree, and stores a pass only when the checkout still holds that tree once
  the units ran. Only passes are stored, and entries expire after
  `CACHE_DAYS`;
- the duration history, `test-durations.json`: the last `SAMPLES_KEPT`
  durations of every unit that ran, so `duration_warnings` can flag a unit
  approaching its timeout before it times out under load.
"""

from __future__ import annotations

import functools
import hashlib
import importlib.metadata
import json
import os
import sys
import time
from pathlib import Path

import machine_lock
from script_helpers import utc_timestamp as _now
from script_helpers import write_json as _write_json

CACHE_DIRECTORY = "check-cache"
CACHE_SCHEMA = 1
CACHE_DAYS = 14
DURATIONS_FILE = "test-durations.json"
DURATIONS_LOCK = "test-durations.lock"
DURATIONS_LOCK_STALE_SECONDS = 60
SAMPLES_KEPT = 5
# A unit above this share of its timeout is one bad day of slow process
# creation away from timing out; the repository splits it rather than raising
# the timeout.
WARNING_FRACTION = 0.6


def interpreter_key() -> str:
    """The Python that runs the units: another version or environment may pass or fail differently."""
    return f"{sys.version} {sys.platform} {os.path.normcase(sys.executable)}"


@functools.cache
def distributions_key() -> str:
    """The installed distributions, by name and version: an upgraded dependency may pass or fail differently.

    Reading every distribution's metadata takes a moment, so it is read once per process.
    """
    found = set()
    for distribution in importlib.metadata.distributions():
        metadata = distribution.metadata
        if metadata is not None and metadata.get("Name"):
            found.add(f"{metadata['Name']}=={metadata.get('Version')}")
    return hashlib.sha256("\n".join(sorted(found)).encode("utf-8")).hexdigest()


class UnitCache:
    """Passing unit results of one Git tree."""

    def __init__(self, directory: Path, tree: str):
        self.directory = directory
        self.tree = tree

    def _path(self, label: str) -> Path:
        key = hashlib.sha256(
            f"{CACHE_SCHEMA}\0{self.tree}\0{label}\0{interpreter_key()}\0{distributions_key()}".encode("utf-8")
        ).hexdigest()
        return self.directory / key[:2] / f"{key}.json"

    def get(self, label: str) -> dict | None:
        """The recorded pass of `label` on this tree: its test counts and duration, or None."""
        try:
            data = json.loads(self._path(label).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("tree") != self.tree or data.get("label") != label:
            return None
        return data

    def put(self, label: str, run: dict) -> None:
        """Record a passing run of `label`; a failure to write only loses the reuse."""
        record = {
            "schemaVersion": CACHE_SCHEMA,
            "tree": self.tree,
            "label": label,
            "passedAt": _now(),
            **{key: run.get(key, 0) for key in ("tests", "skipped", "durationSeconds")},
        }
        try:
            _write_json(self._path(label), record)
        except (OSError, ValueError):
            pass

    def prune(self, days: float = CACHE_DAYS) -> None:
        """Delete entries older than `days`, of every tree."""
        cutoff = time.time() - days * 24 * 60 * 60
        for entry in self.directory.glob("*/*.json"):
            try:
                if entry.stat().st_mtime < cutoff:
                    entry.unlink()
            except OSError:
                pass


def _is_seconds(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def read_durations(path: Path) -> dict[str, dict]:
    """The recorded units, keeping only well-formed units and samples.

    The file is machine-wide and may be hand-edited or written by another
    version: a unit that is not a mapping, samples that are not a list, and a
    sample without numeric `seconds` are dropped with one warning on stderr, so
    reading the history never fails a check.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    units = data.get("units") if isinstance(data, dict) else None
    if not isinstance(units, dict):
        return {}
    kept: dict[str, dict] = {}
    dropped = False
    for label, entry in units.items():
        samples = entry.get("samples", []) if isinstance(entry, dict) else None
        if not isinstance(samples, list):
            dropped = True
            continue
        valid = [sample for sample in samples if isinstance(sample, dict) and _is_seconds(sample.get("seconds"))]
        dropped = dropped or len(valid) != len(samples)
        kept[label] = {**entry, "samples": valid}
    if dropped:
        print(f"Agent Context checks: ignored malformed entries of {path}", file=sys.stderr)
    return kept


def record_durations(path: Path, runs: list[dict]) -> dict[str, dict]:
    """Add the duration of each run (label, durationSeconds, limitSeconds, timeoutSeconds) and return the history.

    Concurrent checks update the file under a short machine-wide lock; when it
    cannot be taken in time, or the system refuses it, as when a directory
    stands at its path, the history is returned without this run's samples:
    the history only feeds warnings, so it never fails a check.
    """
    lock = path.with_name(DURATIONS_LOCK)
    deadline = time.monotonic() + DURATIONS_LOCK_STALE_SECONDS
    token = None
    try:
        while token is None and time.monotonic() < deadline:
            token = machine_lock.acquire(lock, {"purpose": "test-durations"}, DURATIONS_LOCK_STALE_SECONDS)
            if token is None:
                time.sleep(0.2)
    except (OSError, ValueError):
        token = None
    units = read_durations(path)
    if token is None:
        return units
    try:
        for run in runs:
            entry = units.setdefault(run["label"], {"samples": []})
            sample = {"seconds": round(run["durationSeconds"], 1), "at": _now()}
            if run.get("timeoutSeconds") is not None:
                sample["timedOut"] = True
            entry["samples"] = [*entry.get("samples", []), sample][-SAMPLES_KEPT:]
            entry["limitSeconds"] = run["limitSeconds"]
        try:
            _write_json(path, {"schemaVersion": 1, "units": units})
        except (OSError, ValueError):
            pass
        return units
    finally:
        try:
            machine_lock.release(lock, token)
        except (OSError, ValueError):
            pass


def duration_warnings(history: dict[str, dict], limits: dict[str, float], fraction: float = WARNING_FRACTION) -> list[str]:
    """A warning for each unit of `limits` (label to timeout) whose latest or slowest recorded run exceeds `fraction` of it."""
    warnings = []
    for label, limit in limits.items():
        samples = [sample for sample in history.get(label, {}).get("samples", []) if isinstance(sample.get("seconds"), (int, float))]
        if not samples or limit <= 0:
            continue
        latest, slowest = samples[-1]["seconds"], max(sample["seconds"] for sample in samples)
        if slowest <= fraction * limit:
            continue
        which = f"took {latest:g} s" if latest == slowest else f"took up to {slowest:g} s in its last {len(samples)} runs"
        module = label.endswith(".py")
        advice = (
            "split it by test class into new modules and list the slow ones in SLOW_TEST_MODULES"
            if module
            else "split its slowest module by test class"
        )
        warnings.append(f"{label} {which}, {round(100 * slowest / limit)}% of its {limit:g} s timeout; {advice} before it times out")
    return warnings
