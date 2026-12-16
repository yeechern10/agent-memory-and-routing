# Resolve a route

The optional `memory-auditor` role requires `--deep-audit` after an explicit deep review request and local audit checks. Respect the audit skill's read-only scope. Ordinary work and standard audits skip this route entirely.

From the project root run `uv run --offline --no-project python -B "<skill-dir>/scripts/route.py" writer --cli codex --as-role coordinator`. Substitute the current orchestrator ID and reader, general, writer, examiner, fixer or escalated-fixer. The role assertion requires confirmed top-level ownership. Same-provider work is permitted. Pass actual `--running N --capacity N` for concurrent work.

Use `--manual` for a one-task request and `--require-worker` when the user explicitly requires delegation. For a specific choice supply `--task AGENT MODEL EFFORT`. For temporary session instructions pass `--session-route AGENT MODEL EFFORT` on affected roles. Resolve task, session, project and CLI default in that order. If selection is missing or incompatible, offer /routing-config. Ask before substituting any explicit model, effort or provider. Use standard service only.

For reuse supply a unique `--session ID` for this session and execution host. Check availability on the worker host, using its current workspace. Refresh via `--refresh` after account, CLI or host changes or owner request. Omit the session ID where a stable identity cannot be established. Catalogs describe capabilities, not effective launch settings.

A direct route stays local. A wait result pauses dispatch until capacity is available. On success pass the returned agent, model and effort to Orca. Follow the installed orchestration guide for recovery. Only after confirming a stopped worker or failed launch and resolving any partial writes, retry eligible availability, quota, authentication or effort failures with `--previous-stopped --attempt N` (last selected zero-based index plus one, starting at 1). Follow only approved routes. Ask if exhausted. Report unexpected fallback, failure or material deviation. Otherwise keep routing quiet. Use `--explain` on request and distinguish configured settings from worker-confirmed effective settings.
