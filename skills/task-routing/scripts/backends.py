"""Where workers start: Orca, or the provider CLIs directly. Every process call lives here."""
import json
import os
import re
import shutil
import subprocess
import sys

MODES = ("orca", "direct")
WORKER_VARIABLES = ("ORCA_DISPATCH_ID", "ORCA_TASK_ID", "AGENT_ROUTING_WORKER")
COMMANDS = {"claude": "claude", "codex": "codex", "antigravity": "agy"}
EFFORT_ORDER = ("none", "low", "medium", "high", "xhigh", "max")
ERRORS = (ValueError, OSError, subprocess.SubprocessError)


class Unavailable(ValueError):
    """Orca was chosen for workers but cannot be reached."""


def is_worker():
    """A worker never configures routing, starts workers or dispatches."""
    return any(os.getenv(name) for name in WORKER_VARIABLES)


def orca_command():
    """On Linux a bare orca is the GNOME screen reader, so only the IDE name is safe."""
    return os.getenv("ORCA_CLI_COMMAND") or ("orca-ide" if sys.platform.startswith("linux") else "orca")


def orca(*arguments):
    result = subprocess.run([orca_command(), *arguments, "--json"],
                            capture_output=True, encoding="utf-8", check=True, timeout=30)
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
        raise ValueError("Unverified Orca response")
    return payload["result"]


def orca_version():
    return subprocess.run([orca_command(), "--version"],
                          capture_output=True, text=True, check=True, timeout=10).stdout.strip()


def orca_available():
    try:
        orca_version()
    except ERRORS:
        return False
    return True


def wait_for_exit(handle, milliseconds):
    """True only if Orca reports success; its output is never read."""
    return subprocess.run(
        [orca_command(), "terminal", "wait", "--terminal", handle,
         "--for", "exit", "--timeout-ms", str(milliseconds), "--json"],
        capture_output=True, timeout=milliseconds / 1000 + 15).returncode == 0


def run_command(command, *arguments, timeout=30):
    path = shutil.which(command)
    if not path:
        raise FileNotFoundError(command)
    return subprocess.run([path, *arguments], capture_output=True, encoding="utf-8",
                          check=True, timeout=timeout).stdout


def terminal_handle(response):
    terminal = response.get("terminal")
    for value in ((terminal or {}).get("handle") if isinstance(terminal, dict) else terminal,
                  response.get("handle")):
        if isinstance(value, str) and value:
            return value
    raise ValueError("No terminal handle")


class Backend:
    is_worker = staticmethod(is_worker)


class OrcaBackend(Backend):
    mode = "orca"
    label = "Orca"
    unavailable = "Orca is unavailable"

    def installed(self):
        agents = orca("agent", "installed").get("agents") or []
        return [a.get("id") for a in agents if isinstance(a, dict)]

    def models(self, provider):
        entries = orca("agent", "models", "--agent", provider, "--worktree", "current").get("models")
        models = {}
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                    continue
                if not isinstance(entry.get("efforts"), list):
                    continue
                efforts = [e["value"] for e in entry["efforts"]
                           if isinstance(e, dict) and isinstance(e.get("value"), str)]
                if efforts:
                    models[entry["id"]] = {"efforts": efforts, "default": entry.get("isDefault") is True,
                                           "effort": entry.get("defaultEffort")}
        return models

    def identity(self):
        return ["orca", orca_version()]

    def open_terminal(self, project, title, command):
        shell = ["--shell", "powershell.exe"] if os.name == "nt" else []
        return terminal_handle(orca("terminal", "create", "--worktree", "path:" + project.as_posix(),
                                    "--title", title, "--command", command, *shell, "--focus"))

    def wait(self, handle, milliseconds):
        return wait_for_exit(handle, milliseconds)

    def close_terminal(self, handle):
        orca("terminal", "close", "--terminal", handle)


