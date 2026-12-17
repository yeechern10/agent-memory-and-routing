"""Configure per-orchestrator routing presets. Commands return compact JSON."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

import shutil
import tempfile

def git(root, *arguments):
    return subprocess.run(
        ["git", "-C", str(root), *arguments], capture_output=True, check=True,
    ).stdout.decode("utf-8", errors="surrogateescape")


def atomic_write(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(contents)
            file.flush()
            os.fsync(file.fileno())
        if path.is_file():
            shutil.copymode(path, temporary)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


ROLES = ("reader", "writer", "examiner", "fixer", "escalated-fixer")
AUDITOR = "memory-auditor"
TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
# Model tiers and list prices. Only routing-config ships it, so never read it on import.
MODELS = Path(__file__).resolve().parents[1] / "models.json"
TIERS = {"light", "standard", "advanced"}
ERRORS = (ValueError, OSError, subprocess.SubprocessError)
DIRECT = {"agent": "direct"}


def name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value):
        raise ValueError("Use a lowercase identifier with letters, digits, hyphens or underscores")
    return value


def read(path):
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected an object in {path.name}")
    return data


def write(path, data):
    atomic_write(path, (json.dumps(data, indent=2) + "\n").encode())


def coordinator(role):
    if role != "coordinator" or os.getenv("ORCA_DISPATCH_ID") or os.getenv("ORCA_TASK_ID"):
        raise ValueError("Only a confirmed top-level coordinator can configure or dispatch")


def current_roles(data):
    """Drop the retired general role, which older presets still carry."""
    if isinstance(data.get("roles"), dict):
        data["roles"].pop("general", None)
    return data


def validate_preset(data):
    if set(data) != {"providers", "roles", "verification", "max_parallel_workers"}:
        raise ValueError("Expected providers, roles, verification and max_parallel_workers")
    providers = data.get("providers")
    if not isinstance(providers, list) or any(name(p) == "direct" for p in providers):
        raise ValueError("Select provider IDs or an empty list")
    if len(set(providers)) != len(providers):
        raise ValueError("Duplicate provider")
    roles = data.get("roles")
    if not isinstance(roles, dict) or set(roles) - {AUDITOR} != set(ROLES):
        raise ValueError("Supply one chain per role")
    for role, chain in roles.items():
        if not isinstance(chain, list) or not chain:
            raise ValueError(f"Empty chain for {role}")
        for index, route in enumerate(chain):
            if route == DIRECT and index == len(chain) - 1:
                continue
            if not isinstance(route, dict) or route.get("agent") not in providers:
                raise ValueError(f"Repair provider selection for {role}")
            if not all(isinstance(route.get(k), str) and route[k].strip() for k in ("model", "effort")):
                raise ValueError(f"Missing model or effort for {role}")
            if set(route) - {"agent", "model", "effort"}:
                raise ValueError("Only standard service is supported by this launch adapter")
    policy = data.get("verification")
    if not isinstance(policy, dict) or policy.get("mode") not in ("minimal", "risk-based", "strict"):
        raise ValueError("Choose minimal, risk-based or strict verification")
    limits = [data.get("max_parallel_workers"), policy.get("max_fix_rounds"), policy.get("escalate_after")]
    if any(type(value) is not int or value < 1 for value in limits) or limits[2] > limits[1]:
        raise ValueError("Invalid concurrency or repair limits")


def orca(*arguments):
    result = subprocess.run([os.getenv("ORCA_CLI_COMMAND") or "orca", *arguments, "--json"],
                            capture_output=True, encoding="utf-8", check=True, timeout=30)
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
        raise ValueError("Unverified Orca response")
    return payload["result"]


class Catalog:
    """Keep just IDs and effort values for this session on this host."""

    def __init__(self, base, session, config, refresh=False):
        self.base = base
        self.session = session
        self.config = config
        self.refresh = refresh
        self.known = {}
        self.installed = None

    def models(self, provider):
        if provider in self.known:
            return self.known[provider]
        cache = None
        if self.session:
            if not hasattr(self, "version"):
                self.version = subprocess.run(
                    [os.getenv("ORCA_CLI_COMMAND") or "orca", "--version"],
                    capture_output=True, text=True, check=True, timeout=10).stdout.strip()
            identity = [self.session, socket.gethostname(), os.getenv("ORCA_ENVIRONMENT"),
                        os.getenv("ORCA_WORKTREE_ID"), str(Path.cwd()), self.version, self.config]
            key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
            cache = self.base / ".sessions" / key / (name(provider) + ".json")
            if self.refresh:
                cache.unlink(missing_ok=True)
            elif cache.exists():
                try:
                    self.known[provider] = read(cache)
                    return self.known[provider]
                except ValueError:
                    pass  # Rebuild a damaged session cache from Orca.
        if self.installed is None:
            agents = orca("agent", "installed").get("agents") or []
            self.installed = {a.get("id") for a in agents if isinstance(a, dict)}
        if provider not in self.installed:
            raise ValueError("Provider unavailable")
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
        if not models:
            raise ValueError("No verified model and effort combinations")
        if cache:
            write(cache, models)
        self.known[provider] = models
        return models

    def supports(self, route):
        if route == DIRECT:
            return True
        try:
            info = self.models(route["agent"]).get(route["model"], {})
            return (isinstance(info, dict) and isinstance(info.get("efforts"), list)
                    and route["effort"] in info["efforts"])
        except ERRORS:
            return False


def load_models():
    """Read and check models.json. Errors name the file and the problem, never a path."""
    def text(value):
        return isinstance(value, str) and bool(value.strip())

    def require(condition, problem):
        if not condition:
            raise ValueError(f"models.json: {problem}")

    try:
        data = json.loads(MODELS.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        require(False, "not found. It ships with routing-config; draft presets from that skill")
    except OSError:
        require(False, "cannot be read")
    except ValueError:
        require(False, "not valid JSON")
    require(isinstance(data, dict) and set(data) == {"prices_checked", "tiers", "prices"},
            "expected prices_checked, tiers and prices")
    require(text(data["prices_checked"]), "prices_checked must be a date")
    tiers, prices = data["tiers"], data["prices"]
    require(isinstance(tiers, dict) and tiers, "tiers must list providers")
    for provider, chosen in tiers.items():
        require(isinstance(chosen, dict) and set(chosen) == TIERS and all(map(text, chosen.values())),
                f"{provider} needs light, standard and advanced tiers")
    require(isinstance(prices, dict) and prices, "prices must list models")
    for model, price in prices.items():
        require(type(price) in (int, float) and math.isfinite(price) and price > 0,
                f"price of {model} must be a finite number above zero")
    return data


# Preferences for new drafts only. Catalog order and provider defaults do not imply price.
def tier_model(provider, tier, models, tiers):
    """The tier's exact id if listed, else the only id containing that word, else None."""
    wanted = tiers.get(provider, {}).get(tier)
    if not wanted or wanted in models:
        return wanted or None
    matches = [key for key in models if wanted in re.split(r"[^a-z0-9]+", key.lower())]
    return matches[0] if len(matches) == 1 else None


