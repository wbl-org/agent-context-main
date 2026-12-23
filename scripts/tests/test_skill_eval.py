from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import skill_eval

NAMES = ("alpha-skill", "beta-skill", "gamma-skill", "delta-skill")


def eval_set() -> dict:
    return {
        "skill": "alpha-skill",
        "version": 1,
        "trigger": {
            "should_trigger": [{"id": f"t{index}", "query": f"alpha request {index}"} for index in range(1, 9)],
            "should_not_trigger": [
                {"id": f"n{index}", "query": f"near miss {index}", "expected_owner": "gamma-skill" if index % 2 else "none"}
                for index in range(1, 9)
            ],
        },
        "tasks": [
            {"id": f"k{index}", "setup": "", "prompt": f"task {index}", "expected": "a result", "checks": ["the result exists"]}
            for index in range(1, 4)
        ],
    }


def make_repository(root: Path) -> Path:
    lines = ["skills:"]
    for name in NAMES:
        skill = root / ".agents" / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Handle {name} requests.\n  Use when {name} applies.\n---\n\n# {name}\n",
            encoding="utf-8",
        )
        lines += [f"  - name: {name}", f"    path: .agents/skills/{name}", "    status: mirrored"]
    (root / ".agents" / "manifest.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    routes = [
        {"id": "alpha", "ownerSkill": "alpha-skill", "intent": ["alpha"]},
        {"id": "beta", "ownerSkill": "beta-skill", "intent": ["beta"]},
        {"id": "delta", "ownerSkill": "delta-skill", "intent": ["delta"]},
    ]
    (root / ".agents" / "routing.json").write_text(json.dumps({"routes": routes}), encoding="utf-8")
    path = root / ".agents" / "skill-evals" / "alpha-skill" / "evals.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(eval_set()), encoding="utf-8")
    return path


