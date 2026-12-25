from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import projection_schedule
import publish_repository_projection

TARGET = "wbl-org/agent-context-main"
WORKFLOW = "publish-derived-repositories.yml"
RUNS = f"actions/workflows/{WORKFLOW}/runs?branch=main&status=success&per_page=1"
HEAD = "a" * 40
OTHER = "b" * 40


class FakeApi:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def get(self, endpoint):
        self.calls.append(endpoint)
        return self.responses[endpoint]


COMMITS = "commits?sha=main&per_page=100&page={}"
PUBLISHER = publish_repository_projection._git_environment()
PROJECTION_COMMITTER = (PUBLISHER["GIT_COMMITTER_NAME"], PUBLISHER["GIT_COMMITTER_EMAIL"])


def listed(message, committer=PROJECTION_COMMITTER, parents=1, date="2026-12-24T10:00:00Z"):
    return {"parents": [{}] * parents, "commit": {"message": message, "committer": {"name": committer[0], "email": committer[1], "date": date}}}


def foreign(message="Merge pull request #1\n", date="2026-12-24T10:00:00Z"):
    return listed(message, committer=("GitHub", "noreply@github.com"), parents=2, date=date)


def target_list(*commits):
    pages = [list(commits[start:start + 100]) for start in range(0, len(commits), 100)] or [[]]
    return FakeApi({COMMITS.format(number): page for number, page in enumerate(pages, 1)})


def target_with(message):
    return target_list(listed(message))


def recorded(sha, profile="public"):
    return f"Project\n\nProjection-Source: {sha}\nProjection-Profile: {profile}\n"


def source_with(*heads, started="2026-12-24T09:00:00Z"):
    return FakeApi({RUNS: {"workflow_runs": [{"head_sha": head, "run_started_at": started} for head in heads]}})


