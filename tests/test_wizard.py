"""Offline checks for the routing wizard. Pass a skills directory optionally.

Everything runs in temporary homes and repositories with a fake Orca. A guard stops any real
orca, claude, codex or agy from starting.
"""
import contextlib
import importlib.util
import io
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

SKILLS = Path(__file__).resolve().parents[1] / "skills"
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
    SKILLS = Path(sys.argv.pop(1)).resolve()
SCRIPTS = SKILLS / "routing-config/scripts"
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPTS))

import backends  # noqa: E402
import route as resolver  # noqa: E402
import routing_config as rc  # noqa: E402
import wizard  # noqa: E402


class RealOrcaCall(BaseException):
    """Not an Exception, so no error handling can swallow it."""


REAL_ORCA = []
REAL_ORCA_FUNCTION = backends.orca
_popen = subprocess.Popen.__init__
PROVIDER_CLIS = {"claude", "codex", "agy"}


def real_cli(program):
    """Orca under any name, or one of the provider CLIs."""
    name = Path(str(program)).name.lower()
    return "orca" in name or Path(name).stem in PROVIDER_CLIS


def _guarded_popen(self, args, *rest, **options):
    program = str(args if isinstance(args, (str, os.PathLike)) else args[0])
    if real_cli(program):
        REAL_ORCA.append(program)
        raise RealOrcaCall("A test tried to start Orca or a provider CLI")
    _popen(self, args, *rest, **options)


# Never removed: a leftover thread must not reach Orca after the fakes are gone.
subprocess.Popen.__init__ = _guarded_popen


def tearDownModule():
    if REAL_ORCA:
        raise AssertionError(f"Tests tried to start Orca or a provider CLI {len(REAL_ORCA)} times")

EFFORTS = ["low", "medium", "high"]
CODEX = ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra"]
CLAUDE = ["haiku", "sonnet", "opus"]


# The tests' own model data, so editing the shipped models.json cannot break them.
MODEL_DATA = {
    "prices_checked": "2026-12-17",
    "tiers": {
        "claude": {"light": "haiku", "standard": "sonnet", "advanced": "opus"},
        "codex": {"light": "gpt-6-luna", "standard": "gpt-6.2-sol", "advanced": "gpt-6.3-astra"},
        "antigravity": {"light": "hydrogen", "standard": "neon", "advanced": "carbon"},
    },
    "prices": {
        "claude-fable-5-2": 40, "claude-fable-5-1": 50, "claude-fable-5": 50,
        "claude-opus-5-5": 20, "claude-opus-5": 25, "claude-opus-4-8": 25, "claude-opus-4-7": 25,
        "claude-opus-4-6": 25, "claude-sonnet-5-5": 10, "claude-sonnet-5": 10,
        "claude-sonnet-4-6": 15, "claude-haiku-5-5": 0.5, "claude-haiku-4-5": 5,
        "gpt-6.3-astra": 40, "gpt-6.2-astra": 40, "gpt-6-astra": 50, "gpt-6.2-sol": 10,
        "gpt-6.1-sol": 10, "gpt-6-sol": 10, "gpt-5.6-sol": 30, "gpt-6.1-terra": 5,
        "gpt-5.6-terra": 12, "gpt-6-luna": 0.5, "gpt-5.6-luna": 1.2,
        "gemini-4-carbon": 20, "gemini-4-neon": 15, "gemini-4-hydrogen": 7.5,
        "gemini-3.8-flash": 3.75, "gemini-3.6-flash": 3.75, "gemini-3.1-pro": 12,
    },
}
SHIPPED_MODELS = SCRIPTS.parent / "models.json"


class OutOfKeys(BaseException):
    """A scripted run asked for more input than it was given."""


class FakeUI:
    """Scripted keys. ("pick", text) moves to the matching line and presses enter."""

    def __init__(self, *script, size=(100, 200), mode_page=False):
        self.script = list(script)
        # Scripts written before the worker mode page existed accept its preselection.
        self.mode_page = mode_page
        self.dimensions = size
        self.frames = []
        self.seek = 0
        self.pending = []
        self.discards = []

    def discard_input(self):
        self.discards.append(self.frames[-1][0])
        self.pending.clear()

    def size(self):
        return self.dimensions

    def show(self, lines):
        self.frames.append(list(lines))

    def cursor_line(self):
        return next((line for line in self.frames[-1] if line.startswith("> ")), "")

    def read_key(self):
        if self.pending:
            return self.pending.pop(0)
        if not self.mode_page and self.frames and self.frames[-1][0] == wizard.MODE_TITLE:
            return "enter"
        while self.script:
            item = self.script[0]
            if callable(item):
                self.script.pop(0)
                item()
                continue
            if isinstance(item, tuple):
                if item[1] in self.cursor_line():
                    self.script.pop(0)
                    self.seek = 0
                    return "enter" if item[0] == "pick" else "space"
                self.seek += 1
                if self.seek > 600:
                    raise OutOfKeys(f"No line {item[1]!r} in {self.frames[-1]}")
                return "down" if self.seek <= 200 else "up"
            return self.script.pop(0)
        raise OutOfKeys(f"Out of keys at {self.frames[-1] if self.frames else None}")

    def seen(self, text):
        return any(text in line for frame in self.frames for line in frame)

    @property
    def text(self):
        return "\n".join(self.frames[-1])


def pick(label):
    return ("pick", label)


def tick(label):
    return ("tick", label)


class FakeOrca:
    def __init__(self):
        self.providers = {"codex": CODEX, "claude": CLAUDE}
        self.efforts = {}
        self.default_efforts = {}
        self.broken = set()
        self.missing = False
        self.calls = []
        self.handles = 0
        self.create_result = None
        self.on_create = None
        self.on_close = None

    def version(self):
        if self.missing:
            raise FileNotFoundError("orca")
        return "fake-orca 1.0"

    def __call__(self, *args):
        self.calls.append(args)
        if self.missing:
            raise FileNotFoundError("orca")
        if args[:2] == ("agent", "installed"):
            return {"agents": [{"id": key} for key in self.providers]}
        if args[:2] == ("agent", "models"):
            provider = args[args.index("--agent") + 1]
            if provider in self.broken:
                raise ValueError("Catalog broke at /secret/path")
            return {"models": [
                {"id": model, "efforts": [{"value": e} for e in self.efforts.get(model, EFFORTS)],
                 "defaultEffort": self.default_efforts.get(model)}
                for model in self.providers[provider]]}
        if args[:2] == ("terminal", "create"):
            if self.on_create:
                self.on_create()
            self.handles += 1
            if self.create_result is not None:
                return self.create_result
            return {"terminal": {"handle": f"term_{self.handles}"}}
        if args[:2] == ("terminal", "close"):
            if self.on_close:
                self.on_close(args)
            return {}
        raise AssertionError(args)

    def queried(self):
        return [a[a.index("--agent") + 1] for a in self.calls if a[:2] == ("agent", "models")]

    def named(self, *prefix):
        return [a for a in self.calls if a[:len(prefix)] == prefix]