class SkillEvalTests(unittest.TestCase):
    def test_a_complete_set_passes_and_each_rule_is_reported(self):
        path = Path("evals") / "alpha-skill" / "evals.json"
        names = set(NAMES)
        self.assertEqual(skill_eval.check(path, eval_set(), names, new_skill=True), ([], []))
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "alpha-skill"
            directory.mkdir()
            with contextlib.chdir(directory):
                self.assertEqual(skill_eval.check(Path("evals.json"), eval_set(), names, new_skill=True), ([], []))

        def mutated(change) -> tuple[list[str], list[str]]:
            data = copy.deepcopy(eval_set())
            change(data)
            return skill_eval.check(path, data, names, new_skill=True)

        cases = (
            (lambda data: data["trigger"]["should_trigger"].pop(), "has 7 queries"),
            (lambda data: data["trigger"]["should_not_trigger"][0].update(id="t1"), "duplicate IDs: t1"),
            (lambda data: data["trigger"]["should_not_trigger"][0].update(expected_owner="alpha-skill"), "must be another manifest skill"),
            (lambda data: data["trigger"]["should_not_trigger"][0].update(expected_owner="unknown-skill"), "must be another manifest skill"),
            (lambda data: data["trigger"]["should_trigger"][0].update(query=" "), "needs a query"),
            (lambda data: data["tasks"].pop(), "at least 3 tasks"),
            (lambda data: data["tasks"][0].update(checks=[]), "checks must be a non-empty list"),
            (lambda data: data["tasks"][0].pop("setup"), "setup must be a string"),
            (lambda data: data.update(skill="beta-skill"), "must name the set's directory"),
            (lambda data: data.update(version=0), "positive integer"),
        )
        for change, expected in cases:
            with self.subTest(expected=expected):
                errors, _ = mutated(change)
                self.assertTrue(any(expected in error for error in errors), errors)
        errors, warnings = mutated(lambda data: data["trigger"]["should_trigger"].extend(
            [{"id": f"x{index}", "query": "alpha request 1"} for index in range(3)]
        ))
        self.assertEqual(errors, [])
        self.assertEqual(warnings, ["trigger.should_trigger has 11 queries; the guide asks for 8-10", "3 queries repeat another query"])
        self.assertEqual(skill_eval.check(path, [], names), (["the eval set is not a JSON object"], []))

    def test_prepare_trigger_writes_a_blind_prompt_and_its_key(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            path = make_repository(root)
            skill_md = root / ".agents" / "skills" / "alpha-skill" / "SKILL.md"
            result = skill_eval.prepare_trigger(path, root, skill_md, root / "run1", 3, [])
            self.assertEqual(result["status"], "prepared")
            self.assertEqual(sorted(result["catalog"]), ["alpha-skill", "gamma-skill"])
            prompt = (root / "run1" / skill_eval.PROMPT).read_text(encoding="utf-8")
            key = json.loads((root / "run1" / skill_eval.KEY).read_text(encoding="utf-8"))
            self.assertIn("- `alpha-skill`: Handle alpha-skill requests. Use when alpha-skill applies.", prompt)
            for hidden in ("should_trigger", "expected_owner", "t1", "n1"):
                self.assertNotIn(hidden, prompt)
            self.assertEqual(len(key["queries"]), 16)
            self.assertEqual(key["evalSet"], ".agents/skill-evals/alpha-skill/evals.json")
            self.assertEqual({query["kind"] for query in key["queries"].values()}, set(skill_eval.KINDS))
            skill_eval.prepare_trigger(path, root, skill_md, root / "run2", 3, ["delta-skill"])
            self.assertIn("delta-skill", (root / "run2" / skill_eval.PROMPT).read_text(encoding="utf-8"))
            skill_eval.prepare_trigger(path, root, skill_md, root / "run3", 3, [])
            self.assertEqual((root / "run3" / skill_eval.PROMPT).read_bytes(), (root / "run1" / skill_eval.PROMPT).read_bytes())

            for arguments, expected in (
                ((root / "run1", 3, []), "already holds"),
                ((root / "run4", 3, ["unknown-skill"]), "not in the manifest"),
            ):
                with self.subTest(expected=expected), self.assertRaises(skill_eval.CannotRun) as caught:
                    skill_eval.prepare_trigger(path, root, skill_md, *arguments)
                self.assertIn(expected, str(caught.exception))
            with self.assertRaises(skill_eval.CannotRun):
                skill_eval.prepare_trigger(path, root, root / ".agents" / "skills" / "beta-skill" / "SKILL.md", root / "run5", 3, [])
            original = Path.write_text

            def failing(self, *arguments, **options):
                if self.name == skill_eval.PROMPT:
                    raise OSError("disk full")
                return original(self, *arguments, **options)

            with mock.patch.object(Path, "write_text", failing), self.assertRaises(skill_eval.CannotRun):
                skill_eval.prepare_trigger(path, root, skill_md, root / "run7", 3, [])
            self.assertEqual(list((root / "run7").iterdir()), [])
            with self.assertRaises(skill_eval.CannotRun):
                skill_eval.prepare_trigger(path, root, skill_md, skill_md / "run8", 3, [])
            data = eval_set()
            data["trigger"]["should_trigger"].pop()
            path.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(skill_eval.prepare_trigger(path, root, skill_md, root / "run6", 3, [])["status"], "invalid")

    def test_score_counts_passes_failures_and_regressions(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            queries = {
                "q1": {"id": "t1", "kind": "should_trigger", "expectedOwner": None},
                "q2": {"id": "t2", "kind": "should_trigger", "expectedOwner": None},
                "q3": {"id": "n1", "kind": "should_not_trigger", "expectedOwner": "gamma-skill"},
                "q4": {"id": "n2", "kind": "should_not_trigger", "expectedOwner": "none"},
            }
            key = {"skill": "alpha-skill", "evalSetSha256": "abc", "descriptionSha256": "new", "catalog": ["gamma-skill", "alpha-skill", "beta-skill"], "queries": queries}
            (root / "key.json").write_text(json.dumps(key), encoding="utf-8")
            (root / "answers.txt").write_text(
                'Here are my picks:\n```json\n{"q1": "`alpha-skill`", "q3": "gamma-skill", "q4": "alpha-skill", "q9": "none"}\n```\n',
                encoding="utf-8",
            )
            reordered = {"q1": queries["q3"], "q2": queries["q4"], "q3": queries["q1"], "q4": queries["q2"]}
            (root / "baseline-key.json").write_text(json.dumps({**key, "descriptionSha256": "old", "queries": reordered}), encoding="utf-8")
            (root / "baseline.json").write_text(json.dumps({"q1": "beta-skill", "q2": "none", "q3": "alpha-skill", "q4": "none"}), encoding="utf-8")

            record = skill_eval.score(root / "key.json", root / "answers.txt", root / "baseline-key.json", root / "baseline.json", "fresh subagent", False)
            candidate = record["candidate"]
            self.assertEqual(candidate["shouldTrigger"], {"passed": 1, "total": 2})
            self.assertEqual(candidate["shouldNotTrigger"], {"passed": 1, "total": 2})
            self.assertEqual((candidate["failing"], candidate["unanswered"], candidate["unknownAnswers"]), (["n2", "t2"], ["t2"], ["q9"]))
            self.assertEqual(candidate["expectedOwnerPicked"], 1)
            self.assertEqual(record["baseline"]["failing"], ["t2"])
            self.assertEqual(record["regressions"], ["n2"])
            self.assertFalse(record["passed"])
            self.assertEqual(record["limitations"], [])
            self.assertNotIn("_results", candidate)

            self_assessed = skill_eval.score(root / "key.json", root / "answers.txt", None, None, None, True)
            self.assertEqual(len(self_assessed["limitations"]), 2)
            (root / "other-key.json").write_text(json.dumps({**key, "evalSetSha256": "other"}), encoding="utf-8")
            (root / "no-catalog.json").write_text(json.dumps({name: value for name, value in key.items() if name != "catalog"}), encoding="utf-8")
            for arguments in (
                (root / "other-key.json", root / "baseline.json"),
                (root / "baseline-key.json", None),
                (root / "no-catalog.json", root / "baseline.json"),
            ):
                with self.subTest(arguments=arguments), self.assertRaises(skill_eval.CannotRun):
                    skill_eval.score(root / "key.json", root / "answers.txt", *arguments, None, False)
            with self.assertRaises(skill_eval.CannotRun):
                skill_eval.score(root / "no-catalog.json", root / "answers.txt", None, None, None, False)

            perfect = {"q1": "alpha-skill", "q2": "alpha-skill", "q3": "gamma-skill", "q4": "None"}
            for answers, failing, invalid, unknown, passed in (
                (perfect, [], [], [], True),
                ({**perfect, "q3": "banana"}, ["n1"], ["n1"], [], False),
                ({**perfect, "q3": "unsure"}, ["n1"], ["n1"], [], False),
                ({**perfect, "q3": "ALPHA-SKILL"}, ["n1"], ["n1"], [], False),
                ({**perfect, "q99": "alpha-skill"}, [], [], ["q99"], False),
            ):
                with self.subTest(answers=answers):
                    (root / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
                    record = skill_eval.score(root / "key.json", root / "answers.json", None, None, "fresh subagent", False)
                    candidate = record["candidate"]
                    self.assertEqual((candidate["failing"], candidate["invalidAnswers"], candidate["unknownAnswers"], record["passed"]), (failing, invalid, unknown, passed))

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            path = make_repository(root)

            def run(*arguments: str) -> tuple[int, dict]:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = skill_eval.main(["--repository-root", str(root), *arguments])
                return code, json.loads(output.getvalue())

            self.assertEqual(run("check", str(path), "--new-skill"), (0, {"evalSet": str(path), "errors": [], "warnings": []}))
            code, result = run(
                "prepare-trigger", str(path), "--skill-md", str(root / ".agents" / "skills" / "alpha-skill" / "SKILL.md"),
                "--output-dir", str(root / "run"), "--seed", "5",
            )
            self.assertEqual((code, result["queries"]), (0, 16))
            key = json.loads((root / "run" / skill_eval.KEY).read_text(encoding="utf-8"))
            answers = {label: "alpha-skill" if query["kind"] == "should_trigger" else "none" for label, query in key["queries"].items()}
            (root / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
            code, result = run(
                "score", "--answer-key", str(root / "run" / skill_eval.KEY), "--answers", str(root / "answers.json"),
                "--evaluator", "fresh subagent", "--output", str(root / "evidence" / "trigger.json"),
            )
            self.assertEqual((code, result["passed"], result["candidate"]["shouldTrigger"]), (0, True, {"passed": 8, "total": 8}))
            self.assertEqual(json.loads((root / "evidence" / "trigger.json").read_text(encoding="utf-8")), result)
            label = next(label for label, query in key["queries"].items() if query["kind"] == "should_trigger")
            answers[label] = "beta-skill"
            (root / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
            self.assertEqual(run("score", "--answer-key", str(root / "run" / skill_eval.KEY), "--answers", str(root / "answers.json"))[0], 1)
            code, result = run(
                "score", "--answer-key", str(root / "run" / skill_eval.KEY), "--answers", str(root / "answers.json"),
                "--output", str(root / "answers.json" / "trigger.json"),
            )
            self.assertEqual((code, result["status"]), (2, "error"))
            path.write_text("{", encoding="utf-8")
            self.assertEqual(run("check", str(path))[0], 2)
            self.assertEqual(run("score", "--answer-key", str(root / "missing.json"), "--answers", str(root / "answers.json"))[0], 2)


if __name__ == "__main__":
    unittest.main()
