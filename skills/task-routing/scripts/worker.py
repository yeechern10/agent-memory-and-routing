"""Start, watch and stop direct-mode workers. Every command prints one JSON line.

Runs live in ~/.agents/routing/runs/<project-key>/<run-id>/, outside the project.
A detached supervisor (the hidden _supervise command) runs the CLI, enforces the
time limit and writes the final status.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl

sys.path.insert(0, str(Path(__file__).resolve().parent))
from routing_config import Store, atomic_write, name, read, write  # noqa: E402

WORKER_ENV = ("ORCA_DISPATCH_ID", "ORCA_TASK_ID", "AGENT_ROUTING_WORKER")
COMMANDS = {"claude": "claude", "codex": "codex", "antigravity": "agy", "agy": "agy"}
READ_ONLY = ("reader", "examiner", "memory-auditor")
WRITE = ("writer", "fixer", "escalated-fixer")
GIT_READ = ("git diff", "git log", "git status")
GIT_WRITE = ("git diff", "git status")
DEFAULT_TIMEOUT = 1800
DEFAULT_CAPACITY = 3
MAX_WAIT = 600
STARTING = 30   # seconds a new run may go without a supervisor lock
BEAT = 2        # seconds between heartbeats
KEEP_DAYS = 7   # finished runs older than this are removed on start
WINDOWS = os.name == "nt"
FINAL = ("done", "failed", "timeout", "stopped")
BUSY = ("running", "lost", "unknown")  # these still hold a capacity slot until the CLI is known to be gone
ERROR_LIMIT = 300
GIT = shutil.which("git") or "git"


def out(data, code=0):
    print(json.dumps(data, separators=(",", ":")))
    sys.stdout.flush()
    return code


def fail(message, **extra):
    return out({"error": message, **extra}, 1)


def worker_marker():
    return any(os.getenv(key) for key in WORKER_ENV)


def project_root():
    try:
        top = subprocess.run([GIT, "rev-parse", "--show-toplevel"], capture_output=True, check=True, timeout=30)
        return Path(top.stdout.decode("utf-8", errors="replace").strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        return Path.cwd().resolve()


def runs_base(root):
    key = hashlib.sha256(str(root).encode("utf-8", errors="replace")).hexdigest()[:12]
    return Path.home() / ".agents/routing/runs" / key


def read_status(run):
    for _ in range(20):
        try:
            return read(run / "status.json")
        except (ValueError, OSError):
            time.sleep(0.05)
    return {}


def save_status(run, data):
    for attempt in range(20):
        try:
            return write(run / "status.json", data)
        except OSError:
            if attempt == 19:
                raise
            time.sleep(0.05)


def lock_file(fd, wait=0.0):
    """Takes an OS-owned lock on byte 0. The OS drops it when the holder dies."""
    end = time.time() + wait
    while True:
        try:
            os.lseek(fd, 0, 0)
            if WINDOWS:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            if time.time() >= end:
                return False
            time.sleep(0.05)


def unlock_file(fd):
    os.lseek(fd, 0, 0)
    if WINDOWS:
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


def open_lock(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT)
    if os.fstat(fd).st_size == 0:
        os.write(fd, b"\0")
    return fd


def supervisor_alive(run):
    """True while the supervisor holds its lock. A held lock means alive, however slow."""
    path = run / "supervisor.lock"
    if not path.exists():
        return False
    fd = open_lock(path)
    try:
        if lock_file(fd):
            unlock_file(fd)
            return False
        return True
    finally:
        os.close(fd)


def _kernel():
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    return kernel


def win_process(pid, marker=None, *, terminate=False):
    """Return (state, creation time). Only a verified absence releases a slot."""
    import ctypes
    from ctypes import wintypes
    kernel = _kernel()
    access = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
    if terminate:
        access |= 0x0001 | 0x00100000  # PROCESS_TERMINATE | SYNCHRONIZE
    handle = kernel.OpenProcess(access, False, int(pid))
    if not handle:
        return ("gone" if ctypes.get_last_error() == 87 else "unknown"), None
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            return "unknown", None
        if code.value != 259:  # STILL_ACTIVE
            return "gone", None
        created, spare = wintypes.FILETIME(), wintypes.FILETIME()
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(spare),
                                      ctypes.byref(spare), ctypes.byref(spare)):
            return "unknown", None
        stamp = (created.dwHighDateTime << 32) | created.dwLowDateTime
        if marker is None:
            return "unknown", stamp
        if stamp != marker:
            return "gone", stamp
        if not terminate:
            return "lost", stamp
        # Keep the same process handle open through termination and confirmation.
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return "unknown", stamp
        return ("killed" if kernel.WaitForSingleObject(handle, 15000) == 0 else "unknown"), stamp
    finally:
        kernel.CloseHandle(handle)


def identity(pid):
    return win_process(pid)[1] if WINDOWS and pid else None


def contain():
    """Windows: put this supervisor in a job that kills its whole tree when the supervisor dies.

    Returns the job handle, which must stay open, or None when containment is not guaranteed.
    """
    if not WINDOWS:
        return None
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Counters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("a", "b", "c", "d", "e", "f")]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", Counters), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel = _kernel()
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        return None
    info = Extended()
    info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        return None
    if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
        return None
    return job


def die_with_parent():
    """Linux: the child gets SIGKILL when the supervisor dies. Covers the child only, not its descendants."""
    try:
        import ctypes
        ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


def current(run):
    """Status with liveness applied. Liveness is the supervisor's OS lock, never a PID signal.

    Keep capacity while the CLI or its descendants might survive.
    """
    data = read_status(run)
    if data.get("state") != "running":
        return data
    if supervisor_alive(run):
        return data
    data = read_status(run)  # the supervisor writes the final status before it drops the lock
    if data.get("state") != "running":
        return data
    if not data.get("supervisor") and time.time() - data.get("started", 0) < STARTING:
        return data
    child, marker = data.get("child"), data.get("child_identity")
    if child:
        # On POSIX even a dead group leader says nothing about surviving descendants.
        state = win_process(child, marker)[0] if WINDOWS else "lost"
        if state != "gone":
            return {**data, "state": state}
    elif data.get("spawning") and not data.get("contained"):
        return {**data, "state": "unknown"}  # it may have spawned a child that was never recorded
    data = {**data, "state": "failed", "finished": time.time(), "error": "supervisor lost"}
    save_status(run, data)
    return data


def unverified_tree(data):
    # A root process handle cannot establish that uncontained descendants exited.
    return (WINDOWS and data.get("contained") is False and data.get("child") is not None
            and not data.get("forgotten"))


def holds_slot(data):
    return data.get("state") in BUSY or unverified_tree(data)


def report(run, data):
    end = data.get("finished") or time.time()
    return {"run": run.name, "state": data.get("state"), "elapsed": round(end - data.get("started", end), 1),
            "exit_code": data.get("exit_code"), "agent": data.get("agent"), "role": data.get("role"),
            "model": data.get("model"), "effective_model": data.get("effective_model"),
            **({"error": data["error"]} if data.get("error") else {}),
            **({"tree": "unverified"} if unverified_tree(data) else {}),
            **({"pid": data.get("child"), "supervisor": data.get("supervisor")}
               if data.get("state") in ("lost", "unknown") or unverified_tree(data) else {})}


def all_runs(base):
    return sorted(p for p in base.iterdir() if p.is_dir() and (p / "status.json").exists()) if base.is_dir() else []


def running(base):
    return [p for p in all_runs(base) if holds_slot(current(p))]


def capacity(cli, root):
    try:
        store = Store(cli, Path.home(), root)
        status = store.status()
        key = status["project"] or status["default"]
        return int(store.preset(key)["max_parallel_workers"]) if key else DEFAULT_CAPACITY
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        return DEFAULT_CAPACITY


def prune(base):
    cutoff = time.time() - KEEP_DAYS * 86400
    for run in all_runs(base):
        data = read_status(run)
        if data.get("state") in FINAL and not holds_slot(data) and data.get("finished", time.time()) < cutoff:
            shutil.rmtree(run, ignore_errors=True)


class Lock:
    """Keeps the capacity check and the run creation together. The file is never deleted."""

    def __init__(self, base):
        base.mkdir(parents=True, exist_ok=True)
        self.path = base / ".start.lock"

    def __enter__(self):
        self.fd = open_lock(self.path)
        if not lock_file(self.fd, 15):
            os.close(self.fd)
            raise ValueError("Another start holds the lock")
        return self

    def __exit__(self, *_):
        unlock_file(self.fd)
        os.close(self.fd)


def uv_dir(variable, command):
    if directory := os.getenv(variable):
        return directory
    if uv := shutil.which("uv"):
        try:
            return subprocess.run([uv, command, "dir"], capture_output=True, check=True,
                                  encoding="utf-8", timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError, UnicodeError):
            pass
    return None


def build_command(agent, role, model, effort, allow, run, prompt):
    """Returns (arguments after the executable, whether the prompt goes through stdin)."""
    if role in READ_ONLY:
        readonly = True
    elif role in WRITE:
        readonly = False
    else:
        raise ValueError(f"Unknown role {role}")
    agent = COMMANDS.get(agent)
    if agent is None:
        raise ValueError("Direct mode supports claude, codex and antigravity only")
    if agent == "agy" and readonly:
        raise ValueError("Antigravity read-only is unverified. Use the next fallback route")
    for command in allow:
        if not command.strip() or any(c in command for c in "()\r\n"):
            raise ValueError(f"Cannot allow command {command!r}")
        if readonly and agent == "claude":
            raise ValueError("A Claude read-only role runs no commands. Run the check yourself")
    if agent == "claude":
        mode = "dontAsk" if readonly else "acceptEdits"
        arguments = ["-p", "--model", model, "--effort", effort, "--output-format", "json",
                     "--no-session-persistence", "--permission-mode", mode]
        if readonly:
            arguments += ["--add-dir", str(run), "--tools", "Read,Grep,Glob", "--strict-mcp-config",
                          "--disallowedTools", "Edit,Write,NotebookEdit,Bash"]
        else:
            tools = [f"Bash({g}:*)" for g in GIT_WRITE] + [f"Bash({c.strip()}:*)" for c in allow]
            arguments += ["--allowedTools", *tools]
        stdin = True
    elif agent == "codex":
        # The read-only sandbox (verified) also confines commands, so --allow does not apply to codex.
        arguments = ["exec", "-m", model, "-c", f"model_reasoning_effort={effort}",
                     "-s", "read-only" if readonly else "workspace-write"]
        if not readonly:
            for variable, command in (("UV_CACHE_DIR", "cache"), ("UV_PYTHON_INSTALL_DIR", "python")):
                directory = uv_dir(variable, command)
                if directory and Path(directory).is_dir():
                    arguments += ["--add-dir", directory]
        arguments += ["--json", "-o", str(run / "result.md"), "-"]
        stdin = True
    else:
        # The prompt is a short instruction to read the file. Flags first: Go flag parsing stops at the first non-flag.
        arguments = ["--model", model, "--effort", effort, "--mode", "plan" if readonly else "accept-edits",
                     "--output-format", "json"]
        arguments += ["-p", f"Read the file {prompt} and follow the instructions in it. Reply with the final answer only."]
        stdin = False
    for argument in arguments:
        lowered = argument.lower()
        if "danger" in lowered or "bypass" in lowered or "approve-for" in lowered:
            raise ValueError("Refusing an option that skips permission checks")
    return arguments, stdin


def save_changes(root, run):
    """Saves what the examiner reviews, so a read-only worker needs no git access."""
    def git(*arguments):
        return subprocess.run([GIT, "-C", str(root), *arguments], capture_output=True, timeout=60)
    status = git("status", "--short").stdout.decode("utf-8", errors="replace")
    diff = git("diff", "HEAD")
    if diff.returncode:
        diff = git("diff")
    text = ("# git status --short (untracked files appear only here; read them directly)\n" + status +
            "\n# git diff\n" + diff.stdout.decode("utf-8", errors="replace"))
    (run / "changes.diff").write_text(text, encoding="utf-8")


def spawn_detached(arguments, root):
    options = {"cwd": root, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
               "stderr": subprocess.DEVNULL, "close_fds": True}
    if WINDOWS:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        try:
            return subprocess.Popen(arguments, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
        except OSError:
            return subprocess.Popen(arguments, creationflags=flags, **options)
    return subprocess.Popen(arguments, start_new_session=True, **options)


def start(args):
    if worker_marker() or args.as_role != "coordinator":
        return fail("Only a confirmed top-level coordinator can start workers")
    try:
        name(args.cli)
        timeout = int(args.timeout)
        if timeout < 1:
            raise ValueError("Timeout must be positive")
        root = project_root()
        prompt_source = Path(args.prompt_file)
        if not prompt_source.is_file():
            raise ValueError("Missing prompt file")
        executable = COMMANDS.get(args.agent)
        arguments_probe = build_command(args.agent, args.role, args.model, args.effort, args.allow or [], Path("."), "x")
        del arguments_probe
        path = shutil.which(executable) if executable else None
        if not path:
            return fail(f"{executable or args.agent} was not found on PATH")
        base = runs_base(root)
        if root in base.resolve().parents or base.resolve() == root:
            raise ValueError("The run folder must be outside the project")
        with Lock(base):
            prune(base)
            limit = capacity(args.cli, root)
            active = len(running(base))
            if active >= limit:
                return fail(f"At capacity: {active} of {limit} workers are running", running=active, capacity=limit)
            run = base / (time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2))
            run.mkdir(parents=True)
            prompt = run / "prompt.md"
            prompt.write_bytes(prompt_source.read_bytes())
            if args.role == "examiner":
                save_changes(root, run)
                with open(prompt, "a", encoding="utf-8") as file:
                    file.write(f"\n\nThe changes under review (git status and git diff) are saved in {run / 'changes.diff'}. "
                               "Read that file. You cannot run git.\n")
            (run / "output.log").touch()
            (run / "result.md").touch()
            arguments, stdin = build_command(args.agent, args.role, args.model, args.effort, args.allow or [], run, prompt)
            now = time.time()
            save_status(run, {
                "state": "running", "agent": args.agent, "role": args.role, "model": args.model,
                "effort": args.effort, "effective_model": None, "started": now, "heartbeat": now,
                "finished": None, "exit_code": None, "timeout": timeout, "root": str(root),
                "command": [path, *arguments], "stdin": stdin, "supervisor": None, "child": None,
                "child_identity": None,
            })
            try:
                supervisor = spawn_detached([sys.executable, "-B", str(Path(__file__).resolve()), "_supervise", str(run)], root)
            except OSError as error:
                save_status(run, {**read_status(run), "state": "failed", "finished": time.time(), "error": str(error)})
                return fail(f"Could not start the supervisor: {error}", run=run.name)
            end = time.time() + 15
            while not read_status(run).get("supervisor") and time.time() < end:
                time.sleep(0.05)
            if not read_status(run).get("supervisor"):
                supervisor.terminate()
                save_status(run, {**read_status(run), "state": "failed", "finished": time.time(),
                                  "error": "The supervisor did not start"})
                return fail("The supervisor did not start", run=run.name)
        return out({"run": run.name, "state": "running", "dir": str(run), "supervisor": supervisor.pid})
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        return fail(str(error))


def kill_tree(pid):
    if WINDOWS:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=30)
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    time.sleep(1)
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def models_in(value, found):
    if isinstance(value, dict):
        if isinstance(value.get("modelUsage"), dict):
            found.extend(value["modelUsage"])
        if isinstance(value.get("model"), str):
            found.append(value["model"])
        for item in value.values():
            models_in(item, found)
    elif isinstance(value, list):
        for item in value:
            models_in(item, found)


def json_objects(text):
    """Every JSON object in a log, even when stderr lines are mixed in."""
    decoder, start, found = json.JSONDecoder(), re.compile(r"[\[{]"), []
    position = 0
    while True:
        match = start.search(text, position)
        if not match:
            return found
        try:
            item, position = decoder.raw_decode(text, match.start())
        except ValueError:
            position = match.start() + 1
            continue
        found.extend(item if isinstance(item, list) else [item])


def one_line(message):
    message = " ".join(str(message).split())
    return message[:ERROR_LIMIT - 3] + "..." if len(message) > ERROR_LIMIT else message


def text_error(text):
    """A one-line error from stderr-style lines in the log, or None."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("AGY_ERROR:"):
            return one_line(line[len("AGY_ERROR:"):])
    for line in reversed(lines):
        if not line.startswith(("{", "[", "}", "]", '"')) and re.search("[A-Za-z]{3}", line):
            return one_line(line)
    return None


