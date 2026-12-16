# Agent memory and routing

Keep project decisions and tasks in Git-tracked Markdown. Use the memory skills on their own, or add optional Orca routing to choose workers by provider, model and effort.

## Install

From your target project, with Git and Node.js installed, review the [Agent Skills](https://agentskills.io/specification) collection and install using the [skills CLI](https://github.com/vercel-labs/skills).

```sh
npx skills add yeechern10/agent-memory-and-routing --list
npx skills add yeechern10/agent-memory-and-routing --skill '*'
```

Select your agent when prompted. To install only the memory skills for Codex in the current project, use

```sh
npx skills add yeechern10/agent-memory-and-routing --skill memory-init memory-manager memory-audit --agent codex --copy -y
```

The scripts use Git and Python 3.12+ with [uv](https://docs.astral.sh/uv/). Install Python locally before running offline commands. There are no third-party Python dependencies. Restart the host if needed for skill discovery. Invocation syntax varies by host. Ask for the skill by name if slash commands are unavailable.

## Try it

| Skill | Example request |
| --- | --- |
| [memory-init](skills/memory-init/SKILL.md) | Set up .agent memory for this project. Preserve existing records. |
| [memory-manager](skills/memory-manager/SKILL.md) | Add a task to existing plan 001 to check the build. |
| [memory-audit](skills/memory-audit/SKILL.md) | Check plan links and estimate startup tokens. |
| [routing-config](skills/routing-config/SKILL.md) | Draft a balanced preset for my selected providers. Show me before saving. |
| [task-routing](skills/task-routing/SKILL.md) | Explain the writer route for this task without dispatching. |

Start with memory-init. The agent reads your selected rules, runs a bundled helper to create the five core memory files and startup guides (AGENTS.md and CLAUDE.md), then fills in the project details and checks the result. Rerun memory-init to repair an incomplete setup. Existing notes and text outside managed blocks are preserved. Doctor is read-only. Runtime loading depends on the host. Keep .agent/context.md and the Open section of todo.md small. For a plan such as .agent/plans/active/001-build.md, numbered tasks use a stable ID such as [001.1]. Once verified, the coordinator can close that ID in one command. The helper appends to done.md and removes the open entry. Retry the same ID after interruption. Review changes before committing. Keep secrets and private context out of shared memory.

Routing defaults to local execution. Provider discovery and delegation require a compatible Orca CLI and a host with orchestration support. The resolver selects a route. The coordinator controls dispatch, reviews worker output and owns shared writes. Presets and CLI defaults live under `~/.agents/routing/`. Project selections live in `agent-routing/` under the Git common directory shared by worktrees. Workers can consume provider quotas or incur charges. The optional deep memory auditor defaults off.

When routing-config is installed, memory-init asks once per setup or repair whether to load a saved preset for the current CLI, create one, or skip. Skip keeps your settings. Loading a preset leaves automatic routing unchanged. Ask for memory-only setup to omit the question. Doctor never prompts for routing.

## Global rules

Ask memory-init to use a specific file, for example `Use memory-init with rules at docs/team-rules.md`. Relative paths start at the project root. Without a selection it checks `~/.agents/GLOBAL.md`. If the selected file is missing, choose whether to create it from [GLOBAL.md.example](skills/memory-init/GLOBAL.md.example) or skip. A custom path replaces the default even when the custom file is missing. No rules are created during installation or audits.

## Verify locally

From this checkout, run `uv run --offline --no-project python -B tests/smoke.py`. To check installed copies, append the path to the installed skills directory. The test uses a temporary Git repository, checks duplicate completion, audits plan references and resolves direct routes without contacting model providers.

## License

[MIT](LICENSE) Copyright (c) 2026 yeechern10. Each skill includes a copy of the license.