def parse_codex(text):
    """`codex debug models` lists the models locally and makes no model call."""
    payload = json.loads(text)
    entries = payload.get("models") if isinstance(payload, dict) else None
    models = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("slug"), str):
            continue
        if entry.get("visibility") != "list":
            continue
        levels = entry.get("supported_reasoning_levels")
        efforts = [level.get("effort") if isinstance(level, dict) else level
                   for level in levels] if isinstance(levels, list) else []
        efforts = [effort for effort in efforts if isinstance(effort, str) and effort]
        if efforts:
            default = entry.get("default_reasoning_level")
            models[entry["slug"]] = {"efforts": efforts, "default": False,
                                     "effort": default if default in efforts else None}
    return models


def parse_antigravity(text):
    """`agy models` prints `id<TAB>name`; the id ends in its effort, as in gemini-4-neon-high."""
    models = {}
    for line in text.splitlines():
        identifier, tab, _ = line.partition("\t")
        match = re.fullmatch(r"([a-z0-9][a-z0-9._-]*)-(none|low|medium|high|xhigh|max)",
                             identifier.strip())
        if tab and match:
            entry = models.setdefault(match[1], {"efforts": [], "default": False, "effort": None})
            if match[2] not in entry["efforts"]:
                entry["efforts"].append(match[2])
    for entry in models.values():
        entry["efforts"].sort(key=EFFORT_ORDER.index)
    return models


def catalog_models(entry):
    """The models.json catalog entry of one provider, in the shape discovery returns."""
    models = {}
    for group in entry["groups"]:
        for model in group["models"]:
            models[model] = {"efforts": list(group["efforts"]), "default": model == entry.get("default"),
                             "effort": entry.get("default_efforts", {}).get(model)}
    return models


class DirectBackend(Backend):
    """The provider CLIs. `catalog` returns the models.json catalog when a list command fails."""
    mode = "direct"
    label = "The CLIs"
    unavailable = "No provider CLI was found"

    def __init__(self, catalog=None):
        self.catalog = catalog
        self.versions = None

    def detect(self):
        if self.versions is None:
            found = {}
            for provider, command in COMMANDS.items():
                try:
                    found[provider] = run_command(command, "--version", timeout=10).strip()
                except ERRORS:
                    pass
            self.versions = found
        return self.versions

    def installed(self):
        return list(self.detect())

    def models(self, provider):
        if provider not in COMMANDS:
            raise ValueError("Provider unavailable")
        command, found = COMMANDS[provider], {}
        try:
            if provider == "codex":
                found = parse_codex(run_command(command, "debug", "models"))
            elif provider == "antigravity":
                found = parse_antigravity(run_command(command, "models"))
        except ERRORS:
            pass
        if found:
            return found
        # Claude has no list command, and a failed list falls back to the same file.
        entry = (self.catalog() if self.catalog else {}).get(provider)
        if not entry:
            raise ValueError("No verified model and effort combinations")
        return catalog_models(entry)

    def identity(self):
        return ["direct", self.detect()]

    def open_terminal(self, project, title, command):
        raise ValueError("Workers start the CLIs directly, so no terminal can open")

    def wait(self, handle, milliseconds):
        raise ValueError("Workers start the CLIs directly, so there is no terminal")

    def close_terminal(self, handle):
        raise ValueError("Workers start the CLIs directly, so there is no terminal")


def inside_orca():
    """Orca sets this in every terminal it starts, so Orca is installed and running."""
    return bool(os.getenv("ORCA_TERMINAL_HANDLE"))


def select(configured, catalog=None):
    """The backend for a saved mode. Automatic means Orca when it answers, else direct.

    A saved Orca choice never falls back by itself. Neither does automatic inside an Orca
    terminal: there an orca that will not run means a sandbox hides it, not that it is missing.
    """
    if configured not in (None, *MODES):
        raise ValueError("Choose orca, direct or auto for workers")
    if configured == "direct":
        return DirectBackend(catalog)
    if orca_available():
        return OrcaBackend()
    if configured == "orca":
        raise Unavailable("Orca is selected for workers but is unavailable. "
                          "Use the CLIs directly with the workers direct setting, or start Orca")
    if inside_orca():
        raise Unavailable("This shell is in an Orca terminal but cannot run orca, probably because "
                          "a sandbox hides it. Rerun outside the sandbox with escalated permissions, "
                          "or use the CLIs directly with the workers direct setting")
    return DirectBackend(catalog)
