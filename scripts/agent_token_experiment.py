#!/usr/bin/env python3
"""Prepare and analyze imported token experiments offline; never execute a model.

Protocol 1 supports OpenAI Responses and Claude Messages usage counters.
Only final per-call counters belong in a ledger, including failed calls and
children. Raw answers, cumulative session snapshots and billing rates do not.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.dont_write_bytecode = True

PROTOCOL = 1
ARMS = ("baseline", "candidate")
CRITERIA = ("correctness", "evidence", "preservedBehavior")


class ExperimentError(ValueError):
    """Invalid or incompatible offline evidence."""


def digest(value: object) -> str:
    """Hash canonical JSON without timestamps or raw-response serialization."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def object_fields(value: object, allowed: set[str], required: set[str]) -> dict:
    """Reject unknown fields without echoing their potentially private contents."""
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - allowed:
        raise ExperimentError("Invalid object fields")
    return value


def identifier(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,159}", value):
        raise ExperimentError("Invalid identifier")
    return value


def fingerprint(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ExperimentError("Expected a lowercase SHA256 fingerprint")
    return value


def count(value: object, *, positive: bool = False) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < int(positive):
        raise ExperimentError("Expected a nonnegative integer count, or a positive budget/repetition")
    return value


def amount(value: object) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ExperimentError("Invalid nonnegative decimal amount")
    try:
        result = Decimal(str(value))
    except InvalidOperation as error:
        raise ExperimentError("Invalid nonnegative decimal amount") from error
    if not result.is_finite() or result < 0:
        raise ExperimentError("Invalid nonnegative decimal amount")
    return result


def complete_sum(values: list) -> object:
    return None if any(value is None for value in values) else sum(values)


def prepare(spec: dict) -> dict:
    """Freeze a matched matrix and controls; even a funded draft grants no execution."""
    fields = {"campaign", "provider", "model", "sourceSha256", "cases", "repetitions", "variants", "budget"}
    object_fields(spec, fields, fields)
    identifier(spec["campaign"])
    identifier(spec["model"])
    if spec["provider"] not in ("openai", "claude"):
        raise ExperimentError("Unsupported provider")
    fingerprint(spec["sourceSha256"])
    cases = spec["cases"]
    if not isinstance(cases, list) or not cases or len(set(map(identifier, cases))) != len(cases):
        raise ExperimentError("Expected unique case identifiers")
    repetitions = count(spec["repetitions"], positive=True)
    if repetitions is None:
        raise ExperimentError("Repetitions are required")
    variants = object_fields(spec["variants"], set(ARMS), set(ARMS))
    for variant in variants.values():
        object_fields(variant, {"contextSha256", "boundary"}, {"contextSha256", "boundary"})
        fingerprint(variant["contextSha256"])
        if variant["boundary"] not in ("fresh", "continued", "compacted"):
            raise ExperimentError("Unsupported task boundary")
    budget = object_fields(spec["budget"], {"tokens", "cost"}, {"tokens"})
    count(budget["tokens"], positive=True)
    if budget.get("cost") is not None:
        cost = object_fields(budget["cost"], {"currency", "amount"}, {"currency", "amount"})
        identifier(cost["currency"])
        if amount(cost["amount"]) is None or amount(cost["amount"]) == 0:
            raise ExperimentError("Cost budget must be positive")
    cells = []
    for case in cases:
        for repetition in range(1, repetitions + 1):
            for arm in ARMS:
                cell = {"case": case, "repetition": repetition, "arm": arm}
                cells.append({"id": digest(cell), **cell})
    manifest = {
        "schemaVersion": PROTOCOL,
        "toolSha256": hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "spec": json.loads(json.dumps(spec)),
        "cells": cells,
        "executionSupported": False,
    }
    return {**manifest, "manifestSha256": digest(manifest)}


def normalize_usage(provider: str, usage: dict) -> dict:
    """Count logical IO once; absent counters remain unknown, including zero-looking gaps."""
    if not isinstance(usage, dict):
        raise ExperimentError("Usage must be an object")
    for field in ("input_tokens", "output_tokens", "total_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        count(usage.get(field))
    output = usage.get("output_tokens")
    reasoning = None
    lifetime = {}
    if provider == "openai":
        reads = object_fields(usage.get("input_tokens_details", {}),
                              {"cached_tokens", "cache_write_tokens"}, set())
        writes = reads.get("cache_write_tokens")
        reads = reads.get("cached_tokens")
        output_details = object_fields(usage.get("output_tokens_details", {}), {"reasoning_tokens"}, set())
        reasoning = count(output_details.get("reasoning_tokens"))
        logical_input = usage.get("input_tokens")
        known_cache = sum(value for value in (count(reads), count(writes)) if value is not None)
        if logical_input is not None and known_cache > logical_input:
            raise ExperimentError("Cache subcounts exceed inclusive input")
    elif provider == "claude":
        reads, writes = usage.get("cache_read_input_tokens"), usage.get("cache_creation_input_tokens")
        logical_input = complete_sum([usage.get("input_tokens"), reads, writes])
        details = object_fields(usage.get("cache_creation", {}),
                                {"ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"}, set())
        lifetime = {key: count(value) for key, value in details.items()}
        known = sum(value for value in lifetime.values() if value is not None)
        if writes is not None and (known > writes or (len(lifetime) == 2 and None not in lifetime.values() and known != writes)):
            raise ExperimentError("Cache lifetime details conflict with write total")
    else:
        raise ExperimentError("Unsupported provider")
    if output is not None and reasoning is not None and reasoning > output:
        raise ExperimentError("Reasoning subcount exceeds output")
    total = complete_sum([logical_input, output])
    if usage.get("total_tokens") is not None and total is not None and total != usage["total_tokens"]:
        raise ExperimentError("Reported total conflicts with logical IO")
    return {"inputTokens": logical_input, "outputTokens": output, "totalTokens": total,
            "cacheReadTokens": reads, "cacheWriteTokens": writes, "reasoningTokens": reasoning,
            "cacheWriteByLifetime": lifetime}


def validate_evidence(manifest: dict, ledger: dict) -> tuple[dict, dict]:
    """Bind every final call and ordered attempt to this exact tool and campaign."""
    if not isinstance(manifest, dict) or "spec" not in manifest or digest(manifest) != digest(prepare(manifest["spec"])):
        raise ExperimentError("Manifest or tool has drifted; prepare a new campaign")
    object_fields(ledger, {"schemaVersion", "manifestSha256", "attempts"}, {"schemaVersion", "manifestSha256", "attempts"})
    if type(ledger["schemaVersion"]) is not int or ledger["schemaVersion"] != PROTOCOL or ledger["manifestSha256"] != manifest["manifestSha256"]:
        raise ExperimentError("Ledger protocol or manifest mismatch")
    if not isinstance(ledger["attempts"], list):
        raise ExperimentError("Attempts must be a list")
    cells = {cell["id"]: cell for cell in manifest["cells"]}
    grouped = {key: [] for key in cells}
    attempt_ids, call_ids = set(), set()
    spec = manifest["spec"]
    for attempt in ledger["attempts"]:
        fields = {"id", "cellId", "ordinal", "status", "provider", "model", "sourceSha256", "contextSha256", "boundary", "calls"}
        object_fields(attempt, fields, fields)
        attempt_id = identifier(attempt["id"])
        if attempt_id in attempt_ids or attempt["cellId"] not in cells:
            raise ExperimentError("Duplicate attempt or unknown cell")
        attempt_ids.add(attempt_id)
        cell = cells[attempt["cellId"]]
        variant = spec["variants"][cell["arm"]]
        if any(attempt[key] != spec[key] for key in ("provider", "model", "sourceSha256")) or any(attempt[key] != variant[key] for key in variant):
            raise ExperimentError("Attempt controls differ from prepared cell")
        if count(attempt["ordinal"], positive=True) is None or attempt["status"] not in ("complete", "failed", "interrupted") or not isinstance(attempt["calls"], list):
            raise ExperimentError("Invalid attempt order, status or calls")
        for call in attempt["calls"]:
            object_fields(call, {"id", "role", "usage", "seconds", "cost"}, {"id", "role", "usage"})
            call_id = identifier(call["id"])
            if call_id in call_ids or call["role"] not in ("parent", "child"):
                raise ExperimentError("Duplicate call or unsupported role; import final counters once")
            call_ids.add(call_id)
            normalize_usage(spec["provider"], call["usage"])
            amount(call.get("seconds"))
            if call.get("cost") is not None:
                cost = object_fields(call["cost"], {"amount", "currency", "basis"}, {"amount", "currency", "basis"})
                identifier(cost["currency"])
                if amount(cost["amount"]) is None or cost["basis"] not in ("reported", "estimate"):
                    raise ExperimentError("Invalid cost or basis")
        grouped[cell["id"]].append(attempt)
    for attempts in grouped.values():
        attempts.sort(key=lambda attempt: attempt["ordinal"])
        if [attempt["ordinal"] for attempt in attempts] != list(range(1, len(attempts) + 1)):
            raise ExperimentError("Ambiguous or incomplete retry order")
    return cells, grouped


def samples(manifest: dict, ledger: dict, grouped: dict) -> list[dict]:
    ledger_hash = digest(ledger)
    result = []
    for cell in manifest["cells"]:
        attempts = grouped[cell["id"]]
        if attempts and attempts[-1]["status"] == "complete":
            result.append({"id": digest([manifest["manifestSha256"], ledger_hash, attempts[-1]["id"]]),
                           "case": cell["case"], "repetition": cell["repetition"], "criteria": list(CRITERIA)})
    return sorted(result, key=lambda sample: sample["id"])


def blind(manifest: dict, ledger: dict) -> dict:
    """Emit metadata only; anonymized answers and independent grading are external work."""
    _, grouped = validate_evidence(manifest, ledger)
    return {"schemaVersion": PROTOCOL, "manifestSha256": manifest["manifestSha256"],
            "ledgerSha256": digest(ledger), "samples": samples(manifest, ledger, grouped)}


def quality_status(manifest: dict, ledger: dict, grouped: dict, grades: dict | None) -> str:
    if grades is None:
        return "missing"
    fields = {"schemaVersion", "manifestSha256", "ledgerSha256", "reviewer", "independent", "blind", "samples"}
    object_fields(grades, fields, fields)
    if type(grades["schemaVersion"]) is not int or grades["schemaVersion"] != PROTOCOL or grades["manifestSha256"] != manifest["manifestSha256"] or grades["ledgerSha256"] != digest(ledger):
        raise ExperimentError("Stale grading receipt")
    identifier(grades["reviewer"])
    if type(grades["independent"]) is not bool or type(grades["blind"]) is not bool or not isinstance(grades["samples"], list):
        raise ExperimentError("Invalid grading declaration")
    expected = {sample["id"] for sample in samples(manifest, ledger, grouped)}
    seen = set()
    passed = True
    for sample in grades["samples"]:
        object_fields(sample, {"id", *CRITERIA}, {"id", *CRITERIA})
        if sample["id"] not in expected or sample["id"] in seen:
            raise ExperimentError("Unknown or duplicate grading sample")
        seen.add(sample["id"])
        for criterion in CRITERIA:
            if type(sample[criterion]) is not bool:
                raise ExperimentError("Quality criteria must be boolean")
            passed = passed and sample[criterion]
    if not grades["independent"] or not grades["blind"]:
        return "not-independent-blind"
    if seen != expected or len(seen) != len(manifest["cells"]):
        return "incomplete"
    return "declared-pass" if passed else "failed"


def summarize_attempts(attempts: list, provider: str) -> dict:
    normalized = [normalize_usage(provider, call["usage"]) for attempt in attempts for call in attempt["calls"]]
    no_calls = any(not attempt["calls"] for attempt in attempts)
    totals = {}
    for key in ("inputTokens", "outputTokens", "totalTokens", "cacheReadTokens", "cacheWriteTokens", "reasoningTokens"):
        values = [usage[key] for usage in normalized]
        totals[key] = {"knownSubtotal": sum(value for value in values if value is not None),
                       "total": None if no_calls or not attempts else complete_sum(values)}
    costs = {}
    calls = [call for attempt in attempts for call in attempt["calls"]]
    for call in calls:
        if call.get("cost") is not None:
            cost = call["cost"]
            key = cost["currency"] + ":" + cost["basis"]
            costs[key] = costs.get(key, Decimal(0)) + amount(cost["amount"])
    seconds = complete_sum([amount(call.get("seconds")) for call in calls])
    return {"attemptCount": len(attempts), "callCount": len(calls), "tokens": totals,
            "costSubtotals": {key: str(value) for key, value in sorted(costs.items())},
            "costComplete": bool(calls) and not no_calls and all(call.get("cost") is not None for call in calls),
            "sumCallSeconds": str(seconds) if seconds is not None and calls and not no_calls else None}


def compare(manifest: dict, ledger: dict, grades: dict | None = None) -> dict:
    """Report all imported attempts; publish a saving only after every declared gate holds."""
    cells, grouped = validate_evidence(manifest, ledger)
    complete = all(attempts and attempts[-1]["status"] == "complete" and attempts[-1]["calls"] for attempts in grouped.values())
    arms = {arm: summarize_attempts([attempt for key, attempts in grouped.items() if cells[key]["arm"] == arm for attempt in attempts], manifest["spec"]["provider"]) for arm in ARMS}
    all_summary = summarize_attempts(ledger["attempts"], manifest["spec"]["provider"])
    all_tokens = all_summary["tokens"]["totalTokens"]["total"] if complete else None
    budget = manifest["spec"]["budget"]
    budget_status = "unset" if budget["tokens"] is None else "unknown" if all_tokens is None else "within" if all_tokens <= budget["tokens"] else "exceeded"
    if budget.get("cost") is not None and budget_status == "within":
        key = budget["cost"]["currency"] + ":reported"
        costs = all_summary["costSubtotals"]
        if not all_summary["costComplete"] or set(costs) != {key}:
            budget_status = "unknown-cost"
        elif Decimal(costs[key]) > amount(budget["cost"]["amount"]):
            budget_status = "exceeded"
    quality = quality_status(manifest, ledger, grouped, grades)
    eligible = bool(complete and all_tokens is not None and budget_status == "within" and quality == "declared-pass")
    baseline = arms["baseline"]["tokens"]["totalTokens"]["total"]
    candidate = arms["candidate"]["tokens"]["totalTokens"]["total"]
    saving = round(100 * (baseline - candidate) / baseline, 6) if eligible and baseline else None
    return {"schemaVersion": PROTOCOL, "manifestSha256": manifest["manifestSha256"], "ledgerSha256": digest(ledger),
            "matchedComplete": bool(complete), "budgetStatus": budget_status, "qualityStatus": quality,
            "comparisonEligible": eligible, "tokenSavingPercent": saving, "arms": arms, "allAttempts": all_summary,
            "limitations": ["Imported declarations are not proof of truthful logs or reviewer independence.",
                            "Call duration sums are not task wall latency; costs are not invoices or subscription capacity.",
                            "Missing cells or calls leave total experiment consumption unknown."]}


def unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ExperimentError("Duplicate JSON key")
        result[key] = value
    return result


def read_json(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
    except (OSError, ValueError, RecursionError) as error:
        raise ExperimentError("Cannot read valid experiment JSON") from error


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    for operation in ("prepare", "blind", "compare"):
        command = commands.add_parser(operation)
        if operation == "prepare":
            command.add_argument("--spec", required=True)
        else:
            command.add_argument("--manifest", required=True)
            command.add_argument("--attempts", required=True)
        if operation == "compare":
            command.add_argument("--grades")
        command.add_argument("--output", help="Create a new private JSON file; never overwrite")
    args = parser.parse_args(argv)
    try:
        if args.operation == "prepare":
            result = prepare(read_json(args.spec))
        else:
            manifest, ledger = read_json(args.manifest), read_json(args.attempts)
            result = blind(manifest, ledger) if args.operation == "blind" else compare(manifest, ledger, read_json(args.grades) if args.grades else None)
        text = json.dumps(result, indent=2, allow_nan=False) + "\n"
        if args.output:
            with Path(args.output).open("x", encoding="utf-8", newline="\n") as target:
                target.write(text)
        else:
            sys.stdout.write(text)
        return 0
    except (ValueError, OSError, TypeError, KeyError, OverflowError, RecursionError) as error:
        print(str(error) if isinstance(error, ExperimentError) else "Invalid experiment evidence or unavailable output", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
