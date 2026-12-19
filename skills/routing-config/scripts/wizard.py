"""Keyboard-driven routing setup, plus a launcher that opens it in an Orca terminal (Orca mode)."""
import argparse
import codecs
import contextlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unicodedata
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backends  # noqa: E402
import routing_config as rc  # noqa: E402

TEMPLATE_LABELS = (("Balanced (default)", "balanced"), ("Economy", "economy"),
                   ("Quality", "quality"), ("Custom", "custom"))
ROW_NAMES = ("Reader", "Writer, fixer", "Examiner", "Escalated fixer")
# Filled from models.json when the wizard starts. Prices only order lists and are never shown.
PRICES = {}
FAMILY_NAMES = set()
CLAUDE_ALIASES = set()
EFFORT_NAMES = {"low": "Low", "medium": "Medium", "high": "High", "xhigh": "Extra High"}
OUTPUT_FIELDS = ("outcome", "preset", "scope", "mode")
SUCCESS = ("applied", "saved", "cancelled")
EXPIRED = "This request has expired. No settings were written."
MODE_TITLE = "Start workers with"
MODE_OPTIONS = (("Orca", "orca"), ("The CLIs directly", "direct"))
# Characters that "..." still expands or ends in PowerShell or a POSIX shell.
UNSAFE = set('"$`\\!\u201c\u201d\u201e')
GRACE_SECONDS = 10
POLL_SECONDS = 2
# Covers opening the terminal, so the launcher's own timeout expires first.
DEADLINE_SLACK_SECONDS = 30
IDENTITY_FIELDS = ("id", "cli", "project")
RECEIPT_FIELDS = {*IDENTITY_FIELDS, *OUTPUT_FIELDS}


class Cancel(Exception):
    pass


class Back(Exception):
    pass


class Expired(Exception):
    pass


# Keys and terminal


def windows_key(getwch):
    first = getwch()
    if first in ("\x00", "\xe0"):
        return {"H": "up", "P": "down", "K": "back"}.get(getwch(), "")
    return named_key(first)


def posix_key(read):
    """read(wait) returns one character, or "" if wait is false and none is ready."""
    first = read(True)
    if first != "\x1b":
        return named_key(first)
    second = read(False)
    if second not in ("[", "O"):
        return "back"
    final = read(False)
    while final and not (final.isalpha() or final == "~"):
        final = read(False)
    return {"A": "up", "B": "down", "D": "back"}.get(final, "")


def named_key(char):
    return {"\r": "enter", "\n": "enter", " ": "space", "\x1b": "back", "\x03": "cancel",
            "\x04": "cancel", "\x08": "backspace", "\x7f": "backspace", "": "cancel"}.get(char, char)


@contextlib.contextmanager
def cbreak(fd):
    import termios
    import tty

    saved = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


class Console:
    def size(self):
        return tuple(shutil.get_terminal_size())

    def show(self, lines):
        sys.stdout.write("\x1b[2J\x1b[H" + "\n".join(lines))
        sys.stdout.flush()

    def read_key(self):
        if os.name == "nt":
            import msvcrt
            return windows_key(msvcrt.getwch)
        import select

        fd = sys.stdin.fileno()
        decoder = codecs.getincrementaldecoder("utf-8")("replace")

        def read(wait):
            while wait or select.select([fd], [], [], 0.05)[0]:
                data = os.read(fd, 1)
                if not data:
                    break
                char = decoder.decode(data)
                if char:
                    return char
            return ""

        return posix_key(read)

    def discard_input(self, windows=os.name == "nt"):
        if windows:
            import msvcrt
            while msvcrt.kbhit():
                msvcrt.getwch()
        else:
            import termios
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)


@contextlib.contextmanager
def console():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError("Run the wizard in an interactive terminal")
    if os.name == "nt":
        os.system("")  # Turns on ANSI handling in the Windows console.
        mode = contextlib.nullcontext()
    else:
        mode = cbreak(sys.stdin.fileno())
    ui = Console()
    with mode:
        try:
            yield ui
        finally:
            ui.show([])


def clean(value):
    """Printable ASCII only, so catalog values cannot drive the terminal."""
    return "".join(c if " " <= c <= "~" else "" if unicodedata.category(c).startswith("C") else "?"
                   for c in str(value))


