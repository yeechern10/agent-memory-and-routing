"""Offline checks for source or installed skills. Pass a skills directory optionally."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

skills = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "skills"


def run(*args):
    subprocess.run(args, check=True, cwd=root)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    run("git", "init", "-q")
    memory = root / ".agent"
    plans = memory / "plans" / "active"
    plans.mkdir(parents=True)
    (plans / "001-demo.md").write_text("# Demo\n")
    (memory / "context.md").write_text("Example project\n")
    (memory / "todo.md").write_text("## Open\n")
    task = skills / "memory-manager/scripts/task.py"
    run(sys.executable, "-B", task, "add", "001", "Check example")
    for _ in range(2):
        run(sys.executable, "-B", task, "done", "001.1")
    assert "[001.1]" not in (memory / "todo.md").read_text()
    assert (memory / "done.md").read_text().count("[001.1]") == 1
    run("git", "add", ".agent")
    run(sys.executable, "-B", skills / "memory-audit/scripts/memory_audit.py", "--only", "plans")
    for name in ("routing-config", "task-routing"):
        scripts = skills / name / "scripts"
        for entry, args in (("routing_config.py", ["draft", "balanced", "--providers"]), ("route.py", ["reader"])):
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
    assert "@AGENTS.md" in claude.read_text() and "@~/.agents/GLOBAL.md" in claude.read_text()
    notes = project / ".agent/PRD.md"
    notes.write_text("Existing scope")
    agents.write_text("Keep local guidance\n" + agents.read_text())
    original = agents.read_bytes()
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
