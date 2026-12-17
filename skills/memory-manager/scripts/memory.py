"""Preview and apply project memory changes from the project root."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from datetime import date
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile, gettempdir
from time import monotonic, sleep

ROOT = Path(".agent")


def read(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"Review redirected path {path}")
    return path.read_bytes() if path.exists() else None


def replace(path, data):
    temp_path = None
    try:
        with NamedTemporaryFile(dir=ROOT, delete=False) as temp:
            temp_path = Path(temp.name)
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


@contextmanager
def writer_lock():
    # The OS releases this lock if a writer dies. Keep the lock file in place
    # so that waiting processes always use the same file.
    key = hashlib.sha256(os.path.normcase(str(ROOT.resolve())).encode()).hexdigest()
    path = Path(gettempdir()) / f"agent-memory-{key}.lock"
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            def acquire():
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        deadline = monotonic() + 10
        while True:
            try:
                acquire()
                break
            except OSError as error:
                if monotonic() >= deadline:
                    raise ValueError("Could not acquire the memory writer lock. Retry after the writer exits.") from error
                sleep(0.05)
        legacy = ROOT / ".memory-manager.lock"
        if legacy.exists() or legacy.is_symlink():
            raise ValueError("Legacy memory writer lock present. Confirm the writer exited before removing it.")
        yield


def validate_root():
    if not ROOT.is_dir() or ROOT.is_symlink() or ROOT.is_junction():
        raise ValueError("Run from a project with a local .agent directory")


def migrate(files):
    source = files["progress.md"]
    if not source:
        raise ValueError("Missing legacy progress.md")
    text = source.decode("utf-8-sig").replace("\r\n", "\n")
    sections = re.split(r"(?m)^## (.+?) *$", text)
    if (sections[1::2] != ["Status", "Done log"]
            or sections[0].strip() not in ("", "# Progress")):
        raise ValueError("Review unexpected legacy sections")
    status = sections[2].strip()
    if not status or len(status.splitlines()) > 10:
        raise ValueError("Review empty or oversized status")
    entries = []
    for line in reversed(sections[4].splitlines()):
        if not line.strip():
            continue
        match = re.fullmatch(r"- (up to )?(\d{4}-\d\d-\d\d)(?:\:)? (.+)", line)
        if not match:
            raise ValueError(f"Review legacy line {line!r}")
        summary, day, description = match.groups()
        date.fromisoformat(day)
        if summary:
            description = f"Summary through {day}: {description}"
        if not PLAN_TAG.match(description.encode()):
            description = "[Misc] " + description
        entries.append(f"- {day} {description}\n")
    entries.sort(key=lambda entry: entry[2:12])
    targets = {"status.md": (status + "\n").encode(), "done.md": "".join(entries).encode()}
    for name, data in targets.items():
        if files[name] not in (None, b"", data):
            raise ValueError(f"Existing {name} differs. Reconcile manually.")
    return targets


TODO_PREFIX = re.compile(rb"^(- \[ \] (?P<day>\d{4}-\d{2}-\d{2}) )")
PLAN_TAG = re.compile(rb"\[([0-9]{3,}(?:\.[1-9][0-9]*)?|Misc)\](?=\s|$)")
PLAN_NUMBER = re.compile(r"[0-9]{3,}")
TASK_ID = re.compile(r"([0-9]{3,})\.([1-9][0-9]*)")
DONE_PREFIX = re.compile(rb"^- (?P<day>\d{4}-\d{2}-\d{2}) ")
PLAN_FOLDERS = ("", "active", "done", "deprecated")


def find_plan(number):
    matches = []
    for folder in PLAN_FOLDERS:
        directory = ROOT / "plans" / folder
        if directory.is_symlink() or directory.is_junction():
            raise ValueError(f"Review redirected path {directory}")
        matches.extend(directory.glob(f"{number}-*.md"))
    if len(matches) != 1 or not matches[0].is_file():
        raise ValueError(f"Expected one matching plan for {number}")
    return matches[0]


def description_line(text):
    if not text.strip() or text.splitlines() != [text]:
        raise ValueError("Supply one nonempty description line")
    return text.strip()


def append_line(source, line):
    newline = b"\r\n" if b"\r\n" in source else b"\n"
    separator = newline if source and not source.endswith(b"\n") else b""
    return source + separator + line.encode() + newline


def open_section(source):
    headings = []
    opened = []
    active = False
    fence = None
    lines = source.splitlines(keepends=True)
    for index, line in enumerate(lines):
        value = (line.removeprefix(b"\xef\xbb\xbf") if index == 0 else line).rstrip(b"\r\n")
        delimiter = re.match(rb"^ {0,3}(`{3,}|~{3,})(.*)$", value)
        if delimiter:
            marker, tail = delimiter.groups()
            if fence is None:
                fence = marker
            elif marker.startswith(fence) and not tail.strip():
                fence = None
            continue
        if fence is not None:
            continue
        heading = re.match(rb"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$", value)
        if heading and len(heading[1]) <= 2:
            if active:
                headings[-1][1] = index
            active = len(heading[1]) == 2 and heading[2].strip() == b"Open"
            if active:
                headings.append([index, len(lines)])
        if active and value.startswith(b"- [ ] "):
            opened.append((index, value))
    if len(headings) != 1:
        raise ValueError("Expected one ## Open section in todo.md")
    return lines, headings[0], opened


def stable_records(lines, prefix, number):
    records = {}
    bullet = b"- [ ] " if prefix is TODO_PREFIX else b"- "
    for index, line in lines:
        line = line.removeprefix(b"\xef\xbb\xbf") if index == 0 else line
        # Identify records for this plan even if their date or suffix is malformed.
        if not line.startswith(bullet):
            continue
        fields = line[len(bullet):].split(None, 2)
        if len(fields) < 2:
            continue
        tag_field = fields[1].decode("utf-8", errors="replace")
        if not tag_field.startswith(f"[{number}.") or "](" in tag_field:
            continue
        start = prefix.match(line)
        tag = PLAN_TAG.match(line, start.end()) if start else None
        if not tag or not TASK_ID.fullmatch(tag[1].decode()) or not line[tag.end():].strip():
            raise ValueError(f"Malformed task record on line {index + 1}: {tag_field}")
        date.fromisoformat(start["day"].decode())
        task_id = tag[1].decode()
        if task_id in records:
            raise ValueError(f"Duplicate task ID {task_id}")
        records[task_id] = (index, line[tag.end():].strip().decode())
    return records


def insert_open(lines, heading, end, day, identifier, text):
    while end > heading + 1 and not lines[end - 1].strip():
        end -= 1
    before = b"".join(lines[:end])
    added = append_line(before, f"- [ ] {day} [{identifier}] {text}")
    return {"todo.md": added + b"".join(lines[end:])}


def task_changes(action, identifier, text, todo, history, day, exact_todo=None):
    number = identifier if action == "add" else TASK_ID.fullmatch(identifier)[1]
    plan = find_plan(number)
    plan_data = read(plan)
    if plan_data is None:
        raise ValueError(f"Plan {number} moved during lookup. Retry.")
    lines, (heading, end), opened = open_section(todo or b"")
    pending = stable_records(opened, TODO_PREFIX, number)
    completed = stable_records(enumerate((history or b"").splitlines()), DONE_PREFIX, number)
    if action == "add":
        for key, (_, description) in pending.items():
            if description == text:
                return key, plan, plan_data, {}
        suffix = max((int(key.split(".")[1]) for key in pending.keys() | completed.keys()), default=0) + 1
        identifier = f"{number}.{suffix}"
        return identifier, plan, plan_data, insert_open(lines, heading, end, day, identifier, text)

    item = pending.get(identifier)
    entry = completed.get(identifier)
    if exact_todo is not None and item and lines[item[0]].decode().rstrip("\r\n") != exact_todo:
        raise ValueError(f"Open item changed for {identifier}")
    if entry and text is not None and entry[1] != text:
        raise ValueError(f"Completion summary conflicts for {identifier}")
    if item is None:
        if entry:
            return identifier, plan, plan_data, {}
        raise ValueError(f"Unknown task ID {identifier}")
    changes = {}
    if entry is None:
        changes["done.md"] = append_line(history or b"", f"- {day} [{identifier}] {text or item[1]}")
    del lines[item[0]]
    changes["todo.md"] = b"".join(lines)
    return identifier, plan, plan_data, changes


def update_task(action, identifier, text=None):
    validate_root()
    unplanned = action == "add" and identifier == "Misc"
    pattern = PLAN_NUMBER if action == "add" else TASK_ID
    if not unplanned and not pattern.fullmatch(identifier):
        raise ValueError("Use Misc or a plan number such as 004" if action == "add" else
                         "Use an exact task ID such as 004.1")
    if text is not None:
        text = description_line(text)
    with writer_lock():
        files = {name: read(ROOT / name) for name in ("todo.md", "done.md")}
        if read(ROOT / "progress.md") is not None and (
                read(ROOT / "status.md") is None or files["done.md"] is None):
            raise ValueError("Migrate progress.md first")
        if unplanned:
            lines, (heading, end), opened = open_section(files["todo.md"] or b"")
            for _, line in opened:
                prefix = TODO_PREFIX.match(line)
                if prefix and line[prefix.end():] == f"[Misc] {text}".encode():
                    return "Already open [Misc]"
            apply_changes(insert_open(lines, heading, end, date.today(), identifier, text), files)
            return "Added [Misc]"
        identifier, plan, plan_data, changes = task_changes(
            action, identifier, text, files["todo.md"], files["done.md"], date.today())
        files[plan.relative_to(ROOT).as_posix()] = plan_data
        apply_changes(changes, files)
    if action == "add":
        return f"Added [{identifier}]" if changes else f"Already open [{identifier}]"
    if not changes:
        return f"Already complete [{identifier}]"
    return f"Completed [{identifier}]" if "done.md" in changes else f"Recovered completion [{identifier}]"


def tag_todos(files):
    source = files["todo.md"]
    if source is None:
        raise ValueError("Missing todo.md")
    lines = source.splitlines(keepends=True)
    opened = False
    for index, line in enumerate(lines):
        heading = line.removeprefix(b"\xef\xbb\xbf").strip()
        if heading.startswith(b"#"):
            opened = heading == b"## Open"
        if not opened or not line.startswith(b"- [ ] "):
            continue
        prefix = TODO_PREFIX.match(line)
        if not prefix or not line[prefix.end():].strip():
            raise ValueError(f"Review todo.md line {index + 1} before tagging")
        date.fromisoformat(prefix[2].decode())
        if not PLAN_TAG.match(line, prefix.end()):
            lines[index] = prefix[1] + b"[Misc] " + line[prefix.end():]
    return {"todo.md": b"".join(lines)}


def close(args, files):
    if not args.verified:
        raise ValueError("Pending verification. Keep work open.")
    description = description_line(args.description)
    if files["progress.md"] is not None and None in (files["status.md"], files["done.md"]):
        raise ValueError("Migrate progress.md first")
    day = date.fromisoformat(args.day)
    if TASK_ID.fullmatch(args.plan):
        _, plan, data, changes = task_changes(
            "done", args.plan, description, files["todo.md"], files["done.md"], day, args.todo)
        files[plan.relative_to(ROOT).as_posix()] = data
        return changes
    if args.plan != "Misc":
        if not PLAN_NUMBER.fullmatch(args.plan):
            raise ValueError("Use a plan number, exact task ID or Misc")
        plan = find_plan(args.plan)
        files[plan.relative_to(ROOT).as_posix()] = read(plan)
    record = f"- {day} [{args.plan}] {description}".encode()
    history = files["done.md"] or b""
    present = record in history.splitlines()
    changes = {}
    if not present:
        separator = b"\n" if history and not history.endswith(b"\n") else b""
        changes["done.md"] = history + separator + record + b"\n"
    if args.todo:
        item = args.todo.encode()
        prefix = TODO_PREFIX.match(item)
        tag = PLAN_TAG.match(item, prefix.end()) if prefix else None
        if tag and tag[1].decode() != args.plan:
            raise ValueError("Completion plan must match the Open item")
        lines = (files["todo.md"] or b"").splitlines(keepends=True)
        matches = []
        opened = False
        for i, line in enumerate(lines):
            value = line.decode("utf-8-sig").rstrip("\r\n")
            if value.startswith("#"):
                opened = value.strip() == "## Open"
            if opened and value.startswith("- [ ] ") and value == args.todo:
                matches.append(i)
        if len(matches) != 1:
            if present and not matches and args.todo.encode() not in (files["todo.md"] or b""):
                return {}
            raise ValueError("Expected one exact Open item")
        del lines[matches[0]]
        changes["todo.md"] = b"".join(lines)
    return changes


def run(args):
    inputs = ("progress.md", "status.md", "done.md", "todo.md", "context.md")
    if args.action == "tag-todos":
        inputs = ("todo.md",)
    files = {name: read(ROOT / name) for name in inputs}
    if args.action == "migrate":
        targets = migrate(files)
    elif args.action == "tag-todos":
        targets = tag_todos(files)
    else:
        targets = close(args, files)
    changes = {key: data for key, data in targets.items() if files[key] != data}
    if not changes:
        print("Already recorded")
        return
    revision = subprocess.run(["git", "rev-parse", "--verify", "HEAD"],
                              capture_output=True, check=False).stdout
    digest = hashlib.sha256(str(ROOT.resolve()).encode() + revision)
    options = vars(args) | {"apply": None, "coordinator": False}
    digest.update(json.dumps(options, sort_keys=True).encode())
    for name, data in files.items():
        digest.update(name.encode())
        digest.update(b"missing" if data is None else hashlib.sha256(data).digest())
    token = digest.hexdigest()
    if not args.apply:
        print("Preview", ", ".join(changes))
        if args.action == "migrate":
            print(targets["status.md"].decode(), len(targets["done.md"].splitlines()), "entries")
        elif args.action == "tag-todos":
            count = targets["todo.md"].count(b"[Misc]") - files["todo.md"].count(b"[Misc]")
            print("Open items to tag [Misc]", count)
        else:
            print(args.day, args.plan, args.description, args.todo or "")
        print("Apply token", token)
        return
    if args.apply != token:
        raise ValueError("Stale preview. Review current files before retrying.")
    apply_changes(changes, files)
    for name in changes:
        print("Updated", ROOT / name)


def apply_changes(changes, files):
    if not changes:
        return
    for name, expected in files.items():
        if read(ROOT / name) != expected:
            raise ValueError(f"Concurrent edit to {name}. Review current files and retry.")
    for name, data in changes.items():
        path = ROOT / name
        if read(path) != files[name]:
            raise ValueError(f"Concurrent edit to {name}. Review current files and retry.")
        replace(path, data)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    migration = actions.add_parser("migrate")
    completion = actions.add_parser("close")
    tagging = actions.add_parser("tag-todos")
    for action in (migration, completion, tagging):
        action.add_argument("--apply", metavar="TOKEN")
        action.add_argument("--coordinator", action="store_true")
    completion.add_argument("--plan", required=True)
    completion.add_argument("--day", default=date.today().isoformat())
    completion.add_argument("--description", required=True)
    completion.add_argument("--todo")
    completion.add_argument("--verified", action="store_true")
    args = parser.parse_args()
    validate_root()
    if not args.apply:
        run(args)
        return
    if not args.coordinator:
        parser.error("Only the coordinator may apply changes")
    with writer_lock():
        run(args)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit(str(error))