class Base(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        self.home = self.tmp / "home"
        self.repo = self.tmp / "project dir"
        self.runs = self.tmp / "runs"
        for path in (self.home, self.repo, self.runs):
            path.mkdir()
        environment = {k: v for k, v in os.environ.items() if not k.startswith("ORCA_")}
        environment.update(HOME=str(self.home), USERPROFILE=str(self.home),
                           ORCA_CLI_COMMAND=str(self.tmp / "no-such-orca"),
                           GIT_CEILING_DIRECTORIES=str(self.tmp))
        self.patch(patch.dict(os.environ, environment, clear=True))
        self.orca = FakeOrca()
        self.patch(patch.object(backends, "orca", self.orca))
        self.patch(patch.object(backends, "orca_version", self.orca.version))
        rc.write(self.tmp / "models.json", MODEL_DATA)
        # create=True lets these tests run, and fail, before the file support exists.
        self.patch(patch.object(rc, "MODELS", self.tmp / "models.json", create=True))
        if hasattr(wizard, "use_models"):
            wizard.use_models(MODEL_DATA)
        self.patch(patch.object(tempfile, "tempdir", str(self.runs)))
        self.addCleanup(os.chdir, os.getcwd())
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        os.chdir(self.repo)
        self.store = rc.Store("claude", self.home, self.repo)

    def patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def main(self, *argv, **hooks):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = wizard.main(list(argv), **hooks)
        lines = output.getvalue().strip().splitlines()
        return code, (json.loads(lines[-1]) if lines else None), output.getvalue()

    def interact(self, *script, size=(100, 200)):
        ui = FakeUI(*script, size=size)
        code, result, _ = self.main("--cli", "claude", ui=ui)
        return code, result, ui

    def snapshot(self):
        found = {}
        for root in (self.home, self.repo / ".git/agent-routing"):
            for path in root.rglob("*"):
                if path.is_file():
                    found[path.relative_to(self.tmp).as_posix()] = path.read_bytes()
        return found

    def preset(self, key, providers=("codex",), model="gpt-6.2-sol"):
        route = ({"agent": providers[0], "model": model, "effort": "medium"}
                 if providers else {"agent": "direct"})
        data = rc.draft("balanced", [], None)
        data["providers"] = list(providers)
        for role in rc.ROLES:
            data["roles"][role] = [dict(route)]
        rc.write(self.store.path(key), data)
        return data


NOBODY = pick("Run everything in this session")
# Keys for a new direct-only preset up to the activation screen.
DIRECT_NEW = (pick("Create new"), "enter", NOBODY, pick("Balanced"), pick("Confirm"), "enter")
# The same with codex selected.
CODEX_NEW = (pick("Create new"), tick("codex"), "enter", pick("Balanced"), pick("Confirm"), "enter")
# Up to the table with codex and the Economy template.
TABLE = (pick("Create new"), tick("codex"), "enter", pick("Economy"))
READER, WRITER, ESCALATED = "Reader", "Writer, fixer", "Escalated fixer"
EXAMINER = "Examiner"
PROJECT = "Use in this project, automatic routing on"
MANUAL = "Use in this project, automatic routing off"
DEFAULT = "Use as default for projects without a preset, automatic routing on"
SAVE_ONLY = "Save only"


class InteractiveTests(Base):
    def test_save_only(self):
        code, result, _ = self.interact(*CODEX_NEW, pick(SAVE_ONLY), pick("Apply"))
        self.assertEqual((code, result["outcome"], result["preset"], result["scope"]),
                         (0, "saved", "balanced", None))
        self.assertEqual(self.store.preset("balanced")["providers"], ["codex"])
        self.assertFalse(self.store.settings.exists())  # Keeping the automatic mode writes nothing
        self.assertIsNone(self.store.status()["project"])

    def test_load_saved_preset(self):
        self.preset("mine")
        code, result, ui = self.interact(pick("mine"), pick(PROJECT), pick("Apply"))
        self.assertEqual((code, result["outcome"], result["scope"], result["mode"]),
                         (0, "applied", "project", "automatic"))
        self.assertFalse(ui.seen(SAVE_ONLY))
        status = self.store.status()
        self.assertEqual((status["project"], status["enabled"], status["default"]),
                         ("mine", True, None))

    def test_default_scope_warns_project_still_wins(self):
        self.preset("mine")
        self.preset("other")
        self.store.activate("other")
        _, result, ui = self.interact(pick("mine"), pick(DEFAULT), pick("Apply"))
        self.assertEqual(result["scope"], "default")
        self.assertTrue(ui.seen("'other', which still wins"))
        status = self.store.status()
        self.assertEqual((status["project"], status["default"]), ("other", "mine"))

    def test_manual_mode(self):
        self.preset("mine")
        _, result, _ = self.interact(pick("mine"), pick(MANUAL), pick("Apply"))
        self.assertEqual(result["mode"], "manual")
        self.assertFalse(self.store.status()["enabled"])
        self.assertEqual(self.store.status()["project"], "mine")

    def test_project_options_hidden_outside_git(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        os.chdir(plain)
        _, result, ui = self.interact(
            *DIRECT_NEW, pick("Use as CLI default, automatic routing on"), pick("Apply"))
        self.assertEqual(result["scope"], "default")
        self.assertFalse(ui.seen("this project"))
        self.assertFalse(ui.seen("other projects"))

    def test_cancel_at_each_screen_leaves_settings_identical(self):
        self.preset("mine")
        self.store.activate("mine")
        before = self.snapshot()
        screens = {
            "start": (),
            "leave": (pick("Leave unchanged"),),
            "providers": (pick("Create new"),),
            "no providers": (pick("Create new"), "enter"),
            "template": (pick("Create new"), tick("codex"), "enter"),
            "table": TABLE,
            "slots": (*TABLE, pick(READER)),
            "model": (*TABLE, pick(READER), "enter"),
            "others": (*TABLE, pick(READER), "enter", pick("Others")),
            "effort": (*TABLE, pick(READER), "enter", "enter"),
            "name": (*TABLE, pick("Confirm")),
            "activation": DIRECT_NEW,
            "review": (*DIRECT_NEW, pick(SAVE_ONLY)),
            "review option": (*DIRECT_NEW, pick(PROJECT), pick("Cancel")),
        }
        for screen, keys in screens.items():
            for cancel in ("q", "cancel"):
                if screen == "leave" or (screen, cancel) == ("name", "q"):
                    cancel = "cancel"
                if screen in ("leave", "review option"):
                    script = keys
                else:
                    script = (*keys, cancel)
                with self.subTest(screen=screen, key=cancel):
                    code, result, _ = self.interact(*script)
                    self.assertEqual((code, result["outcome"]), (0, "cancelled"))
                    self.assertEqual(self.snapshot(), before)

    def test_keyboard_interrupt_cancels(self):
        def interrupt():
            raise KeyboardInterrupt

        code, result, _ = self.interact(interrupt)
        self.assertEqual((code, result["outcome"]), (0, "cancelled"))

    def test_back_keeps_earlier_choices(self):
        states = []
        ui = FakeUI(
            "back", pick("Create new"), tick("codex"), tick("claude"), "enter", pick("Quality"),
            "back", "back", "back")
        ui.script += [
            lambda: states.append(ui.text), pick("Create new"),
            lambda: states.append(ui.text), "enter",
            lambda: states.append(ui.cursor_line()), "enter", pick("Confirm"),
            "enter", pick(SAVE_ONLY), pick("Go back"),
            lambda: states.append(ui.cursor_line()), "enter", pick("Apply")]
        _, result, _ = self.main("--cli", "claude", ui=ui)
        start, providers, template, activation = states
        self.assertIn("Create new", start)
        self.assertRegex(providers, r"\[1\] codex")
        self.assertRegex(providers, r"\[2\] claude")
        self.assertIn("Quality", template)
        self.assertIn(SAVE_ONLY, activation)
        self.assertEqual((result["outcome"], result["preset"]), ("saved", "quality"))
        self.assertEqual(self.store.preset("quality")["providers"], ["codex", "claude"])

    def test_visiting_a_saved_preset_keeps_ticked_providers(self):
        self.preset("mine")
        _, _, ui = self.interact(
            pick("Create new"), tick("codex"), "enter", "back", "back", pick("mine"), "back",
            pick("Create new"), "cancel")
        self.assertIn("[1] codex", ui.text)

    def test_interrupted_write_is_not_reported_as_cancel(self):
        self.preset("mine")
        with patch.object(rc.Store, "activate", side_effect=KeyboardInterrupt):
            code, result, _ = self.interact(pick("mine"), pick(PROJECT), pick("Apply"))
        self.assertEqual((code, result["outcome"]), (2, "interrupted"))
        self.assertIn("list", result["message"])

    def test_name_entry_takes_q_and_validates(self):
        keys = [*DIRECT_NEW[:-1], *["backspace"] * 8, "B", "enter", "backspace", "q", "q", "enter",
                pick(SAVE_ONLY), pick("Apply")]
        _, result, ui = self.interact(*keys)
        self.assertEqual(result["preset"], "qq")
        self.assertTrue(ui.seen("lowercase identifier"))

    def test_custom_starts_from_balanced(self):
        _, result, ui = self.interact(
            pick("Create new"), tick("codex"), "enter", pick("Custom"), pick("Confirm"), "enter",
            pick(SAVE_ONLY), pick("Apply"))
        self.assertEqual(result["preset"], "custom")
        self.assertTrue(ui.seen("Current template: Custom"))
        catalog = wizard.OnceCatalog(self.store.base, ["codex"])
        self.assertEqual(self.store.preset("custom"), rc.draft("balanced", ["codex"], catalog))

    def test_custom_hidden_without_providers(self):
        _, _, ui = self.interact(pick("Create new"), "enter", NOBODY, "cancel")
        self.assertIn("Balanced", ui.text)
        self.assertNotIn("Custom", ui.text)

    def test_replace_existing_preset_needs_explicit_choice(self):
        self.preset("balanced")
        original = self.store.path("balanced").read_bytes()
        _, result, ui = self.interact(*DIRECT_NEW, "enter", "cancel")
        self.assertIn("Choose another name", ui.text + "".join(map(str, ui.frames)))
        self.assertEqual(self.store.path("balanced").read_bytes(), original)
        _, result, ui = self.interact(
            *DIRECT_NEW, pick("Replace it"), pick(SAVE_ONLY), pick("Apply"))
        self.assertEqual(result["outcome"], "saved")
        self.assertTrue(ui.seen("Replaces the existing preset"))
        self.assertEqual(self.store.preset("balanced")["providers"], [])

    def test_stale_preset_before_apply(self):
        def change():
            self.preset("mine", model="gpt-6-luna")

        def create():
            self.preset("balanced")

        def delete():
            self.store.path("mine").unlink()

        cases = {
            "changed": (change, (pick("mine"), pick(PROJECT)), "mine"),
            "deleted": (delete, (pick("mine"), pick(PROJECT)), "mine"),
            "created": (create, (*DIRECT_NEW, pick(PROJECT)), "balanced"),
        }
        for label, (action, keys, key) in cases.items():
            with self.subTest(label):
                self.preset("mine")
                self.store.path("balanced").unlink(missing_ok=True)
                expected = []

                def concurrent():
                    action()
                    expected.append(self.snapshot())

                _, result, ui = self.interact(*keys, concurrent, pick("Apply"), "cancel")
                self.assertEqual(result["outcome"], "cancelled")
                self.assertIn("changed by another session", ui.text)
                self.assertIn("Create new", ui.text)
                self.assertEqual(self.snapshot(), expected[0])

    def test_direct_only_without_orca(self):
        # Orca is the saved choice and it is gone: the wizard offers direct-only routing.
        rc.write(self.store.settings, {"workers": "orca"})
        self.orca.missing = True
        _, result, ui = self.interact(
            pick("Create new"), "enter", pick("Balanced"), pick("Confirm"), "enter",
            pick(PROJECT), pick("Apply"))
        self.assertEqual(result["outcome"], "applied")
        self.assertTrue(ui.seen("Orca is unavailable"))
        self.assertFalse(ui.seen("Run everything in this session"))
        data = self.store.preset("balanced")
        self.assertEqual(data["providers"], [])
        self.assertTrue(all(c == [{"agent": "direct"}] for c in data["roles"].values()))

    def test_unselected_providers_never_queried(self):
        self.preset("mine")
        self.interact(pick("mine"), "cancel")
        self.interact(*CODEX_NEW, "cancel")
        self.interact(*TABLE, pick(READER), "enter", pick("Others"), "cancel")
        self.assertEqual(set(self.orca.queried()), {"codex"})
        self.orca.calls.clear()
        self.interact(*DIRECT_NEW, pick(SAVE_ONLY), pick("Apply"))
        self.assertEqual(self.orca.queried(), [])

    def test_unavailable_saved_preset_stays_and_queries_once(self):
        self.preset("mine")
        self.orca.broken.add("codex")
        _, result, ui = self.interact(pick("mine"), "cancel")
        self.assertIn("Unavailable roles: reader, writer", " ".join(ui.text.split()))
        self.assertIn("Create new", ui.text)
        self.assertEqual(self.orca.queried(), ["codex"])

    def test_catalog_failure_returns_to_providers(self):
        self.orca.broken.add("codex")
        for template in ("Economy", "Custom"):
            with self.subTest(template):
                _, result, ui = self.interact(
                    pick("Create new"), tick("codex"), "enter", pick(template), "cancel")
                self.assertIn("Could not read the model catalog", ui.text)
                self.assertIn("[1] codex", ui.text)
                self.assertNotIn("secret", ui.text)

    def test_skipped_role_warnings_on_table(self):
        self.orca.providers["codex"] = CODEX[1:]
        _, _, ui = self.interact(*TABLE, "cancel")
        self.assertIn("reader: no unique verified codex light model", " ".join(ui.text.split()))

    def test_display_is_clean_ascii_and_scrolls(self):
        self.orca.providers["codex"] = (
            [f"m{index:02d}" for index in range(30)] + ["bad\x1b[2J\n\u00e9" + "x" * 90])
        _, _, ui = self.interact(
            *TABLE, pick(READER), "enter", pick("Others"), pick("m29"), "cancel", size=(40, 12))
        for frame in ui.frames:
            self.assertLessEqual(len(frame), 12)
            for line in frame:
                self.assertLess(len(line), 40)
                self.assertTrue(line.isascii() and line.isprintable(), repr(line))

    def test_long_apply_screen_scrolls_in_a_short_window(self):
        self.preset("mine")
        ui = FakeUI(pick("mine"), pick(PROJECT), *["down"] * 40, size=(80, 10))
        ui.script += ["cancel"]
        self.main("--cli", "claude", ui=ui)
        for expected in ("reader:", "max 3 workers", "> Cancel"):
            self.assertTrue(ui.seen(expected), expected)
        self.assertTrue(all(len(frame) <= 10 for frame in ui.frames))

    def test_worker_refused_and_tty_required(self):
        with patch.dict(os.environ, ORCA_DISPATCH_ID="ctx"):
            code, result, _ = self.main("--cli", "claude", ui=FakeUI())
        self.assertEqual((code, result["outcome"]), (2, "error"))
        with patch.object(sys, "stdin", io.StringIO()):
            code, result, _ = self.main("--cli", "claude")
        self.assertEqual((code, result["outcome"]), (2, "error"))
        self.assertIn("terminal", result["message"])


class FixRoundTests(Base):
    def test_unpatched_orca_fails_loudly(self):
        with self.assertRaises(RealOrcaCall):
            REAL_ORCA_FUNCTION("agent", "installed")
        REAL_ORCA.clear()

    def test_activation_labels_separate_scope_from_switch(self):
        self.preset("mine")
        _, _, ui = self.interact(pick("mine"), "cancel", size=(80, 24))
        self.assertEqual([line[2:] for line in ui.frames[-1] if line.startswith(("> ", "  "))], [
            "Use in this project, automatic routing on",
            "Use in this project, automatic routing off",
            "Use as default for projects without a preset, automatic routing on",
            "Use as default for projects without a preset, automatic routing off"])
        text = " ".join(ui.text.split())
        self.assertIn("The preset applies where you choose. The automatic routing switch is "
                      "shared by all projects for claude.", text)
        _, _, ui = self.interact(*DIRECT_NEW, "cancel")
        self.assertIn("Save only, load nothing", ui.text)

    def test_apply_screen_separates_place_and_switch(self):
        self.preset("mine")
        self.store.activate("mine")
        for choice, place, switch in (
                (MANUAL, "this project", "off (changes from on)"),
                (PROJECT, "this project", "on (no change)"),
                (DEFAULT, "projects without their own preset", "on (no change)")):
            with self.subTest(choice):
                _, _, ui = self.interact(pick("mine"), pick(choice), "cancel", size=(80, 24))
                self.assertIn("Applies to: " + place, ui.frames[-1])
                self.assertIn("Automatic routing, shared by all claude projects: " + switch,
                              ui.frames[-1])
        _, _, ui = self.interact(*DIRECT_NEW, pick(SAVE_ONLY), "cancel")
        self.assertIn("Applies to: nowhere yet, saved only", ui.text)
        self.assertIn("claude projects: unchanged, stays on", ui.text)

    def test_save_only_over_a_preset_in_use_says_so(self):
        self.preset("balanced")
        replace = (*DIRECT_NEW, pick("Replace it"), pick(SAVE_ONLY), "cancel")
        _, _, ui = self.interact(*replace)
        text = " ".join(ui.text.split())
        self.assertNotIn("nowhere yet", text)
        self.assertIn("Projects already using it get the new version.", text)
        self.assertNotIn("This project uses it now.", text)
        self.store.activate("balanced")
        self.assertIn("This project uses it now.", " ".join(self.interact(*replace)[2].text.split()))
        self.store.project().unlink()
        self.store.activate("balanced", True)
        self.assertIn("This project uses it now.", " ".join(self.interact(*replace)[2].text.split()))

    def test_replace_always_starts_on_choose_another(self):
        self.preset("balanced")
        self.preset("other")
        lines = []
        ui = FakeUI(*DIRECT_NEW, pick("Replace it"), "back", "back",
                    *["backspace"] * 8, *"other", "enter")
        ui.script += [lambda: lines.append(ui.cursor_line()), "cancel"]
        self.main("--cli", "claude", ui=ui)
        self.assertEqual(lines, ["> Choose another name"])

    def test_keys_typed_before_review_are_discarded(self):
        self.preset("mine")
        ui = FakeUI(pick("mine"))
        ui.script += [lambda: ui.pending.append("enter"), pick(PROJECT), "cancel"]
        _, result, _ = self.main("--cli", "claude", ui=ui)
        self.assertEqual(result["outcome"], "cancelled")
        self.assertEqual(ui.discards, ["Apply"])

    def test_console_discards_pending_input(self):
        queue = ["\r", "\xe0", "P"]
        msvcrt = type("M", (), {"kbhit": lambda self: bool(queue),
                                "getwch": lambda self: queue.pop(0)})()
        with patch.dict(sys.modules, msvcrt=msvcrt):
            wizard.Console().discard_input(windows=True)
        self.assertEqual(queue, [])
        calls = []
        termios = type("T", (), {"TCIFLUSH": 7, "tcflush": lambda self, *a: calls.append(a)})()
        stdin = type("S", (), {"fileno": lambda self: 5})()
        with patch.dict(sys.modules, termios=termios), patch.object(sys, "stdin", stdin):
            wizard.Console().discard_input(windows=False)
        self.assertEqual(calls, [(5, 7)])


class RetiredRoleTests(Base):
    """Presets saved before the general role was removed keep working."""

    ROUTE = {"agent": "codex", "model": "gpt-6.2-sol", "effort": "medium", "via": "orca"}

    def old(self, general):
        data = self.preset("mine")
        data["roles"]["general"] = general
        rc.write(self.store.path("mine"), data)
        return self.store.path("mine").read_bytes()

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

    def test_old_preset_loads_resolves_and_copies_unchanged(self):
        cases = {"valid": [self.ROUTE],
                 "unavailable": [dict(self.ROUTE, model="retired-model")],
                 "other provider": [dict(self.ROUTE, agent="gone")],
                 "malformed": "nonsense"}
        for label, general in cases.items():
            with self.subTest(label):
                original = self.old(general)
                self.assertNotIn("general", self.store.preset("mine")["roles"])
                for argv in (("load", "mine"), ("show", "mine")):
                    code, output, errors = self.command(rc, *argv)
                    self.assertEqual(code, 0, errors)
                    self.assertNotIn("general", output)
                code, output, errors = self.command(resolver, "writer")
                self.assertEqual((code, json.loads(output or "null")), (0, self.ROUTE), errors)
                code, _, errors = self.command(
                    rc, "copy", "mine", "--source-cli", "claude", "--providers", "codex",
                    "--confirm", cli="codex")
                self.assertEqual(code, 0, errors)
                copied = rc.read(self.home / ".agents/routing/codex/mine.json")
                self.assertNotIn("general", copied["roles"])
                self.assertEqual(self.store.path("mine").read_bytes(), original)

    def test_wizard_loads_old_preset_without_listing_or_rewriting(self):
        original = self.old("nonsense")
        _, result, ui = self.interact(pick("mine"), pick(PROJECT), pick("Apply"))
        self.assertEqual(result["outcome"], "applied")
        self.assertFalse(ui.seen("general:"))
        self.assertEqual(self.store.path("mine").read_bytes(), original)

    def test_explicit_save_stores_without_general(self):
        data = self.preset("mine")
        data["roles"]["general"] = "nonsense"
        code, _, errors = self.command(rc, "save", "new", payload=json.dumps(data))
        self.assertEqual(code, 0, errors)
        self.assertNotIn("general", rc.read(self.store.path("new"))["roles"])

    def test_unknown_and_missing_roles_are_rejected(self):
        for label, change in (("unknown", lambda roles: roles.update(helper=[self.ROUTE])),
                              ("missing", lambda roles: roles.pop("reader"))):
            with self.subTest(label):
                data = self.preset("mine")
                change(data["roles"])
                rc.write(self.store.path("mine"), data)
                self.assertRaises(ValueError, self.store.preset, "mine")
                code, _, _ = self.command(rc, "save", "new", payload=json.dumps(data))
                self.assertEqual(code, 2)

    def test_new_drafts_lack_general(self):
        roles = {"reader", "writer", "examiner", "fixer", "escalated-fixer", "memory-auditor"}
        for template in ("economy", "balanced", "quality"):
            with self.subTest(template):
                self.assertEqual(set(rc.draft(template, [], None)["roles"]), roles)
        catalog = rc.Catalog(self.store.base, None, [])
        self.assertEqual(set(rc.custom_draft([], catalog, [rc.DIRECT] * 4)["roles"]), roles)

    def test_route_general_points_to_reader_and_writer(self):
        code, output, errors = self.command(resolver, "general")
        self.assertNotEqual(code, 0)
        self.assertEqual(output, "")
        self.assertIn("use reader for research or writer for implementation", errors)
        code, output, _ = self.command(resolver, "--help")
        self.assertEqual(code, 0)
        self.assertIn("reader", output)
        self.assertNotIn("general", output)


class TableHelpers(Base):
    def screens(self, *script, size=(80, 24)):
        """Run the script, then return the frame it ends on."""
        ui = FakeUI(*script, size=size)
        ui.script += ["cancel"]
        self.main("--cli", "claude", ui=ui)
        return ui

    def options(self, ui):
        """Option lines of the last frame, without the cursor marker."""
        return [line[2:] for line in ui.frames[-1] if line.startswith(("> ", "  "))]

    def current(self, ui):
        return ui.cursor_line()[2:]

    def row(self, ui, name):
        return " ".join(next(line for line in ui.frames[-1] if name in line).lstrip("> ").split())

    def save(self, *script):
        _, result, ui = self.interact(*script, pick("Confirm"), "enter", pick(SAVE_ONLY),
                                      pick("Apply"))
        self.assertEqual(result["outcome"], "saved")
        return self.store.preset(result["preset"]), ui

    def draft(self, template, providers=("codex",)):
        with contextlib.redirect_stderr(io.StringIO()):
            return rc.draft(template, list(providers),
                            wizard.OnceCatalog(self.store.base, list(providers)))

    def rows(self, ui):
        """Option lines as single-spaced text, without blanks or the header."""
        lines = [" ".join(line.split()) for line in self.options(ui)]
        return [line for line in lines if line and not line.startswith(("Role ", "Priority "))]


def slot(role, name, *keys):
    """Open a role, open one of its slots, press the keys and keep the change."""
    return (pick(role), pick(name), *keys, pick("Confirm"))


def other(model, effort):
    return (pick("Others"), pick(model), pick(effort))


def route(agent, model, effort="medium"):
    return {"agent": agent, "model": model, "effort": effort}


BLANK = "> -"
DIRECT_KEYS = (pick("Others"), pick("Direct (no worker)"))
REMOVE = (pick("Remove this fallback"),)
ONE = (pick("Create new"), tick("codex"), "enter", pick("Balanced"))
TWO = (pick("Create new"), tick("codex"), tick("claude"), "enter", pick("Balanced"))
THREE = (pick("Create new"), tick("codex"), tick("claude"), tick("antigravity"), "enter",
         pick("Balanced"))
QUALITY = (pick("Create new"), tick("claude"), tick("codex"), "enter", pick("Quality"))


class TableTests(TableHelpers):
    def test_three_role_lines_blank_and_confirm(self):
        # 100 columns leave room for provider names beside "(latest)".
        ui = self.screens(*TWO, size=(100, 24))
        self.assertEqual(self.rows(ui), [
            "Reader codex: GPT-6 Luna Medium Claude Haiku (latest)",
            "Writer, fixer codex: GPT-6.2 Sol Medium Claude Sonnet (latest)",
            "Examiner claude: Claude Sonnet (latest) Medium GPT-6.2 Sol",
            "Escalated fixer codex: GPT-6.3 Astra Medium Claude Opus (latest)",
            "Confirm"])
        self.assertEqual(self.options(ui)[-2:], ["", "Confirm"])
        header, *lines = [line for line in ui.frames[-1]
                          if any(word in line for word in ("Role", "Reader", "Writer", "Examiner",
                                                           "Escalated"))]
        for line in lines:
            for column in ("Model", "Effort", "Fallback"):
                at = header.index(column)
                self.assertTrue(line[at - 1] == " " and line[at] != " ", (column, line))

    def test_cursor_skips_the_blank_line(self):
        ui = self.screens(*TABLE, "down", "down", "down", "down")
        self.assertEqual(self.current(ui), "Confirm")

    def test_fallback_column_counts(self):
        self.assertTrue(self.rows(self.screens(*TABLE))[0].endswith("Low"))
        self.orca.providers["antigravity"] = ["gemini-4-hydrogen", "gemini-4-neon"]
        self.assertTrue(self.rows(self.screens(*THREE))[0].endswith("Claude Haiku (latest), ..."))

    def test_long_names_fit_and_shorten_fallback_first(self):
        long = "a-very-long-model-name-" + "x" * 60
        for first, cut_model in (("alpha", False), (long, True)):
            self.orca.providers = {"one": [first], "two": [long]}
            script = (pick("Create new"), tick("one"), tick("two"), "enter", pick("Balanced"),
                      *slot(READER, "Default", pick("one: "), pick("Medium")),
                      *slot(READER, BLANK, pick("two: "), pick("Medium")))
            ui = self.screens(*script)
            lines = [line for line in ui.frames[-1] if "Reader" in line]
            self.assertEqual(len(lines), 1)
            self.assertTrue(all(len(line) < 80 for frame in ui.frames for line in frame))
            self.assertTrue(lines[0].endswith("..."), lines[0])
            self.assertEqual("  alpha " in lines[0], not cut_model)

    def test_unedited_table_keeps_template_routes(self):
        for template in ("balanced", "economy"):
            with self.subTest(template):
                data, _ = self.save(pick("Create new"), tick("codex"), "enter",
                                    pick(template.title()))
                self.assertEqual(data, self.draft(template))

    def test_reader_row_and_slot_page_titles(self):
        ui = self.screens(*TABLE)
        self.assertTrue(self.rows(ui)[0].startswith("Reader GPT"), self.rows(ui)[0])
        self.assertEqual(self.screens(*TABLE, pick(READER)).frames[-1][0], "Reader")

    def test_direct_and_no_workers(self):
        script = [*TABLE]
        for name in (READER, WRITER, EXAMINER, ESCALATED):
            script += slot(name, "Default", *DIRECT_KEYS)
        ui = self.screens(*script)
        self.assertIn("No workers will be used", ui.text)
        self.assertIn("Reader * Direct -", self.rows(ui)[0])
        ui = self.screens(*script, pick("Confirm"), "enter", pick(SAVE_ONLY))
        self.assertIn("No workers will be used", ui.text)

    def test_edit_applies_to_the_group_only(self):
        script = (*TABLE, *slot(WRITER, "Default", *other("Astra", "High")))
        ui = self.screens(*script)
        self.assertIn("Writer, fixer *", self.current(ui))
        self.assertIn("* edited", ui.text)
        data, _ = self.save(*script)
        expected = self.draft("economy")
        for role in ("writer", "fixer"):
            expected["roles"][role] = [route("codex", "gpt-6.3-astra", "high")]
        self.assertEqual(data, expected)

    def test_escape_steps_back_one_page(self):
        before = self.screens(*TABLE).frames[-1]
        ui = self.screens(*TABLE, pick(READER), "enter", "back")
        self.assertIn("Priority", ui.text)
        ui = self.screens(*TABLE, pick(READER), "back")
        self.assertEqual(ui.frames[-1], before)
        ui = self.screens(*TABLE, pick(READER), "enter", "enter", "back")
        self.assertIn("Choose Reader model", ui.text)
        ui = self.screens(*TABLE, "back")
        self.assertIn("Balanced", self.options(ui)[0])

    def test_another_template_discards_edits(self):
        edit = (*TABLE, *slot(WRITER, "Default", *other("Astra", "High")), "back")
        self.assertIn("edited", self.screens(*edit, pick("Economy")).text)
        self.assertNotIn("edited", self.screens(*edit, pick("Balanced")).text)
        ui = self.screens(*edit, pick("Balanced"), "back", pick("Economy"))
        self.assertNotIn("edited", ui.text)

    def claude(self, *models):
        self.orca.providers = {"claude": list(models)}
        return (pick("Create new"), tick("claude"), "enter", pick("Balanced"))

    def test_lowest_cost_suggestions_one_per_family(self):
        start = self.claude("claude-fable-5-2", "claude-opus-4-8", "claude-opus-5-5", "sonnet",
                            "claude-sonnet-5-5", "claude-haiku-4-20250514", "claude-haiku-4-5")
        for name in (READER, WRITER):
            with self.subTest(name):
                ui = self.screens(*start, pick(name), "enter")
                self.assertEqual(self.options(ui), [
                    "Claude 5.5 Opus", "Claude Sonnet (latest)", "Claude 4.5 Haiku", "Others"])
                self.assertNotRegex(ui.text.lower(), "cheap|price|cost|\\$")

    def test_escalated_suggests_current_then_higher(self):
        start = self.claude("haiku", "sonnet", "opus", "fable")
        ui = self.screens(*start, pick(ESCALATED), "enter")
        self.assertEqual(self.options(ui)[:-1], ["Claude Fable (latest)", "Claude Opus (latest)"])
        self.assertEqual(self.current(ui), "Claude Opus (latest)")
        self.assertIn("Current: Claude Opus (latest)", ui.text)

    def test_cursor_on_current_model(self):
        ui = self.screens(*self.claude("haiku", "sonnet", "opus"), pick(WRITER), "enter")
        self.assertEqual(self.current(ui), "Claude Sonnet (latest)")

    def test_unknown_provider_uses_catalog_order(self):
        self.orca.providers = {"other": ["zeta", "alpha", "mid", "last"]}
        ui = self.screens(pick("Create new"), tick("other"), "enter", pick("Balanced"),
                          pick(READER), "enter")
        self.assertEqual(self.options(ui)[:-1], ["zeta", "alpha", "mid"])

    def test_names_put_version_first_and_prefix_only_when_needed(self):
        self.orca.providers = {"antigravity": ["claude-sonnet-5-5", "gemini-3.5-flash"],
                               "claude": ["claude-sonnet-5-5", "claude-haiku-5-5", "opus"]}
        start = (pick("Create new"), tick("claude"), tick("antigravity"), "enter", pick("Balanced"))
        script = (*start, *slot(WRITER, "Default", pick("claude: Claude 5.5 Sonnet"), pick("Low")),
                  *slot(WRITER, BLANK, *other("antigravity: Claude 5.5 Sonnet", "Low")),
                  *slot(WRITER, BLANK, *other("claude: Claude Opus (latest)", "Low")))
        ui = self.screens(*script)
        # Too long for one line, so the fallback is shortened and the model is not.
        self.assertIn("claude: Claude 5.5 Sonnet Low antigravity: Clau..., ...", self.rows(ui)[1])
        self.assertEqual(self.rows(self.screens(*script, pick(WRITER)))[:3], [
            "Default claude: Claude 5.5 Sonnet Low",
            "Fallback 1 antigravity: Claude 5.5 Sonnet Low",
            "Fallback 2 Claude Opus (latest) Low"])

    def test_editing_a_row_clears_only_its_warnings(self):
        start = self.claude("sonnet-1", "sonnet-2", "opus")
        self.assertIn("Warning: writer:", self.screens(*start).text)
        ui = self.screens(*start, *slot(WRITER, "Default", *other("sonnet-2", "Medium")))
        for role in ("writer", "fixer"):
            self.assertNotIn(f"Warning: {role}:", ui.text)
        for role in ("reader", "examiner"):
            self.assertIn(f"Warning: {role}:", ui.text)

    def test_effort_cursor_returns_to_the_edited_choice(self):
        ui = self.screens(*TABLE, pick(WRITER), "enter", pick("Sol"), pick("High"), "enter",
                          pick("Sol"))
        self.assertEqual(self.current(ui), "High")

    def test_no_provider_question_always_starts_on_go_back(self):
        once = (pick("Create new"), "enter", pick("Run everything"), "back")
        ui = self.screens(*once, "back", "enter")
        self.assertEqual(self.current(ui), "Go back and choose providers")

    def test_others_lists_every_model(self):
        ui = self.screens(*TABLE, pick(READER), "enter", pick("Others"))
        self.assertEqual(self.options(ui), [
            "GPT-6.3 Astra", "GPT-6.2 Sol", "GPT-6.1 Terra", "GPT-6 Luna",
            "Direct (no worker)"])

    def test_effort_order_default_and_cursor(self):
        self.orca.efforts["gpt-6.3-astra"] = ["xhigh", "low", "medium", "ultra"]
        ui = self.screens(*TABLE, pick(ESCALATED), "enter", pick("Astra"))
        self.assertIn("Choose Escalated fixer effort", ui.text)
        # Economy's escalated default is medium, which is also the current effort.
        self.assertEqual(self.options(ui), ["Extra High", "Low", "Medium (default)", "Ultra"])
        self.assertEqual(self.current(ui), "Medium (default)")
        ui = self.screens(*TABLE, pick(READER), "enter", pick("Sol"))
        self.assertEqual(self.options(ui), ["Low (default)", "Medium", "High"])
        self.assertEqual(self.current(ui), "Low (default)")

    def test_effort_default_falls_back_to_catalog(self):
        self.orca.efforts["gpt-6.3-astra"] = ["high", "xhigh"]
        self.orca.default_efforts["gpt-6.3-astra"] = "xhigh"
        keys = (*TABLE, pick(ESCALATED), "enter", pick("Astra"))
        ui = self.screens(*keys)
        self.assertEqual(self.options(ui), ["High", "Extra High (default)"])
        self.assertEqual(self.current(ui), "Extra High (default)")
        del self.orca.default_efforts["gpt-6.3-astra"]
        self.assertEqual(self.options(self.screens(*keys)), ["High", "Extra High"])

    def test_equal_prices_follow_the_ticked_provider_order(self):
        claude = [("claude", model) for model in ("sonnet", "claude-sonnet-5-5", "claude-sonnet-5")]
        codex = [("codex", model) for model in ("gpt-6.2-sol", "gpt-6.1-sol")]
        self.assertEqual(wizard.by_price(claude + codex), claude + codex)
        self.assertEqual(wizard.by_price(codex + claude), codex + claude)

    def test_dated_ids_and_new_versions_find_the_right_price(self):
        self.assertEqual(wizard.price("claude-haiku-4-5-20251001"),
                         wizard.PRICES["claude-haiku-4-5"])
        # A new version borrows the newest listed price, not the first or the highest.
        listed = {"claude-opus-4": 75, "claude-opus-5-5": 20, "claude-opus-4-8": 25}
        with patch.dict(wizard.PRICES, listed, clear=True):
            self.assertEqual(wizard.price("claude-opus-6"), 20)
            self.assertEqual(wizard.price("opus"), 20)

    def test_display_names_never_collide(self):
        for provider, model, name in (
                ("codex", "gpt-6.2-sol", "GPT-6.2 Sol"),
                ("claude", "claude-sonnet-5-5", "Claude 5.5 Sonnet"),
                ("claude", "claude-opus-5", "Claude 5 Opus"),
                ("claude", "sonnet", "Claude Sonnet (latest)"),
                ("antigravity", "gemini-3.1-pro", "Gemini 3.1 Pro"),
                ("claude", "claude-haiku-4-5-20251001", "claude-haiku-4-5-20251001"),
                ("other", "sonnet", "sonnet")):
            self.assertEqual(wizard.pretty(provider, model), name)
        names = wizard.names("claude", ["claude-opus-5", "Claude 5 Opus", "x\x00", "x"])
        self.assertEqual(len(set(names.values())), 4, names)
        self.assertEqual(names["claude-opus-5"], "Claude 5 Opus (claude-opus-5)")

    def test_confirm_revalidates(self):
        ui = FakeUI(*TABLE)
        stop = patch.object(wizard.OnceCatalog, "supports", return_value=False)
        self.addCleanup(patch.stopall)
        ui.script += [lambda: stop.start(), pick("Confirm"), "cancel"]
        self.main("--cli", "claude", ui=ui)
        self.assertIn("Current template", ui.text)
        self.assertIn("no longer available", ui.text)

    def test_no_provider_ticked_needs_a_choice(self):
        ui = self.screens(pick("Create new"))
        self.assertIn("Space", ui.text)
        ui = self.screens(pick("Create new"), "enter")
        self.assertEqual(self.current(ui), "Go back and choose providers")
        self.assertIn("Run everything in this session", self.options(ui))
        ui = self.screens(pick("Create new"), "enter", "enter")
        self.assertIn("[ ] codex", ui.text)
        ui = self.screens(pick("Create new"), "enter", NOBODY, pick("Balanced"))
        self.assertIn("No workers will be used", ui.text)

    def test_apply_screen_is_short_for_new_presets(self):
        ui = self.screens(*CODEX_NEW, pick(PROJECT))
        for expected in ("Preset: balanced", "Applies to: this project",
                         "Automatic routing, shared by all claude projects: on", "Summary:"):
            self.assertIn(expected, ui.text)
        self.assertNotIn("writer:", ui.text)
        self.preset("mine")
        ui = self.screens(pick("mine"), pick(PROJECT))
        self.assertIn("writer: GPT-6.2 Sol Medium", ui.text)


class OrderTests(TableHelpers):
    def setUp(self):
        super().setUp()
        self.orca.providers = {"codex": CODEX, "claude": ["haiku", "sonnet", "opus", "fable"],
                               "antigravity": ["gemini-4-hydrogen", "gemini-4-neon"]}

    def test_two_providers_offer_two_each_in_one_price_order(self):
        for role, models in ((READER, [SONNET, TERRA, LUNA, HAIKU]),
                             (WRITER, [SOL, SONNET, TERRA, HAIKU])):
            ui = self.screens(*TWO, pick(role), "enter")
            self.assertEqual(self.options(ui), [*models, "Others"])

    def test_three_providers_share_one_price_order(self):
        ui = self.screens(pick("Create new"), tick("antigravity"), tick("claude"), tick("codex"),
                          "enter", pick("Balanced"), pick(READER), "enter")
        self.assertEqual(self.options(ui)[:-1], [
            "antigravity: Gemini 4 Neon", "claude: Claude Sonnet (latest)", "antigravity: Gemini 4 Hydrogen",
            "codex: GPT-6.1 Terra", "claude: Claude Haiku (latest)", "codex: GPT-6 Luna"])

    def test_provider_with_one_known_family_is_topped_up(self):
        self.orca.providers["claude"] = ["mystery", "haiku", "other"]
        ui = self.screens(*TWO, pick(READER), "enter")
        self.assertEqual([line for line in self.options(ui) if line.startswith("claude")],
                         ["claude: Claude Haiku (latest)", "claude: mystery"])

    def test_one_family_provider_still_gets_two(self):
        self.orca.providers["codex"] = ["gpt-6-sol", "gpt-6.2-sol", "gpt-6.1-sol"]
        for role in (READER, WRITER, ESCALATED):
            ui = self.screens(*TWO, pick(role), "enter")
            self.assertEqual([line for line in self.options(ui) if line.startswith("codex")],
                             ["codex: GPT-6.2 Sol", "codex: GPT-6.1 Sol"])

    def test_escalated_tops_up_and_takes_two_highest_elsewhere(self):
        # Astra is already the highest codex model, so the next cheaper joins it.
        ui = self.screens(*TWO, pick(ESCALATED), "enter")
        self.assertEqual(self.options(ui)[:-1], [ASTRA, FABLE, OPUS, SOL])
        self.assertEqual(self.current(ui), ASTRA)
        ui = self.screens(pick("Create new"), tick("claude"), tick("codex"), "enter",
                          pick("Balanced"), pick(ESCALATED), "enter")
        self.assertEqual(self.options(ui)[:-1], [FABLE, ASTRA, OPUS, SOL])
        self.assertEqual(self.current(ui), OPUS)

    def test_others_orders_families_versions_and_unknowns(self):
        self.orca.providers = {"claude": [
            "zed", "claude-sonnet-4-6", "claude-haiku-4-5", "claude-sonnet-5-5", "sonnet",
            "alpha", "opus"], "other": ["b", "a"]}
        ui = self.screens(pick("Create new"), tick("claude"), tick("other"), "enter",
                          pick("Balanced"), pick(READER), "enter", pick("Others"))
        self.assertEqual(self.options(ui), [
            "claude: Claude Opus (latest)", "claude: Claude 4.6 Sonnet", "claude: Claude Sonnet (latest)",
            "claude: Claude 5.5 Sonnet", "claude: Claude 4.5 Haiku", "claude: zed",
            "claude: alpha", "other: b", "other: a", "Direct (no worker)"])
        self.assertNotRegex(ui.text.lower(), "cheap|price|cost|\\$")


class SlotTests(TableHelpers):
    def setUp(self):
        super().setUp()
        self.orca.providers["antigravity"] = ["gemini-4-hydrogen", "gemini-4-neon"]

    def test_four_slots_with_blanks(self):
        ui = self.screens(*TWO, pick(READER))
        self.assertEqual(ui.frames[-1][0], READER)
        self.assertEqual(self.rows(ui), [
            "Default GPT-6 Luna Medium", "Fallback 1 Claude Haiku (latest) Medium", "- - -", "- - -",
            "Confirm"])
        self.assertEqual(self.options(ui)[-2:], ["", "Confirm"])
        self.assertEqual(self.current(ui).split()[0], "Default")

    def test_longer_chain_shows_every_slot(self):
        tiers = MODEL_DATA["tiers"]
        rc.write(self.tmp / "models.json",
                 dict(MODEL_DATA, tiers=dict(tiers, d=tiers["claude"], e=tiers["claude"])))
        self.orca.providers.update(d=CLAUDE, e=CLAUDE)
        ui = self.screens(pick("Create new"), *map(tick, ("codex", "claude", "antigravity")),
                          tick("] d"), tick("] e"), "enter", pick("Balanced"), pick(WRITER))
        self.assertEqual(len(self.rows(ui)), 6)
        self.assertIn("Fallback 4", ui.text)

    def test_any_blank_fills_the_next_number_with_one_provider(self):
        script = (*ONE, pick(WRITER), "down", "down", "down", "enter", pick("Luna"), pick("Low"))
        self.assertIn("fixer fallback 1 model", self.screens(*script[:-2]).frames[-1][0])
        ui = self.screens(*script)
        self.assertEqual(self.current(ui).split()[:3], ["Fallback", "1", "GPT-6"])
        data, _ = self.save(*script, pick("Confirm"))
        for role in ("writer", "fixer"):
            self.assertEqual(data["roles"][role], [
                route("codex", "gpt-6.2-sol"), route("codex", "gpt-6-luna", "low")])
        self.assertEqual(len(data["roles"]["reader"]), 1)

    def test_remove_is_only_for_filled_fallbacks_and_renumbers(self):
        self.assertIn("Remove this fallback",
                      self.screens(*TWO, pick(WRITER), pick("Fallback 1")).text)
        for name in ("Default", BLANK):
            self.assertNotIn("Remove", self.screens(*TWO, pick(WRITER), pick(name)).text)
        script = (*THREE, pick(WRITER), pick("Fallback 1"), *REMOVE)
        ui = self.screens(*script)
        self.assertEqual(self.rows(ui)[1:3], ["Fallback 1 Gemini 4 Neon Medium", "- - -"])
        self.assertEqual(self.current(ui).split()[:2], ["Fallback", "1"])
        data, _ = self.save(*script, pick("Confirm"))
        before = self.draft("balanced", ("codex", "claude", "antigravity"))
        self.assertEqual(data["roles"]["writer"],
                         [before["roles"]["writer"][0], before["roles"]["writer"][2]])
        self.assertEqual(data["roles"]["reader"], before["roles"]["reader"])

    def test_default_direct_hides_and_keeps_fallbacks(self):
        script = (*TWO, pick(WRITER), pick("Default"), *DIRECT_KEYS)
        ui = self.screens(*script)
        self.assertEqual(self.rows(ui), ["Default Direct -", "Confirm"])
        self.assertIn("fallbacks are not used", ui.text)
        data, _ = self.save(*script, "enter", pick("codex: GPT-6.1 Terra"), pick("Low"),
                            pick("Confirm"))
        self.assertEqual(data["roles"]["writer"],
                         [route("codex", "gpt-6.1-terra", "low"), route("claude", "sonnet")])

    def test_duplicate_fallback_is_refused(self):
        script = (*TWO, pick(WRITER), pick("Fallback 1"), *other("codex: GPT-6.2 Sol", "Medium"))
        ui = self.screens(*script)
        self.assertIn("already in this chain", " ".join(ui.text.split()))
        self.assertIn("fallback 1 effort", ui.text)
        data, _ = self.save(*script, pick("High"), pick("Confirm"))
        self.assertEqual(data["roles"]["writer"][1], route("codex", "gpt-6.2-sol", "high"))

    def test_default_effort_change_keeps_same_provider_fallback(self):
        data, _ = self.save(*TWO, pick(WRITER), pick("Fallback 1"), *other("codex: GPT-6 Luna", "Low"),
                            pick("Default"), *other("codex: GPT-6.2 Sol", "High"), pick("Confirm"))
        self.assertEqual(data["roles"]["writer"], [
            route("codex", "gpt-6.2-sol", "high"), route("codex", "gpt-6-luna", "low")])

    def test_tight_table_drops_the_provider_before_fallback_names(self):
        self.orca.providers = {
            "antigravity": ["gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"],
            "claude": ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"], "codex": CODEX}
        keys = (pick("Create new"), tick("antigravity"), tick("claude"), tick("codex"), "enter",
                pick("Balanced"))
        rows = self.rows(self.screens(*keys))
        for row_text, fallback in zip((rows[0], rows[1], rows[3]),
                                      ("5.5 Haiku", "5.5 Sonnet", "5.5 Opus")):
            self.assertIn("Claude " + fallback + ", ...", row_text)
            self.assertNotIn("antigravity:", row_text)
        wide = self.rows(self.screens(*keys, size=(120, 24)))
        self.assertIn("antigravity: Gemini 4 Hydrogen", wide[0])

    def test_default_equal_to_a_fallback_drops_it_with_notice(self):
        script = (*TWO, pick(WRITER), pick("Default"), pick("claude: Claude Sonnet (latest)"),
                  pick("Medium"))
        ui = self.screens(*script)
        self.assertIn("was a fallback", ui.text)
        self.assertEqual(self.rows(ui)[:2], ["Default Claude Sonnet (latest) Medium", "- - -"])
        data, _ = self.save(*script, pick("Confirm"))
        self.assertEqual(data["roles"]["writer"], [route("claude", "sonnet")])
        ui = self.screens(*TWO, pick(WRITER), pick("Default"), "enter", "enter")
        self.assertNotIn("was a fallback", ui.text)

    def test_confirm_keeps_and_escape_discards(self):
        edit = (*TWO, pick(WRITER), pick("Fallback 1"), *other("claude: Claude Opus (latest)", "High"))
        self.assertNotIn("discards", self.screens(*TWO, pick(WRITER)).text)
        ui = self.screens(*edit)
        self.assertIn("esc discards changes", ui.frames[-1][-1])
        self.assertEqual(self.current(ui).split()[:2], ["Fallback", "1"])
        ui = self.screens(*edit, "back")
        self.assertIn("Writer, fixer", self.current(ui))
        self.assertIn("Claude Sonnet (latest)", self.current(ui))
        self.assertNotIn("edited", ui.text)
        ui = self.screens(*edit, pick("Confirm"))
        self.assertTrue(self.current(ui).startswith("Writer, fixer *"))
        # Only this visit's changes are discarded.
        data, _ = self.save(*edit, pick("Confirm"), pick(WRITER), pick("Fallback 1"), *REMOVE,
                            "back")
        self.assertEqual(data["roles"]["writer"][1], route("claude", "opus", "high"))

    def test_remembered_fallbacks_and_history(self):
        opus = route("claude", "opus", "high")
        luna = route("codex", "gpt-6-luna", "low")
        codex_fb = slot(WRITER, "Fallback 1", *other("codex: GPT-6 Luna", "Low"))
        none_fb = slot(WRITER, "Fallback 1", *REMOVE)
        to_opus = slot(WRITER, "Default", *other("claude: Claude Opus (latest)", "High"))
        to_direct = slot(WRITER, "Default", *DIRECT_KEYS)
        for name, script, chain in (
                ("removed stays removed after a provider change", (*none_fb, *to_opus), [opus]),
                ("removed stays removed after Direct",
                 (*none_fb, *to_direct, *to_opus), [opus]),
                ("edited survives Direct", (*codex_fb, *to_direct, *to_opus), [opus, luna])):
            with self.subTest(name):
                self.store.path("balanced").unlink(missing_ok=True)
                data, _ = self.save(*TWO, *script)
                self.assertEqual(data["roles"]["writer"], chain)

    def test_fallback_model_page_and_effort_default(self):
        ui = self.screens(*TWO, pick(WRITER), pick("Fallback 1"))
        self.assertIn("Choose Writer, fixer fallback 1 model", ui.text)
        self.assertEqual(self.options(ui)[-2:], ["Others", "Remove this fallback"])
        self.assertEqual(self.current(ui), "claude: Claude Sonnet (latest)")
        self.assertNotIn("Direct", self.screens(*TWO, pick(WRITER), pick("Fallback 1"),
                                                pick("Others")).text)
        ui = self.screens(*TWO, pick(WRITER), pick("Fallback 1"), "enter")
        self.assertEqual(self.current(ui), "Medium (default)")

    def test_long_names_wrap_on_the_slot_page(self):
        long = "a-very-long-model-name-" + "x" * 70 + "end"
        self.orca.providers = {"one": [long]}
        ui = self.screens(pick("Create new"), tick("one"), "enter", pick("Balanced"),
                          pick(READER), "enter", "enter", pick("a-very"),
                          pick("Medium"))
        self.assertTrue(all(len(line) < 80 for frame in ui.frames for line in frame))
        self.assertIn("xend", "".join(ui.text.split()))


REAL = {
    "claude": ["haiku", "sonnet", "opus", "fable", "claude-opus-5-5", "claude-opus-5",
               "claude-sonnet-5-5"],
    "codex": ["gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-luna",
              "gpt-5.6-sol"],
    "antigravity": ["gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen", "claude-opus-5-5",
                    "claude-sonnet-5-5"],
}
SONNET, HAIKU = "claude: Claude Sonnet (latest)", "claude: Claude Haiku (latest)"
OPUS, FABLE = "claude: Claude Opus (latest)", "claude: Claude Fable (latest)"
ASTRA, SOL = "codex: GPT-6.3 Astra", "codex: GPT-6.2 Sol"
TERRA, LUNA = "codex: GPT-6.1 Terra", "codex: GPT-6 Luna"


class PriceTests(TableHelpers):
    def setUp(self):
        super().setUp()
        self.orca.providers = {name: list(models) for name, models in REAL.items()}

    def start(self, template, *providers):
        return (pick("Create new"), *map(tick, providers), "enter", pick(template.title()))

    def page(self, template, providers, role, name="Default"):
        ui = self.screens(*self.start(template, *providers), pick(role), pick(name))
        return [line for line in self.options(ui)
                if line not in ("Others", "Remove this fallback")]

    def test_balanced_suggestions_claude_and_codex(self):
        for providers, pages in {
            ("claude", "codex"): ([SONNET, TERRA, HAIKU, LUNA], [SONNET, SOL, TERRA, HAIKU],
                                  [SOL, TERRA, SONNET, HAIKU], [FABLE, ASTRA, OPUS, SOL]),
            ("codex", "claude"): ([SONNET, TERRA, LUNA, HAIKU], [SOL, SONNET, TERRA, HAIKU],
                                  [SONNET, HAIKU, SOL, TERRA], [ASTRA, FABLE, OPUS, SOL]),
        }.items():
            for role, models in zip((READER, WRITER, EXAMINER, ESCALATED), pages):
                with self.subTest(providers=providers, role=role):
                    self.assertEqual(self.page("balanced", providers, role), models)

    def test_quality_suggestions_claude_and_codex(self):
        for providers, pages in {
            ("claude", "codex"): ([SONNET, SOL, TERRA, HAIKU], [ASTRA, OPUS, SONNET, SOL],
                                  [ASTRA, SOL, OPUS, SONNET], [FABLE, ASTRA, OPUS, SOL]),
            ("codex", "claude"): ([SOL, SONNET, TERRA, HAIKU], [ASTRA, OPUS, SOL, SONNET],
                                  [OPUS, SONNET, ASTRA, SOL], [ASTRA, FABLE, OPUS, SOL]),
        }.items():
            for role, models in zip((READER, WRITER, EXAMINER, ESCALATED), pages):
                with self.subTest(providers=providers, role=role):
                    self.assertEqual(self.page("quality", providers, role), models)

    def test_real_antigravity_names(self):
        providers = ("claude", "antigravity")
        sonnet, hydrogen = "antigravity: Claude 5.5 Sonnet", "antigravity: Gemini 4 Hydrogen"
        self.assertEqual(self.page("balanced", providers, READER),
                         [SONNET, sonnet, hydrogen, HAIKU])
        self.assertEqual(self.page("balanced", providers, WRITER),
                         ["antigravity: Gemini 4 Neon", SONNET, sonnet, HAIKU])
        self.assertEqual(self.page("balanced", providers, ESCALATED), [
            FABLE, OPUS, "antigravity: Claude 5.5 Opus", "antigravity: Gemini 4 Carbon"])

    def test_antigravity_templates_use_gemini_4(self):
        hydrogen, neon, carbon = (f"gemini-4-{name}" for name in ("hydrogen", "neon", "carbon"))
        for template, expected in (("economy", [hydrogen, neon, neon, neon, neon]),
                                   ("balanced", [hydrogen, neon, neon, neon, carbon]),
                                   ("quality", [neon, carbon, carbon, carbon, carbon])):
            with self.subTest(template):
                roles = self.draft(template, ("antigravity",))["roles"]
                self.assertEqual([roles[role][0]["model"] for role in rc.ROLES], expected)

    def test_every_template_route_is_on_the_first_page(self):
        self.orca.providers["antigravity"] += ["gemini-3.8-flash", "gemini-3.1-pro"]
        groups = dict(zip((READER, WRITER, EXAMINER, ESCALATED), rc.CUSTOM_GROUPS))
        combos = [c for n in (1, 2, 3) for c in itertools.permutations(REAL, n)]
        for template, providers in itertools.product(("balanced", "economy", "quality"), combos):
            data = self.draft(template, providers)
            ui = FakeUI()
            screen = wizard.Wizard(ui, self.store, None)
            screen.providers, screen.draft, screen.data = list(providers), data, data
            screen.catalog = wizard.OnceCatalog(self.store.base, list(providers))
            for group, roles in enumerate(groups.values()):
                for slot, wanted in enumerate(data["roles"][roles[0]]):
                    if wanted == rc.DIRECT:
                        continue
                    with self.subTest(template=template, providers=providers, group=group,
                                      slot=slot):
                        offered = screen.suggestions(group, slot)
                        for route in data["roles"][roles[0]]:
                            self.assertIn((route["agent"], route["model"]), offered)

    def test_others_is_ordered_by_price_across_providers(self):
        ui = self.screens(*self.start("balanced", "claude", "codex"), pick(EXAMINER),
                          pick("Default"), pick("Others"))
        self.assertEqual(self.options(ui)[:-1], [
            FABLE, ASTRA, "codex: GPT-5.6 Sol", "claude: Claude 5 Opus", OPUS,
            "claude: Claude 5.5 Opus", SONNET, "claude: Claude 5.5 Sonnet", SOL,
            "codex: GPT-6.1 Sol", TERRA, HAIKU, LUNA])
        self.assertNotIn("$", ui.text)

    def test_unlisted_ids_take_their_family_price_or_go_last(self):
        self.orca.providers = {"claude": ["mystery", "claude-haiku-4-5", "claude-opus-6",
                                          "claude-sonnet-5-5", "claude-haiku-4-5-20251001"]}
        ui = self.screens(*self.start("balanced", "claude"), pick(READER), pick("Default"),
                          pick("Others"))
        self.assertEqual(self.options(ui)[:-1], [
            "Claude 6 Opus", "Claude 5.5 Sonnet", "Claude 4.5 Haiku",
            "claude-haiku-4-5-20251001", "mystery"])

    def test_a_model_chosen_from_others_stays_listed(self):
        for role in (WRITER, ESCALATED):
            with self.subTest(role):
                ui = self.screens(*self.start("balanced", "claude", "codex"),
                                  *slot(role, "Default", *other("codex: GPT-5.6 Sol", "Low")),
                                  pick(role), pick("Default"))
                self.assertEqual(self.current(ui), "codex: GPT-5.6 Sol")

    def test_cursor_is_on_the_current_model(self):
        for role in (READER, WRITER, EXAMINER, ESCALATED):
            with self.subTest(role):
                ui = self.screens(*self.start("quality", "claude", "codex"), pick(role),
                                  pick("Default"))
                self.assertNotEqual(self.current(ui), "Others")


class ExaminerTests(TableHelpers):
    def test_template_groups_share_tier_and_effort(self):
        for template in ("balanced", "economy", "quality"):
            roles = rc.read(rc.TEMPLATES / (template + ".json"))["roles"]
            for group in rc.CUSTOM_GROUPS:
                with self.subTest(template=template, group=group):
                    self.assertEqual(len({(roles[r]["tier"], roles[r]["effort"])
                                          for r in group}), 1)

    def test_groups_and_custom_draft_take_four_routes(self):
        self.assertEqual(rc.CUSTOM_GROUPS, (("reader",), ("writer", "fixer"), ("examiner",),
                                            ("escalated-fixer",)))
        catalog = wizard.OnceCatalog(self.store.base, ["codex"])
        choices = [route("codex", model) for model in CODEX]
        data = rc.custom_draft(["codex"], catalog, choices)
        self.assertEqual([data["roles"][r][0] for r in rc.ROLES],
                         [choices[0], choices[1], choices[2], choices[1], choices[3]])
        self.assertEqual(list(data["roles"]), [*rc.ROLES, rc.AUDITOR])
        for wrong in (choices[:3], choices + choices[:1]):
            with self.assertRaisesRegex(ValueError, "exactly 4 routes"):
                rc.custom_draft(["codex"], catalog, wrong)

    def test_draft_examiner_prefers_another_provider(self):
        for providers in (("claude", "codex"), ("codex", "claude")):
            with self.subTest(providers):
                roles = self.draft("balanced", providers)["roles"]
                self.assertEqual([r["agent"] for r in roles["writer"]], list(providers))
                self.assertEqual([r["agent"] for r in roles["examiner"]], list(providers[::-1]))
                self.assertEqual([r["agent"] for r in roles["fixer"]], list(providers))
        self.assertEqual(self.draft("balanced", ("claude",))["roles"]["examiner"],
                         self.draft("balanced", ("claude",))["roles"]["writer"])

    def test_direct_writer_leaves_examiner_order(self):
        self.orca.efforts.update({m: ["high"] for m in ("opus", "gpt-6.3-astra")})
        template = rc.read(rc.TEMPLATES / "quality.json")
        template["roles"]["writer"]["effort"] = "low"
        template["roles"]["examiner"]["effort"] = "high"
        folder = self.tmp / "templates"
        folder.mkdir()
        rc.write(folder / "quality.json", template)
        with patch.object(rc, "TEMPLATES", folder):
            roles = self.draft("quality", ("claude", "codex"))["roles"]
        self.assertEqual(roles["writer"], [rc.DIRECT])
        self.assertEqual([r["agent"] for r in roles["examiner"]], ["claude", "codex"])

    def test_four_rows_fit_80_by_24(self):
        ui = self.screens(*TWO)
        self.assertEqual([line.split("  ")[0] for line in self.rows_raw(ui)],
                         [READER, WRITER, EXAMINER, ESCALATED, "Confirm"])
        self.assertNotIn("more below", ui.text)

    def rows_raw(self, ui):
        return [line for line in self.options(ui) if line and not line.startswith("Role ")]

    def test_editing_writer_leaves_examiner_and_page_follows_writer(self):
        # Codex is ticked first, so it writes and Claude examines.
        row = "Examiner claude: Claude Sonnet (latest) Medium GPT-6.2 Sol"
        self.assertEqual(self.rows(self.screens(*TWO, size=(100, 24)))[2], row)
        script = (*TWO, *slot(WRITER, "Default", *other("claude: Claude Opus (latest)", "Low")))
        self.assertEqual(self.rows(self.screens(*script, size=(100, 24)))[2], row)
        ui = self.screens(*TWO, pick(EXAMINER), pick("Default"))
        self.assertTrue(self.options(ui)[0].startswith("claude:"), self.options(ui))
        ui = self.screens(*script, pick(EXAMINER), pick("Default"))
        self.assertTrue(self.options(ui)[0].startswith("codex:"), self.options(ui))

    def test_saves_different_writer_and_examiner(self):
        data, _ = self.save(*TWO, *slot(EXAMINER, "Default", *other("claude: Claude Opus (latest)", "High")),
                            *slot(EXAMINER, "Fallback 1", pick("Remove this fallback")))
        self.assertEqual(data["roles"]["examiner"], [route("claude", "opus", "high")])
        self.assertEqual(data["roles"]["writer"],
                         [route("codex", "gpt-6.2-sol"), route("claude", "sonnet")])
        self.assertEqual(data["roles"]["fixer"], data["roles"]["writer"])


class ModelDataTests(TableHelpers):
    def write_models(self, data):
        path = self.tmp / "models.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def changed(self, *keys, value):
        data = json.loads(json.dumps(MODEL_DATA))
        target = data
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
        return data

    def broken(self):
        without = {key: value for key, value in MODEL_DATA.items() if key != "prices"}
        two_tiers = self.changed("tiers", "codex", value={"light": "a", "standard": "b"})
        yield "missing", None, "not found"
        yield "not JSON", "{", "not valid JSON"
        yield "not an object", [], "prices_checked, tiers and prices"
        yield "missing key", without, "prices_checked, tiers and prices"
        yield "extra key", dict(MODEL_DATA, other=1), "prices_checked, tiers and prices"
        yield "empty date", self.changed("prices_checked", value=""), "prices_checked"
        yield "no providers", self.changed("tiers", value={}), "tiers"
        yield "two tiers", two_tiers, "light, standard and advanced"
        yield "empty tier", self.changed("tiers", "codex", "light", value=" "), "codex"
        yield "no prices", self.changed("prices", value={}), "prices"
        for price in (0, -1, "3", True, None, float("nan"), float("inf")):
            yield f"price {price!r}", self.changed("prices", "gpt-6-sol", value=price), "gpt-6-sol"

    def test_shipped_file_is_valid(self):
        with patch.object(rc, "MODELS", SHIPPED_MODELS):
            self.assertEqual(set(rc.load_models()), {"prices_checked", "tiers", "prices", "catalog"})

    def test_invalid_file_stops_drafting_and_the_wizard(self):
        for label, data, problem in self.broken():
            with self.subTest(label):
                (self.tmp / "models.json").unlink(missing_ok=True)
                if data is not None:
                    self.write_models(data)
                with self.assertRaisesRegex(ValueError, "models.json: .*" + problem):
                    rc.draft("balanced", [], None)
                before = self.snapshot()
                code, result, ui = self.interact("enter")
                self.assertEqual((code, result["outcome"]), (2, "error"))
                self.assertIn("models.json", result["message"])
                self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.orca.calls, [])

    def test_launcher_reports_invalid_file_without_opening_a_terminal(self):
        self.write_models("{")
        before = self.snapshot()
        code, result, output = self.main(
            "--launch", "--cli", "claude", "--as-role", "coordinator",
            wait=lambda handle, ms: self.fail("waited"))
        self.assertEqual((code, result["outcome"]), (2, "error"))
        self.assertIn("models.json: not valid JSON", result["message"])
        self.assertNotIn(str(self.tmp), output)
        self.assertEqual((self.snapshot(), self.orca.calls), (before, []))
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_one_tier_rule_for_every_provider(self):
        tiers = {name: {"standard": word} for name, word in
                 (("codex", "gpt-6.2-sol"), ("claude", "sonnet"), ("other", "max"))}
        for provider, models, expected in (
                ("codex", ["gpt-6.2-sol", "gpt-6-sol"], "gpt-6.2-sol"),
                ("codex", ["gpt-6-sol"], None),
                ("claude", ["sonnet", "claude-sonnet-5"], "sonnet"),
                ("claude", ["claude-sonnet-5", "claude-opus-5"], "claude-sonnet-5"),
                ("claude", ["claude-sonnet-5", "claude-sonnet-4-6"], None),
                ("other", ["other-max-1"], "other-max-1"),
                ("unlisted", ["sonnet"], None)):
            with self.subTest(provider=provider, models=models):
                self.assertEqual(rc.tier_model(provider, "standard", models, tiers), expected)

    def test_editing_only_the_file_adopts_a_new_model(self):
        self.orca.providers = {"claude": ["haiku", "sonnet", "opus", "claude-mythos-6"]}
        start = (pick("Create new"), tick("claude"), "enter", pick("Balanced"))

        def observe():
            writer = self.draft("balanced", ("claude",))["roles"]["writer"][0]["model"]
            first = self.options(self.screens(*start, pick(WRITER), "enter"))
            others = self.options(self.screens(*start, pick(WRITER), "enter", pick("Others")))
            return writer, first, others

        writer, first, others = observe()
        self.assertEqual(writer, "sonnet")
        self.assertNotIn("Claude 6 Mythos", first)
        self.assertEqual(others[-2], "Claude 6 Mythos")  # Unpriced, so last before Direct.
        data = self.changed("tiers", "claude", "standard", value="mythos")
        data["prices"]["claude-mythos-6"] = 1000
        self.write_models(data)
        writer, first, others = observe()
        self.assertEqual(writer, "claude-mythos-6")
        self.assertEqual(first[0], "Claude 6 Mythos")
        self.assertEqual(others[0], "Claude 6 Mythos")
        self.assertEqual(wizard.pretty("claude", "mythos"), "Claude Mythos (latest)")

    def test_task_routing_has_no_models_of_its_own(self):
        self.assertFalse((SKILLS / "task-routing/models.json").exists())

    def test_no_model_names_in_python(self):
        words = {part for model in MODEL_DATA["prices"] for part in model.split("-")[1:]
                 if part.isalpha()}
        for name in ("wizard.py", "routing_config.py", "route.py"):
            source = (SCRIPTS / name).read_text(encoding="utf-8").lower()
            for word in sorted(words):
                with self.subTest(file=name, word=word):
                    self.assertNotRegex(source, rf"\b{word}\b")


class KeyTests(unittest.TestCase):
    def decode(self, function, data):
        source = iter(data)
        return function(lambda *args: next(source))

    def test_windows_keys(self):
        for data, key in [("\r", "enter"), (" ", "space"), ("\x1b", "back"), ("\x03", "cancel"),
                          ("\x08", "backspace"), ("q", "q"), (["\xe0", "H"], "up"),
                          (["\xe0", "P"], "down"), (["\x00", "K"], "back"), (["\xe0", "M"], "")]:
            with self.subTest(data=data):
                self.assertEqual(self.decode(wizard.windows_key, data), key)

    def test_posix_keys(self):
        def read(data):
            source = list(data)
            return wizard.posix_key(lambda wait=True: source.pop(0) if source else "")

        for data, key in [("\r", "enter"), ("\n", "enter"), (" ", "space"), ("\x1b", "back"),
                          ("\x1b[A", "up"), ("\x1bOB", "down"), ("\x1b[D", "back"),
                          ("\x1b[3~", ""), ("\x7f", "backspace"), ("a", "a"), ("\x03", "cancel")]:
            with self.subTest(data=data):
                self.assertEqual(read(data), key)

    def test_posix_terminal_restored_on_every_exit(self):
        calls = []

        class Termios:
            TCSADRAIN = 1

            def tcgetattr(self, fd):
                return ["saved"]

            def tcsetattr(self, fd, when, value):
                calls.append(value)

        class Tty:
            def setcbreak(self, fd):
                calls.append("cbreak")

        with patch.dict(sys.modules, termios=Termios(), tty=Tty()):
            for error in (None, KeyboardInterrupt, ValueError):
                calls.clear()
                with contextlib.suppress(KeyboardInterrupt, ValueError):
                    with wizard.cbreak(0):
                        if error:
                            raise error
                self.assertEqual(calls, ["cbreak", ["saved"]])


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class LauncherTests(Base):
    def setUp(self):
        super().setUp()
        self.preset("mine")
        self.clock = Clock()

    def run_dir(self):
        command = self.orca.named("terminal", "create")[-1]
        command = command[command.index("--command") + 1]
        return Path(command.split('--request "')[1].split('"')[0])

    def wizard(self, directory, *script):
        """Run the terminal side of the handshake with scripted keys."""
        previous = os.getcwd()
        try:
            with contextlib.redirect_stdout(io.StringIO()) as output:
                wizard.main(["--request", str(directory)], ui=FakeUI(*script))
            return output.getvalue()
        finally:
            os.chdir(previous)

    def launch(self, wait, *extra, cli="claude", role="coordinator", sleep=None, **hooks):
        code, result, output = self.main(
            "--launch", "--cli", cli, "--as-role", role, *extra,
            wait=wait, clock=self.clock, sleep=sleep or self.clock.sleep, **hooks)
        for private in (str(self.tmp), self.tmp.as_posix(), str(SCRIPTS), "Traceback"):
            self.assertNotIn(private, output)
        self.assertEqual(list(self.runs.iterdir()), [], "temporary directory left behind")
        return code, result

    def complete(self, *script):
        def wait(handle, milliseconds):
            self.wizard(self.run_dir(), *script)

        return self.launch(wait)

    APPLY = (pick("mine"), pick(PROJECT), pick("Apply"))

    def test_success(self):
        code, result = self.complete(*self.APPLY)
        self.assertEqual(code, 0)
        self.assertEqual(result, {"outcome": "applied", "preset": "mine", "scope": "project",
                                  "enabled": True, "project": "mine", "default": None})
        create = self.orca.named("terminal", "create")[0]
        self.assertEqual(create[create.index("--worktree") + 1], "path:" + self.repo.as_posix())
        self.assertIn("--focus", create)
        self.assertIn("--title", create)
        command = create[create.index("--command") + 1]
        self.assertTrue(command.startswith(
            f'uv run --offline --no-project python -B "{(SCRIPTS / "wizard.py").as_posix()}" --request "'))
        self.assertTrue(command.endswith('"; exit'))
        self.assertNotIn("\\", command)
        shell = create[create.index("--shell") + 1] if "--shell" in create else None
        self.assertEqual(shell, "powershell.exe" if os.name == "nt" else None)
        self.assertEqual(self.orca.named("terminal", "close"), [])

    def test_saved_and_cancel(self):
        code, result = self.complete(*DIRECT_NEW, pick(SAVE_ONLY), pick("Apply"))
        self.assertEqual((code, result["outcome"], result["preset"]), (0, "saved", "balanced"))
        before = self.snapshot()
        code, result = self.complete("cancel")
        self.assertEqual((code, result["outcome"]), (0, "cancelled"))
        self.assertEqual(self.snapshot(), before)

    def test_wait_arguments_and_timeout_range(self):
        seen = []
        self.launch(lambda handle, ms: seen.append((handle, ms)) or True)
        self.launch(lambda handle, ms: seen.append((handle, ms)) or True, "--timeout", "60")
        self.assertEqual(seen, [("term_1", 480000), ("term_2", 60000)])
        for value in ("0", "100000"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.main("--launch", "--cli", "claude", "--as-role", "coordinator", "--timeout", value)

    def test_real_wait_command(self):
        calls = []
        def run(args, **kw):
            calls.append((args, kw))
            return subprocess.CompletedProcess(args, len(calls) - 1)

        with patch.object(wizard.subprocess, "run", run):
            self.assertIs(wizard.wait_for_exit("term_9", 5000), True)
            self.assertIs(wizard.wait_for_exit("term_9", 5000), False)
        args, kwargs = calls[0]
        self.assertEqual(args[1:], ["terminal", "wait", "--terminal", "term_9", "--for", "exit",
                                    "--timeout-ms", "5000", "--json"])
        self.assertGreater(kwargs["timeout"], 5)

    def test_wait_failure_still_reads_receipt(self):
        def wait(handle, ms):
            self.wizard(self.run_dir(), *self.APPLY)
            raise subprocess.TimeoutExpired("orca", 1)

        code, result = self.launch(wait)
        self.assertEqual((code, result["outcome"]), (0, "applied"))

    def test_timeout_expires_request_and_closes_own_terminal(self):
        state = []
        self.orca.on_close = lambda args: state.append(
            sorted(p.name for p in self.run_dir().iterdir()))
        before = self.snapshot()
        code, result = self.launch(lambda handle, ms: self.clock.sleep(ms / 1000))
        self.assertEqual((code, result["outcome"]), (2, "timeout"))
        self.assertEqual(state, [["expired.json"]])
        self.assertEqual(self.orca.named("terminal", "close"),
                         [("terminal", "close", "--terminal", "term_1")])
        self.assertEqual(self.snapshot(), before)

    def test_late_apply_after_expiry_writes_nothing(self):
        ready, release = threading.Event(), threading.Event()
        threads = []

        def finish():
            release.set()
            for thread in threads:
                thread.join(20)

        # Runs before the fakes are removed, so a failure cannot leave the thread on real Orca.
        self.addCleanup(finish)

        def hold():
            ready.set()
            release.wait(20)

        ui = FakeUI(pick("mine"), pick(PROJECT), hold, pick("Apply"), "enter")

        def wait(handle, ms):
            directory = self.run_dir()
            threads.append(threading.Thread(
                target=wizard.main, args=(["--request", str(directory)],), kwargs={"ui": ui}))
            threads[0].start()
            self.assertTrue(ready.wait(20))
            self.clock.sleep(ms / 1000)

        before = self.snapshot()
        code, result = self.launch(wait)
        self.assertEqual(result["outcome"], "timeout")
        with contextlib.redirect_stdout(io.StringIO()):
            finish()
        os.chdir(self.repo)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(ui.seen("expired"))

    def test_claim_blocks_write_once_expired(self):
        def expire():
            directory = self.run_dir()
            (directory / "request.json").rename(directory / "expired.json")

        before = self.snapshot()
        self.complete(pick("mine"), pick(PROJECT), expire, pick("Apply"), "enter")
        self.assertEqual(self.snapshot(), before)

    def test_claimed_just_before_timeout(self):
        def wait(handle, ms):
            directory = self.run_dir()
            request = json.loads((directory / "request.json").read_text())
            del request["deadline"]
            (directory / "request.json").rename(directory / "claimed.json")
            self.clock.sleep(ms / 1000)

            def finish(seconds):
                self.clock.now += seconds
                self.store.activate("mine")
                rc.write(directory / "receipt.json", dict(
                    request, outcome="applied", preset="mine", scope="project", mode="automatic"))

            self.later = finish

        self.later = None
        sleep = self.clock.sleep
        self.clock.sleep = lambda s: self.later(s) if self.later else sleep(s)
        code, result = self.launch(wait)
        self.assertEqual((code, result["outcome"]), (0, "applied"))

    def test_claimed_without_receipt_is_interrupted(self):
        def wait(handle, ms):
            directory = self.run_dir()
            (directory / "request.json").rename(directory / "claimed.json")
            return True

        code, result = self.launch(wait)
        self.assertEqual((code, result["outcome"]), (2, "interrupted"))
        self.assertIn("check", result["message"].lower())
        self.assertLess(self.clock.now, 60)

    def test_interrupted_write_in_terminal(self):
        with patch.object(rc.Store, "activate", side_effect=KeyboardInterrupt):
            code, result = self.complete(*self.APPLY)
        self.assertEqual((code, result["outcome"]), (2, "interrupted"))
        self.assertIn("check", result["message"].lower())

    def test_non_git_project_may_contain_temp_directory(self):
        os.chdir(self.tmp)
        code, result = self.launch(lambda h, ms: self.wizard(self.run_dir(), "cancel"))
        self.assertEqual((code, result["outcome"]), (0, "cancelled"))

    def test_closed_terminal(self):
        before = self.snapshot()
        code, result = self.launch(lambda handle, ms: True)
        self.assertEqual((code, result["outcome"]), (2, "interrupted"))
        self.assertIn("nothing was written", result["message"])
        self.assertEqual(self.snapshot(), before)

    def receipt(self, **changes):
        def wait(handle, ms):
            directory = self.run_dir()
            data = json.loads((directory / "request.json").read_text())
            del data["deadline"]
            data.update(outcome="cancelled", preset=None, scope=None, mode=None)
            data.update(changes)
            rc.write(directory / "receipt.json", data)

        return self.launch(wait)

    def test_receipt_control(self):
        self.assertEqual(self.receipt()[1]["outcome"], "cancelled")

    def test_bad_receipts_are_invalid(self):
        cases = {
            "stale id": {"id": "0" * 32}, "wrong project": {"project": str(self.tmp / "other")},
            "wrong cli": {"cli": "codex"}, "unknown outcome": {"outcome": "timeout"},
            "bad preset": {"preset": "../x"}, "extra field": {"extra": 1},
            "applied without preset": {"outcome": "applied"},
        }
        for label, changes in cases.items():
            with self.subTest(label):
                code, result = self.receipt(**changes)
                self.assertEqual((code, result["outcome"], result["preset"]), (2, "invalid", None))

    def test_malformed_receipt(self):
        for body in ("{", "[]", "{}"):
            with self.subTest(body):
                code, result = self.launch(
                    lambda h, ms: (self.run_dir() / "receipt.json").write_text(body))
                self.assertEqual((code, result["outcome"]), (2, "invalid"))

    def test_mismatch(self):
        for changes in (
            {"outcome": "applied", "preset": "mine", "scope": "project", "mode": "automatic"},
            {"outcome": "applied", "preset": "mine", "scope": "default", "mode": "manual"},
            {"outcome": "saved", "preset": "absent"},
        ):
            with self.subTest(changes=changes):
                code, result = self.receipt(**changes)
                self.assertEqual((code, result["outcome"]), (2, "mismatch"))

    def request(self):
        return json.loads((self.run_dir() / "request.json").read_text())

    def test_request_has_deadline_from_timeout(self):
        seen = []

        def wait(handle, ms):
            seen.append(self.request()["deadline"])
            return True

        self.launch(wait, "--timeout", "60", now=lambda: 1000.0)
        self.assertEqual(seen, [1090.0])

    def test_claim_after_deadline_writes_nothing(self):
        # The launcher was killed: the request is still there, but too old to use.
        ui = FakeUI(*self.APPLY, "enter")

        def wait(handle, ms):
            directory = self.run_dir()
            late = self.request()["deadline"] + 1
            previous = os.getcwd()
            with contextlib.redirect_stdout(io.StringIO()):
                wizard.main(["--request", str(directory)], ui=ui, now=lambda: late)
            os.chdir(previous)
            self.assertTrue((directory / "request.json").is_file())
            return True

        before = self.snapshot()
        code, result = self.launch(wait)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(ui.seen("expired"))
        self.assertIn("nothing was written", result["message"])

    def test_bad_deadline_is_refused(self):
        for value in (None, "soon", True, float("nan"), float("inf")):
            with self.subTest(value=value):
                directory = self.tmp / "request"
                directory.mkdir(exist_ok=True)
                request = {"id": "1", "cli": "claude", "project": str(self.repo)}
                if value is not None:
                    request["deadline"] = value
                rc.write(directory / "request.json", request)
                output = self.wizard(directory)
                self.assertIn("expired", output)
                self.assertFalse((directory / "receipt.json").exists())

    def test_early_wait_failure_keeps_waiting_for_receipt(self):
        def fail():
            raise subprocess.TimeoutExpired("orca", 1)

        def unavailable():
            raise OSError("gone")

        for label, wait in (("exit status", lambda: False), ("timeout", fail),
                            ("os error", unavailable)):
            with self.subTest(label):
                pauses = []
                directory = []

                def sleep(seconds):
                    pauses.append(seconds)
                    self.clock.now += seconds
                    if len(pauses) == 3:
                        self.assertTrue((directory[0] / "request.json").is_file())
                        self.wizard(directory[0], *self.APPLY)

                def waiting(handle, ms):
                    directory.append(self.run_dir())
                    return wait()

                code, result = self.launch(waiting, sleep=sleep)
                self.assertEqual((code, result["outcome"]), (0, "applied"))
                self.assertTrue(all(pause >= 1 for pause in pauses), pauses)
                self.assertEqual(self.orca.named("terminal", "close"), [])

    def test_early_wait_failure_without_receipt_times_out(self):
        pauses = []

        def sleep(seconds):
            pauses.append(seconds)
            self.clock.now += seconds

        code, result = self.launch(lambda handle, ms: False, "--timeout", "60", sleep=sleep)
        self.assertEqual((code, result["outcome"]), (2, "timeout"))
        self.assertGreaterEqual(self.clock.now, 60)
        self.assertLessEqual(len(pauses), 60)
        self.assertEqual(len(self.orca.named("terminal", "close")), 1)

    def test_error_after_claim_says_partly_written(self):
        with patch.object(rc.Store, "activate", side_effect=OSError("/secret/place")):
            code, result = self.complete(*self.APPLY, "enter")
        self.assertEqual((code, result["outcome"]), (2, "error"))
        self.assertIn("partly written", result["message"])
        self.assertIn("list", result["message"])
        self.assertNotIn("secret", json.dumps(result))

    def test_error_before_claim_says_nothing_written(self):
        with patch.object(wizard.Wizard, "step_start", side_effect=OSError("/secret/place")):
            code, result = self.complete("enter")
        self.assertEqual((code, result["outcome"]), (2, "error"))
        self.assertIn("nothing was written", result["message"])
        self.assertNotIn("secret", json.dumps(result))

    def test_mismatch_when_only_mode_differs(self):
        self.store.activate("mine")
        code, result = self.receipt(
            outcome="applied", preset="mine", scope="project", mode="manual")
        self.assertEqual((code, result["outcome"]), (2, "mismatch"))

    def test_ctrl_c_in_launcher(self):
        for claimed, expected in ((False, "Nothing was written"), (True, "Check settings")):
            with self.subTest(claimed=claimed):
                def wait(handle, ms):
                    directory = self.run_dir()
                    if claimed:
                        (directory / "request.json").rename(directory / "claimed.json")
                    raise KeyboardInterrupt

                code, result = self.launch(wait)
                self.assertEqual((code, result["outcome"]), (2, "interrupted"))
                self.assertIn(expected, result["message"])

    def test_concurrent_launches(self):
        self.preset("other")
        second_repo = self.tmp / "second"
        subprocess.run(["git", "init", "-q", str(second_repo)], check=True)
        inner = {}
        directories = []

        def outer_wait(handle, ms):
            first = self.run_dir()
            directories.append(first)

            def inner_wait(handle, ms):
                directories.append(self.run_dir())
                self.assertTrue(all((d / "request.json").is_file() for d in directories))
                self.wizard(directories[1], pick("other"), pick(PROJECT), pick("Apply"))

            os.chdir(second_repo)
            inner["result"] = wizard.launch(
                "claude", 480, wait=inner_wait, clock=self.clock, sleep=self.clock.sleep)
            os.chdir(self.repo)
            self.wizard(first, *self.APPLY)

        code, result = self.launch(outer_wait)
        self.assertNotEqual(directories[0], directories[1])
        self.assertEqual((result["outcome"], result["project"]), ("applied", "mine"))
        self.assertEqual((inner["result"]["outcome"], inner["result"]["project"]),
                         ("applied", "other"))

    def test_worker_role_refused(self):
        for role, environment in (("worker", {}), ("coordinator", {"ORCA_TASK_ID": "t"})):
            with self.subTest(role=role), patch.dict(os.environ, environment):
                code, result = self.launch(lambda h, ms: self.fail("waited"), role=role)
                self.assertEqual((code, result["outcome"]), (2, "error"))
        self.assertEqual(self.orca.calls, [])

    def test_unsafe_paths_refused(self):
        for bad in ('a"b', "a$b", "a`b", "a!b", "a\nb", "a\u201cb", "a\\b"):
            with self.subTest(bad):
                self.assertRaises(ValueError, wizard.quoted, bad)
        self.assertEqual(wizard.quoted("/a b/c"), '"/a b/c"')
        unsafe = self.tmp / "run$s"
        unsafe.mkdir()
        with patch.object(tempfile, "tempdir", str(unsafe)):
            code, result = self.launch(lambda h, ms: self.fail("waited"))
        self.assertEqual((code, result["outcome"]), (2, "error"))
        self.assertEqual(self.orca.calls, [])
        self.assertEqual(list(unsafe.iterdir()), [])

    def test_terminal_create_failure_gives_direct_command(self):
        for failure in ("missing", "no handle"):
            with self.subTest(failure):
                self.orca.missing = failure == "missing"
                self.orca.create_result = {} if failure == "no handle" else None
                code, result = self.launch(lambda h, ms: self.fail("waited"))
                self.assertEqual((code, result["outcome"]), (2, "error"))
                self.assertIn(f'"{Path(wizard.__file__).resolve().as_posix()}" --cli claude',
                              result["message"])


if __name__ == "__main__":
    unittest.main()
