# Skill Design Patterns

Use this catalog to select proven patterns without turning every skill into the same oversized workflow.

## Contents

- Selection rule
- 1. Trigger-focused frontmatter
- 2. Compact control plane
- 3. Explicit modes and decision points
- 4. Source hierarchy and target resolution
- 5. Capability and dependency preflight
- 6. Mutation boundaries and approval gates
- 7. Transactional and stateful workflows
- 8. Minimal complete change
- 9. Verification loop
- 10. Evidence-based completion
- 11. Failure recovery
- 12. Progressive loading and resource economy
- 13. Router and composition skills
- 14. Output comprehension anchors

## Selection rule

For each candidate pattern, ask:

1. Does the skill repeatedly need it?
2. Does it prevent a realistic failure or ambiguity?
3. Is it reusable beyond the current task?
4. Does it belong in the skill rather than repository documentation, project memory, or a user preference?
5. Can it be stated once without duplicating another module?

Include the pattern only when the answers support it.

## 1. Trigger-focused frontmatter

Use a precise `description` that states both the capability and concrete activation situations. Include task words, file types, systems, or user intents that reliably distinguish the skill from neighboring skills. Do not use the body to compensate for a vague description.

Use `compatibility` only for real environment requirements such as Git, Docker, network access, or a specific host application.

## 2. Compact control plane

Use `SKILL.md` as a router and policy summary when the workflow is substantial:

- identify the source-of-truth guide;
- state modes and dispatch rules;
- summarize non-negotiable safety constraints;
- link directly to focused reference modules;
- avoid copying long reference sections into the entrypoint.

For a small skill, keep the whole workflow in `SKILL.md` instead of creating unnecessary references.

## 3. Explicit modes and decision points

Use named modes when one skill supports materially different operations, such as:

- read versus write;
- create versus edit;
- direct execution versus proposal-only;
- normal workflow versus failure recovery;
- task execution versus guide maintenance.

State how to choose a mode and which rules differ. Do not invent modes for cosmetic variations.

## 4. Source hierarchy and target resolution

For context-dependent work, define the evidence order before action. Common ordering is:

1. exact user-supplied target;
2. saved local or repository source;
3. repository instructions and bundled references;
4. authorized internal connectors;
5. current official public documentation when external facts matter;
6. general knowledge only when it cannot conflict with verified sources.

Resolve repository, branch, issue, document, design, or file identifiers before mutating anything. Prefer exact identifiers over broad search. Ask only after available sources cannot resolve a blocking ambiguity.

## 5. Capability and dependency preflight

Tool-backed skills should state what the tools can and cannot do. Before action:

- verify the required tool, connector, authentication, target, and supported operation;
- stop or offer a supported alternative when a requested operation is unavailable;
- do not fabricate an unsupported workaround;
- preserve returned state such as transaction IDs, page arrays, blob SHAs, branch heads, or pagination tokens.

Use deterministic scripts for fragile repeated checks when they materially reduce error.

## 6. Mutation boundaries and approval gates

Separate read-only discovery from permanent changes. Define:

- which actions are allowed without confirmation;
- which actions require explicit user approval;
- what is destructive, irreversible, externally visible, or scope-expanding;
- whether one up-front approval covers a known batch;
- how to cancel or roll back a draft transaction.

Before mutation, show or verify intended scope. After mutation, verify the saved result before claiming completion.

## 7. Transactional and stateful workflows

When an API or process is stateful, use an explicit transaction sequence:

1. start or fetch current state;
2. preserve the returned identifier and version;
3. batch compatible operations;
4. preview or compare the result;
5. commit only under the required approval rule;
6. cancel or clean up abandoned drafts;
7. restart from fresh state after a failed commit.

For Git or file updates, use current branch heads and blob SHAs to avoid overwriting concurrent changes.

## 8. Minimal complete change

Prefer the smallest complete change that satisfies the request. This means:

- no unrelated cleanup;
- no premature refactor;
- no partial patch that leaves the requested behavior broken;
- no default staging or mutation of unrelated user work;
- explicit preservation of existing contracts, layout, or history unless the user requests change.

For template-backed skills, clone or import the retained asset and preserve its visual or structural system rather than recreating generic defaults.

## 9. Verification loop

Use **resolve → read → act → verify → report** as the default execution spine.

Verification should match the output type:

- code: targeted tests, static checks, final diff, and branch-head revalidation;
- documents and slides: render, inspect, iterate, and verify layout;
- spreadsheets: inspect formulas, references, formats, and error cells;
- connector writes: reread the saved object and compare key fields;
- skill updates: reopen files, inspect the diff, validate, package, inspect the archive.

Do not substitute tool success for result verification.

## 10. Evidence-based completion

Define what the final response must prove. Distinguish:

- discovered versus inferred information;
- proposed versus persisted changes;
- local edits versus remote writes;
- tests run versus checks unavailable;
- package created versus package installed;
- complete versus partial work.

Never claim a state transition that was not observed.

## 11. Failure recovery

Skills that run scripts, mutate state, or delegate to other skills should include a recovery path:

- identify the failed step and root cause;
- preserve the last safe checkpoint;
- correct the durable instruction, script, or dependency assumption when appropriate;
- avoid repeating destructive actions blindly;
- resume the original authorized task when safe.

Do not treat external denial, missing credentials, or platform unavailability as an internal skill defect unless handling was incorrect.

## 12. Progressive loading and resource economy

Use supporting files only when they improve repeatability, reliability, or context efficiency:

- `references/` for detailed policies, schemas, examples, or mode-specific guides;
- `scripts/` for deterministic or fragile operations;
- `assets/` for templates, retained references, icons, or output inputs;
- `agents/openai.yaml` for ChatGPT UI metadata.

Avoid placeholder resources, empty directories, nested reference chains, duplicate examples, caches, and generated artifacts.

## 13. Router and composition skills

A router skill should be intentionally narrow:

- trigger only on its explicit selection condition;
- locate and read the advertised target capability;
- delegate rather than duplicate the target workflow;
- stop clearly when the target capability is unavailable;
- avoid recursively reading itself.

Composed skills should state which delegated skill owns each responsibility and which approval or safety rule takes precedence.

## 14. Output comprehension anchors

A user or agent should be able to determine from the skill:

- accepted inputs;
- expected outputs;
- operational basis or tools used;
- important boundaries and limitations;
- at least one representative usage example when behavior is not obvious.

These anchors improve predictability without requiring a long tutorial.
