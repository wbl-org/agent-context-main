from pathlib import Path
import re
import unittest

import yaml


WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
FILES = ("check-agent-context.yml", "test-agent-context.yml")
TOKEN = re.compile(r"\s*(?:(?P<string>'(?:[^']|'')*')|(?P<number>\d+)|(?P<op>==|!=|&&|\|\||[(),>])|(?P<name>[A-Za-z_][\w.-]*))")
MAIN = "refs/heads/main"
BRANCH = "refs/heads/fix/a"
PULL = "refs/pull/7/merge"


def tokens(expression):
    result, position = [], 0
    expression = expression.rstrip()
    while position < len(expression):
        match = TOKEN.match(expression, position)
        if not match:
            raise ValueError(f"unsupported expression at {expression[position:]!r}")
        result.append((match.lastgroup, match.group(match.lastgroup)))
        position = match.end()
    return result


class Evaluator:
    def __init__(self, expression, context):
        self.tokens = tokens(expression)
        self.position = 0
        self.context = context

    def peek(self):
        return self.tokens[self.position][1] if self.position < len(self.tokens) else None

    def take(self, expected=None):
        if self.position == len(self.tokens):
            raise ValueError("unexpected end of expression")
        kind, value = self.tokens[self.position]
        if expected is not None and value != expected:
            raise ValueError(f"expected {expected!r}, got {value!r}")
        self.position += 1
        return kind, value

    def evaluate(self):
        value = self.disjunction()
        if self.position != len(self.tokens):
            raise ValueError(f"trailing tokens: {self.tokens[self.position:]}")
        return value

    def disjunction(self):
        value = self.conjunction()
        while self.peek() == "||":
            self.take()
            right = self.conjunction()
            value = value or right
        return value

    def conjunction(self):
        value = self.comparison()
        while self.peek() == "&&":
            self.take()
            right = self.comparison()
            value = value and right
        return value

    def comparison(self):
        value = self.primary()
        while self.peek() in {"==", "!=", ">"}:
            operator = self.take()[1]
            right = self.primary()
            if operator == ">":
                value = value > right
            else:
                value = (value == right) == (operator == "==")
        return value

    def primary(self):
        kind, value = self.take()
        if kind == "string":
            return value[1:-1].replace("''", "'")
        if kind == "number":
            return int(value)
        if value == "(":
            result = self.disjunction()
            self.take(")")
            return result
        if value == "format":
            self.take("(")
            arguments = [self.disjunction()]
            while self.peek() == ",":
                self.take()
                arguments.append(self.disjunction())
            self.take(")")
            template, *values = arguments
            return re.sub(r"\{(\d+)\}", lambda match: str(values[int(match.group(1))]), template)
        if kind == "name":
            current = self.context
            for part in value.split("."):
                current = current.get(part, "") if isinstance(current, dict) else ""
            return current
        raise ValueError(f"unsupported token {value!r}")


def concurrency(filename, event, ref, run_id, *, attempt=1, base="", action="", label=""):
    workflow = yaml.safe_load((WORKFLOWS / filename).read_text(encoding="utf-8"))
    context = {
        "github": {
            "workflow": workflow["name"],
            "event_name": event,
            "ref": ref,
            "run_id": run_id,
            "run_attempt": attempt,
            "event": {"action": action, "label": {"name": label}},
        },
        "inputs": {"base": base} if event == "workflow_dispatch" else {},
    }

    def render(template):
        return re.sub(r"\$\{\{(.*?)\}\}", lambda match: str(Evaluator(match.group(1), context).evaluate()), template)

    block = workflow["concurrency"]
    return render(block["group"]), render(block["cancel-in-progress"]) == "True"


class ConcurrencyTests(unittest.TestCase):
    def test_equivalent_fresh_dispatches_supersede_each_other(self):
        for filename in FILES:
            for ref, base in ((BRANCH, ""), (BRANCH, "abc123"), (MAIN, "abc123")):
                with self.subTest(workflow=filename, ref=ref, base=base):
                    older, _ = concurrency(filename, "workflow_dispatch", ref, 1, base=base)
                    newer, cancels = concurrency(filename, "workflow_dispatch", ref, 2, base=base)
                    self.assertEqual(older, newer)
                    self.assertTrue(cancels)

    def test_other_runs_never_share_the_group_of_a_fresh_dispatch(self):
        for filename in FILES:
            fresh, _ = concurrency(filename, "workflow_dispatch", MAIN, 1, base="abc123")
            others = {
                "other base": concurrency(filename, "workflow_dispatch", MAIN, 2, base="def456"),
                "other ref": concurrency(filename, "workflow_dispatch", BRANCH, 2, base="abc123"),
                "rerun": concurrency(filename, "workflow_dispatch", MAIN, 1, attempt=2, base="abc123"),
                "push": concurrency(filename, "push", MAIN, 2),
                "schedule": concurrency(filename, "schedule", MAIN, 2),
                "pull request": concurrency(filename, "pull_request", PULL, 2, action="opened"),
            }
            for name, (group, _) in others.items():
                with self.subTest(workflow=filename, other=name):
                    self.assertNotEqual(group, fresh)

    def test_the_two_workflows_never_share_a_group(self):
        for event, ref in (("workflow_dispatch", BRANCH), ("push", MAIN), ("pull_request", PULL)):
            with self.subTest(event=event):
                groups = {concurrency(filename, event, ref, 1)[0] for filename in FILES}
                self.assertEqual(len(groups), len(FILES))

    def test_pushes_schedules_and_reruns_of_different_runs_stay_independent(self):
        cases = (("push", {}), ("schedule", {}), ("workflow_dispatch", {"attempt": 2, "base": "abc123"}))
        for filename in FILES:
            for event, details in cases:
                with self.subTest(workflow=filename, event=event):
                    first, _ = concurrency(filename, event, MAIN, 1, **details)
                    second, _ = concurrency(filename, event, MAIN, 2, **details)
                    self.assertNotEqual(first, second)

    def test_a_pull_request_rerun_never_shares_the_group_of_a_newer_run(self):
        for filename in FILES:
            with self.subTest(workflow=filename):
                newer, _ = concurrency(filename, "pull_request", PULL, 2, action="opened")
                rerun, _ = concurrency(filename, "pull_request", PULL, 1, attempt=2, action="opened")
                self.assertNotEqual(rerun, newer)

    def test_pushes_and_schedules_never_cancel_a_run(self):
        for filename in FILES:
            for event in ("push", "schedule"):
                with self.subTest(workflow=filename, event=event):
                    self.assertFalse(concurrency(filename, event, MAIN, 1)[1])

    def test_pull_request_runs_supersede_each_other_except_for_unrelated_labels(self):
        for filename in FILES:
            with self.subTest(workflow=filename):
                opened, _ = concurrency(filename, "pull_request", PULL, 1, action="opened")
                labeled, cancels = concurrency(filename, "pull_request", PULL, 2, action="labeled", label="run-ci")
                unrelated, _ = concurrency(filename, "pull_request", PULL, 3, action="labeled", label="docs")
                self.assertEqual(opened, labeled)
                self.assertTrue(cancels)
                self.assertNotEqual(opened, unrelated)


if __name__ == "__main__":
    unittest.main()