def parse_log(agent, text):
    """Returns (answer or None, effective model or None, failed flag, one-line error or None)."""
    objects = [o for o in json_objects(text) if isinstance(o, dict)]
    found = []
    models_in(objects, found)
    model = ",".join(dict.fromkeys(found)) or None
    answer, failed, message, fallback = None, False, None, None
    for item in objects:
        if item.get("type") == "result" or "result" in item:
            if isinstance(item.get("result"), str):
                answer = item["result"]
        for key in ("response", "text", "output"):
            if isinstance(item.get(key), str) and item[key] and not answer:
                answer = item[key]
        nested = item.get("item")
        if isinstance(nested, dict) and nested.get("type") == "agent_message" and isinstance(nested.get("text"), str):
            answer = nested["text"]
        detail = item.get("error")
        detail = detail.get("message") if isinstance(detail, dict) else detail
        if not isinstance(detail, str) or not detail.strip():
            detail = item.get("message") if item.get("type") in ("error", "turn.failed") else None
        flagged = (item.get("is_error") is True or str(item.get("status", "")).upper() == "ERROR"
                   or item.get("finished_reason") == "error" or item.get("type") == "turn.failed")
        if flagged:
            failed = True
            if not isinstance(detail, str) or not detail.strip():
                detail = item.get("result") if item.get("is_error") is True else None
            message = detail if isinstance(detail, str) and detail.strip() else message
        elif isinstance(detail, str) and detail.strip():
            fallback = detail  # for example a retry notice: only used if the run fails anyway
    error = one_line(message or fallback) if (message or fallback) else None
    return answer, model, failed, error


