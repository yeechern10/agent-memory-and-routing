---
name: routing-config
license: MIT
description: Configure provider-filtered routing presets and the worker mode (Orca or the CLIs directly) for the current top-level CLI on request or during init.
---

# Routing configuration

Replace `<skill-dir>` with the directory containing this SKILL.md. Run commands from the target Git project root. On a sandboxed host such as Codex, run these scripts with escalated permissions. They use Orca, the provider CLIs, uv's cache and `~/.agents/routing`, which a sandbox can hide.

Only a confirmed top-level coordinator may configure routing. Workers, forks and uncertain roles stop here. The caller verifies its role from the session and dispatch context. The role flag records this assertion.

Run `uv run --offline --no-project python -B "<skill-dir>/scripts/routing_config.py" --cli codex --as-role coordinator ACTION` from the project root. Substitute the current orchestrator ID (claude, codex, antigravity or another supported ID). Use a unique session ID with `--session ID` when available. Include `--refresh` on host, account or CLI configuration changes and at user request.

## Wizard

Use the terminal wizard by default. A first page asks "Start workers with": Orca or The CLIs directly. It shows only when Orca is available, preselects the current mode, and applies to every project for this CLI. Without Orca workers start the CLIs directly and the page is skipped. Then it offers saved presets, providers and templates with arrow keys, then a table with one line per role group; opening a line shows its default and fallback models. Custom starts from Balanced. Nothing is written until Apply, which also saves the mode and shows it.

In Orca mode run `uv run --offline --no-project python -B "<skill-dir>/scripts/wizard.py" --launch --cli codex --as-role coordinator` from the project root. It opens a terminal for the user and prints one JSON line. It waits up to `--timeout` seconds (default 480, 30 to 3600), so set the host's command timeout higher.

In direct mode, or without Orca, `--launch` opens nothing and writes nothing. It returns the command to run. Give the user `uv run --offline --no-project python -B "<skill-dir>/scripts/wizard.py" --cli codex` to run in their own terminal from the project root, then run `list` once they finish. `list` shows `effective` (orca, direct or blocked).

- `applied` or `saved`: continue. Use the returned `enabled` value immediately.
- `cancelled`: leave settings alone.
- `error`, `timeout`, `interrupted`, `invalid` or `mismatch`: run `list` and reconcile the settings before retrying. Do not open a second wizard first.

## Chat fallback

Use this flow if the user cannot run the terminal wizard or prefers chat. Use the host's interactive question tool for choices whenever available. On text-only hosts accept one short reply. Reuse choices already given.

1. Run `list`. If Orca is available and `workers` is `auto`, ask whether workers start with Orca or the CLIs directly and apply the answer with `workers`. Offer existing presets, new or skip. With no presets go straight to provider selection unless the user already chose. Skip preserves settings.
2. Let the user select providers in priority order or choose direct execution. Use checkboxes if supported. Query and display only selected providers. Ask before changing selection.
3. Offer Balanced (default), Economy, Quality or Custom before showing any role table. For a template run `draft balanced --providers ID ...` with the chosen template and IDs. With two or more providers the draft tries another provider than the writer's first for the examiner. Flag skipped routes. Never substitute a different provider, model or effort without approval.
4. For Custom follow the four choices below. For any draft show one compact review with the settings in one line. Offer save and load for this project, save only, edit or skip. Only show individual role overrides, fallback chains, verification and concurrency controls on request.
5. Save the approved JSON via stdin to `save NAME` only with explicit consent. Use `load NAME` for project selection or `load NAME --default` for an explicitly requested CLI default. Project selection wins. Repair only invalid choices.

Before loading any new or saved preset, label the choice "Load and enable automatic routing for this CLI". Workers can consume quota. Use `load NAME --manual` if the user wants manual routing. Save alone and skip preserve the mode. After a successful load, report and use the returned `enabled` value immediately. Do not dispatch during setup.

## Custom

Run `models --providers ID ...` for the selected providers. Ask exactly four questions together in one interactive form when supported. Each option combines model and effort, plus provider if needed.

Suggest by tier. `tiers` in `<skill-dir>/models.json` names each provider's current light, standard and advanced model, as an exact id or a word found in one catalog id.

| Group | Suggested tier and effort if available |
| --- | --- |
| Reader | Light, medium |
| Writer, fixer | Standard, medium |
| Examiner | Standard, medium, from a different provider than the writer when one is selected |
| Escalated fixer | Advanced, high |

Offer up to two verified pairs per group, Direct and More, so each question fits hosts that allow four options. For the examiner, list pairs from other providers than the suggested writer first. More opens all verified choices for that group only. Accept other supported combinations. For text-only chat accept four short option IDs in order. Keep the review to the same four rows. Keep the memory auditor local. Use Balanced limits and risk-based review unless explicitly customized.

Pipe a JSON array of four routes in row order to `draft custom --providers ID ...` via stdin. Each route is `{"agent":"codex","model":"gpt-6-luna","effort":"medium"}` or `{"agent":"direct"}`. Use the returned preset for review and saving. Standard service only. If a catalog is unavailable, offer retry or revise selection.

## Conversation shortcuts

Memory Auditor is optional and off in every template. An absent `roles.memory-auditor` in an older preset or `[{"agent":"direct"}]` means local review. On explicit opt-in, set that key to an ordered chain of selected provider, model and effort choices, independent of the reader role. Show the potential worker cost before saving. Restore the direct chain to disable it. Enabling this role alone never turns on automatic routing.

- `/routing-config` requests the wizard on hosts supporting slash commands. `new` starts at selection. `list` returns mode, `workers` (orca, direct or auto), `effective` (orca, direct or blocked), names and selections. `show [NAME]` displays the named or effective preset.
- `edit NAME` uses show, revises the selected fields and saves with `--confirm` after confirmation. `save NAME` persists approved changes. `delete NAME` requires confirmation and `--confirm`. Another project referencing a deleted preset will need reselection.
- `copy claude/balanced codex/custom` uses destination CLI codex with `copy custom --source-cli claude --source-name balanced --providers ...`. Confirm destination providers first. Repair incompatible roles before saving.
- `workers orca|direct|auto` sets where workers start for this CLI. It needs confirmation and `--confirm`. `auto` uses Orca when available and the CLIs otherwise. If `orca` is saved and Orca is missing, routing is blocked and offers `direct`; it never switches by itself. `auto` blocks the same way inside an Orca terminal whose shell cannot run orca, which usually means a sandbox.
- `on` or `off` changes automatic mode for this CLI and updates the session's understanding immediately. When enabled by load or on, use task-routing before the next substantial implementation, resumed stage or independent research task. Keep task and session overrides in conversation scope unless explicitly saved.
- `explain [ROLE]` uses the route resolver with `--manual --explain` for the relevant role. Show why the route was chosen and eligible fallbacks. Explanations never dispatch.
