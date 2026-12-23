# Mirrored skills

Each directory contains the complete persisted mirror of the corresponding installed skill source. The authoritative inventory is the aggregate of the generic [`../manifest.yaml`](../manifest.yaml) and the protected repository-specific manifest extensions it declares.

A mirror update is complete only when the complete directory matches the validated writable source, every changed path has been persisted and reread, and the resulting repository head is verified. A mirrored source is not proof that the skill is installed in a user's Skill library.

Do not maintain a competing skill list, repository membership, status, or workflow description here. Update the owning generic or protected manifest and regenerate the deterministic lock instead.
