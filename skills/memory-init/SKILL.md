---
name: memory-init
license: MIT
description: Set up Git-tracked .agent Markdown project memory, check an existing setup or guide migration when the user requests project initialization.
---

# Initialize project memory

Only the top-level coordinator writes shared files. Workers report missing pieces. Start at the target Git root. Reuse loaded instructions, context and open items. Inspect existing files and Git status before editing. For a doctor or inspection request, perform only the checks below.

## Select global rules before setup

1. Use the user's explicit rules file, including a previously approved project reference, or default to `~/.agents/GLOBAL.md`. A new explicit path wins. Expand `~` and resolve relative paths from the project root. Use only that selection. Never fall back to another file or load both.
2. If the selected file exists, read it once unless already loaded. If the user chose skip, continue without global rules. If the file is missing, ask "Create global rules at <selected path> from the example, or skip global rules?" Wait for the answer. On create, make missing parent directories, copy [GLOBAL.md.example](GLOBAL.md.example) from this skill without overwriting anything, then read the new file. On skip, leave files and imports untouched and continue setup. Report permission problems, broken symlinks or conflicting imports for resolution. Never replace an unreadable file.
3. Reuse the choice throughout this session. With approval, reference the chosen file once in local host instructions for future sessions. Keep private paths out of tracked files. Pass the selected path to memory-audit with `--global-path`, or `--no-global` for skip.

Doctor only reports the selection and any problems. It never creates files or prompts to create them.

## Setup

Confirm the goal and constraints from the project or ask about missing information. Preserve existing text and local conventions. Create only missing files in .agent/ and keep credentials, private machine paths and personal settings outside tracked files.

- context.md records how to build, test and work safely. Keep startup context short.
- PRD.md records goals, exclusions and acceptance criteria. Link relevant sections from tasks.
- todo.md starts with `## Open`. An example is `- [ ] YYYY-MM-DD [001.1] Verify setup.` Use today's local date. For unplanned work use [Misc].
- status.md gives current state and blockers in ten lines or fewer. done.md starts empty. Append completions as `- YYYY-MM-DD [001.1] Verified setup.`
- Add decisions.md for rationale, metrics.md for verified run IDs and results, and codemap.md for verified source pointers as needed.
- Give each plan a permanent number, e.g. plans/active/001-setup.md. Move it to plans/done/ or plans/deprecated/ when its lifecycle changes. Check links after moving. Never reuse a number.

Use memory-manager when installed for numbered tasks and legacy progress.md migration. Otherwise preview the split and preserve the original until the user verifies it. Keep unresolved items open. Read history only when needed. Offer routing-config if installed and requested. Leave delegation off by default.

## Doctor

Check `git status --short`, `git worktree list` and `git ls-files -- .agent`. Flag ignored memory files and missing or duplicate plan numbers. Separate worktrees see committed changes after normal Git synchronization. Never commit .worktreeinclude. Inspect existing project instructions for duplicate or broken imports. Verify actual instruction loading separately on each host before claiming it works. Offer a minimal project instruction to read context.md and the Open section once at startup. Obtain approval before changing host instructions. Run memory-audit when installed and requested. Summarize findings, changes and remaining checks. Do not commit without permission.