class Screen:
    def __init__(self, ui):
        self.ui = ui
        self.notice = ""

    def width(self):
        return max(self.ui.size()[0] - 1, 1)

    def draw(self, title, body, options, cursor, offset, hint):
        """Show one frame and return how far the body can still scroll."""
        width, height = self.width(), self.ui.size()[1]

        def wrap(lines):
            return [part for line in lines for part in textwrap.wrap(clean(line), width) or [""]]

        body = wrap(([self.notice] if self.notice else []) + list(body))
        flat, first = [], []
        for index, option in enumerate(options):
            first.append(len(flat))
            parts = [clean(line) for line in option.split("\n")]
            parts = [piece for part in parts for piece in
                     (textwrap.wrap(part, max(width - 2, 1)) if len(part) > width - 2 else [part])]
            flat += [("> " if index == cursor and not n else "  ") + part
                     for n, part in enumerate(parts)]
        room = max(height - 2, 2)
        rows = len(flat)
        if len(body) + rows > room:
            rows = min(rows, max(1, room // 2 if body else room))
        visible = room - rows
        hidden = max(len(body) - visible, 0)
        offset = min(offset, hidden)
        current = first[cursor] if first else 0
        start = min(max(current - rows // 2, 0), max(len(flat) - rows, 0))
        shown = flat[start:start + rows]
        if offset < hidden or start + rows < len(flat):
            hint = "(more below) " + hint
        lines = [clean(title), *body[offset:offset + visible], *shown, hint]
        self.ui.show([line[:width] for line in lines])
        return hidden

    def key(self):
        key = self.ui.read_key()
        if key == "cancel":
            raise Cancel
        return key

    def choose(self, title, options, body=(), cursor=0, toggle=None, flush=False, back="back"):
        """Return the chosen index. With toggle, space ticks and enter continues."""
        offset = 0
        cursor = min(max(cursor, 0), max(len(options) - 1, 0))
        while True:
            labels = toggle(None) if toggle else options
            hint = "up/down, " + ("space tick, " if toggle else "") + f"enter, esc {back}, q quit"
            hidden = self.draw(title, body, labels, cursor, offset, hint)
            if flush:
                self.ui.discard_input()
                flush = False
            key = self.key()
            if key == "q":
                raise Cancel
            if key == "back":
                self.notice = ""
                raise Back
            if key == "enter":
                self.notice = ""
                return cursor
            if key == "space" and toggle and options:
                toggle(cursor)
            elif key == "down":
                # A long body scrolls into view before the cursor moves on.
                if offset < hidden:
                    offset += 1
                else:
                    cursor = min(cursor + 1, max(len(options) - 1, 0))
            elif key == "up":
                if cursor:
                    cursor -= 1
                else:
                    offset = max(offset - 1, 0)

    def text(self, title, value):
        while True:
            self.draw(title, (), ["Name: " + value], 0, 0, "type, enter, esc back, ctrl-c quit")
            key = self.key()
            if key == "back":
                self.notice = ""
                raise Back
            if key == "enter":
                self.notice = ""
                return value
            if key == "backspace":
                value = value[:-1]
            elif key == "space":
                value += " "
            elif len(key) == 1 and key.isprintable():
                value += key

    def pause(self, message):
        self.notice = message
        self.draw("Routing setup", (), [], 0, 0, "Press any key to close")
        self.ui.read_key()


class OnceCatalog(rc.Catalog):
    """Ask a failing provider only once."""

    def __init__(self, base, providers, backend=None):
        super().__init__(base, None, providers, backend=backend)
        self.failed = set()

    def models(self, provider):
        if provider in self.failed:
            raise ValueError("Provider unavailable")
        try:
            return super().models(provider)
        except rc.ERRORS:
            self.failed.add(provider)
            raise


# Screens


def use_models(data):
    """Take prices, and the family words in their ids, from models.json."""
    PRICES.clear()
    FAMILY_NAMES.clear()
    CLAUDE_ALIASES.clear()
    PRICES.update(data["prices"])
    for model in PRICES:
        words = [word for word in model.split("-")[1:] if word.isalpha()]
        if words:
            FAMILY_NAMES.add(words[-1])
            if model.startswith("claude-"):
                CLAUDE_ALIASES.add(words[-1])


def pretty(provider, model):
    """A readable name for a known id pattern, else the id itself."""
    match = re.fullmatch(r"gpt-(\d+(?:\.\d+)?)-([a-z]+)", model)
    if match:
        return f"GPT-{match[1]} {match[2].title()}"
    match = re.fullmatch(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?", model)
    if match:
        version = match[2] + (f".{match[3]}" if match[3] else "")
        return f"Claude {version} {match[1].title()}"
    match = re.fullmatch(r"gemini-(\d+(?:\.\d+)?)-([a-z]+)", model)
    if match:
        return f"Gemini {match[1]} {match[2].title()}"
    if provider == "claude" and model in CLAUDE_ALIASES:
        # A short name always points to the newest model in its family.
        return f"Claude {model.title()} (latest)"
    return model


def names(provider, models):
    """Display names for ids, never the same text for two different ids."""
    shown = {model: clean(pretty(provider, model)) for model in models}
    for model, name in list(shown.items()):
        if list(shown.values()).count(name) > 1:
            shown[model] = f"{name} ({clean(model)})"
    for number, model in enumerate(shown):
        if list(shown.values()).count(shown[model]) > 1:
            shown[model] += f" #{number + 1}"
    return shown


def effort_name(effort):
    return clean(EFFORT_NAMES.get(effort, effort.title()))


def family(model):
    words = re.split(r"[^a-z0-9]+", model.lower())
    return next((word for word in words if word in FAMILY_NAMES), None)


def version(model):
    numbers = [int(n) for n in re.findall(r"\d+", re.sub(r"\[.*?\]", "", model))]
    # Release dates are not versions; a shorter id wins a tie.
    return [n for n in numbers if n < 1_000_000], -len(model)


def price(model):
    """The listed price, else that of the newest listed model in the family, else None."""
    base = re.sub(r"\[.*?\]|-\d{8}$", "", model.lower())
    if base in PRICES:
        return PRICES[base]
    listed = [known for known in PRICES if family(known) == family(base)]
    return PRICES[max(listed, key=version)] if listed else None


def by_price(pairs):
    """(provider, model), dearest first; ties: given provider order, alias, newest. Unknown last."""
    providers = [provider for provider, _ in pairs]
    priced = [pair for pair in pairs if price(pair[1]) is not None]
    priced.sort(key=lambda pair: (price(pair[1]), -providers.index(pair[0]),
                                  pair[1] == family(pair[1]), version(pair[1])), reverse=True)
    return priced + [pair for pair in pairs if pair not in priced]


def dearest(models):
    return [model for _, model in by_price([(None, model) for model in models])]


def representatives(models):
    """One id per known family, dearest first: the bare alias, else the newest."""
    found = {}
    for model in sorted(models, key=lambda m: (m == family(m), version(m)), reverse=True):
        if family(model):
            found.setdefault(family(model), model)
    return dearest(found.values())


def near(models, chosen, count):
    """The template's model, then the next cheaper ones, then dearer ones if short."""
    known = representatives(models)
    if chosen is None:
        picks = known[::-1]
    else:
        others = [model for model in known if family(model) != family(chosen)]
        limit = price(chosen) or 0
        picks = [chosen, *(m for m in others if price(m) <= limit),
                 *(m for m in others[::-1] if price(m) > limit)]
    # Few families, or an unknown provider: fill the places with its other ids.
    return (picks + dearest([model for model in models if model not in picks]))[:count]


def above(models, current, several):
    """Escalation choices: the current model and dearer ones, at least two per provider."""
    known = representatives(models)
    if current is None:
        spare = dearest([model for model in models if model not in known])
        return (known + spare)[:2 if several else 3]
    others = [model for model in known if family(model) != family(current)]
    if price(current) is None:
        return [current, *(known or models)[:1 if several else 2]]
    picks = [current, *(m for m in others if price(m) > price(current))]
    if several and len(picks) < 2:
        cheaper = [m for m in others if price(m) <= price(current)]
        picks += (cheaper or [m for m in dearest(models) if m != current])[:1]
    return picks


def shorten(text, width):
    """Cut to width with "...", keeping a trailing "more fallbacks" mark."""
    if len(text) <= width:
        return text
    more = ", ..." if text.endswith(", ...") else ""
    return text.removesuffix(more)[:max(width - len(more) - 3, 0)] + "..." + more


def contents(path):
    return path.read_bytes() if path.is_file() else None


def valid_name(value):
    try:
        return rc.name(value)
    except ValueError:
        return None


class Wizard:
    """Each step returns the next screen, or a dict once settings are written."""

    def __init__(self, ui, store, claim):
        self.screen = Screen(ui)
        self.store = store
        self.claim = claim
        self.installed = None
        self.cursors = {}
        self.history = []
        self.providers = []
        self.template = self.typed = self.key = self.drafted = None
        self.edits = []
        self.focus = self.slot = 0
        self.dropped = False
        self.workers = None
        self.backend = None

    def run(self):
        use_models(rc.load_models())
        # Only people with Orca have a choice to make.
        first = "mode" if backends.orca_available() else "start"
        current = first
        while True:
            step, *numbers = re.split("[:.]", current)
            method = getattr(self, "step_" + step)
            try:
                following = method(*map(int, numbers))
            except Back:
                current = self.history.pop() if self.history else first
                continue
            if isinstance(following, dict):
                return following
            if following == "stale":
                self.history, current = [], "start"
            elif following == "catalog-failed":
                self.screen.notice = ("Could not read the model catalog. "
                                      "Retry or change providers.")
                while self.history and current != "providers":
                    current = self.history.pop()
            elif following == current:
                continue
            elif following in self.history:
                del self.history[self.history.index(following):]
                current = following
            else:
                self.history.append(current)
                current = following

    def pick(self, cursor_key, title, options, body=()):
        index = self.screen.choose(title, [text for text, _ in options], body,
                                   self.cursors.get(cursor_key, 0))
        self.cursors[cursor_key] = index
        return options[index][1]

    def step_mode(self):
        effective = self.store.effective()
        automatic = self.store.status()["workers"] == "auto"
        self.cursors.setdefault("mode", 1 if effective == "direct" else 0)
        preselected = 1 if effective == "direct" else 0
        options = [(text + (" (automatic)" if automatic and number == preselected else ""), mode)
                   for number, (text, mode) in enumerate(MODE_OPTIONS)]
        chosen = self.pick(
            "mode", MODE_TITLE, options,
            ["Orca was found. Choose where routed workers start. This applies to every project "
             f"for {self.store.cli}."])
        # Keeping the automatic preselection keeps the setting automatic.
        self.workers = None if automatic and chosen == MODE_OPTIONS[preselected][1] else chosen
        self.backend = backends.select(chosen, rc.direct_catalog)
        self.installed = None
        return "start"

    def current_backend(self):
        if self.backend is None:
            self.backend = self.store.backend()
        return self.backend

    def step_start(self):
        status = self.store.status()
        saved = sorted((p.stem for p in self.store.base.glob("[!_]*.json") if valid_name(p.stem)),
                       key=lambda key: (key != status["last"], key))
        body = [f"Mode: {'automatic' if status['enabled'] else 'manual'}",
                f"Project: {status['project'] or 'none'}. CLI default: {status['default'] or 'none'}"]
        options = [(key + (" (last used)" if key == status["last"] else ""), ("load", key))
                   for key in saved]
        options += [("Create new", ("new", None)), ("Leave unchanged", ("leave", None))]
        action, key = self.pick("start", f"Routing setup for {self.store.cli}", options, body)
        if action == "leave":
            raise Cancel
        if action == "new":
            return "providers"
        try:
            snapshot = contents(self.store.path(key))
            data = self.store.preset(key)
            catalog = OnceCatalog(self.store.base, data, self.backend)
            invalid = [role for role, chain in data["roles"].items()
                       if not all([catalog.supports(route) for route in chain])]
        except rc.ERRORS:
            self.screen.notice = f"Preset {key} cannot be read or is invalid. Repair it first."
            return "start"
        if invalid:
            self.screen.notice = "Unavailable roles: " + ", ".join(invalid)
            return "start"
        self.template, self.key, self.data = "saved", key, data
        self.catalog, self.snapshot, self.replaces = catalog, snapshot, False
        return "activation"

    def step_providers(self):
        if self.installed is None:
            try:
                backend = self.current_backend()
                found = backend.installed()
                self.installed = [i for i in found if valid_name(i) and i != "direct"]
                if not self.installed and backend.mode == "direct":
                    self.screen.notice = (f"{backend.unavailable}. "
                                          "You can still set up direct-only routing.")
            except rc.ERRORS:
                label = getattr(self.backend, "label", backends.OrcaBackend.label)
                self.screen.notice = f"{label} is unavailable. You can still set up direct-only routing."
        available = self.installed or []
        self.providers = [p for p in self.providers if p in available]

        def toggle(index):
            if index is not None:
                key = available[index]
                if key in self.providers:
                    self.providers.remove(key)
                else:
                    self.providers.append(key)
                self.cursors["providers"] = index
            return [f"[{self.providers.index(p) + 1 if p in self.providers else ' '}] {p}"
                    for p in available]

        self.cursors["providers"] = self.screen.choose(
            "Providers, in priority order", available,
            ["Press Space to tick providers in priority order, then Enter."],
            self.cursors.get("providers", 0), toggle)
        return "nobody" if available and not self.providers else "template"

    def step_nobody(self):
        self.cursors.pop("nobody", None)
        if self.pick("nobody", "No provider is ticked",
                     [("Go back and choose providers", False),
                      ("Run everything in this session", True)],
                     ["Press Space on a provider to tick it."]):
            return "template"
        raise Back

    def step_template(self):
        options = [(text, key) for text, key in TEMPLATE_LABELS if self.providers or key != "custom"]
        self.template = self.pick("template", "Template", options)
        self.catalog = OnceCatalog(self.store.base, self.providers, self.backend)
        source = "balanced" if self.template == "custom" else self.template
        try:
            with contextlib.redirect_stderr(io.StringIO()) as errors:
                self.draft = rc.draft(source, list(self.providers), self.catalog)
            self.defaults = rc.read(rc.TEMPLATES / (source + ".json"))["roles"]
        except rc.ERRORS:
            return "catalog-failed"
        self.warnings = errors.getvalue().splitlines()
        if self.drafted != (self.template, self.providers):
            self.drafted, self.edits = (self.template, list(self.providers)), []
            self.focus = 0
        return "table"

    def edited(self):
        """The draft with each edit replayed; a slot above 0 is a fallback."""
        mains = {role: chain[0] for role, chain in self.draft["roles"].items()}
        backups = {role: [other for other in chain[1:] if other != rc.DIRECT]
                   for role, chain in self.draft["roles"].items()}
        for group, slot, route in self.edits:
            self.dropped = False  # Ends up describing the last edit.
            for role in rc.CUSTOM_GROUPS[group]:
                if not slot:
                    mains[role] = route
                    self.dropped |= route in backups[role]
                    backups[role] = [other for other in backups[role] if other != route]
                elif mains[role] != rc.DIRECT:
                    backups[role][slot - 1:slot] = [route] if route else []
        # Direct hides fallbacks without forgetting them.
        roles = {role: [main] if main == rc.DIRECT else [main, *backups[role]]
                 for role, main in mains.items()}
        return dict(self.draft, roles=roles)

    def model_name(self, provider, model):
        return names(provider, [*self.catalog.known.get(provider, {}), model])[model]

    def describe(self, route):
        if route == rc.DIRECT:
            return "Direct", "-"
        provider = f"{route['agent']}: " if len(self.data["providers"]) > 1 else ""
        return provider + self.model_name(route["agent"], route["model"]), effort_name(route["effort"])

    def chain(self, group):
        """A group's roles share a template tier and every edit, so one chain stands for all."""
        return self.data["roles"][rc.CUSTOM_GROUPS[group][0]]

    def slot_route(self, group, slot):
        chain = self.chain(group)
        return chain[slot] if slot < len(chain) else None

    def all_direct(self):
        return all(chain == [rc.DIRECT] for chain in self.data["roles"].values())

    def short_name(self, route):
        """The display name, with the provider only if another ticked one offers it too."""
        if route == rc.DIRECT:
            return "Direct"
        provider = route["agent"]
        name = self.model_name(provider, route["model"])
        shared = any(name in names(other, self.catalog.known.get(other, {})).values()
                     for other in self.providers if other != provider)
        return f"{provider}: {name}" if shared else name

    def step_table(self):
        self.data = self.edited()
        head = ("Role", "Model", "Effort", "Fallback")
        rows, plain = [], []
        for group, row in enumerate(ROW_NAMES):
            chain = self.chain(group)
            changed = chain != self.draft["roles"][rc.CUSTOM_GROUPS[group][0]]
            fallback = self.short_name(chain[1]) if len(chain) > 1 else ""
            more = ", ..." if len(chain) > 2 else ""
            rows.append((row + (" *" if changed else ""), *self.describe(chain[0]),
                         fallback + more))
            plain.append(self.short_name(chain[0]))

        # Keep each role on one line: drop provider names, then shorten fallback and model.
        def measure():
            widths = [max(map(len, column)) for column in zip(head, *rows)]
            return widths, sum(widths) + 2 * 3 - (self.screen.width() - 2)

        widths, excess = measure()
        if excess > 0:
            rows = [(row[0], name, *row[2:]) for row, name in zip(rows, plain)]
            widths, excess = measure()
        for column in (3, 1):
            cut = max(min(excess, widths[column] - len(head[column])), 0)
            widths[column] -= cut
            excess -= cut
        head, *lines = ["  ".join(shorten(cell, width).ljust(width)
                                  for cell, width in zip(row, widths)).rstrip()
                        for row in (head, *rows)]
        lines[-1] += "\n"

        # A main edit settles a role's warnings; a fallback settles its provider's.
        settled = {(role, route["agent"] if slot else None)
                   for group, slot, route in self.edits if route
                   for role in rc.CUSTOM_GROUPS[group]}

        def open_warning(warning):
            role = warning.partition(":")[0]
            provider = re.search(r"verified (\S+)", warning)
            return not {(role, None), (role, provider and provider[1])} & settled

        body = ["Warning: " + warning for warning in self.warnings if open_warning(warning)]
        if self.all_direct():
            body.append("No workers will be used.")
        if self.data != self.draft:
            body.append("* edited")
        body.append("  " + head)
        self.cursors["table"] = len(rows) if self.focus is None else self.focus
        self.focus = self.pick("table", "Current template: " + self.template.title(),
                               [*zip(lines, range(len(lines))), ("Confirm", None)], body)
        if self.focus is not None:
            self.visit, self.slot = (len(self.edits), self.data), 0
            return f"slots:{self.focus}"
        try:
            rc.validate_preset(self.data)
            usable = all([self.catalog.supports(route)
                          for chain in self.data["roles"].values() for route in chain])
        except rc.ERRORS:
            usable = False
        if not usable:
            self.screen.notice = "Some choices are no longer available. Edit those rows."
            return "table"
        return "name"

    def step_slots(self, group):
        """One role group's default and fallbacks. Esc drops this visit's edits."""
        self.data = self.edited()
        mark, before = self.visit
        chain = self.chain(group)
        direct = chain == [rc.DIRECT]
        rows = []
        for slot in range(1 if direct else max(4, len(chain))):
            route = self.slot_route(group, slot)
            label = f"Fallback {slot}" if slot else "Default"
            rows.append((label, self.short_name(route), self.describe(route)[1])
                        if route else ("-", "-", "-"))

        head = ("Priority", "Model", "Effort")
        left, middle, right = (max(map(len, column)) for column in zip(head, *rows))
        middle = min(middle, max(self.screen.width() - 2 - left - right - 4, 8))

        def wrapped(label, model, effort):
            return "\n".join(
                f"{'' if n else label:<{left}}  {part:<{middle}}  {'' if n else effort}".rstrip()
                for n, part in enumerate(textwrap.wrap(model, middle) or [""]))

        options = [wrapped(*cells) for cells in rows]
        options[-1] += "\n"
        body = ["Default is Direct; fallbacks are not used."] if direct else []
        try:
            index = self.screen.choose(
                ROW_NAMES[group], [*options, "Confirm"], [*body, "  " + wrapped(*head)],
                self.slot, back="discards changes" if self.data != before else "back")
        except Back:
            del self.edits[mark:]
            raise
        if index == len(rows):
            return "table"
        self.slot = index
        return f"model:{group}.{min(index, len(chain))}"

    def row_title(self, group, slot):
        return ROW_NAMES[group] + (f" fallback {slot}" if slot else "")

    def suggestions(self, group, slot):
        """(provider, model) pairs for the first model page, dearest first."""
        several = len(self.providers) > 1
        role = rc.CUSTOM_GROUPS[group][0]
        chosen = {route["agent"]: route["model"] for route in self.draft["roles"][role]
                  if route != rc.DIRECT}
        held = self.slot_route(group, slot)
        current = held or self.slot_route(group, 0)
        found = []
        for provider in self.providers:
            models = list(self.catalog.models(provider))
            template = chosen.get(provider)
            if role != "escalated-fixer":
                picks = near(models, template, 2 if several else 3)
            elif current != rc.DIRECT and current["agent"] != provider:
                picks = above(models, None, several)[:2]
            else:
                picks = above(models, None if current == rc.DIRECT else current["model"], several)
            if role == "escalated-fixer" and template:
                picks.append(template)
            if held and held != rc.DIRECT and held["agent"] == provider:
                picks.append(held["model"])
            found += [(provider, model) for model in models if model in picks]
        pairs = by_price(found)
        writer = self.data["roles"]["writer"][0]
        if role == "examiner" and writer != rc.DIRECT:
            pairs.sort(key=lambda pair: pair[0] == writer["agent"])
        return pairs

    def step_model(self, group, slot, everything=False):
        current = self.slot_route(group, slot)
        if everything:
            title = f"Others: {self.row_title(group, slot)} model"
            choices = by_price([(provider, model) for provider in self.providers
                                for model in self.catalog.models(provider)])
            extra = [] if slot else [("Direct (no worker)", rc.DIRECT)]
        else:
            title = f"Choose {self.row_title(group, slot)} model"
            choices = self.suggestions(group, slot)
            extra = [("Others", "others")]
            if slot and current:
                extra.append(("Remove this fallback", "none"))
        several = len(self.providers) > 1
        options = [((f"{provider}: " if several else "") + self.model_name(provider, model),
                    (provider, model)) for provider, model in choices] + extra
        pair = (current if current in (None, rc.DIRECT)
                else (current["agent"], current["model"]))
        values = [value for _, value in options]
        unlisted = "others" if current and "others" in values else values[0]
        index = self.screen.choose(
            title, [text for text, _ in options],
            ["Current: " + (", ".join(self.describe(current)) if current else "none")],
            values.index(pair if pair in values else unlisted))
        chosen = values[index]
        if chosen == "others":
            return f"others:{group}.{slot}"
        if chosen in ("none", rc.DIRECT):
            return self.apply_edit(group, slot, None if chosen == "none" else rc.DIRECT)
        self.picked = chosen
        return f"effort:{group}.{slot}"

    def step_others(self, group, slot):
        return self.step_model(group, slot, everything=True)

    def step_effort(self, group, slot):
        provider, model = self.picked
        info = self.catalog.models(provider)[model]
        efforts = info["efforts"]
        role = rc.CUSTOM_GROUPS[group][0]
        default = next((effort for effort in (self.defaults[role]["effort"], info.get("effort"))
                        if effort in efforts), None)
        current = (self.slot_route(group, slot) or {}).get("effort")
        start = current if current in efforts else default
        index = self.screen.choose(
            f"Choose {self.row_title(group, slot)} effort",
            [effort_name(e) + (" (default)" if e == default else "") for e in efforts],
            ["Model: " + self.model_name(provider, model)],
            efforts.index(start) if start else 0)
        route = {"agent": provider, "model": model, "effort": efforts[index]}
        if slot and any(other == route for number, other in enumerate(self.chain(group))
                        if number != slot):
            self.screen.notice = "That route is already in this chain. Nothing changed."
            return f"effort:{group}.{slot}"
        return self.apply_edit(group, slot, route)

    def apply_edit(self, group, slot, route):
        self.edits.append((group, slot, route))
        self.data = self.edited()
        if self.dropped:
            self.screen.notice = "That route was a fallback; it is now only the default."
        if slot and route:
            slot = min(slot, len(self.chain(group)) - 1)
        self.slot = slot
        return f"slots:{group}"

    def step_name(self):
        value = self.typed if self.typed is not None else self.template
        value = self.screen.text("Preset name", value)
        self.typed = None if value == self.template else value
        try:
            self.key = rc.name(value)
        except ValueError as error:
            self.screen.notice = str(error)
            return "name"
        self.snapshot = contents(self.store.path(self.key))
        self.replaces = False
        return "activation" if self.snapshot is None else "replace"

    def step_replace(self):
        self.cursors.pop("replace", None)
        self.replaces = self.pick(
            "replace", f"Preset {self.key} already exists",
            [("Choose another name", False), ("Replace it", True)])
        if not self.replaces:
            raise Back
        return "activation"

    def step_activation(self):
        places = ((("project", "Use in this project"),
                   ("default", "Use as default for projects without a preset"))
                  if self.store.project() else (("default", "Use as CLI default"),))
        options = [(f"{text}, automatic routing {switch}", (scope, mode))
                   for scope, text in places
                   for switch, mode in (("on", "automatic"), ("off", "manual"))]
        if self.template != "saved":
            options.append(("Save only, load nothing", (None, None)))
        self.scope, self.mode = self.pick(
            "activation", "Activation", options,
            ["The preset applies where you choose. The automatic routing switch is shared by "
             f"all projects for {self.store.cli}."])
        return "review"

    def workers_line(self):
        names = {mode: text for text, mode in MODE_OPTIONS}
        if self.workers:
            return f"Workers start with: {names[self.workers]}"
        note = "automatic" if self.store.status()["workers"] == "auto" else "unchanged"
        return {"orca": f"Workers start with: Orca ({note})",
                "direct": f"Workers start with: The CLIs directly ({note})",
                "blocked": f"Workers start with: Orca, which is unavailable ({note})"
                }[self.store.effective()]

    def review_lines(self):
        data, policy = self.data, self.data["verification"]
        status = self.store.status()
        current = "on" if status["enabled"] else "off"
        new = {"automatic": "on", "manual": "off"}.get(self.mode)
        switch = (f"unchanged, stays {current}" if not new else
                  f"{new} (no change)" if new == current else f"{new} (changes from {current})")
        default = ("projects without their own preset" if self.store.project()
                   else "the CLI default")
        place = {"project": "this project", "default": default,
                 None: "no new place, saved only" if self.replaces
                 else "nowhere yet, saved only"}[self.scope]
        lines = [f"Preset: {self.key}", f"Applies to: {place}",
                 f"Automatic routing, shared by all {self.store.cli} projects: {switch}",
                 self.workers_line()]
        if self.replaces:
            used = self.key == (status["project"] or status["default"])
            lines.append(f"Replaces the existing preset {self.key}. Projects already using it get "
                         "the new version." + (" This project uses it now." if used else ""))
        if self.scope == "default" and status["project"]:
            lines.append(f"This project selects '{status['project']}', "
                         "which still wins over the default.")
        if self.all_direct():
            lines.append("No workers will be used.")
        limits = f"{policy['mode']} review, max {data['max_parallel_workers']} workers"
        if self.template == "saved":
            # A saved preset was never shown in the table, so list it here.
            for role, chain in data["roles"].items():
                routes = [" ".join(part for part in self.describe(route) if part != "-")
                          for route in chain]
                lines.append(f"{role}: " + ", then ".join(routes))
            lines.append(f"Summary: {limits}, max fix rounds {policy['max_fix_rounds']}, "
                         f"escalate after {policy['escalate_after']}")
        else:
            providers = ", ".join(self.providers) or "no providers"
            edited = ", edited" if data != self.draft else ""
            lines.append(f"Summary: {self.template.title()}{edited}, {providers}, {limits}")
        return lines

    def step_review(self):
        action = self.screen.choose("Apply", ["Apply", "Go back", "Cancel"], self.review_lines(),
                                    flush=True)
        if action == 2:
            raise Cancel
        if action == 1:
            raise Back
        path = self.store.path(self.key)
        if contents(path) != self.snapshot:
            self.screen.notice = (f"Preset {self.key} was changed by another session. "
                                  "Nothing was written.")
            return "stale"
        self.claim()
        if self.template != "saved":
            rc.write(path, self.data)
        if self.scope:
            self.store.activate(self.key, self.scope == "default", manual=self.mode == "manual")
        if self.workers:
            settings = rc.read(self.store.settings)
            settings["workers"] = self.workers
            rc.write(self.store.settings, settings)
        return result("applied" if self.scope else "saved", self.key, self.scope, self.mode)


def result(outcome, preset=None, scope=None, mode=None):
    return {"outcome": outcome, "preset": preset, "scope": scope, "mode": mode}


def emit(data):
    print(json.dumps(data, separators=(",", ":")))
    return 0 if data["outcome"] in SUCCESS else 2


def interact(ui, cli, claim=lambda: None, pause=False):
    """Run the screens and always come back with a result."""
    writing = []

    def claiming():
        claim()
        writing.append(True)

    try:
        rc.coordinator("coordinator")
        with contextlib.nullcontext(ui) if ui else console() as ui:
            wizard = Wizard(ui, rc.Store(cli, Path.home(), Path.cwd()), claiming)
            try:
                return wizard.run()
            except Expired:
                wizard.screen.pause(EXPIRED)
                return dict(result("error"), message=EXPIRED)
            except rc.ERRORS as error:
                message = f"Routing setup failed: {error}. Check settings with list."
                if pause:
                    wizard.screen.pause(message)
                return dict(result("error"), message=clean(message))
    except (Cancel, KeyboardInterrupt):
        if writing:
            return dict(result("interrupted"),
                        message="Interrupted while writing. Check settings with list.")
        return result("cancelled")
    except rc.ERRORS as error:
        return dict(result("error"), message=clean(error))


# Handshake between the launcher and the terminal


def run_request(directory, ui, now):
    request_path, claimed_path = directory / "request.json", directory / "claimed.json"
    try:
        request = rc.read(request_path)
        deadline = request.get("deadline")
        if (set(request) != {*IDENTITY_FIELDS, "deadline"} or type(deadline) not in (int, float)
                or not math.isfinite(deadline)):
            raise ValueError(EXPIRED)
        os.chdir(request["project"])
        cli = rc.name(request["cli"])
    except rc.ERRORS:
        return emit(dict(result("error"), message=EXPIRED))
    def claim():
        # A killed launcher cannot expire the request, so it also goes stale on its own.
        if now() >= deadline:
            raise Expired
        try:
            os.rename(request_path, claimed_path)
        except OSError:
            raise Expired from None

    try:
        outcome = interact(ui, cli, claim, pause=True)
        # No receipt for an interrupted write, so the launcher asks for a settings check.
        if outcome["outcome"] != "interrupted" and directory.is_dir():
            receipt = {key: request[key] for key in IDENTITY_FIELDS}
            receipt.update({key: outcome[key] for key in OUTPUT_FIELDS})
            rc.write(directory / "receipt.json", receipt)
    except OSError:
        outcome = dict(result("error"), message="Could not return the result to the launcher.")
    return emit(outcome)


def quoted(path):
    if UNSAFE & set(path) or not path.isprintable():
        raise ValueError("Unsafe path")
    return f'"{path}"'


def wait_for_exit(handle, milliseconds):
    """True only if the backend reports success; its output is never read."""
    return backends.wait_for_exit(handle, milliseconds)


def expire(directory):
    """True means the wizard had not claimed the request and now never can."""
    try:
        os.rename(directory / "request.json", directory / "expired.json")
        return True
    except OSError:
        return False


def check_receipt(path, request, store):
    try:
        data = rc.read(path)
        outcome, preset, scope, mode = (data[key] for key in OUTPUT_FIELDS)
        valid = (set(data) == RECEIPT_FIELDS
                 and all(data[key] == request[key] for key in IDENTITY_FIELDS)
                 and outcome in (*SUCCESS, "error")
                 and (preset is None or rc.name(preset))
                 and scope in (None, "project", "default")
                 and mode in (None, "automatic", "manual")
                 and (outcome != "applied" or (preset and scope and mode))
                 and (outcome != "saved" or preset))
    except (KeyError, *rc.ERRORS):
        valid = False
    if not valid:
        return {"outcome": "invalid", "preset": None, "scope": None}
    try:
        if outcome == "applied":
            status = store.status()
            if status[scope] != preset or status["enabled"] != (mode == "automatic"):
                outcome = "mismatch"
        elif outcome == "saved":
            store.preset(preset)
    except rc.ERRORS:
        outcome = "mismatch"
    return {"outcome": outcome, "preset": preset, "scope": scope}


def project_root():
    try:
        return Path(rc.git(Path.cwd(), "rev-parse", "--show-toplevel").strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        return Path.cwd().resolve()


def failure(outcome, message):
    return {"outcome": outcome, "preset": None, "scope": None, "message": message}


def direct_command(cli):
    """The command for the user's own terminal, with this file's real path when it quotes safely."""
    try:
        path = quoted(Path(__file__).resolve().as_posix())
    except ValueError:
        path = '"<skill-dir>/scripts/wizard.py"'
    return f"uv run --offline --no-project python -B {path} --cli {cli}"


def launch(cli, timeout, *, wait=wait_for_exit, clock=time.monotonic, sleep=time.sleep,
           now=time.time):
    """Open the wizard in its own terminal and return one compact result."""
    cli = rc.name(cli)
    project = project_root()
    store = rc.Store(cli, Path.home(), project)
    directory = Path(tempfile.mkdtemp(prefix="routing-wizard-")).resolve()
    try:
        summary = handoff(directory, cli, project, store, timeout, wait, clock, sleep, now)
    except KeyboardInterrupt:
        unclaimed = expire(directory)
        summary = failure("interrupted", "Interrupted. " + (
            "Nothing was written." if unclaimed else "Check settings with list before retrying."))
    finally:
        expire(directory)
        shutil.rmtree(directory, ignore_errors=True)
    try:
        status = store.status()
        summary.update({key: status[key] for key in ("enabled", "project", "default")})
    except rc.ERRORS:
        summary["message"] = "Settings cannot be read. Check them with list."
    return summary


def handoff(directory, cli, project, store, timeout, wait, clock, sleep, now):
    try:
        rc.load_models()  # Say what is wrong here, before a terminal opens only to close.
    except ValueError as error:
        return failure("error", f"{error}. Nothing was written.")
    direct = "Run it yourself: " + direct_command(cli)
    try:
        backend = store.backend()
    except backends.Unavailable as error:
        # Say why, such as a sandbox that hides Orca, so the caller knows what to change.
        return failure("error", f"Could not open an Orca terminal. {error}. " + direct)
    except rc.ERRORS:
        backend = backends.OrcaBackend()
        return failure("error", f"Could not open an {backend.label} terminal. " + direct)
    if backend.mode == "direct":
        # Workers start the CLIs directly, so there is no terminal to open.
        return failure("error", "Workers start the CLIs directly, so no terminal can open. " + direct)
    request = {"id": uuid.uuid4().hex, "cli": cli, "project": str(project)}
    try:
        if store.project() and directory.is_relative_to(project):
            raise ValueError("Temporary directory is inside the project")
        deadline = now() + timeout + DEADLINE_SLACK_SECONDS
        rc.write(directory / "request.json", dict(request, deadline=deadline))
        command = ("uv run --offline --no-project python -B "
                   f"{quoted(Path(__file__).resolve().as_posix())} "
                   f"--request {quoted(directory.as_posix())}; exit")
        handle = backend.open_terminal(project, "Routing setup", command)
    except rc.ERRORS:
        return failure("error", f"Could not open an {backend.label} terminal. " + direct)

    started = clock()
    receipt = directory / "receipt.json"
    closed = False
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        closed = wait(handle, timeout * 1000)
    if not closed:
        # The wait itself failed; the user may still be choosing.
        while not receipt.exists() and clock() - started < timeout:
            sleep(POLL_SECONDS)
    timed_out = clock() - started >= timeout - 1
    unclaimed = not receipt.exists() and expire(directory)
    if not unclaimed:
        deadline = clock() + GRACE_SECONDS
        while not receipt.exists() and clock() < deadline:
            sleep(0.2)
    if receipt.exists():
        summary = check_receipt(receipt, request, store)
        if summary["outcome"] == "error":
            summary["message"] = (
                "Setup failed after Apply; settings may be partly written. "
                "Check them with list before retrying."
                if (directory / "claimed.json").exists() else
                "Setup failed before Apply; nothing was written.")
    elif not unclaimed:
        summary = failure("interrupted", "Apply started but did not report back. "
                                         "Check settings with list before retrying.")
    elif timed_out:
        summary = failure("timeout", "Timed out; nothing was written.")
    else:
        summary = failure("interrupted", "The terminal ended early; nothing was written.")
    if timed_out:
        with contextlib.suppress(*rc.ERRORS):
            backend.close_terminal(handle)
    return summary


def seconds(value):
    number = int(value)
    if not 30 <= number <= 3600:
        raise argparse.ArgumentTypeError("choose 30 to 3600 seconds")
    return number


def main(argv=None, *, ui=None, wait=wait_for_exit, clock=time.monotonic, sleep=time.sleep,
         now=time.time):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", help="Current orchestrator ID")
    parser.add_argument("--launch", action="store_true",
                        help="Open the wizard in a terminal (Orca mode; direct mode prints the command)")
    parser.add_argument("--as-role", choices=("coordinator", "worker"), default="unknown")
    parser.add_argument("--timeout", type=seconds, default=480, help="Launcher wait in seconds")
    parser.add_argument("--request", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.request:
        return run_request(args.request, ui, now)
    if not args.cli or not valid_name(args.cli):
        parser.error("--cli needs a lowercase orchestrator ID")
    if not args.launch:
        return emit(interact(ui, args.cli))
    try:
        rc.coordinator(args.as_role)
    except ValueError as error:
        return emit(failure("error", str(error)))
    try:
        summary = launch(args.cli, args.timeout, wait=wait, clock=clock, sleep=sleep, now=now)
    except rc.ERRORS:
        summary = failure("error", "The launcher failed. Check settings with list before retrying.")
    return emit(summary)


if __name__ == "__main__":
    sys.exit(main())
