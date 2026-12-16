# Review and repair

The coordinator reviews the actual diff, runs applicable deterministic checks and verifies constraints. Use the resolver with the same activation flags and `--change docs|mechanical|fix|feature|refactor|security --rounds N` for review policy. Pass `--mandatory` when the project requires independent review. Minimal uses checks and coordinator review, risk-based adds independent examination for features, major refactors and security-sensitive work, and strict examines every code writer. Honor stronger project requirements.

When required, resolve examiner and request an independent, read-only inspection of scope, behaviour, regressions, tests and constraints. Ask for actionable findings with evidence. If no independent route is available, report the gap and ask before proceeding. Keep suggestions separate from required fixes.

For required fixes, prefer a follow-up to the original writer while its route is still approved. Otherwise resolve fixer. Use the same number of completed fix rounds across workers. Pass `--repeated` for the same failure twice or `--incapable` when the writer reaches its limit. Use escalated-fixer on either signal or after the configured threshold (default two). Reverify after each repair. At stop (default three rounds) report unresolved issues. Pause before any fix that would violate a hard constraint.
