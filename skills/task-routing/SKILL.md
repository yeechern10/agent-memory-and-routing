---
name: task-routing
license: MIT
description: Resolve and supervise bounded delegation for a confirmed top-level orchestrator on explicit request or when automatic routing is enabled.
---

# Task routing

Replace `<skill-dir>` with the directory containing this SKILL.md. Run commands from the target Git project root.

Workers, subagents, forks and uncertain roles work directly. Only one top-level coordinator may route. Automatic routing starts off and turns on for the CLI when a preset is loaded unless the user chooses manual mode. An explicit /task-routing or delegation request applies to one task and leaves the saved mode intact.

Use shell commands for deterministic work. Keep design, unclear requirements, complex debugging, integration, shared writes and final verification in the main session. Reuse verified context and codemap pointers. Delegate only independent, bounded work with clear checks when the benefit covers startup, briefing and review. Avoid discovery otherwise.

1. Resolve the [role and settings](references/model-selection.md) locally. Respect explicit user choices and project protections.
2. Use the host Orca orchestration instructions and [dispatch guidance](references/worker-templates.md). If host instructions or worker capabilities are unavailable, stay local and report the limitation.
3. Inspect every changed file and verify evidence through [review and repair](references/test-and-fix.md). Keep a single coordinator-owned round count.
