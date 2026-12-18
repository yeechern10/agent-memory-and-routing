"""Offline checks for the direct-mode worker script. Pass a skills directory optionally.

Fake claude, codex and agy executables sit on a temporary PATH with a temporary home.
No real CLI or Orca is ever started.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SKILLS = Path(__file__).resolve().parents[1] / "skills"
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
    SKILLS = Path(sys.argv.pop(1)).resolve()
ROUTING = SKILLS / "task-routing"
WORKER = ROUTING / "scripts/worker.py"
WINDOWS = os.name == "nt"
FORBIDDEN = ("bypassPermissions", "--dangerously", "danger-full-access", "--approve-for-me")

sys.path.insert(0, str(ROUTING / "scripts"))
import worker  # noqa: E402


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name) / "run"
        self.run_dir.mkdir()
        worker.save_status(self.run_dir, dict(state="running", supervisor=111, child=222,
                                              child_identity=123, contained=False))

    def stop(self, forget=False):
        with mock.patch.object(worker, "find", return_value=self.run_dir), mock.patch.object(
                worker, "out", side_effect=lambda data, code=0: (code, data)):
            return worker.stop(mock.Mock(forget=forget))

    @mock.patch.object(worker, "WINDOWS", False)
    def test_posix_lost_tree_requires_confirmation(self):
        with mock.patch.object(os, "killpg", create=True) as signal_group, mock.patch.object(
                worker, "win_process") as query:
            self.assertEqual(worker.running(self.run_dir.parent), [self.run_dir])
            code, data = self.stop()
            self.assertEqual((code, data["pid"], data["supervisor"]), (1, 222, 111))
            self.assertIn("--forget", data["error"])
            self.assertEqual(worker.running(self.run_dir.parent), [self.run_dir])
            self.assertEqual(self.stop(forget=True)[0], 0)
            self.assertEqual(worker.running(self.run_dir.parent), [])
            signal_group.assert_not_called()
            query.assert_not_called()

    @mock.patch.object(worker, "WINDOWS", True)
    @mock.patch("ctypes.get_last_error", create=True)
    @mock.patch.object(worker, "_kernel")
    def test_windows_unknown_queries_keep_capacity(self, kernel, last_error):
        api = kernel.return_value
        def active(handle, code):
            code._obj.value = 259
            return True

        for error in (5, 6):
            api.OpenProcess.return_value = 0
            last_error.return_value = error
            self.assertEqual(worker.current(self.run_dir)["state"], "unknown")
            self.assertEqual(worker.running(self.run_dir.parent), [self.run_dir])
            self.assertEqual(self.stop()[0], 1)
        api.OpenProcess.return_value = 1
        api.GetExitCodeProcess.return_value = False
        self.assertEqual(worker.current(self.run_dir)["state"], "unknown")
        api.GetExitCodeProcess.side_effect = active
        api.GetProcessTimes.return_value = False
        self.assertEqual(worker.current(self.run_dir)["state"], "unknown")
        self.assertEqual(worker.running(self.run_dir.parent), [self.run_dir])
        api.OpenProcess.return_value = 0
        last_error.return_value = 87
        self.assertEqual(worker.current(self.run_dir)["state"], "failed")

    @mock.patch.object(worker, "WINDOWS", True)
    def test_uncontained_finished_tree_keeps_result_and_slot(self):
        run = self.run_dir
        worker.save_status(run, {**worker.read_status(run), "state": "done", "finished": 1})
        (run / "result.md").write_text("answer")
        worker.prune(run.parent)
        self.assertEqual(worker.running(run.parent), [run])
        with mock.patch.object(worker, "find", return_value=run), mock.patch.object(
                worker, "out", side_effect=lambda data: data):
            result = worker.result(mock.Mock())
            self.assertEqual((result["state"], result["tree"], result["result"]), ("done", "unverified", "answer"))
            self.assertEqual(self.stop()[0], 1)
            self.assertEqual(worker.running(run.parent), [run])
            self.assertEqual(self.stop(forget=True)[0], 0)
            self.assertEqual(worker.running(run.parent), [])
            result = worker.result(mock.Mock())
            self.assertEqual((result["state"], result["result"]), ("done", "answer"))
            self.assertNotIn("tree", result)

    @mock.patch.object(worker, "WINDOWS", True)
    @mock.patch.object(worker, "win_process")
    def test_uncontained_lost_root_is_never_signalled(self, query):
        for state in ("lost", "gone"):
            query.return_value = (state, 123)
            code, data = self.stop()
            self.assertEqual((code, data["tree"]), (1, "unverified"))
            self.assertEqual(worker.running(self.run_dir.parent), [self.run_dir])
        self.assertFalse(any(call.kwargs.get("terminate") for call in query.call_args_list))
        self.assertEqual(self.stop(forget=True)[0], 0)
        self.assertEqual(worker.running(self.run_dir.parent), [])

    def test_codex_uv_discovery(self):
        def command(role):
            return worker.build_command("codex", role, "m", "high", [], self.run_dir, "x")[0]

        cache, python = self.run_dir / "uv cache", self.run_dir / "uv python"
        cache.mkdir()
        python.mkdir()
        with mock.patch.dict(os.environ, UV_CACHE_DIR="", UV_PYTHON_INSTALL_DIR=""), mock.patch.object(
                shutil, "which", return_value="uv") as which, mock.patch.object(subprocess, "run") as probe:
            probe.side_effect = lambda args, **kw: mock.Mock(stdout=str(cache if args[1] == "cache" else python) + "\n")
            for role in worker.WRITE:
                args = command(role)
                self.assertEqual([args[i+1] for i, arg in enumerate(args) if arg == "--add-dir"],
                                 [str(cache), str(python)])
            self.assertEqual([call.args[0] for call in probe.call_args_list[-2:]],
                             [["uv", "cache", "dir"], ["uv", "python", "dir"]])
            python.rmdir()
            self.assertEqual(command("writer").count("--add-dir"), 1)
            probe.side_effect = OSError()
            self.assertNotIn("--add-dir", command("writer"))
            which.return_value = None
            probe.reset_mock()
            self.assertNotIn("--add-dir", command("writer"))
            probe.assert_not_called()


FAKE = r'''
import json, os, subprocess, sys, time
name, argv = sys.argv[1], sys.argv[2:]
stdin = "" if name == "agy" else sys.stdin.read()
log = os.environ["FAKE_LOG"]
record = {"name": name, "argv": argv, "stdin": stdin, "cwd": os.getcwd(),
          "worker": os.environ.get("AGENT_ROUTING_WORKER"),
          "orca": [k for k in os.environ if k.startswith("ORCA_")]}
with open(os.path.join(log, "%s-%d-%d.json" % (name, time.time_ns(), os.getpid())), "w") as f:
    json.dump(record, f)
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "crash":
    print("boom", file=sys.stderr)
    sys.exit(3)
if mode == "error":
    if name == "agy":
        print(json.dumps({"conversation_id": "c1", "status": "ERROR", "response": "",
                          "error": "Individual quota reached. Try later.", "finished_reason": "error"}, indent=2))
        print("AGY_ERROR: quota", file=sys.stderr)
        sys.exit(0)
    if name == "claude":
        print(json.dumps({"type": "result", "is_error": True, "result": "Not logged in", "modelUsage": {}}))
        sys.exit(1)
    print(json.dumps({"type": "error", "message": "Reconnecting 1/5"}))
    print(json.dumps({"type": "turn.failed", "error": {"message": "quota exceeded"}}))
    sys.exit(1)
if mode in ("slow", "tree"):
    if mode == "tree":
        code = ("import time,sys\nwhile True:\n open(sys.argv[1],'w').write(str(time.time()))\n time.sleep(0.1)")
        subprocess.Popen([sys.executable, "-c", code, os.path.join(log, "grandchild")])
    time.sleep(60)
if name == "claude":
    print(json.dumps({"type": "result", "result": "claude answer", "is_error": False,
                      "modelUsage": {"claude-fake-1": {}}}))
elif name == "codex":
    if "-o" in argv:
        with open(argv[argv.index("-o") + 1], "w") as f:
            f.write("codex answer")
    print(json.dumps({"type": "turn.completed", "model": "codex-fake-1"}))
else:
    print(json.dumps({"response": "agy answer", "model": "agy-fake-1"}))
'''


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="worker-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.project = self.tmp / "project"
        self.bin = self.tmp / "bin"
        self.logs = self.tmp / "logs"
        for folder in (self.home, self.project, self.bin, self.logs):
            folder.mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        (self.bin / "fake.py").write_text(FAKE)
        for name in ("claude", "codex", "agy"):
            self.fake(name)
        git = str(Path(shutil.which("git")).parent)  # git is the only tool needed outside the fakes
        system = [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")] if WINDOWS else ["/usr/bin", "/bin"]
        self.path = os.pathsep.join([str(self.bin), git, *system])
        self.env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home), "PATH": self.path,
                    "FAKE_LOG": str(self.logs), "FAKE_MODE": "ok", "PYTHONDONTWRITEBYTECODE": "1"}
        for key in [k for k in self.env if k.startswith("ORCA_")] + ["AGENT_ROUTING_WORKER"]:
            self.env.pop(key, None)
        self.guard()
        self.prompt = self.tmp / "brief.txt"
        self.prompt.write_text("SECRET-PROMPT-TEXT\nDo the task.\n")
        self.addCleanup(self.stop_all)

    def guard(self, missing=()):
        """Fails if any CLI resolves outside the temporary directory, so no real CLI can start."""
        for name in ("claude", "codex", "agy"):
            found = shutil.which(name, path=self.path)
            if name in missing:
                self.assertIsNone(found, f"real {name} reachable: {found}")
            else:
                self.assertTrue(found and self.tmp in Path(found).resolve().parents, f"{name} resolves to {found}")

    def fake(self, name):
        script = self.bin / "fake.py"
        if WINDOWS:
            (self.bin / f"{name}.cmd").write_text(f'@"{sys.executable}" "{script}" {name} %*\r\n')
        else:
            target = self.bin / name
            target.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" {name} "$@"\n')
            target.chmod(0o755)

    def run_worker(self, *arguments, env=None, cwd=None, code=None):
        done = subprocess.run([sys.executable, "-B", str(WORKER), *arguments], cwd=cwd or self.project,
                              env={**self.env, **(env or {})}, capture_output=True, timeout=120)
        lines = done.stdout.decode().strip().splitlines()
        self.assertEqual(len(lines), 1, done.stdout + done.stderr)
        data = json.loads(lines[0])
        if code is not None:
            self.assertEqual(done.returncode, code, lines[0])
        return data

    def start(self, agent="claude", role="writer", mode="ok", cli="claude", **extra):
        arguments = ["start", "--cli", cli, "--as-role", "coordinator", "--role", role, "--agent", agent,
                     "--model", "m1", "--effort", "high", "--prompt-file", str(self.prompt)]
        for command in extra.get("allow", []):
            arguments += ["--allow", command]
        if "timeout" in extra:
            arguments += ["--timeout", str(extra["timeout"])]
        data = self.run_worker(*arguments, env={"FAKE_MODE": mode})
        if "dir" in data:
            command = json.loads((Path(data["dir"]) / "status.json").read_text())["command"][0]
            self.assertIn(self.tmp, Path(command).resolve().parents, command)
        return data

    def finish(self, run, wait=60):
        return self.run_worker("wait", run, "--timeout", str(wait))

    def stop_all(self):
        try:
            for item in self.run_worker("status")["runs"]:
                if item["state"] == "running":
                    self.run_worker("stop", item["run"])
        except Exception:
            pass

    def records(self, name=None):
        found = [json.loads(p.read_text()) for p in sorted(self.logs.glob("*.json"))]
        return [r for r in found if name in (None, r["name"])]

    def test_claude_lifecycle(self):
        started = self.start()
        self.assertEqual(started["state"], "running")
        run = started["run"]
        folder = Path(started["dir"])
        self.assertTrue(all((folder / f).exists() for f in ("prompt.md", "status.json", "output.log", "result.md")))
        self.assertNotIn(self.project, folder.parents)
        self.assertIn(self.home, folder.parents)
        self.assertIn("SECRET-PROMPT-TEXT", (folder / "prompt.md").read_text())
        done = self.finish(run)
        self.assertTrue(done["finished"])
        self.assertEqual((done["state"], done["exit_code"]), ("done", 0))
        status = self.run_worker("status", run)
        self.assertEqual(status["state"], "done")
        self.assertEqual(status["effective_model"], "claude-fake-1")
        self.assertEqual(status["model"], "m1")
        result = self.run_worker("result", run)
        self.assertEqual(result["result"], "claude answer")
        self.assertNotIn("log", result)
        [record] = self.records("claude")
        self.assertIn("SECRET-PROMPT-TEXT", record["stdin"])
        self.assertEqual(record["worker"], "1")
        self.assertEqual(Path(record["cwd"]).resolve(), self.project)
        self.assertEqual(record["orca"], [])
        self.assertFalse(any("SECRET-PROMPT-TEXT" in a for a in record["argv"]))
        self.assertEqual(self.run_worker("status", "--count")["running"], 0)

    def test_claude_flags_by_role(self):
        for role in ("reader", "examiner", "memory-auditor"):
            self.finish(self.start(role=role)["run"])
        for role in ("writer", "fixer", "escalated-fixer"):
            self.finish(self.start(role=role, allow=["uv run pytest tests/one.py"])["run"])
        records = self.records("claude")
        self.assertEqual(len(records), 6)
        for index, record in enumerate(records):
            argv = record["argv"]
            self.assertEqual(argv[0], "-p")
            for flag, value in (("--model", "m1"), ("--effort", "high"), ("--output-format", "json")):
                self.assertEqual(argv[argv.index(flag) + 1], value)
            self.assertIn("--no-session-persistence", argv)
            mode = argv[argv.index("--permission-mode") + 1]
            if index < 3:
                self.assertEqual(mode, "dontAsk")
                self.assertNotIn("--allowedTools", argv)
                self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob")
                self.assertIn("--strict-mcp-config", argv)
                self.assertEqual(argv[argv.index("--disallowedTools") + 1], "Edit,Write,NotebookEdit,Bash")
                folder = Path(argv[argv.index("--add-dir") + 1])
                self.assertTrue(folder.name[:2] == "20" and self.home in folder.parents)
            else:
                self.assertEqual(mode, "acceptEdits")
                tools = argv[argv.index("--allowedTools") + 1:]
                self.assertEqual(tools, ["Bash(git diff:*)", "Bash(git status:*)", "Bash(uv run pytest tests/one.py:*)"])
                self.assertNotIn("--add-dir", argv)

    def test_claude_read_only_runs_no_commands(self):
        for role in ("reader", "examiner", "memory-auditor"):
            self.assertIn("no commands", self.start(role=role, allow=["uv run pytest"])["error"])
        self.assertEqual(self.records(), [])

    def test_agy_read_only_is_refused(self):
        for role in ("reader", "examiner", "memory-auditor"):
            self.assertIn("unverified", self.start("antigravity", role)["error"])
        self.assertEqual(self.run_worker("status")["runs"], [])
        self.assertEqual(self.records(), [])

    def test_examiner_gets_saved_changes(self):
        (self.project / "new.txt").write_text("hello")
        started = self.start(role="examiner")
        self.finish(started["run"])
        saved = (Path(started["dir"]) / "changes.diff").read_text()
        self.assertIn("new.txt", saved)
        [record] = self.records("claude")
        self.assertIn("changes.diff", record["stdin"])
        self.assertIn("SECRET-PROMPT-TEXT", record["stdin"])
        reader = self.start(role="reader")
        self.finish(reader["run"])
        self.assertFalse((Path(reader["dir"]) / "changes.diff").exists())

    def test_codex_flags_and_prompt(self):
        self.env["UV_CACHE_DIR"] = str(self.tmp / "uv cache")
        self.env["UV_PYTHON_INSTALL_DIR"] = str(self.tmp / "uv python")
        for key in ("UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR"):
            Path(self.env[key]).mkdir()
        reader = self.start("codex", "reader", allow=["uv run pytest"])
        self.finish(reader["run"])
        writer = self.start("codex", "writer")
        self.finish(writer["run"])
        first, second = self.records("codex")
        self.assertNotIn("--add-dir", first["argv"])
        args = second["argv"]
        self.assertEqual([args[i+1] for i, arg in enumerate(args) if arg == "--add-dir"],
                         [self.env["UV_CACHE_DIR"], self.env["UV_PYTHON_INSTALL_DIR"]])
        for record, sandbox in ((first, "read-only"), (second, "workspace-write")):
            argv = record["argv"]
            self.assertEqual(argv[0], "exec")
            self.assertEqual(argv[argv.index("-m") + 1], "m1")
            self.assertEqual(argv[argv.index("-c") + 1], "model_reasoning_effort=high")
            self.assertEqual(argv[argv.index("-s") + 1], sandbox)
            self.assertIn("--json", argv)
            self.assertEqual(argv[-1], "-")
            self.assertFalse(any("pytest" in a or "Bash" in a for a in argv))
            self.assertIn("SECRET-PROMPT-TEXT", record["stdin"])
            self.assertFalse(any("SECRET-PROMPT-TEXT" in a for a in argv))
        output = Path(first["argv"][first["argv"].index("-o") + 1])
        self.assertEqual(output.name, "result.md")
        self.assertEqual(output.parent.name, reader["run"])
        result = self.run_worker("result", reader["run"])
        self.assertEqual(result["result"], "codex answer")
        self.assertEqual(self.run_worker("status", reader["run"])["effective_model"], "codex-fake-1")

    def test_agy_flags_and_prompt(self):
        first = self.start("antigravity", "writer")
        self.finish(first["run"])
        second = self.start("antigravity", "fixer")
        self.finish(second["run"])
        for record in self.records("agy"):
            argv = record["argv"]
            self.assertEqual(argv[argv.index("--mode") + 1], "accept-edits")
            self.assertEqual(argv[argv.index("--model") + 1], "m1")
            self.assertEqual(argv[argv.index("--effort") + 1], "high")
            self.assertEqual(argv[argv.index("--output-format") + 1], "json")
            self.assertNotIn("--sandbox", argv)
            self.assertEqual(argv[-2], "-p")
            self.assertIn("prompt.md", argv[-1])
            self.assertFalse(any("SECRET-PROMPT-TEXT" in a for a in argv))
            self.assertEqual(record["stdin"], "")
        self.assertEqual(self.run_worker("result", first["run"])["result"], "agy answer")

    def test_no_forbidden_flag(self):
        source = WORKER.read_text()
        for text in FORBIDDEN:
            self.assertNotIn(text, source)
        for agent in ("claude", "codex", "antigravity"):
            self.finish(self.start(agent, "writer", allow=["uv run pytest"])["run"])
        for record in self.records():
            self.assertEqual(len(record["argv"]) > 0, True)
            for text in FORBIDDEN:
                self.assertFalse(any(text in a for a in record["argv"]))

    def test_refusals(self):
        for key in ("ORCA_DISPATCH_ID", "ORCA_TASK_ID", "AGENT_ROUTING_WORKER"):
            arguments = ["start", "--cli", "claude", "--as-role", "coordinator", "--role", "reader",
                         "--agent", "claude", "--model", "m", "--effort", "low", "--prompt-file", str(self.prompt)]
            data = self.run_worker(*arguments, env={key: "1"}, code=1)
            self.assertIn("error", data)
        data = self.run_worker("start", "--cli", "claude", "--as-role", "worker", "--role", "reader",
                               "--agent", "claude", "--model", "m", "--effort", "low",
                               "--prompt-file", str(self.prompt), code=1)
        self.assertIn("error", data)
        for agent, role in (("gemini", "reader"), ("claude", "boss")):
            self.assertIn("error", self.start(agent, role))
        self.assertIn("error", self.start(allow=["bad)command"]))
        self.assertEqual(self.records(), [])
        self.assertEqual(self.run_worker("status")["runs"], [])

    def test_missing_cli(self):
        (self.bin / ("codex.cmd" if WINDOWS else "codex")).unlink()
        self.guard(missing=("codex",))
        data = self.start("codex", "reader")
        self.assertIn("not found", data["error"])
        self.assertEqual(self.run_worker("status")["runs"], [])

    def test_crash(self):
        run = self.start(mode="crash")["run"]
        done = self.finish(run)
        self.assertEqual((done["state"], done["exit_code"]), ("failed", 3))
        result = self.run_worker("result", run)
        self.assertEqual(result["state"], "failed")
        self.assertTrue(result["log"].endswith("output.log"))
        self.assertEqual(result["error"], "boom")
        self.assertIn("boom", Path(result["log"]).read_text())

    def test_timeout(self):
        run = self.start(mode="slow", timeout=2)["run"]
        done = self.finish(run, 30)
        self.assertEqual(done["state"], "timeout")
        self.assertIn("log", self.run_worker("result", run))
        self.assertIn("time limit", self.run_worker("status", run)["error"])
        self.assertEqual(self.run_worker("status", "--count")["running"], 0)

    def test_wait_returns_current_state(self):
        run = self.start(mode="slow")["run"]
        started = time.monotonic()
        waiting = self.run_worker("wait", run, "--timeout", "1")
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual((waiting["state"], waiting["finished"]), ("running", False))
        self.assertIsNone(self.run_worker("result", run)["result"])

    def test_stop_ends_only_that_tree(self):
        first = self.start(mode="tree")["run"]
        second = self.start(mode="slow")["run"]
        grandchild = self.logs / "grandchild"
        for _ in range(100):
            if grandchild.exists() and grandchild.read_text():
                break
            time.sleep(0.1)
        stopped = self.run_worker("stop", first)
        self.assertEqual(stopped["state"], "stopped")
        time.sleep(0.5)
        before = grandchild.read_text()
        time.sleep(1)
        self.assertEqual(grandchild.read_text(), before, "the grandchild is still running")
        self.assertEqual(self.run_worker("status", second)["state"], "running")
        self.assertEqual(self.run_worker("status", "--count")["running"], 1)
        self.assertEqual(self.run_worker("stop", second)["state"], "stopped")

    def test_capacity_limit(self):
        route = [{"agent": "claude", "model": "m1", "effort": "high"}]
        roles = {r: route for r in ("reader", "writer", "examiner", "fixer", "escalated-fixer")}
        template = {"providers": ["claude"], "roles": roles, "max_parallel_workers": 1,
                    "verification": {"mode": "risk-based", "max_fix_rounds": 3, "escalate_after": 2}}
        base = self.home / ".agents/routing/claude"
        base.mkdir(parents=True)
        (base / "balanced.json").write_text(json.dumps(template))
        (base / "_settings.json").write_text(json.dumps({"enabled": True, "default": "balanced"}))
        first = self.start(mode="slow")["run"]
        refused = self.start(mode="slow")
        self.assertIn("capacity", refused["error"])
        self.assertEqual((refused["running"], refused["capacity"]), (1, 1))
        self.assertEqual(self.run_worker("status", "--count")["running"], 1)
        self.run_worker("stop", first)
        self.assertEqual(self.run_worker("status", "--count")["running"], 0)
        self.assertEqual(self.start()["state"], "running")

    def test_default_capacity_is_three(self):
        runs = [self.start(mode="slow")["run"] for _ in range(3)]
        self.assertIn("capacity", self.start(mode="slow")["error"])
        for run in runs:
            self.run_worker("stop", run)

    def test_cli_errors_reach_status_and_result(self):
        for agent, expected in (("antigravity", "Individual quota reached. Try later."), ("claude", "Not logged in"),
                                ("codex", "quota exceeded")):
            run = self.start(agent, "writer", mode="error")["run"]
            done = self.finish(run)
            self.assertEqual(done["state"], "failed", agent)
            self.assertEqual(self.run_worker("status", run)["error"], expected)
            result = self.run_worker("result", run)
            self.assertEqual(result["error"], expected)
            self.assertIn("log", result)

    def test_crash_error_is_the_last_stderr_line(self):
        run = self.start(mode="crash")["run"]
        self.finish(run)
        self.assertEqual(self.run_worker("status", run)["error"], "boom")

    def run_folder(self, run):
        return next((self.home / ".agents/routing/runs").glob(f"*/{run}"))

    def test_lost_supervisor_with_dead_child(self):
        run = self.start(mode="slow")["run"]
        self.assertEqual(self.run_worker("stop", run)["state"], "stopped")
        status = self.run_folder(run) / "status.json"
        data = json.loads(status.read_text())
        data.update(state="running", finished=None, child_identity=1)
        status.write_text(json.dumps(data))
        if WINDOWS:
            self.assertEqual(self.run_worker("status", run)["state"], "failed")
            self.assertEqual(self.run_worker("result", run)["error"], "supervisor lost")
        else:
            self.assertEqual(self.run_worker("status", run)["state"], "lost")
            self.assertEqual(self.run_worker("status", "--count")["running"], 1)
            self.run_worker("stop", run, "--forget", code=0)

    def forge(self, run, **changes):
        status = self.run_folder(run) / "status.json"
        data = json.loads(status.read_text())
        data.update(state="running", finished=None, **changes)
        status.write_text(json.dumps(data))

    def sleeper(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(lambda: (process.kill(), process.wait()))
        return process

    def test_killed_supervisor_takes_its_cli_tree_with_it_or_keeps_the_slot(self):
        started = self.start(mode="tree")
        run, supervisor = started["run"], started["supervisor"]
        grandchild = self.logs / "grandchild"
        for _ in range(100):
            if grandchild.exists() and grandchild.read_text():
                break
            time.sleep(0.1)
        if WINDOWS:
            subprocess.run(["taskkill", "/F", "/PID", str(supervisor)], capture_output=True)
        else:
            os.kill(supervisor, 9)
        for _ in range(100):
            if self.run_worker("status", run)["state"] != "running":
                break
            time.sleep(0.1)
        state = self.run_worker("status", run)["state"]
        if WINDOWS:
            # The job object ends the whole tree, so nothing is left to count.
            self.assertEqual(state, "failed")
            time.sleep(0.5)
            before = grandchild.read_text()
            time.sleep(1)
            self.assertEqual(grandchild.read_text(), before, "the CLI tree outlived its supervisor")
            self.assertEqual(self.run_worker("status", "--count")["running"], 0)
        else:
            self.assertEqual(state, "lost")
            self.assertEqual(self.run_worker("status", "--count")["running"], 1)
            self.run_worker("stop", run, code=1)
            self.run_worker("stop", run, "--forget", code=0)

    def test_lost_run_with_live_process_keeps_capacity_until_recovered(self):
        run = self.start(mode="slow")["run"]
        self.run_worker("stop", run)
        process = self.sleeper()
        self.forge(run, child=process.pid, child_identity=worker.identity(process.pid))
        self.assertEqual(self.run_worker("status", run)["state"], "lost")
        self.assertEqual(self.run_worker("status", "--count")["running"], 1)
        if WINDOWS:
            stopped = self.run_worker("stop", run)
            self.assertEqual(stopped["state"], "stopped")
            self.assertIsNotNone(process.wait(timeout=20))
        else:
            refused = self.run_worker("stop", run, code=1)
            self.assertIn("--forget", refused["error"])
            self.assertEqual(refused["pid"], process.pid)
            self.assertIsNone(process.poll())
            self.assertEqual(self.run_worker("stop", run, "--forget")["state"], "failed")
            self.assertIsNone(process.poll())
        self.assertEqual(self.run_worker("status", "--count")["running"], 0)

    def test_reused_pid_is_never_killed(self):
        run = self.start(mode="slow")["run"]
        self.run_worker("stop", run)
        process = self.sleeper()
        self.forge(run, child=process.pid, child_identity=1)  # a creation time that is not this process's
        self.assertEqual(self.run_worker("status", run)["state"], "failed" if WINDOWS else "lost")
        self.assertEqual(self.run_worker("status", "--count")["running"], 0 if WINDOWS else 1)
        time.sleep(0.5)
        self.assertIsNone(process.poll())

    def test_unspawned_child_state_is_unknown_and_needs_forget(self):
        run = self.start(mode="slow")["run"]
        self.run_worker("stop", run)
        self.forge(run, child=None, child_identity=None, spawning=True, contained=False)
        self.assertEqual(self.run_worker("status", run)["state"], "unknown")
        self.assertEqual(self.run_worker("status", "--count")["running"], 1)
        refused = self.run_worker("stop", run, code=1)
        self.assertIn("--forget", refused["error"])
        self.assertEqual(self.run_worker("status", "--count")["running"], 1)
        self.assertEqual(self.run_worker("stop", run, "--forget")["state"], "failed")
        self.assertEqual(self.run_worker("status", "--count")["running"], 0)

    def test_contained_run_without_child_is_failed(self):
        run = self.start(mode="slow")["run"]
        self.run_worker("stop", run)
        self.forge(run, child=None, child_identity=None, spawning=True, contained=True)
        self.assertEqual(self.run_worker("status", run)["state"], "failed")

    def test_slow_supervisor_is_not_lost(self):
        run = self.start(mode="slow")["run"]
        status = self.run_folder(run) / "status.json"
        data = json.loads(status.read_text())
        data["heartbeat"] = time.time() - 3600
        status.write_text(json.dumps(data))
        self.assertEqual(self.run_worker("status", run)["state"], "running")


if __name__ == "__main__":
    unittest.main()
