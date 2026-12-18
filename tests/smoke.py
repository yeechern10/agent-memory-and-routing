"""Offline checks for source or installed skills. Pass a skills directory optionally."""
import contextlib
import importlib.util
import io
import json
import os
import runpy
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

skills = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "skills"


def run(*args):
    subprocess.run(args, check=True, cwd=root)


def load_module(skill):
    """Import a skill's routing_config without running it."""
    path = skills / skill / "scripts/routing_config.py"
    spec = importlib.util.spec_from_file_location(skill.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixed_models():
    """routing-config's module on fixed data, so editing the shipped file breaks nothing."""
    module = load_module("routing-config")
    module.MODELS = root / "models.json"
    tiers = {"light": "gpt-6-luna", "standard": "gpt-6.2-sol", "advanced": "gpt-6.3-astra"}
    module.write(module.MODELS, {"prices_checked": "2000-01-01", "tiers": {"codex": tiers},
                                 "prices": {"gpt-6-luna": 1}})
    return module


def check_activation(script, cli):
    # No Orca in smoke runs, so the saved worker mode stops any probe for it.
    env = {**os.environ, "HOME": str(root), "USERPROFILE": str(root),
           "ORCA_CLI_COMMAND": str(root / "no-such-orca")}

    def config(*args, payload=None, success=True):
        result = subprocess.run(
            [sys.executable, "-B", script, "--cli", cli, "--as-role", "coordinator", *args],
            cwd=root, env=env, text=True, input=json.dumps(payload), capture_output=True)
        assert (result.returncode == 0) == success, (args, result.stderr)
        return json.loads(result.stdout) if success else None

    config("workers", "direct", success=False)
    assert config("workers", "direct", "--confirm") == {"workers": "direct", "effective": "direct"}
    state = config("list")
    assert (state["workers"], state["effective"], state["enabled"]) == ("direct", "direct", False)
    config("save", "demo", payload=fixed_models().draft("balanced", [], None))
    config("load", "missing", success=False)
    assert not config("list")["enabled"]
    assert config("load", "demo")["enabled"]
    state = config("list")
    assert state["enabled"] and state["project"] == "demo" and not state["default"]
    config("load", "demo", "--manual")
    assert not config("list")["enabled"]
    config("load", "demo", "--default")
    state = config("list")
    assert state["enabled"] and state["default"] == "demo"
    config("off")
    assert not config("list")["enabled"]


def check_work_routing():
    scripts = skills / "task-routing/scripts"
    home = root / "isolated-home"
    with patch.object(sys, "path", [str(scripts), *sys.path]):
        route = runpy.run_path(str(scripts / "route.py"))
    store = route["Store"]("codex", home, root)
    config = runpy.run_path(str(scripts / "routing_config.py"))
    data = fixed_models().draft("balanced", [], None)
    data["providers"] = ["codex"]
    for role in ("reader", "writer", "examiner"):
        data["roles"][role] = [{"agent": "codex", "model": role, "effort": "medium"}]
    config["write"](store.path("demo"), data)

    def resolve(*args):
        output = io.StringIO()
        with patch.object(sys, "argv", ["route.py", "--cli", "codex", *args]), \
                patch.object(Path, "home", return_value=home), \
                patch.object(Path, "cwd", return_value=root), \
                patch.object(route["Catalog"], "supports", return_value=True), \
                contextlib.redirect_stdout(output):
            route["main"]()
        return json.loads(output.getvalue())

    feature = ["--as-role", "coordinator", "--work", "implementation", "--change", "feature"]
    config["write"](store.settings, {"workers": "direct"})  # Never probes for Orca.
    store.activate("demo", manual=True)
    assert resolve(*feature) == {"agent": "direct"}
    review = ["--as-role", "coordinator", "--work", "review", "--change"]
    assert resolve(*review, "feature") == {"agent": "direct"}
    store.activate("demo")
    examiner = resolve(*review, "feature")
    assert examiner["action"] == "dispatch" and examiner["model"] == "examiner"
    assert resolve(*review, "feature", "--capacity", "0")["action"] == "wait"
    assert resolve(*review, "docs")["action"] == "local"
    assert resolve(*review, "docs", "--mandatory")["action"] == "dispatch"
    assert resolve("--as-role", "worker", "--work", "review", "--change", "feature") == {"agent": "direct"}
    writer = resolve(*feature)
    assert writer["action"] == "dispatch" and writer["model"] == "writer" and writer["via"] == "direct"
    assert examiner["via"] == "direct"
    assert writer["review"]["independent"]
    assert resolve(*feature, "--capacity", "0")["action"] == "wait"
    assert resolve("--as-role", "worker", "--work", "research") == {"agent": "direct"}
    assert resolve("--as-role", "coordinator", "--work", "research")["model"] == "reader"
    assert resolve("examiner", "--as-role", "coordinator")["model"] == "examiner"
    assert not resolve("writer", "--as-role", "coordinator", "--change", "fix")["independent"]
    data["roles"]["writer"] = [{"agent": "direct"}]
    config["write"](store.path("demo"), data)
    local = resolve(*feature)
    assert local["action"] == "local" and local["reason"] and local["review"]["independent"]
    data["roles"]["examiner"] = [{"agent": "direct"}]
    config["write"](store.path("demo"), data)
    with contextlib.redirect_stderr(io.StringIO()) as errors:
        try:
            resolve(*review, "feature")
        except SystemExit as exc:
            assert exc.code == 2
    assert "Independent review required" in errors.getvalue()


def check_duplicates():
    """task-routing ships copies of routing-config files; they must not drift."""
    source = skills / "task-routing"
    # Scripts only task-routing ships, such as worker.py, have no twin.
    for name in ("routing_config.py", "route.py", "backends.py"):
        assert (source / "scripts" / name).is_file(), f"task-routing lacks {name}"
    for path in [*source.glob("scripts/*.py"), *source.glob("templates/*.json")]:
        twin = skills / "routing-config" / path.relative_to(source)
        if twin.exists():
            assert path.read_bytes() == twin.read_bytes(), f"{path.name} differs between the skills"
        else:
            assert path.suffix == ".py" and path.name == "worker.py", f"{path.name} has no twin"


def check_templates():
    module = fixed_models()
    draft = module.draft
    ids = ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra"]
    catalog = module.Catalog(root, None, [])
    catalog.installed = set()
    models = catalog.known["codex"] = {
        key: {"efforts": ["low", "medium", "high"], "default": key == ids[3]} for key in ids
    }
    for key, cap, expected, efforts in [
        ("economy", 2, [0, 2, 2, 2, 2], "llllm"),
        ("balanced", 3, [0, 2, 2, 2, 3], "mmmmm"),
        ("quality", 4, [2, 3, 3, 3, 3], "mmhmh"),
    ]:
        data = draft(key, ["codex"], catalog)
        assert data["max_parallel_workers"] == cap
        assert data["roles"]["memory-auditor"] == [{"agent": "direct"}]
        for role, index, effort in zip(module.ROLES, expected, efforts, strict=True):
            assert data["roles"][role] == [{"agent": "codex", "model": ids[index],
                                          "effort": {"l": "low", "m": "medium", "h": "high"}[effort]}]
    custom = module.custom_draft
    choices = [{"agent": "codex", "model": ids[i], "effort": effort}
               for i, effort in [(0, "medium"), (2, "medium"), (2, "high"), (3, "high")]]
    result = custom(["codex"], catalog, choices)
    assert [result["roles"][role][0] for role in module.ROLES] == [
        choices[i] for i in (0, 1, 2, 1, 3)]
    assert result["roles"]["memory-auditor"] == [{"agent": "direct"}]
    assert result["verification"]["mode"] == "risk-based"
    assert result["max_parallel_workers"] == 3
    local = custom([], catalog, [{"agent": "direct"}] * 4)
    assert all(chain == [{"agent": "direct"}] for chain in local["roles"].values())
    for invalid in [choices[:3], choices * 2, *(
        [choices[0], dict(choices[1], **override), *choices[2:]]
        for override in ({"agent": "other"}, {"effort": "invalid"}, {"model": "missing"})
    )]:
        try:
            custom(["codex"], catalog, invalid)
        except ValueError:
            continue
        raise AssertionError("Accepted invalid custom choices")
    del models[ids[0]]
    models[ids[2]]["efforts"] = ["medium"]
    with contextlib.redirect_stderr(io.StringIO()) as warnings:
        roles = draft("economy", ["codex"], catalog)["roles"]
    for role in ("reader", "writer"):
        assert roles[role] == [{"agent": "direct"}] and role in warnings.getvalue()
    assert roles["escalated-fixer"][0]["model"] == ids[2]
    tiers = {"claude": {"standard": "sonnet"}, "antigravity": {"light": "hydrogen"}}
    choose = module.tier_model
    assert choose("claude", "standard", ["claude-sonnet-1"], tiers) == "claude-sonnet-1"
    assert choose("claude", "standard", ["sonnet-1", "sonnet-2"], tiers) is None
    assert choose("antigravity", "light", ["gemini-4-hydrogen"], tiers) == "gemini-4-hydrogen"
    assert choose("other", "advanced", ["unknown"], tiers) is None


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    run("git", "init", "-q")
    check_duplicates()
    check_work_routing()
    run(sys.executable, "-B", Path(__file__).resolve().with_name("test_wizard.py"), skills)
    run(sys.executable, "-B", Path(__file__).resolve().with_name("test_workers_mode.py"), skills)
    memory = root / ".agent"
    plans = memory / "plans" / "active"
    plans.mkdir(parents=True)
    (plans / "001-demo.md").write_text("# Demo\n")
    (memory / "context.md").write_text("Example project\n")
    (memory / "todo.md").write_text("## Open\n")
    task = skills / "memory-manager/scripts/task.py"
    (memory / "todo.md").write_bytes(b"## Open\r\n\r\n## Notes\r\nKeep this\r\n")
    for _ in range(2):
        run(sys.executable, "-B", task, "add", "Misc", "Fix receipt totals")
    todos = (memory / "todo.md").read_bytes()
    assert todos.count(b"[Misc] Fix receipt totals") == 1
    assert todos.endswith(b"Fix receipt totals\r\n\r\n## Notes\r\nKeep this\r\n")
    run(sys.executable, "-B", task, "add", "001", "Check example")
    run(sys.executable, "-B", task, "add", "001", "Check example")
    assert (memory / "todo.md").read_text().count("Check example") == 1
    for _ in range(2):
        run(sys.executable, "-B", task, "done", "001.1")
    assert "[001.1]" not in (memory / "todo.md").read_text()
    assert (memory / "done.md").read_text().count("[001.1]") == 1
    run("git", "add", ".agent")
    run(sys.executable, "-B", skills / "memory-audit/scripts/memory_audit.py", "--only", "plans")
    check_templates()
    assert not (skills / "task-routing/models.json").exists()
    # task-routing reads the models.json of the routing-config skill beside it.
    assert load_module("task-routing").models_path() == skills / "routing-config/models.json"
    for name in ("routing-config", "task-routing"):
        scripts = skills / name / "scripts"
        check_activation(scripts / "routing_config.py", name)
        entries = [("route.py", ["reader"])]
        if name == "routing-config":
            entries.append(("routing_config.py", ["draft", "balanced", "--providers"]))
        for entry, args in entries:
            run(sys.executable, "-B", "-c",
                "import sys,runpy,pathlib; pathlib.Path.home = pathlib.Path.cwd; "
                "sys.argv.pop(0); sys.path.insert(0,str(pathlib.Path(sys.argv[0]).parent)); "
                "runpy.run_path(sys.argv[0],run_name='__main__')",
                scripts / entry, "--cli", "codex", "--as-role", "coordinator", *args)
    assert (skills / "memory-init/SKILL.md").is_file()
    assert (skills / "memory-init/GLOBAL.md.example").is_file()
    default = root / ".agents/GLOBAL.md"
    default.parent.mkdir(exist_ok=True)
    default.write_text("A" * 40)
    (root / "GLOBAL.md").write_text("B" * 80)
    custom = root / "team rules.md"
    custom.write_text("C" * 120)
    for options, expected in [
        ([], "~10"),
        (["--global-path", custom.name], "~30"),
        (["--global-path", "missing.md"], "unavailable"),
        (["--no-global"], "skipped"),
    ]:
        result = subprocess.check_output([
            sys.executable, "-B", "-c",
            "import sys,runpy,pathlib; pathlib.Path.home = pathlib.Path.cwd; "
            "sys.argv.pop(0); runpy.run_path(sys.argv[0],run_name='__main__')",
            skills / "memory-audit/scripts/memory_audit.py", "--tokens", "--only", "plans", *options,
        ], cwd=root, text=True)
        assert f"Startup global rules: {expected}" in result, result
    assert not (root / "missing.md").exists()
    init = skills / "memory-init/scripts/initialize.py"
    project = root / "empty"
    project.mkdir()
    run("git", "init", "-q", str(project))

    def initialize(*options, success=True):
        result = subprocess.run(
            [sys.executable, "-B", init, *options], cwd=project, capture_output=True,
            encoding="utf-8", env={**os.environ, "HOME": str(root), "USERPROFILE": str(root)})
        assert (result.returncode == 0) == success, (options, result.stderr)
        return result.stdout

    assert "A" * 40 in initialize("--read-rules")
    initialize("--check", success=False)
    assert not (project / ".agent").exists()
    prompt = "Offer saved presets if available, create new, or skip."
    assert prompt in initialize("--apply")
    assert prompt not in initialize("--check")
    agents = project / "AGENTS.md"
    claude = project / "CLAUDE.md"
    assert "~/.agents/GLOBAL.md" in agents.read_text()
    assert "task-routing" in agents.read_text() and "resuming" in agents.read_text()
    assert "before implementing or dispatching" in agents.read_text() and "[Misc]" in agents.read_text()
    assert "@AGENTS.md" in claude.read_text() and "@~/.agents/GLOBAL.md" in claude.read_text()
    notes = project / ".agent/PRD.md"
    notes.write_text("Existing scope")
    agents.write_text("Keep local guidance\n" + agents.read_text())
    original = agents.read_bytes()
    agents.write_text("".join(line for line in agents.read_text().splitlines(True)
                              if "task-routing" not in line))
    initialize("--check", success=False)
    initialize("--apply")
    assert prompt in initialize("--apply")
    assert agents.read_bytes() == original and notes.read_text() == "Existing scope"
    options = ["--global-path", "team rules.md"]
    initialize("--read-rules", *options, success=False)
    assert not (project / "team rules.md").exists()
    assert "Shared agent rules" in initialize("--read-rules", "--create-global", *options)
    initialize("--apply", *options)
    initialize("--check", *options)
    initialize("--read-rules", success=False)
    assert "team rules.md" in agents.read_text() and "GLOBAL.md" not in claude.read_text()
    initialize("--apply", "--no-global")
    initialize("--check", "--no-global")
    assert "team rules.md" not in agents.read_text() and "Keep local guidance" in agents.read_text()
    assert "GLOBAL.md" not in agents.read_text() + claude.read_text()
    claude.write_text("@AGENTS.md\n")
    initialize("--apply", "--no-global", success=False)
    assert claude.read_text() == "@AGENTS.md\n"
    print("Smoke checks passed")
