---
name: task-routing
license: MIT
description: Use before implementing features, resuming stages or plans, or starting independent research when automatic routing is on. Also use for explicit delegation requests.
---

# Task routing

Replace `<skill-dir>` with the directory containing this SKILL.md. Run commands from the target Git project root. On a sandboxed host such as Codex, run these scripts with escalated permissions. They use Orca, the provider CLIs, uv's cache and `~/.agents/routing`, which a sandbox can hide.

**Stage entry.** Before starting or resuming a stage or plan, read only enough to identify the deliverable and remaining work. When active, run the resolver before edits or acceptance checks. Use `--work implementation` for substantial code still to write, `--work research` for independent investigation, or `--work review` when checking existing work. Classify the entire change, including work from earlier sessions. A working prototype with new behavior is a feature even in a design stage. Reuse a completed independent review only if the reviewed work is unchanged.

Workers, subagents, forks and uncertain roles work directly. Only one top-level coordinator may route. Automatic routing starts off and turns on for the CLI when a preset is loaded unless the user chooses manual mode. An explicit /task-routing or delegation request applies to one task and leaves the saved mode intact.

When active, split each task by its deliverables before editing, including resumed work. Keep planning, architecture, integration, shared memory, final verification, small edits and deterministic checks local. A stage containing design can still have a separate implementation task.

1. **Delegate by default.** Give a writer substantial implementation such as a working prototype, feature or multi-file repair. Give a read-only reader independent research with a concrete question. Define allowed paths and acceptance checks. Resolve each bounded assignment using [model selection](references/model-selection.md). Reuse context and avoid duplicate investigations.
2. **Act on the result.** For dispatch, launch the approved worker with the guide that matches the resolver's `via` field, [Orca](references/dispatch-orca.md) or [direct](references/dispatch-direct.md), and read only that guide. Both share the [worker brief](references/worker-templates.md). Track the receipt or run ID. A route lookup alone starts nothing. Wait at capacity. Respect user instructions, host limits and direct choices. If substantial work stays local, briefly state the specific reason, such as an inseparable edit or an unavailable worker. Follow explicit worker requirements and approval gates.
3. **Check review before completion.** Follow [review and repair](references/test-and-fix.md) even for locally written code. When independent review is required, run the full tests, then dispatch a separate read-only examiner and act on its findings before closing the task. Leave reading the delegated diff to the examiner. Keep one coordinator-owned repair count.