class GateTests(unittest.TestCase):
    def decide(self, target, source):
        return projection_schedule.gate(target, source, source_sha=HEAD, profile="public", workflow=WORKFLOW)

    def test_skips_when_the_target_already_records_the_source(self):
        source = source_with()
        answer = self.decide(target_with(recorded(HEAD)), source)
        self.assertEqual(answer["publish"], False)
        self.assertEqual(answer["last"], HEAD)
        self.assertEqual(source.calls, [])

    def test_reads_the_message_as_the_api_returns_it_without_a_final_newline(self):
        source = source_with()
        answer = self.decide(target_with(recorded(HEAD).rstrip("\n")), source)
        self.assertEqual(answer["publish"], False)
        self.assertEqual(answer["last"], HEAD)
        self.assertEqual(source.calls, [])

    def test_skips_when_the_last_successful_run_checked_the_source(self):
        answer = self.decide(target_with(recorded(OTHER)), source_with(HEAD))
        self.assertEqual(answer["publish"], False)
        self.assertEqual(answer["last"], OTHER)

    def test_publishes_when_main_changed_since_the_last_publication(self):
        answer = self.decide(target_with(recorded(OTHER)), source_with(OTHER))
        self.assertEqual(answer["publish"], True)
        self.assertEqual(answer["last"], OTHER)

    def test_publishes_when_no_run_succeeded_and_the_target_records_nothing(self):
        answer = self.decide(target_with("Initial commit\n"), source_with())
        self.assertEqual(answer["publish"], True)
        self.assertEqual(answer["last"], "")

    def test_a_projection_of_another_profile_records_no_source(self):
        answer = self.decide(target_with(recorded(HEAD, "company-internal")), source_with())
        self.assertEqual(answer["publish"], True)
        self.assertEqual(answer["last"], "")

    def test_a_foreign_head_reports_the_newest_projection_below_it(self):
        target = target_list(foreign(), listed(recorded(OTHER)), listed(recorded("c" * 40)))
        answer = self.decide(target, source_with())
        self.assertEqual(answer, {"publish": True, "reason": "main changed since the last publication", "last": OTHER})

    def test_a_foreign_head_recording_the_source_is_not_a_projection(self):
        answer = self.decide(target_list(foreign(recorded(HEAD)), listed(recorded(OTHER))), source_with())
        self.assertEqual(answer["publish"], True)
        self.assertEqual(answer["last"], OTHER)

    def test_a_foreign_head_newer_than_the_last_successful_run_is_published(self):
        target = target_list(foreign(date="2026-12-24T10:00:00Z"), listed(recorded(HEAD)))
        answer = self.decide(target, source_with(HEAD, started="2026-12-24T09:00:00Z"))
        self.assertEqual(answer["publish"], True)
        self.assertEqual(answer["last"], HEAD)

    def test_a_foreign_head_older_than_the_last_successful_run_is_skipped(self):
        target = target_list(foreign(date="2026-12-24T08:00:00Z"), listed(recorded(OTHER)))
        answer = self.decide(target, source_with(HEAD, started="2026-12-24T09:00:00Z"))
        self.assertEqual(answer["publish"], False)
        self.assertEqual(answer["last"], OTHER)

    def test_the_newest_projection_is_found_on_a_later_page(self):
        target = target_list(*[foreign() for _ in range(100)], listed(recorded(OTHER)))
        self.assertEqual(self.decide(target, source_with())["last"], OTHER)
        self.assertEqual(target.calls, [COMMITS.format(1), COMMITS.format(2)])

    def test_the_lookup_fails_after_its_page_bound(self):
        commits = [foreign() for _ in range(100 * projection_schedule.LAST_SOURCE_PAGES)] + [listed(recorded(OTHER))]
        target = target_list(*commits)
        with self.assertRaises(projection_schedule.PublicationError):
            self.decide(target, source_with())
        self.assertEqual(len(target.calls), projection_schedule.LAST_SOURCE_PAGES)

    def test_a_one_parent_manual_commit_at_the_head_is_foreign(self):
        manual = listed(recorded(HEAD), committer=("Someone", "someone@users.noreply.github.com"))
        answer = self.decide(target_list(manual, listed(recorded(OTHER))), source_with())
        self.assertEqual((answer["publish"], answer["last"]), (True, OTHER))

    def test_a_publisher_merge_commit_at_the_head_is_foreign(self):
        answer = self.decide(target_list(listed(recorded(HEAD), parents=2), listed(recorded(OTHER))), source_with())
        self.assertEqual((answer["publish"], answer["last"]), (True, OTHER))

    def test_a_foreign_head_committed_when_the_last_run_started_is_published(self):
        target = target_list(foreign(date="2026-12-24T09:00:00Z"), listed(recorded(OTHER)))
        answer = self.decide(target, source_with(HEAD, started="2026-12-24T09:00:00Z"))
        self.assertEqual(answer["publish"], True)

    def test_a_projection_of_another_profile_at_the_head_is_foreign(self):
        target = target_list(listed(recorded(HEAD, "company-internal")), listed(recorded(OTHER)))
        answer = self.decide(target, source_with())
        self.assertEqual((answer["publish"], answer["last"]), (True, OTHER))

    def test_main_fails_closed_when_no_projection_is_within_the_bound(self):
        commits = [foreign() for _ in range(100 * projection_schedule.LAST_SOURCE_PAGES)]
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            status = projection_schedule.main(
                ["gate", "--source-sha", HEAD, "--target-repository", TARGET, "--profile", "public", "--workflow", WORKFLOW],
                target=target_list(*commits),
                source=source_with(),
            )
        self.assertEqual(status, 2)

    def test_main_writes_step_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                status = projection_schedule.main(
                    ["gate", "--source-sha", HEAD, "--target-repository", TARGET, "--profile", "public", "--workflow", WORKFLOW, "--github-output", os.fspath(output)],
                    target=target_with(recorded(HEAD)),
                    source=source_with(),
                )
            self.assertEqual(status, 0)
            self.assertIn("publish=false", output.read_text(encoding="utf-8"))

    def test_main_fails_closed_on_an_unexpected_response(self):
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            status = projection_schedule.main(
                ["gate", "--source-sha", HEAD, "--target-repository", TARGET, "--profile", "public", "--workflow", WORKFLOW],
                target=FakeApi({COMMITS.format(1): [{}]}),
                source=source_with(),
            )
        self.assertEqual(status, 2)

    def test_refuses_an_abbreviated_source(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            projection_schedule.build_parser().parse_args(
                ["gate", "--source-sha", "abc123", "--target-repository", TARGET, "--profile", "public", "--workflow", WORKFLOW]
            )


class PlanTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="projection-schedule-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")

    def git(self, *arguments):
        return subprocess.run(["git", "-C", os.fspath(self.root), *arguments], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, name):
        self.git("commit", "-q", "--allow-empty", "-m", name)
        return self.git("rev-parse", "HEAD")

    def plan(self, source, last):
        return projection_schedule.plan(self.root, source_sha=source, last=last, profile="public")

    def test_release_commits_after_the_last_source_end_their_own_chain(self):
        last = self.commit("base")
        self.commit("one")
        first = self.commit("release one")
        self.git("tag", "v1.0.0")
        second = self.commit("release two")
        self.git("tag", "-a", "v1.1.0", "-m", "v1.1.0")
        self.git("tag", "not-a-release")
        head = self.commit("head")
        self.assertEqual(self.plan(head, last), {"sources": f"{first} {second} {head}", "tags": "v1.0.0 v1.1.0", "held": ""})

    def test_a_tagged_head_is_listed_once(self):
        last = self.commit("base")
        head = self.commit("release")
        self.git("tag", "v2.0.0")
        self.assertEqual(self.plan(head, last), {"sources": head, "tags": "v2.0.0", "held": ""})

    def test_releases_at_or_before_the_last_source_are_not_published_again(self):
        self.commit("old release")
        self.git("tag", "v1.0.0")
        last = self.commit("base")
        self.git("tag", "v1.1.0")
        head = self.commit("head")
        self.assertEqual(self.plan(head, last), {"sources": head, "tags": "", "held": ""})

    def test_a_release_behind_a_foreign_target_head_is_published_and_mirrored(self):
        last = self.commit("base")
        release = self.commit("release")
        self.git("tag", "v3.0.0")
        head = self.commit("head")
        target = target_list(foreign(), listed(recorded(last)))
        answer = projection_schedule.gate(target, source_with(), source_sha=head, profile="public", workflow=WORKFLOW)
        self.assertEqual(self.plan(head, answer["last"]), {"sources": f"{release} {head}", "tags": "v3.0.0", "held": ""})

    def test_without_a_recorded_source_only_main_is_published(self):
        self.commit("release")
        self.git("tag", "v1.0.0")
        head = self.commit("head")
        self.assertEqual(self.plan(head, ""), {"sources": head, "tags": "", "held": ""})

    def merge_branch(self, name, commits):
        self.git("checkout", "-q", "-b", name)
        for index in range(commits):
            self.commit(f"{name} {index}")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", f"merge {name}", name)
        return self.git("rev-parse", "HEAD")

    def test_a_long_history_is_cut_at_first_parent_commits(self):
        last = self.commit("base")
        first = self.merge_branch("one", 2)
        second = self.merge_branch("two", 2)
        third = self.merge_branch("three", 2)
        head = self.commit("head")
        self.assertEqual(self.plan(head, last)["sources"], head)
        cut = projection_schedule.plan(self.root, source_sha=head, last=last, profile="public", max_replay=6)
        self.assertEqual(cut, {"sources": f"{second} {head}", "tags": "", "held": ""})
        cut = projection_schedule.plan(self.root, source_sha=head, last=last, profile="public", max_replay=1)
        self.assertEqual(cut["sources"], f"{first} {second} {third} {head}")

    def test_a_release_restarts_the_replay_count(self):
        last = self.commit("base")
        release = self.merge_branch("one", 2)
        self.git("tag", "v1.0.0")
        self.merge_branch("two", 2)
        head = self.commit("head")
        cut = projection_schedule.plan(self.root, source_sha=head, last=last, profile="public", max_replay=5)
        self.assertEqual(cut, {"sources": f"{release} {head}", "tags": "v1.0.0", "held": ""})

    def write_rule(self, name, text):
        path = self.root / ".agents" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", f"rules {name}")
        return self.git("rev-parse", "HEAD")

    def test_a_commit_with_other_publication_rules_never_ends_a_chain(self):
        last = self.write_rule("public-denylist.txt", "first\n")
        release = self.commit("release")
        self.git("tag", "v1.0.0")
        self.commit("after release")
        self.write_rule("public-denylist.txt", "first\nsecond\n")
        head = self.commit("head")
        self.assertEqual(self.plan(head, last), {"sources": head, "tags": "", "held": "v1.0.0"})
        cut = projection_schedule.plan(self.root, source_sha=head, last=last, profile="public", max_replay=1)
        self.assertNotIn(release, cut["sources"].split())
        self.assertEqual(cut["held"], "v1.0.0")
        for name in ("public-paths.txt", "public-author-emails.txt"):
            with self.subTest(rule=name):
                base = self.commit(f"base {name}")
                tagged = self.commit(f"release {name}")
                self.git("tag", f"v2.0.{len(name)}")
                self.write_rule(name, "changed\n")
                tip = self.commit(f"tip {name}")
                planned = self.plan(tip, base)
                self.assertNotIn(tagged, planned["sources"].split())
                self.assertEqual(planned["held"], f"v2.0.{len(name)}")

    def test_a_commit_with_the_same_publication_rules_still_ends_a_chain(self):
        last = self.write_rule("public-denylist.txt", "first\n")
        release = self.commit("release")
        self.git("tag", "v1.0.0")
        head = self.commit("head")
        self.assertEqual(self.plan(head, last), {"sources": f"{release} {head}", "tags": "v1.0.0", "held": ""})

    def test_a_last_source_off_the_main_history_publishes_only_main(self):
        self.commit("base")
        self.git("checkout", "-q", "-b", "side")
        last = self.commit("side")
        self.git("checkout", "-q", "main")
        self.commit("release")
        self.git("tag", "v1.0.0")
        head = self.commit("head")
        self.assertEqual(self.plan(head, last), {"sources": head, "tags": "", "held": ""})


if __name__ == "__main__":
    unittest.main()
