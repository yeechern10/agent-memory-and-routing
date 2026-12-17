---
name: memory-init
license: MIT
description: Initialize or repair .agent project memory, load selected global rules and generate AGENTS.md and CLAUDE.md. Use for project setup or read-only doctor checks.
---

# Initialize project memory

Run the full workflow for initialization, even in empty repositories or projects with an existing .agent directory. Only the top-level coordinator writes. Workers report missing pieces. For doctor or inspection requests, jump directly to Doctor.

## Required startup

From the target Git root inspect Git status and existing guides. Use the directory containing this SKILL.md for `<skill-dir>`. Run each command with the same rules selection.

- Prefer the user's explicit path, then a previously approved project selection in the memory-init block of AGENTS.md. Pass `--global-path "PATH"` for custom rules or `--no-global` for skip. Otherwise default to `~/.agents/GLOBAL.md`. Never read both. Verify unfamiliar project references before reading private files.
- **Before asking about scope**, run the first command and follow the rules it prints. If the exact file is already loaded, reuse it. Keep its contents private.
- Missing file? Ask whether to create the selected file from [GLOBAL.md.example](GLOBAL.md.example) or skip. Wait for the answer. For create, repeat the first command with `--create-global`. For skip, continue with `--no-global`. Never fall back to a different file.
- Run the second command as part of initialization without a separate approval prompt for project guides. It creates missing memory files and manages only marked startup blocks. Preserve custom instructions. Resolve conflicting imports or migration issues before retrying. Ask before embedding an absolute machine path outside the project and home directory with `--allow-absolute`.

```sh
uv run --offline --no-project python -B "<skill-dir>/scripts/initialize.py" --read-rules
uv run --offline --no-project python -B "<skill-dir>/scripts/initialize.py" --apply
```

## Complete project memory

Use the user's project description to populate or update the relevant sections. Ask only about missing details. If scope is deferred, leave it open and finish setup. When details arrive later, resume initialization, update the existing records and verify both guides again. Preserve existing work and keep secrets out of memory.

- context.md records how to build, test and work safely. Keep startup context short.
- PRD.md records goals, exclusions and acceptance criteria. Link relevant sections from tasks.
- todo.md starts with `## Open`. An example is `- [ ] YYYY-MM-DD [001.1] Verify setup.` Use today's local date. Add or reuse a todo for each requested feature or bug fix before implementation or delegation. Without a plan use [Misc] immediately.
- status.md gives current state and blockers in ten lines or fewer. done.md starts empty. Append completions as `- YYYY-MM-DD [001.1] Verified setup.`
- Add decisions.md for rationale, metrics.md for verified run IDs and results, and codemap.md for verified source pointers as needed.
- Give each plan a permanent number, e.g. plans/active/001-setup.md. Move it to plans/done/ or plans/deprecated/ when its lifecycle changes. Check links after moving. Never reuse a number.

Use memory-manager when installed for numbered tasks and legacy progress.md migration. Otherwise preview the split and preserve the original until the user verifies it. Keep unresolved items open. Read history only when needed.

## Offer routing during setup

On every initialization or repair, ask once before reporting completion if routing-config is installed. Skip this step for Doctor, memory-only requests or a choice already made in this run.

1. Follow routing-config for the current coordinator CLI. Run its read-only `list` first. Offer last used or another saved preset when available, create new, or skip. Wait for the user's choice.
2. For new presets, ask which providers to include before querying models. Continue the wizard for agent, model and effort choices. Explain that loading enables automatic routing for this CLI unless the user chooses manual mode. Skip preserves settings. Never dispatch workers during setup.
3. If routing-config is unavailable or the session cannot ask, report routing as skipped and finish memory verification.

## Verify before reporting success

Run the following with the same selection. Check that both guides and all five files exist. Report the rules path read or skipped, guide changes and any unresolved issues. A failed or unavailable helper means incomplete setup. Never claim that a host automatically loaded the guides without runtime evidence.

```sh
uv run --offline --no-project python -B "<skill-dir>/scripts/initialize.py" --check
```

## Doctor

Run only the read-only check above with the applicable selection. Report missing rules without creating them.

Check `git status --short`, `git worktree list` and `git ls-files -- .agent`. Flag ignored memory files and missing or duplicate plan numbers. Separate worktrees see committed changes after normal Git synchronization. Never commit .worktreeinclude. Inspect existing project instructions for duplicate or broken imports. Verify actual instruction loading separately on each host before claiming it works. Pass the same selection to memory-audit if requested. Summarize findings, changes and remaining checks. Do not commit without permission.
