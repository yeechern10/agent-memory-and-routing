# Worker brief

Every worker brief is the same in both modes. Launch the worker with the guide that matches the resolver's `via` field: [Orca](dispatch-orca.md) or [direct](dispatch-direct.md).

For Memory Auditor use a read-only worker with no delegation or shared writes. Ask for the smallest useful set of findings, file:line references and proposed changes. Never grant write access to satisfy a fallback.

Pass the resolver's approved settings. Default to three concurrent workers bounded by the preset and the capacity the guide reports. Count existing workers before each start. Only parallelize independent files, index access and resources. Use current checkout for independent work. Serialize overlapping edits. Isolate experiments.

Provide the plan section or task ID, goal, allowed paths, missing context, applicable hard constraints and acceptance checks. Keep readers and examiners read-only. Ask writers to run only the tests related to their change, and examiners to review the diff without running the full suite. Require direct work without delegation or shared memory writes. Preserve user edits. Require explicit authorization for commits, pushes, merges or destructive operations. Use fake clients and isolated tests. Include these requirements only where missing from verified worker context.

Ask for a compact outcome, changed files, evidence and limitations (about 100–200 tokens). Request excerpts only to investigate failures or satisfy an explicit request.
