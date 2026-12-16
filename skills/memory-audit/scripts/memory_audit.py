"""Read-only, offline checks of a project's Markdown memory."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from functools import cache, cached_property
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit


SEVERITIES = ("ERROR", "WARN", "INFO", "PASS")
SCOPES = ("plans", "tasks", "links", "codemap", "metrics", "decisions", "budgets")
PLAN_FOLDERS = ("", "active", "done", "deprecated")
PLAN_NAME = re.compile(r"([0-9]{3,})-.+\.md$")
RECORD = re.compile(r"(?P<day>[0-9]{4}-[0-9]{2}-[0-9]{2}) "
                    r"\[(?P<tag>(?P<plan>[0-9]{3,})(?:\.[1-9][0-9]*)?|Misc)\] (?P<text>\S.*)")
HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
LINK = re.compile(r"(?<!!)\[[^\]\n]+\]\(\s*(<[^>]+>|(?:[^\s()]|\([^()]*\))+)"
                  r"""(?:\s+["'][^"']*["'])?\s*\)""")
LINK_DEFINITION = re.compile(r"^ {0,3}\[[^\]]+\]:\s*(<[^>]+>|\S+)")
CODE = re.compile(r"`([^`]+)`")
REVISION = re.compile(r"^(?:git\s+)?(?:revision|commit|sha)\s*:\s*`?([0-9a-f]{7,64})`?\s*$", re.I)
DAY = re.compile(r"(?<!\d)\d{4}-\d{1,2}-\d{1,2}(?!\d)")
RELEASE = re.compile(r"^(?:P[0-9]+\s+)?Release\s*(?:[—–:-]|$)", re.I)
SUPERSESSION = re.compile(r"^\s*(?:[-*]\s+)?Superseded(?: for .+?)? by(?:\s*:|\s+)", re.I)
ABSENT = {"", "-", "—", "n/a", "none", "unknown", "pending", "missing", "tbd"}


@dataclass(frozen=True)
class Finding:
    level: str
    path: Path
    line: int
    message: str


@dataclass(frozen=True)
class Record:
    line: int
    day: str
    tag: str
    plan: str | None
    text: str


def markdown_lines(text):
    fence = None
    for line_no, line in enumerate(text.splitlines(), 1):
        delimiter = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if delimiter:
            marker, tail = delimiter.groups()
            if fence is None:
                fence = marker
            elif marker.startswith(fence) and not tail.strip():
                fence = None
        elif fence is None:
            yield line_no, line


def open_lines(text):
    opened = False
    for line_no, line in markdown_lines(text):
        heading = HEADING.fullmatch(line)
        if heading and len(heading[1]) <= 2:
            opened = heading[1] == "##" and heading[2] == "Open"
        if opened:
            yield line_no, line


def valid_date(text):
    try:
        return date.fromisoformat(text).isoformat() == text
    except ValueError:
        return False


def link_targets(line):
    visible = CODE.sub("code", line)
    yield from (match[1].strip("<>") for match in LINK.finditer(visible))
    definition = LINK_DEFINITION.match(visible)
    if definition:
        yield definition[1].strip("<>")


def slug(title):
    title = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", title).lower()
    return re.sub(r"[^\w\- ]", "", title).strip().replace(" ", "-")


def anchors(text):
    used = set()
    for _, line in markdown_lines(text):
        if heading := HEADING.fullmatch(line):
            base = slug(heading[2])
            key = base
            suffix = 1
            while key in used:
                key = f"{base}-{suffix}"
                suffix += 1
            used.add(key)
        used.update(re.findall(r"""<(?:a|h[1-6])\b[^>]*\b(?:id|name)=["']([^"']+)["']""", line))
    return used


def table_cells(line):
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def table_rows(lines):
    headers = None
    previous = None
    for line_no, line in lines:
        if not line.lstrip().startswith("|"):
            headers = previous = None
            continue
        cells = table_cells(line)
        if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells) and previous:
            headers = previous
        elif headers is not None:
            yield line_no, dict(zip(headers, cells))
        previous = [re.sub(r"[^a-z0-9]+", " ", cell.lower()).strip() for cell in cells]


def field(row, *names):
    for name in names:
        if name in row:
            value = row[name].strip().strip("`").strip()
            if value.lower() not in ABSENT:
                return value
    return ""


def estimate(text):
    # Doctor uses one estimated token for every four decoded characters.
    return (len(text) + 3) // 4


class Audit:
    def __init__(self, root):
        self.root = root.resolve()
        self.memory = self.root / ".agent"
        self.findings = []
        self.documents = {}

    def report(self, level, path, line, message):
        relative = path.relative_to(self.root) if path.is_relative_to(self.root) else path
        self.findings.append(Finding(level, relative, line, message))

    def read(self, path):
        if path not in self.documents:
            try:
                self.documents[path] = path.read_text(encoding="utf-8-sig")
            except FileNotFoundError:
                self.documents[path] = None
            except (OSError, UnicodeError) as error:
                self.report("WARN", path, 1, f"Cannot read local evidence: {error}")
                self.documents[path] = None
        return self.documents[path]

    @cached_property
    def plans(self):
        plans = defaultdict(list)
        for folder in PLAN_FOLDERS:
            for path in sorted((self.memory / "plans" / folder).glob("*.md")):
                match = PLAN_NAME.fullmatch(path.name)
                if match and path.is_file():
                    plans[match[1]].append((folder or "legacy", path))
        return plans

    def records(self, name):
        path = self.memory / name
        text = self.read(path)
        if text is None:
            return []
        is_todo = name == "todo.md"
        prefix = "- [ ] " if is_todo else "- "
        lines = open_lines(text) if is_todo else markdown_lines(text)
        records = []
        for line_no, line in lines:
            if not line.startswith(prefix.rstrip()):
                continue
            match = RECORD.fullmatch(line.removeprefix(prefix))
            if not match or not valid_date(match["day"]):
                self.report("WARN", path, line_no, "Malformed date, tag or description")
                continue
            records.append(Record(line_no, match["day"], match["tag"], match["plan"], match["text"]))
        return records

    @cached_property
    def todo(self):
        return self.records("todo.md")

    @cached_property
    def done(self):
        return self.records("done.md")

    def check_plans(self):
        plan_root = self.memory / "plans"
        if not self.plans:
            self.report("INFO", plan_root, 1, "No numbered plans available")
        for number, matches in self.plans.items():
            if len(matches) > 1:
                for _, path in matches:
                    self.report("ERROR", path, 1, f"Duplicate plan number {number}")
        for name, records in (("todo.md", self.todo), ("done.md", self.done)):
            path = self.memory / name
            for item in records:
                if not item.plan:
                    continue
                matches = self.plans.get(item.plan, [])
                if not matches:
                    self.report("ERROR", path, item.line, f"Missing plan {item.plan} for [{item.tag}]")
                elif name == "todo.md" and len(matches) == 1 and matches[0][0] in {"done", "deprecated"}:
                    if not RELEASE.match(item.text):
                        self.report("WARN", path, item.line, f"Open item points to a {matches[0][0]} plan")
        if self.read(self.memory / "todo.md") is not None:
            opened = {item.plan for item in self.todo}
            for number, matches in self.plans.items():
                for folder, path in matches:
                    if folder == "active" and number not in opened:
                        self.report("INFO", path, 1, "Active plan has no Open tasks")
        if self.plans and not any(f.level == "ERROR" for f in self.findings):
            self.report("PASS", plan_root, 1, "Plan numbers and recorded numbered references resolve")

    def check_tasks(self):
        for name, records in (("todo.md", self.todo), ("done.md", self.done)):
            path = self.memory / name
            text = self.read(path)
            if text is None:
                level = "ERROR" if name == "todo.md" else "INFO"
                self.report(level, path, 1, "Task evidence unavailable")
                continue
            count = len(self.findings)
            if name == "todo.md":
                headings = [line for _, line in markdown_lines(text)
                            if (match := HEADING.fullmatch(line)) and match.groups() == ("##", "Open")]
                if len(headings) != 1:
                    self.report("ERROR", path, 1, "Expected one ## Open section")
            seen_ids = set()
            seen_entries = set()
            for item in records:
                entry = (item.day, item.tag, item.text)
                if name == "done.md" and entry in seen_entries:
                    self.report("WARN", path, item.line, "Exact duplicate done entry")
                elif "." in item.tag and item.tag in seen_ids:
                    self.report("WARN", path, item.line, f"Duplicate task ID {item.tag}")
                seen_entries.add(entry)
                seen_ids.add(item.tag)
            if count == len(self.findings) and not any(f.path == path.relative_to(self.root) for f in self.findings):
                self.report("PASS", path, 1, f"Checked {len(records)} task records")
        completed_ids = {item.tag for item in self.done if "." in item.tag}
        completed_text = {(item.tag, " ".join(item.text.split()).casefold()) for item in self.done}
        for item in self.todo:
            if RELEASE.match(item.text):
                continue
            if item.tag in completed_ids or (item.tag, " ".join(item.text.split()).casefold()) in completed_text:
                self.report("WARN", self.memory / "todo.md", item.line,
                            "Possible completed Open item. Review completion evidence")

    def local_target(self, source, destination):
        local, _, fragment = destination.partition("#")
        local = unquote(local.split("?", 1)[0])
        if not local:
            return source, unquote(fragment)
        path = Path(local)
        if not path.is_absolute():
            path = source.parent / path
        return path.resolve(), unquote(fragment)

    def link_problem(self, source, destination):
        if re.match(r"^(?:[a-z][a-z\d+.-]*:|//)", destination, re.I) and not re.match(r"^[a-z]:[/\\]", destination, re.I):
            return None
        path, fragment = self.local_target(source, destination)
        if not path.is_relative_to(self.root):
            return "Local link target outside project is unavailable"
        if not path.exists():
            return "Missing local link target"
        if fragment and path.suffix.lower() == ".md":
            text = self.read(path)
            if text is None or fragment not in anchors(text):
                return "Missing local Markdown anchor"
        return ""

    def check_links(self, required_only=False):
        sources = set(self.memory.glob("*.md"))
        sources.update(path for matches in self.plans.values() for _, path in matches)
        for source in sorted(sources):
            text = self.read(source)
            if text is None:
                continue
            count = broken = 0
            for line_no, line in markdown_lines(text):
                for target in link_targets(line):
                    problem = self.link_problem(source, target)
                    if problem is None:
                        continue
                    path = self.local_target(source, target)[0]
                    required = (path.name == "PRD.md"
                                or PLAN_NAME.fullmatch(path.name) and path.is_relative_to(self.memory / "plans")
                                or source.name == "PRD.md" and path == self.memory / "todo.md")
                    if required_only and not required:
                        continue
                    count += 1
                    if not problem:
                        continue
                    self.report("ERROR" if required else "WARN", source, line_no, f"{problem}: {target}")
                    broken += 1
            if count and not broken:
                self.report("PASS", source, 1, f"Verified {count} local links")

    def check_decisions(self):
        path = self.memory / "decisions.md"
        text = self.read(path)
        if text is None:
            self.report("INFO", path, 1, "Decision evidence unavailable")
            return
        headings = {}
        known = {}
        current = None
        for line_no, line in markdown_lines(text):
            heading = HEADING.fullmatch(line)
            if heading and heading[1] == "##":
                current = heading[2]
                title = DAY.sub("", heading[2], count=1).strip(" —-")
                headings[line_no] = title.casefold()
                for day in DAY.findall(heading[2]):
                    if not valid_date(day):
                        self.report("WARN", path, line_no, f"Malformed decision date {day}")
            if SUPERSESSION.match(line):
                target = next(link_targets(line), None)
                if target and current and target == f"#{slug(current)}":
                    self.report("WARN", path, line_no, "Supersession points to the same decision")
                elif target and self.link_problem(path, target) == "":
                    known[max(headings, default=0)] = target
                    self.report("INFO", path, line_no, f"Decision superseded by {target}")
                    self.report("PASS", path, line_no, "Supersession link resolves")
                else:
                    self.report("WARN", path, line_no, "Supersession target cannot be verified")
            elif re.match(r"^\s*(?:[-*]\s+)?Superseded\b", line, re.I):
                self.report("INFO", path, line_no, "Potentially superseded decision. Review the replacement pointer")
        latest = {}
        for line_no, title in sorted(headings.items(), reverse=True):
            if title in latest and line_no not in known:
                self.report("INFO", path, line_no, f"Potentially superseded by similar decision on line {latest[title]}")
            latest[title] = line_no

    @cache
    def git_blob(self, revision, path):
        relative = path.relative_to(self.root).as_posix()
        try:
            result = subprocess.run(
                ["git", "-C", str(self.root), "cat-file", "blob", f"{revision}:{relative}"],
                capture_output=True, check=False,
            )
            return result.stdout if result.returncode == 0 else None
        except OSError:
            return None

    def check_codemap(self):
        path = self.memory / "codemap.md"
        text = self.read(path)
        if text is None:
            self.report("INFO", path, 1, "Codemap evidence unavailable")
            return
        lines = list(markdown_lines(text))
        rows = {line_no: row for line_no, row in table_rows(lines)}
        revision = ""
        checked = 0
        for line_no, line in lines:
            if match := REVISION.fullmatch(line.strip()):
                revision = match[1]
                continue
            row = rows.get(line_no, {})
            pointer = field(row, "path", "file", "location")
            symbol = field(row, "symbol")
            source_line = field(row, "line", "lines")
            linked = next(link_targets(pointer), "")
            if not pointer and re.match(r"^\s*[-*]\s+", line):
                code = CODE.findall(line)
                linked = next(link_targets(line), "")
                if linked or (code and re.search(r"[/\\]|\.\w+(?::|$)", code[0])):
                    pointer = linked or code[0]
                    symbol = next(iter(code if linked else code[1:]), "")
            if not pointer:
                continue
            checked += 1
            pointer = linked or pointer
            inline_line = re.fullmatch(r"(.+?)(?::|#L)([0-9]+)(?:-L?[0-9]+)?", pointer)
            if inline_line:
                pointer, number = inline_line.groups()
                source_line = source_line or number
            base = path.parent if linked else self.root
            source = (base / unquote(pointer)).resolve()
            if not source.is_relative_to(self.root) or not source.is_file():
                self.report("WARN", path, line_no, f"Stale codemap path: {pointer}")
                continue
            content = self.read(source)
            if content is None:
                self.report("WARN", path, line_no, f"Codemap source evidence unavailable: {pointer}")
                continue
            source_lines = content.splitlines()
            clean_location = True
            number = re.fullmatch(r"([0-9]+)(?:-[0-9]+)?", source_line)
            line_index = int(number[1]) - 1 if number else None
            if source_line and (line_index is None or not 0 <= line_index < len(source_lines)):
                self.report("WARN", path, line_no, f"Stale codemap line: {source_line} in {pointer}")
                clean_location = False
            if symbol:
                pattern = re.compile(rf"(?<!\w){re.escape(symbol.rsplit('.', 1)[-1])}(?!\w)")
                if not pattern.search(content):
                    self.report("WARN", path, line_no, f"Stale codemap symbol: {symbol} in {pointer}")
                    clean_location = False
                elif line_index is not None and clean_location and not pattern.search(source_lines[line_index]):
                    self.report("WARN", path, line_no, f"Codemap symbol moved from line {source_line}: {symbol}")
                    clean_location = False
            if clean_location:
                self.report("PASS", path, line_no, f"Codemap location resolves: {pointer}")
            recorded = field(row, "revision", "git revision", "commit", "sha") or revision
            blob = self.git_blob(recorded, source) if re.fullmatch(r"[0-9a-f]{7,64}", recorded) else None
            if blob is None:
                self.report("INFO", path, line_no, f"Recorded Git baseline unavailable for {pointer}")
            elif blob.decode("utf-8-sig", errors="replace").replace("\r\n", "\n") != content:
                self.report("WARN", path, line_no, f"File changed since recorded revision {recorded}: {pointer}. Review pointer")
            else:
                self.report("PASS", path, line_no, f"Source matches recorded revision {recorded}")
        if not checked:
            self.report("INFO", path, 1, "No codemap pointers found")

    def check_metrics(self):
        path = self.memory / "metrics.md"
        text = self.read(path)
        if text is None:
            self.report("INFO", path, 1, "Metric baseline evidence unavailable")
            return
        lines = list(markdown_lines(text))
        dates = [(line_no, day) for line_no, line in lines if not line.lstrip().startswith("|")
                 for day in DAY.findall(line)]
        for line_no, day in dates:
            if not valid_date(day):
                self.report("WARN", path, line_no, f"Malformed baseline date {day}")
        rows = list(table_rows(lines))
        if not rows:
            self.report("WARN", path, 1, "No metric rows with local baseline evidence")
        for line_no, row in rows:
            day = field(row, "date", "baseline date")
            good_day = valid_date(day) if day else any(number < line_no and valid_date(value) for number, value in dates)
            dataset = field(row, "dataset", "eval", "eval file", "dataset eval", "dataset or eval file")
            model = field(row, "model version", "model")
            prompt = field(row, "prompt version", "prompt")
            metric = field(row, "metric", "metric name", "name")
            value = field(row, "value", "baseline", "metric value", "score")
            run = field(row, "run id", "run", "run url", "tracker run", "tracker run id",
                        "tracker", "tracker run reference", "run reference", "run id url", "run id or url")
            missing = [label for label, present in (
                ("baseline date", good_day), ("dataset or eval file", dataset),
                ("model version", model), ("prompt version", prompt),
                ("metric name", metric), ("numeric value", re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?(?:\s|%|$)", value)),
                ("tracker run ID or URL", self.valid_run(run)),
            ) if not present]
            target = next(link_targets(dataset), "")
            if not target and re.search(r"[/\\]|\.(?:jsonl?|csv|parquet|ya?ml|tsv|md)$", dataset, re.I):
                target = dataset
            if target:
                local = self.link_problem(path, target)
                if local:
                    project_relative = self.link_problem(self.root / "metrics.md", target)
                    if project_relative != "":
                        missing.append(f"local dataset file {target}")
            if missing:
                self.report("WARN", path, line_no, f"Missing or malformed metric evidence: {', '.join(missing)}")
            else:
                self.report("PASS", path, line_no, "Metric fields and local evidence verified")

    @staticmethod
    def valid_run(value):
        value = next(link_targets(value), value).strip("<>")
        if value.lower().startswith(("https://", "http://")):
            try:
                url = urlsplit(value)
                return bool(url.hostname and not re.search(r"\s", value)
                            and (url.path.strip("/") or url.query or url.fragment))
            except ValueError:
                return False
        return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", value) and value.lower() not in ABSENT)

    def check_budgets(self):
        for name, limit in (("context.md", 1500), ("todo.md", 30), ("status.md", 10),
                            ("decisions.md", 100), ("codemap.md", 100)):
            path = self.memory / name
            text = self.read(path)
            if text is None:
                level = "ERROR" if name == "context.md" else "INFO"
                message = "Required project context is unavailable" if level == "ERROR" else "Budget evidence unavailable"
                self.report(level, path, 1, message)
                continue
            if name == "context.md":
                count, unit = estimate(text), "estimated tokens"
            elif name == "todo.md":
                count, unit = sum(line.startswith("- [ ]") for _, line in open_lines(text)), "Open items"
            elif name == "decisions.md":
                count, unit = sum(line.startswith("## ") for _, line in markdown_lines(text)), "decisions"
            elif name == "codemap.md":
                lines = list(markdown_lines(text))
                count = sum(bool(field(row, "path", "file", "location")) for _, row in table_rows(lines))
                count += sum(bool(re.match(r"^\s*[-*]\s+", line) and (CODE.search(line) or list(link_targets(line))))
                             for _, line in lines)
                unit = "codemap entries"
            else:
                count, unit = len(text.splitlines()), "status lines"
            level = "WARN" if count > limit else "PASS"
            self.report(level, path, 1, f"{count} {unit} (limit {limit})")

    def archive_candidates(self):
        for number, matches in self.plans.items():
            if len(matches) == 1 and matches[0][0] in {"done", "deprecated"}:
                self.report("INFO", matches[0][1], 1, f"Archive review candidate: historical plan {number}")
        path = self.memory / "done.md"
        if self.read(path) is not None:
            self.report("INFO", path, 1, "Retain the full completion log during ordinary work")

    def print_tokens(self, global_path):
        recurring = (
            ("global rules", global_path),
            ("project instructions", self.root / "AGENTS.md"),
            ("Claude wrapper", self.root / "CLAUDE.md"),
            ("context", self.memory / "context.md"),
            ("Open items", self.memory / "todo.md"),
        )
        print("Estimated tokens (characters divided by four)")
        total = 0
        for label, path in recurring:
            if path is None:
                print(f"  Startup {label}: skipped")
                continue
            text = self.read(path)
            if text is None:
                print(f"  Startup {label}: unavailable")
                continue
            if label == "Open items":
                text = "\n".join(line for _, line in open_lines(text))
            amount = estimate(text)
            total += amount
            print(f"  Startup {label}: ~{amount}")
        print(f"  Startup total for available inputs: ~{total}")
        optional = [self.memory / name for name in
                    ("PRD.md", "status.md", "done.md", "decisions.md", "codemap.md", "metrics.md")]
        optional.extend(path for matches in self.plans.values() for _, path in matches)
        reference = self.root / "docs/agent-rules-reference.md"
        if reference.is_file():
            optional.append(reference)
        elif global_path is not None:
            optional.append(global_path.with_name("agent-rules-reference.md"))
        print(f"  Optional memory available: ~{sum(estimate(self.read(path) or '') for path in optional)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    rules = parser.add_mutually_exclusive_group()
    rules.add_argument("--global-path", type=Path, help="Rules for --tokens (default ~/.agents/GLOBAL.md)")
    rules.add_argument("--no-global", action="store_true", help="Skip global rules for --tokens")
    parser.add_argument("--only", choices=(*SCOPES, "archive"))
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--tokens", action="store_true")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    audit = Audit(args.root)
    if args.only == "archive":
        audit.archive_candidates()
    else:
        for scope in (args.only,) if args.only else SCOPES:
            getattr(audit, f"check_{scope}")()
        if args.only == "plans":
            audit.check_links(required_only=True)
    if args.tokens:
        selected = args.global_path or Path.home() / ".agents/GLOBAL.md"
        audit.print_tokens(None if args.no_global else audit.root / selected.expanduser())
    counts = Counter(finding.level for finding in audit.findings)
    print("Memory audit | " + " | ".join(f"{level} {counts[level]}" for level in SEVERITIES))
    findings = sorted(audit.findings, key=lambda f: (SEVERITIES.index(f.level), str(f.path), f.line, f.message))
    if not args.verbose:
        findings = [finding for finding in findings if finding.level in {"ERROR", "WARN"}][:10]
    for finding in findings:
        print(f"{finding.level} {finding.path.as_posix()}:{finding.line} {finding.message}")
    hidden = counts["ERROR"] + counts["WARN"] - len(findings)
    if not args.verbose and hidden > 0:
        print(f"{hidden} more errors or warnings. Use --verbose to see all findings.")
    return int(counts["ERROR"] > 0)


if __name__ == "__main__":
    sys.exit(main())