def supervise(args):
    run = Path(args.run)
    held = open_lock(run / "supervisor.lock")
    if not lock_file(held, 5):
        return 1
    job = contain()  # kept open for the life of this process
    data = read_status(run)
    started = time.monotonic()
    data.update(supervisor=os.getpid(), heartbeat=time.time(), contained=job is not None, spawning=True)
    save_status(run, data)  # recorded before spawning, so a death in between is visible
    final, code, child = "failed", None, None
    log = open(run / "output.log", "wb")
    stdin = open(run / "prompt.md", "rb") if data["stdin"] else subprocess.DEVNULL
    environment = {**os.environ, "AGENT_ROUTING_WORKER": "1"}
    options = {"cwd": data["root"], "stdin": stdin, "stdout": log, "stderr": subprocess.STDOUT, "env": environment}
    try:
        if WINDOWS:
            options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        else:
            options["start_new_session"] = True
            if sys.platform.startswith("linux"):
                options["preexec_fn"] = die_with_parent
        child = subprocess.Popen(data["command"], **options)
    except OSError as error:
        data.update(error=one_line(error), spawning=False)
    if child is not None:
        data.update(child=child.pid, child_identity=identity(child.pid), spawning=False)
        save_status(run, data)
        last = 0
        ending = None
        while True:
            code = child.poll()
            if code is not None:
                final = ending or ("done" if code == 0 else "failed")
                break
            if ending is None and (run / "stop.requested").exists():
                ending = "stopped"
            elif ending is None and time.monotonic() - started > data["timeout"]:
                ending = "timeout"
            if ending:
                # This handle is ours, so the PID cannot be a recycled one. Retry until the exit is confirmed.
                if WINDOWS and job is None:
                    child.kill()  # only the root is ours to terminate
                else:
                    kill_tree(child.pid)
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
                continue
            if time.monotonic() - last >= BEAT:
                last = time.monotonic()
                data["heartbeat"] = time.time()
                save_status(run, data)
            time.sleep(0.1)
    log.close()
    if stdin is not subprocess.DEVNULL:
        stdin.close()
    text = (run / "output.log").read_bytes().decode("utf-8", errors="replace")
    answer, model, failed, error = parse_log(data["agent"], text)
    if answer and not (run / "result.md").read_text(encoding="utf-8", errors="replace").strip():
        atomic_write(run / "result.md", answer.encode())
    if final == "done" and failed:
        final = "failed"
    if final == "failed" and not data.get("error"):
        data["error"] = error or text_error(text) or "The CLI failed"
    elif final == "timeout":
        data["error"] = "The time limit was reached"
    data.update(state=final, exit_code=code, finished=time.time(), effective_model=model, heartbeat=time.time())
    save_status(run, data)  # written before the lock drops at exit
    return 0


