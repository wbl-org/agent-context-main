#!/usr/bin/env python3
"""Run ESLint on only the files the current task changed, when the repository provides it.

The changed files are the files that differ between the merge base of `--base`
and the working tree, plus untracked files that Git does not ignore, without
deleted files; `--committed-only` stops at `HEAD`, and `--file` replaces the
list. Only existing files inside the repository with a lintable extension are
considered. ESLint always reads the working-tree content of a file. A `--file`
must name a path inside the repository; a changed path that resolves outside
it, such as a link, is skipped with the reason `outside` whichever way it was
listed.

ESLint is available for a file when an ESLint configuration file sits in its
directory or an ancestor inside the repository, and `node_modules/eslint`
exists in that configuration directory or an ancestor inside the repository.
The script never installs anything. Files sharing a configuration directory
and an ESLint install run together, from that directory, through
`node <eslint>/bin/eslint.js --format json`, in batches. It never passes
`--fix`, so no file changes. A file that ESLint reports as ignored is skipped.

Legacy (eslintrc) ESLint reads `.eslintignore` only from the directory it runs
in, and resolves the patterns of a file passed with `--ignore-path` against
that directory too. When a legacy configuration directory has no
`.eslintignore` but an ancestor inside the repository has one, the script
rewrites that file's patterns for the configuration directory into a
temporary file and passes it with `--ignore-path`. ESLint runs in legacy mode
when no `eslint.config.*` file sits in the configuration directory or an
ancestor inside the repository, and its major version is 8 or lower or
`ESLINT_USE_FLAT_CONFIG` is `false`.

The JSON result holds `status`:

- `passed`: no linted file has an error on a line the task changed; warnings
  are counted;
- `formatting-only`: the only errors on lines the task changed come from
  formatting rules; they are reported and never fail the check;
- `failed`: at least one linted file has an error of another rule on a line
  the task changed;
- `error`: an ESLint run did not complete, for example on a configuration error;
- `not-available`: no changed lintable file has a configuration, an ESLint
  install, or Node.js;
- `no-files`: no changed lintable file, or ESLint ignores every one.

With `--base`, an error counts against the task only when its line is added
or modified between the merge base and the working tree (or `HEAD` with
`--committed-only`), when its file is untracked or its changed lines cannot
be read from the diff, or when ESLint gives it no line. Any other error is
pre-existing: it is listed in `preExistingErrors` and counted in
`preExistingErrorCount`, and it never fails the check. With `--file`, there is
no base, so every error of a listed file counts.

An error that counts against the task and comes from a formatting rule, one of
`FORMATTING_RULES` below, is reported apart, because formatting-only
corrections are forbidden: it is listed in `formattingErrors` and counted in
`formattingErrorCount`, never in `errors` or `errorCount`, and it never fails
the check. The result repeats the rules as `formattingRules`.

It also lists the linted and skipped files, each run with its directory,
ESLint version, exit code and counts, and the errors, formatting errors and
pre-existing errors (at most `--max-findings` of each).

Usage:
  python eslint_changed_files.py --repository <checkout> --base origin/main
  python eslint_changed_files.py --repository <checkout> --file src/a.ts --file src/b.tsx

Exit status: 0 for `passed`, `formatting-only`, `not-available`, or
`no-files`; 1 for `failed` or `error`; 2 for an invalid repository, base, or file.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# The skill carries a generated copy of the canonical bounded runner.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_context_command_helpers import run_captured  # noqa: E402


DEFAULT_EXTENSIONS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue")
CONFIG_FILES = (
    "eslint.config.js",
    "eslint.config.mjs",
    "eslint.config.cjs",
    "eslint.config.ts",
    "eslint.config.mts",
    "eslint.config.cts",
    ".eslintrc",
    ".eslintrc.js",
    ".eslintrc.cjs",
    ".eslintrc.yaml",
    ".eslintrc.yml",
    ".eslintrc.json",
)
FLAT_CONFIG_FILES = CONFIG_FILES[:6]
# The only list of formatting rules: an error of one of them is reported and never blocks.
FORMATTING_RULES = ("prettier/prettier", "import/order")
BATCH_SIZE = 50
OUTPUT_LIMIT = 2000


class UsageError(ValueError):
    """An invalid repository, base, or file."""


def git(repository: Path, *arguments: str) -> str:
    try:
        completed = run_captured(["git", "-C", str(repository), *arguments], capture_output=True, timeout=120)
    except subprocess.TimeoutExpired as error:
        raise UsageError(f"git {' '.join(arguments)} timed out: {error}") from error
    if completed.returncode:
        raise UsageError(f"git {' '.join(arguments)} failed: {completed.stderr.decode('utf-8', 'replace').strip()}")
    # Text mode would turn a lone carriage return inside a line into a line break.
    return completed.stdout.decode("utf-8")


def changed_files(repository: Path, base: str, committed_only: bool) -> tuple[list[str], str, str]:
    """The task's changed paths relative to the repository, with the merge base and `HEAD`."""
    head = git(repository, "rev-parse", "HEAD").strip()
    merge_base = git(repository, "merge-base", base, "HEAD").strip()
    target = [merge_base, "HEAD"] if committed_only else [merge_base]
    paths = git(repository, "diff", "--name-only", "--diff-filter=d", "--no-renames", "-z", *target, "--").split("\0")
    if not committed_only:
        paths += git(repository, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    return sorted({path for path in paths if path}), merge_base, head


HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def changed_lines(repository: Path, merge_base: str, committed_only: bool) -> dict[str, set[int]]:
    """The new-side line numbers each tracked file gains or modifies since `merge_base`.

    A file absent from the result, such as an untracked file or a path the
    diff quotes, counts as changed throughout.
    """
    target = [merge_base, "HEAD"] if committed_only else [merge_base]
    diff = git(repository, "-c", "core.quotePath=false", "diff", "-U0", "--inter-hunk-context=0", "--no-color", "--no-ext-diff", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/", "--diff-filter=d", *target, "--")
    lines: dict[str, set[int]] = {}
    current: set[int] | None = None
    removed = added = 0
    # Not `splitlines()`, which also cuts a line at a form feed or another separator inside it.
    for line in diff.split("\n"):
        if removed > 0 or added > 0:
            # Inside a hunk, `+++ ` is an added line that starts with `++ `, never a file header.
            removed -= line.startswith("-")
            added -= line.startswith("+")
        elif line.startswith("+++ "):
            name = line[4:].rstrip("\t")
            current = lines.setdefault(name[2:], set()) if name.startswith("b/") else None
        elif match := HUNK.match(line):
            removed, start, added = int(match.group(1) or 1), int(match.group(2)), int(match.group(3) or 1)
            if current is not None:
                current.update(range(start, start + added))
    return lines


def package_has(directory: Path, key: str) -> bool:
    """Whether the `package.json` of `directory` holds `key` at its top level."""
    package = directory / "package.json"
    if not package.is_file():
        return False
    try:
        data = json.loads(package.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    return isinstance(data, dict) and key in data


def has_config(directory: Path) -> bool:
    return any((directory / name).is_file() for name in CONFIG_FILES) or package_has(directory, "eslintConfig")


def ancestors(start: Path, root: Path) -> list[Path]:
    """`start` and its parents up to `root`, inclusive."""
    chain = [start]
    while chain[-1] != root and chain[-1].parent != chain[-1]:
        chain.append(chain[-1].parent)
    return chain


def locate(path: Path, root: Path) -> tuple[Path | None, Path | None]:
    """The configuration directory of `path` and the ESLint entry point that lints it."""
    config = next((directory for directory in ancestors(path.parent, root) if has_config(directory)), None)
    if config is None:
        return None, None
    entry = next(
        (candidate for directory in ancestors(config, root) if (candidate := directory / "node_modules" / "eslint" / "bin" / "eslint.js").is_file()),
        None,
    )
    return config, entry


def legacy_mode(version: str | None, config: Path, root: Path) -> bool:
    """Whether ESLint `version` lints the files of `config` with eslintrc rather than flat configuration.

    `ESLINT_USE_FLAT_CONFIG` decides first, as ESLint 8.57 and later honor it;
    otherwise an `eslint.config.*` file in the configuration directory or an
    ancestor inside the repository means flat configuration, and its absence
    means eslintrc up to ESLint 8.
    """
    flag = os.environ.get("ESLINT_USE_FLAT_CONFIG", "").strip().lower()
    if flag in ("true", "false"):
        return flag == "false"
    if any((directory / name).is_file() for directory in ancestors(config, root) for name in FLAT_CONFIG_FILES):
        return False
    match = re.match(r"v?(\d+)\.", version or "")
    return bool(match) and int(match.group(1)) <= 8


def match_prefix(segments: list[str], parts: list[str]) -> list[str] | None:
    """The pattern `segments` left once their leading ones match every one of `parts`.

    A `**` segment keeps the rest of the pattern from it, a pattern that ends
    within `parts` leaves nothing, and a mismatch gives `None`.
    """
    for index, (segment, part) in enumerate(zip(segments, parts)):
        if segment == "**":
            return segments[index:]
        if not fnmatch.fnmatchcase(part, segment):
            return None
    return segments[len(parts) :]


def rebase_ignore(lines: list[str], prefix: str) -> list[str]:
    """The patterns of an ignore file rewritten for its subdirectory `prefix`, a relative POSIX path.

    An unanchored pattern, one without an inner slash or starting with `**/`,
    is kept, since it applies at any depth, and is also rebased from each
    `prefix` segment it can start at, so that a pattern matching the
    `prefix` itself still ignores the whole directory. An anchored pattern is
    kept, without the `prefix`, when its leading segments match the `prefix`
    ones, and dropped otherwise. A negated pattern that matches the `prefix`
    itself is dropped rather than re-including the whole directory. The
    rewriting is approximate around `**` segments inside an anchored pattern:
    it keeps the pattern from the `**` on, which can only ignore fewer files
    than ESLint run from the ignore file's directory.
    """
    parts = prefix.split("/")
    rebased = []

    def rebase(negation: str, rest: list[str], directory_only: bool) -> str:
        return negation + "/" + "/".join(rest or ["**"]) + ("/" if directory_only and rest else "")

    for line in lines:
        pattern = line.rstrip()
        if not pattern or pattern.startswith("#"):
            continue
        negation = "!" if pattern.startswith("!") else ""
        body = pattern[len(negation) :]
        directory_only = body.endswith("/")
        core = body.rstrip("/")
        if "/" not in core or core.startswith("**/"):
            rebased.append(pattern)
            tail = core.removeprefix("**/").split("/")
            for start in range(len(parts)):
                rest = match_prefix(tail, parts[start:])
                if rest is not None and rest != ["**"] and (rest or not negation):
                    rebased.append(rebase(negation, rest, directory_only))
            continue
        rest = match_prefix(core.lstrip("/").split("/"), parts)
        if rest is not None and (rest or not negation):
            rebased.append(rebase(negation, rest, directory_only))
    return rebased


def ignore_options(version: str | None, config: Path, root: Path, scratch: Path) -> tuple[list[str], str | None]:
    """The `--ignore-path` option that brings the nearest ancestor `.eslintignore` to a legacy run, and that file.

    A configuration directory with its own `.eslintignore`, or a `package.json`
    holding `eslintIgnore`, keeps it: ESLint reads either from its working
    directory, and `--ignore-path` would replace it.
    """
    if (config / ".eslintignore").is_file() or package_has(config, "eslintIgnore") or not legacy_mode(version, config, root):
        return [], None
    source = next((directory / ".eslintignore" for directory in ancestors(config, root)[1:] if (directory / ".eslintignore").is_file()), None)
    if source is None:
        return [], None
    lines = rebase_ignore(source.read_text(encoding="utf-8-sig", errors="replace").splitlines(), config.relative_to(source.parent).as_posix())
    target = scratch / ".eslintignore"
    target.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8", newline="\n")
    return ["--ignore-path", str(target)], source.relative_to(root).as_posix()


def run_eslint(node: str, entry: Path, directory: Path, files: list[str], options: list[str] | None = None) -> tuple[int, str, str]:
    try:
        completed = run_captured(
            [node, str(entry), *(options or []), "--format", "json", "--", *files],
            cwd=directory,
            capture_output=True,
            text=True,
            encoding="utf-8",
            # Each scoped batch can initialize a type-aware ESLint configuration.
            timeout=600,
        )
    except subprocess.TimeoutExpired as error:
        return 124, "", f"ESLint timed out after {error.timeout} seconds"
    return completed.returncode, completed.stdout, completed.stderr


def eslint_version(node: str, entry: Path, directory: Path) -> str | None:
    try:
        completed = run_captured([node, str(entry), "--version"], cwd=directory, capture_output=True, text=True, encoding="utf-8", timeout=30)
    except subprocess.TimeoutExpired:
        return None
    return (completed.stdout.strip() or None) if completed.returncode == 0 else None


def ignored(result: dict) -> bool:
    messages = result.get("messages") or []
    return len(messages) == 1 and messages[0].get("ruleId") is None and str(messages[0].get("message", "")).startswith("File ignored")


def relative(path: Path, root: Path) -> str:
    """`path` relative to `root`, or unchanged when it lies outside."""
    resolved = path.resolve()
    return resolved.relative_to(root).as_posix() if resolved.is_relative_to(root) else str(path)


def lint(repository: Path, paths: list[str], extensions: tuple[str, ...], max_findings: int, task_lines: dict[str, set[int]] | None = None) -> dict:
    """Lint `paths`; with `task_lines`, an error on a line a listed file did not change is pre-existing."""
    root = repository.resolve()
    node = shutil.which("node")
    skipped: list[dict] = []
    groups: dict[tuple[Path, Path], list[str]] = {}
    for path in paths:
        absolute = (root / path).resolve()
        if not absolute.is_relative_to(root):
            skipped.append({"path": path, "reason": "outside"})
        elif absolute.suffix.lower() not in extensions:
            skipped.append({"path": path, "reason": "extension"})
        elif not absolute.is_file():
            skipped.append({"path": path, "reason": "missing"})
        else:
            config, entry = locate(absolute, root)
            if config is None:
                skipped.append({"path": path, "reason": "no-config"})
            elif entry is None:
                skipped.append({"path": path, "reason": "no-eslint"})
            elif node is None:
                skipped.append({"path": path, "reason": "no-node"})
            else:
                groups.setdefault((config, entry), []).append(absolute.relative_to(config).as_posix())

    linted: list[str] = []
    runs: list[dict] = []
    findings: list[dict] = []
    pre_existing: list[dict] = []
    formatting: list[dict] = []
    warnings = errors = pre_existing_errors = formatting_errors = 0
    with tempfile.TemporaryDirectory() as scratch_root:
        for index, ((directory, entry), files) in enumerate(sorted(groups.items())):
            version = eslint_version(node, entry, directory)
            scratch = Path(scratch_root) / str(index)
            scratch.mkdir()
            options, ignore_source = ignore_options(version, directory, root, scratch)
            run = {"directory": relative(directory, root) or ".", "eslint": version, "files": len(files), "exitCode": 0, "errorCount": 0, "formattingErrorCount": 0, "preExistingErrorCount": 0, "warningCount": 0}
            if ignore_source:
                run["ignorePath"] = ignore_source
            runs.append(run)
            for start in range(0, len(files), BATCH_SIZE):
                batch = files[start : start + BATCH_SIZE]
                code, stdout, stderr = run_eslint(node, entry, directory, batch, options)
                run["exitCode"] = max(run["exitCode"], code)
                try:
                    results = json.loads(stdout) if code in (0, 1) else None
                except ValueError:
                    results = None
                if not isinstance(results, list):
                    run["error"] = (stderr.strip() or stdout.strip())[-OUTPUT_LIMIT:]
                    break
                for result in results:
                    path = relative(Path(result.get("filePath", "")), root) if result.get("filePath") else "?"
                    if ignored(result):
                        skipped.append({"path": path, "reason": "ignored"})
                        continue
                    linted.append(path)
                    changed = task_lines.get(path) if task_lines is not None else None
                    for message in result.get("messages") or []:
                        if message.get("severity") == 2:
                            finding = {"path": path, "line": message.get("line"), "column": message.get("column"), "ruleId": message.get("ruleId"), "message": message.get("message")}
                            if changed is not None and finding["line"] is not None and finding["line"] not in changed:
                                run["preExistingErrorCount"] += 1
                                pre_existing.append(finding)
                            elif finding["ruleId"] in FORMATTING_RULES:
                                run["formattingErrorCount"] += 1
                                formatting.append(finding)
                            else:
                                run["errorCount"] += 1
                                findings.append(finding)
                        elif message.get("severity") == 1:
                            run["warningCount"] += 1
            errors += run["errorCount"]
            formatting_errors += run["formattingErrorCount"]
            pre_existing_errors += run["preExistingErrorCount"]
            warnings += run["warningCount"]

    unavailable = any(item["reason"] in ("no-config", "no-eslint", "no-node") for item in skipped)
    if any("error" in run for run in runs):
        status = "error"
    elif errors:
        status = "failed"
    elif formatting_errors:
        status = "formatting-only"
    elif linted:
        status = "passed"
    elif unavailable:
        status = "not-available"
    else:
        status = "no-files"
    return {
        "status": status,
        "lintedFiles": sorted(linted),
        "skippedFiles": sorted(skipped, key=lambda item: item["path"]),
        "runs": runs,
        "errorCount": errors,
        "warningCount": warnings,
        "errors": findings[:max_findings],
        "truncatedErrors": max(0, len(findings) - max_findings),
        "formattingRules": list(FORMATTING_RULES),
        "formattingErrorCount": formatting_errors,
        "formattingErrors": formatting[:max_findings],
        "truncatedFormattingErrors": max(0, len(formatting) - max_findings),
        "preExistingErrorCount": pre_existing_errors,
        "preExistingErrors": pre_existing[:max_findings],
        "truncatedPreExistingErrors": max(0, len(pre_existing) - max_findings),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository", required=True, help="Local checkout of the tested repository")
    parser.add_argument("--base", help="Base branch or commit of the task; its merge base with HEAD starts the changed files")
    parser.add_argument("--file", action="append", default=[], help="Changed file relative to the repository, instead of --base; repeatable")
    parser.add_argument("--committed-only", action="store_true", help="Stop the changed files at HEAD, without working-tree and untracked changes")
    parser.add_argument("--extension", action="append", default=[], help=f"Lintable extension, repeatable; default {' '.join(DEFAULT_EXTENSIONS)}")
    parser.add_argument("--max-findings", type=int, default=200, help="Errors, formatting errors, and pre-existing errors, listed at most; the rest are only counted")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repository = Path(args.repository)
    try:
        if bool(args.base) == bool(args.file):
            raise UsageError("pass either --base or at least one --file")
        root = Path(git(repository, "rev-parse", "--show-toplevel").strip()).resolve()
        if args.file:
            paths, merge_base, head, task_lines = [], None, git(root, "rev-parse", "HEAD").strip(), None
            for name in args.file:
                lexical = Path(os.path.normpath(root / name))
                path = lexical if lexical.is_relative_to(root) else lexical.parent.resolve() / lexical.name
                if not path.is_relative_to(root):
                    raise UsageError(f"{name} is outside the repository")
                paths.append(path.relative_to(root).as_posix())
        else:
            paths, merge_base, head = changed_files(root, args.base, args.committed_only)
            task_lines = changed_lines(root, merge_base, args.committed_only)
    except UsageError as error:
        print(str(error), file=sys.stderr)
        return 2
    extensions = tuple(sorted({item if item.startswith(".") else f".{item}" for item in (name.lower() for name in args.extension)})) or DEFAULT_EXTENSIONS
    result = {"repository": str(root), "base": args.base, "mergeBase": merge_base, "head": head, "workingTree": not (args.committed_only or args.file), "changedFiles": len(paths)}
    result.update(lint(root, paths, extensions, max(0, args.max_findings), task_lines))
    print(json.dumps(result, indent=2))
    return 1 if result["status"] in ("failed", "error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
