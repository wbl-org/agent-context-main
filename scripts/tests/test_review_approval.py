from __future__ import annotations

import errno
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]


def run_git(repository: Path, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    environment = dict(os.environ)
    environment["PATH"] = os.path.dirname(sys.executable) + os.pathsep + environment.get("PATH", "")
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=environment,
        check=False,
    )
    if check and completed.returncode != 0:
        raise AssertionError(f"git {' '.join(arguments)} failed: {completed.stderr}")
    return completed


FAILING_CHECKS = "import sys\nsys.exit(1)\n"
REAL_TIME_RECONCILE_DEADLINE = 60


def run_gate(
    repository: Path, *arguments: str, input_text: str | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(repository / "scripts" / "review_approval.py"), *arguments],
        input=input_text,
        capture_output=True,
        text=True,
        cwd=repository,
        check=False,
        timeout=timeout,
    )


class PushGateTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed_directory = tempfile.TemporaryDirectory(prefix="push-gate-seed-")
        cls.addClassCleanup(cls.seed_directory.cleanup)
        fixture = cls()
        fixture.build_fixture(Path(cls.seed_directory.name))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        base = Path(self.temporary.name)
        self.remote = base / "remote.git"
        self.clone = base / "clone"
        self.other = base / "other"
        seed = Path(self.seed_directory.name)
        shutil.copytree(seed / "remote.git", self.remote)
        shutil.copytree(seed / "clone", self.clone)
        run_git(self.clone, "remote", "set-url", "origin", str(self.remote))

    def build_fixture(self, base):
        self.remote = base / "remote.git"
        self.clone = base / "clone"
        run_git(base, "init", "--bare", str(self.remote))
        run_git(base, "init", str(self.clone))
        run_git(self.clone, "checkout", "-b", "main")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false")):
            run_git(self.clone, "config", key, value)
        (self.clone / "scripts").mkdir()
        (self.clone / "setup" / "git-hooks").mkdir(parents=True)
        shutil.copy2(ROOT / "scripts" / "review_approval.py", self.clone / "scripts" / "review_approval.py")
        shutil.copy2(ROOT / "scripts" / "classify_changed_paths.py", self.clone / "scripts" / "classify_changed_paths.py")
        shutil.copy2(ROOT / "scripts" / "script_helpers.py", self.clone / "scripts" / "script_helpers.py")
        shutil.copy2(ROOT / "setup" / "git-hooks" / "pre-push", self.clone / "setup" / "git-hooks" / "pre-push")
        self.commit("README.md", "fixture\n", "chore: fixture")
        run_git(self.clone, "remote", "add", "origin", str(self.remote))
        run_git(self.clone, "push", "-u", "origin", "main")
        run_git(self.clone, "config", "core.hooksPath", "setup/git-hooks")

    def tearDown(self):
        deadline = time.monotonic() + 120
        while True:
            try:
                self.temporary.cleanup()
                return
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)

    def commit(self, relative: str, content: str, message: str, repository: Path | None = None) -> str:
        repository = repository or self.clone
        path = repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        run_git(repository, "add", "-A")
        run_git(repository, "commit", "-q", "-m", message)
        return run_git(repository, "rev-parse", "HEAD").stdout.strip()

    def verdict(self, text: str) -> Path:
        path = Path(self.temporary.name) / "verdict.txt"
        path.write_text(text, encoding="utf-8")
        return path

    def push(self, *refspec: str) -> subprocess.CompletedProcess:
        return run_git(self.clone, "push", "origin", *(refspec or ("main",)), check=False)

    def approve(self, commit: str) -> None:
        approved = run_gate(self.clone, "approve", commit, "--verdict-file", str(self.verdict("VERDICT: APPROVE\n")), "--reviewer", "fixture")
        self.assertEqual(approved.returncode, 0, approved.stderr)


