# Dispatch directly

Use when the resolver returns `"via": "direct"`. Write the brief as described in [worker brief](worker-templates.md). Replace `<skill-dir>` with the directory containing this skill's SKILL.md. Run every command from the project root. Each command prints one JSON line.

1. **Write the prompt file.** Save the brief outside the project, for example in a temporary folder. The script copies it into the run folder.
2. **Count running workers.** Run `uv run --offline --no-project python -B "<skill-dir>/scripts/worker.py" status --count`. Pass the `running` value as the resolver's `--running`.
3. **Start.** Run `uv run --offline --no-project python -B "<skill-dir>/scripts/worker.py" start --cli CLI --as-role coordinator --role ROLE --agent AGENT --model MODEL --effort EFFORT --prompt-file FILE`, using the resolver's role, agent, model and effort. Add `--timeout SEC` (default 1800) when needed. Give a Claude writer test commands with `--allow "COMMAND"` (repeatable). The script refuses at the preset's capacity, inside a worker, or when the CLI is missing. It prints the run ID at once and the worker runs detached.
4. **Wait.** Run `worker.py wait RUN --timeout 600`. It returns when the run finishes, or with the current state after at most 600 s. Call it again until `finished` is true. Claude Code can run the wait in the background. Use `worker.py status RUN` for a quick look.
5. **Read the result.** Run `worker.py result RUN`. Treat it like any worker report. The log path appears only when the run failed, timed out or was stopped. Read the log only to find the cause.
6. **Stop.** Run `worker.py stop RUN` to end that run and its child processes. Stop a run before any retry that could overlap its edits. For a lost or unknown run, see the recovery steps below.
7. **Retry.** After a stopped, failed or timed-out run, and after resolving any partial writes, resolve again with `--previous-stopped --attempt N` (see [model selection](model-selection.md)) and start the new route.

Workers run in the current checkout with no worktree of their own, so serialize overlapping edits. The coordinator installs dependencies before dispatch because workers have no setup steps. The result reports the effective model when the CLI exposes it. Otherwise it is null.

**Restrictions by provider.**
- **Claude read-only roles** use `--tools Read,Grep,Glob`, `--strict-mcp-config` and `--disallowedTools Edit,Write,NotebookEdit,Bash` so inherited approvals and MCP servers cannot enable writes. With `--permission-mode dontAsk` and `--add-dir` for the run folder, examiners read the saved Git status and diff in `changes.diff` while the coordinator runs checks (`--allow` is refused).
- **Claude, write roles:** edits are accepted, with `git diff`, `git status` and each `--allow` command as `Bash(<cmd>:*)`.
- **Codex** uses `-s read-only` or `-s workspace-write` and ignores `--allow`. Codex writers get `--add-dir` for uv’s existing cache and managed Python folders so they can run uv.
- **Antigravity:** write roles use `--mode accept-edits`. Read-only roles are refused, because its read-only mode is unverified. Take the next fallback route for those roles.

**Run state.** A live supervisor handles `stop` for its own worker tree. If the supervisor dies, `lost` and `unknown` runs still count toward capacity.

- **Windows** uses a job object when available to end the worker tree with its supervisor. If assignment fails, `tree: unverified` keeps the slot after the CLI exits, leaves the result readable and requires `stop RUN --forget` after user confirmation because the runner never signals uncontained descendants. An inaccessible process stays `unknown` and keeps its slot.
- **POSIX** keeps the slot even if the CLI has exited because descendants may survive. For a lost run, `stop` reports the recorded PIDs and exits with code 1 without signalling the process group.

If termination cannot be verified, run `worker.py stop RUN --forget` only after the user confirms that the entire worker tree is gone.

**Errors.** When a run fails, `status` and `result` carry a one-line `error` taken from the CLI's JSON or its last stderr line, for example a quota message. Use it to pick a fallback route without reading the log. An Antigravity answer comes from its JSON `response`.
