#!/usr/bin/env python3
"""Two-machine live parity checks for meta-benchmark.

This harness runs the Python and Go launchers in isolated test
homes, compares recorded report shapes, and writes an evidence
bundle that the controlling Mac session can review. It never
uses the checkout's real muse-runs directory. Paid providers
stay off unless --allow-paid is given explicitly.
"""

import argparse
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path


SECRET_ENV = (
    "META_API_KEY",
    "MUSE_API_TOKEN",
    "MODEL_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "CODEX_ACCESS_TOKEN",
)

VOLATILE_REPORT_KEYS = {
    "at",
    "command",
    "finished_at",
    "harness_version",
    "reply",
    "run_id",
    "session_id",
    "wall_ms",
}


@dataclass
class CommandResult:
    argv: list[str]
    cwd: str
    exit_code: int | None
    duration_seconds: float
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    error: str | None = None


@dataclass
class CheckResult:
    check_id: str
    tier: str
    title: str
    status: str  # pass, fail, error, skip, manual
    summary: str
    details: list[str] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    started_at: str = ""
    finished_at: str = ""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def tail(text: str, limit: int = 4000) -> str:
    if len(text) <= limit:
        return text
    return text[:800] + "\n...[truncated]...\n" + text[-3000:]


def redact(text: str, env: dict[str, str]) -> str:
    result = text
    for key in SECRET_ENV:
        value = env.get(key)
        if value and len(value) >= 4:
            result = result.replace(value, f"<redacted:{key}>")
    result = re.sub(
        r"(?i)(authorization\s*:\s*bearer\s+)[^\s\"']+",
        r"\1<redacted>",
        result,
    )
    return result


def ensure_under(path: Path, root: Path, label: str) -> Path:
    resolved = path.expanduser().resolve()
    resolved_root = root.expanduser().resolve()
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise ValueError(f"{label} must stay under the test root: {resolved}")
    return resolved


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def find_executable(name: str, env: dict[str, str]) -> str | None:
    return shutil.which(name, path=env.get("PATH", ""))


