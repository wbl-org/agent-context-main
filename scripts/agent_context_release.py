#!/usr/bin/env python3
"""Plan the next Agent Context release from the unreleased non-log commit history.

Exit status: 0 when the plan was produced and every requested output written;
2 on invalid arguments, a Git failure, or an output that cannot be written.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

from classify_changed_paths import is_release_relevant
from repository_identity import REPOSITORY_PATTERN
import script_helpers
from script_helpers import git_output


SCHEMA_VERSION = 1
INITIAL_VERSION = (1, 0, 0)
# The release asset and its single top-level directory share this stem plus the tag.
ARCHIVE_STEM = "agent-context"
TAG_RE = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SUBJECT_RE = re.compile(
    r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^()\r\n]*)\))?(?P<breaking>!)?: (?P<description>\S.*)$"
)
PULL_REQUEST_MERGE_RE = re.compile(r"^Merge pull request #[0-9]+\b")
BREAKING_FOOTER_RE =re.compile(r"^BREAKING[ -]CHANGE: ", re.MULTILINE)
FOOTER_TOKEN_RE = re.compile(r"^[A-Za-z][A-Za-z-]*(?:: | #)")
LEVELS = ("patch", "minor", "major")
# A major series holds at most MINOR_BUDGET points of minor releases. A minor release
# costs STRUCTURAL_MINOR_COST points when one of its features changes a structural
# component (what consumers run or install) and CONTENT_MINOR_COST otherwise, so a
# series holds 15 to 30 minor releases. The feature release that would exceed the
# budget opens the next major series instead: a consolidating major release. The
# budget stays in the plan only: the release notes never mention it.
MINOR_BUDGET = 30
STRUCTURAL_MINOR_COST = 2
CONTENT_MINOR_COST = 1
STRUCTURAL_KINDS = frozenset({"Scripts", "Workflows", "Setup", "Registries", "Claude mods"})
# A release changing one of these kinds asks local agents to rerun their setup.
SETUP_KINDS = {"Skills": "skills", "Claude mods": "Claude mods", "Setup": "setup", "Registries": "registries"}
# Each section: title, singular and plural unit for the summary, whether a line keeps
# the commit type, and which commits it takes among those earlier sections left.
NOTE_SECTIONS = (
    ("Breaking changes", "breaking change", "breaking changes", True, lambda commit: commit["breaking"]),
    ("Features", "feature", "features", False, lambda commit: commit["type"] == "feat"),
    ("Fixes", "fix", "fixes", False, lambda commit: commit["type"] == "fix"),
    ("Documentation", "documentation change", "documentation changes", False, lambda commit: commit["type"] == "docs"),
    ("Other changes", "other change", "other changes", True, lambda commit: True),
)
# The notes list the components a release adds, modifies or removes. A path under one of
# these directories belongs to the component named by its next segment, and a path under
# one of these prefixes is its own component; any other path is an "Other" component.
COMPONENT_DIRECTORIES = (
    (".agents/skills", "Skills"),
    (".agents/skill-evals", "Skill evaluations"),
    (".agents/repository", "Repository contexts"),
    ("claude-mods", "Claude mods"),
    ("projects", "Projects"),
    ("setup", "Setup"),
)
COMPONENT_FILES = (
    ("scripts/tests/", "Tests"),
    ("scripts/", "Scripts"),
    (".github/workflows/", "Workflows"),
    ("docs/", "Documentation"),
    ("templates/", "Templates"),
    ("code-quality/", "Code quality rules"),
    ("common-problems/", "Common problems"),
    (".agents/", "Registries"),
    (".github/", "GitHub"),
)
COMPONENT_KINDS = (
    "Skills",
    "Skill evaluations",
    "Claude mods",
    "Scripts",
    "Tests",
    "Workflows",
    "Setup",
    "Documentation",
    "Projects",
    "Templates",
    "Code quality rules",
    "Common problems",
    "Repository contexts",
    "Registries",
    "GitHub",
    "Other",
)


class ReleaseError(RuntimeError):
    pass


def run_git(root: Path, *arguments: str) -> str:
    return git_output(root, *arguments, error=ReleaseError)


def is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    """Return whether ``ancestor`` is reachable from ``descendant``; an equal commit counts as an ancestor."""
    return script_helpers.is_ancestor(root, ancestor, descendant, error=ReleaseError)


def resolve_commit(root: Path, revision: str) -> str:
    return script_helpers.resolve_commit(root, revision, error=ReleaseError)


def parse_version(tag: str) -> tuple[int, int, int] | None:
    match = TAG_RE.fullmatch(tag)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def format_version(version: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in version)


def release_tags(root: Path) -> list[dict[str, Any]]:
    """List strict ``vMAJOR.MINOR.PATCH`` tags with the commit each one peels to.

    Other tag names are not release versions and are ignored. A release-shaped tag
    that does not peel to a commit is rejected instead of being skipped silently.
    """
    output = run_git(
        root,
        "for-each-ref",
        "--format=%(refname:strip=2)%00%(objecttype)%00%(objectname)%00%(*objecttype)%00%(*objectname)",
        "refs/tags",
    )
    tags: list[dict[str, Any]] = []
    for line in output.splitlines():
        name, object_type, object_sha, peeled_type, peeled_sha = line.split("\0")
        version = parse_version(name)
        if version is None:
            continue
        commit_sha = peeled_sha if object_type == "tag" else object_sha
        commit_type = peeled_type if object_type == "tag" else object_type
        if commit_type != "commit" or not SHA_RE.fullmatch(commit_sha):
            raise ReleaseError(f"release tag {name} does not point to a commit")
        tags.append({"tag": name, "version": version, "sha": commit_sha})
    tags.sort(key=lambda item: item["version"])
    return tags


def classify_commit(sha: str, message: str, paths: list[str]) -> dict[str, Any] | None:
    """Classify one commit, or return ``None`` when it changes only ignored paths.

    Conventional Commit subjects select the level: ``type!:`` or a ``BREAKING CHANGE:``
    footer is major, ``feat`` is minor, and every other release-relevant commit,
    including a non-conventional subject, is a patch.
    """
    relevant = [path for path in paths if is_release_relevant(path)]
    if not relevant:
        return None
    subject, _, body = message.strip().partition("\n")
    subject = subject.strip()
    match = SUBJECT_RE.fullmatch(subject)
    commit_type = match.group("type").lower() if match else None
    scope = match.group("scope") if match else None
    breaking = bool(match and match.group("breaking")) or bool(BREAKING_FOOTER_RE.search(body))
    if breaking:
        level = "major"
    elif commit_type == "feat":
        level = "minor"
    else:
        level = "patch"
    return {
        "sha": sha,
        "shortSha": sha[:8],
        "subject": subject,
        "type": commit_type,
        "scope": scope or None,
        "breaking": breaking,
        "breakingNote": breaking_note(body),
        "structural": any(component_of(path)[0] in STRUCTURAL_KINDS for path in relevant),
        "level": level,
    }


def breaking_note(body: str) -> str | None:
    """Return the text of a ``BREAKING CHANGE:`` footer, joined across its continuation lines."""
    match = BREAKING_FOOTER_RE.search(body)
    if not match:
        return None
    note: list[str] = []
    for line in body[match.end():].splitlines():
        if not line.strip() or (note and FOOTER_TOKEN_RE.match(line)):
            break
        note.append(line.strip())
    return " ".join(note) or None


def nul_records(output: str) -> list[str]:
    """The records of a `git log -z` output, each ended by NUL."""
    records = output.split("\0")
    return records[:-1] if records and records[-1] == "" else records


def unreleased_commits(root: Path, base_sha: str | None, target_sha: str) -> tuple[list[dict[str, Any]], int]:
    """Classify non-merge commits after ``base_sha`` up to ``target_sha``, oldest first.

    Returns the release-relevant commits and the number of ignored log-only commits.
    Merge commits are skipped because the commits they bring in are classified directly.
    """
    revision_range = f"{base_sha}..{target_sha}" if base_sha else target_sha
    # A raw message can hold any byte except NUL, so the SHAs and the messages come from two NUL-separated
    # log calls and each commit's paths from its own diff-tree; no field is delimited inside a message.
    # Renames are split into delete + add so that moving a file out of logs/ counts.
    selection = ("log", "--no-show-signature", "-z", "--reverse", "--no-merges", revision_range)
    shas = nul_records(run_git(root, *selection, "--format=%H"))
    messages = nul_records(run_git(root, *selection, "--format=%B"))
    commits: list[dict[str, Any]] = []
    ignored = 0
    for sha, message in zip(shas, messages, strict=True):
        names = run_git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", "--no-renames", "--root", sha)
        paths = [name for name in names.split("\0") if name]
        classified = classify_commit(sha, message, paths)
        if classified is None:
            ignored += 1
        else:
            commits.append(classified)
    return commits, ignored


def bump_version(version: tuple[int, int, int], level: str) -> tuple[int, int, int]:
    major, minor, patch = version
    if level == "major":
        return (major + 1, 0, 0)
    if level == "minor":
        return (major, minor + 1, 0)
    if level == "patch":
        return (major, minor, patch + 1)
    raise ReleaseError(f"unknown release level: {level!r}")


def highest_level(commits: list[dict[str, Any]]) -> str:
    return max((commit["level"] for commit in commits), key=LEVELS.index)


def minor_release_cost(commits: list[dict[str, Any]]) -> int:
    structural = any(commit["type"] == "feat" and commit["structural"] for commit in commits)
    return STRUCTURAL_MINOR_COST if structural else CONTENT_MINOR_COST


def minor_budget(root: Path, tags: list[dict[str, Any]], latest: dict[str, Any]) -> dict[str, Any]:
    """Account the minor releases of the major series of ``latest``, up to ``latest``.

    Each ``vX.m.0`` tag costs what its features changed since the release before it;
    a minor number without a tag, possible only in a repaired history, costs
    ``CONTENT_MINOR_COST``. ``releases`` lists every release of the series so far.
    """
    major = latest["version"][0]
    series = [item for item in tags if item["version"][0] == major and item["version"] <= latest["version"]]
    by_version = {item["version"]: item for item in series}
    minor_releases: list[dict[str, Any]] = []
    for minor in range(1, latest["version"][1] + 1):
        item = by_version.get((major, minor, 0))
        cost = CONTENT_MINOR_COST
        if item is not None:
            earlier = [other for other in series if other["version"] < item["version"]]
            if earlier:
                commits, _ = unreleased_commits(root, earlier[-1]["sha"], item["sha"])
                cost = minor_release_cost(commits)
        minor_releases.append({"tag": item["tag"] if item else None, "cost": cost})
    before = [item for item in tags if item["version"][0] < major]
    return {
        "seriesBase": before[-1]["tag"] if before else None,
        "series": f"{major}.x",
        "limit": MINOR_BUDGET,
        "used": sum(release["cost"] for release in minor_releases),
        "cost": 0,
        "minorReleases": minor_releases,
        "releases": [item["tag"] for item in series],
    }


def pull_request_merges(root: Path, base_sha: str | None, target_sha: str) -> list[str]:
    """SHAs of the release-relevant pull request merges on the first-parent line after ``base_sha``.

    A pull request merge is a merge commit whose subject is GitHub's ``Merge pull
    request #N ...``; like the release-relevance rule, it is judged by its first-parent diff.
    """
    revision_range = f"{base_sha}..{target_sha}" if base_sha else target_sha
    output = run_git(root, "log", "--no-show-signature", "-z", "--merges", "--first-parent", "--format=%H %P%x1f%s", revision_range)
    merges: list[str] = []
    for record in nul_records(output):
        header, _, subject = record.partition("\x1f")
        sha, _, parents = header.partition(" ")
        if not PULL_REQUEST_MERGE_RE.match(subject.strip()) or not parents:
            continue
        names = run_git(root, "diff", "--no-renames", "--name-only", "-z", parents.split()[0], sha, "--")
        if any(is_release_relevant(name) for name in names.split("\0") if name):
            merges.append(sha)
    return merges


def decide_level(
    root: Path,
    tags: list[dict[str, Any]],
    latest: dict[str, Any],
    commits: list[dict[str, Any]],
    pull_requests: list[str] | None = None,
) -> tuple[str, dict[str, Any] | None, bool]:
    """Return the level after ``latest``, the series budget, and whether the release consolidates.

    A breaking change is major without a budget. A pull request merge makes the release
    at least minor, so a push that merges a pull request is never a patch. A minor
    release whose cost would exceed the budget of the series becomes a consolidating
    major release; a patch release never does, so direct fixes keep flowing once the
    last minor release is out.
    """
    level = highest_level(commits)
    if pull_requests and level == "patch":
        level = "minor"
    if level == "major":
        return level, None, False
    budget = minor_budget(root, tags, latest)
    if level == "minor":
        budget["cost"] = minor_release_cost(commits)
        if budget["used"] + budget["cost"] > MINOR_BUDGET:
            return "major", budget, True
    return level, budget, False


def build_plan(root: Path, target: str) -> dict[str, Any]:
    """Decide whether ``target`` needs a release and which version it receives.

    A target that already carries a release tag keeps that version so that a rerun
    can finish a partially published release. A target behind the latest release is
    superseded, and a target unrelated to the latest release fails closed.
    """
    target_sha = resolve_commit(root, target)
    tags = release_tags(root)
    plan: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "targetSha": target_sha,
        "release": False,
        "reason": None,
        "tagExists": False,
        "latest": False,
        "bump": None,
        "version": None,
        "tag": None,
        "archiveName": None,
        "previousTag": None,
        "previousSha": None,
        "commits": [],
        "ignoredLogOnlyCommitCount": 0,
        "minorBudget": None,
        "consolidation": False,
        "pullRequestMerges": [],
    }

    at_target = [item for item in tags if item["sha"] == target_sha]
    if at_target:
        current = at_target[-1]
        previous = [
            item for item in tags
            if item["version"] < current["version"] and item["sha"] != target_sha and is_ancestor(root, item["sha"], target_sha)
        ]
        base = previous[-1] if previous else None
        plan.update(
            release=True,
            reason="tag-exists",
            tagExists=True,
            latest=current["version"] == tags[-1]["version"],
            version=format_version(current["version"]),
            tag=current["tag"],
            archiveName=archive_name(current["tag"]),
        )
        if base is None:
            plan["bump"] = "initial"
            return plan
        commits, ignored = unreleased_commits(root, base["sha"], target_sha)
        level = None
        if commits:
            # The existing tag, not today's rules, fixes the level of a rerun.
            if current["version"][0] > base["version"][0]:
                level = "major"
            else:
                level = "minor" if current["version"][1] > base["version"][1] else "patch"
            consolidation = level == "major" and not any(commit["breaking"] for commit in commits)
            if level != "major" or consolidation:
                budget = minor_budget(root, tags, base)
                budget["cost"] = minor_release_cost(commits) if level == "minor" or consolidation else 0
                plan.update(minorBudget=budget, consolidation=consolidation)
        plan.update(
            bump=level,
            previousTag=base["tag"],
            previousSha=base["sha"],
            commits=commits,
            ignoredLogOnlyCommitCount=ignored,
        )
        return plan

    if not tags:
        plan.update(
            release=True,
            reason="initial-release",
            latest=True,
            bump="initial",
            version=format_version(INITIAL_VERSION),
            tag=f"v{format_version(INITIAL_VERSION)}",
            archiveName=archive_name(f"v{format_version(INITIAL_VERSION)}"),
        )
        return plan

    latest = tags[-1]
    plan.update(previousTag=latest["tag"], previousSha=latest["sha"])
    if not is_ancestor(root, latest["sha"], target_sha):
        if is_ancestor(root, target_sha, latest["sha"]):
            plan["reason"] = "superseded"
            return plan
        raise ReleaseError(
            f"target {target_sha} and latest release {latest['tag']} ({latest['sha']}) have diverged"
        )

    commits, ignored = unreleased_commits(root, latest["sha"], target_sha)
    plan.update(commits=commits, ignoredLogOnlyCommitCount=ignored)
    if not commits:
        plan["reason"] = "no-release-relevant-changes"
        return plan

    pull_requests = pull_request_merges(root, latest["sha"], target_sha)
    level, budget, consolidation = decide_level(root, tags, latest, commits, pull_requests)
    plan.update(minorBudget=budget, consolidation=consolidation, pullRequestMerges=pull_requests)
    version = bump_version(latest["version"], level)
    tag = f"v{format_version(version)}"
    if any(item["tag"] == tag for item in tags):
        raise ReleaseError(f"computed tag {tag} already exists on another commit")
    plan.update(
        release=True,
        reason="release",
        latest=True,
        bump=level,
        version=format_version(version),
        tag=tag,
        archiveName=archive_name(tag),
    )
    return plan


def archive_name(tag: str) -> str:
    return f"{ARCHIVE_STEM}-{tag}.zip"


def write_archive(root: Path, plan: dict[str, Any], destination: Path) -> dict[str, Any]:
    """Write the release asset archive of the planned target commit and verify it.

    ``git archive`` of a commit stores the commit SHA as the ZIP comment, so the asset
    passes the same checks as the "Source code (zip)" archive that consumers verify: the
    comment equals the target SHA, every member sits under one top-level directory, and
    every member CRC matches. Returns the asset size and SHA-256 for the upload check.
    """
    if not plan["release"]:
        raise ReleaseError(f"no release archive for a plan without a release ({plan['reason']})")
    prefix = plan["archiveName"].removesuffix(".zip") + "/"
    # git runs with -C root, so a relative path must be anchored before git and zipfile both use it.
    destination = destination.resolve()
    run_git(root, "archive", "--format=zip", f"--prefix={prefix}", "-o", str(destination), plan["targetSha"])
    with zipfile.ZipFile(destination) as bundle:
        comment = bundle.comment.decode("ascii", errors="replace").strip()
        if comment != plan["targetSha"]:
            raise ReleaseError(f"release archive comment {comment!r} does not match {plan['targetSha']}")
        names = bundle.namelist()
        if not names or any(not name.startswith(prefix) for name in names):
            raise ReleaseError(f"release archive members must all sit under {prefix}")
        corrupt = bundle.testzip()
        if corrupt is not None:
            raise ReleaseError(f"release archive member {corrupt} failed its CRC check")
    data = destination.read_bytes()
    return {"archiveSize": len(data), "archiveSha256": hashlib.sha256(data).hexdigest()}


def component_of(path: str) -> tuple[str, str]:
    """Name the component a path belongs to: its kind and, within it, its name."""
    parts = path.split("/")
    for prefix, kind in COMPONENT_DIRECTORIES:
        depth = prefix.count("/") + 1
        if parts[:depth] == prefix.split("/") and len(parts) > depth:
            return kind, parts[depth]
    for prefix, kind in COMPONENT_FILES:
        if path.startswith(prefix):
            return kind, path.removeprefix(prefix)
    return "Other", f"{parts[0]}/" if len(parts) > 1 else path


def tree_components(root: Path, sha: str) -> set[tuple[str, str]]:
    output = run_git(root, "ls-tree", "-r", "--name-only", "-z", sha)
    return {component_of(path) for path in output.split("\0") if path and is_release_relevant(path)}


def summarize_changes(root: Path, base_sha: str, target_sha: str) -> dict[str, list[tuple[str, str]]]:
    """Sort the components that release-relevant paths change between two commits.

    A component absent from the base tree is added, one absent from the target tree
    is removed, and any other changed component is modified; each list keeps the
    kind order of the notes, then the name order.
    """
    output = run_git(root, "diff", "--name-only", "--no-renames", "-z", base_sha, target_sha)
    changed = {component_of(path) for path in output.split("\0") if path and is_release_relevant(path)}
    before, after = tree_components(root, base_sha), tree_components(root, target_sha)
    order = {kind: position for position, kind in enumerate(COMPONENT_KINDS)}

    def ordered(items: set[tuple[str, str]]) -> list[tuple[str, str]]:
        return sorted(items, key=lambda item: (order[item[0]], item[1]))

    return {
        "added": ordered({item for item in changed if item not in before}),
        "modified": ordered({item for item in changed if item in before and item in after}),
        "removed": ordered({item for item in changed if item not in after}),
    }


def render_changes(changes: dict[str, list[tuple[str, str]]]) -> list[str]:
    lines: list[str] = []
    for title, key in (("Added", "added"), ("Modified", "modified"), ("Removed", "removed")):
        if not changes[key]:
            continue
        lines += [f"### {title}", ""]
        for kind in COMPONENT_KINDS:
            names = [name for item_kind, name in changes[key] if item_kind == kind]
            if names:
                lines.append(f"- {kind}: " + ", ".join(f"`{name}`" for name in names))
        lines.append("")
    return ["## Changed components", "", *lines] if lines else []


def count(number: int, singular: str, plural: str | None = None) -> str:
    return f"{number} {singular if number == 1 else plural or singular + 's'}"


def join_words(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def group_commits(commits: list[dict[str, Any]]) -> list[tuple[tuple, list[dict[str, Any]]]]:
    """Split the commits into the note sections; each commit lands in the first section that takes it."""
    remaining, groups = list(commits), []
    for section in NOTE_SECTIONS:
        selected = [commit for commit in remaining if section[4](commit)]
        if selected:
            remaining = [commit for commit in remaining if commit not in selected]
            groups.append((section, selected))
    return groups


def change_line(commit: dict[str, Any], repository: str | None, keep_type: bool) -> str:
    """Render one change as its description, led by its scope, and by its type where the section does not imply it."""
    match = SUBJECT_RE.fullmatch(commit["subject"])
    text = commit["subject"]
    if match:
        label = commit["type"] if keep_type else ""
        if commit["scope"]:
            label = f"{label}({commit['scope']})" if label else commit["scope"]
        text = f"**{label}:** {match.group('description')}" if label else match.group("description")
    reference = f"`{commit['shortSha']}`"
    if repository:
        reference = f"[{reference}](https://github.com/{repository}/commit/{commit['sha']})"
    return f"- {text} ({reference})"


def render_summary(plan: dict[str, Any], groups: list[tuple[tuple, list[dict[str, Any]]]]) -> list[str]:
    """Explain why the release has its level and what it holds; the minor-release budget is never mentioned."""
    name = f"Agent Context {plan['tag']}"
    if plan.get("consolidation"):
        level = (
            f"{name} is a consolidating major release: its features close the {plan['minorBudget']['series']} "
            "series and open a new major series instead of another minor release. "
            "It contains no breaking change: updating needs no migration."
        )
    elif plan["bump"] == "major":
        level = (
            f"{name} is a major release: it contains breaking changes. "
            "Read the breaking changes below and apply their required actions when updating."
        )
    elif plan["bump"] == "minor":
        adds = (
            "it adds features"
            if any(commit["type"] == "feat" for commit in plan["commits"])
            else "it merges pull requests"
        )
        level = f"{name} is a minor release: {adds} and stays compatible with {plan['previousTag']}."
    elif plan["bump"] == "patch":
        level = f"{name} is a patch release: it fixes or maintains existing behavior, with no new feature and no breaking change."
    else:
        level = f"{name} holds no release-relevant change since {plan['previousTag']}."
    lines = ["## Summary", "", level, ""]
    total = sum(len(commits) for _, commits in groups)
    if total:
        parts = [count(len(commits), section[1], section[2]) for section, commits in groups]
        lines += [f"It groups {count(total, 'change')}: {join_words(parts)}.", ""]
    return lines


def render_consolidation(plan: dict[str, Any], repository: str | None) -> list[str]:
    budget = plan["minorBudget"]
    releases = budget["releases"]
    lines = [
        "## Consolidated series",
        "",
        f"This release closes the {budget['series']} series: {count(len(releases), 'release')} from `{releases[0]}` "
        f"to `{releases[-1]}`, including {count(len(budget['minorReleases']), 'minor release')}.",
        "",
    ]
    tagged = [release for release in budget["minorReleases"] if release["tag"]]
    if tagged:
        lines.append("- Minor releases: " + ", ".join(f"`{release['tag']}`" for release in tagged))
    if repository:
        # From the release before the series, so that the changes of its first release count too.
        start = budget["seriesBase"] or releases[0]
        lines.append(f"- Every change of the series: https://github.com/{repository}/compare/{start}...{plan['tag']}")
    return lines + [""] if lines[-1] else lines


def render_upgrade(plan: dict[str, Any], changes: dict[str, list[tuple[str, str]]] | None) -> list[str]:
    lines = ["## Upgrade", ""]
    if any(commit["breaking"] for commit in plan["commits"]):
        lines.append("- Apply the required action of each breaking change before relying on the contract it changes.")
    if changes is None:
        lines.append(
            "- Local agents: fast-forward the Agent Context checkout, then rerun the setup of each local client "
            "(`setup/README.md`) when the release changes skills, Claude mods, setup or registries."
        )
    else:
        kinds = {kind for key in ("added", "modified", "removed") for kind, _ in changes[key]}
        touched = [label for kind, label in SETUP_KINDS.items() if kind in kinds]
        if touched:
            lines.append(
                "- Local agents: fast-forward the Agent Context checkout, then rerun the setup of each local client "
                f"(`setup/README.md`): this release changes {join_words(touched)}."
            )
        else:
            lines.append("- Local agents: fast-forward the Agent Context checkout; no setup rerun is needed.")
    lines += [
        f"- Archive: `{plan['archiveName']}` is attached to this release.",
        "",
    ]
    return lines


def render_notes(plan: dict[str, Any], repository: str | None = None, root: Path | None = None) -> str:
    """Render Markdown release notes that explain the release.

    The notes open with a summary of why the release has its level and what it holds,
    list the breaking changes first with their required action, then the other changes
    by type, the changed components, the closed series of a consolidating release, the
    upgrade steps, and the links. The component lists need the repository at ``root``;
    an initial release only states that it is the baseline.
    """
    if not plan["release"]:
        raise ReleaseError(f"no release notes for a plan without a release ({plan['reason']})")
    lines: list[str] = []
    if plan["bump"] == "initial":
        lines += [
            "Initial Agent Context release. Earlier history is folded into this baseline version.",
            "",
        ]
    else:
        changes = None
        if root is not None and plan["previousSha"]:
            changes = summarize_changes(root, plan["previousSha"], plan["targetSha"])
        groups = group_commits(plan["commits"])
        lines += render_summary(plan, groups)
        for section, commits in groups:
            lines += [f"## {section[0]}", ""]
            for commit in commits:
                lines.append(change_line(commit, repository, section[3]))
                if commit["breaking"]:
                    action = commit.get("breakingNote") or "not described in the commit message; read the commit before updating."
                    lines.append(f"  - Action required: {action}")
            lines.append("")
        if plan["ignoredLogOnlyCommitCount"]:
            lines += [f"{plan['ignoredLogOnlyCommitCount']} log-only commit(s) are not listed.", ""]
        if changes is not None:
            lines += render_changes(changes)
        if plan.get("consolidation"):
            lines += render_consolidation(plan, repository)
        lines += render_upgrade(plan, changes)
    lines.append(f"Source commit: `{plan['targetSha']}`")
    if repository and plan["previousTag"]:
        lines.append(
            f"Full changelog: https://github.com/{repository}/compare/{plan['previousTag']}...{plan['tag']}"
        )
    return "\n".join(lines) + "\n"


def canonical_json(value: dict[str, Any]) -> str:
    return json.dumps(value, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", type=Path, default=Path("."))
    parser.add_argument("--target", default="HEAD", help="commit to release; defaults to HEAD")
    parser.add_argument("--repository", help="owner/repository used for the changelog link in the notes")
    parser.add_argument("--output", type=Path, help="write the JSON plan to this path")
    parser.add_argument("--notes-output", type=Path, help="write Markdown release notes when a release is planned")
    parser.add_argument("--archive-output", type=Path, help="write the release asset archive when a release is planned")
    args = parser.parse_args(argv)

    if args.repository and not REPOSITORY_PATTERN.fullmatch(args.repository):
        parser.error(f"invalid --repository: {args.repository!r}")
    try:
        plan = build_plan(args.repository_root, args.target)
        if args.archive_output and plan["release"]:
            plan.update(write_archive(args.repository_root, plan, args.archive_output))
        if args.output:
            args.output.write_text(canonical_json(plan), encoding="utf-8")
        if args.notes_output and plan["release"]:
            args.notes_output.write_text(render_notes(plan, args.repository, args.repository_root), encoding="utf-8")
    except (ReleaseError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(canonical_json(plan), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
