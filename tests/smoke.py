"""Offline checks for source or installed skills. Pass a skills directory optionally."""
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
    print("Smoke checks passed")
