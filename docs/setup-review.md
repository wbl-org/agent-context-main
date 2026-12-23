# Setup review

[`scripts/setup_review.py`](../scripts/setup_review.py) reviews the local Claude Code setup of one workstation from its own transcripts. It ranks the switches that look worth making. It changes nothing: every proposal is for the user to decide, and the script writes only the `--output` file.

```text
python scripts/setup_review.py                      # ranked list, last 14 days
python scripts/setup_review.py --days 14 --json --output review.json
python scripts/setup_review.py --instruction-budget # adds this checkout's bundle budget findings
```

Options:

- `--projects-root` (default `~/.claude/projects`) sets where the transcripts are read, subagent transcripts included.
- `--settings` (repeatable, default `~/.claude/settings.json`) names the settings files whose `skillOverrides` are honored: a skill set to any value other than `on` is not proposed again.

Exit status 2 means the transcript root or a settings file cannot be read.

## What it measures

| Measure | Source | Read it as |
| --- | --- | --- |
| Startup tokens | Input, cache-write and cache-read tokens of the first response of each main session whose first response falls in the window. The parts are the bytes of the instruction files and of the initial skill listing loaded before that response. | The fixed cost every session pays before its first answer. A proposal appears above 60,000 median tokens over at least 3 sessions. |
| Skills never used | Skills listed to the model in the window that no Skill call, invoked-skill record or slash command named; a built-in command such as `/compact` is not a skill and is not counted | Offered, not used. A rare skill can still be required. |
| MCP servers never called | Servers whose tools were offered (deferred or in the request) with no call in the window. Servers the client provides (`ccd_`, `Claude_*`, `mcp-registry`, `visualize`, `terminal`, `claude-code-remote`, session ids) are counted but not proposed. | Each one costs tool definitions and its start-up. |
| Refusals by rule | Shell-guard entries, the refusal classes of `claude_transcripts.ERROR_CLASSES` (permission, sandbox, user decline…), and hook blocks by event and script. The count of refusals met again in the same transcript is kept too. | A rule refused 5 or more times, or met again 3 or more times in one transcript, may be unclear or misplaced. |
| Hook time | Duration of every hook run by event and script, its p95, its total, and its failed runs | Tool hooks have a p95 budget of 200 ms; other hooks have 2 s. |

`--instruction-budget` adds the findings of [`measure_instruction_budget.py`](../scripts/measure_instruction_budget.py), which measures the static instruction bundles of this checkout, not observed loads.

The report holds only counts, durations, byte sizes, and the names of skills, MCP servers, hook scripts, instruction files and rules. It never includes message text, tool input or output, or a workstation path. The transcript reading reuses [`claude_transcripts.py`](../scripts/claude_transcripts.py) and the window and shell-guard parsing of [`correction_miner.py`](../scripts/correction_miner.py).

## Acting on a proposal

Proposals come most useful first. The weight only orders them. Each names its evidence and the switch to consider:

- **Skill**: for a workstation-only skill, set `skillOverrides` to `"off"` or `"name-only"` in `~/.claude/settings.json`. A plugin skill is managed through `/plugin`; an `anthropic-skills:*` skill comes from claude.ai and is managed in its capabilities settings. A managed Agent Context skill can be rare yet required: check its route in `.agents/routing.json` first. Change it in Agent Context through `agent-context-maintainer` (`skill-updater` for the skill), never only in local settings.
- **MCP server**: turn it off for the project with `/mcp`, which writes `disabledMcpServers` in `~/.claude.json`. Servers in `.mcp.json` use `disabledMcpjsonServers`. For a claude.ai connector, use its connector settings; `disableClaudeAiConnectors` turns every claude.ai connector off.
- **Refusal or hook**: a repeated refusal, a failing hook, or a slow hook managed by Agent Context goes to `github-issue-reporter`, or to the weekly [learning loop](learning-loop.md) when the miner already counts its cluster.
- **Startup or instruction budget**: trim the largest startup parts, or reduce the bundle through `agent-context-maintainer` ([instruction context budget](instruction-context-budget.md)).

The [learning loop](learning-loop.md) owns automatic changes for repeated corrections and errors. The setup review only reports what the workstation offers and pays for, so the user can decide.
