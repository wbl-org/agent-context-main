# Uploaded ZIP intake

## Uploaded ZIP intake

When the user uploads a ZIP and asks to install, validate, or prepare a skill:

1. Inspect the archive and count `SKILL.md` entrypoints.
2. If it contains more than one skill, stop and explain that this intake flow supports one skill per archive.
3. If it contains exactly one skill, unpack it and run the bundled validators against that saved source.
4. If validation fails, report the errors and do not return a package.
5. If validation succeeds, repackage the single validated skill as exactly `skill.zip` and inspect the archive.

`python scripts/intake_skill_archive.py <archive.zip> --work-dir <empty-dir>` performs these steps and prints the result as JSON. It also refuses an archive with unsafe paths, names ending in a dot or a space, symbolic links, encrypted members, file or directory names that differ only by case, or more files or bytes than its limits, and exits 1 when the intake is blocked or the skill is invalid; a member it cannot read removes what was unpacked and exits 2. When the repository-managed local setup installs skills, add `--no-package` and install through that setup instead of returning `skill.zip`.

Do not ask normal skill-definition questions before inspecting an uploaded archive.
