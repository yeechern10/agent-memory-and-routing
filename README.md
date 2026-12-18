# Agent memory and routing

Keep project decisions and tasks in Git-tracked Markdown. Use the memory skills on their own, or add optional routing to choose workers by provider, model and effort. Workers start through Orca or directly through the Claude Code, Codex or Antigravity CLI in headless mode.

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

The coordinator records each requested feature or bug fix in `.agent/todo.md` before implementation or delegation. Existing Open items are reused. Work without a plan gets `[Misc]`. Questions alone do not create tasks. Rerun memory-init to refresh existing project guides. This behavior depends on the host following those instructions.

| Skill | Example request |
| --- | --- |
| [memory-init](skills/memory-init/SKILL.md) | Set up .agent memory for this project. Preserve existing records. |
| [memory-manager](skills/memory-manager/SKILL.md) | Add a task to existing plan 001 to check the build. |
| [memory-audit](skills/memory-audit/SKILL.md) | Check plan links and estimate startup tokens. |
| [routing-config](skills/routing-config/SKILL.md) | Draft a balanced preset for my selected providers. Show me before saving. |
| [task-routing](skills/task-routing/SKILL.md) | Explain the writer route for this task without dispatching. |

Start with memory-init. The agent reads your selected rules, runs a bundled helper to create the five core memory files and startup guides (AGENTS.md and CLAUDE.md), then fills in the project details and checks the result. Rerun memory-init to repair an incomplete setup. Existing notes and text outside managed blocks are preserved. Doctor is read-only. Runtime loading depends on the host. Keep .agent/context.md and the Open section of todo.md small. For a plan such as .agent/plans/active/001-build.md, numbered tasks use a stable ID such as [001.1]. Once verified, the coordinator can close that ID in one command. The helper appends to done.md and removes the open entry. Retry the same ID after interruption. Review changes before committing. Keep secrets and private context out of shared memory.

Routing defaults to local execution. Workers start in one of two modes, saved once per CLI:

- **Orca.** Orca finds the installed agents and models, and the coordinator dispatches through Orca's orchestration.
- **Direct.** `task-routing/scripts/worker.py` starts `claude -p`, `codex exec` or `agy -p` in the background with the chosen model and effort, then waits for, reads and stops the run. Models come from Codex's and Antigravity's own lists and from `routing-config/models.json`. Readers and examiners cannot edit files: Claude gets only its read tools, and Codex runs in its read-only sandbox. Antigravity is not used for read-only roles until its read-only mode is verified. Runs are logged under `~/.agents/routing/runs/`, outside the project.

Until you choose, Orca is used when it is available and direct mode otherwise. Saved presets work in both modes. The resolver selects a route and names the mode. The coordinator controls dispatch, runs the full tests and owns shared writes. When the preset requires an independent examiner, the examiner reads the code and the coordinator acts on its report. Presets and CLI defaults live under `~/.agents/routing/`. Project selections live in `agent-routing/` under the Git common directory shared by worktrees. Workers can consume provider quotas or incur charges. The optional deep memory auditor defaults off.

When routing-config is installed, memory-init asks once per setup or repair whether to load a saved preset for the current CLI, create one, or skip. **Loading a preset enables automatic routing across that CLI** for projects with an applicable preset. Use `load NAME --manual` to load with automatic routing disabled, or `off` to disable it afterwards. Saving alone and skipping preserve the current mode. Ask for memory-only setup to omit the question. Doctor never prompts for routing.

### Routing templates

With task-routing installed, rerun memory-init once to update existing startup guides. The coordinator checks routing when starting or resuming a stage, including when only verification remains. Review uses the whole change, so a feature implemented in a previous session still receives the preset's feature review.

With automatic routing active, the coordinator splits mixed stages into design, implementation and review. Substantial implementation goes to a writer by default and independent research goes to a reader. The coordinator explains exceptions, keeps small deterministic tasks local and requests an independent examiner when required by the preset. Dispatch depends on the host agent following the skill. The resolver only returns a decision.

routing-config includes a terminal wizard for these choices. After a template it shows an editable table of four rows, and its Custom starts from Balanced. When Orca is available, its first page asks how to start workers. In Orca the coordinator opens it in a new terminal and receives a short result. Elsewhere run `scripts/wizard.py --cli claude` from the installed skill with uv, using your orchestrator ID. Run that command from the project root. Nothing is written before you choose Apply. The chat flow remains available.

Choose **Custom** for four model and effort selections. Pick one for reading, one for writing and fixing, one for examining, and one for escalated fixes. Supported hosts show clickable choices. Text-only hosts accept four short answers together. Custom uses Balanced review and worker limits and keeps memory auditing local. Ask for advanced settings to adjust individual roles.

New drafts use the selected providers' available models and effort levels. With two or more providers, the examiner tries a different provider than the writer's first. Existing presets stay unchanged. These preferences do not guarantee a particular price or quota saving. Older installed versions reject presets saved without the general role, so update every project that shares presets.

| Role | Economy | Balanced (default) | Quality |
| --- | --- | --- | --- |
| Reader | Light, low | Light, medium | Standard, medium |
| Writer and fixer | Standard, low | Standard, medium | Advanced, medium |
| Examiner | Standard, low | Standard, medium | Advanced, high |
| Escalated fixer | Standard, medium | Advanced, medium | Advanced, high |
| Maximum workers | 2 | 3 | 4 |
| Review | Minimal | Risk-based | Strict |

Each provider's light, standard and advanced model is named in [models.json](skills/routing-config/models.json), with the list prices that order the wizard's model lists. Review warnings before saving. Missing or ambiguous models and unavailable effort levels leave that provider out of the affected role. An empty role runs locally. You can choose a verified replacement manually.

**When a new model is released**, add its price to `models.json` in the routing-config skill. Change a tier there to use the model in templates. A tier can be an exact ID or a family word such as `sonnet`. If a word matches two models and neither ID is the word itself, templates skip that provider with a warning, so set the exact ID instead. Existing presets stay as they are.

## Global rules

Ask memory-init to use a specific file, for example `Use memory-init with rules at docs/team-rules.md`. Relative paths start at the project root. Without a selection it checks `~/.agents/GLOBAL.md`. If the selected file is missing, choose whether to create it from [GLOBAL.md.example](skills/memory-init/GLOBAL.md.example) or skip. A custom path replaces the default even when the custom file is missing. No rules are created during installation or audits.

## Verify locally

From this checkout, run `uv run --offline --no-project python -B tests/smoke.py`. To check installed copies, append the path to the installed skills directory. The test uses a temporary Git repository, checks duplicate completion, audits plan references and resolves direct routes without contacting model providers.

## License

[MIT](LICENSE) Copyright (c) 2026 yeechern10. Each skill includes a copy of the license.
