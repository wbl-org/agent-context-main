from __future__ import annotations

import codecs
import json
import re
import sys
import tempfile
from pathlib import Path
from unittest import mock
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]


publication_tests = sys.modules.get("test_repository_projection_publication") or load_module(
    "test_repository_projection_publication",
    ROOT / "scripts" / "tests" / "test_repository_projection_publication.py",
)
repository_projection = publication_tests.repository_projection

PUBLIC_TARGET = "wbl-org/agent-context-main"
ADA = ("Ada Author", "ada@example.invalid", "1700000000 +0200")
BOB = ("Bob Builder", "bob@example.invalid", "1700000150 +0000")
NORA = ("Nora Noreply", "7+nora@users.noreply.github.com", "1700000250 +0100")
COMPANY = "AcmeCorp"
PRODUCT = "WidgetPro"
PERSON = "JaneDoe"
TICKET = "TKT-123"


class PublicProjectionTests(publication_tests.GitRepositoryFixture):
    def publish_public(self, source: Path, source_sha: str, target: Path):
        return repository_projection.publish_projection(
            source_root=source,
            source_sha=source_sha,
            target_repository=target,
            target_name=PUBLIC_TARGET,
            profile="public",
            max_attempts=4,
        )

    def create_empty_target(self, root: Path) -> Path:
        bare = root / "empty-target.git"
        bare.mkdir()
        self.run_git(bare, "init", "--quiet", "--bare", "--initial-branch=main")
        return bare

    def test_the_canonical_target_publishes_with_the_public_profile(self):
        self.assertEqual(repository_projection.PUBLICATION_TARGETS[PUBLIC_TARGET], "public")
        self.assertEqual(
            repository_projection.PROFILE_AUTHOR_EMAIL_FILES["public"],
            ".agents/public-author-emails.txt",
        )

    def test_repository_extensions_are_private_even_without_denylisted_terms(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _ = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            private_paths = {
                ".agents/repository/Example/manifest.yaml": "version: 1\nskills: []\n",
                ".agents/skills/repositories/example__app/scoped-helper/SKILL.md": "a clean skill\n",
                ".agents/skills/repositories/example__app/scoped-helper/references/guide.md": "a clean guide\n",
            }
            core_path = ".agents/skills/tidy/SKILL.md"
            self.write_files(
                source,
                {
                    **private_paths,
                    core_path: "a clean skill\n",
                    ".agents/routing.json": json.dumps(
                        {"skillEfforts": {"tidy": "low", "scoped-helper": "low"}}
                    ),
                },
            )
            source_sha = self.commit_all(source, "add repository extension")
            result = self.publish_public(source, source_sha, target)

            paths = set(self.target_paths(target))
            self.assertEqual(paths, set(result.included_paths))
            self.assertIn(core_path, paths)
            self.assertTrue(set(private_paths).issubset(result.excluded_paths))
            self.assertTrue(set(private_paths).isdisjoint(paths))
            self.assertEqual(
                json.loads(self.target_text(target, ".agents/routing.json")),
                {"skillEfforts": {"tidy": "low"}},
            )

    def test_incremental_publication_withdraws_previously_published_repository_extensions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _ = self.create_source_repository(root)
            target = self.create_empty_target(root)
            rules_path = ".agents/public-paths.txt"
            exclusion = ".agents/skills/repositories/**"
            current_rules = (source / rules_path).read_text(encoding="utf-8")
            self.assertIn(exclusion, current_rules.splitlines())
            previous_rules = "\n".join(
                line for line in current_rules.splitlines() if line != exclusion
            ) + "\n"
            scoped = ".agents/skills/repositories/example__app/scoped-helper/SKILL.md"
            core = ".agents/skills/tidy/SKILL.md"
            routing = ".agents/routing.json"
            original_routing = {"skillEfforts": {"tidy": "low", "scoped-helper": "low"}}
            self.write_files(
                source,
                {
                    rules_path: previous_rules,
                    scoped: "a clean scoped skill\n",
                    core: "a clean general skill\n",
                    routing: json.dumps(original_routing),
                },
            )
            first_sha = self.commit_all(source, "add repository extension under previous rules")
            first = self.publish_public(source, first_sha, target)
            self.assertIn(scoped, self.target_paths(target))
            self.assertIn(core, self.target_paths(target))
            self.assertEqual(json.loads(self.target_text(target, routing)), original_routing)

            public_path = "public.txt"
            self.write_files(
                source,
                {
                    scoped: "updated scoped skill\n",
                    public_path: "intermediate public content\n",
                },
            )
            intermediate_sha = self.commit_all(source, "update scoped and public content")
            self.write_files(
                source,
                {rules_path: current_rules, public_path: "final public content\n"},
            )
            second_sha = self.commit_all(source, "exclude repository extensions")
            second = self.publish_public(source, second_sha, target)

            self.assertEqual(second.status, "published")
            self.assertEqual(second.projected_sources, (intermediate_sha, second_sha))
            projected_commits = self.run_git(
                target, "rev-list", "--reverse", f"{first.target_head}..{second.target_head}"
            ).stdout.split()
            self.assertEqual(len(projected_commits), 2)
            for commit, public_content in zip(
                projected_commits,
                ("intermediate public content\n", "final public content\n"),
            ):
                with self.subTest(commit=commit):
                    paths = self.run_git(target, "ls-tree", "-r", "--name-only", commit).stdout.split()
                    self.assertNotIn(scoped, paths)
                    self.assertIn(core, paths)
                    self.assertEqual(
                        json.loads(self.run_git(target, "show", f"{commit}:{routing}").stdout),
                        {"skillEfforts": {"tidy": "low"}},
                    )
                    self.assertEqual(
                        self.run_git(target, "show", f"{commit}:{public_path}").stdout,
                        public_content,
                    )
            self.assertEqual(second.parent_sha, first.target_head)
            self.assertEqual(second.rescued_refs, ())
            self.assertEqual(self.target_tree(target), second.tree_sha)
            self.assertEqual(set(self.target_paths(target)), set(second.included_paths))
            self.assertIn(scoped, second.excluded_paths)
            self.assertNotIn(scoped, self.target_paths(target))
            self.assertIn(core, self.target_paths(target))
            self.assertEqual(
                json.loads(self.target_text(target, routing)),
                {"skillEfforts": {"tidy": "low"}},
            )
            self.assertIn(
                scoped,
                self.run_git(target, "ls-tree", "-r", "--name-only", first.target_head).stdout.split(),
            )

    def test_content_exclusion_drops_denied_files_and_whole_units_and_keeps_clean_ones(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _ = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            self.write_files(
                source,
                {
                    "docs/clean.md": "nothing sensitive here\n",
                    "docs/leak.md": f"Mentions {COMPANY.upper()} in its text\n",
                    f"docs/{PRODUCT}-notes.md": "a clean body under a denied name\n",
                    ".agents/skills/leaky/SKILL.md": "a clean skill entry\n",
                    ".agents/skills/leaky/references/guide.md": f"written by {PERSON}\n",
                    ".agents/skills/tidy/SKILL.md": "a clean skill\n",
                    ".agents/skills/tidy/references/guide.md": "a clean reference\n",
                    "claude-mods/leaky-mod/README.md": "clean mod readme\n",
                    "claude-mods/leaky-mod/src/main.js": f"// ticket {TICKET}\n",
                },
            )
            source_sha = self.commit_all(source, "add mixed content")

            result = self.publish_public(source, source_sha, target)

            paths = set(self.target_paths(target))
            self.assertEqual(result.status, "published")
            self.assertEqual(paths, set(result.included_paths))
            self.assertLessEqual(
                {
                    "docs/clean.md",
                    ".agents/skills/tidy/SKILL.md",
                    ".agents/skills/tidy/references/guide.md",
                    "public.txt",
                    "README.md",
                },
                paths,
            )
            for dropped in (
                "docs/leak.md",
                f"docs/{PRODUCT}-notes.md",
                ".agents/skills/leaky/SKILL.md",
                ".agents/skills/leaky/references/guide.md",
                "claude-mods/leaky-mod/README.md",
                "claude-mods/leaky-mod/src/main.js",
            ):
                with self.subTest(dropped=dropped):
                    self.assertNotIn(dropped, paths)
                    self.assertIn(dropped, result.excluded_paths)

    def test_content_exclusion_reads_utf_16_and_utf_32_text(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _ = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            files = {
                "docs/wide-leak.md": codecs.BOM_UTF16_LE + f"Mentions {COMPANY} here\r\n".encode("utf-16-le"),
                "docs/wide-be-leak.md": f"Mentions {COMPANY} here\n".encode("utf-16-be"),
                "docs/utf-32-le-leak.md": codecs.BOM_UTF32_LE + f"Mentions {COMPANY} here\n".encode("utf-32-le"),
                "docs/utf-32-be-leak.md": codecs.BOM_UTF32_BE + f"Mentions {COMPANY} here\n".encode("utf-32-be"),
                "docs/wide-clean.md": codecs.BOM_UTF16_LE + "nothing sensitive here\r\n".encode("utf-16-le"),
            }
            for path, data in files.items():
                (source / path).parent.mkdir(parents=True, exist_ok=True)
                (source / path).write_bytes(data)
            source_sha = self.commit_all(source, "add wide text")

            result = self.publish_public(source, source_sha, target)

            paths = set(self.target_paths(target))
            self.assertEqual(result.status, "published")
            self.assertIn("docs/wide-clean.md", paths)
            for dropped in ("docs/wide-leak.md", "docs/wide-be-leak.md", "docs/utf-32-le-leak.md", "docs/utf-32-be-leak.md"):
                with self.subTest(dropped=dropped):
                    self.assertNotIn(dropped, paths)
                    self.assertIn(dropped, result.excluded_paths)

    def test_a_denied_file_withholds_its_unit_under_any_case_variant_built_from_blobs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _ = self.create_source_repository(root)
            blob_file = root / "blob.txt"

            def blob(text: str) -> str:
                blob_file.write_text(text, encoding="utf-8")
                return self.run_git(source, "hash-object", "-w", str(blob_file)).stdout.strip()

            clean, leak = blob("a clean file\n"), blob(f"written by {PERSON}\n")
            entries = tuple(
                repository_projection.GitTreeEntry("100644", object_id, path)
                for path, object_id in (
                    (".agents/Skills/Leaky/SKILL.md", clean),
                    (".agents/skills/leaky/references/guide.md", leak),
                    (".agents/skills/tidy/SKILL.md", clean),
                    ("Claude-Mods/Mod/README.md", clean),
                    ("claude-mods/mod/src/main.js", leak),
                )
            )
            snapshot = repository_projection.ProjectionSnapshot(
                source_sha="0" * 40,
                entries=entries,
                included_paths=tuple(entry.path for entry in entries),
                excluded_paths=(),
            )

            filtered = repository_projection._apply_content_exclusions(
                source, snapshot, (re.compile(re.escape(PERSON), re.IGNORECASE),)
            )

            self.assertEqual((".agents/skills/tidy/SKILL.md",), filtered.included_paths)
            self.assertEqual(
                sorted(entry.path for entry in entries if entry.path != ".agents/skills/tidy/SKILL.md"),
                list(filtered.excluded_paths),
            )
            self.assertEqual(
                frozenset({"leaky"}), repository_projection._withheld_skill_names(filtered)
            )

    def target_text(self, target: Path, path: str) -> str:
        return self.run_git(target, "show", f"refs/heads/main:{path}").stdout

    def test_registries_are_published_without_entries_for_denied_terms_or_withheld_skills(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _ = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            company_skill = f"{COMPANY.lower()}-app-map"
            self.write_files(
                source,
                {
                    ".agents/skills/leaky/SKILL.md": "a clean skill entry\n",
                    ".agents/skills/leaky/references/guide.md": f"written by {PERSON}\n",
                    ".agents/skills/tidy/SKILL.md": "a clean skill\n",
                    ".agents/routing.json": json.dumps(
                        {
                            "schemaVersion": 1,
                            "routes": [
                                {"id": "tidy", "ownerSkill": "tidy", "intent": ["hand off to leaky later"]},
                                {"id": "leaky", "ownerSkill": "leaky", "intent": ["clean intent"]},
                                {"id": "company", "ownerSkill": "tidy", "intent": [f"{COMPANY} pages"]},
                            ],
                            "skillEfforts": {"tidy": "low", "leaky": "high", "Leaky": "high", company_skill: "low"},
                        }
                    ),
                    ".agents/manifest.yaml": (
                        "schemaVersion: 1\n"
                        "skills:\n"
                        "  - name: tidy\n"
                        "    path: .agents/skills/tidy\n"
                        "    status: mirrored\n"
                        "\n"
                        "  - name: leaky\n"
                        "    path: .agents/skills/leaky\n"
                        "    status: mirrored\n"
                        f"  - name: {company_skill}\n"
                        "    path: .agents/skills/repositories/x\n"
                    ),
                    ".agents/permissions.json": json.dumps(
                        {
                            "defaultProfile": "ask",
                            "assignments": [{"windowsUser": PERSON.lower(), "profile": "trusted"}],
                            "protectedRepositories": [
                                {"repository": f"{COMPANY}/app", "classes": ["merge-base-branch"]},
                                {"repository": "example-org/app", "classes": ["merge-base-branch"]},
                            ],
                        }
                    ),
                },
            )
            source_sha = self.commit_all(source, "add registries")

            result = self.publish_public(source, source_sha, target)

            routing = json.loads(self.target_text(target, ".agents/routing.json"))
            manifest = self.target_text(target, ".agents/manifest.yaml")
            permissions = json.loads(self.target_text(target, ".agents/permissions.json"))
            self.assertEqual([route["id"] for route in routing["routes"]], ["tidy"])
            self.assertEqual(routing["routes"][0]["intent"], ["hand off to leaky later"])
            self.assertEqual(routing["skillEfforts"], {"tidy": "low"})
            self.assertEqual(
                manifest,
                "schemaVersion: 1\nskills:\n  - name: tidy\n    path: .agents/skills/tidy\n"
                "    status: mirrored\n\n",
            )
            self.assertEqual(permissions["assignments"], [])
            self.assertEqual(
                permissions["protectedRepositories"],
                [{"repository": "example-org/app", "classes": ["merge-base-branch"]}],
            )
            self.assertEqual(
                set(result.rewritten_paths),
                {".agents/routing.json", ".agents/manifest.yaml", ".agents/permissions.json"},
            )
            self.assertNotIn(".agents/skills/leaky/SKILL.md", self.target_paths(target))

    def test_a_registry_that_still_matches_after_pruning_is_withheld(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _ = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            self.write_files(
                source,
                {".agents/manifest.yaml": f"# owned by {COMPANY}\nskills:\n  - name: tidy\n"},
            )
            source_sha = self.commit_all(source, "add a leaking manifest")

            result = self.publish_public(source, source_sha, target)

            self.assertNotIn(".agents/manifest.yaml", self.target_paths(target))
            self.assertIn(".agents/manifest.yaml", result.excluded_paths)
            self.assertEqual(result.rewritten_paths, ())

    def test_yaml_pruning_judges_inner_items_before_their_parent(self):
        drops = lambda value: value == "gone"  # noqa: E731
        text = "items:\n  - name: keep\n    children:\n      - gone\n      - stay\n  - name: gone\n"

        self.assertEqual(
            repository_projection._prune_yaml_list_items(text, drops),
            "items:\n  - name: keep\n    children:\n      - stay\n",
        )

    def projection_message(self, body: str, source_sha: str) -> str:
        return f"{body}\n\nProjection-Source: {source_sha}\nProjection-Profile: public\n"

    def test_publication_replays_each_source_commit_with_public_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, first_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            first = self.publish_public(source, first_sha, target)
            publisher = repository_projection._git_environment()
            publisher_email = publisher["GIT_COMMITTER_EMAIL"]

            self.write_files(
                source,
                {
                    "public.txt": "second public content\n",
                    ".agents/public-author-emails.txt": (
                        "# test map\nADA@example.invalid 1+ada@users.noreply.github.com\n"
                    ),
                },
            )
            mapped_sha = self.commit_as(
                source, "feat: first change\n", author=ADA, committer_date="1700000100 -0500"
            )
            self.write_files(source, {"README.md": "third readme\n"})
            unmapped_sha = self.commit_as(
                source, "fix: second change\n", author=BOB, committer_date="1700000200 +0000"
            )
            self.write_files(source, {"public.txt": "fourth public content\n"})
            denied_sha = self.commit_as(
                source,
                f"fix: handle {COMPANY} tickets\n\nCo-authored-by: Bob <bob@example.invalid>\n",
                author=NORA,
                committer_date="1700000300 +0000",
            )

            result = self.publish_public(source, denied_sha, target)

            self.assertEqual(result.status, "published")
            self.assertEqual(result.projected_sources, (mapped_sha, unmapped_sha, denied_sha))
            commits = self.run_git(
                target, "rev-list", "--reverse", f"{first.target_head}..refs/heads/main"
            ).stdout.split()
            self.assertEqual(len(commits), 3)
            mapped, unmapped, denied = (self.commit_metadata(target, sha) for sha in commits)
            self.assertEqual(mapped["parents"], [first.target_head])
            self.assertEqual(
                mapped["author"],
                ("Ada Author", "1+ada@users.noreply.github.com", "1700000000 +0200"),
            )
            self.assertEqual(
                mapped["committer"],
                (publisher["GIT_COMMITTER_NAME"], publisher_email, "1700000100 -0500"),
            )
            self.assertEqual(
                mapped["message"], self.projection_message("feat: first change", mapped_sha)
            )
            self.assertEqual(unmapped["author"][:2], ("Bob Builder", publisher_email))
            self.assertEqual(
                unmapped["message"], self.projection_message("fix: second change", unmapped_sha)
            )
            self.assertEqual(denied["author"][:2], NORA[:2])
            self.assertEqual(
                denied["message"],
                self.projection_message(
                    f"chore(projection): publish public from {denied_sha}", denied_sha
                ),
            )
            self.assertEqual(self.target_tree(target), result.tree_sha)
            raw_commit = self.run_git(target, "cat-file", "commit", commits[-1]).stdout
            for leaked in (COMPANY, "bob@example.invalid"):
                with self.subTest(leaked=leaked):
                    self.assertNotIn(leaked, raw_commit)

    def test_replayed_trees_drop_denied_files_and_skip_denied_only_commits(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, first_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            first = self.publish_public(source, first_sha, target)

            self.write_files(source, {"docs/leak.md": f"Mentions {COMPANY} in its text\n"})
            denied_only_sha = self.commit_all(source, "docs: add notes")
            self.write_files(source, {"docs/clean.md": "nothing sensitive here\n"})
            clean_sha = self.commit_all(source, "docs: add clean notes")
            self.run_git(source, "rm", "--quiet", "docs/leak.md")
            self.write_files(source, {"README.md": "changed readme\n"})
            last_sha = self.commit_all(source, "docs: drop the notes")

            result = self.publish_public(source, last_sha, target)

            self.assertEqual(result.projected_sources, (clean_sha, last_sha))
            self.assertNotIn(denied_only_sha, result.projected_sources)
            clean_commit = self.run_git(
                target, "rev-list", "--reverse", f"{first.target_head}..refs/heads/main"
            ).stdout.split()[0]
            clean_paths = self.run_git(
                target, "ls-tree", "-r", "--name-only", clean_commit
            ).stdout.split()
            self.assertIn("docs/clean.md", clean_paths)
            self.assertNotIn("docs/leak.md", clean_paths)
            self.assertEqual(self.target_tree(target), result.tree_sha)

    def test_a_target_without_a_branch_gets_a_root_commit_then_fast_forwards_without_rescue(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, first_sha = self.create_source_repository(root)
            target = self.create_empty_target(root)

            first = self.publish_public(source, first_sha, target)

            first_head = self.commit_metadata(target, first.target_head)
            self.assertEqual(first.status, "published")
            self.assertIsNone(first.parent_sha)
            self.assertEqual(first.rescued_refs, ())
            self.assertEqual(first_head["parents"], [])
            self.assertEqual(first_head["message"], self.projection_message("source snapshot", first_sha))
            self.assertEqual(self.rescue_refs(target), {})

            self.write_files(source, {"public.txt": "changed public content\n"})
            second_sha = self.commit_all(source, "change public content")
            second = self.publish_public(source, second_sha, target)

            second_head = self.commit_metadata(target, second.target_head)
            self.assertEqual(second.status, "published")
            self.assertEqual(second.parent_sha, first.target_head)
            self.assertEqual(second.rescued_refs, ())
            self.assertEqual(second_head["parents"], [first.target_head])
            self.assertEqual(self.target_tree(target), second.tree_sha)
            self.assertEqual(self.rescue_refs(target), {})
            self.assertEqual(
                self.run_git(target, "for-each-ref", "--format=%(refname)").stdout.split(),
                ["refs/heads/main"],
            )

    def test_a_replayed_profile_also_gets_a_root_commit_on_a_target_without_a_branch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _ = self.create_source_repository(root)
            self.write_files(source, {"public.txt": "root public content\n"})
            source_sha = self.commit_as(
                source, "feat: root change\n", author=ADA, committer_date="1700000100 -0500"
            )
            target = self.create_empty_target(root)
            with publication_tests.replay_target_registered():
                result = repository_projection.publish_projection(
                    source_root=source,
                    source_sha=source_sha,
                    target_repository=target,
                    target_name=publication_tests.REPLAY_TARGET,
                    profile="company-internal",
                    max_attempts=4,
                )

            head = self.commit_metadata(target, result.target_head)
            self.assertEqual(result.status, "published")
            self.assertEqual(head["parents"], [])
            self.assertEqual(head["author"], ADA)
            self.assertEqual(
                head["message"],
                f"feat: root change\n\nProjection-Source: {source_sha}\n"
                "Projection-Profile: company-internal\n",
            )
            self.assertEqual(self.rescue_refs(target), {})

    def test_an_author_email_map_that_is_not_utf8_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _ = self.create_source_repository(root)
            (source / ".agents" / "public-author-emails.txt").write_bytes(b"\xff\xfe broken\n")
            source_sha = self.commit_all(source, "add an undecodable map")

            with self.assertRaisesRegex(repository_projection.PublicationError, "not UTF-8"):
                repository_projection._load_author_emails_at_commit(source, source_sha, "public")

    def test_replay_reads_each_blob_once_across_commits(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, first_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            first = self.publish_public(source, first_sha, target)
            for index in range(3):
                self.write_files(source, {f"docs/note-{index}.md": f"note {index}\n"})
                last_sha = self.commit_all(source, f"docs: add note {index}")
            read_ids: list[str] = []
            original = repository_projection._read_blobs

            def recording(source_root, entries):
                entries = tuple(entries)
                read_ids.extend(entry.object_id for entry in entries)
                return original(source_root, entries)

            with mock.patch.object(repository_projection, "_read_blobs", recording):
                result = self.publish_public(source, last_sha, target)

            self.assertEqual(len(result.projected_sources), 3)
            self.assertNotEqual(result.target_head, first.target_head)
            self.assertEqual(self.target_tree(target), result.tree_sha)
            # Without the cache, an unchanged blob is read for the snapshot and again
            # for every replayed tree (four times here); with it, at most twice:
            # once for the snapshot, once for the replay. Pruned registries are
            # reread by design and absent from this fixture.
            repeated = {oid for oid in read_ids if read_ids.count(oid) > 2}
            self.assertEqual(repeated, set())

    def test_a_source_commit_without_the_public_rules_is_refused_with_a_dedicated_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _ = self.create_source_repository(root)
            self.run_git(source, "rm", "--quiet", ".agents/public-paths.txt")
            source_sha = self.commit_all(source, "drop the public rules")
            target, initial_head = self.create_target_repository(root)

            with self.assertRaises(repository_projection.ProfileRulesMissing):
                self.publish_public(source, source_sha, target)

            self.assertTrue(issubclass(repository_projection.ProfileRulesMissing, repository_projection.PublicationError))
            self.assertEqual(self.target_head(target), initial_head)
