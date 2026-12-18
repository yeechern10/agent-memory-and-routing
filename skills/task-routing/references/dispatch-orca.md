# Dispatch through Orca

Use when the resolver returns `"via": "orca"`. Write the brief as described in [worker brief](worker-templates.md).

1. Use the orchestration skill for the active host. Pass the resolver's approved agent, model and effort.
2. Bound concurrency by the preset and Orca capacity. Count existing workers before each start.
3. Use isolated worktrees for overlapping edits if they are worth the overhead.
4. Keep the dispatch ID and follow Orca's receipt.
5. Follow the installed orchestration guide for recovery. Before a retry, confirm the worker stopped or failed to launch, and resolve any partial writes. Then resolve again with `--previous-stopped --attempt N` (see [model selection](model-selection.md)).
