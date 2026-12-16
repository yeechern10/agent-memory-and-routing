---
name: routing-config
license: MIT
description: Configure provider-filtered Orca routing presets for the current top-level CLI on request or during init.
---

# Routing configuration

Replace `<skill-dir>` with the directory containing this SKILL.md. Run commands from the target Git project root.

Only a confirmed top-level coordinator may configure routing. Workers, forks and uncertain roles stop here. The caller verifies its role from the session and dispatch context. The role flag records this assertion.

Run `uv run --offline --no-project python -B "<skill-dir>/scripts/routing_config.py" --cli codex --as-role coordinator ACTION` from the project root. Substitute the current orchestrator ID (claude, codex, antigravity or another supported ID). Use a unique session ID with `--session ID` when available. Include `--refresh` on host, account or CLI configuration changes and at user request.

## Wizard

1. Run `list`. Offer last used, another saved preset, new or skip. Skip preserves settings. Use the current CLI even when configuring same-provider workers.
2. For new or changed provider selection, offer checkboxes or a comma-separated list of provider IDs. Explain that the user can pick subscribed or desired providers, in preferred order. Empty means all roles run directly. Keep unchecked providers out of every subsequent suggestion, explanation and launch. Ask before changing selection. Do not query unchecked catalogs.
3. Run `draft balanced --providers codex antigravity` with only the chosen IDs. Offer economy for lower effort and minimal review, balanced for risk-based review or quality for stronger verification. The provider's verified default model seeds each role. Show the proposed role table once. For customization, run `models --providers ID` for the relevant selected provider only. Allow agent, model, effort, ordered fallback chains or direct execution per role. The current launch adapter supports standard service only. If a selected catalog is unavailable, offer to retry or revise the selection.
4. Review verification mode, repair limits and concurrency. Accept the draft or customize. Save only with explicit user intent. Use `save NAME` with the approved JSON on stdin. Use UTF-8 JSON via a temporary file piped to stdin if needed. A route is `{"agent":"codex","model":"ID","effort":"medium"}` or terminal `{"agent":"direct"}`. Then offer `load NAME` for the project or `load NAME --default` for the CLI default. Project selection wins. Loading never enables automatic routing.
5. On invalid roles, offer to repair only those roles. Preserve the other choices and confirm the revised preset. Never promote a newly discovered model without approval.

## Conversation shortcuts

Memory Auditor is optional and off in every template. An absent `roles.memory-auditor` in an older preset or `[{"agent":"direct"}]` means local review. On explicit opt-in, set that key to an ordered chain of selected provider, model and effort choices, independent of the reader role. Show the potential worker cost before saving. Restore the direct chain to disable it. Enabling this role alone never turns on automatic routing.

- `/routing-config` requests the wizard on hosts supporting slash commands. `new` starts at selection. `list` returns mode, names and selections. `show [NAME]` displays the named or effective preset.
- `edit NAME` uses show, revises the selected fields and saves with `--confirm` after confirmation. `save NAME` persists approved changes. `delete NAME` requires confirmation and `--confirm`. Another project referencing a deleted preset will need reselection.
- `copy claude/balanced codex/custom` uses destination CLI codex with `copy custom --source-cli claude --source-name balanced --providers ...`. Confirm destination providers first. Repair incompatible roles before saving.
- `on` or `off` changes automatic mode for this CLI and updates the session's understanding immediately. Keep task and session overrides in conversation scope unless explicitly saved.
- `explain [ROLE]` uses the route resolver with `--manual --explain` for the relevant role. Show why the route was chosen and eligible fallbacks. Explanations never dispatch.
