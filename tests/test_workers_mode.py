"""Offline checks for the worker mode setting and direct model discovery.

Orca and the provider CLIs are fakes. The guard in test_wizard stops any real one from starting.
Pass a skills directory optionally, as with test_wizard.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

# test_wizard takes the optional skills directory off sys.argv when it is imported.
import test_wizard as tw
from test_wizard import FakeUI, pick, tick

backends, rc, resolver, wizard = tw.backends, tw.rc, tw.resolver, tw.wizard
# The launcher hands back this real path, never a placeholder.
WIZARD_PATH = tw.Path(wizard.__file__).resolve().as_posix()

CODEX_MODELS = {"models": [
    {"slug": "gpt-6.3-astra", "visibility": "list", "default_reasoning_level": "low",
     "supported_reasoning_levels": [{"effort": e, "description": "x"}
                                    for e in ("low", "medium", "high", "xhigh", "ultra")]},
    {"slug": "gpt-6.2-sol", "visibility": "list", "default_reasoning_level": "medium",
     "supported_reasoning_levels": [{"effort": e} for e in ("low", "medium", "high")]},
    {"slug": "gpt-6-luna", "visibility": "list", "default_reasoning_level": "medium",
     "supported_reasoning_levels": ["low", "medium"]},
    {"slug": "gpt-reserve", "visibility": "hide", "default_reasoning_level": "medium",
     "supported_reasoning_levels": [{"effort": "low"}]},
    {"slug": "gpt-no-levels", "visibility": "list", "supported_reasoning_levels": []},
]}
AGY_TEXT = "\n".join([
    "Fetching available models...",
    "gemini-4-neon-high\tGemini 4 Neon (High)",
    "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)",
    "gemini-4-neon-medium\tGemini 4 Neon (Medium)",
    "gemini-4-neon-low\tGemini 4 Neon (Low)",
    "gemini-4-carbon-medium\tGemini 4 Carbon (Medium)",
    "gemini-4-carbon-high\tGemini 4 Carbon (High)",
    "gemini-4-carbon-low\tGemini 4 Carbon (Low)",
    "gemini-pro-orchestrator-neon\tOrchestrator (Neon)",
    "gemini-pro-orchestrator\tOrchestrator (Carbon)",
    "claude-opus-5-5-low\tClaude Opus 5.5 (Low)",
    "claude-opus-5-5-high\tClaude Opus 5.5 (High)",
    "claude-opus-5-5-medium\tClaude Opus 5.5 (Medium)",
])
SHIPPED = tw.SHIPPED_MODELS
# The real function, taken before any test patches it. Only its subprocess call is replaced.
REAL_RUN_COMMAND = backends.run_command
REAL_ORCA_VERSION = backends.orca_version
FULL = ["low", "medium", "high", "xhigh", "max"]


class FakeClis:
    """Stands in for run_command. A missing version means the CLI is not installed."""

    def __init__(self):
        self.versions = {"claude": "2.1.0 (Claude Code)", "codex": "codex-cli 0.1", "agy": "1.6.0"}
        self.listings = {("codex", ("debug", "models")): json.dumps(CODEX_MODELS),
                         ("agy", ("models",)): AGY_TEXT}
        self.calls = []

    def __call__(self, command, *arguments, timeout=30):
        self.calls.append((command, arguments, timeout))
        if command not in self.versions:
            raise FileNotFoundError(command)
        if arguments == ("--version",):
            outcome = self.versions[command]
        else:
            outcome = self.listings[(command, arguments)]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome + "\n"

    def listed(self):
        return [call[:2] for call in self.calls if call[1] != ("--version",)]


class Mode(tw.Base):
    def setUp(self):
        super().setUp()
        self.clis = FakeClis()
        self.patch(patch.object(backends, "run_command", self.clis))

    def settings(self, **values):
        rc.write(self.store.settings, values)

    def command(self, module, *argv, cli="claude", payload=""):
        output, errors = io.StringIO(), io.StringIO()
        code = 0
        with patch.object(sys, "argv", ["x", "--cli", cli, "--as-role", "coordinator", *argv]), \
                patch.object(sys, "stdin", io.StringIO(payload)), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            try:
                module.main()
            except SystemExit as stop:
                code = stop.code
        return code, output.getvalue(), errors.getvalue()

    def json(self, module, *argv, **options):
        code, output, errors = self.command(module, *argv, **options)
        self.assertEqual(code, 0, errors)
        return json.loads(output)

    def activated(self):
        self.preset("mine")
        self.store.activate("mine")


class ModeSettingTests(Mode):
    def test_orca_command_never_a_bare_orca_on_linux(self):
        environment = {k: v for k, v in os.environ.items() if k != "ORCA_CLI_COMMAND"}
        with patch.dict(os.environ, environment, clear=True):
            for platform, expected in (("linux", "orca-ide"), ("win32", "orca"), ("darwin", "orca")):
                with self.subTest(platform), patch.object(sys, "platform", platform):
                    self.assertEqual(backends.orca_command(), expected)
            with patch.object(sys, "platform", "linux"):
                seen = []

                def run(args, **options):
                    seen.append(args)
                    return subprocess.CompletedProcess(args, 0, stdout="1.0\n")

                with patch.object(backends.subprocess, "run", run), \
                        patch.object(backends, "orca_version", REAL_ORCA_VERSION), \
                        patch.object(backends, "orca", tw.REAL_ORCA_FUNCTION):
                    self.assertTrue(backends.orca_available())
                    with self.assertRaises(ValueError):  # the fake prints no JSON result
                        backends.orca("agent", "installed")
                self.assertEqual([args[0] for args in seen], ["orca-ide", "orca-ide"])
        with patch.object(sys, "platform", "linux"):  # ORCA_CLI_COMMAND wins on every platform
            self.assertTrue(backends.orca_command().endswith("no-such-orca"))

    def test_worker_markers_block_configuration_and_dispatch(self):
        self.activated()
        for variable in ("ORCA_DISPATCH_ID", "ORCA_TASK_ID", "AGENT_ROUTING_WORKER"):
            with self.subTest(variable), patch.dict(os.environ, {variable: "1"}):
                self.assertTrue(backends.is_worker())
                self.assertTrue(backends.OrcaBackend().is_worker())
                self.assertTrue(backends.DirectBackend().is_worker())
                for module, argv in ((rc, ("list",)), (resolver, ("reader",))):
                    code, output, errors = self.command(module, *argv)
                    self.assertEqual((code, output), (2, ""))
                    self.assertIn("confirmed top-level coordinator", errors)
        self.assertFalse(backends.is_worker())

    def test_automatic_uses_orca_when_it_answers_else_direct(self):
        self.assertIsInstance(backends.select(None), backends.OrcaBackend)
        self.orca.missing = True
        self.assertIsInstance(backends.select(None), backends.DirectBackend)
        self.assertEqual(self.store.effective(), "direct")
        self.assertEqual(self.store.status()["workers"], "auto")

    def test_saved_mode_picks_the_backend(self):
        self.settings(workers="direct")
        self.assertEqual((self.store.status()["workers"], self.store.effective()), ("direct", "direct"))
        self.assertEqual(self.orca.calls, [])
        self.settings(workers="orca")
        self.assertEqual(rc.Store("claude", self.home, self.repo).effective(), "orca")
        self.settings(workers="both")
        for call in (lambda: rc.Store("claude", self.home, self.repo).status(),
                     lambda: rc.backend_for(self.store.base)):
            with self.assertRaisesRegex(ValueError, "Invalid workers setting"):
                call()

    def test_explicit_orca_without_orca_blocks_and_never_switches(self):
        self.settings(workers="orca")
        self.orca.missing = True
        self.assertEqual(self.store.effective(), "blocked")
        with self.assertRaises(backends.Unavailable) as caught:
            self.store.backend()
        self.assertIn("direct", str(caught.exception))
        self.activated()
        blocked = self.json(resolver, "reader")
        self.assertEqual((blocked["action"], blocked["via"], blocked["option"]),
                         ("blocked", "orca", "direct"))
        self.assertIn("workers direct", blocked["reason"])
        self.assertEqual(self.clis.calls, [], "switched to the CLIs by itself")
        code, _, errors = self.command(rc, "models", "--providers", "codex")
        self.assertEqual(code, 2)
        self.assertIn("workers direct", errors)
        self.assertEqual(self.clis.calls, [])

    def test_automatic_inside_orca_that_cannot_run_orca_blocks(self):
        # A sandboxed agent in an Orca terminal cannot run orca. That is not the same as no Orca.
        self.orca.missing = True
        self.activated()
        with patch.dict(os.environ, ORCA_TERMINAL_HANDLE="term_1"):
            store = rc.Store("claude", self.home, self.repo)
            self.assertEqual((store.status()["workers"], store.effective()), ("auto", "blocked"))
            with self.assertRaises(backends.Unavailable) as caught:
                backends.select(None)
            self.assertIn("sandbox", str(caught.exception))
            blocked = self.json(resolver, "reader")
            self.assertEqual((blocked["action"], blocked["via"]), ("blocked", "orca"))
            self.assertIn("escalated permissions", blocked["reason"])
            self.assertEqual(self.clis.calls, [], "switched to the CLIs by itself")
            _, result, _ = self.main("--launch", "--cli", "claude", "--as-role", "coordinator",
                                     wait=lambda *_: self.fail("waited"))
            self.assertEqual(result["outcome"], "error")
            self.assertIn("escalated permissions", result["message"])
            self.assertIn("Run it yourself: uv run", result["message"])
        # Outside an Orca terminal an orca that will not run still means no Orca.
        self.assertEqual(rc.Store("claude", self.home, self.repo).effective(), "direct")

    def test_local_routes_need_no_backend(self):
        self.settings(workers="orca")
        self.orca.missing = True
        data = rc.draft("balanced", [], None)
        rc.write(self.store.path("local"), data)
        self.store.activate("local")
        result = self.json(resolver, "reader")
        self.assertEqual(result, {"agent": "direct"})

    def test_via_names_the_backend_of_a_dispatch(self):
        self.activated()
        self.assertEqual(self.json(resolver, "reader")["via"], "orca")
        result = self.json(resolver, "--work", "implementation", "--change", "feature")
        self.assertEqual((result["action"], result["via"]), ("dispatch", "orca"))
        self.settings(workers="direct", enabled=True)
        calls = len(self.orca.calls)
        self.assertEqual(self.json(resolver, "reader"),
                         {"agent": "codex", "model": "gpt-6.2-sol", "effort": "medium", "via": "direct"})
        self.assertEqual(len(self.orca.calls), calls, "an Orca call in direct mode")
        # Waiting and local results are not dispatches.
        self.assertNotIn("via", self.json(resolver, "reader", "--running", "9"))

    def test_direct_mode_resolves_only_what_the_clis_offer(self):
        self.activated()
        self.settings(workers="direct", enabled=True)
        for change, expected in (({}, "direct"),
                                 ({"effort": "xhigh"}, None), ({"model": "gpt-9"}, None)):
            with self.subTest(change):
                data = self.preset("mine")
                for role in rc.ROLES:
                    data["roles"][role] = [dict(data["roles"][role][0], **change)]
                rc.write(self.store.path("mine"), data)
                code, output, errors = self.command(resolver, "reader")
                if expected:
                    self.assertEqual(json.loads(output)["via"], expected)
                else:
                    self.assertEqual(code, 2)
                    self.assertIn("No verified approved route", errors)
        self.clis.versions.pop("codex")
        code, _, errors = self.command(resolver, "reader")
        self.assertEqual(code, 2)

    def antigravity_first(self):
        agy = {"agent": "antigravity", "model": "gemini-4-neon", "effort": "high"}
        codex = {"agent": "codex", "model": "gpt-6.2-sol", "effort": "medium"}
        data = self.preset("mine", providers=("antigravity", "codex"))
        for role in rc.ROLES:
            data["roles"][role] = [dict(agy), dict(codex)]
        data["roles"]["memory-auditor"] = [dict(agy), dict(codex)]
        rc.write(self.store.path("mine"), data)
        self.store.activate("mine")
        self.orca.providers["antigravity"] = ["gemini-4-neon"]
        self.orca.default_efforts = {}
        return agy, codex

    def test_direct_mode_skips_antigravity_for_read_only_roles(self):
        agy, codex = self.antigravity_first()
        self.settings(workers="direct", enabled=True)
        for role in ("reader", "examiner"):
            with self.subTest(role):
                self.assertEqual(self.json(resolver, role), dict(codex, via="direct", fallback_index=1))
                explained = self.json(resolver, role, "--explain")
                self.assertEqual(explained["skipped"], [
                    {"index": 0, "agent": "antigravity",
                     "reason": "Antigravity read-only mode is unverified in direct mode"}])
                self.assertEqual(explained["fallback_index"], 1)
        review = self.json(resolver, "--work", "review", "--change", "feature")
        self.assertEqual((review["agent"], review["action"]), ("codex", "dispatch"))
        data = rc.read(self.store.path("mine"))
        data["roles"]["examiner"] = [dict(agy)]
        rc.write(self.store.path("mine"), data)
        code, _, errors = self.command(resolver, "examiner")
        self.assertEqual(code, 2)
        self.assertIn("unverified in direct mode", errors)

    def test_direct_mode_skips_antigravity_for_the_memory_auditor(self):
        _, codex = self.antigravity_first()
        self.settings(workers="direct", enabled=True)
        result = self.json(resolver, "memory-auditor", "--deep-audit")
        self.assertEqual((result["agent"], result["via"]), ("codex", "direct"))

    def test_writers_and_orca_mode_keep_antigravity(self):
        agy, _ = self.antigravity_first()
        self.settings(workers="direct", enabled=True)
        self.assertEqual(self.json(resolver, "writer"), dict(agy, via="direct"))
        self.assertEqual(self.json(resolver, "fixer"), dict(agy, via="direct"))
        self.assertNotIn("skipped", self.json(resolver, "writer", "--explain"))
        self.settings(workers="orca", enabled=True)
        for role in ("reader", "examiner", "writer"):
            with self.subTest(role):
                self.assertEqual(self.json(resolver, role), dict(agy, via="orca"))
        self.assertEqual(self.json(resolver, "memory-auditor", "--deep-audit"), dict(agy, via="orca",
                         read_only=True, can_delegate=False,
                         report="findings, file:line evidence, proposals"))

    def test_list_and_show_report_both_values(self):
        self.activated()
        listing = self.json(rc, "list")
        self.assertEqual((listing["workers"], listing["effective"]), ("auto", "orca"))
        self.orca.missing = True
        listing = self.json(rc, "list")
        self.assertEqual((listing["workers"], listing["effective"]), ("auto", "direct"))
        self.settings(workers="orca")
        listing = self.json(rc, "list")
        self.assertEqual((listing["workers"], listing["effective"]), ("orca", "blocked"))
        self.settings(workers="direct")
        shown = self.json(rc, "show", "mine")
        self.assertEqual((shown["workers"], shown["effective"]), ("direct", "direct"))
        # The extra keys are never part of a saved preset.
        saved = self.command(rc, "save", "again", payload=json.dumps(shown))
        self.assertEqual(saved[0], 0, saved[2])
        self.assertEqual(set(rc.read(self.store.path("again"))), {
            "providers", "roles", "verification", "max_parallel_workers"})

    def test_workers_action_needs_confirmation(self):
        self.settings(enabled=True, default="x")
        code, _, errors = self.command(rc, "workers", "direct")
        self.assertEqual(code, 2)
        self.assertIn("--confirm", errors)
        self.assertEqual(rc.read(self.store.settings), {"enabled": True, "default": "x"})
        result = self.json(rc, "workers", "direct", "--confirm")
        self.assertEqual(result, {"workers": "direct", "effective": "direct"})
        self.assertEqual(rc.read(self.store.settings)["workers"], "direct")
        self.assertEqual(self.json(rc, "workers", "orca", "--confirm"),
                         {"workers": "orca", "effective": "orca"})
        self.assertEqual(self.json(rc, "workers", "auto", "--confirm")["workers"], "auto")
        self.assertEqual(rc.read(self.store.settings), {"enabled": True, "default": "x"})
        for argv in (("workers",), ("workers", "both", "--confirm")):
            self.assertEqual(self.command(rc, *argv)[0], 2)
        self.assertEqual(rc.read(self.store.settings), {"enabled": True, "default": "x"})

    def test_workers_action_refused_for_workers(self):
        code, _, errors = self.command(rc, "workers", "direct", "--confirm")
        self.assertEqual(code, 0, errors)
        with patch.dict(os.environ, {"AGENT_ROUTING_WORKER": "1"}):
            code, _, _ = self.command(rc, "workers", "orca", "--confirm")
        self.assertEqual(code, 2)
        self.assertEqual(rc.read(self.store.settings)["workers"], "direct")

    def test_session_cache_identity_includes_the_mode(self):
        for backend in (backends.OrcaBackend(), backends.DirectBackend(None)):
            self.assertIn("gpt-6.2-sol", rc.Catalog(self.store.base, "session", [], backend=backend)
                          .models("codex"))
        folders = list((self.store.base / ".sessions").iterdir())
        self.assertEqual(len(folders), 2, "the two modes share a cache")
        self.assertEqual([backends.OrcaBackend().identity()[0], backends.DirectBackend().identity()[0]],
                         ["orca", "direct"])
        self.assertEqual(backends.DirectBackend().identity()[1], {
            "claude": "2.1.0 (Claude Code)", "codex": "codex-cli 0.1", "antigravity": "1.6.0"})


class WizardModeTests(Mode):
    SAVED = (pick("mine"), pick(tw.PROJECT), pick("Apply"))

    def setUp(self):
        super().setUp()
        self.preset("mine")

    def run_wizard(self, *script, cli="claude"):
        ui = FakeUI(*script, mode_page=True)
        code, result, _ = self.main("--cli", cli, ui=ui)
        return code, result, ui

    def test_page_comes_first_and_preselects_the_effective_mode(self):
        _, _, ui = self.run_wizard("cancel")
        self.assertEqual(ui.frames[0][0], "Start workers with")
        self.assertIn("> Orca (automatic)", ui.frames[0])
        self.assertIn("  The CLIs directly", ui.frames[0])
        self.settings(workers="direct")
        _, _, ui = self.run_wizard("cancel")
        self.assertIn("> The CLIs directly", ui.frames[0])  # Explicit, so no "(automatic)"
        self.assertNotIn("(automatic)", ui.text)
        self.settings()
        _, _, ui = self.run_wizard("cancel")
        self.assertIn("> Orca (automatic)", ui.frames[0])

    def test_page_is_skipped_without_orca(self):
        self.orca.missing = True
        ui = FakeUI("cancel", mode_page=True)
        self.main("--cli", "claude", ui=ui)
        self.assertFalse(ui.seen("Start workers with"))
        self.assertTrue(ui.frames[0][0].startswith("Routing setup"))
        # An explicit Orca choice that cannot be reached does not bring the page back either.
        self.settings(workers="orca")
        ui = FakeUI("cancel", mode_page=True)
        self.main("--cli", "claude", ui=ui)
        self.assertFalse(ui.seen("Start workers with"))

    def test_keeping_the_automatic_preselection_keeps_it_automatic(self):
        code, result, ui = self.run_wizard(pick("Orca"), *self.SAVED)
        self.assertEqual((code, result["outcome"]), (0, "applied"))
        self.assertTrue(ui.seen("Workers start with: Orca (automatic)"))
        settings = rc.read(self.store.settings)
        self.assertNotIn("workers", settings)
        self.assertTrue(settings["enabled"])
        self.assertEqual(self.store.status()["workers"], "auto")
        # Picking the other option is written, and so is a change of an explicit setting.
        self.assertEqual(self.run_wizard(pick("The CLIs directly"), *self.SAVED)[1]["outcome"], "applied")
        self.assertEqual(rc.read(self.store.settings)["workers"], "direct")
        self.assertEqual(self.run_wizard(pick("Orca"), *self.SAVED)[1]["outcome"], "applied")
        self.assertEqual(rc.read(self.store.settings)["workers"], "orca")

    def test_apply_writes_the_mode_with_the_rest(self):
        code, result, ui = self.run_wizard(pick("The CLIs directly"), *self.SAVED)
        self.assertEqual((code, result["outcome"]), (0, "applied"))
        self.assertTrue(ui.seen("Workers start with: The CLIs directly"))
        settings = rc.read(self.store.settings)
        self.assertEqual((settings["workers"], settings["enabled"], settings["last"]),
                         ("direct", True, "mine"))
        self.assertEqual(self.store.status()["project"], "mine")
        _, result, ui = self.run_wizard(pick("Orca"), *self.SAVED)  # An explicit setting changes
        self.assertEqual(result["outcome"], "applied")
        self.assertTrue(ui.seen("Workers start with: Orca"))
        self.assertEqual(rc.read(self.store.settings)["workers"], "orca")

    def test_cancel_writes_nothing(self):
        before = self.snapshot()
        for script in (("cancel",), (pick("The CLIs directly"), pick("mine"), pick(tw.PROJECT), "cancel"),
                       (pick("The CLIs directly"), pick("mine"), pick(tw.PROJECT), pick("Cancel"))):
            with self.subTest(script):
                _, result, _ = self.run_wizard(*script)
                self.assertEqual(result["outcome"], "cancelled")
                self.assertEqual(self.snapshot(), before)

    def test_the_apply_screen_names_the_unchanged_mode_when_no_page_was_shown(self):
        self.orca.missing = True
        ui = FakeUI(pick("mine"), pick(tw.PROJECT), "cancel", mode_page=True)
        self.main("--cli", "claude", ui=ui)
        self.assertTrue(ui.seen("Workers start with: The CLIs directly (automatic)"))
        self.settings(workers="direct")
        ui = FakeUI(pick("mine"), pick(tw.PROJECT), "cancel", mode_page=True)
        self.main("--cli", "claude", ui=ui)
        self.assertTrue(ui.seen("Workers start with: The CLIs directly (unchanged)"))

    def test_page_skipped_means_the_mode_is_not_written(self):
        self.orca.missing = True
        ui = FakeUI(*self.SAVED, mode_page=True)
        _, result, _ = self.main("--cli", "claude", ui=ui)
        self.assertEqual(result["outcome"], "applied")
        self.assertNotIn("workers", rc.read(self.store.settings))

    def test_choosing_direct_finds_providers_through_the_clis(self):
        self.clis.versions.pop("agy")
        script = (pick("The CLIs directly"), pick("Create new"), tick("codex"), "enter",
                  pick("Balanced"), pick("Confirm"), "enter", pick(tw.SAVE_ONLY), pick("Apply"))
        code, result, ui = self.run_wizard(*script)
        self.assertEqual((code, result["outcome"]), (0, "saved"))
        self.assertTrue(ui.seen("[ ] claude"))
        self.assertFalse(ui.seen("agy"))
        self.assertEqual(self.orca.queried(), [])
        self.assertEqual(self.store.preset("balanced")["providers"], ["codex"])
        self.assertEqual(self.store.preset("balanced")["roles"]["writer"][0]["model"], "gpt-6.2-sol")

    def test_direct_with_no_cli_still_offers_direct_only_routing(self):
        self.clis.versions.clear()
        ui = FakeUI(pick("The CLIs directly"), pick("Create new"), "enter", pick("Balanced"),
                    pick("Confirm"), "enter", pick(tw.SAVE_ONLY), pick("Apply"), mode_page=True)
        _, result, _ = self.main("--cli", "claude", ui=ui)
        self.assertEqual(result["outcome"], "saved")
        self.assertTrue(ui.seen("No provider CLI was found"))

    def test_launch_in_direct_mode_gives_the_command_and_writes_nothing(self):
        for saved in ({"workers": "direct"}, {}):
            with self.subTest(saved):
                self.settings(**saved)
                if not saved:
                    self.orca.missing = True
                before = self.snapshot()
                code, result, _ = self.main(
                    "--launch", "--cli", "claude", "--as-role", "coordinator",
                    wait=lambda *_: self.fail("waited"))
                self.assertEqual((code, result["outcome"]), (2, "error"))
                self.assertIn("Run it yourself: uv run", result["message"])
                self.assertIn(f'"{WIZARD_PATH}" --cli claude', result["message"])
                self.assertEqual((self.snapshot(), self.orca.calls, list(self.runs.iterdir())),
                                 (before, [], []))

    def test_launch_with_orca_chosen_but_missing_names_orca(self):
        self.settings(workers="orca")
        self.orca.missing = True
        _, result, _ = self.main("--launch", "--cli", "claude", "--as-role", "coordinator",
                                 wait=lambda *_: self.fail("waited"))
        self.assertIn("Could not open an Orca terminal. Orca is selected", result["message"])
        self.assertIn(f'Run it yourself: uv run --offline --no-project python -B "{WIZARD_PATH}"',
                      result["message"])
        self.assertEqual(self.clis.calls, [])


class ModelsFileLookupTests(Mode):
    """task-routing ships no models.json and finds the one in routing-config beside it."""

    def skills(self):
        root = self.tmp / "installed"
        for name in ("task-routing", "routing-config"):
            (root / name).mkdir(parents=True, exist_ok=True)
        return root

    def load(self, root):
        scripts = root / "task-routing/scripts"
        scripts.mkdir(exist_ok=True)
        shutil.copytree(tw.SKILLS / "task-routing/templates", root / "task-routing/templates",
                        dirs_exist_ok=True)
        for name in ("routing_config.py", "backends.py"):
            (scripts / name).write_bytes((tw.SCRIPTS / name).read_bytes())
        spec = importlib.util.spec_from_file_location("lookup_routing_config", scripts / "routing_config.py")
        module = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", [str(scripts), *sys.path]):
            spec.loader.exec_module(module)
        return module

    def test_sibling_routing_config_is_used(self):
        root = self.skills()
        (root / "routing-config/models.json").write_bytes(SHIPPED.read_bytes())
        module = self.load(root)
        self.assertEqual(module.models_path(), root / "routing-config/models.json")
        self.assertEqual(module.draft("balanced", [], None)["providers"], [])
        direct = backends.DirectBackend(module.direct_catalog)
        self.assertIn("opus", direct.models("claude"))

    def test_own_models_file_comes_first(self):
        root = self.skills()
        (root / "routing-config/models.json").write_bytes(SHIPPED.read_bytes())
        (root / "task-routing/models.json").write_text(json.dumps(tw.MODEL_DATA))
        module = self.load(root)
        self.assertEqual(module.models_path(), root / "task-routing/models.json")
        with self.assertRaisesRegex(ValueError, "no catalog"):
            module.direct_catalog()

    def test_missing_everywhere_says_routing_config_must_be_installed(self):
        module = self.load(self.skills())
        for call in (module.load_models, module.direct_catalog, lambda: module.draft("balanced", [], None)):
            with self.assertRaisesRegex(ValueError, "models.json: not found. routing-config must be installed"):
                call()
        direct = backends.DirectBackend(module.direct_catalog)
        with self.assertRaisesRegex(ValueError, "routing-config must be installed"):
            direct.models("claude")


class DirectDiscoveryTests(Mode):
    def setUp(self):
        super().setUp()
        self.direct = backends.DirectBackend(rc.direct_catalog)
        self.patch(patch.object(rc, "MODELS", SHIPPED))

    def test_installed_needs_the_command_and_a_clean_version(self):
        self.assertEqual(self.direct.installed(), ["claude", "codex", "antigravity"])
        self.assertEqual([c[:2] for c in self.clis.calls],
                         [("claude", ("--version",)), ("codex", ("--version",)), ("agy", ("--version",))])
        self.assertTrue(all(call[2] == 10 for call in self.clis.calls))
        self.assertEqual(len(self.clis.calls), 3)
        self.direct.installed()
        self.assertEqual(len(self.clis.calls), 3, "asked again")
        cases = {"not on PATH": FileNotFoundError("agy"),
                 "exits non-zero": subprocess.CalledProcessError(1, "agy"),
                 "too slow": subprocess.TimeoutExpired("agy", 10)}
        for label, failure in cases.items():
            with self.subTest(label):
                self.clis.versions["agy"] = failure
                self.assertEqual(backends.DirectBackend().installed(), ["claude", "codex"])
        self.clis.versions.pop("claude")
        self.assertEqual(backends.DirectBackend().installed(), ["codex"])

    def test_real_run_uses_the_resolved_path_and_a_timeout(self):
        seen = []

        def run(args, **options):
            seen.append((args, options))
            return subprocess.CompletedProcess(args, 0, stdout="ok")

        with patch.object(backends.shutil, "which", lambda c: "/bin/" + c if c == "agy" else None), \
                patch.object(backends.subprocess, "run", run):
            self.assertEqual(REAL_RUN_COMMAND("agy", "models", timeout=7), "ok")
            with self.assertRaises(FileNotFoundError):
                REAL_RUN_COMMAND("claude", "--version")
        self.assertEqual(seen[0][0], ["/bin/agy", "models"])
        self.assertEqual((seen[0][1]["timeout"], seen[0][1]["check"]), (7, True))

    def test_codex_catalog_comes_from_the_local_list(self):
        models = self.direct.models("codex")
        self.assertEqual(self.clis.listed(), [("codex", ("debug", "models"))])
        self.assertEqual(list(models), ["gpt-6.3-astra", "gpt-6.2-sol", "gpt-6-luna"])
        self.assertEqual(models["gpt-6.3-astra"],
                         {"efforts": ["low", "medium", "high", "xhigh", "ultra"], "default": False,
                          "effort": "low"})
        self.assertEqual(models["gpt-6-luna"]["efforts"], ["low", "medium"])
        self.assertEqual(models["gpt-6.2-sol"]["effort"], "medium")

    def test_antigravity_ids_split_into_model_and_effort(self):
        models = self.direct.models("antigravity")
        self.assertEqual(self.clis.listed(), [("agy", ("models",))])
        self.assertEqual(set(models), {"gemini-4-neon", "gemini-4-carbon", "claude-opus-5-5"})
        self.assertEqual(models["gemini-4-neon"]["efforts"], ["low", "medium", "high", "xhigh"])
        self.assertEqual(models["gemini-4-carbon"]["efforts"], ["low", "medium", "high"])
        self.assertEqual(models["claude-opus-5-5"]["efforts"], ["low", "medium", "high"])
        self.assertNotIn("gemini-pro-orchestrator", models)
        self.assertEqual(backends.parse_antigravity("x-none\tX\ny-max\tY\nplain\tZ\nno tab-low"),
                         {"x": {"efforts": ["none"], "default": False, "effort": None},
                          "y": {"efforts": ["max"], "default": False, "effort": None}})

    def test_claude_has_no_list_command_and_reads_the_catalog(self):
        models = self.direct.models("claude")
        self.assertEqual(self.clis.listed(), [])
        ids = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-haiku-5-5",
               "claude-fable-5-1", "claude-sonnet-5", "claude-opus-5", "claude-fable-5",
               "claude-opus-4-8", "claude-opus-4-7"]
        for model in (*ids, "opus", "sonnet", "haiku", "fable"):
            self.assertEqual(models[model]["efforts"], FULL, model)
        self.assertEqual(models["claude-opus-4-6"]["efforts"], ["low", "medium", "high", "max"])
        self.assertEqual({m for m, i in models.items() if i["default"]}, {"claude-opus-5-5"})
        self.assertEqual(models["claude-opus-5-5"]["effort"], "medium")
        self.assertIsNone(models["claude-sonnet-5-5"]["effort"])
        self.assertEqual(len(models), 15)

    def test_a_failing_list_falls_back_to_the_catalog(self):
        for label, codex in (("not json", "{"), ("no models", "{}"), ("nothing visible", json.dumps(
                {"models": [{"slug": "a", "visibility": "hide", "supported_reasoning_levels": ["low"]}]})),
                ("crash", subprocess.CalledProcessError(1, "codex")),
                ("slow", subprocess.TimeoutExpired("codex", 30)), ("odd", "[]")):
            with self.subTest(label):
                self.clis.listings[("codex", ("debug", "models"))] = codex
                models = backends.DirectBackend(rc.direct_catalog).models("codex")
                self.assertEqual(list(models), ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra"])
                self.assertEqual(models["gpt-6.2-sol"]["efforts"], ["low", "medium", "high", "xhigh"])
        self.clis.listings[("agy", ("models",))] = "Fetching available models...\nplain\tPlain"
        models = backends.DirectBackend(rc.direct_catalog).models("antigravity")
        self.assertEqual(models["gemini-4-neon"], {"efforts": ["low", "medium", "high", "xhigh"],
                                                   "default": False, "effort": "high"})
        self.assertEqual(models["gemini-4-carbon"]["efforts"], ["low", "medium", "high"])
        self.assertEqual(models["claude-sonnet-5-5"]["efforts"], ["low", "medium", "high"])

    def test_no_catalog_and_no_list_is_an_error_not_a_guess(self):
        with patch.object(rc, "MODELS", self.tmp / "models.json"):  # shipped data without a catalog
            with self.assertRaisesRegex(ValueError, "no catalog"):
                self.direct.models("claude")
        self.assertRaises(ValueError, backends.DirectBackend().models, "claude")
        self.assertRaises(ValueError, self.direct.models, "other")
        catalog = rc.Catalog(self.store.base, None, [], backend=self.direct)
        self.assertFalse(catalog.supports({"agent": "claude", "model": "opus", "effort": "ultra"}))
        self.assertFalse(catalog.supports({"agent": "other", "model": "x", "effort": "low"}))

    def test_catalog_checks_effort_and_provider(self):
        catalog = rc.Catalog(self.store.base, None, [], backend=self.direct)
        good = {"agent": "claude", "model": "opus", "effort": "max"}
        self.assertTrue(catalog.supports(good))
        self.assertFalse(catalog.supports(dict(good, model="claude-opus-4-6", effort="xhigh")))
        self.assertTrue(catalog.supports(dict(good, model="claude-opus-4-6")))
        self.assertTrue(catalog.supports({"agent": "codex", "model": "gpt-6.2-sol", "effort": "high"}))
        self.assertFalse(catalog.supports({"agent": "codex", "model": "gpt-6.2-sol", "effort": "max"}))
        self.clis.versions.pop("codex")
        catalog = rc.Catalog(self.store.base, None, [], backend=backends.DirectBackend(rc.direct_catalog))
        self.assertFalse(catalog.supports({"agent": "codex", "model": "gpt-6.2-sol", "effort": "high"}))
        self.assertTrue(catalog.supports(good))

    def test_shipped_catalog_matches_what_orca_reports(self):
        data = rc.load_models()
        self.assertEqual(set(data["catalog"]), {"claude", "codex", "antigravity"})
        agy = backends.catalog_models(data["catalog"]["antigravity"])
        self.assertEqual(agy["gemini-4-neon"]["efforts"], ["low", "medium", "high", "xhigh"])
        self.assertEqual(agy["gemini-4-hydrogen"]["efforts"], ["low", "medium", "high", "xhigh"])
        self.assertEqual(agy["gemini-4-carbon"]["efforts"], ["low", "medium", "high"])
        self.assertEqual(agy["gemini-4-neon"]["effort"], "high")
        # Every tier model and price id the wizard prefers can be chosen in direct mode.
        for provider, tiers in data["tiers"].items():
            listed = backends.catalog_models(data["catalog"][provider])
            for tier in tiers:
                self.assertTrue(rc.tier_model(provider, tier, listed, data["tiers"]) in listed, (provider, tier))

    def test_catalog_validation(self):
        base = json.loads(SHIPPED.read_text(encoding="utf-8"))
        group = {"efforts": ["low"], "models": ["m"]}
        bad = {
            "empty": {},
            "not an object": [],
            "bad provider": {"Bad Name": {"groups": [group]}},
            "no groups": {"p": {"groups": []}},
            "extra key": {"p": {"groups": [group], "command": "p"}},
            "group keys": {"p": {"groups": [{"efforts": ["low"]}]}},
            "empty efforts": {"p": {"groups": [{"efforts": [], "models": ["m"]}]}},
            "blank model": {"p": {"groups": [{"efforts": ["low"], "models": [" "]}]}},
            "repeated effort": {"p": {"groups": [{"efforts": ["low", "low"], "models": ["m"]}]}},
            "model in two groups": {"p": {"groups": [group, {"efforts": ["high"], "models": ["m"]}]}},
            "unlisted default": {"p": {"groups": [group], "default": "x"}},
            "default effort for unknown": {"p": {"groups": [group], "default_efforts": {"x": "low"}}},
            "default effort not offered": {"p": {"groups": [group], "default_efforts": {"m": "high"}}},
            "default efforts not an object": {"p": {"groups": [group], "default_efforts": []}},
        }
        for label, catalog in bad.items():
            with self.subTest(label):
                (self.tmp / "bad.json").write_text(json.dumps(dict(base, catalog=catalog)))
                with patch.object(rc, "MODELS", self.tmp / "bad.json"):
                    with self.assertRaisesRegex(ValueError, "models.json: "):
                        rc.load_models()
        (self.tmp / "bad.json").write_text(json.dumps(dict(base, catalog={"p": {"groups": [group]}})))
        with patch.object(rc, "MODELS", self.tmp / "bad.json"):
            self.assertIn("catalog", rc.load_models())
        del base["catalog"]
        (self.tmp / "bad.json").write_text(json.dumps(base))
        with patch.object(rc, "MODELS", self.tmp / "bad.json"):
            self.assertNotIn("catalog", rc.load_models())


if __name__ == "__main__":
    unittest.main()
