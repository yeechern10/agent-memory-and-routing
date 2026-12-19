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

if __package__:
    from . import backends
else:
    HERE = str(Path(__file__).resolve().parent)
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import backends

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
    if role != "coordinator" or backends.is_worker():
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


def workers_setting(settings):
    """The saved worker mode: "orca", "direct" or None for automatic."""
    value = settings.get("workers")
    if value is not None and value not in backends.MODES:
        raise ValueError("Invalid workers setting. Choose orca, direct or auto with the workers action")
    return value


def direct_catalog():
    catalog = load_models().get("catalog")
    if not catalog:
        raise ValueError("models.json: no catalog for direct mode")
    return catalog


def backend_for(base):
    return backends.select(workers_setting(read(base / "_settings.json")), direct_catalog)


class Catalog:
    """Keep just IDs and effort values for this session on this host."""

    def __init__(self, base, session, config, refresh=False, backend=None):
        self.base = base
        self.session = session
        self.config = config
        self.refresh = refresh
        self.known = {}
        self.installed = None
        self._backend = backend

    @property
    def backend(self):
        if self._backend is None:
            self._backend = backend_for(self.base)
        return self._backend

    def models(self, provider):
        if provider in self.known:
            return self.known[provider]
        cache = None
        if self.session:
            identity = [self.session, socket.gethostname(), os.getenv("ORCA_ENVIRONMENT"),
                        os.getenv("ORCA_WORKTREE_ID"), str(Path.cwd()), self.backend.identity(),
                        self.config]
            key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
            cache = self.base / ".sessions" / key / (name(provider) + ".json")
            if self.refresh:
                cache.unlink(missing_ok=True)
            elif cache.exists():
                try:
                    self.known[provider] = read(cache)
                    return self.known[provider]
                except ValueError:
                    pass  # Rebuild a damaged session cache from the backend.
        if self.installed is None:
            self.installed = set(self.backend.installed())
        if provider not in self.installed:
            raise ValueError("Provider unavailable")
        models = self.backend.models(provider)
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


def models_path():
    """This skill's own models.json, else the one in the routing-config skill beside it."""
    for path in (MODELS, MODELS.parent.parent / "routing-config" / "models.json"):
        if path.is_file():
            return path
    raise FileNotFoundError("models.json")


def load_models():
    """Read and check models.json. Errors name the file and the problem, never a path."""
    def text(value):
        return isinstance(value, str) and bool(value.strip())

    def require(condition, problem):
        if not condition:
            raise ValueError(f"models.json: {problem}")

    try:
        data = json.loads(models_path().read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        require(False, "not found. routing-config must be installed next to this skill; it ships models.json")
    except OSError:
        require(False, "cannot be read")
    except ValueError:
        require(False, "not valid JSON")
    require(isinstance(data, dict) and {"prices_checked", "tiers", "prices"} <= set(data)
            <= {"prices_checked", "tiers", "prices", "catalog"},
            "expected prices_checked, tiers and prices, and optionally catalog")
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
    if "catalog" in data:
        check_catalog(data["catalog"], require, text)
    return data


def check_catalog(catalog, require, text):
    """The models direct mode falls back on: groups of models that share their efforts."""
    require(isinstance(catalog, dict) and catalog, "catalog must list providers")
    for provider, entry in catalog.items():
        require(isinstance(provider, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", provider),
                "catalog provider IDs must be lowercase identifiers")
        require(isinstance(entry, dict) and {"groups"} <= set(entry)
                <= {"groups", "default", "default_efforts"}, f"{provider} catalog needs groups")
        groups, seen = entry["groups"], {}
        require(isinstance(groups, list) and groups, f"{provider} needs at least one group")
        for group in groups:
            require(isinstance(group, dict) and set(group) == {"efforts", "models"},
                    f"{provider} groups need efforts and models")
            for field in ("efforts", "models"):
                values = group[field]
                require(isinstance(values, list) and values and all(map(text, values))
                        and len(set(values)) == len(values),
                        f"{provider} group {field} must be unique, non-empty text")
            for model in group["models"]:
                require(model not in seen, f"{provider} lists {model} twice")
                seen[model] = group["efforts"]
        require(entry.get("default", next(iter(seen))) in seen, f"{provider} default is not listed")
        defaults = entry.get("default_efforts", {})
        require(isinstance(defaults, dict), f"{provider} default_efforts must be an object")
        for model, effort in defaults.items():
            require(effort in seen.get(model, ()), f"{provider} default effort of {model} is not offered")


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
        self.chosen = None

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
                "default": settings.get("default"), "last": settings.get("last"),
                "workers": workers_setting(settings) or "auto"}

    def backend(self):
        """Where workers start. Raises backends.Unavailable if Orca is chosen but missing."""
        if self.chosen is None:
            self.chosen = backend_for(self.base)
        return self.chosen

    def effective(self):
        """orca, direct, or blocked when orca will not run although chosen or in an Orca terminal."""
        try:
            return self.backend().mode
        except backends.Unavailable:
            return "blocked"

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
        return dict(store.status(), effective=store.effective(),
                    presets=sorted(p.stem for p in store.base.glob("[!_]*.json")))
    if action == "workers":
        if args.preset not in (*backends.MODES, "auto"):
            raise ValueError("Choose orca, direct or auto")
        if not args.confirm:
            raise ValueError("Confirm the change with --confirm")
        if args.preset == "auto":
            settings.pop("workers", None)
        else:
            settings["workers"] = args.preset
        write(store.settings, settings)
        return {"workers": args.preset, "effective": store.effective()}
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
        for field in ("workers", "effective"):
            data.pop(field, None)  # Reported by show, never part of a preset.
        validate_preset(current_roles(data))
    elif action == "copy":
        source = Store(args.source_cli, Path.home(), Path.cwd())
        data = source.preset(args.source_name or key)
        if set(data["providers"]) - set(args.providers):
            raise ValueError("Copy needs explicit provider selection. Repair the affected roles first")
    else:
        data = store.preset(key)
    if action == "show":
        return dict(data, workers=store.status()["workers"], effective=store.effective())
    needed = any(route != DIRECT for chain in data["roles"].values() for route in chain)
    catalog = Catalog(store.base, args.session, data, args.refresh, store.backend() if needed else None)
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
    parser.add_argument("action", choices="list on off workers draft models show save load copy delete".split())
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
