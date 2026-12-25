"""Refuse at commit time a message that the pre-push gate would refuse (`setup/git-hooks/commit-msg`).

The verdict is the one of `review_approval.check_commit_messages`: it applies
to a checkout with a push URL of Agent Context, skips a merge commit, and
refuses a commit that changes a path needing review; a commit that changes only
exempt paths, or none, gets a warning. A `fixup!`, `squash!` or `amend!` commit
is not judged, since `rebase --autosquash` folds it before the push. An amend is judged on the paths of the
amended commit, a new commit on the staged ones. The pre-push gate stays
authoritative, so a check that cannot run prints why and lets the commit through,
and a case the hook cannot tell apart is judged the lenient way.

Exit status: 3 the message is refused; any other status lets the commit through.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Git sets this editor for a hook when the commit opens none; the message then keeps its `#` lines.
NO_EDITOR = ":"
SCISSORS = " ------------------------ >8 ------------------------"
# What `core.commentChar=auto` may pick.
AUTOMATIC_COMMENTS = tuple("#;@!$%^&|:")
# A new commit made this soon after HEAD can carry HEAD's author date, like an amend.
AMBIGUOUS_SECONDS = 5
REFUSED = 3


class HookError(RuntimeError):
    """Raised when the check cannot run."""


def git(root: Path, *arguments: str, check: bool = True):
    from script_helpers import run_git

    return run_git(root, *arguments, error=HookError, check=check)


def pushes_to_agent_context(root: Path) -> bool:
    import repository_identity
    import review_approval

    for remote in git(root, "remote").stdout.split():
        for url in git(root, "remote", "get-url", "--push", "--all", "--", remote).stdout.splitlines():
            repository = review_approval.push_github_repository(url)
            if repository and repository_identity.same_repository(repository, repository_identity.AGENT_CONTEXT_REPOSITORY):
                return True
    return False


def without_comments(message: str, comments: tuple[str, ...]) -> str:
    kept = []
    for line in message.splitlines():
        if line in [comment + SCISSORS for comment in comments]:
            break
        if not line.startswith(comments):
            kept.append(line)
    return "\n".join(kept)


def recorded_messages(root: Path, path: Path) -> list[str]:
    """The messages Git may record; the first one is judged when the commit opens an editor.

    An editor loses the comment lines and what follows the scissors line. Without one, the hook cannot see
    `--cleanup` on the command line, so the message is read both as written and stripped.
    """
    message = path.read_text(encoding="utf-8", errors="replace")
    comments, automatic = ("#",), False
    for key in ("core.commentString", "core.commentChar"):
        value = git(root, "config", "--get", key, check=False).stdout.rstrip("\n")
        if value:
            automatic = value == "auto"
            comments = comments if automatic else (value,)
            break
    stripped = without_comments(message, comments)
    # Under `auto` the hook cannot tell which lines are Git's, so it also reads the message without any of them.
    others = [without_comments(message, AUTOMATIC_COMMENTS)] if automatic else []
    if os.environ.get("GIT_EDITOR") != NO_EDITOR:
        return [stripped, *others]
    if git(root, "config", "--get", "commit.cleanup", check=False).stdout.strip() == "strip":
        return [stripped, *others]
    return [message, stripped, *others]


def amended_parents(root: Path) -> tuple[list[str], bool] | None:
    """The parents of HEAD when it may be being amended, and whether that is certain; else None.

    Git gives the hook the author of the commit being made: an amend keeps HEAD's.
    """
    head = git(root, "log", "-1", "--no-show-signature", "--date=raw", "--format=%P%x00%an%x00%ae%x00%ad", check=False)
    if head.returncode != 0:
        return None
    parents, name, email, date = head.stdout.rstrip("\n").split("\x00")
    author = (os.environ.get("GIT_AUTHOR_NAME"), os.environ.get("GIT_AUTHOR_EMAIL"))
    if author != (name, email) or os.environ.get("GIT_AUTHOR_DATE", "").removeprefix("@") != date:
        return None
    # A merge stays an amended merge, which is skipped.
    recent = time.time() - int(date.split()[0]) <= AMBIGUOUS_SECONDS and len(parents.split()) < 2
    return parents.split(), not recent


def changed_paths(root: Path, amended: list[str] | None) -> list[str]:
    """The paths of the commit being made, renames split as the gate reads them."""
    if amended == []:
        listing = git(root, "ls-files", "-z")
    else:
        listing = git(
            root, "diff", "--cached", "--name-only", "--no-renames", "--no-relative", "--ignore-submodules=none", "-z",
            *(amended[:1] if amended else []), "--",
        )
    return [path for path in listing.stdout.split("\0") if path]


def check(root: Path, message_file: Path) -> int:
    import classify_changed_paths
    import validate_commit_message

    if not pushes_to_agent_context(root):
        return 0
    messages = recorded_messages(root, message_file)
    # Git aborts an empty message itself; a reading without a subject cannot be the recorded one.
    messages = [message for message in messages if validate_commit_message.split_message(message)[0]]
    if not messages or validate_commit_message.split_message(messages[0])[0].startswith(("fixup! ", "squash! ", "amend! ")):
        return 0
    amended = amended_parents(root)
    parents, certain = amended or (None, True)
    merging = git(root, "rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).returncode == 0
    if merging or (parents is not None and len(parents) > 1):
        return 0
    # A case that may be a new commit or an amend is refused only when both readings are.
    readings = [changed_paths(root, parents)] if certain else [changed_paths(root, None), changed_paths(root, parents)]
    # A merge amended with a new author or date, or too soon, is not told apart from a new commit, so a new commit that
    # reuses the merge's subject right after it is left to the pre-push gate, as is the warning-only ambiguous case.
    if git(root, "rev-parse", "--verify", "--quiet", "HEAD^2", check=False).returncode == 0:
        subject = git(root, "log", "-1", "--no-show-signature", "--format=%s").stdout.rstrip("\n")
        if not readings[0] or validate_commit_message.split_message(messages[0])[0] == subject:
            return 0
    findings = [
        validate_commit_message.message_findings(
            [{"sha": "", "message": message, "parents": [], "paths": paths}], classify_changed_paths.requires_review
        )
        for message in messages
        for paths in readings
    ]
    refused = all(errors for errors, _ in findings)
    entries = next((errors + warnings for errors, warnings in findings if errors or warnings), [])
    if not entries:
        return 0
    details = "".join(f"\n  {error}" for error in entries[0]["errors"])
    if refused:
        print(f"Agent Context commit-msg: commit refused, the pre-push gate would refuse its message:{details}", file=sys.stderr)
        return REFUSED
    print(f"Agent Context commit-msg: warning, this message breaks the commit-message rules:{details}", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    try:
        if len(arguments) != 1:
            raise HookError("expected the message file as the only argument")
        return check(Path.cwd(), Path(arguments[0]))
    except Exception as exc:  # any failure of the check must let the commit through
        print(f"Agent Context commit-msg: the message was not checked: {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
