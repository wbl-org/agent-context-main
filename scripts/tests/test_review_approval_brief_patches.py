from __future__ import annotations

import json
import os
import shlex
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from scripts.tests.test_review_approval import run_git
from scripts.tests.support import load_module


brief_tests = load_module("test_review_approval_brief", Path(__file__).resolve().with_name("test_review_approval_brief.py"))
ALGORITHM_NEW = brief_tests.ALGORITHM_NEW
ALGORITHM_OLD = brief_tests.ALGORITHM_OLD
GATE = brief_tests.GATE
INDENT_NEW = brief_tests.INDENT_NEW
INDENT_OLD = brief_tests.INDENT_OLD
PATCH_GIT = brief_tests.PATCH_GIT
PATCH_OPTIONS = brief_tests.PATCH_OPTIONS
BriefTestCase = brief_tests.BriefTestCase
load_gate = brief_tests.load_gate


class BriefPatchTests(BriefTestCase):
    def test_brief_verifies_the_on_demand_pointers_of_a_bundle(self):
        pointers = [
            {"path": "docs/reference.md", "sha256": "a" * 64, "when": "a reference applies", "skill": "bug-fixer"},
            {"path": "docs/stage.md", "sha256": "b" * 64, "when": "stage 8 runs", "stage": 8},
        ]
        fingerprint = "sha256:" + self.resolver.fingerprint_contents(self.contents, pointers)[0]
        self.assertNotEqual(fingerprint, self.fingerprint)
        bundle = self.resolver.render_bundle(fingerprint, self.contents, 2, None, pointers)
        self.write_bundle(bundle)
        accepted = self.brief(fingerprint=fingerprint)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        for label, content in (
            ("edited trigger", bundle.replace(b"stage 8 runs", b"stage 7 runs")),
            ("dropped row", bundle.replace(b"| `docs/stage.md` | `" + b"b" * 64 + b"` | stage 8 | stage 8 runs |\n", b"")),
        ):
            with self.subTest(label):
                self.assertNotEqual(content, bundle)
                self.write_bundle(content)
                completed = self.brief(fingerprint=fingerprint)
                self.assertEqual(completed.returncode, 1)
                self.assertIn("The bundle sections fingerprint as sha256:", completed.stderr)

    def test_brief_writes_the_patch_files_of_its_range(self):
        self.write("scripts/tool.py", "print('tool')\n")
        tool = self.commit("feat: add a tool")
        output = self.directory / "brief.md"
        completed = self.brief("--output", str(output))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        summary = json.loads(completed.stdout)
        expected = self.patch_paths(self.change, tool)
        self.assertEqual(self.written(completed), expected)
        self.assertEqual(summary["patchesLeftOut"], [])
        self.assertEqual(Path(expected[0]).read_bytes(), self.show(self.change))
        self.assertIn(b"+guide changed\n", Path(expected[0]).read_bytes())
        self.assertEqual(Path(expected[1]).read_bytes(), self.show(tool))
        self.assertEqual(Path(expected[2]).read_bytes(), self.git_bytes("diff", *PATCH_OPTIONS, "--stat", "--patch", self.base, tool))
        text = output.read_text(encoding="utf-8")
        self.assertIn("## Patches\n\nRead these files of", text)
        self.assertIn("The commands are quoted for a POSIX shell, which Git Bash, zsh and PowerShell read and cmd.exe does not.", text)
        for path in expected:
            self.assertIn(f"`{path}` (", text)
        self.assertIn("- Nothing is left out.\n\n## Instructions to read", text)
        self.assertIn("Read the diffs from the files under Patches", text)

    def test_brief_writes_the_combined_diff_of_a_merge(self):
        branch = run_git(self.repository, "symbolic-ref", "--short", "HEAD").stdout.strip()
        run_git(self.repository, "checkout", "-q", "-b", "side", self.base)
        self.write("docs/guide.md", "guide from the side\n")
        side = self.commit("docs: change the guide on the side")
        run_git(self.repository, "checkout", "-q", branch)
        run_git(self.repository, "merge", "-q", "--no-ff", "-m", "Merge side", "side", check=False)
        self.write("docs/guide.md", "guide resolved\n")
        merge = self.commit("Merge side")
        completed = self.brief("--output", str(self.directory / "brief.md"), base=self.log)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        folder = (self.directory / "brief.patches").resolve()
        merge_patch = folder / f"02-{merge[:12]}-merge.patch"
        self.assertEqual(
            self.written(completed),
            [str(folder / f"01-{side[:12]}.patch"), str(merge_patch), str(folder / "whole-change.patch")],
        )
        self.assertEqual(merge_patch.read_bytes(), self.show(merge, "--cc"))
        self.assertIn(b"diff --cc docs/guide.md\n", merge_patch.read_bytes())
        text = (self.directory / "brief.md").read_text(encoding="utf-8")
        self.assertIn(f"`{merge[:12]}` merge, combined diff (`{PATCH_GIT} show", text)
        self.assertIn("check its paths in Review scope against the whole change.", text)

    def test_brief_splits_a_large_patch_into_listed_parts(self):
        self.write("docs/large.md", "".join(f"line {number:05d} of a large document\n" for number in range(4000)))
        self.write("docs/second.md", "second\n")
        large = self.commit("docs: add a large document")
        output = self.directory / "brief.md"
        completed = self.brief("--output", str(output), base=self.log)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        paths = [Path(path) for path in self.written(completed)]
        parts = [path for path in paths if path.name.startswith(f"01-{large[:12]}.part-")]
        self.assertEqual([path.name for path in parts], [f"01-{large[:12]}.part-{number:02d}-of-03.patch" for number in (1, 2, 3)])
        self.assertEqual(b"".join(path.read_bytes() for path in parts), self.show(large))
        for path in paths:
            content = path.read_bytes()
            self.assertLessEqual(len(content), 60_000, path.name)
            self.assertLessEqual(content.count(b"\n"), 1_500, path.name)
        text = output.read_text(encoding="utf-8")
        self.assertIn(f"- `{large[:12]}` (`{PATCH_GIT} show", text)
        self.assertIn("), 3 parts:\n", text)
        for path in parts:
            self.assertIn(f"  - `{path}` (", text)

    def test_brief_rewrite_replaces_its_own_patch_files(self):
        self.write("scripts/tool.py", "print('tool')\n")
        tool = self.commit("feat: add a tool")
        output = self.directory / "brief.md"
        self.assertEqual(self.brief("--output", str(output)).returncode, 0)
        folder = self.directory / "brief.patches"
        foreign = ["notes.txt", "0001-fix-the-guide.patch", "whole-change.patch.patch", f"01-{self.change[:12]}.part-1.patch"]
        for name in foreign:
            (folder / name).write_text("keep\n", encoding="utf-8")
        self.assertEqual(self.brief("--output", str(self.directory / "other.md")).returncode, 0)
        rewrite = self.brief("--output", str(output), "--head", self.change)
        self.assertEqual(rewrite.returncode, 0, rewrite.stderr)
        self.assertEqual(
            sorted(path.name for path in folder.iterdir()),
            sorted([f"01-{self.change[:12]}.patch", "whole-change.patch", *foreign]),
        )
        for name in foreign:
            self.assertEqual((folder / name).read_text(encoding="utf-8"), "keep\n")
        self.assertEqual(
            sorted(path.name for path in (self.directory / "other.patches").iterdir()),
            sorted(Path(path).name for path in self.patch_paths(self.change, tool, name="other")),
        )

    def test_brief_refuses_patch_files_inside_the_checkout(self):
        refused = self.brief("--output", str(self.repository / "review" / "brief.md"))
        self.assertEqual(refused.returncode, 1)
        self.assertIn("inside the checkout", refused.stderr)
        self.assertIn("save the brief with --output outside the checkout or in an ignored folder", refused.stderr)
        self.assertFalse((self.repository / "review").exists())
        application, base, _ = self.application()
        elsewhere = self.brief("--output", str(self.repository / "review" / "brief.md"), base=base, cwd=application)
        self.assertEqual(elsewhere.returncode, 1)
        self.assertIn(f"inside the checkout {self.repository.resolve()} where Git does not ignore them", elsewhere.stderr)
        self.assertFalse((self.repository / "review").exists())
        with (self.repository / ".git" / "info" / "exclude").open("a", encoding="utf-8") as exclude:
            exclude.write("review/\n")
        ignored = self.brief("--output", str(self.repository / "review" / "brief.md"))
        self.assertEqual(ignored.returncode, 0, ignored.stderr)
        self.assertTrue((self.repository / "review" / "brief.patches" / "whole-change.patch").is_file())

    def test_a_printed_brief_says_no_patch_file_was_written(self):
        completed = self.brief()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("## Patches\n\nNone written: the brief was printed, not saved with `--output`.", completed.stdout)
        self.assertEqual(list(self.directory.glob("*.patches")), [])

    def test_split_patch_cuts_between_files_then_hunks_then_lines(self):
        gate = load_gate()
        header = [b"commit x\n", b"\n"]
        first = [b"diff --git a/a b/a\n", b"--- a/a\n", b"+++ b/a\n", b"@@ -1 +1 @@\n", b"-a\n", b"+b\n", b"@@ -9 +9 @@\n", b"-c\n", b"+d\n"]
        second = [b"diff --git a/b b/b\n", b"@@ -1 +1 @@\n", b"+" + b"x" * 50 + b"\n"]
        content = b"".join(header + first + second)
        with mock.patch.object(gate, "PATCH_PART_LINES", 6), mock.patch.object(gate, "PATCH_PART_BYTES", 40):
            parts = gate.split_patch(content)
        self.assertEqual(parts, [b"".join(lines) for lines in (header, first[:3], first[3:], second[:2], second[2:])])
        self.assertEqual(gate.split_patch(b"one\ntwo"), [b"one\ntwo"])

    def test_patch_files_say_what_they_leave_out(self):
        gate = load_gate()
        first, second, third, base, head = ("a" * 40, "b" * 40, "f" * 40, "c" * 40, "d" * 40)
        outputs = {
            first: b"diff --cc x.png\nindex 1,2..3\nBinary files differ\n",
            second: b"diff --git a/min.js b/min.js\n+" + b"y" * 2_500 + b"\n",
            third: b"diff --git a/x.png b/x.png\nBinary files a/x.png and b/x.png differ\n",
        }

        def run(command, **_):
            return subprocess.CompletedProcess(command, 0, stdout=outputs.get(command[-1], b"z" * 300), stderr=b"")

        with (
            mock.patch.object(gate, "PATCH_TOTAL_BYTES", 2_700),
            mock.patch.object(gate, "commit_parents", side_effect=lambda commit: ["e" * 40, "9" * 40] if commit == first else ["e" * 40]),
            mock.patch.object(gate.COMMAND_HELPERS, "run_bounded", side_effect=run),
        ):
            text, _, paths, left_out = gate.write_patches(self.directory / "out" / "brief.md", self.repository, base, head, [first, second, third])
        self.assertEqual(
            [Path(path).name for path in paths],
            [f"01-{first[:12]}-merge.patch", f"02-{second[:12]}.patch", f"03-{third[:12]}.patch"],
        )
        command = ["git", *GATE.PATCH_CONFIG, "diff", *PATCH_OPTIONS, "--stat", "--patch", base, head]
        self.assertEqual(left_out, [shlex.join(command)])
        self.assertEqual(shlex.split(left_out[0]), command)
        self.assertIn(" 'diff.default.xfuncname=^[A-Za-z_$].*$' ", left_out[0])
        self.assertIn(
            f"- Left out: whole change `{base[:12]}..{head[:12]}`, the net diff, which also holds any commit of the range not listed above (`{PATCH_GIT} diff",
            text,
        )
        self.assertIn("300 bytes), past the 2700-byte total of patch files.", text)
        self.assertIn(f"- Left out: the binary changes of `{first[:12]}` merge, combined diff, which Git shows only", text)
        self.assertIn(f"- Left out: the binary changes of `{third[:12]}`, which Git shows only", text)
        self.assertIn("A merge's combined diff leaves out what the merge took whole from one parent", text)
        self.assertIn(f"- `{second[:12]}` holds lines longer than 2000 characters, which a reader may cut", text)
        self.assertNotIn("Nothing is left out", text)
        self.assertFalse((self.directory / "out" / "brief.patches" / "whole-change.patch").exists())

    def test_a_failed_git_command_keeps_the_earlier_patch_files(self):
        gate = load_gate()
        commit = "a" * 40
        folder = self.directory / "brief.patches"
        folder.mkdir()
        earlier = folder / f"01-{commit[:12]}.patch"
        earlier.write_bytes(b"earlier\n")
        for label, effect, failed in (
            ("exit", lambda command, **_: subprocess.CompletedProcess(command, 128, stdout=b"", stderr=b"fatal: bad object"), f"{PATCH_GIT} show --no-show-signature"),
            ("timeout", subprocess.TimeoutExpired(["git"], 120), f"{PATCH_GIT} show --no-show-signature"),
            (
                "later",
                [
                    subprocess.CompletedProcess(["git"], 0, stdout=b"new\n", stderr=b""),
                    subprocess.CompletedProcess(["git"], 128, stdout=b"", stderr=b"fatal: bad revision"),
                ],
                f"{PATCH_GIT} diff --no-color",
            ),
        ):
            with self.subTest(label):
                with (
                    mock.patch.object(gate, "commit_parents", return_value=["e" * 40]),
                    mock.patch.object(gate.COMMAND_HELPERS, "run_bounded", side_effect=effect),
                    self.assertRaises(gate.GateError) as raised,
                ):
                    gate.write_patches(self.directory / "brief.md", self.repository, "c" * 40, "d" * 40, [commit])
                self.assertIn(failed, str(raised.exception))
                self.assertEqual(earlier.read_bytes(), b"earlier\n")

    def test_the_patch_identity_keeps_a_gitlink_that_user_settings_ignore(self):
        self.write("docs/guide.md", "guide with a module\n")
        plain = self.commit("docs: change the guide")
        run_git(self.repository, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},module")
        run_git(self.repository, "commit", "-q", "-m", "feat: add a module")
        linked = run_git(self.repository, "rev-parse", "HEAD").stdout.strip()
        run_git(self.repository, "update-index", "--cacheinfo", f"160000,{'2' * 40},module")
        retargeted = self.object_id("commit-tree", self.object_id("write-tree"), "-p", plain, "-m", "feat: retarget the module")
        gate = load_gate()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repository)
        for key, value in (("diff.ignoreSubmodules", "all"), ("diff.submodule", "log")):
            with self.subTest(key):
                run_git(self.repository, "config", key, value)
                identities = {gate.patch_id(self.log, commit) for commit in (plain, linked, retargeted)}
                run_git(self.repository, "config", "--unset", key)
                self.assertEqual(len(identities), 3)

    def test_the_patch_identity_ignores_the_user_diff_settings(self):
        gate = load_gate()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repository)
        expected = gate.patch_id(self.base, self.change, verbatim=True)
        attributes = self.directory / "attributes"
        attributes.write_bytes(b"* -diff\n")
        for key, value in (
            ("core.attributesFile", str(attributes)),
            ("core.bigFileThreshold", "1"),
            ("diff.default.binary", "true"),
            ("diff.orderFile", str(self.directory / "missing")),
        ):
            with self.subTest(key):
                run_git(self.repository, "config", key, value)
                identity = gate.patch_id(self.base, self.change, verbatim=True)
                run_git(self.repository, "config", "--unset", key)
                self.assertEqual(identity, expected)

    def test_the_patch_identity_ignores_the_user_diff_context_width(self):
        gate = load_gate()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repository)
        lines = [f"line {number}\n" for number in range(20)]
        self.write("context.txt", "".join(lines))
        run_git(self.repository, "add", "-A")
        run_git(self.repository, "commit", "-q", "-m", "feat: add a context file")
        base = run_git(self.repository, "rev-parse", "HEAD").stdout.strip()
        lines[10] = "changed\n"
        self.write("context.txt", "".join(lines))
        run_git(self.repository, "commit", "-q", "-am", "fix: change one line")
        change = run_git(self.repository, "rev-parse", "HEAD").stdout.strip()
        expected = gate.patch_id(base, change, verbatim=True)
        with mock.patch.dict(os.environ, {"GIT_DIFF_OPTS": "--unified=0"}):
            self.assertEqual(expected, gate.patch_id(base, change, verbatim=True))

    def test_brief_patch_files_and_paths_ignore_user_git_settings(self):
        long_path = "deep/" * 8 + "long-name-" * 12 + ".txt"
        self.write(long_path, "deep\n")
        run_git(self.repository, "add", "-A")
        run_git(self.repository, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},module")
        run_git(self.repository, "commit", "-q", "-m", "feat: add a deep file and a module")
        deep = run_git(self.repository, "rev-parse", "HEAD").stdout.strip()
        lines = [f"note {number}\n" for number in range(20)]
        lines[5] = "\n"
        self.write("docs/notes.md", "".join(lines))
        added = self.commit("docs: add notes")
        lines[3] = lines[12] = "edited\n"
        self.write("docs/notes.md", "".join(lines))
        notes = self.commit("docs: edit the notes")
        self.write("algorithm.c", "".join(f"{line}\n" for line in ALGORITHM_OLD))
        self.write("indent.txt", "".join(f"{line}\n" for line in INDENT_OLD))
        self.write("café.txt", "one\n")
        for name in ("one", "two", "three"):
            self.write(f"src/{name}.txt", "".join(f"{name} line {number}\n" for number in range(30)))
        source = "".join(f"source line {number}\n" for number in range(30))
        self.write("copy-source.txt", source)
        fixtures = self.commit("test: add the diff fixtures")
        self.write("copy-source.txt", source + "added\n")
        self.write("copy-target.txt", source + "added\n")
        self.write("algorithm.c", "".join(f"{line}\n" for line in ALGORITHM_NEW))
        self.write("indent.txt", "".join(f"{line}\n" for line in INDENT_NEW))
        self.write("café.txt", "two\n")
        for index, name in enumerate(("one", "two", "three")):
            (self.repository / "src" / f"{name}.txt").unlink()
            self.write(f"dst/moved-{index}.md", "".join(f"{name} line {number}\n" for number in range(29)) + "changed\n")
        rework = self.commit("test: rework the fixtures, café")
        blob = self.object_id("hash-object", "-w", "--stdin", data=b"other\n")
        tree = self.object_id("mktree", data=f"100644 blob {blob}\tother.txt\n".encode())
        root = self.object_id("commit-tree", tree, "-m", "chore: other root")
        run_git(self.repository, "merge", "-q", "--allow-unrelated-histories", "-m", "Merge other root", root)
        merge = run_git(self.repository, "rev-parse", "HEAD").stdout.strip()
        commits = (self.change, deep, added, notes, fixtures, rework, root, merge)
        expected = {commit[:12]: self.show(commit, *(["--cc"] if commit == merge else [])) for commit in commits}
        whole = self.git_bytes("diff", *PATCH_OPTIONS, "--stat", "--patch", self.base, merge)
        self.assertIn(f" {long_path} ".encode(), expected[deep[:12]])
        self.assertIn(b"+Subproject commit " + b"1" * 40, expected[deep[:12]])
        self.assertIn(b"diff --git a/other.txt b/other.txt\n", expected[root[:12]])
        self.assertEqual(expected[notes[:12]].count(b"\n@@ "), 2)
        self.assertEqual(expected[rework[:12]].count(b"\nrename from src/"), 3)
        self.assertIn(b'"a/caf\\303\\251.txt"', expected[rework[:12]])
        self.assertIn("café".encode(), expected[rework[:12]])
        self.assertIn(b"new file mode 100644\nindex ", expected[rework[:12]].split(b"copy-target.txt", 1)[1])
        clean = self.brief("--output", str(self.directory / "clean.md"))
        self.assertEqual(clean.returncode, 0, clean.stderr)
        scope = (self.directory / "clean.md").read_text(encoding="utf-8").split("## Patches")[0]
        (self.repository / ".git" / "info").mkdir(exist_ok=True)
        (self.repository / ".git" / "info" / "attributes").write_bytes(b"*.md diff=upper\n")
        order = self.directory / "order"
        order.write_bytes(b"module\nother.txt\n")
        attributes = self.directory / "attributes"
        attributes.write_bytes(b"* -diff\n")
        mailmap = self.directory / "mailmap"
        mailmap.write_bytes(b"Other Name <other@example.invalid> <fixture@example.invalid>\n")
        for key, value in (
            ("diff.relative", "true"),
            ("diff.noprefix", "true"),
            ("diff.mnemonicPrefix", "true"),
            ("diff.external", "no-such-diff-tool"),
            ("diff.upper.textconv", "no-such-textconv"),
            ("color.ui", "always"),
            ("diff.renames", "false"),
            ("diff.orderFile", str(order)),
            ("log.showSignature", "true"),
            ("diff.suppressBlankEmpty", "true"),
            ("diff.context", "0"),
            ("diff.interHunkContext", "10"),
            ("diff.ignoreSubmodules", "all"),
            ("diff.submodule", "log"),
            ("diff.statNameWidth", "10"),
            ("diff.statGraphWidth", "5"),
            ("log.decorate", "full"),
            ("log.showRoot", "false"),
            ("log.date", "relative"),
            ("log.abbrevCommit", "true"),
            ("core.abbrev", "12"),
            ("diff.algorithm", "patience"),
            ("diff.indentHeuristic", "false"),
            ("diff.renameLimit", "1"),
            ("core.quotePath", "false"),
            ("i18n.logOutputEncoding", "ISO-8859-1"),
            ("log.mailmap", "true"),
            ("mailmap.file", str(mailmap)),
            ("core.attributesFile", str(attributes)),
            ("diff.srcPrefix", "old/"),
            ("diff.dstPrefix", "new/"),
            ("core.bigFileThreshold", "1"),
            ("diff.default.xfuncname", "^[0-9].*"),
        ):
            run_git(self.repository, "config", key, value)
        output = self.directory / "brief.md"
        completed = self.brief("--output", str(output), cwd=self.repository / "scripts")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["patchesLeftOut"], [])
        written = {Path(path).name: Path(path).read_bytes() for path in self.written(completed)}
        self.assertEqual(written["whole-change.patch"], whole)
        self.assertEqual({name[3:15]: content for name, content in written.items() if name != "whole-change.patch"}, expected)
        text = output.read_text(encoding="utf-8")
        self.assertEqual(text.split("## Patches")[0], scope)
        self.assertIn("The range changes these bundle files: `docs/guide.md`.", text)
        for line in ('M: "docs/guide.md"', 'A: "module"', 'A: "other.txt"', f'A: "{long_path}"', 'R096: "src/one.txt" -> "dst/moved-0.md"', 'M: "café.txt"', f"`{rework}` test: rework the fixtures, café\n"):
            self.assertIn(line, text)
        run_git(self.repository, "config", "diff.orderFile", str(self.directory / "missing"))
        run_git(self.repository, "config", "diff.renames", "copies")
        again = self.brief("--output", str(self.directory / "again.md"), cwd=self.repository / "scripts")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual({Path(path).name: Path(path).read_bytes() for path in self.written(again, "again")}, written)
        self.assertEqual((self.directory / "again.md").read_text(encoding="utf-8").split("## Patches")[0], scope)


if __name__ == "__main__":
    unittest.main()
