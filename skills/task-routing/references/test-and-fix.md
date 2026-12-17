# Review and repair

Split checking so the full test suite normally runs once and delegated code is read once:

1. The writer runs only the tests related to its change.
2. The coordinator checks from the file list that only allowed files changed, runs the full suite once without reading the diff, and verifies constraints. Return failures to the writer before any review.
3. When independent review is required, the examiner reads the diff. It does not run the suite, but may run one small check to confirm a suspected bug.
4. After fixes, the coordinator reruns the suite and the examiner checks the fixes.

The coordinator reads delegated code only if the examiner and writer disagree, a failure has no clear cause, or the user asks. When no independent review is required, the coordinator reviews the diff itself.

Use the resolver with the same activation flags and `--change docs|mechanical|fix|feature|refactor|security --rounds N` for review policy. Pass `--mandatory` when the project requires independent review. Minimal uses the suite and coordinator review, risk-based uses independent examination for features, major refactors and security-sensitive work, and strict examines every code writer. Honor stronger project requirements.

When required, resolve examiner and request an independent, read-only inspection of scope, behaviour, regressions, missing tests and constraints. Ask for actionable findings with evidence. If no independent route is available, report the gap and ask before proceeding. Keep suggestions separate from required fixes.

For required fixes, prefer a follow-up to the original writer while its route is still approved. Otherwise resolve fixer. Use the same number of completed fix rounds across workers. Pass `--repeated` for the same failure twice or `--incapable` when the writer reaches its limit. Use escalated-fixer on either signal or after the configured threshold (default two). Repeat step 4 after each repair. At stop (default three rounds) report unresolved issues. Pause before any fix that would violate a hard constraint.