def find(args):
    run = runs_base(project_root()) / args.run
    if not (run / "status.json").is_file() or run.name != args.run:
        return None
    return run


def status(args):
    base = runs_base(project_root())
    if args.count:
        return out({"running": len(running(base))})
    if args.run:
        run = find(args)
        return out(report(run, current(run))) if run else fail("Unknown run")
    return out({"runs": [report(p, current(p)) for p in all_runs(base)]})


def wait(args):
    run = find(args)
    if not run:
        return fail("Unknown run")
    end = time.monotonic() + max(0, min(args.timeout, MAX_WAIT))
    while True:
        data = current(run)
        if data.get("state") in FINAL or time.monotonic() >= end:
            return out({**report(run, data), "finished": data.get("state") in FINAL})
        time.sleep(0.2)


def result(args):
    run = find(args)
    if not run:
        return fail("Unknown run")
    data = current(run)
    answer = {**report(run, data)}
    if data.get("state") in BUSY:
        return out({**answer, "result": None})
    answer["result"] = (run / "result.md").read_text(encoding="utf-8", errors="replace")
    if data.get("state") != "done":
        answer["log"] = str(run / "output.log")
        if data.get("error"):
            answer["error"] = data["error"]
    return out(answer)


def stop(args):
    run = find(args)
    if not run:
        return fail("Unknown run")
    data = current(run)
    if not holds_slot(data):
        return out(report(run, data))
    if data["state"] == "running":
        # The supervisor owns the child and ends its tree. Nobody here signals a PID.
        (run / "stop.requested").write_text("stop")
        end = time.monotonic() + 90
        while time.monotonic() < end:
            data = current(run)
            if data.get("state") != "running":
                break
            time.sleep(0.1)
    if data.get("state") != "running" and holds_slot(data):
        pid, marker = data.get("child"), data.get("child_identity")
        outcome = "unsupported"
        if WINDOWS and data.get("contained") and not args.forget and data["state"] == "lost":
            outcome, _ = win_process(pid, marker, terminate=True)
            data["state"] = outcome
        if outcome in ("killed", "gone"):
            data = {**read_status(run), "state": "stopped", "finished": time.time()}
        elif args.forget:
            if data["state"] not in FINAL:
                data.update(state="failed", finished=time.time(),
                            error="Forgotten on the coordinator's word that the process is gone")
            data["forgotten"] = True
        else:
            message = ("Cannot end it safely. After the user confirms the entire worker tree is gone, "
                       f"run stop {run.name} --forget")
            return out({**report(run, data), "error": message}, 1)
        save_status(run, data)
    shown = report(run, data)
    if holds_slot(data):
        return out({**shown, "error": "Termination was not confirmed"}, 1)
    return out(shown)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    s = commands.add_parser("start")
    s.add_argument("--cli", required=True)
    s.add_argument("--as-role", required=True)
    s.add_argument("--role", required=True)
    s.add_argument("--agent", required=True)
    s.add_argument("--model", required=True)
    s.add_argument("--effort", required=True)
    s.add_argument("--prompt-file", required=True)
    s.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    s.add_argument("--allow", action="append")
    s.set_defaults(function=start)
    t = commands.add_parser("status")
    t.add_argument("run", nargs="?")
    t.add_argument("--count", action="store_true")
    t.set_defaults(function=status)
    w = commands.add_parser("wait")
    w.add_argument("run")
    w.add_argument("--timeout", type=int, default=MAX_WAIT)
    w.set_defaults(function=wait)
    r = commands.add_parser("result")
    r.add_argument("run")
    r.set_defaults(function=result)
    k = commands.add_parser("stop")
    k.add_argument("run")
    k.add_argument("--forget", action="store_true", help="free a slot after the user confirms the worker tree is gone")
    k.set_defaults(function=stop)
    h = commands.add_parser("_supervise")
    h.add_argument("run")
    h.set_defaults(function=supervise)
    args = parser.parse_args(argv)
    return args.function(args)


if __name__ == "__main__":
    sys.exit(main())