def run_command(
    argv: list[str],
    cwd: Path,
    env: dict[str, str],
    timeout: int = 300,
    input_text: str | None = None,
) -> CommandResult:
    started = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            env=env,
            input=input_text,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
        return CommandResult(
            argv=argv,
            cwd=str(cwd),
            exit_code=proc.returncode,
            duration_seconds=round(time.monotonic() - started, 3),
            stdout=redact(proc.stdout or "", env),
            stderr=redact(proc.stderr or "", env),
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return CommandResult(
            argv=argv,
            cwd=str(cwd),
            exit_code=None,
            duration_seconds=round(time.monotonic() - started, 3),
            stdout=redact(stdout, env),
            stderr=redact(stderr, env),
            timed_out=True,
            error=f"timed out after {timeout} seconds",
        )
    except OSError as exc:
        return CommandResult(
            argv=argv,
            cwd=str(cwd),
            exit_code=None,
            duration_seconds=round(time.monotonic() - started, 3),
            error=str(exc),
        )


def first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def value_shape(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "num"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "dict"
    return type(value).__name__


def shape_diffs(go_value: object, python_value: object, path: str = "") -> list[str]:
    diffs: list[str] = []
    if isinstance(go_value, dict) and isinstance(python_value, dict):
        for key in sorted(set(go_value) | set(python_value)):
            child = f"{path}/{key}"
            if key not in go_value:
                diffs.append(f"{child}: only in Python ({value_shape(python_value[key])})")
            elif key not in python_value:
                diffs.append(f"{child}: only in Go ({value_shape(go_value[key])})")
            else:
                diffs.extend(shape_diffs(go_value[key], python_value[key], child))
    elif isinstance(go_value, list) and isinstance(python_value, list):
        if bool(go_value) != bool(python_value):
            diffs.append(
                f"{path}: one list is empty (Go={len(go_value)}, Python={len(python_value)})"
            )
        elif go_value and python_value:
            for index, (go_item, python_item) in enumerate(zip(go_value, python_value)):
                diffs.extend(shape_diffs(go_item, python_item, f"{path}[{index}]"))
    elif value_shape(go_value) != value_shape(python_value):
        diffs.append(
            f"{path}: Go is {value_shape(go_value)} ({go_value!r:.70}), "
            f"Python is {value_shape(python_value)} ({python_value!r:.70})"
        )
    return diffs


def exact_diffs(
    go_value: object,
    python_value: object,
    path: str = "",
    ignore_keys: frozenset[str] = frozenset({"elapsed_ms"}),
) -> list[str]:
    diffs: list[str] = []
    if isinstance(go_value, dict) and isinstance(python_value, dict):
        for key in sorted(set(go_value) | set(python_value)):
            if key in ignore_keys:
                continue
            child = f"{path}/{key}"
            if key not in go_value:
                if python_value[key] is not None:
                    diffs.append(f"{child}: only in Python ({python_value[key]!r:.70})")
            elif key not in python_value:
                if go_value[key] is not None:
                    diffs.append(f"{child}: only in Go ({go_value[key]!r:.70})")
            else:
                diffs.extend(exact_diffs(go_value[key], python_value[key], child, ignore_keys))
    elif isinstance(go_value, list) and isinstance(python_value, list):
        if len(go_value) != len(python_value):
            diffs.append(f"{path}: length Go={len(go_value)} Python={len(python_value)}")
        else:
            for index, (go_item, python_item) in enumerate(zip(go_value, python_value)):
                diffs.extend(exact_diffs(go_item, python_item, f"{path}[{index}]", ignore_keys))
    elif (
        isinstance(go_value, (int, float))
        and isinstance(python_value, (int, float))
        and not isinstance(go_value, bool)
        and not isinstance(python_value, bool)
    ):
        if abs(float(go_value) - float(python_value)) > 1e-6:
            diffs.append(f"{path}: Go={go_value!r} Python={python_value!r}")
    elif go_value != python_value:
        diffs.append(f"{path}: Go={go_value!r:.80} Python={python_value!r:.80}")
    return diffs


def comparable_report(report: dict) -> dict:
    return {key: value for key, value in report.items() if key not in VOLATILE_REPORT_KEYS}


def normalize_stdout(text: str, replacements: dict[str, str]) -> str:
    result = text
    for old, new in sorted(replacements.items(), key=lambda item: len(item[0]), reverse=True):
        if old:
            result = result.replace(old, new)
    result = re.sub(r"\d{8}-\d{6}-[0-9a-f]{6}", "RUNID", result)
    result = re.sub(r"\bset [0-9a-f]{8}\b", "set ID", result)
    result = re.sub(r"Suite [0-9a-f]{8}", "Suite ID", result)
    result = re.sub(r"http://127\.0\.0\.1:\d+", "URL", result)
    result = re.sub(r"\d+", "N", result)
    return result.strip()


def load_index(runs_dir: Path) -> tuple[dict[str, dict], dict[str, dict]]:
    summaries: dict[str, dict] = {}
    reports: dict[str, dict] = {}
    index = runs_dir / "index.jsonl"
    if index.is_file():
        for line in index.read_text(errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            run_id = entry.get("run_id")
            if run_id:
                summaries[run_id] = entry
    for run_id in summaries:
        report_path = runs_dir / run_id / "report.json"
        if report_path.is_file():
            try:
                reports[run_id] = json.loads(report_path.read_text(errors="replace"))
            except (OSError, json.JSONDecodeError):
                pass
    return summaries, reports


def snapshot_reports(runs_dir: Path) -> set[str]:
    _, reports = load_index(runs_dir)
    return set(reports)


def new_reports(before: set[str], runs_dir: Path) -> list[dict]:
    _, reports = load_index(runs_dir)
    fresh = [report for run_id, report in reports.items() if run_id not in before]
    return sorted(fresh, key=lambda report: report.get("at") or "")


def process_command(pid: int) -> str:
    proc_cmdline = Path(f"/proc/{pid}/cmdline")
    if proc_cmdline.is_file():
        return proc_cmdline.read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "command="],
        capture_output=True,
        text=True,
        timeout=5,
    )
    return result.stdout.strip()


def wait_for_http_json(url: str, timeout: float = 15.0) -> dict | None:
    deadline = time.monotonic() + timeout
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.monotonic() < deadline:
        try:
            with opener.open(url, timeout=2) as response:
                return json.loads(response.read().decode())
        except (OSError, ValueError, urllib.error.URLError):
            time.sleep(0.25)
    return None


class Harness:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.repo = Path(args.repo).expanduser().resolve()
        self.work_root = ensure_under(Path(args.work_root), Path(args.work_root), "work root")
        self.output_dir = ensure_under(Path(args.output_dir), self.work_root, "output dir")
        self.logs_dir = self.output_dir / "logs"
        self.fake_bin = self.work_root / "fake-bin"
        self.browser_log = self.output_dir / "browser.log"
        self.go_home = self.work_root / "go-home"
        self.go_work = self.work_root / "go-work"
        self.go_runs = self.go_home / "muse-runs"
        self.port = int(args.port) if args.port else free_port()
        self.results: list[CheckResult] = []
        self.environment: dict[str, object] = {}
        self.go_binary: Path | None = None
        self.python_roots: dict[str, Path] = {}
        self.go_homes: dict[str, Path] = {"main": self.go_home}
        self.started_at = utc_now()

    def base_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = str(self.fake_bin) + os.pathsep + env.get("PATH", "")
        env["MB_FAKE_BROWSER_LOG"] = str(self.browser_log)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    def go_env(self, home: Path | None = None, ui: bool = False,
               sessions: Path | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = self.base_env()
        env["META_BENCHMARK_HOME"] = str(home or self.go_home)
        env["PORT"] = str(self.port)
        if ui:
            env.pop("RUN_MUSE_NO_UI", None)
        else:
            env["RUN_MUSE_NO_UI"] = "1"
        if sessions is not None:
            env["MUSE_SESSIONS_DIR"] = str(sessions)
        if extra:
            env.update(extra)
        return env

    def python_env(self, sessions: Path | None = None,
                   extra: dict[str, str] | None = None) -> dict[str, str]:
        env = self.base_env()
        env["RUN_MUSE_NO_UI"] = "1"
        if sessions is not None:
            env["MUSE_SESSIONS_DIR"] = str(sessions)
        if extra:
            env.update(extra)
        return env

    def record(self, result: CheckResult) -> CheckResult:
        self.results.append(result)
        marker = result.status.upper()
        print(f"[{result.check_id}] {marker}: {result.summary}", flush=True)
        return result

    def check(self, check_id: str, tier: str, title: str, fn) -> CheckResult:
        started = utc_now()
        result = CheckResult(check_id, tier, title, "error", "not run", started_at=started)
        try:
            status, summary, details, evidence = fn()
            result.status = status
            result.summary = summary
            result.details = details
            result.evidence = evidence or {}
        except Exception as exc:  # A harness bug is evidence, not a silent pass.
            result.summary = f"harness raised {type(exc).__name__}: {exc}"
            result.details = [str(exc)]
        result.finished_at = utc_now()
        return self.record(result)

    def write_log(self, name: str, result: CommandResult) -> str:
        rel = Path("logs") / (re.sub(r"[^A-Za-z0-9_.-]+", "-", name) + ".log")
        path = self.output_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        body = (
            "$ " + " ".join(result.argv) + f"\ncwd: {result.cwd}\n"
            f"exit: {result.exit_code}\n--- stdout ---\n{result.stdout}"
            f"\n--- stderr ---\n{result.stderr}\n"
        )
        path.write_text(body)
        return str(rel)

    def command_evidence(self, label: str, result: CommandResult) -> dict[str, object]:
        log = self.write_log(label, result)
        return {
            "exit": result.exit_code,
            "duration_seconds": result.duration_seconds,
            "stdout_tail": tail(result.stdout, 1500),
            "stderr_tail": tail(result.stderr, 1500),
            "log": log,
            "timed_out": result.timed_out,
            "error": result.error,
        }

    def setup(self) -> None:
        for path in (
            self.output_dir,
            self.logs_dir,
            self.fake_bin,
            self.go_home,
            self.go_work,
            self.go_runs,
        ):
            path.mkdir(parents=True, exist_ok=True)
        fake = (
            "#!/bin/sh\n"
            "printf '%s %s\\n' \"$(basename \"$0\")\" \"$*\" >> \"${MB_FAKE_BROWSER_LOG:-/dev/null}\"\n"
        )
        for name in ("open", "xdg-open", "wslview", "explorer.exe"):
            target = self.fake_bin / name
            target.write_text(fake)
            target.chmod(0o755)
        if self.args.go_bin:
            candidate = Path(self.args.go_bin).expanduser()
            if not candidate.is_file():
                found = find_executable(self.args.go_bin, self.base_env())
                if not found:
                    raise ValueError(f"Go binary not found: {self.args.go_bin}")
                candidate = Path(found)
            self.go_binary = candidate.resolve()
        else:
            built = self.work_root / "bin" / "meta-benchmark"
            built.parent.mkdir(parents=True, exist_ok=True)
            build = run_command(
                ["go", "build", "-trimpath", "-o", str(built), "./cmd/meta-benchmark"],
                self.repo,
                self.base_env(),
                timeout=300,
            )
            self.write_log("setup/go-build", build)
            if build.exit_code != 0:
                raise RuntimeError(f"go build failed: {build.stderr or build.stdout}")
            self.go_binary = built
        self.python_root("main")

    def python_root(self, name: str = "main") -> Path:
        if name in self.python_roots:
            return self.python_roots[name]
        if self.args.python_root and name == "main":
            root = ensure_under(Path(self.args.python_root), self.work_root, "Python root")
        else:
            root = self.work_root / f"python-{name}"
            if root.exists():
                shutil.rmtree(root)
            ignore = shutil.ignore_patterns(
                ".git", ".docs", ".env", "muse-runs", "node_modules", "dist",
                "__pycache__", ".DS_Store", "*.pyc",
            )
            shutil.copytree(self.repo, root, ignore=ignore)
        (root / "muse-runs").mkdir(parents=True, exist_ok=True)
        (root / "work").mkdir(parents=True, exist_ok=True)
        self.python_roots[name] = root
        return root

    def go_home_for(self, name: str) -> Path:
        if name not in self.go_homes:
            home = self.work_root / f"go-{name}"
            (home / "muse-runs").mkdir(parents=True, exist_ok=True)
            (self.work_root / f"go-{name}-work").mkdir(parents=True, exist_ok=True)
            self.go_homes[name] = home
        return self.go_homes[name]

    def go_work_for(self, home: Path) -> Path:
        if home == self.go_home:
            path = self.go_work
        else:
            path = Path(str(home) + "-work")
        path.mkdir(parents=True, exist_ok=True)
        return path

    def replacements(self, python_root: Path, go_home: Path) -> dict[str, str]:
        return {
            str(python_root.resolve()): "<PYROOT>",
            str(python_root): "<PYROOT>",
            str(go_home.resolve()): "<GOHOME>",
            str(go_home): "<GOHOME>",
            str(self.work_root): "<WORK>",
        }

    def run_pair(
        self,
        check_id: str,
        tier: str,
        title: str,
        python_argv: list[str],
        go_argv: list[str],
        expected_exit: int = 0,
        compare_stdout: bool = False,
        python_home: str = "main",
        go_home_name: str = "main",
        python_sessions: Path | None = None,
        go_sessions: Path | None = None,
        extra_env: dict[str, str] | None = None,
        timeout: int = 300,
    ) -> CheckResult:
        def run():
            py_root = self.python_root(python_home)
            py_runs = py_root / "muse-runs"
            home = self.go_home_for(go_home_name)
            go_runs = home / "muse-runs"
            before_py = snapshot_reports(py_runs)
            before_go = snapshot_reports(go_runs)
            python = run_command(
                python_argv, py_root / "work", self.python_env(python_sessions, extra_env), timeout
            )
            go = run_command(
                go_argv, self.go_work_for(home), self.go_env(home, False, go_sessions, extra_env), timeout
            )
            fresh_py = new_reports(before_py, py_runs)
            fresh_go = new_reports(before_go, go_runs)
            details = [
                f"exit Python/Go: {python.exit_code}/{go.exit_code}",
                f"new reports Python/Go: {len(fresh_py)}/{len(fresh_go)}",
            ]
            evidence = {
                "python": self.command_evidence(check_id + "-python", python),
                "go": self.command_evidence(check_id + "-go", go),
                "python_statuses": [item.get("status") for item in fresh_py],
                "go_statuses": [item.get("status") for item in fresh_go],
            }
            failures = []
            if python.exit_code != expected_exit or go.exit_code != expected_exit:
                failures.append("exit codes differ from the expected value")
            elif python.exit_code != go.exit_code:
                failures.append("exit codes differ")
            if len(fresh_py) != len(fresh_go):
                failures.append("new report counts differ")
            for index, (py_report, go_report) in enumerate(zip(fresh_py, fresh_go)):
                diffs = shape_diffs(comparable_report(go_report), comparable_report(py_report))
                details.append(
                    f"pair {index}: status {py_report.get('status')}/{go_report.get('status')}, "
                    f"checks {(py_report.get('task_validation') or {}).get('status')}/"
                    f"{(go_report.get('task_validation') or {}).get('status')}, shape diffs {len(diffs)}"
                )
                if py_report.get("status") != go_report.get("status"):
                    failures.append(f"pair {index} statuses differ")
                if (py_report.get("task_validation") or {}).get("status") != (
                    go_report.get("task_validation") or {}
                ).get("status"):
                    failures.append(f"pair {index} task check statuses differ")
                if sorted(py_report) != sorted(go_report):
                    failures.append(f"pair {index} report key sets differ")
                failures.extend(f"pair {index} {diff}" for diff in diffs)
            if compare_stdout:
                replacements = self.replacements(py_root, home)
                if normalize_stdout(python.stdout, replacements) != normalize_stdout(
                    go.stdout, replacements
                ):
                    failures.append("normalized stdout differs")
            if failures:
                return "fail", "; ".join(failures), details + failures[:14], evidence
            return "pass", "paired runs matched shape, status, checks, and exits", details, evidence

        return self.check(check_id, tier, title, run)

    def environment_check(self) -> CheckResult:
        def run():
            env = self.base_env()
            commands = {
                "go_binary": [str(self.go_binary), "--version"],
                "go": ["go", "version"],
                "python": ["python3", "--version"],
                "muse": ["muse", "--version"],
            }
            evidence: dict[str, object] = {
                "platform": platform.platform(),
                "system": platform.system(),
                "machine": platform.machine(),
                "python": sys.version,
                "repo": str(self.repo),
                "work_root": str(self.work_root),
                "secret_env_present": {
                    key: bool(env.get(key)) for key in SECRET_ENV
                },
                "provider_paths": {
                    name: find_executable(name, env)
                    for name in ("muse", "claude", "codex")
                },
                "subject_models": {
                    "meta": self.args.meta_model,
                    "claude_meta": self.args.claude_meta_model,
                    "anthropic_meta": self.args.anthropic_meta_model,
                    "claude_anthropic": self.args.claude_anthropic_model,
                    "codex": self.args.codex_model or "configured default",
                },
            }
            details = []
            failures = []
            sha = run_command(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"],
                self.repo,
                env,
                timeout=30,
            )
            evidence["git_sha"] = first_line(sha.stdout)
            status = run_command(
                ["git", "-C", str(self.repo), "status", "--short"],
                self.repo,
                env,
                timeout=30,
            )
            evidence["git_status"] = status.stdout.splitlines()
            for label, argv in commands.items():
                result = run_command(argv, self.work_root, env, timeout=30)
                version = first_line(result.stdout or result.stderr)
                evidence[label] = {
                    "version": version,
                    "exit": result.exit_code,
                    "log": self.write_log("environment-" + label, result),
                }
                details.append(f"{label}: {version or 'not available'}")
                if result.exit_code != 0:
                    failures.append(f"{label} did not run")
            if not (self.python_root("main") / "run-muse").is_file():
                failures.append("isolated Python launcher was not created")
            self.environment = evidence
            if failures:
                return "fail", "; ".join(failures), details, evidence
            return "pass", "candidate and tool versions recorded", details, evidence

        return self.check("ENV-01", "setup", "Environment and candidate identity", run)

    def fetch_go_payload(self, home: Path, run_id: str | None = None) -> dict | None:
        port = free_port()
        env = self.go_env(home)
        env["PORT"] = str(port)
        proc = subprocess.Popen(
            [str(self.go_binary), "serve"],
            cwd=str(self.go_work_for(home)),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            url = f"http://127.0.0.1:{port}/api/logs"
            if run_id:
                url += "?run=" + urllib.parse.quote(run_id)
            return wait_for_http_json(url)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    def python_payload(self, python_root: Path, runs_dir: Path,
                       run_id: str | None = None) -> dict | None:
        helper = self.work_root / "read_logs_helper.py"
        if not helper.is_file():
            helper.write_text(
                "import json, sys\n"
                "from pathlib import Path\n"
                "root = Path(sys.argv[1])\n"
                "sys.path.insert(0, str(root / 'lib'))\n"
                "import server\n"
                "for name in dir(server):\n"
                "    value = getattr(server, name)\n"
                "    if name.endswith('_CACHE') and isinstance(value, dict):\n"
                "        value.clear()\n"
                "server.INDEX = Path(sys.argv[2])\n"
                "run_id = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else None\n"
                "print(json.dumps(server.read_logs(run_id)))\n"
            )
        result = run_command(
            ["python3", str(helper), str(python_root),
             str(runs_dir / "index.jsonl"), run_id or ""],
            python_root,
            self.python_env(),
            timeout=120,
        )
        if result.exit_code != 0:
            raise RuntimeError(result.stderr or result.stdout or "Python read_logs helper failed")
        return json.loads(result.stdout)

    def cross_read_check(self, label: str, python_home: str, go_home_name: str) -> CheckResult:
        def run():
            py_root = self.python_root(python_home)
            py_runs = py_root / "muse-runs"
            home = self.go_home_for(go_home_name)
            go_runs = home / "muse-runs"
            failures: list[str] = []
            details: list[str] = []
            evidence: dict[str, object] = {}
            for source, runs, payload_home, payload_root in (
                ("python-data", py_runs, home, py_root),
                ("go-data", go_runs, home, py_root),
            ):
                go_home_arg = home
                if source == "python-data":
                    go_home_arg = py_root
                python_payload = self.python_payload(payload_root, runs)
                go_payload = self.fetch_go_payload(go_home_arg)
                if python_payload is None or go_payload is None:
                    failures.append(f"{source}: a reader returned no payload")
                    continue
                diffs = exact_diffs(go_payload, python_payload)
                evidence[source] = {
                    "selected": python_payload.get("selected"),
                    "sessions": len(python_payload.get("sessions") or []),
                    "diffs": diffs[:20],
                }
                details.append(f"{source}: {len(diffs)} exact diffs")
                failures.extend(f"{source} {diff}" for diff in diffs[:10])
                completed = [
                    item.get("run_id")
                    for item in python_payload.get("sessions") or []
                    if item.get("status") == "completed" and item.get("run_id")
                ][:2]
                for run_id in completed:
                    one_py = self.python_payload(payload_root, runs, str(run_id))
                    one_go = self.fetch_go_payload(go_home_arg, str(run_id))
                    diffs = exact_diffs(one_go or {}, one_py or {})
                    details.append(f"{source} run {run_id}: {len(diffs)} exact diffs")
                    failures.extend(f"{source}/{run_id} {diff}" for diff in diffs[:10])
            if failures:
                return "fail", "; ".join(failures[:8]), details + failures[:14], evidence
            return "pass", "cross-read payloads matched in both directions", details, evidence

        return self.check("XREAD-01", "core", f"Cross-read {label} data", run)

    def verified_server_pid(self, home: Path) -> int | None:
        pidfile = home / "muse-runs" / "server.pid"
        if not pidfile.is_file():
            return None
        try:
            record = json.loads(pidfile.read_text())
            pid = record["pid"]
        except (ValueError, KeyError, TypeError):
            return None
        if isinstance(pid, bool) or not isinstance(pid, int):
            return None
        # The identity parts must be there too. The exact binary
        # check below stays the proof this harness relies on.
        if not record.get("started") or not record.get("command"):
            return None
        if pid <= 1:
            return None
        command = process_command(pid)
        parts = command.split()
        if len(parts) < 2 or parts[1] != "serve":
            return None
        try:
            if Path(parts[0]).resolve() != Path(str(self.go_binary)).resolve():
                return None
        except OSError:
            return None
        return pid

    def stop_verified_server(self, home: Path) -> bool:
        pid = self.verified_server_pid(home)
        if pid is None:
            return False
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            except PermissionError:
                return False
            time.sleep(0.1)
        return False

    def server_lifecycle_check(self) -> CheckResult:
        def run():
            home = self.go_home_for("lifecycle")
            runs = home / "muse-runs"
            work = self.go_work_for(home)
            env = self.go_env(home, ui=True)
            details: list[str] = []
            evidence: dict[str, object] = {}
            first = run_command(
                [str(self.go_binary), "--provider", "echo", "lifecycle one"],
                work, env, timeout=120,
            )
            evidence["first"] = self.command_evidence("lifecycle-first", first)
            pid_one = self.verified_server_pid(home)
            if first.exit_code != 0 or pid_one is None:
                return "fail", "first run did not leave a verified server pidfile", details, evidence
            payload = wait_for_http_json(f"http://127.0.0.1:{self.port}/api/logs")
            if not payload:
                return "fail", "spawned server did not answer", details, evidence
            second = run_command(
                [str(self.go_binary), "--provider", "echo", "lifecycle two"],
                work, env, timeout=120,
            )
            evidence["second"] = self.command_evidence("lifecycle-second", second)
            pid_two = self.verified_server_pid(home)
            if second.exit_code != 0 or pid_two != pid_one:
                return "fail", "second run did not reuse the verified server", details, evidence
            details.append(f"server reused pid {pid_one}")
            _, reports = load_index(runs)
            target = sorted(reports)[0] if reports else ""
            if not target:
                return "fail", "no disposable lifecycle run to delete", details, evidence
            request = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/api/delete",
                data=json.dumps({"run_id": target}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=10) as response:
                delete_body = json.loads(response.read().decode())
            folder_gone = not (runs / target).exists()
            evidence["delete"] = {"run_id": target, "body": delete_body, "folder_gone": folder_gone}
            if delete_body.get("ok") is not True or not folder_gone:
                return "fail", "API delete did not remove the disposable run", details, evidence
            details.append("API delete removed one disposable run")
            if not self.stop_verified_server(home):
                return "fail", "verified server did not stop on SIGTERM", details, evidence
            third = run_command(
                [str(self.go_binary), "--provider", "echo", "lifecycle three"],
                work, env, timeout=120,
            )
            evidence["third"] = self.command_evidence("lifecycle-third", third)
            pid_three = self.verified_server_pid(home)
            browser_text = ""
            if self.browser_log.is_file():
                browser_text = self.browser_log.read_text(errors="replace")
            evidence["browser_log"] = browser_text.splitlines()
            ok = (
                third.exit_code == 0
                and pid_three is not None
                and pid_three != pid_one
                and f"http://127.0.0.1:{self.port}/" in browser_text
            )
            self.stop_verified_server(home)
            if not ok:
                return "fail", "fresh server or browser invocation was not proven", details, evidence
            details.append(f"fresh server pid {pid_three} after verified kill")
            details.append("fake browser opener received the UI URL")
            return "pass", "reuse, delete, verified kill, and fresh start all held", details, evidence

        return self.check("UI-01", "core", "Go server lifecycle and delete", run)

    def foreign_port_check(self) -> CheckResult:
        def run():
            home = self.go_home_for("foreign-port")
            port = free_port()
            foreign = subprocess.Popen(
                ["python3", "-m", "http.server", str(port), "--bind", "127.0.0.1"],
                cwd=str(self.work_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            try:
                if wait_for_http_json(f"http://127.0.0.1:{port}/", timeout=5) is not None:
                    pass
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                            break
                    except OSError:
                        time.sleep(0.1)
                env = self.go_env(home, ui=True, extra={"PORT": str(port)})
                result = run_command(
                    [str(self.go_binary), "--provider", "echo", "foreign port check"],
                    self.go_work_for(home), env, timeout=120,
                )
                alive = foreign.poll() is None
                details = [f"foreign child still alive: {alive}"]
                evidence = {"command": self.command_evidence("foreign-port", result)}
                if result.exit_code != 0 or "is in use by another app" not in result.stderr or not alive:
                    return "fail", "foreign port holder was not reported and left alone", details, evidence
                return "pass", "foreign port holder named and left running", details, evidence
            finally:
                foreign.terminate()
                try:
                    foreign.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    foreign.kill()
                    foreign.wait(timeout=5)

        return self.check("UI-02", "core", "Foreign port holder is left alone", run)

    def fixture_sessions(self, label: str, session_id: str, fixture: str) -> Path:
        root = self.work_root / f"sessions-{label}"
        target = root / session_id / "session.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        source = self.repo / "testdata" / "fixtures" / fixture
        shutil.copyfile(source, target)
        return root

    def watch_retro_checks(self) -> None:
        sessions = self.fixture_sessions("turns", "fake-live", "session-turns.jsonl")
        self.run_pair(
            "WATCH-01", "core", "Watch records an ended fixture session",
            [str(self.python_root("watch") / "run-muse"), "--watch", "fake-live"],
            [str(self.go_binary), "--watch", "fake-live"],
            python_home="watch",
            go_home_name="watch",
            python_sessions=sessions,
            go_sessions=sessions,
            timeout=120,
        )
        # Retro needs untouched data homes, so it gets its own pair.
        retro_sessions = self.fixture_sessions("retro", "fake-retro", "session-turns.jsonl")

        def retro():
            py_root = self.python_root("retro")
            go_home = self.go_home_for("retro")
            details: list[str] = []
            evidence: dict[str, object] = {}
            results = {}
            for label, argv, cwd, env in (
                ("python-first", [str(py_root / "run-muse"), "--retro"],
                 py_root / "work", self.python_env(retro_sessions)),
                ("go-first", [str(self.go_binary), "--retro"],
                 self.go_work_for(go_home), self.go_env(go_home, False, retro_sessions)),
                ("python-second", [str(py_root / "run-muse"), "--retro"],
                 py_root / "work", self.python_env(retro_sessions)),
                ("go-second", [str(self.go_binary), "--retro"],
                 self.go_work_for(go_home), self.go_env(go_home, False, retro_sessions)),
            ):
                result = run_command(argv, cwd, env, timeout=120)
                results[label] = result
                evidence[label] = self.command_evidence("retro-" + label, result)
            py_reports = new_reports(set(), py_root / "muse-runs")
            go_reports = new_reports(set(), go_home / "muse-runs")
            details.append(f"imported Python/Go: {len(py_reports)}/{len(go_reports)}")
            failures = []
            if len(py_reports) != 2 or len(go_reports) != 2:
                failures.append("retro import counts are not both two")
            if "Imported 0 turn(s)" not in results["python-second"].stdout:
                failures.append("second Python retro was not idempotent")
            if "Imported 0 turn(s)" not in results["go-second"].stdout:
                failures.append("second Go retro was not idempotent")
            for go_report, py_report in zip(go_reports, py_reports):
                failures.extend(
                    shape_diffs(comparable_report(go_report), comparable_report(py_report))
                )
            if failures:
                return "fail", "; ".join(failures[:10]), details + failures[:14], evidence
            return "pass", "retro imported both turns once on both sides", details, evidence

        self.check("RETRO-01", "core", "Retro imports once and is idempotent", retro)

    def run_sigint_case(self) -> CheckResult:
        def run():
            py_root = self.python_root("main")
            py_runs = py_root / "muse-runs"
            go_runs = self.go_runs
            # Watch summary IDs because a running row has no report yet.
            py_before_ids, _ = load_index(py_runs)
            go_before_ids, _ = load_index(go_runs)
            baselines = {"py": set(py_before_ids), "go": set(go_before_ids)}

            def one(argv, cwd, env, runs, side):
                before_ids = baselines[side]
                proc = subprocess.Popen(
                    argv, cwd=str(cwd), env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                )
                new_id = None
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline and proc.poll() is None:
                    summaries, _ = load_index(runs)
                    fresh = set(summaries) - before_ids
                    if fresh:
                        new_id = sorted(fresh)[0]
                        break
                    time.sleep(0.25)
                time.sleep(3)
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)
                stdout, _ = proc.communicate(timeout=120)
                _, reports = load_index(runs)
                report = reports.get(new_id or "", {})
                return {
                    "run_id": new_id,
                    "process_exit": proc.returncode,
                    "status": report.get("status"),
                    "report_exit": report.get("exit_code"),
                    "keys": sorted(report),
                    "stdout_tail": tail(redact(stdout or "", env), 1200),
                }

            prompt = "write a very long essay about the sea"
            python = one(
                [str(py_root / "run-muse"), "--model", self.args.meta_model,
                 "--minimal", prompt],
                py_root / "work", self.python_env(), py_runs, "py")
            go = one(
                [str(self.go_binary), "--model", self.args.meta_model,
                 "--minimal", prompt],
                self.go_work, self.go_env(), go_runs, "go")
            details = [f"python: {python}", f"go: {go}"]
            ok = (
                python["process_exit"] == go["process_exit"] == 130
                and python["status"] == go["status"] == "interrupted"
                and python["report_exit"] == go["report_exit"]
                and python["keys"] == go["keys"]
            )
            if not ok:
                return "fail", "SIGINT outcomes differ", details, {"python": python, "go": go}
            return "pass", "both launchers recorded interrupted and exited 130", details, {
                "python": python, "go": go}

        return self.check("SIGINT-01", "live", "SIGINT records an interrupted Meta run", run)

    def wsl_guard_check(self) -> CheckResult:
        def run():
            osrelease = ""
            try:
                osrelease = Path("/proc/sys/kernel/osrelease").read_text(errors="replace")
            except OSError:
                pass
            is_wsl = bool(os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP")
                          or "microsoft" in osrelease.lower())
            if platform.system() != "Linux" or not is_wsl:
                return "skip", "not running in WSL, so the Windows binary guard was not staged", [], {}
            fake_dir_raw = self.args.wsl_fake_exe_dir
            if not fake_dir_raw:
                return (
                    "manual",
                    "supply --wsl-fake-exe-dir under /mnt to stage the guard safely",
                    ["The WSL session must approve writing the fake provider shim there."],
                    {},
                )
            fake_dir = Path(fake_dir_raw)
            if not str(fake_dir).startswith("/mnt/"):
                return "fail", "fake exe dir is not under /mnt, so the guard cannot be staged", [], {}
            fake_dir.mkdir(parents=True, exist_ok=True)
            marker = fake_dir / "executed.marker"
            if marker.exists():
                marker.unlink()
            created: list[Path] = []
            for name in ("claude", "codex"):
                path = fake_dir / name
                if path.exists():
                    return "fail", f"refusing to overwrite existing {path}", [], {}
                path.write_text(
                    "#!/bin/sh\n"
                    f"printf executed > \"{marker}\"\n"
                    "exit 99\n"
                )
                path.chmod(0o755)
                created.append(path)
            try:
                home = self.go_home_for("wsl-guard")
                before = snapshot_reports(home / "muse-runs")
                env = self.go_env(home, extra={
                    "PATH": str(fake_dir) + os.pathsep + self.base_env()["PATH"],
                    "WSL_DISTRO_NAME": os.environ.get("WSL_DISTRO_NAME", "LiveCheck"),
                    "MODEL_API_KEY": "dummy-live-check-not-a-real-key",
                })
                result = run_command(
                    [str(self.go_binary), "--provider", "claude-code",
                     "--model", "muse-wonder-1.0", "hi"],
                    self.go_work_for(home), env, timeout=120,
                )
                reports = new_reports(before, home / "muse-runs")
                report_error = reports[0].get("error") if reports else None
                evidence = {
                    "command": self.command_evidence("wsl-guard", result),
                    "report_error": report_error,
                    "marker_exists": marker.exists(),
                }
                if marker.exists():
                    return "fail", "the fake Windows binary executed", [], evidence
                if not isinstance(report_error, str) or "Windows binary" not in report_error:
                    return "fail", "the guard did not record the Windows binary message", [], evidence
                return "pass", "guard refused the /mnt binary before execution", [], evidence
            finally:
                for path in created:
                    try:
                        path.unlink()
                    except OSError:
                        pass
                try:
                    marker.unlink()
                except OSError:
                    pass

        return self.check("WSL-GUARD-01", "core", "WSL Windows binary guard", run)

    def manual(self, check_id: str, tier: str, title: str, instruction: str) -> CheckResult:
        result = CheckResult(check_id, tier, title, "manual", instruction,
                             started_at=utc_now(), finished_at=utc_now())
        return self.record(result)

    def close(self) -> None:
        for home in list(self.go_homes.values()):
            try:
                self.stop_verified_server(home)
            except (OSError, ProcessLookupError):
                pass

    def write_outputs(self) -> tuple[Path, Path]:
        finished = utc_now()
        payload = {
            "schema_version": 1,
            "started_at": self.started_at,
            "finished_at": finished,
            "tier": self.args.tier,
            "environment": self.environment,
            "checks": [asdict(item) for item in self.results],
        }
        json_path = self.output_dir / "results.json"
        json_path.write_text(json.dumps(payload, indent=2, default=str) + "\n")
        counts: dict[str, int] = {}
        for item in self.results:
            counts[item.status] = counts.get(item.status, 0) + 1
        lines = [
            "# Live parity results",
            "",
            f"Started: {self.started_at}  ",
            f"Finished: {finished}  ",
            f"Tier: `{self.args.tier}`",
            "",
            "## Counts",
            "",
        ]
        for status in ("pass", "fail", "error", "skip", "manual"):
            lines.append(f"- {status}: {counts.get(status, 0)}")
        lines.extend(["", "## Checks", "", "| ID | Tier | Result | Summary |", "| -- | ---- | ------ | ------- |"])
        for item in self.results:
            summary = item.summary.replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {item.check_id} | {item.tier} | {item.status} | {summary} |")
        lines.extend(["", "## Failures and manual follow-up", ""])
        follow = [item for item in self.results if item.status in {"fail", "error", "manual"}]
        if not follow:
            lines.append("None.")
        for item in follow:
            lines.append(f"### {item.check_id}: {item.title}")
            lines.append("")
            lines.append(item.summary)
            for detail in item.details:
                lines.append(f"- {detail}")
            lines.append("")
        lines.extend([
            "## Evidence",
            "",
            "The full machine-readable record is `results.json` in this directory. Command logs sit under `logs/`.",
            "Secret environment values are redacted from captured command output. Presence booleans may be recorded, values never are.",
            "",
        ])
        summary_path = self.output_dir / "summary.md"
        summary_path.write_text("\n".join(lines))
        return json_path, summary_path

    def tier_at_least(self, wanted: str) -> bool:
        order = {"smoke": 0, "core": 1, "live": 2, "paid": 3}
        return order[self.args.tier] >= order[wanted]

    def argv_pair(self, *args: str) -> tuple[list[str], list[str]]:
        py_root = self.python_root("main")
        return [str(py_root / "run-muse"), *args], [str(self.go_binary), *args]

    def unit_suite_checks(self) -> None:
        def go_suites():
            vet = run_command(["go", "vet", "./..."], self.repo, self.base_env(), timeout=600)
            tests = run_command(["go", "test", "./..."], self.repo, self.base_env(), timeout=900)
            evidence = {
                "vet": self.command_evidence("unit-go-vet", vet),
                "test": self.command_evidence("unit-go-test", tests),
            }
            if vet.exit_code != 0 or tests.exit_code != 0:
                return "fail", "Go vet or tests failed", [], evidence
            return "pass", "Go vet and tests passed", [], evidence

        def python_suite():
            root = self.python_root("main")
            result = run_command(
                ["python3", "tests/test_tool.py"], root, self.python_env(), timeout=900
            )
            evidence = {"command": self.command_evidence("unit-python", result)}
            if result.exit_code != 0:
                return "fail", "Python test suite failed", [], evidence
            return "pass", "Python test suite passed", [], evidence

        self.check("UNIT-GO", "setup", "Go vet and test suites", go_suites)
        self.check("UNIT-PY", "setup", "Python test suite in isolated copy", python_suite)

    def paid_pair(self, check_id: str, title: str, args: list[str]) -> CheckResult:
        python_argv, go_argv = self.argv_pair(*args)
        return self.run_pair(check_id, "paid", title, python_argv, go_argv, timeout=600)

    def run_all(self) -> int:
        try:
            self.setup()
        except Exception as exc:
            result = CheckResult(
                "SETUP", "setup", "Harness setup", "error",
                f"{type(exc).__name__}: {exc}", started_at=utc_now(), finished_at=utc_now())
            self.record(result)
            self.write_outputs()
            return 2
        try:
            self.environment_check()
            if self.args.run_unit_suites:
                self.unit_suite_checks()

            python_argv, go_argv = self.argv_pair("--provider", "echo", "parity echo check")
            self.run_pair("ECHO-01", "smoke", "Echo pair", python_argv, go_argv,
                          compare_stdout=True)
            self.cross_read_check("main", "main", "main")

            if self.tier_at_least("core"):
                self.server_lifecycle_check()
                self.foreign_port_check()
                manifest = {
                    "prompts": [
                        {"name": "ping", "prompt": "say pong", "provider": "echo",
                         "checks": {"reply_contains": ["pong"]}},
                        {"name": "skipme", "prompt": "never", "provider": "echo", "skip": True},
                    ],
                    "settings": {"repeat": 1},
                }
                manifest_path = self.work_root / "live-suite.json"
                manifest_path.write_text(json.dumps(manifest))
                python_argv, go_argv = self.argv_pair("--suite", str(manifest_path))
                self.run_pair("SUITE-01", "core", "Echo suite pair", python_argv, go_argv,
                              compare_stdout=True)
                compare_env = {"COMPARE_META": "echo:echo,echo:echo"}
                python_argv, go_argv = self.argv_pair("--compare", "meta", "parity compare hi")
                self.run_pair("COMPARE-01", "core", "Echo compare pair", python_argv, go_argv,
                              compare_stdout=True, extra_env=compare_env)
                self.watch_retro_checks()
                self.wsl_guard_check()

            if self.tier_at_least("live"):
                python_argv, go_argv = self.argv_pair(
                    "--model", self.args.meta_model, "--minimal", "what is 2+2")
                self.run_pair("META-01", "live", "Meta minimal pair", python_argv, go_argv)
                python_argv, go_argv = self.argv_pair(
                    "--model", self.args.meta_model,
                    "Use Bash to run: python3 -c 'print(2+2)'")
                self.run_pair("META-02", "live", "Meta tool pair", python_argv, go_argv)
                python_argv, go_argv = self.argv_pair(
                    "--model", self.args.meta_model,
                    "--timeout", "1", "--minimal", "write a very long essay about the sea")
                self.run_pair("META-03", "live", "Meta timeout pair", python_argv, go_argv,
                              expected_exit=1)
                self.run_sigint_case()

            if self.args.tier == "paid":
                providers = {
                    item.strip() for item in self.args.paid_providers.split(",") if item.strip()
                }
                if not self.args.allow_paid:
                    self.record(CheckResult(
                        "PAID-GATE", "paid", "Paid provider authorization", "skip",
                        "paid tier requested without --allow-paid, so no paid run started",
                        started_at=utc_now(), finished_at=utc_now()))
                else:
                    if "claude-code" in providers:
                        self.paid_pair(
                            "PAID-CC-META", "Claude Code with a Meta model",
                            ["--provider", "claude-code", "--model", self.args.claude_meta_model,
                             "Reply with exactly: pong"])
                        self.paid_pair(
                            "PAID-CC-ANTHROPIC", "Claude Code with a Claude model and Bash",
                            ["--provider", "claude-code", "--model", self.args.claude_anthropic_model,
                             "Use Bash to run: python3 -c 'print(2+2)'"])
                    if "anthropic" in providers:
                        self.paid_pair(
                            "PAID-API-META", "Direct API with a Meta model",
                            ["--provider", "anthropic", "--model", self.args.anthropic_meta_model,
                             "Reply with exactly: pong"])
                        self.paid_pair(
                            "PAID-API-CLAUDE", "Direct API with a Claude model",
                            ["--provider", "anthropic", "--model", self.args.anthropic_claude_model,
                             "Reply with exactly: pong"])
                    if "codex" in providers:
                        skip_reason = codex_skip_reason(
                            self.args.codex_model, shutil.which("codex"))
                        if skip_reason:
                            for check_id, title in (
                                    ("PAID-CODEX-TEXT", "Codex text task"),
                                    ("PAID-CODEX-TOOL", "Codex workspace task")):
                                self.record(CheckResult(
                                    check_id, "paid", title, "skip", skip_reason,
                                    started_at=utc_now(), finished_at=utc_now()))
                        else:
                            codex_model_args = ["--provider", "codex",
                                                "--model", self.args.codex_model]
                            self.paid_pair(
                                "PAID-CODEX-TEXT", "Codex text task",
                                codex_model_args + ["Reply with exactly: pong"])
                            self.paid_pair(
                                "PAID-CODEX-TOOL", "Codex workspace task",
                                codex_model_args + ["Use the shell to run: printf 4"])

            if self.tier_at_least("live"):
                self.cross_read_check("final", "main", "main")

            self.manual(
                "MANUAL-BROWSER", "core", "Browser visual confirmation",
                "Confirm with your own eyes that a run opened the dashboard in the host browser, or paste the printed URL there and confirm it loads.")
            self.manual(
                "MANUAL-CTRL-C", "live", "Physical Ctrl+C keypress",
                "The harness sends SIGINT programmatically in the live tier. A physical terminal keypress during one interactive run still needs a human.")
            self.manual(
                "MANUAL-PAGE-DELETE", "core", "Delete through the page",
                "Delete one disposable run by clicking in the dashboard. The harness proves API delete only.")
        finally:
            self.close()
            json_path, summary_path = self.write_outputs()
            print(f"results: {json_path}")
            print(f"summary: {summary_path}")
        return 1 if any(item.status in {"fail", "error"} for item in self.results) else 0


def codex_skip_reason(model: str, binary: str | None) -> str | None:
    """Why the Codex paid pairs cannot run here, or None if they can.

    Both launchers refuse Codex without an explicit model so the
    recorded run always names what was measured. A machine with
    no model configured or no codex binary has nothing to compare,
    so the harness skips those pairs instead of failing them.
    """
    if binary is None:
        return "codex binary not found on PATH"
    if not model:
        return "no Codex model configured, pass --codex-model or set BENCH_CODEX_MODEL"
    return None


def self_test() -> int:
    defaults = parse_args([])
    assert defaults.meta_model == "muse-ember-1.0"
    assert defaults.claude_meta_model == "muse-ember-1.0"
    assert defaults.anthropic_meta_model == "muse-ember-1.0"
    left = {"status": "completed", "calls": [{"input_tokens": 3}], "error": None}
    right = {"status": "completed", "calls": [{"input_tokens": "3"}], "extra": 1}
    assert shape_diffs(left, right)
    assert not shape_diffs({"a": [1, 2]}, {"a": [9]})
    assert exact_diffs({"x": 1.0}, {"x": 1}) == []
    assert exact_diffs({"x": None}, {}) == []
    assert normalize_stdout("run 20260101-120000-abcdef took 12s", {}) == "run RUNID took Ns"
    secret_env = {"META_API_KEY": "secret-value"}
    assert "secret-value" not in redact("token secret-value", secret_env)
    assert codex_skip_reason("some-model", "/usr/bin/codex") is None
    assert "BENCH_CODEX_MODEL" in codex_skip_reason("", "/usr/bin/codex")
    assert "PATH" in codex_skip_reason("some-model", None)
    saved_codex_model = os.environ.get("BENCH_CODEX_MODEL")
    os.environ["BENCH_CODEX_MODEL"] = "env-model"
    try:
        assert parse_args([]).codex_model == "env-model"
        assert parse_args(["--codex-model", "flag-model"]).codex_model == "flag-model"
    finally:
        if saved_codex_model is None:
            del os.environ["BENCH_CODEX_MODEL"]
        else:
            os.environ["BENCH_CODEX_MODEL"] = saved_codex_model
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        assert ensure_under(root / "child", root, "child") == (root / "child").resolve()
        try:
            ensure_under(root.parent, root, "parent")
        except ValueError:
            pass
        else:
            raise AssertionError("ensure_under accepted a parent path")
    print("live_check self-test: PASS")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--work-root", default=None,
                        help="isolated scratch root (default: a fresh temp directory)")
    parser.add_argument("--output-dir", default=None,
                        help="evidence directory, under the work root by default")
    parser.add_argument("--go-bin", default=None,
                        help="candidate binary path or name (default: build from source)")
    parser.add_argument("--python-root", default=None,
                        help="pre-isolated Python tree under the work root")
    parser.add_argument("--port", type=int, default=0, help="primary UI test port (default: free)")
    parser.add_argument("--tier", choices=("smoke", "core", "live", "paid"), default="core")
    parser.add_argument("--run-unit-suites", action="store_true")
    parser.add_argument("--allow-paid", action="store_true",
                        help="required before the paid tier can start any paid run")
    parser.add_argument("--paid-providers", default="anthropic,claude-code,codex")
    parser.add_argument("--meta-model", default="muse-ember-1.0",
                        help="small Meta model for live-tier subject runs")
    parser.add_argument("--claude-meta-model", default="muse-ember-1.0")
    parser.add_argument("--claude-anthropic-model", default="claude-sonnet-5-5")
    parser.add_argument("--anthropic-meta-model", default="muse-ember-1.0")
    parser.add_argument("--anthropic-claude-model", default="claude-sonnet-5-5")
    parser.add_argument("--codex-model", default=os.environ.get("BENCH_CODEX_MODEL", ""),
                        help="Codex model for the paid pairs (default: BENCH_CODEX_MODEL)")
    parser.add_argument("--wsl-fake-exe-dir", default=None,
                        help="operator-approved directory under /mnt for guard staging")
    parser.add_argument("--self-test", action="store_true")
    parsed = parser.parse_args(argv)
    if not parsed.work_root:
        parsed.work_root = tempfile.mkdtemp(prefix="meta-benchmark-live-")
    if not parsed.output_dir:
        parsed.output_dir = str(Path(parsed.work_root) / "results")
    return parsed


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.self_test:
        return self_test()
    harness = Harness(args)
    return harness.run_all()


if __name__ == "__main__":
    raise SystemExit(main())

