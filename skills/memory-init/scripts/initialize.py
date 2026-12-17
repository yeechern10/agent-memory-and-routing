"""Read rules, initialize project guides, or check the completed setup."""
import argparse
from pathlib import Path
import re
import subprocess
import sys


START = "<!-- memory-init:start -->"
END = "<!-- memory-init:end -->"
SEEDS = {
    "context.md": "# Project context\n",
    "PRD.md": "# Product requirements\n",
    "todo.md": "## Open\n",
    "status.md": "# Status\n",
    "done.md": "",
}


def read(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"Review redirected file: {path}")
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None


def create(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="") as handle:
        handle.write(text)


def selected(args):
    if args.no_global:
        return None
    if args.global_path is None:
        guide_text = read(Path("AGENTS.md")) or ""
        if START in guide_text:
            block = guide_text.partition(START)[2].partition(END)[0]
            if "Read and follow `~/.agents/GLOBAL.md`" not in block:
                raise ValueError("Reuse the approved --global-path or --no-global from AGENTS.md, "
                                 "or explicitly choose --global-path ~/.agents/GLOBAL.md to switch")
    path = (args.global_path or Path("~/.agents/GLOBAL.md")).expanduser().absolute()
    if any(c in path.as_posix() for c in '\r\n`"<>'):
        raise ValueError("Unsafe rules path")
    if path.is_relative_to(Path.cwd()):
        label = path.relative_to(Path.cwd()).as_posix()
    elif path.is_relative_to(Path.home()):
        label = "~/" + path.relative_to(Path.home()).as_posix()
    else:
        label = path.as_posix()
        if args.apply and not args.allow_absolute:
            raise ValueError("Confirm including the absolute path in project guides before --allow-absolute")
    if path in (Path.cwd() / "AGENTS.md", Path.cwd() / "CLAUDE.md"):
        raise ValueError("A startup guide cannot import itself")
    if path.parent == Path.cwd() / ".agent" and path.name in SEEDS:
        raise ValueError("Use a separate file for global rules")
    content = read(path)
    if content is None and args.create_global:
        example = Path(__file__).resolve().parents[1] / "GLOBAL.md.example"
        create(path, example.read_text(encoding="utf-8"))
        content = read(path)
    if content is None:
        raise ValueError(f"Missing rules: {label}. Ask whether to create or skip.")
    print(f"Rules: {label}")
    if args.read_rules:
        print(content)
    return label


def guide(path, body):
    old = read(path)
    text = old or ""
    block = f"{START}\n{body}\n{END}"
    if START in text or END in text:
        if text.count(START) != 1 or text.count(END) != 1 or text.index(START) > text.index(END):
            raise ValueError(f"Review malformed memory-init markers in {path}")
        before, rest = text.split(START)
        _, after = rest.split(END)
    else:
        before = text + ("\n\n" if text and not text.endswith("\n") else "\n" if text else "")
        after = "\n"
    if re.search(r"(?im)GLOBAL\.md|\.agent/(context|todo)\.md|^\s*@\.?/?AGENTS\.md", before + after):
        raise ValueError(f"Reconcile existing startup references in {path} before merging")
    newline = "\r\n" if "\r\n" in text else "\n"
    return old, before + block.replace("\n", newline) + after


def run(args):
    root = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], encoding="utf-8").strip()
    if not Path(root).samefile(Path.cwd()):
        raise ValueError("Run from the target Git root")
    memory = Path(".agent")
    if memory.is_symlink() or memory.is_junction():
        raise ValueError("Review redirected .agent directory")
    label = selected(args)
    if label is None:
        print("Rules: skipped")
    if args.read_rules:
        return
    rules = (f"Read and follow `{label}` once if not already loaded. " if label
             else "Global rules skipped for this setup. ")
    agents = rules + ("Reuse loaded instructions. Before work read `.agent/context.md` and the "
                      "`## Open` section of `.agent/todo.md` if missing from the session.")
    agents += (
        "\nCoordinator: before implementing or dispatching any requested feature or bug fix, "
        "add or reuse its Open todo. Use an existing plan ID or [Misc] without a plan. "
        "Use memory-manager when available. Keep it open until verified. Workers never edit memory."
    )
    if (Path(__file__).resolve().parents[2] / "task-routing/SKILL.md").is_file() or any(
        Path(folder, "skills/task-routing/SKILL.md").is_file() for folder in (".agents", ".claude")
    ):
        agents += (
            "\nTop-level coordinator only: check `~/.agents/routing/<cli>/_settings.json` once if "
            "present and mode unknown. When enabled, use `task-routing` and run its resolver before "
            "starting or resuming any stage, plan or substantial task, even for verification alone. "
            "Classify the whole change. Launch approved workers for dispatch results and explain "
            "local decisions. Workers never delegate."
        )
    claude = "@AGENTS.md\n"
    if label and not any(char.isspace() for char in label):
        claude += f"@{label}\n"
    claude += "@.agent/context.md"
    pending = {}
    for name, body in (("AGENTS.md", agents), ("CLAUDE.md", claude)):
        path = Path(name)
        old, new = guide(path, body)
        if old != new:
            pending[path] = old, new
    if (memory / "progress.md").exists() and any(not (memory / f).exists() for f in ("done.md", "status.md")):
        raise ValueError("Review legacy progress.md migration before setup")
    for name, seed in SEEDS.items():
        path = memory / name
        if read(path) is None:
            pending[path] = None, seed
    if pending and not args.apply:
        raise ValueError("Incomplete setup: " + ", ".join(map(str, pending)))
    for path, (old, new) in pending.items():
        if old is None:
            create(path, new)
        else:
            if read(path) != old:
                raise ValueError(f"Concurrent edit: {path}")
            path.write_bytes(new.encode("utf-8"))
        print(f"Updated {path}")
    print("Project guides and memory files present. Host loading requires separate verification.")
    if args.apply and (Path(__file__).resolve().parents[2] / "routing-config/SKILL.md").is_file():
        print("Next: follow memory-init's routing step. Offer saved presets if available, create new, or skip.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--read-rules", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check", action="store_true")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--global-path", type=Path)
    selection.add_argument("--no-global", action="store_true")
    parser.add_argument("--create-global", action="store_true")
    parser.add_argument("--allow-absolute", action="store_true")
    args = parser.parse_args()
    if args.create_global and (not args.read_rules or args.no_global):
        parser.error("--create-global requires --read-rules and a rules file")
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        run(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
