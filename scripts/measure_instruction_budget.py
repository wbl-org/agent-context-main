#!/usr/bin/env python3
"""Measure the instruction bundle of every resolution combination against the budget.

`.agents/instruction-budget.json` sets the ceiling (`maxBundleBytes`), the
token estimate (`bytesPerTokenEstimate`), the mode sets to measure, indicative
per-layer targets, and the `enforcement` level. A combination is one mode set,
one instruction-index project or none, one runtime profile or none, and one
repository: each repository scope, an unregistered repository that receives
only the generic scope, and, while a scope is the default, no source repository
(`-`), which receives that default scope. Each combination's bundle is rendered with
the resolver, exactly as `--bundle-dir` writes it, so its size is the bytes a
model reads.

The report gives the bundle size and estimated tokens per combination, the
bytes each layer contributes (a file counts in the first layer that resolves
it, as the resolver orders them), and, for information only, the bytes of the
on-demand references the combination lists but does not inline.

Usage:
  python scripts/measure_instruction_budget.py
  python scripts/measure_instruction_budget.py --format text
  python scripts/measure_instruction_budget.py --all --output report.json
  python scripts/measure_instruction_budget.py --require-fit

Exit status: 0 when every combination fits or non-strict `enforcement` is `warn`,
1 when `--require-fit` or `enforcement` is `enforce` and a combination exceeds the ceiling, 2 when the
budget, the index, or an instruction file cannot be read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
from pathlib import Path

sys.dont_write_bytecode = True

import resolve_instruction_scope as resolver

BUDGET_PATH = ".agents/instruction-budget.json"
GENERIC_REPOSITORY = "generic/unregistered"
ENFORCEMENTS = ("warn", "enforce")
LAYER_KINDS = ("always", "modes", "projects", "runtimeProfiles", "repository")
TOP_FILES = 20


class BudgetError(RuntimeError):
    """A budget, index, or instruction file that cannot be read or is invalid."""


def _positive(value: object, integer: bool) -> bool:
    if isinstance(value, bool):
        return False
    return (isinstance(value, int) or (not integer and isinstance(value, float))) and value > 0


def load_budget(root: Path) -> dict:
    """Read and validate the budget file."""
    path = root / BUDGET_PATH
    try:
        budget = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise BudgetError(f"{BUDGET_PATH} is missing") from error
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise BudgetError(f"cannot read {BUDGET_PATH}: {error}") from error
    return parse_budget(budget)


def parse_budget(budget: object) -> dict:
    """Validate a parsed budget file."""
    if not isinstance(budget, dict) or budget.get("schemaVersion") != 1:
        raise BudgetError(f"{BUDGET_PATH} must be an object with schemaVersion 1")
    if budget.get("enforcement") not in ENFORCEMENTS:
        raise BudgetError(f"{BUDGET_PATH} enforcement must be one of {', '.join(ENFORCEMENTS)}")
    if not _positive(budget.get("maxBundleBytes"), integer=True):
        raise BudgetError(f"{BUDGET_PATH} maxBundleBytes must be a positive integer")
    if not _positive(budget.get("bytesPerTokenEstimate"), integer=False):
        raise BudgetError(f"{BUDGET_PATH} bytesPerTokenEstimate must be a positive number")
    mode_sets = budget.get("modeSets")
    if not isinstance(mode_sets, list) or not mode_sets:
        raise BudgetError(f"{BUDGET_PATH} modeSets must be a non-empty list")
    seen = set()
    for mode_set in mode_sets:
        if not isinstance(mode_set, list) or not mode_set or any(mode not in resolver.VALID_MODES for mode in mode_set):
            raise BudgetError(f"{BUDGET_PATH} modeSets entry {mode_set!r} must list known modes")
        if tuple(mode_set) in seen or len(set(mode_set)) != len(mode_set):
            raise BudgetError(f"{BUDGET_PATH} modeSets entry {mode_set!r} is repeated")
        seen.add(tuple(mode_set))
    targets = budget.get("layerTargets", {})
    if not isinstance(targets, dict) or any(
        kind not in LAYER_KINDS or not _positive(value, integer=True) for kind, value in targets.items()
    ):
        raise BudgetError(f"{BUDGET_PATH} layerTargets must map layer kinds ({', '.join(LAYER_KINDS)}) to positive integers")
    if not isinstance(budget.get("coverage", {}), dict):
        raise BudgetError(f"{BUDGET_PATH} coverage must be an object")
    return budget


def load_registry(root: Path) -> tuple[dict, list[dict]]:
    try:
        index = resolver.load_index(root / resolver.DEFAULT_INDEX)
        return index, resolver.load_repository_scopes(root, index)
    except resolver.ScopeError as error:
        raise BudgetError(str(error)) from error


def enumerate_combinations(index: dict, scopes: list[dict], budget: dict) -> list[dict]:
    """Every mode set x (project or none) x (runtime profile or none) x repository.

    The repository `None` stands for a resolution without a source repository;
    it exists only while a scope is the default.
    """
    repositories = [scope["repository"] for scope in scopes]
    if any(repository.casefold() == GENERIC_REPOSITORY for repository in repositories):
        raise BudgetError(f"a repository scope uses the reserved name {GENERIC_REPOSITORY}")
    repositories.append(GENERIC_REPOSITORY)
    if any(scope.get("default") is True for scope in scopes):
        repositories.append(None)
    return [
        {"modes": list(modes), "project": project, "runtimeProfile": profile, "repository": repository}
        for modes in budget["modeSets"]
        for project in [None, *index.get("projects", {})]
        for profile in [None, *index.get("runtimeProfiles", {})]
        for repository in repositories
    ]


def label(combination: dict) -> str:
    return " / ".join(
        [
            "+".join(combination["modes"]),
            combination["project"] or "-",
            combination["runtimeProfile"] or "-",
            combination["repository"] or "-",
        ]
    )


def layer_owners(index: dict, scope: dict | None, modes: list[str], project: str | None, profile: str | None) -> dict[str, str]:
    """Map each resolved path to the kind of the first layer that lists it, in resolver order."""
    layers = [("always", index.get("always", []))]
    layers += [("modes", index.get("modes", {}).get(mode, [])) for mode in modes]
    if project is not None:
        layers.append(("projects", index.get("projects", {}).get(project, [])))
    if profile is not None:
        layers.append(("runtimeProfiles", index.get("runtimeProfiles", {}).get(profile, [])))
    if scope is not None:
        layers.append(("repository", scope.get("always", [])))
        layers += [("repository", scope.get("modes", {}).get(mode, [])) for mode in modes]
        if project is not None:
            layers.append(("repository", scope.get("projects", {}).get(project, [])))
        if profile is not None:
            layers.append(("repository", scope.get("runtimeProfiles", {}).get(profile, [])))
    owners: dict[str, str] = {}
    for kind, paths in layers:
        for path in resolver.normalize_paths(list(paths)):
            owners.setdefault(path, kind)
    return owners


class Measurer:
    """Measure combinations, caching file bytes and rendered bundle sizes by file set."""

    def __init__(self, root: Path, index: dict, scopes: list[dict], budget: dict):
        self.root, self.index, self.scopes, self.budget = root, index, scopes, budget
        self.files: dict[str, bytes] = {}
        self.bundles: dict[tuple, int] = {}

    def read(self, paths: list[str]) -> list[tuple[str, bytes]]:
        missing = [path for path in paths if path not in self.files]
        if missing:
            try:
                self.files.update(resolver.read_scope_files(self.root, missing))
            except (resolver.ScopeError, OSError) as error:
                raise BudgetError(str(error)) from error
        return [(path, self.files[path]) for path in paths]

    def measure(self, combination: dict) -> dict:
        modes, project, profile = combination["modes"], combination["project"], combination["runtimeProfile"]
        repository = combination["repository"]
        try:
            paths = resolver.resolve(self.index, modes, project, profile, repository, self.scopes)
            entries = resolver.resolve_on_demand(self.index, modes, project, profile, repository, self.scopes, inline=paths)
        except resolver.ScopeError as error:
            raise BudgetError(f"{label(combination)}: {error}") from error
        _, scope, _ = resolver.select_repository_scope(self.scopes, repository)
        owners = layer_owners(self.index, scope, modes, project, profile)
        if list(owners) != paths:
            raise BudgetError(f"{label(combination)}: the layer attribution disagrees with the resolver order")
        contents = self.read(paths)
        pointers = [
            {
                "path": path,
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
                **{key: entry[key] for key in ("when", "skill", "stage") if key in entry},
            }
            for entry, (path, data) in zip(entries, self.read([entry["path"] for entry in entries]))
        ]
        key = (tuple(paths), tuple((p["path"], p["sha256"], resolver.pointer_owner(p), p["when"]) for p in pointers))
        if key not in self.bundles:
            fingerprint = "sha256:" + resolver.fingerprint_contents(contents, pointers)[0]
            self.bundles[key] = len(resolver.render_bundle(fingerprint, contents, len(contents), None, pointers))
        size = self.bundles[key]
        layers = dict.fromkeys(LAYER_KINDS, 0)
        for path, data in contents:
            layers[owners[path]] += len(data)
        on_demand = sum(pointer["bytes"] for pointer in pointers)
        return {
            **combination,
            "bundleBytes": size,
            "estimatedTokens": round(size / self.budget["bytesPerTokenEstimate"]),
            "fileCount": len(paths),
            "layers": layers,
            "onDemandBytes": on_demand,
            "withOnDemandBytes": size + on_demand,
            "overBudget": size > self.budget["maxBundleBytes"],
        }


def group_summary(measured: list[dict]) -> dict:
    sizes = [item["bundleBytes"] for item in measured]
    return {
        "combinations": len(measured),
        "overBudget": sum(item["overBudget"] for item in measured),
        "medianBytes": statistics.median_low(sizes),
        "maxBytes": max(sizes),
    }


def measure(root: Path) -> dict:
    """Measure every combination and return the full report, combinations included."""
    budget = load_budget(root)
    index, scopes = load_registry(root)
    measurer = Measurer(root, index, scopes, budget)
    measured = [measurer.measure(combination) for combination in enumerate_combinations(index, scopes, budget)]
    sizes = [item["bundleBytes"] for item in measured]
    largest = max(measured, key=lambda item: item["bundleBytes"])
    by_mode_set: dict[str, list[dict]] = {}
    by_profile: dict[str, list[dict]] = {}
    file_use: dict[str, int] = {}
    for item in measured:
        by_mode_set.setdefault("+".join(item["modes"]), []).append(item)
        by_profile.setdefault(item["runtimeProfile"] or "none", []).append(item)
    for key in measurer.bundles:
        for path in key[0]:
            file_use[path] = file_use.get(path, 0) + 1
    targets = budget.get("layerTargets", {})
    layers = {}
    for kind in LAYER_KINDS:
        largest_layer = max(item["layers"][kind] for item in measured)
        layers[kind] = {"maxBytes": largest_layer, "target": targets.get(kind)}
        if kind in targets:
            layers[kind]["overTarget"] = largest_layer > targets[kind]
    top_files = sorted(file_use, key=lambda path: (-len(measurer.files[path]), path))[:TOP_FILES]
    return {
        "schemaVersion": 1,
        "budget": {
            "enforcement": budget["enforcement"],
            "maxBundleBytes": budget["maxBundleBytes"],
            "bytesPerTokenEstimate": budget["bytesPerTokenEstimate"],
        },
        "combinationCount": len(measured),
        "distinctBundleCount": len(measurer.bundles),
        "overBudgetCount": sum(item["overBudget"] for item in measured),
        "fitsBudget": not any(item["overBudget"] for item in measured),
        "bundleBytes": {
            "min": min(sizes),
            "median": statistics.median_low(sizes),
            "max": max(sizes),
        },
        "largest": {"combination": label(largest), "bundleBytes": largest["bundleBytes"], "estimatedTokens": largest["estimatedTokens"]},
        "byModeSet": {name: group_summary(items) for name, items in by_mode_set.items()},
        "byRuntimeProfile": {name: group_summary(items) for name, items in by_profile.items()},
        "layers": layers,
        "onDemand": {
            "maxBytes": max(item["onDemandBytes"] for item in measured),
            "maxWithOnDemandBytes": max(item["withOnDemandBytes"] for item in measured),
        },
        "topFiles": [{"path": path, "bytes": len(measurer.files[path]), "bundles": file_use[path]} for path in top_files],
        "combinations": measured,
    }


def budget_findings(report: dict) -> list[str]:
    """One line per mode set with a combination above the ceiling."""
    ceiling = report["budget"]["maxBundleBytes"]
    findings = []
    for name, group in report["byModeSet"].items():
        if not group["overBudget"]:
            continue
        largest = max(
            (item for item in report["combinations"] if "+".join(item["modes"]) == name),
            key=lambda item: item["bundleBytes"],
        )
        findings.append(
            f"{name}: {group['overBudget']} of {group['combinations']} combinations exceed {ceiling} bytes; "
            f"largest {largest['bundleBytes']} bytes ({label(largest)})"
        )
    return findings


def render_text(report: dict) -> str:
    budget = report["budget"]
    lines = [
        f"Instruction budget: {budget['maxBundleBytes']} bytes per bundle, {budget['enforcement']}",
        f"Combinations: {report['combinationCount']} ({report['distinctBundleCount']} distinct bundles), "
        f"{report['overBudgetCount']} over budget",
        f"Fits byte ceiling: {str(report['fitsBudget']).lower()} (size only)",
        f"Bundle bytes: min {report['bundleBytes']['min']}, median {report['bundleBytes']['median']}, "
        f"max {report['bundleBytes']['max']} ({report['largest']['combination']}, ~{report['largest']['estimatedTokens']} tokens)",
        "",
        "Mode set / runtime profile: combinations, over budget, median bytes, max bytes",
    ]
    for title, groups in (("mode set", report["byModeSet"]), ("runtime profile", report["byRuntimeProfile"])):
        for name, group in groups.items():
            lines.append(f"  {title} {name}: {group['combinations']}, {group['overBudget']}, {group['medianBytes']}, {group['maxBytes']}")
    lines += ["", "Layer: largest contribution (indicative target)"]
    for kind, layer in report["layers"].items():
        target = f" (target {layer['target']})" if layer["target"] is not None else ""
        lines.append(f"  {kind}: {layer['maxBytes']}{target}")
    lines += [
        "",
        f"On-demand references: up to {report['onDemand']['maxBytes']} bytes, "
        f"up to {report['onDemand']['maxWithOnDemandBytes']} bytes with the bundle",
        "",
        "Largest files: bytes, bundles that inline them",
    ]
    lines += [f"  {item['path']}: {item['bytes']}, {item['bundles']}" for item in report["topFiles"]]
    if "combinations" in report:
        lines += ["", "Combinations: bytes, estimated tokens"]
        lines += [f"  {label(item)}: {item['bundleBytes']}, {item['estimatedTokens']}" for item in report["combinations"]]
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", default=".", help="Agent Context checkout")
    parser.add_argument("--format", choices=("json", "text"), default="json")
    parser.add_argument("--all", action="store_true", help="List every combination, not only the summary")
    parser.add_argument("--require-fit", action="store_true", help="Fail on any oversized bundle, including in warn mode; does not change configuration")
    parser.add_argument("--output", help="Write the report to this file instead of standard output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = measure(Path(args.repository_root))
    except BudgetError as error:
        print(str(error), file=sys.stderr)
        return 2
    findings = budget_findings(report)
    if not args.all:
        del report["combinations"]
    text = render_text(report) if args.format == "text" else json.dumps(report, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)
    for finding in findings:
        print(finding, file=sys.stderr)
    return 1 if findings and (args.require_fit or report["budget"]["enforcement"] == "enforce") else 0


if __name__ == "__main__":
    raise SystemExit(main())
