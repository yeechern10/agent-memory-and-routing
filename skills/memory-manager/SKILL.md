---
name: memory-manager
license: MIT
description: Record requested features and bug fixes before work, close verified tasks, migrate progress.md and recover interrupted updates.
---

# Memory manager

Replace `<skill-dir>` with the directory containing this SKILL.md. Run commands from the target Git project root.

The main coordinator owns shared writes. Workers and uncertain roles return findings, evidence and suggested changes only. Never delegate from this skill. The coordinator flag is an explicit assertion of role, not authentication.

## Record requests first

For each requested feature or bug fix, including small fixes and new requests mid-task, the coordinator must add or reuse an Open todo before implementing or dispatching it. Reuse the current Open list. Match by intent across plan tags, avoid duplicates on retries and keep separate deliverables distinct. Questions and exploratory discussion alone do not create work.

Use the existing plan number when applicable. Without a detailed plan, use `Misc` immediately. Do not create a plan solely for tracking. If a plan is added later, retag the existing item once with a free task ID. Keep blocked or interrupted work open. Close verified Misc work using the exact Open line in the close procedure below.

```sh
uv run --offline --no-project python -B "<skill-dir>/scripts/task.py" add Misc "Fix duplicate receipt totals"
```

## Numbered tasks

For a confirmed coordinator only, after verifying the request and project root, run one of these immediate writes. Use the ID returned by add. Check completion evidence before done. Use a unique plan file such as .agent/plans/active/001-example.md and an existing .agent/todo.md with a ## Open heading.

```sh
uv run --offline --no-project python -B "<skill-dir>/scripts/task.py" add 001 "Verify the example"
uv run --offline --no-project python -B "<skill-dir>/scripts/task.py" done 001.1 --summary "Verified the example"
```

## Review and legacy updates

1. Reuse the current context and Open items. Review the diff, task evidence and applicable hard constraints. Keep blocked or unverified items open and report what is missing. Skip logging when no durable work occurred.
2. Reconcile overlapping worker proposals against the current branch and working files. Update status.md only when the milestone, blockers or current state change, within ten lines. Update context for runtime changes, decisions for rationale, metrics for verified baseline runs and codemap for verified locations. Link evidence where useful. Keep unrelated entries intact.
3. From the project root use `uv run --offline --no-project python -B "<skill-dir>/scripts/memory.py"` followed by the arguments below. Requires Python 3.12+. Preview first. After checking the proposed paths and inputs, repeat with `--coordinator --apply TOKEN`. The release tools share a local writer lock. If a legacy writer left `.agent/.memory-manager.lock`, confirm no writer is active before removing it. Serialize direct Markdown edits as well.
4. For stable IDs, retry `task.py done ID` with the same optional summary through uv. For legacy updates use `close --verified --day YYYY-MM-DD --plan 001 --description "Short description."` with the exact completion date, tag and wording. Include `--todo "exact full unchecked line"` for a matching Open item. Use Misc for unplanned work. The helper can finish removing an item after an interrupted append.
5. Verify the changed paths and the relevant Open item. Check the latest entry only if needed. Report the outcome and any pending checks.

## Migration

For plan lookup, match the permanent number across `plans/active/`, `plans/done/`, `plans/deprecated/` and legacy files under `plans/`. Reconcile duplicate numbers before retrying. Preview again after a plan moves.

Use `tag-todos` to add `[Misc]` to untagged dated entries under `## Open` in bulk. Review assignments and directly replace placeholders for known plans. Example: `- [ ] 2026-12-15 [001] Verify migration.` Keep the same tag when appending the result to done.md.

For a project still using progress.md, run `migrate` first. Review the Status preview and entry count. The helper preserves legacy links, summaries and existing tags, assigns Misc to untagged entries, and converts newest-first history to chronological order. Reconcile ambiguous formats or conflicting targets manually. Check the resulting history against the source once. Retain the legacy source for recovery and stop writing to it after conversion. Use the split files for subsequent closeouts. Never apply migration in unrelated projects.
