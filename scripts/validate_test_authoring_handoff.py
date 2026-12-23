#!/usr/bin/env python3
"""Validate a specialty case contract and a writer's case-to-test accounting.

The fingerprint binds the writer to the exact planner specification. Accounting
checks cannot establish assertion semantics or test execution; the independent
implementation tester retains that responsibility.

Usage: python scripts/validate_test_authoring_handoff.py contract.json [--result result.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from script_helpers import has_text as _text


LAYERS = {"unit", "integration", "e2e"}
MODES = {"implementation", "repair", "review", "change-scoped"}
STATUSES = {"implemented", "repaired", "unchanged", "reviewed", "blocked"}
CASE_TEXT = ("id", "evidence", "scenario", "input", "expectedResult", "assertionTarget", "testTarget", "command")
CASE_LISTS = ("preconditions", "testData", "mockBoundaries", "prerequisites", "cleanup")


def fingerprint(contract: dict) -> str:
    """Hash the complete case specification independently of JSON formatting."""
    canonical = json.dumps(contract, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(_text(item) for item in value)


def contract_errors(contract: object) -> list[str]:
    """Reject incomplete case contracts and contradictory readiness claims."""
    if not isinstance(contract, dict):
        return ["contract must be an object"]
    errors = []
    if contract.get("schemaVersion") != 1:
        errors.append("schemaVersion must be 1")
    if not isinstance(contract.get("layer"), str) or contract["layer"] not in LAYERS:
        errors.append("layer must be unit, integration or e2e")
    if not isinstance(contract.get("mode"), str) or contract["mode"] not in MODES:
        errors.append("mode is unknown")
    if not isinstance(contract.get("status"), str) or contract["status"] not in {"ready", "partial", "blocked"}:
        errors.append("status must be ready, partial or blocked")
    source = contract.get("source")
    if not isinstance(source, dict) or any(not _text(source.get(key)) for key in ("repository", "ref", "head", "scope")):
        errors.append("source needs repository, ref, head and scope")
    elif not re.fullmatch(r"[0-9a-fA-F]{40}", source["head"]):
        errors.append("source.head must be a full commit SHA")
    blockers = contract.get("blockers")
    if not _strings(blockers):
        errors.append("blockers must be a list of explanations")
    elif contract.get("status") == "ready" and blockers:
        errors.append("a ready contract cannot have unresolved blockers")
    amendment = contract.get("amendment")
    if amendment is not None and (
        not isinstance(amendment, dict)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", str(amendment.get("supersedes", "")))
        or not _text(amendment.get("reason"))
        or not _text(amendment.get("evidence"))
    ):
        errors.append("amendment needs supersedes fingerprint, reason and evidence")
    cases = contract.get("cases")
    if not isinstance(cases, list) or not cases:
        return errors + ["cases must be a non-empty list"]
    seen = set()
    for index, case in enumerate(cases):
        label = f"cases[{index}]"
        if not isinstance(case, dict):
            errors.append(f"{label} must be an object")
            continue
        for key in CASE_TEXT:
            if not _text(case.get(key)):
                errors.append(f"{label}.{key} must be non-empty")
        for key in CASE_LISTS:
            if not _strings(case.get(key)):
                errors.append(f"{label}.{key} must be a list of strings")
        if not isinstance(case.get("required"), bool):
            errors.append(f"{label}.required must be boolean")
        case_id = case.get("id")
        if _text(case_id):
            if case_id in seen:
                errors.append(f"duplicate case ID: {case_id}")
            seen.add(case_id)
        variants = case.get("variants", [])
        if not isinstance(variants, list):
            errors.append(f"{label}.variants must be a list")
            continue
        variant_ids = set()
        for variant in variants:
            if not isinstance(variant, dict) or any(not _text(variant.get(key)) for key in ("id", "input", "expectedResult")):
                errors.append(f"{label} variant needs id, input and expectedResult")
            elif variant["id"] in variant_ids:
                errors.append(f"{label} duplicate variant ID: {variant['id']}")
            else:
                variant_ids.add(variant["id"])
    return errors


def result_errors(contract: dict, result: object) -> list[str]:
    """Require every original case and variant without accepting a changed oracle."""
    errors = contract_errors(contract)
    if errors:
        return errors
    if not isinstance(result, dict):
        return ["result must be an object"]
    if result.get("schemaVersion") != 1:
        errors.append("result schemaVersion must be 1")
    if result.get("contractSha256") != fingerprint(contract):
        errors.append("result does not reference the exact consumed contract")
    if not isinstance(result.get("validation"), list):
        errors.append("validation must be a list of observed commands/results")
    if not _strings(result.get("blockers")):
        errors.append("result blockers must be a list of explanations")
    cases = result.get("cases")
    if not isinstance(cases, list):
        return errors + ["result cases must be a list"]
    expected = {case["id"]: case for case in contract["cases"]}
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or not _text(case.get("id")):
            errors.append("result case must have an ID")
            continue
        case_id = case["id"]
        if case_id in seen:
            errors.append(f"duplicate result case ID: {case_id}")
        seen.add(case_id)
        if case_id not in expected:
            errors.append(f"unexpected result case ID: {case_id}")
            continue
        for key in ("required", "input", "preconditions", "expectedResult", "assertionTarget"):
            if key in case and case[key] != expected[case_id][key]:
                errors.append(f"{case_id}: result overrides the contracted {key}")
        if not isinstance(case.get("status"), str) or case["status"] not in STATUSES:
            errors.append(f"{case_id}: unknown result status")
        if contract["status"] != "ready" and case.get("status") in ("implemented", "repaired"):
            errors.append(f"{case_id}: a non-ready contract cannot authorize test implementation")
        if contract["mode"] == "review" and case.get("status") not in ("reviewed", "unchanged", "blocked"):
            errors.append(f"{case_id}: review mode cannot implement or repair tests")
        if not _text(case.get("evidence")):
            errors.append(f"{case_id}: evidence or blocker explanation is required")
        if case.get("status") == "blocked" and not result.get("blockers"):
            errors.append(f"{case_id}: a blocked case needs a blocker entry in result blockers")
        if case.get("status") == "unchanged" and not result.get("validation"):
            errors.append(f"{case_id}: an unchanged case needs validation evidence in result validation")
        if case.get("status") != "blocked" and not _text(case.get("testTarget")):
            errors.append(f"{case_id}: test file/selector is required")
        variants = case.get("variants", [])
        if not isinstance(variants, list):
            errors.append(f"{case_id}: result variants must be a list")
            continue
        variant_contracts = {variant["id"]: variant for variant in expected[case_id].get("variants", [])}
        expected_variants = set(variant_contracts)
        actual_variants = []
        for variant in variants:
            if not isinstance(variant, dict) or not _text(variant.get("id")):
                errors.append(f"{case_id}: result variant must have an ID")
                continue
            actual_variants.append(variant["id"])
            original = variant_contracts.get(variant["id"], {})
            for key in ("input", "expectedResult"):
                if key in variant and variant[key] != original.get(key):
                    errors.append(f"{case_id}/{variant['id']}: result overrides the contracted {key}")
            if (contract["mode"] == "review" or contract["status"] != "ready") and variant.get("status") in ("implemented", "repaired"):
                errors.append(f"{case_id}/{variant['id']}: contract does not authorize test mutation")
            if not isinstance(variant.get("status"), str) or variant["status"] not in STATUSES or not _text(variant.get("evidence")):
                errors.append(f"{case_id}/{variant['id']}: status and evidence are required")
        if len(actual_variants) != len(set(actual_variants)) or set(actual_variants) != expected_variants:
            errors.append(f"{case_id}: variants do not match the consumed contract")
    for case_id in sorted(set(expected) - seen):
        errors.append(f"missing result case ID: {case_id}")
    return errors


def main() -> int:
    """Return JSON diagnostics; distinguish invalid contracts from unreadable files."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("contract", type=Path)
    parser.add_argument("--result", type=Path)
    args = parser.parse_args()
    try:
        contract = json.loads(args.contract.read_text(encoding="utf-8-sig"))
        errors = contract_errors(contract)
        if args.result:
            result = json.loads(args.result.read_text(encoding="utf-8-sig"))
            errors = result_errors(contract, result) if not errors else errors
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        print(json.dumps({"valid": False, "errors": [str(error)]}))
        return 2
    report = {"valid": not errors, "errors": errors}
    if not errors:
        report["contractSha256"] = fingerprint(contract)
    print(json.dumps(report, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