class PushGateTests(PushGateTestCase):
    def saved_full_brief(self, revision_range: str) -> tuple[Path, str]:
        brief = self.clone.parent / "full-review-brief.md"
        brief.write_bytes(f"- Range: `{revision_range}`.\n".encode("utf-8"))
        return brief, hashlib.sha256(brief.read_bytes()).hexdigest()

    def test_a_replaced_commit_keeps_its_own_tier(self):
        log = self.commit("logs/run.json", "{}\n", "docs: log")
        pushed = self.commit("scripts/x.py", "x = 1\n", "feat: x")
        empty = run_git(self.clone, "commit-tree", f"{log}^{{tree}}", "-p", log, "-m", "docs: empty").stdout.strip()

        def status():
            result = run_gate(self.clone, "status", pushed)
            answer = json.loads(result.stdout)
            return result.returncode, answer["requiresApproval"], answer["tier"], answer["decision"]

        before = status()
        self.assertEqual(before[:2], (3, True))
        run_git(self.clone, "replace", pushed, empty)
        self.assertEqual(status(), before)

    def test_a_replaced_commit_keeps_its_own_message(self):
        good = self.commit("a.txt", "a\n", "feat: a")
        bad = self.commit("b.txt", "b\n", "no conventional subject")
        clean = run_git(self.clone, "commit-tree", f"{bad}^{{tree}}", "-p", good, "-m", "feat: b").stdout.strip()
        run_git(self.clone, "replace", bad, clean)
        script = (
            "import sys; sys.path.insert(0, sys.argv[1]); import review_approval as gate; "
            "line = f'refs/heads/x {sys.argv[2]} refs/heads/x ' + '0' * 40; "
            "gate.run_command = lambda _: gate.check_commit_messages('https://github.com/wbl-org/agent-context.git', [line]); gate.main([])"
        )
        checked = subprocess.run(
            [sys.executable, "-c", script, str(ROOT / "scripts"), bad], cwd=self.clone, capture_output=True, text=True, check=False
        )
        self.assertIn(f"{bad[:12]} no conventional subject", checked.stderr)

    def test_exact_range_approval_reconciliation(self):
        base = run_git(self.clone, "rev-parse", "HEAD").stdout.strip()
        first = self.commit("a.txt", "a\n", "feat: a")
        self.commit("logs/run.json", "{}\n", "docs: log")
        head = self.commit("b.txt", "b\n", "feat: b")
        revision_range = f"{base}..{head}"
        verdict = "VERDICT: APPROVE\nVerified independently.\n"
        verdict_file = self.verdict(verdict)
        digest = hashlib.sha256(verdict.encode("utf-8")).hexdigest()
        brief_file, brief = self.saved_full_brief(revision_range)
        args = ("--range", revision_range, "--reviewer", "fixture", "--review", "full", "--brief-sha256", brief)

        def reconcile(expected, expected_exit, verdict_digest=digest, arguments=args):
            result = run_gate(self.clone, "reconcile", *arguments, "--verdict-sha256", verdict_digest, timeout=REAL_TIME_RECONCILE_DEADLINE)
            self.assertEqual(result.returncode, expected_exit, result.stderr)
            evidence = json.loads(result.stdout)
            self.assertEqual(evidence["decision"], expected)
            self.assertEqual(set(evidence["records"]), {first, head})
            return evidence

        approval_root = self.clone / ".git" / "agent-context-approvals"
        reconcile("absent", 3)
        self.assertFalse(approval_root.exists())
        approved = run_gate(self.clone, "approve", *args, "--brief-file", str(brief_file), "--verdict-file", str(verdict_file))
        self.assertEqual(approved.returncode, 0, approved.stderr)
        reconcile("matched", 0)
        reconcile("uncertain", 1, "b" * 64)
        reconcile("uncertain", 1, arguments=(*args[:-1], "c" * 64))
        record = approval_root / f"{first}.json"
        original = record.read_bytes()
        record.unlink()
        reconcile("uncertain", 1)
        record.write_text("{", encoding="utf-8")
        reconcile("uncertain", 1)
        record.unlink()
        record.mkdir()
        reconcile("uncertain", 1)
        record.rmdir()
        matching_target = approval_root / "matching-target.json"
        matching_target.write_bytes(original)
        for target in (matching_target, approval_root / "missing-target.json"):
            with self.subTest(symlink_target=target.name):
                try:
                    record.symlink_to(target)
                except NotImplementedError:
                    self.skipTest("Symbolic links are not supported")
                except OSError as error:
                    if os.name == "nt" and getattr(error, "winerror", None) == 1314:
                        self.skipTest("Symbolic links require privileges on this Windows host")
                    raise
                try:
                    self.assertEqual(reconcile("uncertain", 1)["records"][first], "uncertain")
                finally:
                    record.unlink()
        with self.subTest(entry="fifo"):
            if not hasattr(os, "mkfifo"):
                self.skipTest("FIFOs are not supported")
            os.mkfifo(record)
            try:
                self.assertEqual(reconcile("uncertain", 1)["records"][first], "uncertain")
            finally:
                record.unlink()
        derived = json.loads(original)
        derived["kind"] = "content-reuse"
        record.write_text(json.dumps(derived), encoding="utf-8")
        reconcile("uncertain", 1)
        record.write_bytes(original)
        reconcile("matched", 0)
        self.assertEqual(record.read_bytes(), original)
        self.assertEqual(self.push().returncode, 0)

    def test_range_approval_skips_the_commits_of_the_remote_main_a_merge_brought(self):
        run_git(self.clone, "checkout", "-q", "-b", "feature")
        published = self.commit("a.txt", "a\n", "feat: a")
        run_git(self.clone, "update-ref", "refs/remotes/origin/feature", published)
        run_git(self.clone, "checkout", "-q", "main")
        mainline = self.commit("m.txt", "m\n", "feat: main work")
        run_git(self.clone, "update-ref", "refs/remotes/origin/main", mainline)
        run_git(self.clone, "checkout", "-q", "feature")
        run_git(self.clone, "merge", "-q", "--no-ff", "-m", "Merge main into feature", "main")
        merge = run_git(self.clone, "rev-parse", "HEAD").stdout.strip()
        head = self.commit("b.txt", "b\n", "feat: b")
        verdict = "VERDICT: APPROVE\nVerified independently.\n"
        digest = hashlib.sha256(verdict.encode("utf-8")).hexdigest()
        revision_range = f"{published}..{head}"
        selection = json.dumps({"range": revision_range, "commits": [merge, head]})
        brief = self.clone.parent / "filtered-brief.md"
        brief.write_bytes(
            f"You are an independent reviewer.\n\n<!-- agent-context-review-selection: {selection} -->\n".encode("utf-8")
        )
        brief_digest = hashlib.sha256(brief.read_bytes()).hexdigest()
        args = ("--range", revision_range, "--reviewer", "fixture", "--review", "full",
                "--brief-sha256", brief_digest, "--brief-file", str(brief))
        run_git(self.clone, "update-ref", "refs/remotes/origin/main", head)
        missing = run_gate(self.clone, "approve", *args[:-2], "--verdict-file", str(self.verdict(verdict)))
        self.assertEqual(missing.returncode, 1, missing.stderr)
        self.assertIn("requires --brief-file", missing.stderr)
        undigested = run_gate(
            self.clone, "approve", *args[:-4], "--brief-file", str(brief), "--verdict-file", str(self.verdict(verdict))
        )
        self.assertEqual(undigested.returncode, 1, undigested.stderr)
        self.assertIn("--brief-file requires --brief-sha256", undigested.stderr)
        approved = run_gate(self.clone, "approve", *args, "--verdict-file", str(self.verdict(verdict)))
        self.assertEqual(approved.returncode, 0, approved.stderr)
        approval_root = self.clone / ".git" / "agent-context-approvals"
        self.assertEqual({path.stem for path in approval_root.glob("*.json")}, {merge, head})
        keys = [json.loads(path.read_text(encoding="utf-8")) for path in (approval_root / "keys").rglob("*.json")]
        self.assertTrue(keys)
        self.assertTrue(all("range" not in key for key in keys))
        reconciled = run_gate(self.clone, "reconcile", *args, "--verdict-sha256", digest, timeout=REAL_TIME_RECONCILE_DEADLINE)
        self.assertEqual(reconciled.returncode, 0, reconciled.stderr)
        self.assertEqual(set(json.loads(reconciled.stdout)["records"]), {merge, head})
        run_git(self.clone, "update-ref", "-d", "refs/remotes/origin/main")
        after_removal = run_gate(self.clone, "reconcile", *args, "--verdict-sha256", digest, timeout=REAL_TIME_RECONCILE_DEADLINE)
        self.assertEqual(after_removal.returncode, 0, after_removal.stderr)
        self.assertEqual(set(json.loads(after_removal.stdout)["records"]), {merge, head})
        brief.write_bytes(brief.read_bytes() + b"changed\n")
        changed = run_gate(self.clone, "reconcile", *args, "--verdict-sha256", digest, timeout=REAL_TIME_RECONCILE_DEADLINE)
        self.assertEqual(changed.returncode, 1, changed.stderr)
        self.assertIn("does not match --brief-sha256", changed.stderr)

    def load_gate(self):
        scripts = self.clone / "scripts"
        specification = importlib.util.spec_from_file_location("review_gate_under_test", scripts / "review_approval.py")
        gate = importlib.util.module_from_spec(specification)
        with mock.patch.object(sys, "path", [str(scripts), *sys.path]), mock.patch.dict(sys.modules):
            specification.loader.exec_module(gate)
        return gate

    def test_exact_range_reconciliation_detects_regular_record_replacement(self):
        base = run_git(self.clone, "rev-parse", "HEAD").stdout.strip()
        head = self.commit("a.txt", "a\n", "feat: a")
        revision_range = f"{base}..{head}"
        verdict = "VERDICT: APPROVE\nVerified independently.\n"
        digest = hashlib.sha256(verdict.encode("utf-8")).hexdigest()
        brief_file, brief = self.saved_full_brief(revision_range)
        args = ("--range", revision_range, "--reviewer", "fixture", "--review", "full", "--brief-sha256", brief)
        approved = run_gate(self.clone, "approve", *args, "--brief-file", str(brief_file), "--verdict-file", str(self.verdict(verdict)))
        self.assertEqual(approved.returncode, 0, approved.stderr)

        gate = self.load_gate()
        approval_root = self.clone / ".git" / "agent-context-approvals"
        record = approval_root / f"{head}.json"
        original = record.read_bytes()
        replacement = approval_root / "replacement.json"
        real_open, real_load, real_lstat = os.open, json.load, Path.lstat

        for boundary in ("unchanged", "before_open", "after_read"):
            with self.subTest(boundary=boundary):
                record.write_bytes(original)
                replacement.write_bytes(original)
                replacement_stat = replacement.lstat()
                self.assertFalse(os.path.samestat(record.lstat(), replacement_stat))
                descriptors = []
                parsed = False

                def open_record(path, flags, *arguments, **keywords):
                    if path == record and boundary == "before_open":
                        os.replace(replacement, record)
                    descriptor = real_open(path, flags, *arguments, **keywords)
                    if path == record:
                        descriptors.append(descriptor)
                    return descriptor

                def load_record(stream):
                    nonlocal parsed
                    result = real_load(stream)
                    parsed = True
                    if boundary == "after_read" and os.name != "nt":
                        os.replace(replacement, record)
                    return result

                def stat_record(path, *arguments, **keywords):
                    if path == record and boundary == "after_read" and parsed and os.name == "nt":
                        return replacement_stat
                    return real_lstat(path, *arguments, **keywords)

                with (
                    mock.patch.object(gate, "git", side_effect=lambda *arguments, check=True: run_git(self.clone, *arguments, check=check)),
                    mock.patch.object(gate, "approvals_root", return_value=approval_root),
                    mock.patch.object(gate.os, "O_NOFOLLOW", 0, create=True),
                    mock.patch.object(gate.os, "O_NONBLOCK", 0, create=True),
                    mock.patch.object(gate.os, "open", side_effect=open_record),
                    mock.patch.object(gate.json, "load", side_effect=load_record),
                    mock.patch.object(Path, "lstat", stat_record),
                    mock.patch.object(gate.os, "close", wraps=os.close) as close,
                ):
                    evidence = gate.reconcile_range(revision_range, digest, "fixture", "full", brief)

                expected = "matched" if boundary == "unchanged" else "uncertain"
                self.assertEqual(evidence["decision"], expected)
                self.assertEqual(evidence["records"], {head: expected})
                self.assertEqual(parsed, boundary != "before_open")
                self.assertEqual(len(descriptors), 1)
                close.assert_any_call(descriptors[0])
                with self.assertRaises(OSError) as error:
                    os.fstat(descriptors[0])
                self.assertEqual(error.exception.errno, errno.EBADF)

    def test_delegation_context_only_change_requires_full_review(self):
        commit = self.commit("docs/delegation-context.md", "# Governing worker rules\n", "docs: change delegation rules")
        rejected = run_gate(
            self.clone, "approve", commit, "--verdict-file",
            str(self.verdict("VERDICT: APPROVE\n")), "--reviewer", "fixture", "--review", "light",
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("A light review cannot approve", rejected.stderr)
        self.assertNotEqual(self.push().returncode, 0)
        self.approve(commit)
        self.assertEqual(self.push().returncode, 0)

    def test_log_only_commit_pushes_without_approval(self):
        self.commit("logs/run.json", "{}\n", "docs: log")
        self.assertEqual(self.push().returncode, 0)

    def test_non_fast_forward_update_is_refused_even_for_log_only_history(self):
        base = run_git(self.clone, "rev-parse", "HEAD").stdout.strip()
        published = self.commit("logs/run.json", "{}\n", "docs: log")
        self.assertEqual(self.push().returncode, 0)
        refused = self.push(f"+{base}:refs/heads/main")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("Non-fast-forward or unverifiable update of refs/heads/main", refused.stderr)
        self.assertEqual(run_git(self.remote, "rev-parse", "refs/heads/main").stdout.strip(), published)

    def test_new_branch_and_fast_forward_are_not_ref_replacements(self):
        self.commit("logs/run.json", "{}\n", "docs: log")
        self.assertEqual(self.push("HEAD:refs/heads/task").returncode, 0)
        latest = self.commit("logs/next.json", "{}\n", "docs: next log")
        self.assertEqual(self.push("HEAD:refs/heads/task").returncode, 0)
        self.assertEqual(run_git(self.remote, "rev-parse", "refs/heads/task").stdout.strip(), latest)

    def test_existing_tag_replacement_is_refused(self):
        original = run_git(self.clone, "rev-parse", "HEAD").stdout.strip()
        run_git(self.clone, "tag", "release", original)
        self.assertEqual(self.push("refs/tags/release").returncode, 0)
        replacement = self.commit("logs/tag.json", "{}\n", "docs: log")
        refused = self.push(f"+{replacement}:refs/tags/release")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("Replacing existing non-branch ref refs/tags/release", refused.stderr)
        self.assertEqual(run_git(self.remote, "rev-parse", "refs/tags/release").stdout.strip(), original)

    def test_branch_update_with_unknown_remote_ancestry_is_refused(self):
        run_git(Path(self.temporary.name), "clone", "-q", "-b", "main", str(self.remote), str(self.other))
        run_git(self.other, "config", "user.name", "WBLD4A")
        run_git(self.other, "config", "user.email", "fixture@example.invalid")
        published = self.commit("logs/remote.json", "{}\n", "docs: remote log", repository=self.other)
        run_git(self.other, "push", "origin", "main")
        local = self.commit("logs/local.json", "{}\n", "docs: local log")
        self.assertNotEqual(run_git(self.clone, "cat-file", "-e", published, check=False).returncode, 0)
        refused = self.push(f"+{local}:refs/heads/main")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("Non-fast-forward or unverifiable update of refs/heads/main", refused.stderr)
        self.assertEqual(run_git(self.remote, "rev-parse", "refs/heads/main").stdout.strip(), published)

    def test_new_tag_and_unchanged_refs_are_allowed(self):
        sha = run_git(self.clone, "rev-parse", "HEAD").stdout.strip()
        run_git(self.clone, "tag", "release", sha)
        created = self.push("refs/tags/release")
        self.assertEqual(created.returncode, 0, created.stderr)
        updates = f"refs/tags/release {sha} refs/tags/release {sha}\nrefs/heads/main {sha} refs/heads/main {sha}\n"
        unchanged = run_gate(self.clone, "check-push", "origin", str(self.remote), input_text=updates)
        self.assertEqual(unchanged.returncode, 0, unchanged.stderr)
        self.assertEqual(run_git(self.remote, "rev-parse", "refs/tags/release").stdout.strip(), sha)
        self.assertEqual(run_git(self.remote, "rev-parse", "refs/heads/main").stdout.strip(), sha)

    def test_malformed_ref_updates_are_refused_at_gate_boundary(self):
        sha = run_git(self.clone, "rev-parse", "HEAD").stdout.strip()
        for update in (
            "refs/heads/main incomplete\n",
            f"refs/heads/main invalid refs/heads/main {'0' * len(sha)}\n",
            f"refs/heads/main {sha} refs/heads/main 0\n",
            f"refs/heads/main {sha} invalid {sha}\n",
        ):
            with self.subTest(update=update):
                refused = run_gate(self.clone, "check-push", "origin", str(self.remote), input_text=update)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("Malformed pre-push ref update", refused.stderr)
                self.assertEqual(run_git(self.remote, "rev-parse", "refs/heads/main").stdout.strip(), sha)

    def test_permission_bearing_documentation_requires_full_approval(self):
        for path in ("docs/evidence-store.md", "docs/repository-reference.md", "docs/repository-projections.md"):
            with self.subTest(path=path):
                previous = run_git(self.remote, "rev-parse", "refs/heads/main").stdout.strip()
                sha = self.commit(path, "governing instructions\n", "docs: governing instructions")
                refused = run_gate(self.clone, "approve", sha, "--verdict-file", str(self.verdict("VERDICT: APPROVE\n")), "--reviewer", "fixture", "--review", "light")
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("A light review cannot approve", refused.stderr)
                pushed = self.push()
                self.assertNotEqual(pushed.returncode, 0)
                self.assertIn("tier full: needs a full independent review", pushed.stderr)
                self.assertEqual(run_git(self.remote, "rev-parse", "refs/heads/main").stdout.strip(), previous)
                self.approve(sha)
                pushed = self.push()
                self.assertEqual(pushed.returncode, 0, pushed.stderr)

    def test_fixture_copies_keep_independent_files_refs_remotes_and_approvals(self):
        baseline = run_git(self.clone, "rev-parse", "HEAD").stdout.strip()
        self.commit("logs/first.json", "{}\n", "docs: first fixture")
        self.assertEqual(self.push().returncode, 0)
        (self.clone / ".git" / "agent-context-approvals").mkdir()
        (self.clone / ".git" / "agent-context-approvals" / "first.json").write_text("{}", encoding="utf-8")
        second = type(self)()
        second.setUp()
        self.addCleanup(second.doCleanups)
        self.assertEqual(run_git(second.clone, "rev-parse", "HEAD").stdout.strip(), baseline)
        self.assertEqual(run_git(second.remote, "rev-parse", "refs/heads/main").stdout.strip(), baseline)
        self.assertEqual(run_git(second.clone, "remote", "get-url", "origin").stdout.strip(), str(second.remote))
        self.assertFalse((second.clone / "logs" / "first.json").exists())
        self.assertFalse((second.clone / ".git" / "agent-context-approvals").exists())

    def test_non_ascii_paths_are_listed_unquoted_and_tiered(self):
        gate = self.load_gate()
        log_commit = self.commit("logs/é.md", "log\n", "docs: accented log")
        docs_commit = self.commit("docs/é.md", "doc\n", "docs: accented doc")
        run_git(self.clone, "checkout", "-q", "-b", "both", "main~2")
        (self.clone / "logs").mkdir(exist_ok=True)
        (self.clone / "docs").mkdir(exist_ok=True)
        (self.clone / "logs" / "é.md").write_text("log\n", encoding="utf-8")
        (self.clone / "docs" / "é.md").write_text("doc\n", encoding="utf-8")
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "commit", "-q", "-m", "docs: both")
        combined = run_git(self.clone, "rev-parse", "HEAD").stdout.strip()
        run_git(self.clone, "checkout", "-q", "main")
        previous = os.getcwd()
        os.chdir(self.clone)
        try:
            self.assertEqual(gate.changed_paths(log_commit), ["logs/é.md"])
            self.assertEqual(gate.changed_paths(docs_commit), ["docs/é.md"])
            self.assertEqual(sorted(gate.changed_paths(combined)), ["docs/é.md", "logs/é.md"])
            self.assertEqual(gate.commit_tier(log_commit), gate.REVIEW_NONE)
            self.assertEqual(gate.commit_tier(docs_commit), gate.REVIEW_LIGHT)
        finally:
            os.chdir(previous)

    def test_unapproved_code_commit_is_refused_until_approved(self):
        sha = self.commit("docs/guide.md", "guide\n", "docs: guide")
        refused = self.push()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(sha[:12], refused.stderr)
        self.assertIn("without a recorded independent review approval", refused.stderr)

        rejected = run_gate(self.clone, "approve", sha, "--verdict-file", str(self.verdict("VERDICT: REQUEST_CHANGES\n")), "--reviewer", "fixture")
        self.assertEqual(rejected.returncode, 1)
        self.assertEqual(self.push().returncode, 1)

        approved = run_gate(self.clone, "approve", "HEAD", "--verdict-file", str(self.verdict("\nVERDICT: APPROVE\nLooks good.\n")), "--reviewer", "fixture")
        self.assertEqual(approved.returncode, 0, approved.stderr)
        self.assertEqual(run_gate(self.clone, "status", sha).returncode, 0)
        self.assertEqual(self.push().returncode, 0)

    def test_a_sha_read_from_crlf_text_is_approved(self):
        sha = self.commit("docs/guide.md", "guide\n", "docs: guide")
        approved = run_gate(self.clone, "approve", f"{sha}\r", "--verdict-file", str(self.verdict("VERDICT: APPROVE\n")), "--reviewer", "fixture")
        self.assertEqual(approved.returncode, 0, approved.stderr)
        self.assertEqual(run_gate(self.clone, "status", f" {sha}\r\n").returncode, 0)

    def test_an_approved_push_runs_no_repository_checks(self):
        (self.clone / "scripts" / "run_checks.py").write_text(FAILING_CHECKS, encoding="utf-8")
        sha = self.commit("docs/guide.md", "guide\n", "docs: guide")
        self.approve(sha)
        pushed = self.push()
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        self.assertFalse((self.clone / ".git" / "agent-context-checks").exists())

    def test_every_unpushed_code_commit_needs_its_own_approval(self):
        first = self.commit("a.txt", "a\n", "feat: a")
        second = self.commit("b.txt", "b\n", "feat: b")
        run_gate(self.clone, "approve", second, "--verdict-file", str(self.verdict("VERDICT: APPROVE\n")), "--reviewer", "fixture")
        refused = self.push()
        self.assertNotEqual(refused.returncode, 0)
        approved, _, missing = refused.stderr.partition("without a recorded independent review approval")
        listed = missing.partition("Brief one independent reviewer")[0]
        self.assertIn(first[:12], listed)
        self.assertNotIn(second[:12], listed)
        self.assertIn(f"{second[:12]} tier full: full review by SHA", approved)

    def test_merge_of_log_only_upstream_is_exempt(self):
        run_git(Path(self.temporary.name), "clone", "-q", "-c", "core.autocrlf=false", "-b", "main", str(self.remote), str(self.other))
        for key, value in (("user.name", "WBLD4A"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false")):
            run_git(self.other, "config", key, value)
        self.commit("logs/remote.json", "{}\n", "docs: remote log", repository=self.other)
        run_git(self.other, "push", "-q", "origin", "main")

        code = self.commit("c.txt", "c\n", "feat: c")
        run_gate(self.clone, "approve", code, "--verdict-file", str(self.verdict("VERDICT: APPROVE\n")), "--reviewer", "fixture")
        run_git(self.clone, "fetch", "-q", "origin")
        run_git(self.clone, "merge", "-q", "--no-edit", "origin/main")
        self.assertEqual(self.push().returncode, 0)

    def test_branch_deletion_and_already_pushed_history_are_allowed(self):
        self.assertEqual(self.push("main:refs/heads/copy").returncode, 0)
        self.assertEqual(self.push(":refs/heads/copy").returncode, 0)

    def test_approvals_are_stored_outside_the_working_tree(self):
        sha = self.commit("d.txt", "d\n", "feat: d")
        run_gate(self.clone, "approve", sha, "--verdict-file", str(self.verdict("VERDICT: APPROVE\n")), "--reviewer", "fixture")
        self.assertTrue((self.clone / ".git" / "agent-context-approvals" / f"{sha}.json").is_file())
        self.assertEqual(run_git(self.clone, "status", "--porcelain").stdout.strip(), "")


class PushDestinationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scripts = ROOT / "scripts"
        specification = importlib.util.spec_from_file_location("review_gate_destination", scripts / "review_approval.py")
        cls.gate = importlib.util.module_from_spec(specification)
        with mock.patch.object(sys, "path", [str(scripts), *sys.path]), mock.patch.dict(sys.modules):
            specification.loader.exec_module(cls.gate)

    def test_unicode_lookalike_hosts_are_not_github(self):
        for url in (
            "https://g\u0131thub.com/owner/repo.git",
            "https://g\u0130thub.com/owner/repo.git",
            "http\u017f://github.com/owner/repo.git",
            "\u017f\u017fh://git@github.com/owner/repo.git",
            "ssh://git@\u017f\u017fh.github.com:443/owner/repo.git",
            "git@g\u0131thub.com:owner/repo.git",
        ):
            with self.subTest(url=url):
                self.assertIsNone(self.gate.push_github_repository(url))

    def test_ascii_github_hosts_match_in_any_case(self):
        for url in (
            "HTTPS://GitHub.com/Owner/Repo.git",
            "git@github.com:owner/repo",
            "ssh://git@ssh.github.com:443/owner/repo.git",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.gate.push_github_repository(url), "owner/repo")


class KeptAnswersTests(unittest.TestCase):
    def setUp(self):
        scripts = ROOT / "scripts"
        specification = importlib.util.spec_from_file_location("review_gate_kept_answers", scripts / "review_approval.py")
        self.gate = importlib.util.module_from_spec(specification)
        with mock.patch.object(sys, "path", [str(scripts), *sys.path]), mock.patch.dict(sys.modules):
            specification.loader.exec_module(self.gate)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repository = self.new_repository(Path(directory.name) / "one")
        self.other = self.new_repository(Path(directory.name) / "two")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repository)
        self.first = self.commit("one\n")
        self.second = self.commit("two\n")
        self.commands = []
        run = self.gate.COMMAND_HELPERS.run_bounded

        def counted(command, *arguments, **keywords):
            self.commands.append(command)
            return run(command, *arguments, **keywords)

        patcher = mock.patch.object(self.gate.COMMAND_HELPERS, "run_bounded", side_effect=counted)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def new_repository(path: Path) -> Path:
        path.mkdir()
        run_git(path, "init", "--quiet", "--initial-branch=main")
        run_git(path, "config", "user.name", "Test")
        run_git(path, "config", "user.email", "test@example.com")
        return path

    def commit(self, content: str) -> str:
        (self.repository / "file.txt").write_text(content, encoding="utf-8")
        run_git(self.repository, "add", "file.txt")
        run_git(self.repository, "commit", "--quiet", "-m", "change")
        return run_git(self.repository, "rev-parse", "HEAD").stdout.strip()

    def ask_twice(self, *arguments: str) -> int:
        self.commands.clear()
        answers = [self.gate.git(*arguments, check=False).stdout for _ in range(2)]
        self.assertEqual(*answers)
        return len(self.commands)

    def test_a_replaced_commit_keeps_its_own_patch_id_and_paths(self):
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("GIT_NO_REPLACE_OBJECTS", None)

        def read():
            return self.gate.patch_id(self.first, self.second), self.gate.PATH_RULES.commit_paths(self.repository, self.second)

        before = read()
        self.assertEqual(before[1], ["file.txt"])
        run_git(self.repository, "replace", self.second, self.first)
        self.assertEqual(read(), before)

    def test_an_answer_about_full_object_ids_is_asked_once(self):
        with self.gate.kept_answers():
            for arguments in (
                ("rev-list", "--parents", "-n", "1", self.second),
                ("rev-parse", f"{self.second}^{{tree}}"),
                ("diff", "-z", "--name-only", self.first, self.second),
                ("merge-base", "--all", self.first, self.second),
                ("merge-tree", "--write-tree", "--no-messages", self.first, self.second),
                ("show", "--format=", "--name-only", self.second),
                ("rev-parse", "--git-common-dir"),
            ):
                with self.subTest(arguments=arguments):
                    self.assertEqual(self.ask_twice(*arguments), 1)

    def test_an_answer_that_can_change_is_asked_again(self):
        with self.gate.kept_answers():
            for arguments in (
                ("rev-parse", "HEAD"),
                ("rev-parse", self.second[:12]),
                ("rev-list", "--parents", "-n", "1", "main"),
                ("rev-list", "-n", "1", self.second, "--not", "main"),
                ("rev-list", self.second, "--not", "--remotes"),
                ("diff", "--name-only", self.first),
                ("diff", "--name-only", self.first, "main"),
                ("diff", "--name-only", self.first, self.second, "--", "file.txt"),
                ("rev-parse", "--show-toplevel"),
                ("-C", str(self.other), "rev-parse", "--git-common-dir"),
            ):
                with self.subTest(arguments=arguments):
                    self.assertEqual(self.ask_twice(*arguments), 2)

    def test_a_moved_branch_gives_its_new_commit(self):
        with self.gate.kept_answers():
            self.assertEqual(self.gate.resolve_commit("main"), self.second)
            third = self.commit("three\n")
            self.assertEqual(self.gate.resolve_commit("main"), third)

    def test_a_failure_is_never_kept(self):
        tree = run_git(self.repository, "rev-parse", f"{self.second}^{{tree}}").stdout.strip()
        arguments = ("rev-parse", "--verify", "--quiet", f"{self.second}^{{tree}}")
        failed = subprocess.CompletedProcess(["git"], 128, "", "fatal: timed out")
        with self.gate.kept_answers():
            with mock.patch.object(self.gate.COMMAND_HELPERS, "run_git", return_value=failed):
                self.assertEqual(self.gate.git(*arguments, check=False).returncode, 128)
            self.assertEqual(self.gate.git(*arguments).stdout.strip(), tree)

    def test_a_conflict_kept_without_check_still_fails_with_it(self):
        run_git(self.repository, "checkout", "--quiet", "-b", "side", self.first)
        side = self.commit("side\n")
        arguments = ("merge-tree", "--write-tree", "--no-messages", self.second, side)
        with self.gate.kept_answers():
            self.assertEqual(self.ask_twice(*arguments), 1)
            self.assertEqual(self.gate.git(*arguments, check=False).returncode, 1)
            with self.assertRaises(self.gate.GateError):
                self.gate.git(*arguments)

    def test_another_repository_or_git_environment_gets_its_own_answer(self):
        arguments = ("rev-list", "--parents", "-n", "1", self.second)
        answers: dict = {}
        with self.gate.kept_answers(answers):
            self.assertEqual(self.gate.git(*arguments).returncode, 0)
            with mock.patch.dict(os.environ, {"GIT_DIR": str(self.other / ".git")}):
                self.assertNotEqual(self.gate.git(*arguments, check=False).returncode, 0)
            os.chdir(self.other)
            self.assertNotEqual(self.gate.git(*arguments, check=False).returncode, 0)
        os.chdir(self.repository)

    def test_nothing_is_kept_outside_a_scope(self):
        arguments = ("rev-list", "--parents", "-n", "1", self.second)
        self.assertEqual(self.ask_twice(*arguments), 2)
        with self.gate.kept_answers():
            self.gate.git(*arguments)
        self.assertEqual(self.ask_twice(*arguments), 2)

    def test_scopes_share_the_answers_a_caller_passes(self):
        arguments = ("rev-list", "--parents", "-n", "1", self.second)
        answers: dict = {}
        for _ in range(2):
            with self.gate.kept_answers(answers):
                self.gate.git(*arguments)
        self.assertEqual(len(self.commands), 1)
        with self.gate.kept_answers(), self.gate.kept_answers():
            self.gate.git(*arguments)
        self.assertEqual(len(self.commands), 2)


if __name__ == "__main__":
    unittest.main()
