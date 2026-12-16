---
name: memory-audit
license: MIT
description: Audit the current project's Markdown memory on explicit request using offline, read-only checks.
---

# Memory audit

Replace `<skill-dir>` with the directory containing this SKILL.md. Run commands from the target Git project root.

Run from the project root when the owner asks for an audit.

```powershell
uv run --offline --no-project python -B "<skill-dir>/scripts/memory_audit.py"
```

Default output gives severity counts and up to ten actionable findings, errors first. Use `--verbose` for all findings, `--only plans` to scope the audit, or `--tokens` for estimated startup inputs and optional memory. Exit 1 indicates errors.

- **ERROR** indicates a duplicate or missing plan number, broken required local reference, or missing required memory.
- **WARN** requests review of stale pointers, malformed records, broken optional links, missing metric evidence, or budget overruns. Verify possible completed todos against their evidence.
- **INFO** describes unavailable evidence or candidates for review.
- **PASS** reports evidence verified locally. Tracker acceptance and the meaning of decisions require their own evidence.

Reuse context already loaded. Inspect only the findings and matching source sections needed to interpret them. On an explicit deep audit request, offer semantic PRD-to-todo coverage review and use the relevant requirements and work items. Keep audit output ephemeral and give the coordinator only meaningful follow-ups for todo.

For `--tokens`, pass `--global-path "PATH"` for the user's chosen rules file or `--no-global` if they skipped rules. Otherwise the default is `~/.agents/GLOBAL.md`. Relative paths start at the project root. Missing rules are reported as unavailable. Never create a rules file during audit.

## Optional Memory Auditor

Ordinary audits end with local review. Only a confirmed top-level coordinator may consider delegation after the local checks above, when the owner explicitly requests a deep audit and a bounded historical question still justifies the extra tokens. If task-routing is installed, use that skill and resolve `memory-auditor --deep-audit --cli codex --as-role coordinator` through its `scripts/route.py` (substitute the current CLI and installed path). Respect automatic mode. Add `--manual` only for explicit one-task delegation. If routing is unavailable or direct, review locally. Never substitute a general reader for a disabled auditor.

For a worker route, require read-only access and prohibit delegation. Use the approved agent, model and effort. If read-only scope cannot be established, keep the review local. Give the worker only the unresolved question and relevant references. Require concise findings with file and line evidence and proposed corrections. The coordinator checks the cited files against the current revision and owns all edits. A worker report alone authorizes no writes.

Review archival on request or after a demonstrated performance problem. Use `--only archive --verbose` to list historical plan candidates. Keep the completion log indefinitely. Before cleanup, consolidation or archival, preview the affected entries, date and link preservation, and recovery source. Apply changes only after owner approval. Check inbound links and verify that Git or tracked Markdown can recover the original material.