CUSTOM_GROUPS = (("reader",), ("writer", "fixer"), ("examiner",), ("escalated-fixer",))


def custom_draft(providers, catalog, choices):
    if not isinstance(choices, list) or len(choices) != len(CUSTOM_GROUPS):
        raise ValueError(f"Choose exactly {len(CUSTOM_GROUPS)} routes, in this order: reader, "
                         "writer and fixer, examiner, escalated fixer")
    data = read(TEMPLATES / "balanced.json")
    data["providers"] = providers
    routes = {role: [route] for group, route in zip(CUSTOM_GROUPS, choices) for role in group}
    data["roles"] = {role: routes[role] for role in ROLES}
    data["roles"][AUDITOR] = [DIRECT]
    validate_preset(data)
    for group, route in zip(CUSTOM_GROUPS, choices):
        if not catalog.supports(route):
            raise ValueError(f"Choose an available model and effort for {', '.join(group)}")
    return data


def draft(template, providers, catalog):
    data = read(TEMPLATES / (name(template) + ".json"))
    if not data:
        raise ValueError("Unknown template")
    preferences = data.pop("roles")
    tiers = load_models()["tiers"]
    data["providers"] = providers
    data["roles"] = {}
    for role, preferred in preferences.items():
        choices = []
        for provider in providers:
            models = catalog.models(name(provider))
            model = tier_model(provider, preferred["tier"], models, tiers)
            effort = preferred["effort"]
            if model is None or effort not in models.get(model, {}).get("efforts", []):
                print(f"{role}: no unique verified {provider} {preferred['tier']} model at {effort}. "
                      "Review this role before saving.", file=sys.stderr)
                continue
            choices.append({"agent": provider, "model": model, "effort": effort})
        data["roles"][role] = choices or [DIRECT]
    writer = data["roles"]["writer"][0]
    if writer != DIRECT:
        # A second opinion: try other providers before the one that wrote the work.
        data["roles"]["examiner"].sort(key=lambda route: route.get("agent") == writer["agent"])
    data["roles"][AUDITOR] = [DIRECT]
    validate_preset(data)
    return data


