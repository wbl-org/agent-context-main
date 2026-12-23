#!/usr/bin/env python3
"""Check a skill's behavioral eval set, prepare a blind trigger evaluation, and score its answers.

Applies `.agents/skills/skill-builder/references/evaluation.md` to the sets in `.agents/skill-evals/`:

- `check <evals.json> [--new-skill]` checks the set: the skill is a manifest skill named like the set's
  directory, 8-10 `should_trigger` and 8-10 `should_not_trigger` queries (more than 10 is a warning),
  unique IDs, an `expected_owner` that is another manifest skill or `none`, and complete tasks, at least
  three with `--new-skill`.
- `prepare-trigger <evals.json> --skill-md <SKILL.md> --output-dir <dir>` builds the catalog from the
  name and description in `--skill-md` (the candidate, or the previous version for a baseline), every
  `expected_owner` and each
  `--include`. It writes `trigger-prompt.md`, the shuffled catalog and unlabeled queries for a fresh
  context, and `answer-key.json`, which that context must not see. `--seed` fixes the order.
- `score --answer-key <key> --answers <answers.json>` scores the fresh context's JSON answers: a
  `should_trigger` query passes when the skill is picked, a `should_not_trigger` query when another
  catalog skill or `none` is. An answer outside the catalog fails its query and is listed as invalid, and
  an answer to a request the key does not hold fails the score.
  `--baseline-key` and `--baseline-answers` score the baseline and list regressions by query ID.
  `--output` writes the record for the run's validation evidence, with `--evaluator` naming the
  runtime and model and `--self-assessed` stating that no independent context ran the queries.

`scripts/skill_eval_bench.py` runs the fresh context with the Claude Code CLI, scores every set, and
replays the behavioral tasks that have a fixture; choosing overlapping owners beyond `--include`
and grading the other tasks stay manual.

Exit codes: 0 when the set is valid, the prompt is prepared, or every query passes; 1 with findings or a
failing query; 2 when an input cannot be read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from pathlib import Path

import yaml

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from verify_skill_sync import VerificationError, parse_manifest

MANIFEST = Path(".agents/manifest.yaml")
ROUTING = Path(".agents/routing.json")
FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)
KINDS = ("should_trigger", "should_not_trigger")
MIN_QUERIES, MAX_QUERIES, MIN_NEW_TASKS = 8, 10, 3
PROMPT = "trigger-prompt.md"
KEY = "answer-key.json"


class CannotRun(Exception):
    pass


def load_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CannotRun(f"cannot read {path}: {exc}") from exc


def manifest_skills(root: Path) -> dict[str, Path]:
    try:
        _, entries = parse_manifest(root / MANIFEST)
    except VerificationError as exc:
        raise CannotRun(str(exc)) from exc
    return {entry.name: root / entry.path for entry in entries}


def text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def check(path: Path, data: object, names: set[str], new_skill: bool = False) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(data, dict):
        return ["the eval set is not a JSON object"], warnings
    skill = data.get("skill")
    # A bare relative path such as `evals.json` has an empty parent name until it is resolved.
    directory = path.resolve().parent.name
    if skill != directory:
        errors.append(f"skill {skill!r} must name the set's directory {directory!r}")
    if skill not in names:
        errors.append(f"skill {skill!r} is not a manifest skill")
    if not isinstance(data.get("version"), int) or data["version"] < 1:
        errors.append("version must be a positive integer")

    ids: list[str] = []
    queries: list[str] = []
    trigger = data.get("trigger")
    if not isinstance(trigger, dict):
        errors.append("trigger must hold should_trigger and should_not_trigger lists")
        trigger = {}
    for kind in KINDS:
        cases = trigger.get(kind)
        if not isinstance(cases, list):
            errors.append(f"trigger.{kind} must be a list")
            continue
        if len(cases) < MIN_QUERIES:
            errors.append(f"trigger.{kind} has {len(cases)} queries; write {MIN_QUERIES}-{MAX_QUERIES}")
        elif len(cases) > MAX_QUERIES:
            warnings.append(f"trigger.{kind} has {len(cases)} queries; the guide asks for {MIN_QUERIES}-{MAX_QUERIES}")
        for index, case in enumerate(cases):
            label = f"trigger.{kind}[{index}]"
            if not isinstance(case, dict):
                errors.append(f"{label} must be an object")
                continue
            if not text(case.get("id")):
                errors.append(f"{label} needs an id")
            else:
                ids.append(case["id"])
            if not text(case.get("query")):
                errors.append(f"{label} needs a query")
            else:
                queries.append(" ".join(case["query"].casefold().split()))
            if kind == "should_not_trigger":
                owner = case.get("expected_owner")
                if owner == skill or (owner != "none" and owner not in names):
                    errors.append(f"{label} expected_owner {owner!r} must be another manifest skill or 'none'")

    tasks = data.get("tasks", [])
    if not isinstance(tasks, list):
        errors.append("tasks must be a list")
        tasks = []
    if new_skill and len(tasks) < MIN_NEW_TASKS:
        errors.append(f"a new skill needs at least {MIN_NEW_TASKS} tasks; the set has {len(tasks)}")
    for index, task in enumerate(tasks):
        label = f"tasks[{index}]"
        if not isinstance(task, dict):
            errors.append(f"{label} must be an object")
            continue
        if not text(task.get("id")):
            errors.append(f"{label} needs an id")
        else:
            ids.append(task["id"])
        for key in ("setup", "expected"):
            if not isinstance(task.get(key), str):
                errors.append(f"{label}.{key} must be a string")
        if not text(task.get("prompt")):
            errors.append(f"{label} needs a prompt")
        checks = task.get("checks")
        if not isinstance(checks, list) or not checks or not all(text(item) for item in checks):
            errors.append(f"{label}.checks must be a non-empty list of statements")

    duplicates = sorted({identifier for identifier in ids if ids.count(identifier) > 1})
    if duplicates:
        errors.append("duplicate IDs: " + ", ".join(duplicates))
    repeated = len(queries) - len(set(queries))
    if repeated:
        warnings.append(f"{repeated} queries repeat another query")
    return errors, warnings


def frontmatter(skill_md: Path) -> tuple[str, str]:
    try:
        match = FRONTMATTER.match(skill_md.read_text(encoding="utf-8").lstrip("﻿"))
        data = yaml.safe_load(match.group(1)) if match else None
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise CannotRun(f"cannot read the frontmatter of {skill_md}: {exc}") from exc
    if not isinstance(data, dict) or not text(data.get("name")) or not text(data.get("description")):
        raise CannotRun(f"{skill_md} has no name and description frontmatter")
    return data["name"].strip(), " ".join(data["description"].split())


def catalog_owners(skill: str, data: dict, routing: dict, include: list[str]) -> list[str]:
    owners = {case.get("expected_owner") for case in data["trigger"]["should_not_trigger"]}
    owners |= set(include)
    return sorted(owner for owner in owners if owner and owner not in {skill, "none"})


def display_path(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def sha256(value: str | bytes) -> str:
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def prepare_trigger(eval_path: Path, root: Path, skill_md: Path, output_dir: Path, seed: int | None, include: list[str]) -> dict:
    skills = manifest_skills(root)
    data = load_json(eval_path)
    errors, _ = check(eval_path, data, set(skills))
    if errors:
        return {"status": "invalid", "errors": errors}
    name, description = frontmatter(skill_md)
    if name != data["skill"]:
        raise CannotRun(f"{skill_md} names {name!r}, not the eval set's skill {data['skill']!r}")
    unknown = sorted(owner for owner in include if owner not in skills)
    if unknown:
        raise CannotRun("--include names skills that are not in the manifest: " + ", ".join(unknown))
    owners = catalog_owners(name, data, load_json(root / ROUTING), include)
    catalog = [{"name": name, "description": description}]
    for owner in owners:
        if owner not in skills:
            raise CannotRun(f"the routing owner {owner!r} is not a manifest skill")
        catalog.append(dict(zip(("name", "description"), frontmatter(skills[owner] / "SKILL.md"))))

    rng = random.Random(seed)
    rng.shuffle(catalog)
    cases = [(kind, case) for kind in KINDS for case in data["trigger"][kind]]
    rng.shuffle(cases)
    width = len(str(len(cases)))
    labels = [f"q{index:0{width}d}" for index in range(1, len(cases) + 1)]
    lines = [
        "# Skill selection",
        "",
        "Below are a catalog of skills and a list of user requests. For each request on its own, pick the single skill you would invoke first, or `none` when no skill in the catalog applies. Judge only from the catalog.",
        "",
        'Answer with only a JSON object that maps each request number to a skill name or "none", for example {"' + labels[0] + '": "some-skill"}.',
        "",
        "## Catalog",
        "",
        *[f"- `{entry['name']}`: {entry['description']}" for entry in catalog],
        "",
        "## Requests",
        "",
        *[f"- {label}: {' '.join(case['query'].split())}" for label, (_, case) in zip(labels, cases)],
        "",
    ]
    key = {
        "version": 1,
        "skill": name,
        "evalSet": display_path(eval_path, root),
        "evalSetSha256": sha256(eval_path.read_bytes()),
        "descriptionSha256": sha256(description),
        "seed": seed,
        "catalog": [entry["name"] for entry in catalog],
        "queries": {
            label: {"id": case["id"], "kind": kind, "expectedOwner": case.get("expected_owner")}
            for label, (kind, case) in zip(labels, cases)
        },
    }
    written: list[Path] = []
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        existing = [file for file in (PROMPT, KEY) if (output_dir / file).exists()]
        if existing:
            raise CannotRun(f"{output_dir} already holds " + ", ".join(existing) + "; use a fresh directory")
        for file, content in ((KEY, json.dumps(key, indent=2) + "\n"), (PROMPT, "\n".join(lines))):
            written.append(output_dir / file)
            written[-1].write_text(content, encoding="utf-8")
    except OSError as exc:
        for path in written:
            path.unlink(missing_ok=True)
        raise CannotRun(f"cannot write the trigger evaluation to {output_dir}: {exc}") from exc
    return {
        "status": "prepared",
        "prompt": str(output_dir / PROMPT),
        "answerKey": str(output_dir / KEY),
        "catalog": key["catalog"],
        "queries": len(cases),
    }


def read_answers(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise CannotRun(f"cannot read {path}: {exc}") from exc
    start, end = raw.find("{"), raw.rfind("}")
    try:
        answers = json.loads(raw[start:end + 1] if start >= 0 and end > start else raw)
    except json.JSONDecodeError as exc:
        raise CannotRun(f"{path} holds no JSON object of answers: {exc}") from exc
    if not isinstance(answers, dict):
        raise CannotRun(f"{path} must map request numbers to skill names")
    return answers


def tally(key: dict, answers: dict) -> dict:
    skill = key["skill"]
    choices = {*key["catalog"], "none"}
    counts = {kind: {"passed": 0, "total": 0} for kind in KINDS}
    failing, unanswered, invalid, owner_matches, results = [], [], [], 0, {}
    for label, query in key["queries"].items():
        answer = answers.get(label)
        picked = answer.strip().strip("`").strip() if isinstance(answer, str) and answer.strip() else None
        if picked is not None and picked.lower() == "none":
            picked = "none"
        kind = query["kind"]
        counts[kind]["total"] += 1
        passed = picked in choices and ((picked == skill) == (kind == "should_trigger"))
        if picked is None:
            unanswered.append(query["id"])
        elif picked not in choices:
            invalid.append(query["id"])
        if passed:
            counts[kind]["passed"] += 1
        else:
            failing.append(query["id"])
        if kind == "should_not_trigger" and picked == query.get("expectedOwner"):
            owner_matches += 1
        results[query["id"]] = passed
    extra = sorted(set(answers) - set(key["queries"]))
    return {
        "descriptionSha256": key.get("descriptionSha256"),
        "shouldTrigger": counts["should_trigger"],
        "shouldNotTrigger": counts["should_not_trigger"],
        "expectedOwnerPicked": owner_matches,
        "failing": sorted(failing),
        "unanswered": sorted(unanswered),
        "invalidAnswers": sorted(invalid),
        "unknownAnswers": extra,
        "_results": results,
    }


def score(key_path: Path, answers_path: Path, baseline_key_path: Path | None, baseline_answers_path: Path | None, evaluator: str | None, self_assessed: bool) -> dict:
    key = load_json(key_path)
    if not isinstance(key, dict) or not isinstance(key.get("queries"), dict) or not isinstance(key.get("catalog"), list) or "skill" not in key:
        raise CannotRun(f"{key_path} is not an answer key")
    candidate = tally(key, read_answers(answers_path))
    record = {
        "scope": "trigger",
        "skill": key["skill"],
        "evalSet": key.get("evalSet"),
        "evalSetSha256": key.get("evalSetSha256"),
        "evaluator": evaluator,
        "candidate": candidate,
        "baseline": None,
        "regressions": [],
        "limitations": [],
    }
    if (baseline_key_path is None) != (baseline_answers_path is None):
        raise CannotRun("--baseline-key and --baseline-answers go together")
    if baseline_key_path is not None:
        baseline_key = load_json(baseline_key_path)
        if not isinstance(baseline_key, dict) or not isinstance(baseline_key.get("queries"), dict) or not isinstance(baseline_key.get("catalog"), list) or "skill" not in baseline_key:
            raise CannotRun(f"{baseline_key_path} is not an answer key")
        if baseline_key.get("evalSetSha256") != key.get("evalSetSha256"):
            raise CannotRun("the baseline answer key was prepared from another eval set")
        baseline = tally(baseline_key, read_answers(baseline_answers_path))
        record["baseline"] = baseline
        record["regressions"] = sorted(
            identifier for identifier, passed in candidate["_results"].items()
            if not passed and baseline["_results"].get(identifier)
        )
        if baseline["descriptionSha256"] == candidate["descriptionSha256"]:
            record["limitations"].append("the baseline and the candidate use the same description")
        del baseline["_results"]
    del candidate["_results"]
    if evaluator is None:
        record["limitations"].append("the evaluator runtime and model are not named")
    if self_assessed:
        record["limitations"].append("self-assessed inline without an independent context; less rigorous, and the user reviews the outputs")
    record["passed"] = not candidate["failing"] and not candidate["unknownAnswers"]
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", type=Path, default=Path("."), help="the Agent Context checkout (default: .)")
    commands = parser.add_subparsers(dest="command", required=True)
    check_parser = commands.add_parser("check", help="check an eval set")
    check_parser.add_argument("eval_set", type=Path)
    check_parser.add_argument("--new-skill", action="store_true", help="require the tasks of a new skill")
    prepare_parser = commands.add_parser("prepare-trigger", help="write the blind trigger prompt and its answer key")
    prepare_parser.add_argument("eval_set", type=Path)
    prepare_parser.add_argument("--skill-md", type=Path, required=True, help="the SKILL.md whose description is evaluated")
    prepare_parser.add_argument("--output-dir", type=Path, required=True)
    prepare_parser.add_argument("--seed", type=int)
    prepare_parser.add_argument("--include", action="append", default=[], help="another overlapping skill for the catalog")
    score_parser = commands.add_parser("score", help="score the answers of a fresh context")
    score_parser.add_argument("--answer-key", type=Path, required=True)
    score_parser.add_argument("--answers", type=Path, required=True)
    score_parser.add_argument("--baseline-key", type=Path)
    score_parser.add_argument("--baseline-answers", type=Path)
    score_parser.add_argument("--evaluator", help="the runtime and model that answered, such as 'claude-local subagent, claude-opus-5-5'")
    score_parser.add_argument("--self-assessed", action="store_true", help="the queries ran inline without an independent context")
    score_parser.add_argument("--output", type=Path, help="write the evidence record here")
    args = parser.parse_args(argv)
    root = args.repository_root.resolve()
    try:
        if args.command == "check":
            data = load_json(args.eval_set)
            errors, warnings = check(args.eval_set, data, set(manifest_skills(root)), args.new_skill)
            result = {"evalSet": str(args.eval_set), "errors": errors, "warnings": warnings}
            code = 1 if errors else 0
        elif args.command == "prepare-trigger":
            result = prepare_trigger(args.eval_set, root, args.skill_md, args.output_dir, args.seed, args.include)
            code = 0 if result["status"] == "prepared" else 1
        else:
            result = score(args.answer_key, args.answers, args.baseline_key, args.baseline_answers, args.evaluator, args.self_assessed)
            if args.output is not None:
                try:
                    args.output.parent.mkdir(parents=True, exist_ok=True)
                    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
                except OSError as exc:
                    raise CannotRun(f"cannot write {args.output}: {exc}") from exc
            code = 0 if result["passed"] else 1
    except CannotRun as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