class Store:
    def __init__(self, cli, home, root):
        self.cli = name(cli)
        self.home = home
        self.base = home / ".agents/routing" / self.cli
        self.root = root
        self.settings = self.base / "_settings.json"

    def path(self, preset):
        return self.base / (name(preset) + ".json")

    def project(self):
        try:
            common = git(self.root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
        except subprocess.CalledProcessError:
            return None
        return Path(common) / "agent-routing" / (self.cli + ".json")

    def status(self):
        settings = read(self.settings)
        project = self.project()
        selected = read(project).get("preset") if project else None
        return {"enabled": settings.get("enabled") is True, "project": selected,
                "default": settings.get("default"), "last": settings.get("last")}

    def preset(self, key):
        path = self.path(key)
        if not path.is_file():
            raise ValueError("Missing preset. Select or repair it with /routing-config")
        data = current_roles(read(path))
        validate_preset(data)
        return data

    def activate(self, key, default=False, *, manual=False):
        settings = read(self.settings)
        settings["last"] = key
        settings["enabled"] = not manual
        if default:
            settings["default"] = key
        else:
            path = self.project()
            if not path:
                raise ValueError("Project selection needs Git. Use --default for CLI-wide selection")
            write(path, {"preset": key})
        write(self.settings, settings)


def configure(args):
    coordinator(args.as_role)
    store = Store(args.cli, Path.home(), Path.cwd())
    action = args.action
    settings = read(store.settings)
    if action in ("on", "off"):
        settings["enabled"] = action == "on"
        write(store.settings, settings)
        return {"enabled": settings["enabled"]}
    if action == "list":
        return dict(store.status(), presets=sorted(p.stem for p in store.base.glob("[!_]*.json")))
    if action in ("draft", "models"):
        providers = [name(item) for item in args.providers]
        catalog = Catalog(store.base, args.session, providers, args.refresh)
        if action == "models":
            return {p: catalog.models(p) for p in providers}
        if args.preset == "custom":
            return custom_draft(providers, catalog, json.load(sys.stdin))
        return draft(args.preset or "balanced", providers, catalog)

    key = args.preset
    if not key and action == "show":
        status = store.status()
        key = status["project"] or status["default"]
    if not key:
        raise ValueError("Choose a preset name")
    path = store.path(key)
    if action == "delete":
        if not args.confirm:
            raise ValueError("Confirm deletion with --confirm")
        path.unlink()
        for field in ("default", "last"):
            if settings.get(field) == key:
                settings.pop(field)
        write(store.settings, settings)
        project = store.project()
        if project and read(project).get("preset") == key:
            project.unlink()
        return {"deleted": key}
    if action == "save":
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            raise ValueError("Expected preset JSON")
        validate_preset(current_roles(data))
    elif action == "copy":
        source = Store(args.source_cli, Path.home(), Path.cwd())
        data = source.preset(args.source_name or key)
        if set(data["providers"]) - set(args.providers):
            raise ValueError("Copy needs explicit provider selection. Repair the affected roles first")
    else:
        data = store.preset(key)
    if action == "show":
        return data
    catalog = Catalog(store.base, args.session, data, args.refresh)
    invalid = [role for role, chain in data["roles"].items() if not all(map(catalog.supports, chain))]
    if invalid:
        raise ValueError("Repair unavailable roles: " + ", ".join(invalid))
    if action == "load":
        store.activate(key, args.default, manual=args.manual)
        return {"preset": key, "action": action, "enabled": not args.manual}
    else:
        if path.exists() and not args.confirm:
            raise ValueError("Confirm replacement with --confirm")
        write(path, data)
    return {"preset": key, "action": action}


def common_options(parser):
    parser.add_argument("--cli", required=True, help="Current orchestrator ID")
    parser.add_argument("--as-role", choices=("coordinator", "worker"), default="unknown")
    parser.add_argument("--session", help="Unique current session identifier for capability reuse")
    parser.add_argument("--refresh", action="store_true")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    common_options(parser)
    parser.add_argument("action", choices="list on off draft models show save load copy delete".split())
    parser.add_argument("preset", nargs="?")
    parser.add_argument("--providers", nargs="*", default=[])
    parser.add_argument("--default", action="store_true", help="Set CLI default instead of project selection")
    parser.add_argument("--manual", action="store_true",
                        help="Load with automatic routing off for this CLI (load defaults to on)")
    parser.add_argument("--source-cli")
    parser.add_argument("--source-name")
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    if args.manual and args.action != "load":
        parser.error("--manual requires load")
    try:
        print(json.dumps(configure(args), separators=(",", ":")))
    except ERRORS as error:
        parser.exit(2, f"Routing configuration: {error}\n")


if __name__ == "__main__":
    main()
