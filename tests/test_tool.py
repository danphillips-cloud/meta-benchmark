#!/usr/bin/env python3
"""Fixture tests for the meta-benchmark tool. Stdlib only.

Run: python3 test_tool.py
Covers run-muse's session-log harvest and timeline, the UI server's
run selection, timeline loading, error scoping, and overhead clamp,
the local-host check, stale running runs, Ctrl+C handling, the
per-provider default model, Anthropic response parsing, the
delete guard for running runs, endpoint routing, the Claude Code
stream parser, compare round order, API-total model time, dotenv
loading, the BENCH_CLAUDE_MODEL default, the --repeat check, the
terminal compare modes, the paid-run notice, and timeout defaults.
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
# The repo root: run-muse, lib/, web/ and frontend/ live there.
ROOT = HERE.parent

# Tests never start the UI, so say so once here: this keeps "UI:"
# lines out of the test output. Tests that exercise the UI pointer
# opt back out locally.
os.environ.setdefault("RUN_MUSE_NO_UI", "1")


def load(name, path):
    spec = importlib.util.spec_from_loader(name, SourceFileLoader(name, str(path)))
    mod = importlib.util.module_from_spec(spec)
    # Importing the launcher must never read local credentials.
    original_is_file = Path.is_file
    with mock.patch.object(Path, "is_file", lambda p: False
                           if p.name == ".env" else original_is_file(p)):
        spec.loader.exec_module(mod)
    return mod


run_muse = load("run_muse", ROOT / "run-muse")
server = load("muse_ui_server", ROOT / "lib" / "server.py")
claude_stream = load("claude_stream", ROOT / "lib" / "claude_stream.py")
pricing = load("pricing", ROOT / "lib" / "pricing.py")

# Tests never query the real allowance. Capture returns None here.
# Tests that need a snapshot patch it back locally.
_real_capture_allowance_start = run_muse._capture_allowance_start
run_muse._capture_allowance_start = lambda: None

SESSION_RECORD = {
    "recorded_at": 1792791769858843,
    "payload_type": "runtime.session",
    "payload": {"kind": "run", "event": {
        "kind": "model_completed",
        "duration_ms": 10474,
        "usage": {"input_tokens": 31651, "output_tokens": 35,
                  "cached_tokens": 0, "reasoning_tokens": 25},
    }},
}


class HarvestTest(unittest.TestCase):
    def test_harvest_and_timeline_from_session_log(self):
        with tempfile.TemporaryDirectory() as td:
            sid = "test-session-1"
            log = Path(td) / sid / "session.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text(json.dumps(SESSION_RECORD) + "\n"
                           + json.dumps({"recorded_at": 1792791769858843 + 5_000_000,
                                         "payload_type": "session.end",
                                         "payload": {"kind": "session_end"}}) + "\n")
            old = os.environ.get("MUSE_SESSIONS_DIR")
            os.environ["MUSE_SESSIONS_DIR"] = td
            try:
                calls = run_muse.harvest_calls(sid)
                timeline = run_muse.build_timeline(sid, 16001)
            finally:
                if old is None:
                    os.environ.pop("MUSE_SESSIONS_DIR", None)
                else:
                    os.environ["MUSE_SESSIONS_DIR"] = old
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["duration_ms"], 10474)
            self.assertEqual(calls[0]["input_tokens"], 31651)
            self.assertEqual(calls[0]["output_tokens"], 35)
            self.assertEqual(timeline[0]["wire_ms"], 10474)
            self.assertEqual(timeline[0]["duration_ms"], 5000)

    def test_missing_session_returns_empty(self):
        self.assertEqual(run_muse.harvest_calls("no-such-session"), [])


class LogParsingFixTest(unittest.TestCase):
    def test_out_of_order_log_parses_like_ordered(self):
        # The shuffled fixture is the retry fixture reversed, so
        # file order and sequence order disagree on every line.
        log = run_muse.muse_log
        ordered = HERE / "fixtures" / "session-retry.jsonl"
        shuffled = HERE / "fixtures" / "session-out-of-order.jsonl"
        ordered_calls, ordered_tl = log.live_calls_from_records(
            log.read_records(ordered))
        shuffled_calls, shuffled_tl = log.live_calls_from_records(
            log.read_records(shuffled))
        self.assertEqual(shuffled_calls, ordered_calls)
        self.assertEqual(shuffled_tl, ordered_tl)
        self.assertTrue(all(t["duration_ms"] >= 0
                            for t in shuffled_tl[:-1]))
        # The last step has nothing after it: unknown, not 0.
        self.assertIsNone(shuffled_tl[-1]["duration_ms"])
        with tempfile.TemporaryDirectory() as td:
            sid = "test-session-order"
            target = Path(td) / sid / "session.jsonl"
            target.parent.mkdir(parents=True)
            target.write_text(shuffled.read_text())
            old = os.environ.get("MUSE_SESSIONS_DIR")
            os.environ["MUSE_SESSIONS_DIR"] = td
            try:
                timeline = log.build_timeline(sid, 0)
            finally:
                if old is None:
                    os.environ.pop("MUSE_SESSIONS_DIR", None)
                else:
                    os.environ["MUSE_SESSIONS_DIR"] = old
        self.assertEqual(timeline, ordered_tl)

    def _running_setup(self, td):
        sessions = Path(td) / "sessions"
        sid = "test-session-poll"
        log_file = sessions / sid / "session.jsonl"
        log_file.parent.mkdir(parents=True)
        log_file.write_text(
            (HERE / "fixtures" / "session-retry.jsonl").read_text())
        runs = Path(td) / "muse-runs"
        (runs / "run-live").mkdir(parents=True)
        run = {"run_id": "run-live",
               "at": datetime.now(timezone.utc).isoformat(),
               "prompt": "hi", "model": "m", "provider": "meta",
               "session_id": sid, "status": "running",
               "timeout_seconds": 1800, "exit_code": None,
               "error": None, "reply": "", "wall_ms": None,
               "calls": []}
        (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
        return sessions, sid, log_file, runs

    def test_selected_log_parsed_once_per_poll(self):
        with tempfile.TemporaryDirectory() as td:
            sessions, sid, log_file, runs = self._running_setup(td)
            old_env = os.environ.get("MUSE_SESSIONS_DIR")
            old_index = server.INDEX
            os.environ["MUSE_SESSIONS_DIR"] = str(sessions)
            server.INDEX = runs / "index.jsonl"
            server._SESSION_LOG_CACHE.clear()
            server._LOG_RECORDS_CACHE.clear()
            real = server.muse_log.read_records
            calls = []

            def counting(path):
                calls.append(str(path))
                return real(path)

            try:
                with mock.patch.object(server.muse_log,
                                       "read_records", counting):
                    data = server.read_logs("run-live")
            finally:
                server.INDEX = old_index
                if old_env is None:
                    os.environ.pop("MUSE_SESSIONS_DIR", None)
                else:
                    os.environ["MUSE_SESSIONS_DIR"] = old_env
                server._SESSION_LOG_CACHE.clear()
                server._LOG_RECORDS_CACHE.clear()
            self.assertEqual(data["selected"], "run-live")
            self.assertEqual(len(calls), 1, calls)

    def test_deleted_log_still_answers(self):
        import http.client
        import threading
        from http.server import HTTPServer
        with tempfile.TemporaryDirectory() as td:
            sessions, sid, log_file, runs = self._running_setup(td)
            old_env = os.environ.get("MUSE_SESSIONS_DIR")
            old_index = server.INDEX
            old_port = server.PORT
            os.environ["MUSE_SESSIONS_DIR"] = str(sessions)
            server.INDEX = runs / "index.jsonl"
            server._SESSION_LOG_CACHE.clear()
            server._LOG_RECORDS_CACHE.clear()
            httpd = HTTPServer(("127.0.0.1", 0), server.Handler)
            server.PORT = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever,
                                      daemon=True)
            thread.start()
            try:
                primed = server.read_logs("run-live")
                self.assertEqual(primed["selected"], "run-live")
                self.assertIn(sid, server._SESSION_LOG_CACHE)
                log_file.unlink()
                after = server.read_logs("run-live")
                self.assertEqual(len(after["sessions"]), 1)
                conn = http.client.HTTPConnection(
                    "127.0.0.1", server.PORT, timeout=5)
                conn.request("GET", "/api/logs",
                             headers={"Host":
                                      f"127.0.0.1:{server.PORT}"})
                resp = conn.getresponse()
                body = resp.read()
                conn.close()
                self.assertEqual(resp.status, 200)
                self.assertEqual(json.loads(body)["selected"],
                                 "run-live")
                self.assertNotIn(sid, server._SESSION_LOG_CACHE)
            finally:
                httpd.shutdown()
                httpd.server_close()
                server.PORT = old_port
                server.INDEX = old_index
                if old_env is None:
                    os.environ.pop("MUSE_SESSIONS_DIR", None)
                else:
                    os.environ["MUSE_SESSIONS_DIR"] = old_env
                server._SESSION_LOG_CACHE.clear()
                server._LOG_RECORDS_CACHE.clear()


class ReadLogsTest(unittest.TestCase):
    def test_selection_scopes_events_and_loads_timeline(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-a").mkdir(parents=True)
            (runs / "run-b").mkdir(parents=True)
            base = {"model": "muse-wonder-full-1.0", "provider": "meta",
                    "exit_code": 0, "error": None}
            run_a = dict(base, run_id="run-a", at="2026-01-01T00:00:00+00:00",
                         prompt="first", reply="1", wall_ms=100,
                         calls=[{"duration_ms": 80, "input_tokens": 10,
                                 "output_tokens": 2}])
            run_b = dict(base, run_id="run-b", at="2026-01-02T00:00:00+00:00",
                         prompt="second", reply="2", wall_ms=200,
                         calls=[{"duration_ms": 150, "input_tokens": 20,
                                 "output_tokens": 3}])
            (runs / "run-a" / "report.json").write_text(json.dumps(
                dict(run_a, timeline=[{"operation": "step-a", "duration_ms": 5}])))
            (runs / "run-b" / "report.json").write_text(json.dumps(
                dict(run_b, timeline=[{"operation": "step-b", "duration_ms": 7}])))
            (runs / "index.jsonl").write_text(
                json.dumps(run_a) + "\n" + json.dumps(run_b) + "\n")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                latest = server.read_logs()
                picked = server.read_logs("run-a")
            finally:
                server.INDEX = old
            self.assertEqual(latest["selected"], "run-b")
            self.assertEqual([s["run_id"] for s in latest["sessions"]],
                             ["run-b", "run-a"])
            self.assertEqual(picked["prompt"], "first")
            self.assertEqual(picked["events"][0]["wire_ms"], 80)
            self.assertEqual(picked["timeline"][0]["operation"], "step-a")


class HostCheckTest(unittest.TestCase):
    def test_cross_site_and_rebinding_requests_rejected(self):
        import http.client
        import threading
        from http.server import HTTPServer
        old_port = server.PORT
        httpd = HTTPServer(("127.0.0.1", 0), server.Handler)
        server.PORT = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            def get(headers):
                conn = http.client.HTTPConnection("127.0.0.1", server.PORT, timeout=5)
                conn.request("GET", "/api/logs", headers=headers)
                resp = conn.getresponse()
                resp.read()
                conn.close()
                return resp.status
            port = server.PORT
            self.assertEqual(get({"Host": f"127.0.0.1:{port}"}), 200)
            self.assertEqual(get({"Host": f"localhost:{port}"}), 200)
            self.assertEqual(get({"Host": "evil.example"}), 403)
            self.assertEqual(get({"Host": f"127.0.0.1:{port}",
                                  "Origin": "https://evil.example"}), 403)
            # Cross-site POST to /api/delete must also be rejected.
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("POST", "/api/delete", body='{"run_id":"x"}',
                         headers={"Host": f"127.0.0.1:{port}",
                                  "Origin": "https://evil.example",
                                  "Content-Type": "application/json"})
            resp = conn.getresponse()
            resp.read()
            conn.close()
            self.assertEqual(resp.status, 403)
        finally:
            httpd.shutdown()
            httpd.server_close()
            server.PORT = old_port


class StaticFilesTest(unittest.TestCase):
    def test_static_files_and_spa_fallback(self):
        import http.client
        import threading
        from http.server import HTTPServer
        old_port = server.PORT
        httpd = HTTPServer(("127.0.0.1", 0), server.Handler)
        server.PORT = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            def get(path, headers=None):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", server.PORT, timeout=5)
                conn.request("GET", path, headers=headers or
                             {"Host": f"127.0.0.1:{server.PORT}"})
                resp = conn.getresponse()
                body = resp.read()
                ctype = resp.getheader("Content-Type") or ""
                conn.close()
                return resp.status, ctype, body
            shell = (ROOT / "web" / "index.html").read_bytes()
            for path in ("/", "/index.html", "/runs/20260101-abc",
                         "/compare/set1", "/timeline/run-a",
                         "/some/deep/link"):
                status, ctype, body = get(path)
                self.assertEqual(status, 200, path)
                self.assertIn("text/html", ctype, path)
                self.assertEqual(body, shell, path)
            status, ctype, body = get("/app.js")
            self.assertEqual(status, 200)
            self.assertIn("javascript", ctype)
            self.assertEqual(body, (ROOT / "web" / "app.js").read_bytes())
            self.assertTrue(body)
            status, ctype, body = get("/style.css")
            self.assertEqual(status, 200)
            self.assertIn("text/css", ctype)
            self.assertEqual(body, (ROOT / "web" / "style.css").read_bytes())
            self.assertTrue(body)
            status, ctype, body = get("/api/logs")
            self.assertEqual(status, 200)
            self.assertIn("application/json", ctype)
            self.assertIn(b'"sessions"', body)
            status, _, _ = get("/api/nope")
            self.assertEqual(status, 404)
            status, _, _ = get("/app.js", {"Host": "evil.example"})
            self.assertEqual(status, 403)
        finally:
            httpd.shutdown()
            httpd.server_close()
            server.PORT = old_port


class PortHeldTest(unittest.TestCase):
    def test_foreign_server_on_port_prints_message_and_starts_nothing(self):
        # A plain http.server on a random free port is another app:
        # ensure_ui must name the port, start no server and open no tab.
        # Never the default port: tests must not touch a real UI.
        import http.server
        import threading
        httpd = http.server.HTTPServer(
            ("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        old_port, old_url = run_muse.PORT, run_muse.UI_URL
        run_muse.PORT = port
        run_muse.UI_URL = f"http://127.0.0.1:{port}/"
        started, opened = [], []
        try:
            with mock.patch.dict(os.environ):
                os.environ.pop("RUN_MUSE_NO_UI", None)
                with mock.patch.object(run_muse, "start_ui",
                                       lambda: started.append(1)), \
                        mock.patch.object(run_muse.subprocess, "run",
                                          lambda *a, **k: opened.append(a)), \
                        mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                    run_muse.ensure_ui()
                    # No UI line may point at the other app.
                    enabled = run_muse.ui_enabled()
                    suffix = run_muse._ui_suffix()
        finally:
            run_muse.PORT, run_muse.UI_URL = old_port, old_url
            run_muse._ui_blocked = False
            httpd.shutdown()
            httpd.server_close()
        self.assertIn(f"Port {port} is in use by another app", err.getvalue())
        self.assertIn(f"PORT={port + 1} ./run-muse", err.getvalue())
        self.assertEqual(started, [])
        self.assertEqual(opened, [])
        self.assertFalse(enabled)
        self.assertEqual(suffix, "")

    def test_bad_port_gives_plain_message_not_traceback(self):
        old_port, old_url = run_muse.PORT, run_muse.UI_URL
        try:
            with mock.patch.dict(os.environ, {"PORT": "abc"}), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(run_muse._use_port(), 2)
                self.assertIn("PORT", out.getvalue())
        finally:
            run_muse.PORT, run_muse.UI_URL = old_port, old_url

    def test_good_port_updates_url(self):
        old_port, old_url = run_muse.PORT, run_muse.UI_URL
        try:
            with mock.patch.dict(os.environ, {"PORT": "9999"}):
                self.assertEqual(run_muse._use_port(), 0)
                self.assertEqual(run_muse.PORT, 9999)
                self.assertEqual(run_muse.UI_URL, "http://127.0.0.1:9999/")
        finally:
            run_muse.PORT, run_muse.UI_URL = old_port, old_url

    def test_server_bad_port_gives_plain_message_not_traceback(self):
        old_port = server.PORT
        try:
            with mock.patch.dict(os.environ, {"PORT": "abc"}), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(server._use_port(), 2)
                self.assertIn("PORT must be a whole number",
                              out.getvalue())
            self.assertEqual(server.PORT, old_port)
        finally:
            server.PORT = old_port

    def test_server_good_port_is_used(self):
        import socket
        old_port = server.PORT
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            free_port = probe.getsockname()[1]
        try:
            with mock.patch.dict(os.environ, {"PORT": str(free_port)}):
                self.assertEqual(server._use_port(), 0)
                self.assertEqual(server.PORT, free_port)
        finally:
            server.PORT = old_port

    def test_server_main_exits_plainly_on_bad_port(self):
        import subprocess
        env = {k: v for k, v in os.environ.items()}
        env["PORT"] = "abc"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "lib" / "server.py")],
            capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("PORT must be a whole number", proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)

    def test_foreign_process_found_on_restart_opens_no_tab(self):
        # Our server answered with an old version, but the pid on the
        # port is not ours: no signal, no restart, no tab, no UI line.
        opened, killed = [], []
        logs = {"version": -1}
        try:
            with mock.patch.dict(os.environ):
                os.environ.pop("RUN_MUSE_NO_UI", None)
                with mock.patch.object(run_muse, "fetch_ui_logs", lambda: logs), \
                        mock.patch.object(run_muse, "_pids_on_port", lambda port: ["4242"]), \
                        mock.patch.object(run_muse, "_pid_cmdline", lambda pid: "python3 -m http.server"), \
                        mock.patch.object(run_muse, "_pid_cwd", lambda pid: "/elsewhere"), \
                        mock.patch.object(run_muse, "start_ui", lambda: killed.append("start")), \
                        mock.patch.object(run_muse.subprocess, "run",
                                          lambda *a, **k: opened.append(a)), \
                        mock.patch("sys.stderr", new_callable=io.StringIO), \
                        mock.patch("sys.stdout", new_callable=io.StringIO):
                    run_muse.ensure_ui()
                    enabled = run_muse.ui_enabled()
        finally:
            run_muse._ui_blocked = False
        self.assertEqual(opened, [])
        self.assertEqual(killed, [])
        self.assertFalse(enabled)

    def test_page_already_running_still_opens_a_tab(self):
        # A server left up by an earlier run answers with the current
        # version. The page still opens, so every run shows the page.
        opened, started = [], []
        logs = {"version": run_muse.ui_version()}
        try:
            with mock.patch.dict(os.environ):
                os.environ.pop("RUN_MUSE_NO_UI", None)
                with mock.patch.object(run_muse, "fetch_ui_logs", lambda: logs), \
                        mock.patch.object(run_muse, "start_ui",
                                          lambda: started.append(1)), \
                        mock.patch.object(run_muse.sys, "platform", "darwin"), \
                        mock.patch.object(run_muse.subprocess, "run",
                                          lambda *a, **k: opened.append(a[0])):
                    run_muse.ensure_ui()
        finally:
            run_muse._ui_blocked = False
        self.assertEqual(started, [])
        self.assertEqual(opened, [["open", run_muse.UI_URL]])


class StaleRunningTest(unittest.TestCase):
    def test_old_running_without_report_is_not_running(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-old").mkdir(parents=True)
            run = {"run_id": "run-old", "at": "2020-01-01T00:00:00+00:00",
                   "prompt": "stuck", "model": "m", "provider": "meta",
                   "session_id": None, "context_mode": "full",
                   "comparison_id": None, "status": "running",
                   "timeout_seconds": 1800, "wall_ms": None,
                   "exit_code": None, "reply": "", "calls": [],
                   "metrics_unavailable": False, "error": None}
            (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                data = server.read_logs()
            finally:
                server.INDEX = old
            self.assertNotEqual(data["status"], "running")
            self.assertEqual(data["sessions"][0]["status"], "interrupted")


class InterruptTest(unittest.TestCase):
    def test_keyboard_interrupt_writes_final_status(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            old_runs, old_fn = run_muse.RUNS, run_muse.run_anthropic
            run_muse.RUNS = runs
            run_muse.run_anthropic = lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt())
            try:
                report = run_muse.run_prompt("hi", provider="anthropic",
                                             model="m", timeout=1800)
            finally:
                run_muse.RUNS, run_muse.run_anthropic = old_runs, old_fn
            self.assertEqual(report["status"], "interrupted")
            entries = [json.loads(l) for l in (runs / "index.jsonl").read_text().splitlines()]
            self.assertEqual(entries[-1]["status"], "interrupted")
            self.assertTrue((runs / report["run_id"] / "report.json").is_file())


class DefaultModelTest(unittest.TestCase):
    def test_default_model_is_per_provider(self):
        with mock.patch.dict(os.environ,
                             {"MUSE_MODEL": "meta-sentinel",
                              "BENCH_CLAUDE_MODEL": "claude-sentinel",
                              "ANTHROPIC_MODEL": "muse-wonder-1.0"}):
            self.assertEqual(run_muse.default_model("meta"), "meta-sentinel")
            self.assertEqual(run_muse.default_model("anthropic"),
                             "claude-sentinel")
            self.assertEqual(run_muse.default_model("claude-code"),
                             "claude-sentinel")
            self.assertEqual(
                run_muse.parse_compare_models(
                    "meta, anthropic, meta:custom-meta, anthropic:custom-claude"),
                [("meta", "meta-sentinel"), ("anthropic", "claude-sentinel"),
                 ("meta", "custom-meta"), ("anthropic", "custom-claude")])

    def test_anthropic_model_env_does_not_change_default(self):
        # Meta's Claude Code setup exports ANTHROPIC_MODEL for a Meta
        # model. That name must not become this tool's Claude default.
        with mock.patch.dict(os.environ,
                             {"ANTHROPIC_MODEL": "muse-wonder-1.0"}):
            os.environ.pop("BENCH_CLAUDE_MODEL", None)
            self.assertNotEqual(run_muse.default_model("anthropic"),
                                "muse-wonder-1.0")
            self.assertNotEqual(run_muse.default_model("claude-code"),
                                "muse-wonder-1.0")


class AnthropicTest(unittest.TestCase):
    def test_cache_tokens_stop_reason_and_max_tokens(self):
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({
                    "model": "claude-test", "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": "4"}],
                    "usage": {"input_tokens": 13, "output_tokens": 14,
                              "cache_read_input_tokens": 25},
                }).encode()

        def fake_urlopen(req, timeout=None):
            captured["body"] = json.loads(req.data.decode())
            return FakeResponse()

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ,
                                 {"ANTHROPIC_API_KEY": "test-key",
                                  "ANTHROPIC_MAX_TOKENS": "1234"}):
                with mock.patch.object(run_muse.urllib.request,
                                       "urlopen", fake_urlopen):
                    result = run_muse.run_anthropic("hi", Path(td),
                                                    "claude-test", 30)
        self.assertEqual(captured["body"]["max_tokens"], 1234)
        self.assertEqual(result["calls"][0]["cached_tokens"], 25)
        self.assertEqual(result["calls"][0]["stop_reason"], "end_turn")
        self.assertEqual(result["reply"], "4")


class ErrorScopeTest(unittest.TestCase):
    def test_errors_scoped_to_selected_run(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-a").mkdir(parents=True)
            (runs / "run-b").mkdir(parents=True)
            base = {"model": "m", "provider": "meta", "reply": "",
                    "wall_ms": 100, "calls": []}
            run_a = dict(base, run_id="run-a", at="2026-01-01T00:00:00+00:00",
                         prompt="first", exit_code=1, error="boom-a")
            run_b = dict(base, run_id="run-b", at="2026-01-02T00:00:00+00:00",
                         prompt="second", exit_code=1, error="boom-b")
            (runs / "index.jsonl").write_text(
                json.dumps(run_a) + "\n" + json.dumps(run_b) + "\n")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                picked = server.read_logs("run-a")
            finally:
                server.INDEX = old
            self.assertEqual([e["error_type"] for e in picked["errors"]],
                             ["boom-a"])
            self.assertEqual(picked["errors"][0]["operation"], "run-a")


class DeleteRunTest(unittest.TestCase):
    def test_delete_refuses_running_run(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-live").mkdir(parents=True)
            (runs / "run-done").mkdir(parents=True)
            live = {"run_id": "run-live", "status": "running"}
            done = {"run_id": "run-done", "status": "completed"}
            (runs / "index.jsonl").write_text(
                json.dumps(live) + "\n" + json.dumps(done) + "\n")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                ok, reason = server.delete_run("run-live")
                self.assertFalse(ok)
                self.assertIn("running", reason)
                self.assertTrue((runs / "run-live").is_dir())
                self.assertIn("run-live",
                              (runs / "index.jsonl").read_text())
                ok, reason = server.delete_run("run-done")
                self.assertTrue(ok)
                self.assertFalse((runs / "run-done").exists())
            finally:
                server.INDEX = old

    def test_delete_allows_stale_running_run(self):
        # A crashed run stays "running" in the index forever. The page
        # shows it as interrupted, so it must be deletable.
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-crashed").mkdir(parents=True)
            crashed = {"run_id": "run-crashed", "status": "running",
                       "at": "2020-01-01T00:00:00+00:00",
                       "timeout_seconds": 60}
            (runs / "index.jsonl").write_text(json.dumps(crashed) + "\n")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                ok, reason = server.delete_run("run-crashed")
                self.assertTrue(ok, reason)
                self.assertFalse((runs / "run-crashed").exists())
            finally:
                server.INDEX = old


class DeleteAppendRaceTest(unittest.TestCase):
    def test_append_during_delete_blocks_and_survives(self):
        # Force the overlap: pause delete_run right after it reads the
        # index, then start a real run-muse append from a second
        # process. The append must block until the delete finishes,
        # and its line must survive the rewrite.
        import subprocess
        import threading
        import time
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-done").mkdir(parents=True)
            (runs / "run-keep").mkdir(parents=True)
            done = {"run_id": "run-done", "status": "completed"}
            keep = {"run_id": "run-keep", "status": "completed"}
            index = runs / "index.jsonl"
            index.write_text(json.dumps(done) + "\n"
                             + json.dumps(keep) + "\n")
            child_script = Path(td) / "append_child.py"
            child_script.write_text(
                # Hide .env before anything else, exactly as load()
                # does. Importing the launcher must never read local
                # credentials, even in this child process.
                "from pathlib import Path\n"
                "_orig_is_file = Path.is_file\n"
                "Path.is_file = lambda p: False if p.name == '.env' "
                "else _orig_is_file(p)\n"
                "import importlib.util, sys\n"
                "from importlib.machinery import SourceFileLoader\n"
                "assert not Path(sys.argv[1], '.env').is_file()\n"
                "root, runs = Path(sys.argv[1]), Path(sys.argv[2])\n"
                "spec = importlib.util.spec_from_loader(\n"
                "    'run_muse', SourceFileLoader('run_muse',\n"
                "                                 str(root / 'run-muse')))\n"
                "mod = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                "mod.RUNS = runs\n"
                "(runs / 'run-new').mkdir(exist_ok=True)\n"
                "(runs / 'child-ready').write_text('ready')\n"
                "mod.write_run(runs / 'run-new',\n"
                "              {'run_id': 'run-new', 'status': 'completed'})\n")
            old_index = server.INDEX
            server.INDEX = index
            read_done = threading.Event()
            release = threading.Event()
            orig_read_text = Path.read_text

            def pausing_read_text(self, *args, **kwargs):
                text = orig_read_text(self, *args, **kwargs)
                if self == index and not read_done.is_set():
                    read_done.set()
                    release.wait(timeout=15)
                return text

            result = {}

            def run_delete():
                result["value"] = server.delete_run("run-done")

            child = None
            try:
                with mock.patch.object(Path, "read_text",
                                       pausing_read_text):
                    deleter = threading.Thread(target=run_delete,
                                               daemon=True)
                    deleter.start()
                    self.assertTrue(read_done.wait(timeout=10),
                                    "delete never read the index")
                    child = subprocess.Popen(
                        [sys.executable, str(child_script),
                         str(ROOT), str(runs)])
                    # Wait until the child is about to append.
                    deadline = time.monotonic() + 15
                    while not (runs / "child-ready").exists():
                        self.assertIsNone(child.poll(),
                                          "child died before appending")
                        self.assertLess(time.monotonic(), deadline,
                                        "child never became ready")
                        time.sleep(0.02)
                    # Give an unblocked append time to land.
                    time.sleep(1.5)
                    blocked = child.poll() is None \
                        and "run-new" not in orig_read_text(index)
                    release.set()
                    deleter.join(timeout=15)
                    child.wait(timeout=15)
                self.assertFalse(deleter.is_alive(), "delete hung")
                self.assertEqual(child.returncode, 0)
                self.assertTrue(
                    blocked,
                    "append did not block while delete held the index")
                ok, reason = result["value"]
                self.assertTrue(ok, reason)
                ids = [json.loads(line)["run_id"] for line in
                       orig_read_text(index).splitlines() if line.strip()]
                self.assertEqual(sorted(ids), ["run-keep", "run-new"])
            finally:
                release.set()
                if child is not None and child.poll() is None:
                    child.kill()
                    child.wait(timeout=10)
                server.INDEX = old_index

    def test_delete_preserves_index_file_mode(self):
        import stat
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-done").mkdir(parents=True)
            done = {"run_id": "run-done", "status": "completed"}
            index = runs / "index.jsonl"
            index.write_text(json.dumps(done) + "\n")
            os.chmod(index, 0o640)
            old = server.INDEX
            server.INDEX = index
            try:
                ok, reason = server.delete_run("run-done")
            finally:
                server.INDEX = old
            self.assertTrue(ok, reason)
            self.assertEqual(stat.S_IMODE(index.stat().st_mode), 0o640)


class NoInventedZerosTest(unittest.TestCase):
    def _read(self, run):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        runs = Path(td.name) / "muse-runs"
        (runs / run["run_id"]).mkdir(parents=True)
        (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
        old = server.INDEX
        server.INDEX = runs / "index.jsonl"
        try:
            return server.read_logs(run["run_id"])
        finally:
            server.INDEX = old

    def test_no_durations_and_no_api_ms_is_none_not_zero(self):
        # Echo shape: a call record exists but nothing timed it.
        data = self._read({
            "run_id": "run-echo", "at": "2026-01-01T00:00:00+00:00",
            "prompt": "hi", "model": "echo", "provider": "echo",
            "exit_code": 0, "error": None, "reply": "hi", "wall_ms": 900,
            "status": "completed",
            "calls": [{"duration_ms": None, "input_tokens": 1,
                       "output_tokens": 1}]})
        self.assertIsNone(data["model_ms"])
        self.assertIsNone(data["sessions"][0]["model_ms"])
        self.assertIsNone(data["sessions"][0]["overhead_ms"])
        self.assertIsNone(data["time_split"]["model_ms"])

    def test_no_calls_at_all_is_none(self):
        data = self._read({
            "run_id": "run-empty", "at": "2026-01-01T00:00:00+00:00",
            "prompt": "hi", "model": "m", "provider": "meta",
            "exit_code": 0, "error": None, "reply": "", "wall_ms": 900,
            "status": "interrupted", "calls": []})
        self.assertIsNone(data["model_ms"])
        self.assertIsNone(data["sessions"][0]["model_ms"])

    def test_a_real_zero_stays_zero(self):
        data = self._read({
            "run_id": "run-zero", "at": "2026-01-01T00:00:00+00:00",
            "prompt": "hi", "model": "m", "provider": "meta",
            "exit_code": 0, "error": None, "reply": "", "wall_ms": 900,
            "status": "completed",
            "calls": [{"duration_ms": 0, "input_tokens": 1,
                       "output_tokens": 1}]})
        self.assertEqual(data["model_ms"], 0)
        self.assertEqual(data["sessions"][0]["model_ms"], 0)
        self.assertEqual(data["sessions"][0]["overhead_ms"], 900)

    def test_terminal_summary_prints_model_dash_when_unrecorded(self):
        import contextlib
        report = {"status": "interrupted", "provider": "meta",
                  "model": "m", "metrics_unavailable": False,
                  "error": None, "timeout_seconds": 5, "run_id": "r-x"}
        r = {"wall_ms": 5000, "calls": [{"duration_ms": None,
                                        "input_tokens": None,
                                        "output_tokens": None}],
             "api_ms": None, "totals": None, "reply": "",
             "needs_approval": None}
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                contextlib.redirect_stdout(out):
            run_muse.print_summary(report, r, Path(td))
        self.assertIn("model –", out.getvalue())
        self.assertNotIn("model 0 ms", out.getvalue())

    def test_terminal_summary_describes_echo_as_no_model_call(self):
        import contextlib
        report = {"status": "completed", "provider": "echo",
                  "model": "echo", "metrics_unavailable": True,
                  "error": None, "timeout_seconds": 5, "run_id": "r-echo"}
        r = {"wall_ms": 1050, "calls": [], "api_ms": None,
             "totals": None, "reply": "hi", "needs_approval": None}
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                contextlib.redirect_stdout(out):
            run_muse.print_summary(report, r, Path(td))
        self.assertIn(
            "[echo/echo] wall 1050 ms · no model call · completed",
            out.getvalue())
        self.assertNotIn("model metrics unavailable", out.getvalue())

    def test_strict_totals_one_missing_value_is_none(self):
        # One call recorded, one missing. Every total is unknown,
        # never a partial sum. api_ms still serves as model time.
        data = self._read({
            "run_id": "run-mixed", "at": "2026-01-01T00:00:00+00:00",
            "prompt": "hi", "model": "m", "provider": "meta",
            "exit_code": 0, "error": None, "reply": "", "wall_ms": 900,
            "status": "completed",
            "calls": [{"duration_ms": 100, "input_tokens": 5,
                       "output_tokens": 2},
                      {"duration_ms": None, "input_tokens": None,
                       "output_tokens": 3}]})
        row = data["sessions"][0]
        self.assertIsNone(row["model_ms"])
        self.assertIsNone(row["input_tokens"])
        self.assertEqual(row["output_tokens"], 5)
        with_api = dict(self._read({
            "run_id": "run-mixed-api", "at": "2026-01-01T00:00:00+00:00",
            "prompt": "hi", "model": "m", "provider": "meta",
            "exit_code": 0, "error": None, "reply": "", "wall_ms": 900,
            "status": "completed", "api_ms": 700,
            "calls": [{"duration_ms": 100, "input_tokens": 5,
                       "output_tokens": 2},
                      {"duration_ms": None, "input_tokens": 5,
                       "output_tokens": 3}]})["sessions"][0])
        self.assertEqual(with_api["model_ms"], 700)

    def test_token_totals_none_zero_and_sum(self):
        none_data = self._read({
            "run_id": "run-notok", "at": "2026-01-01T00:00:00+00:00",
            "prompt": "hi", "model": "m", "provider": "meta",
            "exit_code": 0, "error": None, "reply": "", "wall_ms": 900,
            "status": "completed",
            "calls": [{"duration_ms": 1, "input_tokens": None,
                       "output_tokens": None}]})
        self.assertIsNone(none_data["sessions"][0]["input_tokens"])
        self.assertIsNone(none_data["sessions"][0]["output_tokens"])
        zero_data = self._read({
            "run_id": "run-zerotok", "at": "2026-01-01T00:00:00+00:00",
            "prompt": "hi", "model": "m", "provider": "meta",
            "exit_code": 0, "error": None, "reply": "", "wall_ms": 900,
            "status": "completed",
            "calls": [{"duration_ms": 1, "input_tokens": 0,
                       "output_tokens": 0}]})
        self.assertEqual(zero_data["sessions"][0]["input_tokens"], 0)
        self.assertEqual(zero_data["sessions"][0]["output_tokens"], 0)

    def test_terminal_summary_prints_token_dashes_when_unrecorded(self):
        import contextlib
        report = {"status": "completed", "provider": "meta",
                  "model": "m", "metrics_unavailable": False,
                  "error": None, "timeout_seconds": 5, "run_id": "r-y"}
        r = {"wall_ms": 5000,
             "calls": [{"duration_ms": 10, "input_tokens": 5,
                        "output_tokens": None}],
             "api_ms": None, "totals": None, "reply": "",
             "needs_approval": None}
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                contextlib.redirect_stdout(out):
            run_muse.print_summary(report, r, Path(td))
        text = out.getvalue()
        self.assertIn("in 5", text)
        self.assertIn("out –", text)
        self.assertNotIn("out 0", text)
        self.assertNotIn("out None", text)

    def test_input_with_cache_is_strict(self):
        full = {"input_tokens": 4, "cache_read_input_tokens": 10,
                "cache_creation_input_tokens": 2}
        self.assertEqual(claude_stream._input_with_cache(full), 16)
        self.assertEqual(claude_stream._input_with_cache(
            {"input_tokens": 0, "cache_read_input_tokens": 0,
             "cache_creation_input_tokens": 0}), 0)
        self.assertIsNone(claude_stream._input_with_cache(
            {"input_tokens": 4, "cache_read_input_tokens": 10}))
        self.assertIsNone(claude_stream._input_with_cache({}))


class StartTimeTest(unittest.TestCase):
    def test_at_is_start_and_finished_at_is_recorded(self):
        # Stubbed provider call. Nothing runs and nothing is billed.
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            old_runs = run_muse.RUNS
            old_fn = run_muse.run_anthropic
            run_muse.RUNS = runs
            run_muse.run_anthropic = lambda *a, **k: \
                run_muse._empty_result("fake", exit_code=0, wall_ms=5)
            before = datetime.now(timezone.utc)
            try:
                report = run_muse.run_prompt(
                    "hi", provider="anthropic", model="m")
            finally:
                run_muse.RUNS, run_muse.run_anthropic = old_runs, old_fn
            after = datetime.now(timezone.utc)
            entries = [json.loads(line) for line in
                       (runs / "index.jsonl").read_text().splitlines()]
            self.assertEqual(len(entries), 2)
            running, final = entries
            self.assertEqual(running["at"], final["at"])
            self.assertEqual(report["at"], final["at"])
            started = datetime.fromisoformat(final["at"])
            finished = datetime.fromisoformat(final["finished_at"])
            self.assertLessEqual(before, started)
            self.assertLessEqual(started, finished)
            self.assertLessEqual(finished, after)

    def test_old_record_without_finished_at_still_loads(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-old").mkdir(parents=True)
            old = {"run_id": "run-old",
                   "at": "2026-01-01T00:05:00+00:00",
                   "prompt": "hi", "model": "m", "provider": "meta",
                   "exit_code": 0, "error": None, "reply": "",
                   "wall_ms": 900, "status": "completed", "calls": []}
            (runs / "index.jsonl").write_text(json.dumps(old) + "\n")
            old_index = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                data = server.read_logs("run-old")
            finally:
                server.INDEX = old_index
            self.assertEqual(data["selected"], "run-old")
            self.assertEqual(data["sessions"][0]["at"],
                             "2026-01-01T00:05:00+00:00")


class VisibleSemicolonTest(unittest.TestCase):
    def test_fixed_user_visible_strings_have_no_semicolons(self):
        spots = [
            (ROOT / "run-muse", "Run Muse normally in another terminal"),
            (ROOT / "frontend/src/App.jsx", "totals cover every call"),
            (ROOT / "frontend/src/App.jsx",
             "medians over completed runs only"),
            (ROOT / "frontend/src/views/Compare.jsx",
             "Same prompt for every leg"),
            (ROOT / "frontend/src/views/Overview.jsx",
             "Latest session error"),
        ]
        for path, needle in spots:
            lines = [line for line in path.read_text(errors="replace")
                     .splitlines() if needle in line]
            self.assertTrue(lines, f"{needle} not found in {path}")
            for line in lines:
                self.assertNotIn(";", line, f"{path}: {line}")


class OverheadClampTest(unittest.TestCase):
    def test_overhead_clamped_at_zero(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-a").mkdir(parents=True)
            run = {"run_id": "run-a", "at": "2026-01-01T00:00:00+00:00",
                   "prompt": "first", "model": "m", "provider": "meta",
                   "exit_code": 0, "error": None, "reply": "1",
                   "wall_ms": 50,
                   "calls": [{"duration_ms": 80, "input_tokens": 10,
                              "output_tokens": 2}]}
            (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                data = server.read_logs()
            finally:
                server.INDEX = old
            self.assertEqual(data["sessions"][0]["model_ms"], 80)
            self.assertEqual(data["sessions"][0]["overhead_ms"], 0)


class EndpointTest(unittest.TestCase):
    def test_muse_models_route_to_meta(self):
        with mock.patch.dict(os.environ,
                             {"MODEL_API_KEY": "meta-key",
                              "ANTHROPIC_API_KEY": "claude-key",
                              "META_BASE_URL": "https://meta.example/",
                              "ANTHROPIC_BASE_URL": "https://claude.example/"}):
            self.assertEqual(run_muse.endpoint_for("muse-wonder-full-1.0"),
                             ("https://meta.example", "meta-key"))
            self.assertEqual(run_muse.endpoint_for("claude-sonnet-5-5"),
                             ("https://claude.example", "claude-key"))


class ClaudeStreamTest(unittest.TestCase):
    def test_fixture_maps_to_calls_and_totals(self):
        lines = (HERE / "fixtures" / "claude-code-stream.jsonl") \
            .read_text().splitlines()
        stamped = [(i * 100, line) for i, line in enumerate(lines)]
        parsed = run_muse.parse_claude_stream(stamped)
        self.assertEqual(len(parsed["calls"]), 2)
        self.assertEqual([c["input_tokens"] for c in parsed["calls"]],
                         [1682, 1787])
        self.assertEqual([c["cached_tokens"] for c in parsed["calls"]],
                         [1495, 1678])
        self.assertEqual([c["duration_ms"] for c in parsed["calls"]],
                         [None, None])
        self.assertEqual([c["output_tokens"] for c in parsed["calls"]],
                         [None, None])
        self.assertEqual(parsed["totals"],
                         {"input_tokens": 3469, "output_tokens": 139,
                          "cached_tokens": 3173})
        self.assertEqual(parsed["api_ms"], 2736)
        self.assertEqual(parsed["ttft_ms"], 1327)
        self.assertEqual(parsed["num_turns"], 2)
        self.assertFalse(parsed["is_error"])
        self.assertTrue(parsed["reply"].startswith("I created `hello.py`"))
        self.assertEqual(len(parsed["timeline"]), 6)
        self.assertEqual([t["duration_ms"] for t in parsed["timeline"]],
                         [100, 100, 100, 100, 100, None])
        self.assertTrue(all(t["wire_ms"] is None
                            for t in parsed["timeline"]))

    def test_synthetic_and_zero_usage_are_not_counted(self):
        zero = {"input_tokens": 0, "output_tokens": 0,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0}
        events = [
            {"type": "assistant", "message": {
                "id": "msg_meta", "model": "muse-wonder-1.0", "usage": zero}},
            {"type": "assistant", "message": {
                "id": "msg_err", "model": "<synthetic>", "usage": zero}},
            {"type": "result", "subtype": "success", "is_error": False,
             "result": "4", "duration_api_ms": 4105,
             "usage": {"input_tokens": 1370, "output_tokens": 15}},
        ]
        stamped = [(i * 100, json.dumps(e)) for i, e in enumerate(events)]
        parsed = run_muse.parse_claude_stream(stamped)
        self.assertEqual(len(parsed["calls"]), 1)
        self.assertIsNone(parsed["calls"][0]["input_tokens"])
        self.assertIsNone(parsed["calls"][0]["cached_tokens"])
        self.assertEqual(parsed["usage_model"], "muse-wonder-1.0")
        # Strict: the result usage omits the cache parts, so the
        # input total including cache is unknown. Never 1370 alone.
        self.assertIsNone(parsed["totals"]["input_tokens"])


class ClaudeLiveTest(unittest.TestCase):
    def _fixture_lines(self):
        return (HERE / "fixtures" / "claude-code-stream.jsonl") \
            .read_text().splitlines()

    def test_unstamped_parse_has_no_durations(self):
        lines = self._fixture_lines()
        stamped = claude_stream.parse_claude_stream(
            [(i * 100, line) for i, line in enumerate(lines)])
        unstamped = claude_stream.parse_claude_stream(
            [(None, line) for line in lines])
        self.assertEqual(unstamped["calls"], stamped["calls"])
        self.assertEqual(unstamped["totals"], stamped["totals"])
        self.assertTrue(all(t["duration_ms"] is None
                            for t in unstamped["timeline"]))

    def test_live_states_from_fixture_prefixes(self):
        lines = self._fixture_lines()
        live = claude_stream.live_from_lines(lines[:3])
        self.assertEqual(live["live_state"],
                         {"state": "tool running", "tool": "Bash"})
        self.assertEqual(len(live["calls"]), 1)
        live = claude_stream.live_from_lines(lines[:4])
        self.assertEqual(live["live_state"]["state"],
                         "model call running")
        live = claude_stream.live_from_lines(lines)
        self.assertEqual(live["live_state"]["state"], "ended")
        self.assertEqual(len(live["calls"]), 2)
        live = claude_stream.live_from_lines([])
        self.assertEqual(live["live_state"]["state"], "idle")

    def test_format_claude_call_line_labels_arrival(self):
        self.assertEqual(
            run_muse.format_claude_call_line(1, 10800, 29276),
            "call 1 · arrived +10.8 s · 29k in")
        self.assertEqual(
            run_muse.format_claude_call_line(2, None, None),
            "call 2 · arrived – · – in")

    def _seen(self):
        return {"index": 0,
                "tracker": claude_stream.new_live_tracker(),
                "live": None, "last_arrival": None}

    def test_watch_prints_each_call_once_as_lines_land(self):
        import contextlib
        lines = self._fixture_lines()
        stamps = [0, 100, 10900, 11000, 21700, 21800]
        stamped = []
        seen = self._seen()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            for batch in ((0, 2), (2, 3), (3, 4)):
                stamped += [(stamps[i], lines[i] + "\n")
                            for i in range(*batch)]
                run_muse._claude_live_watch(stamped, seen)
            first = out.getvalue()
            run_muse._claude_live_watch(stamped, seen)
            self.assertEqual(out.getvalue(), first)
            stamped.append((21900, "{not json\n"))
            stamped += [(stamps[i], lines[i] + "\n") for i in (4, 5)]
            run_muse._claude_live_watch(stamped, seen)
        text = out.getvalue()
        self.assertIn("call 1 · arrived +10.8 s", text)
        self.assertIn("call 2 · arrived +10.7 s", text)
        self.assertEqual(text.count("call 1 · arrived"), 1)
        self.assertIn("tool running: Bash", text)
        self.assertEqual(len(seen["tracker"]["calls"]), 2)

    def _multi_block_events(self):
        # Real Claude streams send one assistant event per
        # content block, all sharing one message id. The
        # recorded fixture packs a whole message per event,
        # so this common shape needs building by hand.
        usage = {"input_tokens": 100, "output_tokens": 3}
        return [
            {"type": "system", "subtype": "init",
             "session_id": "s1"},
            {"type": "assistant", "message": {
                "id": "m1", "model": "claude-sonnet-5-5",
                "usage": usage,
                "content": [{"type": "text", "text": "working"}]}},
            {"type": "assistant", "message": {
                "id": "m1", "model": "claude-sonnet-5-5",
                "usage": usage,
                "content": [{"type": "tool_use", "id": "t1",
                             "name": "Bash"}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t1"}]}},
            {"type": "assistant", "message": {
                "id": "m2", "model": "claude-sonnet-5-5",
                "usage": usage,
                "content": [{"type": "text", "text": "done"}]}},
            {"type": "result", "subtype": "success",
             "is_error": False, "result": "done",
             "usage": usage},
        ]

    def test_multi_block_message_registers_its_tool(self):
        import contextlib
        events = self._multi_block_events()
        lines = [json.dumps(e) for e in events]
        live = claude_stream.live_from_lines(lines[:3])
        self.assertEqual(live["live_state"],
                         {"state": "tool running", "tool": "Bash"})
        self.assertEqual(len(live["calls"]), 1)
        parsed = claude_stream.parse_claude_stream(
            [(i * 100, line) for i, line in enumerate(lines)])
        self.assertEqual(len(parsed["calls"]), 2)
        stamped = [(i * 1000, line + "\n")
                   for i, line in enumerate(lines)]
        seen = self._seen()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_muse._claude_live_watch(stamped, seen)
        text = out.getvalue()
        self.assertEqual(text.count("call 1 · arrived"), 1)
        self.assertIn("tool running: Bash", text)
        self.assertEqual(len(seen["tracker"]["calls"]), 2)

    def test_tty_watch_clears_live_line_before_call_lines(self):
        # On a tty the live state is a carriage-return line. A landed
        # call must erase it first, or the call text glues onto the
        # state text. The ended state prints nothing at all.
        import contextlib

        class Tty(io.StringIO):
            def isatty(self):
                return True

        lines = [json.dumps(e) for e in self._multi_block_events()]
        stamped = [(i * 1000, line + "\n")
                   for i, line in enumerate(lines)]
        seen = self._seen()
        out = Tty()
        with contextlib.redirect_stdout(out):
            run_muse._claude_live_watch(stamped, seen)
        text = out.getvalue()
        self.assertNotIn("   call", text)
        self.assertIn("\rcall 1 · arrived", text)
        self.assertNotIn("ended", text)

    def test_server_read_logs_shows_running_claude_run(self):
        lines = self._fixture_lines()
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-live-cc").mkdir(parents=True)
            run = {"run_id": "run-live-cc",
                   "at": datetime.now(timezone.utc).isoformat(),
                   "prompt": "hi", "model": "claude-sonnet-5-5",
                   "provider": "claude-code", "status": "running",
                   "session_id": None, "exit_code": None,
                   "error": None, "reply": "", "wall_ms": None,
                   "timeout_seconds": 999999, "calls": []}
            (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
            (runs / "run-live-cc" / "events.jsonl").write_text(
                "\n".join(lines[:4]) + "\n")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                data = server.read_logs("run-live-cc")
                no_events = dict(run, run_id="run-no-file")
                (runs / "index.jsonl").write_text(
                    json.dumps(no_events) + "\n")
                empty = server.read_logs("run-no-file")
            finally:
                server.INDEX = old
        self.assertEqual(len(data["events"]), 1)
        self.assertTrue(data["timeline"])
        self.assertEqual(data["live_state"],
                         {"state": "model call running", "tool": None})
        picked = next(s for s in data["sessions"]
                      if s["run_id"] == "run-live-cc")
        self.assertEqual(picked["calls"], 1)
        self.assertEqual(empty["events"], [])
        self.assertIsNone(empty["live_state"])

    def test_server_read_logs_tool_running_mid_tool(self):
        lines = self._fixture_lines()
        live = server._claude_live({
            "provider": "meta", "status": "running",
            "run_id": "x"})
        self.assertEqual(live["calls"], [])
        self.assertIsNone(live["live_state"])
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-mid-tool").mkdir(parents=True)
            run = {"run_id": "run-mid-tool",
                   "at": datetime.now(timezone.utc).isoformat(),
                   "prompt": "hi", "model": "claude-sonnet-5-5",
                   "provider": "claude-code", "status": "running",
                   "session_id": None, "exit_code": None,
                   "error": None, "reply": "", "wall_ms": None,
                   "timeout_seconds": 999999, "calls": []}
            (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
            events = runs / "run-mid-tool" / "events.jsonl"
            events.write_text("\n".join(lines[:3]) + "\n")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            server._CLAUDE_LIVE_CACHE.clear()
            try:
                data = server.read_logs("run-mid-tool")
                parses = []
                real = server.claude_stream.live_from_lines

                def counting(raw_lines):
                    parses.append(len(raw_lines))
                    return real(raw_lines)

                with mock.patch.object(
                        server.claude_stream, "live_from_lines",
                        counting):
                    again = server.read_logs("run-mid-tool")
                    self.assertEqual(parses, [])
                    events.write_text("\n".join(lines[:4]) + "\n")
                    moved = server.read_logs("run-mid-tool")
                    self.assertEqual(parses, [4])
            finally:
                server.INDEX = old
                server._CLAUDE_LIVE_CACHE.clear()
        self.assertEqual(data["live_state"],
                         {"state": "tool running", "tool": "Bash"})
        self.assertEqual(again["live_state"]["state"], "tool running")
        self.assertEqual(moved["live_state"]["state"],
                         "model call running")


class CompareScheduleTest(unittest.TestCase):
    def test_repeat_alternates_order(self):
        models = [("meta", "a"), ("claude-code", "b"), ("anthropic", "c")]
        self.assertEqual(run_muse.compare_schedule(models, 3), [
            (1, models),
            (2, [("anthropic", "c"), ("claude-code", "b"), ("meta", "a")]),
            (3, models),
        ])


class ApiMsTest(unittest.TestCase):
    def test_server_uses_api_ms_and_totals(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-cc").mkdir(parents=True)
            run = {"run_id": "run-cc", "at": "2026-01-01T00:00:00+00:00",
                   "prompt": "hi", "model": "claude-sonnet-5-5",
                   "provider": "claude-code", "exit_code": 0,
                   "error": None, "reply": "ok", "wall_ms": 3329,
                   "api_ms": 2736, "ttft_ms": 1327,
                   "totals": {"input_tokens": 3469, "output_tokens": 139,
                              "cached_tokens": 3173},
                   "calls": [
                       {"duration_ms": None, "input_tokens": 1682,
                        "output_tokens": None, "cached_tokens": 1495},
                       {"duration_ms": None, "input_tokens": 1787,
                        "output_tokens": None, "cached_tokens": 1678}]}
            (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                data = server.read_logs()
            finally:
                server.INDEX = old
            self.assertEqual(data["model_ms"], 2736)
            self.assertEqual(data["sessions"][0]["model_ms"], 2736)
            self.assertEqual(data["sessions"][0]["overhead_ms"], 593)
            self.assertEqual(data["sessions"][0]["input_tokens"], 3469)
            self.assertEqual(data["sessions"][0]["output_tokens"], 139)
            self.assertIsNone(data["events"][0]["wire_ms"])


class DotenvTest(unittest.TestCase):
    def test_parsing_and_env_wins(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / "dotenv-fixture.txt"
            env_file.write_text(
                "# a comment\n"
                "\n"
                "BENCH_DOTENV_PLAIN=plain-value\n"
                "BENCH_DOTENV_QUOTED=\"double quoted\"\n"
                "BENCH_DOTENV_SINGLE='single quoted'\n"
                "BENCH_DOTENV_SPACED = spaced value \n"
                "BENCH_DOTENV_EQUALS=a=b\n"
                "BENCH_DOTENV_WINS=from-file\n"
                "a line without an equals sign\n")
            with mock.patch.dict(os.environ,
                                 {"BENCH_DOTENV_WINS": "from-env"}):
                for key in ("BENCH_DOTENV_PLAIN", "BENCH_DOTENV_QUOTED",
                            "BENCH_DOTENV_SINGLE", "BENCH_DOTENV_SPACED",
                            "BENCH_DOTENV_EQUALS"):
                    os.environ.pop(key, None)
                run_muse.load_dotenv(env_file)
                self.assertEqual(os.environ["BENCH_DOTENV_PLAIN"],
                                 "plain-value")
                self.assertEqual(os.environ["BENCH_DOTENV_QUOTED"],
                                 "double quoted")
                self.assertEqual(os.environ["BENCH_DOTENV_SINGLE"],
                                 "single quoted")
                self.assertEqual(os.environ["BENCH_DOTENV_SPACED"],
                                 "spaced value")
                self.assertEqual(os.environ["BENCH_DOTENV_EQUALS"], "a=b")
                self.assertEqual(os.environ["BENCH_DOTENV_WINS"], "from-env")

    def test_missing_file_is_a_noop(self):
        with tempfile.TemporaryDirectory() as td:
            run_muse.load_dotenv(Path(td) / "dotenv-fixture.txt")


class RepeatArgTest(unittest.TestCase):
    def test_repeat_without_compare_is_an_error(self):
        import contextlib
        import io
        err = io.StringIO()
        with mock.patch.object(sys, "argv",
                               ["run-muse", "--repeat", "2", "hi"]):
            with contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as ctx:
                    run_muse.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("--repeat needs --compare", err.getvalue())

    def _main_error(self, argv):
        import contextlib
        import io
        err = io.StringIO()
        with mock.patch.object(sys, "argv", argv):
            with contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as ctx:
                    run_muse.main()
        self.assertEqual(ctx.exception.code, 2)
        return err.getvalue()

    def test_compare_without_mode_is_an_error(self):
        err = self._main_error(["run-muse", "--compare"])
        self.assertIn("expected one argument", err)
        self.assertIn("{meta,claude,custom}", err)

    def test_compare_with_wrong_mode_is_an_error(self):
        err = self._main_error(["run-muse", "--compare", "bogus", "hi"])
        self.assertIn("invalid choice", err)
        err = self._main_error(["run-muse", "--compare", "what is 2+2"])
        self.assertIn("invalid choice", err)


class TerminalOutputTest(unittest.TestCase):
    def _summary_out(self, report, r, env=None):
        import contextlib
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.dict(os.environ, env or {}, clear=False), \
                contextlib.redirect_stdout(out):
            if not env or "RUN_MUSE_NO_UI" not in env:
                os.environ.pop("RUN_MUSE_NO_UI", None)
            run_muse.print_summary(report, r, Path(td))
        return out.getvalue()

    def _report(self, **over):
        report = {"status": "completed", "provider": "meta", "model": "m",
                  "metrics_unavailable": False, "error": None,
                  "timeout_seconds": 5, "run_id": "r-x"}
        report.update(over)
        return report

    def _result(self, **over):
        r = {"wall_ms": 10, "calls": [{"duration_ms": 5,
                                      "input_tokens": 1,
                                      "output_tokens": 1}],
             "api_ms": None, "totals": None, "reply": "",
             "needs_approval": None}
        r.update(over)
        return r

    def test_long_reply_gets_a_full_reply_marker(self):
        out = self._summary_out(self._report(), self._result(reply="x" * 600))
        self.assertIn("x" * 500, out)
        self.assertIn("… (full reply: muse-runs/r-x/report.json)", out)
        self.assertNotIn("x" * 501, out)
        short = self._summary_out(self._report(), self._result(reply="short"))
        self.assertIn("short", short)
        self.assertNotIn("full reply", short)

    def test_long_reply_is_cut_at_a_word_boundary(self):
        reply = "word " * 130 + "tail"
        out = self._summary_out(self._report(), self._result(reply=reply))
        self.assertIn("word " * 99 + "word", out)
        self.assertNotIn("word " * 100 + "w", out)
        self.assertIn("… (full reply: muse-runs/r-x/report.json)", out)

    def test_ui_line_skipped_when_no_ui_is_set(self):
        hidden = self._summary_out(self._report(), self._result(),
                                   env={"RUN_MUSE_NO_UI": "1"})
        self.assertNotIn("UI:", hidden)
        shown = self._summary_out(self._report(), self._result(), env={})
        self.assertIn("UI:", shown)

    def test_stdout_flushed_before_error_on_stderr(self):
        events = []

        class FakeStream:
            def __init__(self, name):
                self.name = name

            def write(self, text):
                if text.strip():
                    events.append((self.name, text.strip()))
                return len(text)

            def flush(self):
                events.append((self.name, "FLUSH"))

        report = self._report(status="failed", error="boom")
        with tempfile.TemporaryDirectory() as td, \
                mock.patch("sys.stdout", FakeStream("out")), \
                mock.patch("sys.stderr", FakeStream("err")):
            run_muse.print_summary(report, self._result(), Path(td))
        flush_at = events.index(("out", "FLUSH"))
        error_at = next(i for i, e in enumerate(events)
                        if e[0] == "err" and "boom" in e[1])
        self.assertLess(flush_at, error_at)

    def test_compare_ends_with_a_closing_line(self):
        import contextlib
        import re
        statuses = iter([{"status": "completed"}, {"status": "failed"}])
        out = io.StringIO()
        with mock.patch.dict(os.environ):
            os.environ.pop("RUN_MUSE_NO_UI", None)
            with mock.patch.object(
                    run_muse, "compare_models_for",
                    lambda mode: [("meta", "a"), ("meta", "b")]), \
                    mock.patch.object(run_muse, "run_prompt",
                                      lambda *a, **k: next(statuses)), \
                    contextlib.redirect_stdout(out):
                run_muse.run_compare("hi", "meta", False, None, 1)
        match = re.search(
            r"Compare set ([0-9a-f]{8}) done: 1 completed of 2\. "
            r"UI: \S+compare/\1", out.getvalue())
        self.assertIsNotNone(match, out.getvalue())

    def test_help_mentions_ctrl_c(self):
        text = run_muse.handle_command("/help", {"mode": "single"})["text"]
        self.assertIn("Ctrl+C stops a run", text)


class SigintTest(unittest.TestCase):
    def test_main_restores_default_sigint_handler(self):
        # A launcher started in the background of a non-interactive
        # shell inherits SIGINT as ignored, so kill -INT would do
        # nothing. main() must restore the default handler.
        import signal as signal_mod
        previous = signal_mod.signal(signal_mod.SIGINT, signal_mod.SIG_IGN)
        try:
            with mock.patch.object(sys, "argv",
                                   ["run-muse", "--repeat", "2", "hi"]):
                with self.assertRaises(SystemExit):
                    run_muse.main()
            self.assertEqual(signal_mod.getsignal(signal_mod.SIGINT),
                             signal_mod.default_int_handler)
        finally:
            signal_mod.signal(signal_mod.SIGINT, previous)


class ExitCodeTest(unittest.TestCase):
    def test_status_to_exit_code_mapping(self):
        self.assertEqual(run_muse.exit_code_for("completed"), 0)
        self.assertEqual(run_muse.exit_code_for("interrupted"), 130)
        for status in ("failed", "timeout", "needs_approval"):
            self.assertEqual(run_muse.exit_code_for(status), 1, status)

    def test_single_run_main_returns_status_code(self):
        for status, code in (("completed", 0), ("failed", 1),
                             ("timeout", 1), ("needs_approval", 1),
                             ("interrupted", 130)):
            with mock.patch.object(sys, "argv", ["run-muse", "hi"]), \
                    mock.patch.object(run_muse, "ensure_ui", lambda: None), \
                    mock.patch.object(
                        run_muse, "run_prompt",
                        lambda *a, **k: {"status": status}):
                self.assertEqual(run_muse.main(), code, status)

    def test_compare_main_returns_compare_code(self):
        with mock.patch.object(sys, "argv",
                               ["run-muse", "--compare", "meta", "hi"]), \
                mock.patch.object(run_muse, "ensure_ui", lambda: None), \
                mock.patch.object(run_muse, "run_compare",
                                  lambda *a, **k: 1):
            self.assertEqual(run_muse.main(), 1)

    def test_run_compare_aggregates_statuses(self):
        statuses = iter([{"status": "completed"}, {"status": "failed"}])
        with mock.patch.object(run_muse, "compare_models_for",
                               lambda mode: [("meta", "a"), ("meta", "b")]), \
                mock.patch.object(run_muse, "run_prompt",
                                  lambda *a, **k: next(statuses)):
            self.assertEqual(
                run_muse.run_compare("hi", "meta", False, None, 1), 1)
        statuses = iter([{"status": "completed"},
                         {"status": "interrupted"}])
        with mock.patch.object(run_muse, "compare_models_for",
                               lambda mode: [("meta", "a"), ("meta", "b")]), \
                mock.patch.object(run_muse, "run_prompt",
                                  lambda *a, **k: next(statuses)):
            self.assertEqual(
                run_muse.run_compare("hi", "meta", False, None, 1), 130)
        statuses = iter([{"status": "completed"}, {"status": "completed"}])
        with mock.patch.object(run_muse, "compare_models_for",
                               lambda mode: [("meta", "a"), ("meta", "b")]), \
                mock.patch.object(run_muse, "run_prompt",
                                  lambda *a, **k: next(statuses)):
            self.assertEqual(
                run_muse.run_compare("hi", "meta", False, None, 1), 0)

    def test_run_compare_stops_after_interrupted_leg(self):
        calls = []

        def fake(*args, **kwargs):
            calls.append(kwargs.get("model"))
            return {"status": "interrupted"}

        with mock.patch.object(
                run_muse, "compare_models_for",
                lambda mode: [("meta", "a"), ("meta", "b")]), \
                mock.patch.object(run_muse, "run_prompt", fake):
            self.assertEqual(
                run_muse.run_compare("hi", "meta", False, None, 3), 130)
        self.assertEqual(len(calls), 1)

    def test_prompt_loop_still_exits_zero(self):
        with mock.patch.object(sys, "argv", ["run-muse"]), \
                mock.patch.object(run_muse, "ensure_ui", lambda: None), \
                mock.patch("builtins.input", side_effect=EOFError):
            self.assertEqual(run_muse.main(), 0)


class CompareModelsForTest(unittest.TestCase):
    def test_preset_defaults(self):
        with mock.patch.dict(os.environ, {}):
            for key in ("COMPARE_META", "COMPARE_CLAUDE"):
                os.environ.pop(key, None)
            self.assertEqual(run_muse.compare_models_for("meta"), [
                ("meta", m) for m in run_muse.META_MODELS])
            self.assertEqual(run_muse.META_MODELS, [
                "muse-wonder-1.0", "muse-wonder-full-1.0",
                "muse-spark-1.3", "muse-spark-1.2"])
            self.assertEqual(run_muse.compare_models_for("claude"), [
                ("claude-code", "muse-wonder-1.0"),
                ("claude-code", "claude-sonnet-5-5")])

    def test_env_overrides_and_custom(self):
        with mock.patch.dict(os.environ, {
                "COMPARE_META": "meta:a,meta:b",
                "COMPARE_CLAUDE": "claude-code:c",
                "COMPARE_MODELS": "meta:d,anthropic:e"}):
            self.assertEqual(run_muse.compare_models_for("meta"),
                             [("meta", "a"), ("meta", "b")])
            self.assertEqual(run_muse.compare_models_for("claude"),
                             [("claude-code", "c")])
            self.assertEqual(run_muse.compare_models_for("custom"),
                             [("meta", "d"), ("anthropic", "e")])
            self.assertEqual(run_muse.compare_models_for(None),
                             [("meta", "d"), ("anthropic", "e")])

    def test_unknown_mode_raises(self):
        with self.assertRaises(ValueError) as ctx:
            run_muse.compare_models_for("bogus")
        self.assertIn("meta, claude, custom", str(ctx.exception))


class HandleCommandTest(unittest.TestCase):
    def test_mode_show_switch_and_invalid(self):
        state = {"mode": "single"}
        shown = run_muse.handle_command("/mode", state)
        self.assertEqual(shown["action"], "message")
        self.assertIn("single", shown["text"])
        switched = run_muse.handle_command("/mode meta", state)
        self.assertEqual(switched["mode"], "meta")
        self.assertIn("meta vs meta", switched["text"])
        self.assertIn("muse-wonder-full-1.0", switched["text"])
        # Pure: the caller's state is not mutated.
        self.assertEqual(state, {"mode": "single"})
        bad = run_muse.handle_command("/mode bogus", {"mode": "claude"})
        self.assertEqual(bad["mode"], "claude")
        self.assertIn("Unknown mode", bad["text"])
        back = run_muse.handle_command("/mode single", {"mode": "meta"})
        self.assertEqual(back["mode"], "single")

    def test_help_quit_prompt_and_empty(self):
        help_result = run_muse.handle_command("/help", {"mode": "single"})
        self.assertEqual(help_result["action"], "message")
        self.assertIn("/mode single|meta|claude|custom", help_result["text"])
        self.assertEqual(
            run_muse.handle_command("/quit", {"mode": "meta"})["action"],
            "quit")
        prompt = run_muse.handle_command("what is 2+2", {"mode": "meta"})
        self.assertEqual(prompt, {"action": "prompt", "mode": "meta",
                                  "text": "what is 2+2"})
        self.assertEqual(
            run_muse.handle_command("  ", {"mode": "single"})["action"],
            "none")


class CompareModeRecordTest(unittest.TestCase):
    def test_run_records_compare_mode(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            old_runs, old_fn = run_muse.RUNS, run_muse.run_anthropic
            run_muse.RUNS = runs
            run_muse.run_anthropic = lambda *a, **k: \
                (_ for _ in ()).throw(KeyboardInterrupt())
            try:
                report = run_muse.run_prompt(
                    "hi", provider="anthropic", model="m",
                    comparison_id="set1", compare_round=2,
                    compare_mode="claude")
                single = run_muse.run_prompt(
                    "hi", provider="anthropic", model="m")
            finally:
                run_muse.RUNS, run_muse.run_anthropic = old_runs, old_fn
            self.assertEqual(report["compare_mode"], "claude")
            self.assertIsNone(single["compare_mode"])
            entries = [json.loads(l) for l in
                       (runs / "index.jsonl").read_text().splitlines()]
            by_id = {e["run_id"]: e for e in entries}
            self.assertEqual(by_id[report["run_id"]]["compare_mode"],
                             "claude")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                data = server.read_logs(report["run_id"])
            finally:
                server.INDEX = old
            picked = next(s for s in data["sessions"]
                          if s["run_id"] == report["run_id"])
            self.assertEqual(picked["compare_mode"], "claude")


def _completed(**overrides):
    result = {"session_id": None, "wall_ms": 1, "exit_code": 0,
              "timed_out": False, "interrupted": False, "reply": "",
              "calls": [], "timeline": [], "command": "fake",
              "usage_model": None}
    result.update(overrides)
    return result


class RaceTest(unittest.TestCase):
    """Race mode: parallel compare legs, stops, stamps (stubbed)."""

    def _compare(self, *args, **kwargs):
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            return run_muse.run_compare(*args, **kwargs)

    def test_legs_overlap_and_rounds_stay_sequential(self):
        import threading
        import time
        barrier = threading.Barrier(2)
        log = []
        lock = threading.Lock()

        def fake_run_prompt(prompt, provider=None, model=None, **kwargs):
            with lock:
                log.append((kwargs.get("compare_round"), "start",
                            time.monotonic()))
            barrier.wait(timeout=5)
            with lock:
                log.append((kwargs.get("compare_round"), "end",
                            time.monotonic()))
            return {"status": "completed"}

        with mock.patch.object(run_muse, "run_prompt", fake_run_prompt), \
                mock.patch.object(run_muse, "compare_models_for",
                                  lambda mode: [("meta", "a"),
                                                ("meta", "b")]):
            code = self._compare("hi", "meta", False, None, 2, race=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(log), 8)
        r1_end = max(t for r, kind, t in log if r == 1 and kind == "end")
        r2_start = min(t for r, kind, t in log
                       if r == 2 and kind == "start")
        self.assertGreaterEqual(r2_start, r1_end)

    def test_race_index_parseable_and_stamped(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            fake = lambda *a, **k: run_muse._empty_result(  # noqa: E731
                "fake", exit_code=0, wall_ms=7)
            with mock.patch.object(run_muse, "RUNS", runs), \
                    mock.patch.object(run_muse, "run_anthropic", fake), \
                    mock.patch.object(
                        run_muse, "compare_models_for",
                        lambda mode: [("anthropic", "m1"),
                                      ("anthropic", "m2")]):
                self.assertEqual(self._compare(
                    "hi", "custom", False, None, 1, race=True), 0)
                self.assertEqual(self._compare(
                    "hi", "custom", False, None, 1, race=False), 0)
            entries = [json.loads(l) for l in
                       (runs / "index.jsonl").read_text().splitlines()]
            finals = {}
            for e in entries:
                finals[e["run_id"]] = e
            raced = [e for e in finals.values() if e.get("raced")]
            plain = [e for e in finals.values() if not e.get("raced")]
            self.assertEqual(len(raced), 2)
            self.assertEqual(len(plain), 2)
            self.assertTrue(all(e["comparison_id"] for e in raced))
            self.assertTrue(all(e["status"] == "completed"
                                for e in finals.values()))

    def test_interrupted_leg_rolls_up_130(self):
        def fake_run_prompt(prompt, provider=None, model=None, **kwargs):
            return {"status": "interrupted" if model == "b"
                    else "completed"}

        with mock.patch.object(run_muse, "run_prompt", fake_run_prompt), \
                mock.patch.object(run_muse, "compare_models_for",
                                  lambda mode: [("meta", "a"),
                                                ("meta", "b")]):
            code = self._compare("hi", "meta", False, None, 1, race=True)
        self.assertEqual(code, 130)

    def test_stop_event_stops_the_process(self):
        import threading
        import time
        stop = threading.Event()
        timer = threading.Timer(0.3, stop.set)
        with tempfile.TemporaryDirectory() as td:
            timer.start()
            try:
                result = run_muse.run_process(
                    ["sh", "-c", "sleep 5"], Path(td), dict(os.environ),
                    Path(td) / "out.log", timeout=10, stop_event=stop)
            finally:
                timer.cancel()
        self.assertTrue(result["interrupted"])
        self.assertLess(result["wall_ms"], 3000)
        self.assertGreaterEqual(result["wall_ms"], 250)

    def test_new_run_dir_retries_on_collision(self):
        class FakeUUID:
            def __init__(self, hexed):
                self.hex = hexed

        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            fakes = [FakeUUID("a" * 32), FakeUUID("a" * 32),
                     FakeUUID("b" * 32)]
            with mock.patch.object(run_muse, "RUNS", runs), \
                    mock.patch.object(run_muse.uuid, "uuid4",
                                      side_effect=fakes):
                first, first_dir = run_muse.new_run_dir()
                second, second_dir = run_muse.new_run_dir()
            self.assertNotEqual(first, second)
            self.assertTrue(first_dir.is_dir())
            self.assertTrue(second_dir.is_dir())

    def _main_error(self, argv):
        import contextlib
        err = io.StringIO()
        with mock.patch.object(sys, "argv", argv):
            with contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as ctx:
                    run_muse.main()
        self.assertEqual(ctx.exception.code, 2)
        return err.getvalue()

    def test_race_without_compare_is_an_error(self):
        err = self._main_error(["run-muse", "--race", "hi"])
        self.assertIn("--race needs --compare", err)

    def test_server_session_row_carries_raced(self):
        base = {"run_id": "x", "at": None, "prompt": "", "model": "m",
                "wall_ms": None, "calls": [], "provider": "meta"}
        self.assertTrue(server.session_row(
            dict(base, raced=True))["raced"])
        self.assertFalse(server.session_row(base)["raced"])


class SuiteTest(unittest.TestCase):
    def _write_suite(self, td, data):
        path = Path(td) / "suite.json"
        path.write_text(json.dumps(data) if not isinstance(data, str)
                        else data)
        return path

    def test_load_suite_entries_and_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._write_suite(td, {"prompts": [
                {"name": "sky", "prompt": "why blue",
                 "minimal": True},
                {"name": "tools", "prompt": "count lines",
                 "provider": "meta", "model": "fake-m"},
            ]})
            entries = run_muse.load_suite(path)
        self.assertEqual([e["name"] for e in entries], ["sky", "tools"])
        self.assertEqual(entries[0]["provider"],
                         run_muse.DEFAULT_PROVIDER)
        self.assertIsNone(entries[0]["model"])
        self.assertTrue(entries[0]["minimal"])
        self.assertFalse(entries[1]["minimal"])
        self.assertEqual(entries[1]["model"], "fake-m")

    def test_load_suite_rejects_bad_files(self):
        with tempfile.TemporaryDirectory() as td:
            cases = [
                "{not json",
                {"prompts": []},
                {"prompts": [{"name": "x"}]},
                {"prompts": [{"name": "x", "prompt": "a"},
                             {"name": "x", "prompt": "b"}]},
            ]
            for data in cases:
                with self.assertRaises(ValueError):
                    run_muse.load_suite(self._write_suite(td, data))
            with self.assertRaises(ValueError):
                run_muse.load_suite(Path(td) / "missing.json")
            with self.assertRaises(ValueError) as ctx:
                run_muse.load_suite(self._write_suite(
                    td, {"prompts": [{"name": "x", "prompt": "a"},
                                     {"name": "x", "prompt": "b"}]}))
            self.assertIn("duplicate", str(ctx.exception))

    def test_run_records_suite_fields(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            old_runs, old_fn = run_muse.RUNS, run_muse.run_anthropic
            run_muse.RUNS = runs
            run_muse.run_anthropic = lambda *a, **k: \
                (_ for _ in ()).throw(KeyboardInterrupt())
            try:
                report = run_muse.run_prompt(
                    "hi", provider="anthropic", model="m",
                    suite_id="suite1", suite_prompt="sky")
                single = run_muse.run_prompt(
                    "hi", provider="anthropic", model="m")
            finally:
                run_muse.RUNS, run_muse.run_anthropic = old_runs, old_fn
            self.assertEqual(report["suite_id"], "suite1")
            self.assertEqual(report["suite_prompt"], "sky")
            self.assertIsNone(single["suite_id"])
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                data = server.read_logs(report["run_id"])
            finally:
                server.INDEX = old
            picked = next(s for s in data["sessions"]
                          if s["run_id"] == report["run_id"])
            self.assertEqual(picked["suite_id"], "suite1")
            self.assertEqual(picked["suite_prompt"], "sky")

    def test_run_suite_repeats_each_entry_and_reports_failure(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._write_suite(td, {"prompts": [
                {"name": "a", "prompt": "pa"},
                {"name": "b", "prompt": "pb", "minimal": True},
            ]})
            calls = []

            def fake_run(prompt, **kwargs):
                calls.append((prompt, kwargs))
                status = "failed" if prompt == "pb" else "completed"
                return {"status": status}

            old = (run_muse.run_prompt, run_muse.RUNS,
                   run_muse.harness_version)
            run_muse.run_prompt = fake_run
            run_muse.RUNS = Path(td) / "no-runs"
            run_muse.harness_version = lambda p: "v-now"
            try:
                code = run_muse.run_suite(path, timeout=9, repeat=2)
            finally:
                (run_muse.run_prompt, run_muse.RUNS,
                 run_muse.harness_version) = old
        self.assertEqual(code, 1)
        self.assertEqual([c[0] for c in calls], ["pa", "pb", "pa", "pb"])
        self.assertTrue(all(c[1]["suite_id"] for c in calls))
        self.assertEqual(len({c[1]["suite_id"] for c in calls}), 1)
        self.assertEqual(calls[1][1]["suite_prompt"], "b")
        self.assertTrue(calls[1][1]["minimal"])
        self.assertFalse(calls[0][1]["minimal"])

    def test_suite_version_notice_only_on_change(self):
        self.assertIsNone(run_muse.suite_version_notice(
            None, "v2", "meta"))
        self.assertIsNone(run_muse.suite_version_notice(
            "v1", "v1", "meta"))
        self.assertIsNone(run_muse.suite_version_notice(
            "v1", None, "meta"))
        notice = run_muse.suite_version_notice("v1", "v2", "meta")
        self.assertIn("was v1, now v2", notice)

    def test_suite_flag_rejects_prompt_and_compare(self):
        import contextlib
        for argv in (["run-muse", "hi", "--suite"],
                     ["run-muse", "--suite", "--compare", "meta"]):
            err = io.StringIO()
            with mock.patch.object(sys, "argv", argv):
                with contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as ctx:
                        run_muse.main()
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn("--suite takes no prompt", err.getvalue())


class PricingTest(unittest.TestCase):
    def test_parse_pricing_shapes(self):
        self.assertEqual(run_muse.parse_pricing(None), {})
        self.assertEqual(run_muse.parse_pricing(""), {})
        flat = run_muse.parse_pricing(
            {"input_per_mtok": 4, "output_per_mtok": 20})
        self.assertEqual(flat["*"]["input_per_mtok"], 4.0)
        by_model = run_muse.parse_pricing(
            '{"m1": {"input_per_mtok": 1, "output_per_mtok": 2}}')
        self.assertEqual(by_model["m1"]["output_per_mtok"], 2.0)

    def test_parse_pricing_rejects_bad_values(self):
        for raw in ("{not json", [], {"m": {"input_per_mtok": -1,
                                           "output_per_mtok": 2}},
                    {"m": {"input_per_mtok": 1}},
                    {"m": {"input_per_mtok": True,
                           "output_per_mtok": 2}}):
            with self.assertRaises(ValueError):
                run_muse.parse_pricing(raw)

    def test_compute_cost_from_totals_and_calls(self):
        pricing = run_muse.parse_pricing(
            {"m": {"input_per_mtok": 4, "output_per_mtok": 20}})
        cost, used = run_muse.compute_cost(
            "m", {"input_tokens": 1000000, "output_tokens": 500000},
            [], pricing)
        self.assertAlmostEqual(cost, 14.0)
        self.assertEqual(used["model"], "m")
        calls = [{"input_tokens": 10, "output_tokens": 5},
                 {"input_tokens": 20, "output_tokens": 5}]
        cost, _ = run_muse.compute_cost("m", None, calls, pricing)
        self.assertAlmostEqual(cost, (30 * 4 + 10 * 20) / 1000000)

    def test_compute_cost_missing_data_is_none(self):
        pricing = run_muse.parse_pricing(
            {"input_per_mtok": 1, "output_per_mtok": 1})
        self.assertEqual(run_muse.compute_cost("m", None, [],
                                                 pricing),
                         (None, None))
        partial = [{"input_tokens": 10, "output_tokens": None}]
        self.assertEqual(run_muse.compute_cost("m", None, partial,
                                                 pricing),
                         (None, None))
        unpriced = run_muse.parse_pricing(
            {"other": {"input_per_mtok": 1, "output_per_mtok": 1}})
        self.assertEqual(run_muse.compute_cost(
            "m", {"input_tokens": 5, "output_tokens": 5}, [],
            unpriced), (None, None))

    def _run_with_fake(self, fake_name, result, **kwargs):
        with tempfile.TemporaryDirectory() as td:
            old = (run_muse.RUNS, getattr(run_muse, fake_name))
            run_muse.RUNS = Path(td) / "muse-runs"
            setattr(run_muse, fake_name, lambda *a, **k: result)
            try:
                return run_muse.run_prompt("hi", **kwargs)
            finally:
                run_muse.RUNS, = old[:1]
                setattr(run_muse, fake_name, old[1])

    def test_run_prompt_computes_cost_and_keeps_reported(self):
        pricing = run_muse.parse_pricing(
            {"input_per_mtok": 1000000, "output_per_mtok": 1000000})
        base = {"session_id": None, "wall_ms": 5, "exit_code": 0,
                "timed_out": False, "interrupted": False, "reply": "x",
                "calls": [{"model": "m", "duration_ms": 5,
                           "input_tokens": 2, "output_tokens": 1,
                           "cached_tokens": None,
                           "reasoning_tokens": None}],
                "timeline": [], "command": "fake",
                "usage_model": "m", "error_override": None}
        report = self._run_with_fake(
            "run_anthropic", dict(base), provider="anthropic",
            model="m", pricing=pricing)
        self.assertAlmostEqual(report["cost_usd"], 3.0)
        self.assertEqual(report["cost_source"], "computed")
        reported = dict(base, cost_usd=9.5, totals={
            "input_tokens": 2, "output_tokens": 1,
            "cached_tokens": None}, api_ms=None, ttft_ms=None,
            num_turns=None)
        report = self._run_with_fake(
            "run_claude_code", reported, provider="claude-code",
            model="m", pricing=pricing)
        self.assertEqual(report["cost_usd"], 9.5)
        self.assertEqual(report["cost_source"], "reported")

    def test_muse_reported_cost_yields_to_own_rates(self):
        pricing = run_muse.parse_pricing(
            {"input_per_mtok": 1000000, "output_per_mtok": 1000000})
        result = {"session_id": None, "wall_ms": 5, "exit_code": 0,
                  "timed_out": False, "interrupted": False,
                  "reply": "x", "calls": [], "timeline": [],
                  "command": "fake", "usage_model": "muse-wonder-1.0",
                  "error_override": None, "api_ms": None,
                  "ttft_ms": None, "num_turns": None, "cost_usd": 9.5,
                  "totals": {"input_tokens": 2, "output_tokens": 1,
                             "cached_tokens": None}}
        report = self._run_with_fake(
            "run_claude_code", dict(result), provider="claude-code",
            model="muse-wonder-1.0", pricing=pricing)
        self.assertAlmostEqual(report["cost_usd"], 3.0)
        self.assertEqual(report["cost_source"], "computed")
        report = self._run_with_fake(
            "run_claude_code", dict(result), provider="claude-code",
            model="muse-wonder-1.0", pricing={})
        self.assertEqual(report["cost_usd"], 9.5)
        self.assertEqual(report["cost_source"], "reported")
        self.assertIsNone(run_muse.counted_cost(
            report["model"], report["cost_usd"],
            report["cost_source"]))

    def test_counted_cost_rule(self):
        self.assertIsNone(run_muse.counted_cost("muse-x", 5,
                                                  "reported"))
        self.assertIsNone(run_muse.counted_cost("muse-x", 5, None))
        self.assertEqual(run_muse.counted_cost("muse-x", 5,
                                                 "computed"), 5)
        self.assertEqual(run_muse.counted_cost("muse-x", 5,
                                                 "list"), 5)
        self.assertEqual(run_muse.counted_cost("claude-y", 5,
                                                 "reported"), 5)
        self.assertIsNone(run_muse.counted_cost("claude-y", None,
                                                  "reported"))

    def test_terminal_summary_hides_muse_reported_cost(self):
        import contextlib
        r = {"wall_ms": 5, "reply": "", "totals": None,
             "calls": [{"duration_ms": 5, "input_tokens": 2,
                        "output_tokens": 1}]}
        base = {"provider": "claude-code", "model": "muse-wonder-1.0",
                "status": "completed", "metrics_unavailable": False,
                "cost_usd": 9.5, "cost_source": "reported",
                "error": None, "run_id": "x",
                "timeout_seconds": 300}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_muse.print_summary(dict(base), r, Path("/tmp"))
        self.assertNotIn("cost $", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_muse.print_summary(
                dict(base, cost_source="computed"), r, Path("/tmp"))
        self.assertIn("cost $9.5000 (at your rates)", out.getvalue())

    def test_server_session_row_carries_cost_source(self):
        base = {"run_id": "x", "at": None, "prompt": "", "model": "m",
                "wall_ms": None, "calls": [], "provider": "meta",
                "cost_usd": 1.25, "cost_source": "computed"}
        row = server.session_row(base)
        self.assertEqual(row["cost_usd"], 1.25)
        self.assertEqual(row["cost_source"], "computed")
        snap = {"window": {"used_percent": 1, "resets_at_ms": 2},
                "weekly": {"used_percent": 3, "resets_at_ms": 4}}
        delta = {"window": 1, "weekly": None}
        row = server.session_row(dict(
            base, pricing={"model": "m"}, allowance_start=snap,
            allowance_end=snap, allowance_delta=delta))
        self.assertEqual(row["pricing"], {"model": "m"})
        self.assertEqual(row["allowance_start"], snap)
        self.assertEqual(row["allowance_end"], snap)
        self.assertEqual(row["allowance_delta"], delta)

    def test_list_cost_totals_split_fresh_and_cached(self):
        # Totals record input including cached (Claude Code shape).
        # Fresh 700k at $4, cached 300k at $0.20, out 100k at $20.
        cost, used = pricing.list_cost(
            "muse-wonder-1.0",
            {"input_tokens": 1000000, "cached_tokens": 300000,
             "output_tokens": 100000}, None)
        self.assertAlmostEqual(cost, 2.8 + 0.06 + 2.0)
        self.assertEqual(used["source"], pricing.LIST_SOURCE)
        self.assertEqual(used["fetched"], "2026-10-31")
        self.assertEqual(used["cached_per_mtok"], 0.20)

    def test_list_cost_calls_are_additive(self):
        # Calls record input and cached separately (direct API).
        calls = [{"input_tokens": 500000, "cached_tokens": 100000,
                  "output_tokens": 50000},
                 {"input_tokens": 500000, "cached_tokens": 0,
                  "output_tokens": 50000}]
        cost, _ = pricing.list_cost("muse-wonder-1.0", None, calls)
        self.assertAlmostEqual(cost, 4.0 + 0.02 + 2.0)

    def test_list_cost_missing_count_is_none(self):
        model = "muse-wonder-1.0"
        for totals in ({"input_tokens": None, "cached_tokens": 1,
                        "output_tokens": 1},
                       {"input_tokens": 1, "cached_tokens": None,
                        "output_tokens": 1},
                       {"input_tokens": 1, "cached_tokens": 1,
                        "output_tokens": None},
                       {"input_tokens": 1, "cached_tokens": 5,
                        "output_tokens": 1}):
            self.assertEqual(pricing.list_cost(model, totals, None),
                             (None, None))
        partial = [{"input_tokens": 1, "cached_tokens": None,
                    "output_tokens": 1}]
        self.assertEqual(pricing.list_cost(model, None, partial),
                         (None, None))
        self.assertEqual(pricing.list_cost(model, None, []),
                         (None, None))
        # No public price. Never borrowed from the other model.
        self.assertEqual(pricing.list_cost(
            "muse-wonder-full-1.0",
            {"input_tokens": 10, "cached_tokens": 0,
             "output_tokens": 10}, None), (None, None))

    def test_allowance_snapshot_both_shapes(self):
        cli = json.loads((HERE / "fixtures" / "muse-usage.json")
                         .read_text())
        snap = pricing.allowance_snapshot(cli)
        self.assertEqual(snap, {
            "window": {"used_percent": 12,
                       "resets_at_ms": 1793554337000},
            "weekly": {"used_percent": 52,
                       "resets_at_ms": 1793577600000}})
        stream = {"tier": None,
                  "window": {"used_percent": 3, "resets_at_ms": 111},
                  "weekly": {"used_percent": 19, "resets_at_ms": 222},
                  "as_of_ms": 333, "source": "stream"}
        self.assertEqual(pricing.allowance_snapshot(stream), {
            "window": {"used_percent": 3, "resets_at_ms": 111},
            "weekly": {"used_percent": 19, "resets_at_ms": 222}})
        self.assertIsNone(pricing.allowance_snapshot(None))
        self.assertIsNone(pricing.allowance_snapshot({}))
        # A malformed limit is None on its own. The other is kept.
        partial = json.loads((HERE / "fixtures" / "muse-usage.json")
                             .read_text())
        del partial["allowance"]["weekly"]
        self.assertEqual(pricing.allowance_snapshot(partial), {
            "window": {"used_percent": 12,
                       "resets_at_ms": 1793554337000},
            "weekly": None})
        partial = json.loads((HERE / "fixtures" / "muse-usage.json")
                             .read_text())
        partial["allowance"]["window"]["usedPercent"] = "12"
        self.assertEqual(pricing.allowance_snapshot(partial), {
            "window": None,
            "weekly": {"used_percent": 52,
                       "resets_at_ms": 1793577600000}})
        partial = json.loads((HERE / "fixtures" / "muse-usage.json")
                             .read_text())
        partial["allowance"] = {"window": {"usedPercent": "x"}}
        self.assertIsNone(pricing.allowance_snapshot(partial))
        # Delta still lands for the surviving limit alone.
        start = {"window": {"used_percent": 10, "resets_at_ms": 100},
                 "weekly": None}
        end = {"window": {"used_percent": 12, "resets_at_ms": 100},
               "weekly": {"used_percent": 51, "resets_at_ms": 200}}
        self.assertEqual(pricing.allowance_delta(start, end),
                         {"window": 2, "weekly": None})

    def test_allowance_delta_and_reset_guard(self):
        start = {"window": {"used_percent": 10, "resets_at_ms": 100},
                 "weekly": {"used_percent": 50, "resets_at_ms": 200}}
        end = {"window": {"used_percent": 12, "resets_at_ms": 100},
               "weekly": {"used_percent": 51, "resets_at_ms": 200}}
        self.assertEqual(pricing.allowance_delta(start, end),
                         {"window": 2, "weekly": 1})
        self.assertEqual(pricing.allowance_delta(start, start),
                         {"window": 0, "weekly": 0})
        reset = {"window": {"used_percent": 1, "resets_at_ms": 900},
                 "weekly": {"used_percent": 51, "resets_at_ms": 200}}
        self.assertEqual(pricing.allowance_delta(start, reset),
                         {"window": None, "weekly": 1})
        down = {"window": {"used_percent": 9, "resets_at_ms": 100},
                "weekly": {"used_percent": 51, "resets_at_ms": 200}}
        self.assertEqual(pricing.allowance_delta(start, down),
                         {"window": None, "weekly": 1})
        empty = {"window": None, "weekly": None}
        self.assertEqual(pricing.allowance_delta(None, end), empty)
        self.assertEqual(pricing.allowance_delta(start, None), empty)

    def test_list_beats_reported_and_own_rates_win(self):
        result = {"session_id": None, "wall_ms": 5, "exit_code": 0,
                  "timed_out": False, "interrupted": False,
                  "reply": "x", "calls": [], "timeline": [],
                  "command": "fake", "usage_model": "muse-wonder-1.0",
                  "error_override": None, "api_ms": None,
                  "ttft_ms": None, "num_turns": None, "cost_usd": 9.5,
                  "totals": {"input_tokens": 1000,
                             "output_tokens": 100,
                             "cached_tokens": 200}}
        report = self._run_with_fake(
            "run_claude_code", dict(result), provider="claude-code",
            model="muse-wonder-1.0", pricing={})
        self.assertAlmostEqual(report["cost_usd"], 0.00524)
        self.assertEqual(report["cost_source"], "list")
        self.assertEqual(report["pricing"]["source"],
                         pricing.LIST_SOURCE)
        own = run_muse.parse_pricing(
            {"input_per_mtok": 1000000, "output_per_mtok": 1000000})
        report = self._run_with_fake(
            "run_claude_code", dict(result), provider="claude-code",
            model="muse-wonder-1.0", pricing=own)
        self.assertAlmostEqual(report["cost_usd"], 1100.0)
        self.assertEqual(report["cost_source"], "computed")

    def test_capture_allowance_start_with_fake_runner(self):
        fixture = (HERE / "fixtures" / "muse-usage.json").read_text()

        class Proc:
            def __init__(self, code, out):
                self.returncode, self.stdout = code, out

        snap = _real_capture_allowance_start(
            runner=lambda *a, **k: Proc(0, fixture))
        self.assertEqual(snap["window"]["used_percent"], 12)
        self.assertIsNone(_real_capture_allowance_start(
            runner=lambda *a, **k: Proc(1, "")))
        self.assertIsNone(_real_capture_allowance_start(
            runner=lambda *a, **k: Proc(0, "not json")))

        def boom(*a, **k):
            raise OSError("no binary")

        self.assertIsNone(_real_capture_allowance_start(runner=boom))

    def test_end_snapshot_parsed_from_stream(self):
        # Stub the harness process so run_muse_exec parses a
        # recorded-style run_usage line from its event stream.
        usage_line = json.dumps({"payload": {
            "kind": "run_usage",
            "models": [{"model": "muse-wonder-full-1.0"}],
            "allowance": {
                "tier": None,
                "window": {"used_percent": 14, "resets_at_ms": 100},
                "weekly": {"used_percent": 51, "resets_at_ms": 200},
                "as_of_ms": 50, "source": "stream"}}})
        terminal_line = json.dumps({"payload": {
            "kind": "run_terminal", "text": "hi"}})

        def fake_run_process(cmd, cwd, env, stdout_path, timeout,
                             **kwargs):
            Path(stdout_path).write_text(
                usage_line + "\n" + terminal_line + "\n")
            return {"wall_ms": 5, "exit_code": 1,
                    "timed_out": False, "interrupted": False}

        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            run_dir.mkdir()
            with mock.patch.object(run_muse, "run_process",
                                   fake_run_process), \
                    mock.patch.object(run_muse, "harvest_calls",
                                      lambda sid: []):
                result = run_muse.run_muse_exec(
                    "hi", run_dir, "meta", "muse-wonder-full-1.0",
                    False, 60, session_id="s-allowance-test")
        self.assertEqual(result["allowance_end"], {
            "window": {"used_percent": 14, "resets_at_ms": 100},
            "weekly": {"used_percent": 51, "resets_at_ms": 200}})

    def test_run_prompt_records_allowance_delta(self):
        import contextlib
        start = {"window": {"used_percent": 12, "resets_at_ms": 100},
                 "weekly": {"used_percent": 50, "resets_at_ms": 200}}
        end = {"window": {"used_percent": 14, "resets_at_ms": 100},
               "weekly": {"used_percent": 51, "resets_at_ms": 200}}
        result = run_muse._empty_result(
            "fake", exit_code=0, wall_ms=5, allowance_end=end)
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            out = io.StringIO()
            with mock.patch.object(run_muse, "RUNS", runs), \
                    mock.patch.object(run_muse, "run_muse_exec",
                                      lambda *a, **k: result), \
                    mock.patch.object(
                        run_muse, "_capture_allowance_start",
                        lambda: start), \
                    contextlib.redirect_stdout(out):
                report = run_muse.run_prompt(
                    "hi", provider="meta",
                    model="muse-wonder-full-1.0")
            entries = [json.loads(line) for line in
                       (runs / "index.jsonl").read_text().splitlines()]
        self.assertEqual(entries[0]["allowance_start"], start)
        self.assertEqual(report["allowance_start"], start)
        self.assertEqual(report["allowance_end"], end)
        self.assertEqual(report["allowance_delta"],
                         {"window": 2, "weekly": 1})
        self.assertIn("Muse plan: used 2% of short-term limit "
                      "(12→14%), 1% of weekly limit (50→51%)",
                      out.getvalue())

    def test_meta_run_with_rates_records_no_usd_cost(self):
        # Own rates apply only to paid providers. A subscription
        # run keeps its allowance fields and gets no USD cost,
        # even with a rate set for its model.
        start = {"window": {"used_percent": 12, "resets_at_ms": 100},
                 "weekly": {"used_percent": 50, "resets_at_ms": 200}}
        end = {"window": {"used_percent": 14, "resets_at_ms": 100},
               "weekly": {"used_percent": 51, "resets_at_ms": 200}}
        result = run_muse._empty_result(
            "fake", exit_code=0, wall_ms=5, allowance_end=end,
            calls=[{"duration_ms": 5, "input_tokens": 2000000,
                    "output_tokens": 1000, "cached_tokens": 0}])
        own = run_muse.parse_pricing(
            {"muse-wonder-full-1.0": {"input_per_mtok": 10,
                                      "output_per_mtok": 10}})
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            out = io.StringIO()
            import contextlib
            with mock.patch.object(run_muse, "RUNS", runs), \
                    mock.patch.object(run_muse, "run_muse_exec",
                                      lambda *a, **k: result), \
                    mock.patch.object(
                        run_muse, "_capture_allowance_start",
                        lambda: start), \
                    contextlib.redirect_stdout(out):
                report = run_muse.run_prompt(
                    "hi", provider="meta",
                    model="muse-wonder-full-1.0", pricing=own)
        self.assertIsNone(report["cost_usd"])
        self.assertIsNone(report["cost_source"])
        self.assertIsNone(report["pricing"])
        self.assertEqual(report["allowance_start"], start)
        self.assertEqual(report["allowance_end"], end)
        self.assertEqual(report["allowance_delta"],
                         {"window": 2, "weekly": 1})
        self.assertNotIn("$", out.getvalue())

    def test_capture_failure_still_records_run(self):
        # The real capture, with injected failing runners. Each
        # failure mode gives None and never raises.
        import subprocess as sp

        class Proc:
            def __init__(self, code, out):
                self.returncode, self.stdout = code, out

        capture = _real_capture_allowance_start
        self.assertIsNone(capture(
            runner=lambda *a, **k: Proc(1, "")))
        self.assertIsNone(capture(
            runner=lambda *a, **k: Proc(0, "not json")))

        def timed_out(*a, **k):
            raise sp.TimeoutExpired(cmd="muse usage", timeout=15)

        self.assertIsNone(capture(runner=timed_out))
        end = {"window": {"used_percent": 14, "resets_at_ms": 100},
               "weekly": {"used_percent": 51, "resets_at_ms": 200}}
        result = run_muse._empty_result(
            "fake", exit_code=0, wall_ms=5, allowance_end=end)
        self.assertIsNone(run_muse._capture_allowance_start())
        report = self._run_with_fake(
            "run_muse_exec", result, provider="meta",
            model="muse-wonder-full-1.0")
        self.assertIsNone(report["allowance_start"])
        self.assertEqual(report["allowance_end"], end)
        self.assertEqual(report["allowance_delta"],
                         {"window": None, "weekly": None})

    def test_terminal_summary_list_label_and_allowance(self):
        import contextlib
        r = {"wall_ms": 5, "reply": "", "totals": None,
             "calls": [{"duration_ms": 5, "input_tokens": 2,
                        "output_tokens": 1}]}
        base = {"provider": "claude-code", "model": "muse-wonder-1.0",
                "status": "completed", "metrics_unavailable": False,
                "cost_usd": 0.25, "cost_source": "list",
                "error": None, "run_id": "x",
                "timeout_seconds": 300,
                "allowance_start": {
                    "window": {"used_percent": 12, "resets_at_ms": 1},
                    "weekly": {"used_percent": 52, "resets_at_ms": 2}},
                "allowance_end": {
                    "window": {"used_percent": 14, "resets_at_ms": 1},
                    "weekly": {"used_percent": 53, "resets_at_ms": 9}},
                "allowance_delta": {"window": 2, "weekly": None}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_muse.print_summary(dict(base), r, Path("/tmp"))
        text = out.getvalue()
        self.assertIn("cost $0.2500 (at Meta list)", text)
        # Missing weekly reading drops its clause. No dash prose.
        self.assertIn("Muse plan: used 2% of short-term limit (12→14%)",
                      text)
        self.assertNotIn("weekly", text.split("Muse plan:")[1])

    def test_terminal_summary_under_one_percent(self):
        import contextlib
        snap = {"window": {"used_percent": 12, "resets_at_ms": 1},
                "weekly": {"used_percent": 52, "resets_at_ms": 2}}
        report = {"provider": "meta", "model": "muse-wonder-full-1.0",
                  "status": "completed", "metrics_unavailable": False,
                  "cost_usd": None, "cost_source": None,
                  "error": None, "run_id": "x",
                  "timeout_seconds": 300,
                  "allowance_start": snap, "allowance_end": snap,
                  "allowance_delta": {"window": 0, "weekly": 0}}
        r = {"wall_ms": 5, "reply": "", "totals": None,
             "calls": [{"duration_ms": 5, "input_tokens": 2,
                        "output_tokens": 1}]}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_muse.print_summary(report, r, Path("/tmp"))
        text = out.getvalue()
        # Equal readings moved less than one point. Exact, not "+0%".
        self.assertIn("Muse plan: used under 1% of short-term limit "
                      "(12→12%), under 1% of weekly limit (52→52%)",
                      text)
        self.assertNotIn("0% of", text)


class ManifestTest(unittest.TestCase):
    def _write(self, td, data):
        path = Path(td) / "bench.json"
        path.write_text(json.dumps(data))
        return path

    def _patched_suite(self, td, fake_run):
        old = (run_muse.run_prompt, run_muse.RUNS,
               run_muse.harness_version, run_muse.env_pricing)
        run_muse.run_prompt = fake_run
        run_muse.RUNS = Path(td) / "no-runs"
        run_muse.harness_version = lambda p: "v-now"
        run_muse.env_pricing = lambda: {}
        return old

    def _restore(self, old):
        (run_muse.run_prompt, run_muse.RUNS,
         run_muse.harness_version, run_muse.env_pricing) = old

    def test_load_manifest_settings_and_file_prompt(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "big.md").write_text("prompt from file")
            path = self._write(td, {
                "settings": {"concurrency": 2, "repeat": 1,
                             "max_cost_usd": 5,
                             "pricing": {"input_per_mtok": 1,
                                         "output_per_mtok": 2}},
                "prompts": [
                    {"name": "a", "file": "big.md", "skip": True,
                     "timeout_seconds": 60}]})
            manifest = run_muse.load_manifest(path)
        entry = manifest["entries"][0]
        self.assertEqual(entry["prompt"], "prompt from file")
        self.assertTrue(entry["skip"])
        self.assertEqual(entry["timeout_seconds"], 60)
        self.assertEqual(manifest["settings"]["concurrency"], 2)
        self.assertEqual(
            manifest["settings"]["pricing"]["*"]["output_per_mtok"],
            2.0)

    def test_load_manifest_rejects_bad_new_fields(self):
        bad = [
            {"prompts": [{"name": "a", "prompt": "p", "file": "f.md"}]},
            {"prompts": [{"name": "a", "file": "missing.md"}]},
            {"prompts": [{"name": "a", "prompt": "p", "skip": "yes"}]},
            {"prompts": [{"name": "a", "prompt": "p",
                          "timeout_seconds": 0}]},
            {"settings": {"concurrency": 99},
             "prompts": [{"name": "a", "prompt": "p"}]},
            {"settings": {"max_cost_usd": -1},
             "prompts": [{"name": "a", "prompt": "p"}]},
        ]
        with tempfile.TemporaryDirectory() as td:
            for data in bad:
                with self.assertRaises(ValueError):
                    run_muse.load_manifest(self._write(td, data))

    def test_effective_timeout_precedence(self):
        entry = {"provider": "meta", "timeout_seconds": 60}
        settings = {"timeout_seconds": 600}
        self.assertEqual(run_muse.effective_timeout(
            entry, settings, 9), 9)
        self.assertEqual(run_muse.effective_timeout(
            entry, settings, None), 60)
        self.assertEqual(run_muse.effective_timeout(
            {"provider": "meta", "timeout_seconds": None},
            settings, None), 600)
        self.assertEqual(run_muse.effective_timeout(
            {"provider": "anthropic", "timeout_seconds": None},
            {"timeout_seconds": None}, None), 300)

    def test_run_suite_honours_skip_and_entry_timeout(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {"prompts": [
                {"name": "a", "prompt": "pa", "timeout_seconds": 42},
                {"name": "b", "prompt": "pb", "skip": True}]})
            calls = []
            old = self._patched_suite(
                td, lambda p, **k: calls.append((p, k))
                or {"status": "completed", "wall_ms": 1})
            try:
                code = run_muse.run_suite(path, repeat=1)
            finally:
                self._restore(old)
        self.assertEqual(code, 0)
        self.assertEqual([c[0] for c in calls], ["pa"])
        self.assertEqual(calls[0][1]["timeout"], 42)

    def test_dry_run_runs_nothing_and_writes_no_state(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {"prompts": [
                {"name": "a", "prompt": "pa", "provider": "anthropic"}]})
            calls = []
            old = self._patched_suite(
                td, lambda p, **k: calls.append(p)
                or {"status": "completed"})
            out = io.StringIO()
            try:
                import contextlib
                with contextlib.redirect_stdout(out):
                    code = run_muse.run_suite(
                        path, repeat=1, dry_run=True, resume=True)
            finally:
                self._restore(old)
            self.assertFalse(
                run_muse.suite_state_path(path).exists())
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])
        self.assertIn("PAID", out.getvalue())
        self.assertIn("Dry run only", out.getvalue())

    def test_resume_skips_completed_and_keeps_suite_id(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {"prompts": [
                {"name": "a", "prompt": "pa"},
                {"name": "b", "prompt": "pb"}]})
            calls = []
            old = self._patched_suite(
                td, lambda p, **k: calls.append((p, k["suite_id"]))
                or {"status": "completed", "wall_ms": 1,
                    "run_id": "r-" + p, "cost_usd": 0.5})
            try:
                first = run_muse.run_suite(path, repeat=1, resume=True)
                second = run_muse.run_suite(path, repeat=1, resume=True)
            finally:
                self._restore(old)
            state = json.loads(
                run_muse.suite_state_path(path).read_text())
        self.assertEqual((first, second), (0, 0))
        self.assertEqual([c[0] for c in calls], ["pa", "pb"])
        self.assertEqual(state["entries"]["a#1"]["status"],
                         "completed")
        self.assertEqual(state["suite_id"], calls[0][1])

    def test_cost_budget_stops_starting_new_entries(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {
                "settings": {"max_cost_usd": 1.0},
                "prompts": [{"name": "a", "prompt": "pa"},
                            {"name": "b", "prompt": "pb"},
                            {"name": "c", "prompt": "pc"}]})
            calls = []
            old = self._patched_suite(
                td, lambda p, **k: calls.append(p)
                or {"status": "completed", "wall_ms": 1,
                    "model": "muse-wonder-full-1.0",
                    "cost_usd": 0.6, "cost_source": "computed"})
            try:
                code = run_muse.run_suite(path, repeat=1, resume=True)
            finally:
                self._restore(old)
            state = json.loads(
                run_muse.suite_state_path(path).read_text())
        self.assertEqual(code, 1)
        self.assertEqual(calls, ["pa", "pb"])
        self.assertEqual(state["entries"]["c#1"]["status"],
                         "not_started")
        self.assertEqual(state["entries"]["c#1"]["reason"],
                         "cost budget reached")

    def test_concurrency_runs_entries_in_parallel(self):
        import time
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {
                "settings": {"concurrency": 3},
                "prompts": [{"name": n, "prompt": "p" + n}
                            for n in "abc"]})

            def slow(prompt, **kwargs):
                time.sleep(0.25)
                return {"status": "completed", "wall_ms": 250}

            old = self._patched_suite(td, slow)
            started = time.monotonic()
            try:
                code = run_muse.run_suite(path, repeat=1)
            finally:
                self._restore(old)
            elapsed = time.monotonic() - started
        self.assertEqual(code, 0)
        self.assertLess(elapsed, 0.6)

    def test_sequential_interrupt_stops_the_suite(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {"prompts": [
                {"name": "a", "prompt": "pa"},
                {"name": "b", "prompt": "pb"}]})
            calls = []
            old = self._patched_suite(
                td, lambda p, **k: calls.append(p)
                or {"status": "interrupted", "wall_ms": 1})
            try:
                code = run_muse.run_suite(path, repeat=1, resume=True)
            finally:
                self._restore(old)
            state = json.loads(
                run_muse.suite_state_path(path).read_text())
        self.assertEqual(code, 130)
        self.assertEqual(calls, ["pa"])
        self.assertEqual(state["entries"]["b#1"]["status"],
                         "not_started")

    def test_concurrent_interrupt_keeps_finished_runs(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {
                "settings": {"concurrency": 3},
                "prompts": [{"name": n, "prompt": "p" + n}
                            for n in "abc"]})
            calls = []

            def fake(prompt, **kwargs):
                calls.append(prompt)
                if prompt == "pa":
                    return {"status": "completed", "wall_ms": 1,
                            "run_id": "r-a", "cost_usd": 0.5,
                            "model": "m", "cost_source": "computed"}
                stop = kwargs.get("stop_event")
                if stop is not None:
                    stop.wait(10)
                return {"status": "interrupted", "wall_ms": 1}

            real_as_completed = \
                run_muse.concurrent.futures.as_completed

            def interrupting(futures, timeout=None):
                gen = real_as_completed(futures)
                yield next(gen)
                raise KeyboardInterrupt

            old = self._patched_suite(td, fake)
            try:
                with mock.patch.object(
                        run_muse.concurrent.futures, "as_completed",
                        interrupting):
                    code = run_muse.run_suite(
                        path, repeat=1, resume=True)
            finally:
                self._restore(old)
            state = json.loads(
                run_muse.suite_state_path(path).read_text())
            self.assertEqual(code, 130)
            self.assertEqual(state["entries"]["a#1"]["status"],
                             "completed")
            second = []
            old = self._patched_suite(
                td, lambda p, **k: second.append(p)
                or {"status": "completed", "wall_ms": 1})
            try:
                code = run_muse.run_suite(path, repeat=1, resume=True)
            finally:
                self._restore(old)
        self.assertEqual(code, 0)
        self.assertNotIn("pa", second)
        self.assertEqual(sorted(second), ["pb", "pc"])

    def test_resume_budget_counts_failed_run_costs(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {
                "settings": {"max_cost_usd": 10},
                "prompts": [{"name": "a", "prompt": "pa"},
                            {"name": "b", "prompt": "pb"}]})
            run_muse.save_state(path, {
                "manifest": "bench.json", "suite_id": "old1",
                "entries": {"a#1": {
                    "status": "failed", "run_id": "r-old",
                    "model": "m", "cost_usd": 10.5,
                    "cost_source": "computed",
                    "wall_seconds": 1, "updated_at": None}}})
            calls = []
            old = self._patched_suite(
                td, lambda p, **k: calls.append(p)
                or {"status": "completed", "wall_ms": 1})
            try:
                code = run_muse.run_suite(path, repeat=1, resume=True)
            finally:
                self._restore(old)
        self.assertEqual(code, 1)
        self.assertEqual(calls, [])

    def test_budget_ignores_hidden_muse_reported_cost(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {
                "settings": {"max_cost_usd": 1},
                "prompts": [{"name": "a", "prompt": "pa"},
                            {"name": "b", "prompt": "pb"}]})
            calls = []
            old = self._patched_suite(
                td, lambda p, **k: calls.append(p)
                or {"status": "completed", "wall_ms": 1,
                    "model": "muse-wonder-1.0", "cost_usd": 100,
                    "cost_source": "reported"})
            try:
                code = run_muse.run_suite(path, repeat=1)
            finally:
                self._restore(old)
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["pa", "pb"])

    def test_dry_run_fresh_says_progress_is_ignored(self):
        import contextlib
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {"prompts": [
                {"name": "a", "prompt": "pa"}]})
            run_muse.save_state(path, {
                "manifest": "bench.json", "suite_id": "old1",
                "entries": {"a#1": {"status": "completed"}}})
            old = self._patched_suite(
                td, lambda p, **k: {"status": "completed"})
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out):
                    code = run_muse.run_suite(
                        path, repeat=1, dry_run=True, resume=True,
                        fresh=True)
            finally:
                self._restore(old)
        self.assertEqual(code, 0)
        self.assertIn("Fresh: saved progress will be ignored",
                      out.getvalue())
        self.assertNotIn("already completed", out.getvalue())

    def test_non_utf8_prompt_file_names_the_entry(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "bad.md").write_bytes(b"\xff\xfe\xfd")
            path = self._write(td, {"prompts": [
                {"name": "broken", "file": "bad.md"}]})
            with self.assertRaises(ValueError) as ctx:
                run_muse.load_manifest(path)
        self.assertIn("broken", str(ctx.exception))
        self.assertIn("UTF-8", str(ctx.exception))

    def test_run_suite_uses_preloaded_manifest_without_rereading(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {"prompts": [
                {"name": "a", "prompt": "pa"}]})
            manifest = run_muse.load_manifest(path)
            path.unlink()
            calls = []
            old = self._patched_suite(
                td, lambda p, **k: calls.append(p)
                or {"status": "completed", "wall_ms": 1})
            try:
                code = run_muse.run_suite(path, repeat=1,
                                           manifest=manifest)
            finally:
                self._restore(old)
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["pa"])

    def test_entry_model_matches_recorded_model(self):
        self.assertEqual(run_muse._entry_model(
            {"provider": "echo", "model": None}), "echo")
        self.assertEqual(run_muse._entry_model(
            {"provider": "meta", "model": "custom-m"}), "custom-m")

    def test_suite_option_flags_need_suite(self):
        import contextlib
        for argv in (["run-muse", "--dry-run", "hi"],
                     ["run-muse", "--suite", "--fresh"]):
            err = io.StringIO()
            with mock.patch.object(sys, "argv", argv):
                with contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as ctx:
                        run_muse.main()
            self.assertEqual(ctx.exception.code, 2)


class PaidNoticeTest(unittest.TestCase):
    def _run_with_ki(self, provider, model, fake_name):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            old_runs = run_muse.RUNS
            old_fn = getattr(run_muse, fake_name)
            run_muse.RUNS = runs
            setattr(run_muse, fake_name,
                    lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
            out = io.StringIO()
            try:
                with mock.patch.dict(os.environ, {
                        "ANTHROPIC_API_KEY": "secret-sentinel-a",
                        "MODEL_API_KEY": "secret-sentinel-m"}):
                    with contextlib.redirect_stdout(out):
                        run_muse.run_prompt("hi", provider=provider,
                                            model=model)
            finally:
                run_muse.RUNS = old_runs
                setattr(run_muse, fake_name, old_fn)
            return out.getvalue()

    def test_notice_names_key_per_model_and_never_prints_value(self):
        out = self._run_with_ki("anthropic", "claude-x", "run_anthropic")
        self.assertIn("Paid run: uses ANTHROPIC_API_KEY", out)
        self.assertNotIn("secret-sentinel", out)
        out = self._run_with_ki("claude-code", "muse-wonder-1.0",
                                "run_claude_code")
        self.assertIn("Paid run: uses MODEL_API_KEY", out)
        self.assertNotIn("secret-sentinel", out)
        out = self._run_with_ki("claude-code", "claude-sonnet-5-5",
                                "run_claude_code")
        self.assertIn("Paid run: uses ANTHROPIC_API_KEY", out)

    def test_no_notice_for_subscription_runs(self):
        out = self._run_with_ki("meta", "muse-wonder-1.0", "run_muse_exec")
        self.assertNotIn("Paid run", out)

    def test_mode_claude_switch_prints_notice(self):
        switched = run_muse.handle_command("/mode claude",
                                           {"mode": "single"})
        self.assertEqual(switched["mode"], "claude")
        self.assertIn("Paid run: uses MODEL_API_KEY", switched["text"])
        self.assertIn("Paid run: uses ANTHROPIC_API_KEY", switched["text"])
        meta = run_muse.handle_command("/mode meta", {"mode": "single"})
        self.assertNotIn("Paid run", meta["text"])


class DefaultTimeoutTest(unittest.TestCase):
    def test_default_timeout_per_provider(self):
        self.assertEqual(run_muse.default_timeout("meta"), 1800)
        self.assertEqual(run_muse.default_timeout("echo"), 1800)
        self.assertEqual(run_muse.default_timeout("claude-code"), 300)
        self.assertEqual(run_muse.default_timeout("anthropic"), 300)

    def _captured_timeout(self, provider, model, fake_name, **kwargs):
        import contextlib
        import io
        captured = {}

        # Each fake records the timeout argument by position.
        if fake_name in ("run_anthropic", "run_claude_code"):
            def fake(prompt, run_dir, mdl, timeout, **kwargs):
                captured["timeout"] = timeout
                return _completed()
        else:
            def fake(prompt, run_dir, prov, mdl, minimal, timeout,
                     session_id=None, **kwargs):
                captured["timeout"] = timeout
                return _completed(session_id=session_id)

        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            old_runs = run_muse.RUNS
            old_fn = getattr(run_muse, fake_name)
            run_muse.RUNS = runs
            setattr(run_muse, fake_name, fake)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    report = run_muse.run_prompt(
                        "hi", provider=provider, model=model, **kwargs)
            finally:
                run_muse.RUNS = old_runs
                setattr(run_muse, fake_name, old_fn)
        return captured["timeout"], report["timeout_seconds"]

    def test_run_prompt_resolves_timeout_per_provider(self):
        self.assertEqual(
            self._captured_timeout("anthropic", "claude-x",
                                   "run_anthropic"), (300, 300))
        self.assertEqual(
            self._captured_timeout("claude-code", "claude-x",
                                   "run_claude_code"), (300, 300))
        self.assertEqual(
            self._captured_timeout("meta", "muse-wonder-1.0",
                                   "run_muse_exec"), (1800, 1800))

    def test_explicit_timeout_wins_for_all_providers(self):
        self.assertEqual(
            self._captured_timeout("anthropic", "claude-x",
                                   "run_anthropic", timeout=42), (42, 42))
        self.assertEqual(
            self._captured_timeout("claude-code", "claude-x",
                                   "run_claude_code", timeout=42), (42, 42))
        self.assertEqual(
            self._captured_timeout("meta", "muse-wonder-1.0",
                                   "run_muse_exec", timeout=42), (42, 42))


class RunProcessTest(unittest.TestCase):
    def test_wall_time_excludes_reader_join(self):
        with tempfile.TemporaryDirectory() as td:
            result = run_muse.run_process(
                ["sh", "-c", "sleep 3 & echo hi"], Path(td),
                dict(os.environ), Path(td) / "out.log", timeout=10)
            self.assertLess(result["wall_ms"], 2000)
            self.assertTrue(
                any("hi" in line for _, line in result["lines"]))

    def test_timeout_killpg_process_lookup(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(run_muse.os, "killpg",
                                   side_effect=ProcessLookupError):
                result = run_muse.run_process(
                    ["sh", "-c", "sleep 0.3"], Path(td),
                    dict(os.environ), Path(td) / "out.log", timeout=0.1)
            self.assertTrue(result["timed_out"])


class VisibilityTest(unittest.TestCase):
    """Visibility: split, live state, turns, approval stop (sanitised)."""

    def _records(self, name):
        return run_muse.muse_log.read_records(HERE / "fixtures" / name)

    def test_muse_watcher_skips_unchanged_log_and_detects_updates(self):
        approval = self._records("session-approval.jsonl")[-1]
        parser = run_muse.muse_log
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "session.jsonl"
            path.write_text(json.dumps(SESSION_RECORD) + "\n")
            seen = {"path": path, "calls": 0}
            with mock.patch.object(parser, "read_records", wraps=parser.read_records) as read, \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                for _ in range(3):
                    self.assertIsNone(run_muse._live_watch("session", seen))
                self.assertEqual(read.call_count, 1)
                with path.open("a") as log:
                    log.write(json.dumps(SESSION_RECORD) + "\n")
                    log.write(json.dumps(approval) + "\n")
                for _ in range(2):
                    self.assertEqual(run_muse._live_watch("session", seen),
                                     ("needs_approval", "FakeTool"))
                self.assertEqual(read.call_count, 2)
                self.assertEqual(output.getvalue().count("call 2 ·"), 1)

    def test_muse_watcher_retries_read_error_without_an_append(self):
        path = HERE / "fixtures" / "session-approval.jsonl"
        seen = {"path": path, "calls": 0}
        with mock.patch.object(Path, "read_text", side_effect=OSError("temporary read failure")), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            self.assertIsNone(run_muse._live_watch("session", seen))
        self.assertEqual(run_muse._live_watch("session", seen), ("needs_approval", "FakeTool"))

    def test_muse_watcher_rediscovers_log_after_deletion(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = root / "session.jsonl"
            old.write_bytes((HERE / "fixtures" / "session-approval.jsonl").read_bytes())
            seen = {"path": old, "calls": 0}
            self.assertEqual(run_muse._live_watch("session", seen), ("needs_approval", "FakeTool"))
            old.unlink()
            self.assertIsNone(run_muse._live_watch("session", seen))
            self.assertNotIn("path", seen)
            self.assertNotIn("log_version", seen)
            new = root / "session" / "session.jsonl"
            new.parent.mkdir()
            new.write_text(json.dumps(SESSION_RECORD) + "\n")
            with mock.patch.dict(os.environ, {"MUSE_SESSIONS_DIR": td}), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertIsNone(run_muse._live_watch("session", seen))
                self.assertEqual(seen["path"], new)
                self.assertIn("call 1 ·", output.getvalue())

    def test_metadata_version_from_build_field(self):
        meta = run_muse.muse_log.session_metadata(
            self._records("session-turns.jsonl"))
        self.assertEqual(meta, {"model": "fake-model-1",
                                "provider": "fake-provider",
                                "version": "0.0.0-test"})

    def test_turn_boundaries_and_split_exclude_think_time(self):
        turns = run_muse.muse_log.split_turns(
            self._records("session-turns.jsonl"))
        self.assertEqual(len(turns), 2)
        self.assertEqual([t["prompt"] for t in turns],
                         ["fake prompt one", "fake prompt two"])
        # Turn 1: wall ends at last activity, not at the next prompt
        # 53 s later. Nested approval is not double-counted as tool.
        self.assertEqual(turns[0]["wall_ms"], 7300)
        self.assertEqual(turns[0]["split"], {
            "model_ms": 5000, "tool_ms": 1500,
            "approval_ms": 500, "muse_ms": 300})
        self.assertEqual(turns[1]["wall_ms"], 5800)
        self.assertEqual(turns[1]["split"], {
            "model_ms": 5000, "tool_ms": 500,
            "approval_ms": 0, "muse_ms": 300})
        self.assertEqual(turns[0]["version"], "0.0.0-test")

    def test_missing_duration_makes_turn_model_and_muse_none(self):
        # Strict: blank every recorded duration in a copy of the
        # turns fixture. The turn total is then unknown, and the
        # gap must not be absorbed as Muse time.
        import copy

        def blank(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key == "duration_ms":
                        node[key] = None
                    else:
                        blank(value)
            elif isinstance(node, list):
                for value in node:
                    blank(value)

        records = copy.deepcopy(self._records("session-turns.jsonl"))
        blank(records)
        turns = run_muse.muse_log.split_turns(records)
        self.assertEqual(len(turns), 2)
        self.assertIsNone(turns[0]["split"]["model_ms"])
        self.assertIsNone(turns[0]["split"]["muse_ms"])

    def test_call_started_before_turn_makes_model_time_unknown(self):
        import copy
        records = copy.deepcopy(self._records("session-turns.jsonl"))
        turns = run_muse.muse_log.split_turns(records)
        self.assertEqual([t["calls_started_before_turn"] for t in turns],
                         [0, 0])
        # Turn 2 opens at 60.1 s. Its call lands at 65.3 s. At 9 s
        # long it started at 56.3 s, inside turn 1.
        records[17]["payload"]["event"]["duration_ms"] = 9000
        turns = run_muse.muse_log.split_turns(records)
        self.assertEqual(turns[1]["calls_started_before_turn"], 1)
        self.assertIsNone(turns[1]["split"]["model_ms"])
        self.assertIsNone(turns[1]["split"]["muse_ms"])
        self.assertEqual(turns[0]["calls_started_before_turn"], 0)
        self.assertEqual(turns[0]["split"]["model_ms"], 5000)

    def test_server_dashes_model_time_when_calls_overlap(self):
        calls = [{"duration_ms": 53509, "input_tokens": 1}]
        flagged = {"run_id": "a", "provider": "muse-retro", "wall_ms": 60000,
                   "calls": calls, "calls_started_before_turn": 1}
        old = {"run_id": "b", "provider": "muse-retro", "wall_ms": 13632,
               "calls": calls}
        fine = {"run_id": "c", "provider": "muse-retro", "wall_ms": 60000,
                "calls": calls}
        for r in (flagged, old):
            row = server.session_row(r)
            self.assertIsNone(row["model_ms"])
            self.assertIsNone(row["overhead_ms"])
            self.assertEqual(row["model_note"], server.MODEL_OVERLAP_NOTE)
        row = server.session_row(fine)
        self.assertEqual(row["model_ms"], 53509)
        self.assertIsNone(row["model_note"])
        # A single run is not judged by sum against wall.
        single = dict(old, run_id="d", provider="meta")
        self.assertEqual(server.session_row(single)["model_ms"], 53509)
        self.assertIsNone(server.session_row(single)["model_note"])

    def test_missing_pair_shows_dash_never_an_estimate(self):
        turns = run_muse.muse_log.split_turns(
            self._records("session-missing-pair.jsonl"))
        self.assertEqual(len(turns), 1)
        self.assertIsNone(turns[0]["split"]["tool_ms"])
        self.assertEqual(turns[0]["split"]["approval_ms"], 0)
        self.assertIsNone(turns[0]["split"]["muse_ms"])
        # A live (not ended) trailing turn is held back, not recorded.
        self.assertEqual(run_muse.muse_log.split_turns(
            self._records("session-approval.jsonl")), [])

    def test_live_state_from_log(self):
        log = run_muse.muse_log
        turns = self._records("session-turns.jsonl")
        self.assertEqual(log.live_state([]),
                         {"state": "idle", "tool": None})
        self.assertEqual(log.live_state(turns[:3]),
                         {"state": "model call running", "tool": None})
        self.assertEqual(log.live_state(turns[:9]),
                         {"state": "tool running", "tool": "FakeTool"})
        self.assertEqual(log.live_state(turns),
                         {"state": "ended", "tool": None})
        self.assertEqual(
            log.live_state(self._records("session-approval.jsonl")),
            {"state": "waiting for approval", "tool": "FakeTool"})

    def test_input_traces_lanes_steps_and_omitted(self):
        traces = run_muse.muse_log.input_traces(
            self._records("session-xray.jsonl"))
        self.assertEqual([t["step"] for t in traces], [0, 1])
        self.assertEqual(traces[0]["total_bytes"], 1000)
        self.assertEqual(traces[0]["user_bytes"], 10)
        self.assertEqual(traces[0]["omitted_groups"], 0)
        self.assertEqual(traces[0]["lanes"][0], {
            "lane": "system_base", "source": "fake_default",
            "wire": "option:fake.instructions", "bytes": 600,
            "lane_count": 1})
        # Zero-byte groups stay in the data. The view decides display.
        self.assertEqual(traces[0]["lanes"][3]["bytes"], 0)
        self.assertEqual(traces[1]["omitted_groups"], 1)
        self.assertEqual(traces[1]["omitted_bytes"], 50)
        self.assertEqual(traces[1]["lanes"][2]["lane_count"], 3)

    def test_input_traces_absent_means_empty_never_invented(self):
        self.assertEqual(run_muse.muse_log.input_traces(
            self._records("session-approval.jsonl")), [])
        self.assertEqual(run_muse.muse_log.input_traces([]), [])

    def test_server_metrics_banner_skips_echo(self):
        base = {"at": datetime.now(timezone.utc).isoformat(),
                "prompt": "hi", "model": "m", "session_id": None,
                "context_mode": "full", "comparison_id": None,
                "status": "completed", "timeout_seconds": 1800,
                "wall_ms": 1000, "exit_code": 0, "reply": "hi",
                "calls": [], "metrics_unavailable": True, "error": None}
        with tempfile.TemporaryDirectory() as td:
            index = Path(td) / "index.jsonl"
            index.write_text("".join(json.dumps(dict(base, run_id=rid,
                                                     provider=p)) + "\n"
                                     for rid, p in (("run-echo", "echo"),
                                                    ("run-meta", "meta"))))
            old_index = server.INDEX
            server.INDEX = index
            try:
                echo = server.read_logs("run-echo")
                meta = server.read_logs("run-meta")
            finally:
                server.INDEX = old_index
            self.assertEqual(echo["errors"], [])
            self.assertEqual([e["error_type"] for e in meta["errors"]],
                             ["model metrics unavailable for this run"])

    def test_server_xray_field_from_session_log(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-xray").mkdir(parents=True)
            sess = Path(td) / "sessions" / "fake-session-xray"
            sess.mkdir(parents=True)
            (sess / "session.jsonl").write_text(
                (HERE / "fixtures" / "session-xray.jsonl").read_text())
            run = {"run_id": "run-xray",
                   "at": datetime.now(timezone.utc).isoformat(),
                   "prompt": "fake prompt", "model": "fake-model-1",
                   "provider": "meta", "session_id": "fake-session-xray",
                   "context_mode": "full", "comparison_id": None,
                   "status": "completed", "timeout_seconds": 1800,
                   "wall_ms": 10000, "exit_code": 0, "reply": "ok",
                   "calls": [], "metrics_unavailable": False,
                   "error": None}
            (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
            old_index = server.INDEX
            old_env = os.environ.get("MUSE_SESSIONS_DIR")
            server.INDEX = runs / "index.jsonl"
            server._SESSION_LOG_CACHE.clear()
            os.environ["MUSE_SESSIONS_DIR"] = str(Path(td) / "sessions")
            try:
                data = server.read_logs("run-xray")
            finally:
                server.INDEX = old_index
                server._SESSION_LOG_CACHE.clear()
                if old_env is None:
                    os.environ.pop("MUSE_SESSIONS_DIR", None)
                else:
                    os.environ["MUSE_SESSIONS_DIR"] = old_env
            self.assertEqual([t["total_bytes"] for t in data["xray"]],
                             [1000, 1250])

    def test_tool_intervals_named_nested_and_timed(self):
        out = run_muse.muse_log.tool_intervals(
            self._records("session-turns.jsonl"))
        self.assertEqual(out["unclosed_tools"], [])
        self.assertEqual(out["unclosed_approvals"], [])
        self.assertEqual(len(out["intervals"]), 3)
        tool = next(i for i in out["intervals"] if i["name"] == "FakeTool" and i["kind"] == "tool")
        appr = next(i for i in out["intervals"]
                    if i["kind"] == "approval")
        # Turn fixture: tool 5.3s -> 7.3s mark, approval nested
        # 5.4s -> 5.9s. Full durations stay recorded, wait separated.
        self.assertEqual(tool["name"], "FakeTool")
        self.assertEqual(tool["duration_ms"], 2000)
        self.assertEqual(tool["wait_ms"], 500)
        self.assertEqual(appr["name"], "FakeTool")
        self.assertEqual(appr["duration_ms"], 500)
        self.assertEqual(appr["wait_ms"], 0)
        self.assertLess(tool["start_at"], appr["start_at"])
        self.assertLess(appr["end_at"], tool["end_at"])

    def test_tool_intervals_unclosed_never_get_durations(self):
        out = run_muse.muse_log.tool_intervals(
            self._records("session-missing-pair.jsonl"))
        self.assertEqual(out["intervals"], [])
        self.assertEqual(out["unclosed_tools"], ["FakeTool"])
        out = run_muse.muse_log.tool_intervals(
            self._records("session-approval.jsonl"))
        self.assertEqual(out["unclosed_tools"], ["FakeTool"])
        self.assertEqual(out["unclosed_approvals"], ["FakeTool"])
        empty = {"intervals": [], "unclosed_tools": [],
                 "unclosed_approvals": []}
        self.assertEqual(run_muse.muse_log.tool_intervals([]), empty)

    def test_server_intervals_field_from_session_log(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-tools").mkdir(parents=True)
            sess = Path(td) / "sessions" / "fake-session-tools"
            sess.mkdir(parents=True)
            (sess / "session.jsonl").write_text(
                (HERE / "fixtures" / "session-turns.jsonl").read_text())
            run = {"run_id": "run-tools",
                   "at": datetime.now(timezone.utc).isoformat(),
                   "prompt": "fake prompt", "model": "fake-model-1",
                   "provider": "meta", "session_id": "fake-session-tools",
                   "context_mode": "full", "comparison_id": None,
                   "status": "completed", "timeout_seconds": 1800,
                   "wall_ms": 10000, "exit_code": 0, "reply": "ok",
                   "calls": [], "metrics_unavailable": False,
                   "error": None}
            (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
            old_index = server.INDEX
            old_env = os.environ.get("MUSE_SESSIONS_DIR")
            server.INDEX = runs / "index.jsonl"
            server._SESSION_LOG_CACHE.clear()
            os.environ["MUSE_SESSIONS_DIR"] = str(Path(td) / "sessions")
            try:
                data = server.read_logs("run-tools")
            finally:
                server.INDEX = old_index
                server._SESSION_LOG_CACHE.clear()
                if old_env is None:
                    os.environ.pop("MUSE_SESSIONS_DIR", None)
                else:
                    os.environ["MUSE_SESSIONS_DIR"] = old_env
            kinds = sorted(i["kind"] for i in data["intervals"]["intervals"])
            self.assertEqual(kinds, ["approval", "tool", "tool"])

    def test_watch_callback_stops_run_at_once(self):
        with tempfile.TemporaryDirectory() as td:
            result = run_muse.run_process(
                ["sh", "-c", "sleep 5"], Path(td), dict(os.environ),
                Path(td) / "out.log", timeout=30,
                watch=lambda: ("needs_approval", "FakeTool"))
            self.assertEqual(result["needs_approval"], "FakeTool")
            self.assertLess(result["wall_ms"], 4000)

    def test_exec_uses_approval_mode_never(self):
        captured = {}

        def fake_process(cmd, cwd, env, out, timeout, input_text=None,
                         watch=None, stop_event=None):
            captured["cmd"] = cmd
            Path(out).write_text("")
            return {"wall_ms": 1, "exit_code": 1, "timed_out": False,
                    "interrupted": False, "lines": [],
                    "needs_approval": "FakeTool"}

        with tempfile.TemporaryDirectory() as td:
            old = run_muse.run_process
            run_muse.run_process = fake_process
            try:
                result = run_muse.run_muse_exec(
                    "hi", Path(td), "meta", "fake-model", False, 30,
                    session_id="fake-session")
            finally:
                run_muse.run_process = old
        self.assertIn("--approval-mode", captured["cmd"])
        self.assertIn("never", captured["cmd"])
        self.assertEqual(result["needs_approval"], "FakeTool")

    def test_run_records_needs_approval_status(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            old_runs, old_fn = run_muse.RUNS, run_muse.run_muse_exec
            run_muse.RUNS = runs
            run_muse.run_muse_exec = lambda *a, **k: _completed(
                needs_approval="FakeTool")
            try:
                report = run_muse.run_prompt(
                    "hi", provider="meta", model="fake-model")
            finally:
                run_muse.RUNS, run_muse.run_muse_exec = old_runs, old_fn
            self.assertEqual(report["status"], "needs_approval")
            self.assertEqual(report["needs_approval_tool"], "FakeTool")
            self.assertIn("waiting for approval: FakeTool",
                          report["error"])

    def test_retry_parsing_and_no_retry_case(self):
        log = run_muse.muse_log
        calls = log.calls_from_records(self._records("session-retry.jsonl"))
        self.assertEqual(len(calls), 2)
        # Model time stays Muse's duration; the stall sits inside it.
        self.assertEqual(calls[0]["duration_ms"], 11000)
        self.assertEqual(calls[0]["retries"], 1)
        self.assertEqual(calls[0]["stalled_ms"], 5000)
        # A call with no retry carries no retry data at all.
        self.assertEqual(calls[1]["retries"], 0)
        self.assertIsNone(calls[1]["stalled_ms"])
        # The turns fixture retries in turn 1 only.
        turn_calls = log.calls_from_records(self._records("session-turns.jsonl"))
        self.assertEqual([(c["retries"], c["stalled_ms"]) for c in turn_calls],
                         [(1, 1000), (0, None)])
        # Live: mid-retry reads as retrying, not model running.
        recs = self._records("session-retry.jsonl")
        self.assertEqual(log.live_state(recs[:4]), {
            "state": "retrying connection", "tool": None,
            "attempt": "2/10"})
        self.assertEqual(
            run_muse.format_live_line(log.live_state(recs[:4])),
            "retrying connection (attempt 2/10)")

    def test_two_nodes_in_one_record_align_retries_by_record(self):
        log = run_muse.muse_log

        def status(at, message):
            return {"recorded_at": at * 1000,
                    "payload": {"event": {"kind": "status",
                                          "message": message}}}

        def node(duration, input_tokens):
            return {"kind": "model_completed", "duration_ms": duration,
                    "usage": {"input_tokens": input_tokens,
                              "output_tokens": 1, "cached_tokens": 0,
                              "reasoning_tokens": 0}}

        records = [
            {"payload": {"event": {"kind": "model_request_configured"}}},
            status(2000, "opening meta model stream attempt 1/10"),
            status(3000, "retrying meta model stream in 1000ms "
                         "(attempt 2/10)"),
            status(8000, "opening meta model stream attempt 2/10"),
            {"payload": {"event": {"kind": "model_completed"},
                         "nodes": [node(100, 10), node(200, 20)]}},
            {"payload": {"event": {"kind": "model_request_configured"}}},
            {"payload": {"event": {"kind": "model_completed"},
                         "nodes": [node(300, 30)]}},
        ]
        calls = log.calls_from_records(records)
        self.assertEqual(len(calls), 3)
        # The retry belongs to the record that carried it: the first
        # node gets it, the second node in the same record does not,
        # and the next call is not shifted onto it.
        self.assertEqual(calls[0]["retries"], 1)
        self.assertEqual(calls[0]["stalled_ms"], 5000)
        self.assertEqual(calls[1]["retries"], 0)
        self.assertIsNone(calls[1]["stalled_ms"])
        self.assertEqual(calls[2]["retries"], 0)
        self.assertIsNone(calls[2]["stalled_ms"])
        self.assertEqual(log.retry_infos(records),
                         [{"retries": 1, "stalled_ms": 5000},
                          {"retries": 0, "stalled_ms": None},
                          {"retries": 0, "stalled_ms": None}])

    def test_live_calls_carry_retry_fields(self):
        log = run_muse.muse_log
        calls, timeline = log.live_calls_from_records(
            self._records("session-retry.jsonl"))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["retries"], 1)
        self.assertEqual(calls[0]["stalled_ms"], 5000)
        self.assertEqual(calls[1]["retries"], 0)
        self.assertIsNone(calls[1]["stalled_ms"])
        self.assertTrue(timeline)

    def test_live_lines_format(self):
        self.assertEqual(
            run_muse.format_call_line(
                7, {"duration_ms": 12400, "input_tokens": 41000}),
            "call 7 · 12.4 s · 41k in")
        self.assertEqual(
            run_muse.format_call_line(
                1, {"duration_ms": 188600, "input_tokens": 29000,
                    "retries": 1, "stalled_ms": 181000}),
            "call 1 · 188.6 s (181 s stalled, 1 retry) · 29k in")
        self.assertEqual(
            run_muse.format_call_line(
                2, {"duration_ms": 3000, "input_tokens": 1000,
                    "retries": 0, "stalled_ms": None}),
            "call 2 · 3.0 s · 1k in")
        self.assertEqual(
            run_muse.format_live_line(
                {"state": "waiting for approval", "tool": "FakeTool"}),
            "waiting for approval: FakeTool")
        self.assertEqual(
            run_muse.format_live_line(
                {"state": "tool running", "tool": "FakeTool"}),
            "tool running: FakeTool")

    def test_server_live_state_and_split_for_running_run(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-live").mkdir(parents=True)
            sess = Path(td) / "sessions" / "fake-session-1"
            sess.mkdir(parents=True)
            (sess / "session.jsonl").write_text(
                (HERE / "fixtures" / "session-approval.jsonl")
                .read_text())
            run = {"run_id": "run-live",
                   "at": datetime.now(timezone.utc).isoformat(),
                   "prompt": "fake prompt", "model": "fake-model-1",
                   "provider": "meta", "session_id": "fake-session-1",
                   "context_mode": "full", "comparison_id": None,
                   "status": "running", "timeout_seconds": 1800,
                   "wall_ms": None, "exit_code": None, "reply": "",
                   "calls": [], "metrics_unavailable": False,
                   "error": None}
            (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
            old_index = server.INDEX
            old_env = os.environ.get("MUSE_SESSIONS_DIR")
            server.INDEX = runs / "index.jsonl"
            server._SESSION_LOG_CACHE.clear()
            os.environ["MUSE_SESSIONS_DIR"] = str(Path(td) / "sessions")
            try:
                data = server.read_logs("run-live")
            finally:
                server.INDEX = old_index
                server._SESSION_LOG_CACHE.clear()
                if old_env is None:
                    os.environ.pop("MUSE_SESSIONS_DIR", None)
                else:
                    os.environ["MUSE_SESSIONS_DIR"] = old_env
            self.assertEqual(data["live_state"], {
                "state": "waiting for approval", "tool": "FakeTool"})
            self.assertIsNone(data["time_split"]["approval_ms"])
            self.assertIsNone(data["time_split"]["muse_ms"])


class ModelBenchmarkTest(unittest.TestCase):
    """The shipped model benchmark, and --model on a manifest."""

    def test_shipped_benchmark_loads_and_every_entry_is_checked(self):
        manifest = run_muse.load_manifest(ROOT / "model-benchmark.json")
        entries = manifest["entries"]
        self.assertEqual([e["name"] for e in entries],
                         ["ping", "format", "clock", "count", "essay",
                          "primes-code"])
        for entry in entries:
            self.assertTrue(entry["checks"], entry["name"])
            self.assertTrue(entry["minimal"], entry["name"])
            # No model, so --model or MUSE_MODEL picks it.
            self.assertIsNone(entry["model"], entry["name"])
        self.assertEqual(manifest["settings"]["repeat"], 3)

    def test_shipped_benchmark_answers_are_correct(self):
        entries = {e["name"]: e for e in run_muse.load_manifest(
            ROOT / "model-benchmark.json")["entries"]}
        primes = sum(1 for n in range(2, 100000)
                     if all(n % p for p in range(2, int(n ** 0.5) + 1)))
        self.assertEqual(entries["primes-code"]["checks"]["reply_contains"],
                         [f"Count: {primes}"])
        count = sum(1 for n in range(1, 1001)
                    if (n % 3 == 0 or n % 5 == 0) and n % 15)
        self.assertEqual(entries["count"]["checks"]["reply_contains"],
                         [f"Answer: {count}"])
        angle = abs((3 * 30 + 15 * 0.5) - 15 * 6)
        self.assertEqual(entries["clock"]["checks"]["reply_contains"],
                         [f"Answer: {angle}"])

    def test_model_flag_fills_only_unset_entries_of_its_provider(self):
        entries = [
            {"name": "a", "provider": "meta", "model": None},
            {"name": "b", "provider": "meta", "model": "muse-spark-1.2"},
            {"name": "c", "provider": "claude-code", "model": None},
        ]
        run_muse.apply_suite_model(entries, "meta", "muse-spark-1.3")
        self.assertEqual([e["model"] for e in entries],
                         ["muse-spark-1.3", "muse-spark-1.2", None])
        run_muse.apply_suite_model(entries, "meta", None)
        self.assertEqual(entries[2]["model"], None)


class RetroTest(unittest.TestCase):
    """Ambient retro: backfill closed turns from logs already on disk."""

    def _setup(self, td, sessions, index_lines=()):
        runs = Path(td) / "muse-runs"
        runs.mkdir(parents=True)
        if index_lines:
            (runs / "index.jsonl").write_text(
                "".join(json.dumps(e) + "\n" for e in index_lines))
        sess_root = Path(td) / "sessions"
        for sid, spec in sessions.items():
            name, offset = spec if isinstance(spec, tuple) else (spec, 0)
            lines = []
            for line in (HERE / "fixtures" / name).read_text().splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                if offset and rec.get("recorded_at"):
                    rec["recorded_at"] += offset
                lines.append(json.dumps(rec))
            log = sess_root / sid / "session.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text("\n".join(lines) + "\n")
        return runs, sess_root

    def _run_retro(self, runs, sess_root):
        import contextlib
        old_runs = run_muse.RUNS
        old = os.environ.get("MUSE_SESSIONS_DIR")
        run_muse.RUNS = runs
        os.environ["MUSE_SESSIONS_DIR"] = str(sess_root)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                run_muse.run_retro()
        finally:
            run_muse.RUNS = old_runs
            if old is None:
                os.environ.pop("MUSE_SESSIONS_DIR", None)
            else:
                os.environ["MUSE_SESSIONS_DIR"] = old

    def _index(self, runs):
        path = runs / "index.jsonl"
        if not path.is_file():
            return []
        return [json.loads(l) for l in path.read_text().splitlines()
                if l.strip()]

    def test_retro_imports_closed_turns_as_runs(self):
        with tempfile.TemporaryDirectory() as td:
            runs, sess = self._setup(td, {"fake-1": "session-turns.jsonl"})
            self._run_retro(runs, sess)
            entries = self._index(runs)
            self.assertEqual(len(entries), 2)
            self.assertEqual([e["turn_index"] for e in entries], [1, 2])
            self.assertEqual([e["prompt"] for e in entries],
                             ["fake prompt one", "fake prompt two"])
            for e in entries:
                self.assertEqual(e["provider"], "muse-retro")
                self.assertEqual(e["command"], "./run-muse --retro")
                self.assertEqual(e["context_mode"], "interactive")
                self.assertEqual(e["session_id"], "fake-1")
                self.assertEqual(e["harness_version"], "0.0.0-test")
                self.assertEqual(e["status"], "unknown")
            report = json.loads((runs / entries[0]["run_id"]
                                 / "report.json").read_text())
            self.assertTrue(report["timeline"])
            self.assertTrue(all(t.get("at") for t in report["timeline"]))
            self.assertNotIn("timeline", entries[0])
            self.assertEqual(entries[0]["wall_ms"], 7300)
            self.assertEqual(entries[0]["tool_ms"], 1500)
            self.assertEqual(entries[0]["approval_ms"], 500)
            self.assertEqual(entries[0]["muse_ms"], 300)

    def _add_turn_one_outcome(self, sess_root, sid, outcome):
        """Add an explicit outcome record at the end of turn 1.

        Records sort by sequence. Turn 2 starts at sequence 14 in
        session-turns.jsonl, so 13.5 lands last in turn 1."""
        log = sess_root / sid / "session.jsonl"
        with log.open("a") as f:
            f.write(json.dumps({
                "sequence": 13.5, "recorded_at": 1700000007400000,
                "payload_type": "runtime.session",
                "payload": {"event": {"kind": "terminal",
                                      "terminal": outcome}}}) + "\n")

    def test_retro_repairs_turn_imported_without_an_outcome(self):
        with tempfile.TemporaryDirectory() as td:
            runs, sess = self._setup(td, {"fake-1": "session-turns.jsonl"})
            self._run_retro(runs, sess)
            first = self._index(runs)
            self.assertEqual([e["status"] for e in first],
                             ["unknown", "unknown"])
            # Rows written before outcomes were parsed claimed
            # "completed" with no outcome_recorded field at all.
            old = [{k: v for k, v in dict(e, status="completed").items()
                    if k != "outcome_recorded"} for e in first]
            (runs / "index.jsonl").write_text(
                "".join(json.dumps(e) + "\n" for e in old))
            self._add_turn_one_outcome(sess, "fake-1", "cancelled")
            self._run_retro(runs, sess)
            entries = self._index(runs)
            # One corrected row is appended under the same run ID.
            # Turn 2 still has no outcome in the log, so it is left.
            self.assertEqual(len(entries), 3)
            self.assertEqual(entries[2]["run_id"], first[0]["run_id"])
            self.assertEqual(entries[2]["status"], "interrupted")
            self.assertTrue(entries[2]["outcome_recorded"])
            self.assertEqual(entries[2]["provider"], "muse-retro")
            self.assertEqual(entries[2]["turn_index"], 1)
            report = json.loads((runs / first[0]["run_id"]
                                 / "report.json").read_text())
            self.assertEqual(report["status"], "interrupted")
            # A rerun finds nothing left to repair or import.
            self._run_retro(runs, sess)
            self.assertEqual(len(self._index(runs)), 3)

    def test_retro_rerun_imports_nothing_new(self):
        with tempfile.TemporaryDirectory() as td:
            runs, sess = self._setup(td, {"fake-1": "session-turns.jsonl"})
            self._run_retro(runs, sess)
            self._run_retro(runs, sess)
            self.assertEqual(len(self._index(runs)), 2)

    def test_retro_skips_launcher_owned_session_whole(self):
        owned = {"run_id": "run-owned", "provider": "meta",
                 "session_id": "fake-1", "status": "completed"}
        with tempfile.TemporaryDirectory() as td:
            runs, sess = self._setup(td, {"fake-1": "session-turns.jsonl"},
                                     index_lines=[owned])
            self._run_retro(runs, sess)
            self.assertEqual(self._index(runs), [owned])

    def test_retro_skips_only_the_watched_turn(self):
        watched = {"run_id": "run-watched", "provider": "muse-watch",
                   "session_id": "fake-1", "turn_index": 1,
                   "status": "completed"}
        with tempfile.TemporaryDirectory() as td:
            runs, sess = self._setup(td, {"fake-1": "session-turns.jsonl"},
                                     index_lines=[watched])
            self._run_retro(runs, sess)
            entries = self._index(runs)
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[1]["provider"], "muse-retro")
            self.assertEqual(entries[1]["turn_index"], 2)

    def test_retro_holds_back_open_and_turnless_sessions(self):
        with tempfile.TemporaryDirectory() as td:
            runs, sess = self._setup(td, {
                "fake-open": "session-approval.jsonl",
                "fake-no-intent": "claude-code-stream.jsonl",
            })
            self._run_retro(runs, sess)
            self.assertEqual(self._index(runs), [])

    def test_retro_imports_oldest_session_first(self):
        with tempfile.TemporaryDirectory() as td:
            runs, sess = self._setup(td, {
                "a-newer": ("session-turns.jsonl", 10_000_000_000),
                "z-older": "session-turns.jsonl",
            })
            self._run_retro(runs, sess)
            self.assertEqual(
                [e["session_id"] for e in self._index(runs)],
                ["z-older", "z-older", "a-newer", "a-newer"])

    def _main_error(self, argv):
        import contextlib
        err = io.StringIO()
        with mock.patch.object(sys, "argv", argv):
            with contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as ctx:
                    run_muse.main()
        self.assertEqual(ctx.exception.code, 2)
        return err.getvalue()

    def test_retro_takes_no_prompt_compare_or_suite(self):
        err = self._main_error(["run-muse", "--retro", "hi"])
        self.assertIn("--retro takes no prompt", err)
        err = self._main_error(
            ["run-muse", "--retro", "--compare", "meta", "hi"])
        self.assertIn("--retro takes no prompt", err)
        err = self._main_error(["run-muse", "--suite", "--retro"])
        self.assertIn("--suite takes no prompt", err)


class HarnessVersionTest(unittest.TestCase):
    def setUp(self):
        run_muse._harness_version_cache.clear()

    def tearDown(self):
        run_muse._harness_version_cache.clear()

    def _fake_run(self, stdout, returncode=0):
        def fake(cmd, capture_output=True, text=True, timeout=None, env=None):
            fake.calls.append(list(cmd))
            result = mock.Mock()
            result.stdout = stdout
            result.stderr = ""
            result.returncode = returncode
            return result
        fake.calls = []
        return fake

    def test_muse_and_claude_versions_read_once_per_process(self):
        fake = self._fake_run("Muse Code 1.4.13 (1.4.13-R6996.1)\n")
        with mock.patch.object(run_muse.subprocess, "run", fake):
            self.assertEqual(run_muse.harness_version("meta"),
                             "Muse Code 1.4.13 (1.4.13-R6996.1)")
            self.assertEqual(run_muse.harness_version("meta"),
                             "Muse Code 1.4.13 (1.4.13-R6996.1)")
        self.assertEqual(fake.calls, [["muse", "--version"]])
        run_muse._harness_version_cache.clear()
        fake2 = self._fake_run("2.1.310 (Claude Code)\n")
        with mock.patch.object(run_muse.subprocess, "run", fake2):
            self.assertEqual(run_muse.harness_version("claude-code"),
                             "2.1.310 (Claude Code)")
            self.assertEqual(run_muse.harness_version("claude-code"),
                             "2.1.310 (Claude Code)")
        self.assertEqual(fake2.calls, [["claude", "--version"]])

    def test_raw_api_stores_null_without_calling_a_command(self):
        fake = self._fake_run("should not be used")
        with mock.patch.object(run_muse.subprocess, "run", fake):
            self.assertIsNone(run_muse.harness_version("anthropic"))
        self.assertEqual(fake.calls, [])

    def test_dry_run_cost_labels_match_what_a_run_records(self):
        label = lambda provider, model, pricing=None: run_muse._priced_text(
            {"provider": provider, "model": model}, pricing or {})
        self.assertEqual(label("meta", "muse-wonder-full-1.0"), "plan usage")
        self.assertEqual(label("meta", "muse-wonder-full-1.0",
                               {"muse-wonder-full-1.0": {"input": 1, "output": 1}}),
                         "plan usage")
        self.assertEqual(label("echo", None), "bills nothing")
        self.assertEqual(label("anthropic", "muse-wonder-1.0"),
                         "priced at Meta list if usage is complete")
        # Claude Code's reported figure wins for a Claude model,
        # your rates included.
        self.assertEqual(label("claude-code", "claude-sonnet-5-5",
                               {"*": {"input": 1, "output": 1}}),
                         "cost reported by Claude Code")
        self.assertEqual(label("anthropic", "muse-wonder-1.0",
                               {"muse-wonder-1.0": {"input": 1, "output": 1}}),
                         "priced at your rates")
        self.assertEqual(label("claude-code", "muse-wonder-full-1.0"),
                         "unpriced")
        self.assertEqual(label("claude-code", "claude-sonnet-5-5"),
                         "cost reported by Claude Code")

    def test_echo_stores_no_version_and_old_echo_rows_hide_it(self):
        fake = self._fake_run("Muse Code 1.4.14\n")
        with mock.patch.object(run_muse.subprocess, "run", fake):
            self.assertIsNone(run_muse.harness_version("echo"))
        self.assertEqual(fake.calls, [])
        old_echo = {"run_id": "e", "provider": "echo", "calls": [],
                    "harness_version": "Muse Code 1.4.14"}
        self.assertIsNone(server.session_row(old_echo)["harness_version"])
        muse = dict(old_echo, provider="meta")
        self.assertEqual(server.session_row(muse)["harness_version"],
                         "Muse Code 1.4.14")

    def test_failed_version_command_stores_null_and_never_raises(self):
        fake = self._fake_run("", returncode=1)
        with mock.patch.object(run_muse.subprocess, "run", fake):
            self.assertIsNone(run_muse.harness_version("meta"))
        run_muse._harness_version_cache.clear()
        with mock.patch.object(run_muse.subprocess, "run",
                               side_effect=OSError("missing binary")):
            self.assertIsNone(run_muse.harness_version("meta"))
        run_muse._harness_version_cache.clear()
        with mock.patch.object(run_muse.subprocess, "run",
                               side_effect=Exception("boom")):
            self.assertIsNone(run_muse.harness_version("claude-code"))

    def test_run_records_harness_version_and_server_passes_it(self):
        fake = self._fake_run("Muse Code 9.9.9\n")
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            old_runs, old_fn = run_muse.RUNS, run_muse.run_muse_exec
            run_muse.RUNS = runs
            run_muse.run_muse_exec = lambda *a, **k: \
                (_ for _ in ()).throw(KeyboardInterrupt())
            try:
                with mock.patch.object(run_muse.subprocess, "run", fake):
                    report = run_muse.run_prompt(
                        "hi", provider="meta", model="muse-wonder-1.0")
            finally:
                run_muse.RUNS, run_muse.run_muse_exec = old_runs, old_fn
            self.assertEqual(report["harness_version"], "Muse Code 9.9.9")
            entries = [json.loads(l) for l in
                       (runs / "index.jsonl").read_text().splitlines()]
            by_id = {e["run_id"]: e for e in entries}
            self.assertEqual(by_id[report["run_id"]]["harness_version"],
                             "Muse Code 9.9.9")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                data = server.read_logs(report["run_id"])
            finally:
                server.INDEX = old
            picked = next(s for s in data["sessions"]
                          if s["run_id"] == report["run_id"])
            self.assertEqual(picked["harness_version"], "Muse Code 9.9.9")
            self.assertEqual(data["harness_version"], "Muse Code 9.9.9")

    def test_old_runs_without_version_read_as_null(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            (runs / "run-old").mkdir(parents=True)
            run = {"run_id": "run-old", "at": "2026-01-01T00:00:00+00:00",
                   "prompt": "hi", "model": "m", "provider": "meta",
                   "exit_code": 0, "error": None, "reply": "ok",
                   "wall_ms": 100, "calls": []}
            (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                data = server.read_logs()
            finally:
                server.INDEX = old
            self.assertIsNone(data["sessions"][0]["harness_version"])
            self.assertIsNone(data["harness_version"])


class IndexHtmlTest(unittest.TestCase):
    """Static contract for the React results page (web/ shell + src)."""

    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "web" / "index.html").read_text()
        src = ROOT / "frontend" / "src"
        cls.src = "\n".join(
            p.read_text() for p in sorted(src.rglob("*.jsx"))) + "\n" + \
            "\n".join(p.read_text() for p in sorted(src.rglob("*.js")))

    def test_shell_loads_bundle_and_styles(self):
        self.assertIn('id="root"', self.html)
        self.assertIn("/app.js", self.html)
        self.assertIn("/style.css", self.html)

    def test_three_way_compare_hooks_present(self):
        # One prompt run 3 ways (a comparison set) gets a median table plus
        # a round-by-leg matrix; manual compare takes two extra sessions.
        # Dashboard shell: URL routes own the selected run, sidebar links
        # follow the URL, the TanStack runs table, recent-runs chart,
        # medians panel.
        for marker in ("compareSelect2", "CompareSet", "PerCallChart",
                       "RecentRunsChart", "Medians by provider/model",
                       "data-view-panel", "BrowserRouter", "/runs/:id",
                       "Run not found", "runsTable",
                       "RUNS_PAGE_SIZE", "filterSessions", "compareSessions"):
            self.assertIn(marker, self.src)
        self.assertNotIn("useLegacyTable", self.src)
        self.assertNotIn("@tanstack/react-table", self.src)
        self.assertNotIn("<CallChart", self.src)
        self.assertNotIn("function CallChart", self.src)
        self.assertNotIn("useTable", self.src)

    def test_part_e_diagnose_hooks_present(self):
        # Selected-run chip removed from the top bar; filter chips stay.
        self.assertNotIn('className="runChip"', self.src)
        self.assertNotIn("chipX", self.src)
        self.assertIn("filterChips", self.src)
        for marker in ("What happened", "PerCallChart",
                       "explainLines", "usualBaseline", "perCallSeries",
                       "harness_version", "versionFilter",
                       "Claude Code doesn't report per-call time"):
            self.assertIn(marker, self.src)

    def test_part_f_visibility_hooks_present(self):
        for marker in ("liveBanner", "liveStateText", "time_split",
                       "Approval wait", "needs_approval",
                       "Waited ", "Tools ran for ",
                       "stalled before retry", "Retrying connection",
                       "swStalled"):
            self.assertIn(marker, self.src)

    def test_missing_values_never_become_zero(self):
        # A missing metric must render as –, never as 0 in a delta.
        self.assertNotIn("?? 0) - (", self.src)
        self.assertIn("medians over completed runs only", self.src)


class DefaultSelectionTest(unittest.TestCase):
    def _selected(self, entries):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            runs.mkdir()
            (runs / "index.jsonl").write_text(
                "".join(json.dumps(e) + "\n" for e in entries))
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                return server.read_logs()["selected"]
            finally:
                server.INDEX = old

    def test_run_in_progress_is_selected_so_it_can_be_watched(self):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        done = {"run_id": "done", "status": "completed", "at": now}
        live = {"run_id": "live", "status": "running", "at": now,
                "timeout_seconds": 1800}
        self.assertEqual(self._selected([done, live]), "live")

    def test_stale_running_run_does_not_take_over(self):
        done = {"run_id": "done", "status": "completed",
                "at": "2020-01-02T00:00:00+00:00"}
        stale = {"run_id": "stale", "status": "running",
                 "at": "2020-01-03T00:00:00+00:00", "timeout_seconds": 60}
        self.assertEqual(self._selected([done, stale]), "done")


class BoundedCacheTest(unittest.TestCase):
    def test_put_drops_least_recently_used(self):
        cache = {}
        for key in "abc":
            server._cache_put(cache, key, key.upper(), 2)
        self.assertEqual(list(cache), ["b", "c"])
        # A hit makes "b" the newest, so "c" goes next.
        self.assertEqual(server._cache_get(cache, "b"), "B")
        server._cache_put(cache, "d", "D", 2)
        self.assertEqual(list(cache), ["b", "d"])
        self.assertIsNone(server._cache_get(cache, "zz"))

    def test_log_records_cache_stays_bounded(self):
        server._LOG_RECORDS_CACHE.clear()
        try:
            with tempfile.TemporaryDirectory() as td:
                for n in range(server.RECORDS_CACHE_SIZE + 5):
                    path = Path(td) / f"s{n}.jsonl"
                    path.write_text('{"sequence": 1}\n')
                    server._log_records(path)
                self.assertEqual(len(server._LOG_RECORDS_CACHE),
                                 server.RECORDS_CACHE_SIZE)
        finally:
            server._LOG_RECORDS_CACHE.clear()


class NaiveStartTimeTest(unittest.TestCase):
    def test_naive_at_still_gives_elapsed(self):
        naive = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            runs.mkdir()
            run = {"run_id": "run-naive", "at": naive, "status": "running",
                   "provider": "meta", "calls": []}
            (runs / "index.jsonl").write_text(json.dumps(run) + "\n")
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                data = server.read_logs("run-naive")
            finally:
                server.INDEX = old
        self.assertIsNotNone(data["elapsed_ms"])
        self.assertGreaterEqual(data["elapsed_ms"], 0)

    def test_parse_at_bad_values_are_none(self):
        self.assertIsNone(server._parse_at(None))
        self.assertIsNone(server._parse_at("not a date"))


class RowsWithoutRunIdTest(unittest.TestCase):
    def test_each_row_without_run_id_is_kept(self):
        with tempfile.TemporaryDirectory() as td:
            runs = Path(td) / "muse-runs"
            runs.mkdir()
            rows = [{"prompt": "one", "status": "completed"},
                    {"prompt": "two", "status": "completed"}]
            (runs / "index.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in rows))
            old = server.INDEX
            server.INDEX = runs / "index.jsonl"
            try:
                loaded = server.load_runs()
            finally:
                server.INDEX = old
        self.assertEqual([r["prompt"] for r in loaded], ["one", "two"])


class DeleteBodyLengthTest(unittest.TestCase):
    def test_bad_lengths_are_refused(self):
        import http.client
        import threading
        from http.server import HTTPServer
        old_port = server.PORT
        httpd = HTTPServer(("127.0.0.1", 0), server.Handler)
        server.PORT = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            def post(length):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", server.PORT, timeout=5)
                conn.putrequest("POST", "/api/delete", skip_host=True)
                conn.putheader("Host", f"127.0.0.1:{server.PORT}")
                conn.putheader("Content-Length", length)
                conn.endheaders()
                resp = conn.getresponse()
                resp.read()
                conn.close()
                return resp.status
            self.assertEqual(post("abc"), 400)
            self.assertEqual(post("-1"), 400)
            self.assertEqual(post(str(server.MAX_BODY + 1)), 400)
            # A wrong-shaped body gets an answer, not a dropped socket.
            conn = http.client.HTTPConnection("127.0.0.1", server.PORT, timeout=5)
            conn.request("POST", "/api/delete", body="[]",
                         headers={"Host": f"127.0.0.1:{server.PORT}"})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 400)
            self.assertFalse(json.loads(resp.read())["ok"])
            conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            server.PORT = old_port


class UiServerProcessTest(unittest.TestCase):
    def test_server_starts_without_api_keys(self):
        seen = {}

        def fake_popen(cmd, **kwargs):
            seen.update(kwargs.get("env") or {})

        with tempfile.TemporaryDirectory() as td, \
                mock.patch.dict(os.environ,
                                {"ANTHROPIC_API_KEY": "test-not-a-key",
                                 "META_API_KEY": "test-not-a-key"}), \
                mock.patch.object(run_muse, "RUNS", Path(td)), \
                mock.patch.object(run_muse.subprocess, "Popen", fake_popen), \
                mock.patch.object(run_muse, "ui_up", lambda: True):
            run_muse.start_ui()
        self.assertEqual(seen.get("PORT"), str(run_muse.PORT))
        for key in run_muse.STRIP_ENV:
            self.assertNotIn(key, seen)

    def _restart_kills(self, cmdline):
        killed = []

        def fake_run(cmd, **kwargs):
            if cmd and cmd[0] == "kill":
                killed.append(cmd[1])

        td = tempfile.mkdtemp()
        try:
            with mock.patch.object(run_muse, "RUNS", Path(td)), \
                    mock.patch.object(run_muse, "_pids_on_port",
                                   lambda port: ["4242"]), \
                    mock.patch.object(run_muse, "_pid_cmdline",
                                      lambda pid: cmdline), \
                    mock.patch.object(run_muse, "_pid_cwd",
                                      lambda pid: "/elsewhere"), \
                    mock.patch.object(run_muse, "start_ui", lambda: None), \
                    mock.patch.object(run_muse, "ui_up", lambda: False), \
                    mock.patch.object(run_muse.subprocess, "run", fake_run), \
                    mock.patch("sys.stderr", new_callable=io.StringIO):
                run_muse.restart_ui()
        finally:
            run_muse._ui_blocked = False
        return killed

    def test_restart_kills_our_server(self):
        own = f"python3 {run_muse.ROOT}/lib/server.py"
        self.assertEqual(self._restart_kills(own), ["4242"])

    def test_restart_leaves_sibling_checkout_alone(self):
        sibling = f"python3 {run_muse.ROOT}-old/lib/server.py"
        self.assertEqual(self._restart_kills(sibling), [])

    def test_both_sides_share_one_index_lock(self):
        self.assertIs(run_muse._index_file_lock, server._index_file_lock)



class ReportingAccuracyTest(unittest.TestCase):
    @staticmethod
    def effect(ms, kind, identity, approval=False):
        return {"recorded_at": ms * 1000,
                "payload_type": ("approval_wait" if approval else "tool_batch")
                + ".effect." + kind,
                "payload": {"record": {
                    "pending_action_id" if approval else "effect_id": identity}}}

    def test_time_split_unions_tools_and_approvals(self):
        e = self.effect
        records = [e(0, "started", "a"), e(0, "started", "b"),
                   e(200, "started", "c", True),
                   e(300, "started", "d", True),
                   e(700, "terminal", "c", True),
                   e(800, "terminal", "d", True),
                   e(1000, "terminal", "a"), e(1000, "terminal", "b")]
        self.assertEqual(run_muse.muse_log.time_split(records, 1000, 0),
                         {"tool_ms": 400, "approval_ms": 600,
                          "model_ms": 0, "muse_ms": 0})

    def test_inconsistent_time_split_does_not_invent_zero_overhead(self):
        self.assertIsNone(run_muse.muse_log.time_split([], 100, 200)["muse_ms"])

    def test_import_requires_explicit_outcome(self):
        records = run_muse.muse_log.read_records(HERE / "fixtures/session-turns.jsonl")
        turns = run_muse.muse_log.split_turns(records)
        self.assertEqual([t["status"] for t in turns], ["unknown", "unknown"])
        # Field projections from real Muse session.jsonl terminal records.
        fixture = HERE / "fixtures/session-terminal-outcomes.jsonl"
        for terminal, expected in zip(run_muse.muse_log.read_records(fixture),
                                      ["completed", "interrupted", "failed"]):
            with_terminal = records[:-1] + [terminal, records[-1]]
            turns = run_muse.muse_log.split_turns(with_terminal)
            self.assertEqual([t["status"] for t in turns], ["unknown", expected])

    def test_legacy_imports_are_unknown_in_summary_and_detail(self):
        with tempfile.TemporaryDirectory() as td:
            index = Path(td) / "index.jsonl"
            index.write_text(json.dumps({"run_id": "old", "provider": "muse-retro",
                                         "status": "completed", "calls": []}) + "\n")
            with mock.patch.object(server, "INDEX", index):
                data = server.read_logs("old")
            self.assertEqual(data["status"], "unknown")
            self.assertEqual(data["sessions"][0]["status"], "unknown")

    def test_direct_and_claude_input_counts_agree(self):
        usage = {"input_tokens": 4, "cache_creation_input_tokens": 183,
                 "cache_read_input_tokens": 1495}
        self.assertEqual(run_muse._input_with_cache(usage), 1682)
        self.assertEqual(run_muse._input_with_cache(usage),
                         claude_stream._input_with_cache(usage))
        del usage["cache_creation_input_tokens"]
        self.assertIsNone(run_muse._input_with_cache(usage))

    def test_task_checks_are_independent_of_execution(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "workspace").mkdir()
            (root / "workspace/answer.txt").write_text("4")
            checks = {"reply_contains": ["4"], "files_exist": ["answer.txt"]}
            validate = run_muse.validate_task
            self.assertEqual(validate(checks, {"reply": "4"}, root,
                                      "completed")["status"], "passed")
            self.assertEqual(validate(checks, {"reply": "5"}, root,
                                      "completed")["status"], "failed")
            self.assertEqual(validate(checks, {"reply": "4"}, root,
                                      "failed")["status"], "not_checked")
            self.assertEqual(validate(None, {}, root, "completed")["status"],
                             "not_checked")
            (root / "workspace/outside").symlink_to(root)
            checks = {"files_exist": ["outside/answer.txt"]}
            (root / "answer.txt").write_text("4")
            self.assertEqual(validate(checks, {}, root, "completed")["status"], "failed")
            (root / "workspace/loop").symlink_to("loop")
            self.assertEqual(validate({"files_exist": ["loop"]}, {}, root,
                                      "completed")["status"], "failed")

    def test_suite_persists_checks_and_retries_failed_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = root / "suite.json"
            checks = {"reply_contains": ["4"]}
            manifest.write_text(json.dumps({"settings": {"repeat": 1},
                "prompts": [{"name": "a", "prompt": "answer", "provider": "echo",
                             "checks": checks}]}))
            report = {"status": "completed", "wall_ms": 1,
                      "task_validation": {"status": "failed", "checks": []}}
            with mock.patch.object(run_muse, "RUNS", root / "runs"), \
                    mock.patch.object(run_muse, "harness_version", return_value=None), \
                    mock.patch.object(run_muse, "env_pricing", return_value={}), \
                    mock.patch.object(run_muse, "run_prompt", return_value=report) as runner:
                self.assertEqual(run_muse.run_suite(manifest, resume=True), 1)
                self.assertEqual(runner.call_args.kwargs["checks"], checks)
                state = run_muse.load_state(manifest)
                self.assertEqual(state["entries"]["a#1"]["task_validation"]["status"], "failed")
                report["task_validation"]["status"] = "passed"
                self.assertEqual(run_muse.run_suite(manifest, resume=True), 0)
                self.assertEqual(runner.call_count, 2)
                self.assertEqual(run_muse.run_suite(manifest, resume=True), 0)
                self.assertEqual(runner.call_count, 2)

    def test_run_report_and_page_preserve_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            result = run_muse._empty_result("fake", exit_code=0, reply="4")
            with mock.patch.object(run_muse, "RUNS", root), \
                    mock.patch.object(run_muse, "run_muse_exec", return_value=result), \
                    mock.patch.object(run_muse, "harness_version", return_value=None), \
                    mock.patch.object(run_muse, "env_pricing", return_value={}):
                report = run_muse.run_prompt("answer", provider="echo",
                    checks={"reply_contains": ["4"]})
            saved = json.loads((root / report["run_id"] / "report.json").read_text())
            self.assertEqual(saved["task_validation"]["status"], "passed")
            with mock.patch.object(server, "INDEX", root / "index.jsonl"):
                self.assertEqual(server.read_logs(report["run_id"])["sessions"][0]
                                 ["task_validation"]["status"], "passed")

    def test_model_tool_overlap_leaves_remainder_unknown(self):
        model = {"recorded_at": 1000000, "payload": {"event": {
            "kind": "model_completed", "duration_ms": 1000, "usage": {}}}}
        e = self.effect
        records = [e(0, "started", "a"), model, e(1000, "terminal", "a")]
        self.assertIsNone(run_muse.muse_log.time_split(records, 3000, 1000)["muse_ms"])

    def test_legacy_direct_input_is_not_presented_as_total(self):
        run = {"provider": "anthropic", "calls": [{"input_tokens": 13,
                "cached_tokens": 25, "output_tokens": 14}]}
        self.assertIsNone(server._run_tokens(run, "input_tokens"))
        self.assertIsNone(server.session_row(run)["last_input_tokens"])
        self.assertEqual(server._run_tokens(run, "output_tokens"), 14)
        run["calls"][0].update(input_tokens=38, cache_creation_tokens=0)
        self.assertEqual(server._run_tokens(run, "input_tokens"), 38)

    def test_blocked_retry_preserves_failed_checks_and_ignores_removed_entries(self):
        with tempfile.TemporaryDirectory() as td:
            manifest = Path(td) / "bench.json"
            manifest.write_text(json.dumps({"settings": {"max_cost_usd": 1},
                "prompts": [{"name": "a", "prompt": "p", "checks": {"reply_contains": ["4"]}}]}))
            failed = {"status": "completed", "task_validation": {"status": "failed",
                      "checks": [{"check": "reply_contains", "value": "4", "passed": False}]},
                      "cost_source": "computed", "model": "m", "cost_usd": 1}
            run_muse.save_state(manifest, {"manifest": manifest.name, "suite_id": "s",
                "entries": {"a#1": failed, "removed#1": dict(failed)}})
            with mock.patch.object(run_muse, "run_prompt") as runner, \
                    mock.patch.object(run_muse, "harness_version", return_value=None), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(run_muse.run_suite(manifest, repeat=1, resume=True), 1)
                self.assertIn("Task checks: passed 0, failed 1", out.getvalue())
                runner.assert_not_called()
            self.assertEqual(run_muse.load_state(manifest)["entries"]["a#1"], failed)

    def test_resume_requires_current_checks(self):
        checks = {"reply_contains": ["new"]}
        entry = {"checks": checks}
        for record in ({"status": "completed"}, {"status": "completed",
                "checks": {"reply_contains": ["old"]}, "task_validation": {"status": "passed"}}):
            self.assertFalse(run_muse.reusable_result(entry, record))

    def test_manifest_check_error_identifies_entry(self):
        with self.assertRaisesRegex(ValueError, "suite entry 'second'"):
            run_muse._suite_entries({"prompts": [
                {"name": "first", "prompt": "p"},
                {"name": "second", "prompt": "p", "checks": {"files_exist": []}}
            ]}, Path("suite.json"))

    def test_open_approval_keeps_closed_tool_time(self):
        e = self.effect
        records = [e(0, "started", "a"), e(100, "terminal", "a"), e(110, "started", "b", True)]
        split = run_muse.muse_log.time_split(records, 200, 0)
        self.assertEqual(split, {"model_ms": 0, "tool_ms": 100, "muse_ms": None, "approval_ms": None})

    def test_adjacent_intervals_at_fractional_millisecond(self):
        records = [self.effect(0, "started", "a"), self.effect(0, "terminal", "a")]
        records[1]["recorded_at"] = 10700
        records.append({"recorded_at": 15700, "payload": {"event": {
            "kind": "model_completed", "duration_ms": 5, "usage": {}}}})
        split = run_muse.muse_log.time_split(records, 20, 5)
        self.assertAlmostEqual(split["muse_ms"], 4.3)

    def test_cache_rates_for_direct_api(self):
        rates = {"input_per_mtok": 2, "output_per_mtok": 10,
                 "cached_per_mtok": 0.2, "cache_creation_per_mtok": 3}
        totals = {"input_tokens": 1010, "cached_tokens": 900,
                  "cache_creation_tokens": 100, "output_tokens": 4}
        cost, _ = run_muse.compute_cost("m", totals, [], run_muse.parse_pricing(rates))
        self.assertAlmostEqual(cost, (20 + 180 + 300 + 40) / 1000000)
        del rates["cached_per_mtok"]
        self.assertEqual(run_muse.compute_cost("m", totals, [], run_muse.parse_pricing(rates)),
                         (None, None))

    def test_unreported_cache_tokens_price_as_zero(self):
        rates = {"input_per_mtok": 2, "output_per_mtok": 10,
                 "cached_per_mtok": 0.2, "cache_creation_per_mtok": 3}
        pricing = run_muse.parse_pricing(rates)
        # The direct API path always sets the cache keys, as None when
        # the API reports no cache usage. None counts as zero.
        totals = {"input_tokens": 1010, "cached_tokens": None,
                  "cache_creation_tokens": None, "output_tokens": 4}
        cost, _ = run_muse.compute_cost("m", totals, [], pricing)
        self.assertAlmostEqual(cost, (1010 * 2 + 4 * 10) / 1000000)
        # Key absent entirely (agent path) also prices input and output.
        plain = {"input_tokens": 1010, "output_tokens": 4}
        cost, _ = run_muse.compute_cost("m", plain, [], pricing)
        self.assertAlmostEqual(cost, (1010 * 2 + 4 * 10) / 1000000)
        # A reported component prices at its own rate.
        mixed = {"input_tokens": 1010, "cached_tokens": None,
                 "cache_creation_tokens": 100, "output_tokens": 4}
        cost, _ = run_muse.compute_cost("m", mixed, [], pricing)
        self.assertAlmostEqual(cost, (910 * 2 + 4 * 10 + 100 * 3) / 1000000)
        # A missing rate for an unreported component stays unknown.
        del rates["cached_per_mtok"]
        self.assertEqual(run_muse.compute_cost("m", mixed, [],
                                               run_muse.parse_pricing(rates)),
                         (None, None))

    def test_invalid_task_checks_are_rejected(self):
        for value in ({}, {"shell": ["echo hi"]}, {"files_exist": ["../a"]},
                      {"files_exist": ["/a"]}, {"reply_contains": []}):
            with self.assertRaises(ValueError):
                run_muse.parse_checks(value)


class CodexTest(unittest.TestCase):
    """Offline contract tests. Captured-run regression is required before merge."""

    @staticmethod
    def events(*extra):
        return [(i, json.dumps(e)) for i, e in enumerate([
            {"type": "thread.started", "thread_id": "codex-test-thread"},
            {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "command_execution",
                "id": "tool", "exit_code": 0}},
            {"type": "item.completed", "item": {"type": "agent_message",
                "text": "pong"}},
            *extra,
        ])]

    @staticmethod
    def completion(**usage):
        return {"type": "turn.completed", "usage": usage}

    def test_captured_codex_exec_stream_matches_observed_run(self):
        # Independently inspected actual output from codex-cli
        # 0.167.0-alpha.4.1 on 2026-11-12. Only thread_id is sanitized.
        # Keep cache_write_input_tokens in the fixture even though v1
        # does not consume it. It must not be added to total input.
        path = HERE / "fixtures" / "codex-exec-captured.jsonl"
        lines = [(None, line) for line in path.read_text().splitlines()]
        with tempfile.TemporaryDirectory() as td:
            result = self._codex_result(td, lines)
        self.assertEqual(run_muse.run_status(result), "completed")
        self.assertEqual(result["reply"], "pong")
        self.assertEqual(result["session_id"], "00000000-0000-4000-8000-000000000001")
        self.assertEqual(result["totals"], {"input_tokens": 11640,
            "cached_tokens": 9600, "output_tokens": 5, "reasoning_tokens": 0})
        self.assertIsNone(result["error_override"])
        self.assertEqual(result["calls"], [])
        self.assertEqual(result["timeline"], [])
        self.assertIsNone(result.get("api_ms"))
        self.assertIsNone(result.get("cost_usd"))

    def test_terminal_usage_is_not_a_model_call(self):
        result = run_muse.codex_stream.parse_codex_stream(self.events(
            self.completion(input_tokens=200, cached_input_tokens=150,
                            output_tokens=30, reasoning_output_tokens=10)))
        self.assertTrue(result["completed"])
        self.assertEqual(result["reply"], "pong")
        self.assertEqual(result["session_id"], "codex-test-thread")
        self.assertEqual(result["totals"], {"input_tokens": 200,
            "cached_tokens": 150, "output_tokens": 30, "reasoning_tokens": 10})
        self.assertEqual(result["calls"], [])
        self.assertEqual(result["timeline"], [])
        self.assertIsNone(result["usage_model"])

    def test_missing_counts_and_exact_zero_are_distinct(self):
        parse = run_muse.codex_stream.parse_codex_stream
        result = parse(self.events(self.completion(input_tokens=0, output_tokens=7)))
        self.assertEqual(result["totals"]["input_tokens"], 0)
        self.assertIsNone(result["totals"]["cached_tokens"])
        self.assertIsNone(result["totals"]["reasoning_tokens"])
        for bad in (None, True, -1, "3", 1.5):
            result = parse(self.events(self.completion(input_tokens=bad)))
            self.assertIsNone(result["totals"]["input_tokens"])
        result = parse([(0, "not json"), (1, "[]"), (2, "null")])
        self.assertFalse(result["completed"])
        self.assertIsNone(result["totals"])

    def test_terminal_outcome_and_final_reply(self):
        parse = run_muse.codex_stream.parse_codex_stream
        failed = {"type": "turn.failed", "error": {"message": "denied"}}
        result = parse(self.events(failed))
        self.assertFalse(result["completed"])
        self.assertEqual(result["error_override"], "denied")
        self.assertFalse(parse(self.events())["completed"])
        self.assertFalse(parse(self.events(self.completion(),
                                          {"type": "turn.started"}))["completed"])
        result = parse(self.events({"type": "error", "message": "retrying"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": ""}},
            self.completion()))
        self.assertTrue(result["completed"])
        self.assertEqual(result["reply"], "")
        self.assertIsNone(result["error_override"])
        self.assertFalse(parse(self.events(self.completion(), failed))["completed"])

    def test_login_mode_is_conservative_and_never_copies_status(self):
        for text, code, expected in (
                ("Logged in using ChatGPT", 0, "subscription"),
                ("Logged in using an API key - synthetic-key", 0, "api"),
                ("Logged in using ChatGPT", 1, "unknown"),
                ("future format", 0, "unknown")):
            response = mock.Mock(returncode=code, stdout="", stderr=text)
            with mock.patch.object(run_muse.subprocess, "run", return_value=response) as runner:
                self.assertEqual(run_muse.codex_billing_mode({}), expected)
                self.assertEqual(runner.call_args.args[0], ["codex", "login", "status"])
        with mock.patch.object(run_muse.subprocess, "run", side_effect=OSError):
            self.assertEqual(run_muse.codex_billing_mode({}), "unknown")

    def test_missing_cli_and_missing_model_never_start_process(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(run_muse, "run_process") as runner:
            result = run_muse.run_codex("hi", Path(td), None, True, 3)
            self.assertIn("requires --model", result["error_override"])
            with mock.patch.object(run_muse.shutil, "which", return_value=None):
                result = run_muse.run_codex("hi", Path(td), "test-model", True, 3)
            self.assertIn("not installed", result["error_override"])
            runner.assert_not_called()

    def _codex_result(self, td, lines, **overrides):
        proc = dict(wall_ms=123, exit_code=0, timed_out=False, interrupted=False,
                    lines=lines)
        proc.update(overrides)
        with mock.patch.object(run_muse.shutil, "which", return_value="/test/codex"), \
                mock.patch.object(run_muse, "codex_billing_mode", return_value="unknown"), \
                mock.patch.object(run_muse, "run_process", return_value=proc) as runner:
            import threading
            stop = threading.Event()
            result = run_muse.run_codex("pong prompt", Path(td), "test-model", True, 42, stop)
        self.assertEqual(runner.call_args.kwargs["input_text"], "pong prompt")
        self.assertIs(runner.call_args.kwargs["stop_event"], stop)
        self.assertEqual(runner.call_args.args[4], 42)
        cmd = runner.call_args.args[0]
        self.assertIn("--ignore-user-config", cmd)
        self.assertIn("--strict-config", cmd)
        self.assertIn("project_doc_max_bytes=0", cmd)
        self.assertIn("memories.use_memories=false", cmd)
        self.assertIn("skills.include_instructions=false", cmd)
        self.assertIn("--ephemeral", cmd)
        self.assertIn('model_provider="openai"', cmd)
        self.assertNotIn("--ignore-rules", cmd)
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", cmd)
        self.assertEqual((Path(td) / "prompt.md").read_text(), "pong prompt")
        self.assertTrue((Path(td) / "workspace").is_dir())
        return result

    def test_process_completion_timeout_and_interrupt(self):
        for overrides, expected in (({}, "completed"),
                ({"timed_out": True, "exit_code": -15}, "timeout"),
                ({"interrupted": True, "exit_code": -15}, "interrupted")):
            with tempfile.TemporaryDirectory() as td:
                result = self._codex_result(td, self.events(self.completion(input_tokens=4)),
                                            **overrides)
                self.assertEqual(run_muse.run_status(result), expected)
        with tempfile.TemporaryDirectory() as td:
            result = self._codex_result(td, self.events())
            self.assertEqual(run_muse.run_status(result), "failed")
            self.assertIn("without turn.completed", result["error_override"])

    def test_openai_config_never_reaches_the_muse_command(self):
        def fake_process(cmd, cwd, env, path, timeout, **kwargs):
            path.write_text("")
            self.assertNotIn("-c", cmd)
            self.assertNotIn('model_provider="openai"', cmd)
            self.assertIn("--disable-reminders", cmd)
            self.assertEqual(cmd[cmd.index("--provider") + 1], "meta")
            return dict(wall_ms=1, exit_code=0, timed_out=False, interrupted=False)

        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(run_muse, "run_process", side_effect=fake_process), \
                mock.patch.object(run_muse, "harvest_calls", return_value=[{"duration_ms": 1}]), \
                mock.patch.object(run_muse, "build_timeline", return_value=[]):
            run_muse.run_muse_exec("hi", Path(td), "meta", "muse-test", True, 42)

    def test_environment_and_provider_policy(self):
        with mock.patch.dict(os.environ, {key: "synthetic" for key in
                ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN")}):
            env = run_muse._clean_env()
            for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"):
                self.assertNotIn(key, env)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(run_muse.default_model("codex"))
            self.assertEqual(run_muse.parse_compare_models("codex"), [("codex", None)])
        with mock.patch.dict(os.environ, {"BENCH_CODEX_MODEL": "test-model"}):
            self.assertEqual(run_muse.default_model("codex"), "test-model")
        self.assertFalse(run_muse.is_muse("codex"))
        self.assertEqual(run_muse.default_timeout("codex"), 300)
        self.assertEqual(run_muse._priced_text({"provider": "codex", "model": "x"}, {}),
                         "cost not recorded (subscription or API login)")

    def test_codex_version_is_cached_and_never_calls_muse(self):
        with mock.patch.object(run_muse, "_harness_version_cache", {}), \
                mock.patch.object(run_muse.subprocess, "run", return_value=mock.Mock(
                    returncode=0, stdout="codex-cli test\n")) as runner:
            self.assertEqual(run_muse.harness_version("codex"), "codex-cli test")
            self.assertEqual(run_muse.harness_version("codex"), "codex-cli test")
            self.assertEqual(runner.call_count, 1)
            self.assertEqual(runner.call_args.args[0], ["codex", "--version"])

    def test_report_and_page_keep_totals_without_muse_log_lookup(self):
        parsed = run_muse.codex_stream.parse_codex_stream(self.events(
            self.completion(input_tokens=200, output_tokens=30)))
        result = run_muse._empty_result("fake codex", exit_code=0, wall_ms=123,
                                        billing_mode="subscription", **parsed)
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(run_muse, "RUNS", Path(td)), \
                mock.patch.object(run_muse, "run_codex", return_value=result), \
                mock.patch.object(run_muse, "harness_version", return_value="codex test"), \
                mock.patch.object(run_muse, "_capture_allowance_start", side_effect=AssertionError), \
                mock.patch.object(run_muse.muse_log, "session_log_path", side_effect=AssertionError), \
                mock.patch.object(run_muse, "env_pricing", return_value={}), \
                mock.patch.object(sys, "stdout", io.StringIO()) as out:
            report = run_muse.run_prompt("ping", provider="codex", model="test-model", minimal=True,
                checks={"reply_contains": ["pong"]},
                pricing={"*": {"input_per_mtok": 9, "output_per_mtok": 9}})
            self.assertEqual(report["status"], "completed")
            self.assertEqual(report["task_validation"]["status"], "passed")
            self.assertEqual(report["billing_mode"], "subscription")
            self.assertIsNone(report["cost_usd"])
            self.assertIsNone(report["allowance_start"])
            self.assertFalse(report["metrics_unavailable"])
            self.assertIn("– call(s)", out.getvalue())
            with mock.patch.object(server, "INDEX", Path(td) / "index.jsonl"):
                data = server.read_logs(report["run_id"])
                row = data["sessions"][0]
                self.assertEqual(row["input_tokens"], 200)
                self.assertEqual(row["output_tokens"], 30)
                self.assertIsNone(row["model_ms"])
                self.assertIsNone(row["calls"])
                self.assertIsNone(row["overhead_ms"])
                self.assertIsNone(row["cost_usd"])
                self.assertEqual(data["reply"], "pong")
                self.assertEqual(data["events"], [])
                self.assertEqual(data["timeline"], [])
                self.assertEqual(data["xray"], [])
                self.assertEqual(data["errors"], [])
                for status in ("completed", "running"):
                    run = dict(report, status=status)
                    self.assertIsNone(server._run_split(run)["muse_ms"])
                    with mock.patch.object(server, "load_runs", return_value=[run]):
                        server.read_logs(report["run_id"])

    def test_custom_three_way_rounds_use_the_same_prompt(self):
        legs = "meta:muse-test,codex:openai-test,claude-code:claude-test"
        with mock.patch.dict(os.environ, {"COMPARE_MODELS": legs}), \
                mock.patch.object(run_muse, "run_prompt", return_value={"status": "completed"}) as runner, \
                mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(run_muse.run_compare("same prompt", "custom", True, 42, 2), 0)
            self.assertEqual([c.kwargs["provider"] for c in runner.call_args_list],
                             ["meta", "codex", "claude-code", "claude-code", "codex", "meta"])
            self.assertTrue(all(c.args == ("same prompt",) for c in runner.call_args_list))
            self.assertEqual(len({c.kwargs["comparison_id"] for c in runner.call_args_list}), 1)
            runner.reset_mock()
            self.assertEqual(run_muse.run_compare("same prompt", "custom", True, 42, 1, race=True), 0)
            self.assertEqual(runner.call_count, 3)
            self.assertTrue(all(c.kwargs["stop_event"] is not None for c in runner.call_args_list))

    def test_codex_suite_dry_run_and_resume_use_the_protected_loader(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(run_muse, "harness_version", return_value="codex test"), \
                mock.patch.object(run_muse, "env_pricing", return_value={}), \
                mock.patch.object(sys, "stdout", io.StringIO()):
            path = Path(td) / "codex-suite.json"
            path.write_text(json.dumps({"settings": {"repeat": 1}, "prompts": [
                {"name": "codex", "provider": "codex", "model": "test-model",
                 "prompt": "ping", "timeout_seconds": 42, "minimal": True,
                 "checks": {"reply_contains": ["pong"]}}]}))
            report = {"status": "completed", "run_id": "test", "wall_ms": 12,
                      "model": "test-model", "task_validation": {"status": "passed"}}
            with mock.patch.object(run_muse, "run_prompt", return_value=report) as runner:
                self.assertEqual(run_muse.run_suite(path, dry_run=True), 0)
                runner.assert_not_called()
                self.assertEqual(run_muse.run_suite(path, resume=True), 0)
                self.assertEqual(runner.call_args.kwargs["timeout"], 42)
                self.assertEqual(runner.call_args.kwargs["provider"], "codex")
                self.assertEqual(run_muse.run_suite(path, resume=True), 0)
                self.assertEqual(runner.call_count, 1)


class MuseExecTest(unittest.TestCase):
    def test_missing_muse_binary_returns_error_result(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(run_muse, "run_process",
                                  side_effect=OSError("missing binary")) as runner:
            result = run_muse.run_muse_exec(
                "hi", Path(td), "meta", "test-model", True, 30)
            runner.assert_called_once()
            self.assertEqual(result["exit_code"], 1)
            self.assertEqual(result["calls"], [])
            self.assertIn("muse", result["command"])
            self.assertIn("missing binary", result["error_override"])


class CodexReviewTest(unittest.TestCase):
    def test_missing_model_rejected_before_side_effects(self):
        with mock.patch.dict(os.environ, {"BENCH_CODEX_MODEL": ""}), \
                mock.patch.object(run_muse, "new_run_dir", side_effect=AssertionError), \
                mock.patch.object(run_muse, "run_codex", side_effect=AssertionError):
            for model in (None, "", "   "):
                with self.subTest(model=model), self.assertRaisesRegex(ValueError, "requires --model"):
                    run_muse.run_prompt("hi", provider="codex", model=model)
        with mock.patch.dict(os.environ, {"BENCH_CODEX_MODEL": " test-model "}):
            self.assertEqual(run_muse.resolve_model("codex"), "test-model")

    def test_cli_missing_model_starts_no_ui_or_comparison_leg(self):
        for args in (["--provider", "codex", "hi"], ["--compare", "custom", "hi"]):
            with self.subTest(args=args), \
                    mock.patch.dict(os.environ, {"BENCH_CODEX_MODEL": "", "COMPARE_MODELS": "meta:test,codex"}), \
                    mock.patch.object(sys, "argv", ["run-muse"] + args), \
                    mock.patch.object(run_muse, "ensure_ui", side_effect=AssertionError), \
                    mock.patch.object(run_muse, "run_prompt", side_effect=AssertionError), \
                    mock.patch.object(run_muse, "env_pricing", return_value={}), \
                    mock.patch.object(sys, "stderr", io.StringIO()), \
                    self.assertRaises(SystemExit) as error:
                run_muse.main()
            self.assertEqual(error.exception.code, 2)
        with mock.patch.dict(os.environ, {"BENCH_CODEX_MODEL": "", "COMPARE_MODELS": "meta:test,codex"}), \
                mock.patch.object(run_muse, "run_prompt", side_effect=AssertionError), \
                self.assertRaisesRegex(ValueError, "requires --model"):
            run_muse.run_compare("hi", "custom", True, None, 1)

    @staticmethod
    def suite(root, prompts, **settings):
        path = root / "review-suite.json"
        path.write_text(json.dumps({"settings": dict({"repeat": 1}, **settings),
            "prompts": [dict({"name": str(i), "prompt": "ping", "provider": "codex",
                              "model": "test-model"}, **p) for i, p in enumerate(prompts)]}))
        return path

    def test_missing_suite_model_rejected_in_dry_run_and_execution(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.dict(os.environ, {"BENCH_CODEX_MODEL": ""}), \
                mock.patch.object(run_muse.subprocess, "run", side_effect=AssertionError), \
                mock.patch.object(run_muse, "run_prompt", side_effect=AssertionError), \
                mock.patch.object(run_muse, "env_pricing", return_value={}), \
                mock.patch.object(sys, "stdout", io.StringIO()) as output:
            path = self.suite(Path(td), [{"model": None}])
            for dry_run in (True, False):
                with self.assertRaisesRegex(ValueError, "requires --model"):
                    run_muse.run_suite(path, dry_run=dry_run, resume=True)
            self.assertEqual(output.getvalue(), "")
            self.assertFalse(run_muse.suite_state_path(path).exists())
            with mock.patch.object(sys, "argv", ["run-muse", "--suite", str(path), "--dry-run"]), \
                    mock.patch.object(run_muse, "ensure_ui", side_effect=AssertionError), \
                    mock.patch.object(sys, "stderr", io.StringIO()), \
                    self.assertRaises(SystemExit) as error:
                run_muse.main()
            self.assertEqual(error.exception.code, 2)

    def test_dry_run_warns_without_login_or_model_calls(self):
        cases = [
            ([{}, {}], 2, True, True),
            ([{}, {"provider": "anthropic", "model": "claude-test"}], 2, True, True),
            ([{}], 1, False, True),
            ([{"skip": True, "model": None}], 2, False, False),
        ]
        for prompts, concurrency, parallel, budget in cases:
            with self.subTest(prompts=prompts, concurrency=concurrency), \
                    tempfile.TemporaryDirectory() as td, \
                    mock.patch.dict(os.environ, {"BENCH_CODEX_MODEL": ""}), \
                    mock.patch.object(run_muse.subprocess, "run", side_effect=AssertionError), \
                    mock.patch.object(run_muse, "run_prompt", side_effect=AssertionError), \
                    mock.patch.object(run_muse, "env_pricing", return_value={}), \
                    mock.patch.object(sys, "stdout", io.StringIO()) as output:
                path = self.suite(Path(td), prompts, concurrency=concurrency, max_cost_usd=1)
                self.assertEqual(run_muse.run_suite(path, dry_run=True, resume=True), 0)
                text = output.getvalue()
                self.assertIn("MAY BE PAID", text)
                self.assertEqual("API-key logins spend in parallel" in text, parallel)
                self.assertEqual("cannot cap unrecorded charges" in text, budget)
                self.assertNotIn("codex/None", text)
                self.assertFalse(run_muse.suite_state_path(path).exists())
                if any(p.get("provider") == "anthropic" for p in prompts):
                    self.assertIn(" · PAID", text)
        self.assertNotIn("codex", run_muse.PAID_PROVIDERS)

    def test_execution_warns_that_cost_budget_does_not_cover_codex(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(run_muse, "RUNS", Path(td) / "runs"), \
                mock.patch.object(run_muse, "harness_version", return_value="codex test"), \
                mock.patch.object(run_muse, "env_pricing", return_value={}), \
                mock.patch.object(run_muse, "run_prompt", return_value={"status": "completed", "wall_ms": 1}), \
                mock.patch.object(sys, "stdout", io.StringIO()) as output:
            path = self.suite(Path(td), [{}], max_cost_usd=1)
            self.assertEqual(run_muse.run_suite(path), 0)
            self.assertIn("cannot cap unrecorded charges", output.getvalue())

    def test_stderr_reason_beats_generic_missing_terminal_message(self):
        for events, expected in (([], "Error: startup was denied"),
                ([(0, json.dumps({"type": "turn.failed", "error": {"message": "structured failure"}}))],
                 "structured failure")):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as td, \
                    mock.patch.object(run_muse.shutil, "which", return_value="/test/codex"), \
                    mock.patch.object(run_muse, "codex_billing_mode", return_value="unknown"), \
                    mock.patch.object(run_muse, "run_process", return_value={"lines": events,
                        "wall_ms": 1, "exit_code": 1, "timed_out": False, "interrupted": False}):
                (Path(td) / "stderr.log").write_text("A warning\nError: startup was denied\n")
                result = run_muse.run_codex("ping", Path(td), "test-model", True, 42)
                self.assertEqual(result["error_override"], expected)
                self.assertNotIn("completed", result)
        self.assertNotIn("reasoning_effort", run_muse.BASE_REPORT)

    def test_chatgpt_login_whitespace_and_suffixes(self):
        for text, expected in (("  Logged   in using ChatGPT  ", "subscription"),
                ("Logged in using ChatGPT (account details)", "subscription"),
                ("Logged in using ChatGPT - subscription", "subscription"),
                ("Logged in using ChatGPT. Account details follow", "subscription"),
                ("Logged in using ChatGPTevil", "unknown"),
                ("  Logged in using an API key - synthetic  ", "api")):
            with self.subTest(text=text), mock.patch.object(run_muse.subprocess, "run",
                    return_value=mock.Mock(returncode=0, stdout=text, stderr="")):
                self.assertEqual(run_muse.codex_billing_mode({}), expected)


class StdlibOnlyTests(unittest.TestCase):
    """The tool and its tests import nothing outside the standard library."""

    def test_every_import_is_stdlib_or_local(self):
        import ast
        local = {f.stem for f in (ROOT / "lib").glob("*.py")}
        files = [ROOT / "run-muse", HERE / "test_tool.py"]
        files += sorted((ROOT / "lib").glob("*.py"))
        offenders = []
        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module]
                else:
                    continue
                for name in names:
                    top = name.split(".")[0]
                    if top not in sys.stdlib_module_names and top not in local:
                        offenders.append(f"{path.name}: {name}")
        self.assertEqual(offenders, [])


class PythonFloorTests(unittest.TestCase):
    """The launcher and server stop early with a clear message on old Python."""

    def _guard(self, path):
        import ast
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if (isinstance(node, ast.If)
                    and "version_info" in ast.unparse(node.test)):
                return node
        self.fail(f"{path.name} has no version guard")

    def _run(self, path, version):
        import ast
        node = self._guard(path)
        fake = type("FakeSys", (), {})()
        fake.version_info = version
        fake.version = ".".join(map(str, version)) + " (fake)"
        fake.exit = sys.exit
        code = compile(ast.Module([node], []), str(path), "exec")
        exec(code, {"sys": fake})

    def test_old_python_exits_with_message(self):
        for path in (ROOT / "run-muse", ROOT / "lib" / "server.py"):
            with self.subTest(file=path.name):
                for old in ((3, 9, 6), (3, 10, 14)):
                    with self.assertRaises(SystemExit) as cm:
                        self._run(path, old)
                    self.assertIn("3.11 or newer", str(cm.exception.code))
                    self.assertIn(".".join(map(str, old)), str(cm.exception.code))

    def test_supported_python_passes(self):
        for path in (ROOT / "run-muse", ROOT / "lib" / "server.py"):
            with self.subTest(file=path.name):
                for ok in ((3, 11, 0), (3, 15, 2)):
                    self._run(path, ok)

    def test_guard_runs_before_project_imports(self):
        for path in (ROOT / "run-muse", ROOT / "lib" / "server.py"):
            src = path.read_text(encoding="utf-8")
            self.assertLess(src.index("version_info < (3, 11)"),
                            src.index("import muse_log"), path.name)


class SafetyFixesTest(unittest.TestCase):
    def _write(self, td, data):
        path = Path(td) / "bench.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data))
        return path

    def test_unknown_suite_keys_and_bad_types_rejected(self):
        prompts = [{"name": "a", "prompt": "p"}]
        bad = [
            {"settings": {"max_cost": 1}, "prompts": prompts},
            {"settings": {"concurency": 8}, "prompts": prompts},
            {"prompts": [dict(prompts[0], providerr="echo")]},
            {"setting": {"repeat": 1}, "prompts": prompts},
            {"prompts": [dict(prompts[0], provider="anthropicc")]},
            {"prompts": [dict(prompts[0], provider=123)]},
            {"prompts": [dict(prompts[0], model=456)]},
            {"prompts": [dict(prompts[0], model="  ")]},
            {"prompts": [dict(prompts[0], minimal="yes")]},
            {"settings": {"pricing": {"input_per_mtok": 1,
                                       "output_per_mtok": 2, "cached": 3}},
             "prompts": prompts},
            '{"prompts":[{"name":"a","prompt":"p"}],'
            '"settings":{"max_cost_usd":NaN}}',
            '{"prompts":[{"name":"a","prompt":"p"}],'
            '"settings":{"max_runtime_seconds":Infinity}}',
        ]
        with tempfile.TemporaryDirectory() as td:
            for data in bad:
                with self.subTest(data=str(data)[:70]), \
                        self.assertRaises(ValueError):
                    run_muse.load_manifest(self._write(td, data))
        with self.assertRaises(ValueError):
            run_muse.resolve_model("anthropicc")
        for raw in ('{"input_per_mtok":NaN,"output_per_mtok":1}',
                    '{"input_per_mtok":1,"output_per_mtok":Infinity}'):
            with self.assertRaises(ValueError):
                run_muse.parse_pricing(raw)

    def test_empty_compare_preset_errors(self):
        with mock.patch.dict(os.environ, {"COMPARE_META": " ,, "}):
            with self.assertRaises(ValueError):
                run_muse.compare_models_for("meta")
            with self.assertRaises(ValueError):
                run_muse.run_compare("hi", "meta", False, None, 1)
            self.assertIn("has no models", run_muse.handle_command(
                "/mode meta", {"mode": "single"})["text"])
        with mock.patch.dict(os.environ, {"COMPARE_META": "anthropicc:x"}), \
                self.assertRaises(ValueError):
            run_muse.compare_models_for("meta")

    def test_budgeted_run_with_no_counted_cost_warns(self):
        import contextlib
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, {
                "settings": {"max_cost_usd": 1, "repeat": 1},
                "prompts": [{"name": "a", "prompt": "pa",
                             "provider": "claude-code",
                             "model": "muse-wonder-1.0"}]})
            fake = lambda p, **k: {"status": "completed", "wall_ms": 1,
                                   "model": "muse-wonder-1.0",
                                   "cost_usd": 100, "cost_source": "reported"}
            out = io.StringIO()
            with mock.patch.object(run_muse, "run_prompt", fake), \
                    mock.patch.object(run_muse, "RUNS", Path(td) / "runs"), \
                    mock.patch.object(run_muse, "harness_version",
                                      lambda p: None), \
                    mock.patch.object(run_muse, "env_pricing", lambda: {}), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(run_muse.run_suite(path), 0)
        self.assertIn("a#1 finished with no counted cost", out.getvalue())

    def test_lsof_listeners_only_and_is_ours_is_exact(self):
        seen = []
        def fake_run(cmd, **kwargs):
            seen.append(cmd)
            return mock.Mock(stdout="111\n")
        with mock.patch.object(run_muse.shutil, "which",
                               lambda n: "/usr/sbin/lsof" if n == "lsof" else None), \
                mock.patch.object(run_muse.subprocess, "run", fake_run):
            self.assertEqual(run_muse._pids_on_port(9999), ["111"])
        self.assertIn("-sTCP:LISTEN", seen[0])
        root = str(run_muse.ROOT)
        self.assertTrue(run_muse._is_our_server(
            f"python3 {root}/lib/server.py", "/elsewhere"))
        self.assertTrue(run_muse._is_our_server(
            "python3 lib/server.py", root))
        self.assertFalse(run_muse._is_our_server(
            "python3 server.py", root))
        self.assertFalse(run_muse._is_our_server(
            f"python3 {root}-old/lib/server.py", root))

    def test_version_probe_gets_clean_env(self):
        seen = {}
        def fake_run(cmd, **kwargs):
            seen.update(kwargs)
            return mock.Mock(returncode=0, stdout="Muse 1\n")
        run_muse._harness_version_cache.clear()
        try:
            with mock.patch.dict(os.environ,
                                 {"ANTHROPIC_AUTH_TOKEN": "test-not-a-key",
                                  "CLAUDE_CODE_OAUTH_TOKEN": "test-not-a-key",
                                  "ANTHROPIC_API_KEY": "test-not-a-key"}), \
                    mock.patch.object(run_muse.subprocess, "run", fake_run):
                self.assertEqual(run_muse.harness_version("meta"), "Muse 1")
                for key in run_muse.STRIP_ENV:
                    self.assertNotIn(key, seen["env"])
        finally:
            run_muse._harness_version_cache.clear()

    def test_max_tokens_and_timeout_fail_before_any_row(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(run_muse, "RUNS", Path(td) / "runs"):
            with mock.patch.dict(os.environ,
                                 {"ANTHROPIC_MAX_TOKENS": "abc"}), \
                    self.assertRaises(ValueError):
                run_muse.run_prompt("hi", provider="anthropic",
                                    model="claude-x")
            with self.assertRaises(ValueError):
                run_muse.run_prompt("hi", provider="echo", timeout=0)
            self.assertFalse((Path(td) / "runs" / "index.jsonl").exists())

    def test_leftover_process_group_is_killed(self):
        import time
        scripts = {
            "clean": "import os,signal,sys,time\npid=os.fork()\n"
                     "if pid==0:\n signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
                     " open(sys.argv[1],'w').write(str(os.getpid()))\n time.sleep(30)\n"
                     "print('hi',flush=True)\n",
            "timeout": "import os,signal,sys,time\npid=os.fork()\n"
                       "if pid==0:\n signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
                       " open(sys.argv[1],'w').write(str(os.getpid()))\n time.sleep(30)\n"
                       "time.sleep(30)\n",
        }
        for name, script in scripts.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                prog, pid_path = Path(td) / "child.py", Path(td) / "pid"
                prog.write_text(script)
                started = time.monotonic()
                result = run_muse.run_process(
                    [sys.executable, str(prog), str(pid_path)], Path(td),
                    dict(os.environ), Path(td) / "out.log",
                    timeout=1 if name == "timeout" else 10)
                self.assertLess(time.monotonic() - started, 8)
                if name == "timeout":
                    self.assertTrue(result["timed_out"])
                pid = int(pid_path.read_text())
                for _ in range(50):
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.02)
                else:
                    os.kill(pid, 9)
                    self.fail(f"leftover process {pid} is still alive")

    def test_watcher_raising_still_stops_the_harness(self):
        with tempfile.TemporaryDirectory() as td:
            pid_path = Path(td) / "pid"
            script = (f"import os,time; open({str(pid_path)!r},'w')"
                      ".write(str(os.getpid())); time.sleep(30)")
            with self.assertRaises(RuntimeError):
                run_muse.run_process(
                    [sys.executable, "-c", script], Path(td),
                    dict(os.environ), Path(td) / "out.log", timeout=10,
                    watch=lambda: (_ for _ in ()).throw(RuntimeError("boom")))
            pid = int(pid_path.read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)


class TurnScopeTest(unittest.TestCase):
    """Watch and retro runs hold one turn, never the whole session."""

    def _data(self, td, extra_lines=(), log_extra=""):
        runs = Path(td) / "muse-runs"
        runs.mkdir(parents=True, exist_ok=True)
        sess = Path(td) / "sessions" / "fake-turns"
        sess.mkdir(parents=True, exist_ok=True)
        (sess / "session.jsonl").write_text(
            (HERE / "fixtures" / "session-turns.jsonl").read_text() + log_extra)
        def run(run_id, turn, wall, provider="muse-retro", **over):
            entry = {"run_id": run_id, "at": "2026-01-01T00:00:00+00:00",
                     "prompt": "fake", "model": "fake-model-1",
                     "provider": provider, "session_id": "fake-turns",
                     "turn_index": turn, "outcome_recorded": True,
                     "context_mode": "interactive", "status": "completed",
                     "wall_ms": wall, "exit_code": None, "reply": "ok",
                     "calls": [{"duration_ms": 5000, "input_tokens": 100,
                                "output_tokens": 10, "retries": 0,
                                "stalled_ms": None}],
                     "metrics_unavailable": False, "error": None}
            entry.update(over)
            return entry
        entries = [run("turn-one", 1, 7300), run("turn-two", 2, 5800),
                   run("turn-missing", 3, 5800), run("turn-none", None, 5800)]
        (runs / "index.jsonl").write_text(
            "".join(line + "\n" for line in extra_lines)
            + "".join(json.dumps(e) + "\n" for e in entries))
        return runs

    def _read(self, td, run_id, **kw):
        runs = self._data(td, **kw)
        with mock.patch.object(server, "INDEX", runs / "index.jsonl"), \
                mock.patch.dict(os.environ,
                                {"MUSE_SESSIONS_DIR": str(Path(td) / "sessions")}):
            server._SESSION_LOG_CACHE.clear()
            server._LOG_RECORDS_CACHE.clear()
            try:
                return server.read_logs(run_id)
            finally:
                server._SESSION_LOG_CACHE.clear()
                server._LOG_RECORDS_CACHE.clear()

    def test_each_turn_keeps_its_own_retry_tools_traces_and_split(self):
        with tempfile.TemporaryDirectory() as td:
            one = self._read(td, "turn-one")
            two = self._read(td, "turn-two")
        # Stored calls carry no retry data, so these came from the log.
        self.assertEqual((one["events"][0]["retries"],
                          one["events"][0]["stalled_ms"]), (1, 1000))
        self.assertEqual((two["events"][0]["retries"],
                          two["events"][0]["stalled_ms"]), (0, None))
        self.assertEqual([t["total_bytes"] for t in one["xray"]], [1000])
        self.assertEqual([t["total_bytes"] for t in two["xray"]], [2000])
        self.assertEqual([i["name"] for i in one["intervals"]["intervals"]],
                         ["FakeTool", "FakeTool"])
        self.assertEqual([i["name"] for i in two["intervals"]["intervals"]],
                         ["TurnTwoTool"])
        self.assertEqual(one["time_split"]["tool_ms"], 1500)
        self.assertEqual(two["time_split"], {"model_ms": 5000, "tool_ms": 500,
                                             "approval_ms": 0, "muse_ms": 300})

    def test_unfindable_turn_gets_no_log_merge(self):
        with tempfile.TemporaryDirectory() as td:
            for run_id in ("turn-missing", "turn-none"):
                data = self._read(td, run_id)
                self.assertEqual(data["xray"], [], run_id)
                self.assertEqual(data["intervals"]["intervals"], [], run_id)
                self.assertIsNone(data["time_split"]["tool_ms"], run_id)
                self.assertEqual(data["events"][0]["retries"], 0, run_id)

    def test_wrong_shaped_lines_do_not_blank_the_page(self):
        bad_log = ('123\n[]\n"x"\nnull\n'
                   '{"sequence": "x", "recorded_at": "x",'
                   ' "payload_type": "runtime.session", "payload": "x"}\n'
                   '{"sequence": 99, "recorded_at": 99999999999999999999,'
                   ' "payload_type": "runtime.session",'
                   ' "payload": {"event": "x"}}\n')
        with tempfile.TemporaryDirectory() as td:
            data = self._read(td, "turn-two",
                              extra_lines=("123", "[]", '"x"', "null",
                                           '{"run_id": "bad-calls", "calls": "x"}'),
                              log_extra=bad_log)
            self.assertEqual(data["selected"], "turn-two")
            self.assertEqual([t["total_bytes"] for t in data["xray"]], [2000])
            # Delete keeps wrong-shaped index lines instead of raising.
            with mock.patch.object(server, "INDEX",
                                   Path(td) / "muse-runs" / "index.jsonl"):
                self.assertEqual(server.delete_run("turn-one"), (True, None))
            kept = (Path(td) / "muse-runs" / "index.jsonl").read_text()
            self.assertIn("123", kept)
        live = claude_stream.live_from_lines(
            ["123", "[]", '{"type": "assistant", "message": "x"}'])
        self.assertEqual(len(live["calls"]), 1)

    def test_read_paths_reject_ids_delete_would_reject(self):
        with tempfile.TemporaryDirectory() as td:
            outside = Path(td) / "outside"
            outside.mkdir()
            (outside / "report.json").write_text(json.dumps(
                {"timeline": [{"operation": "secret-step"}]}))
            sess = Path(td) / "sessions" / "real-session"
            sess.mkdir(parents=True)
            (sess / "session.jsonl").write_text(
                (HERE / "fixtures" / "session-turns.jsonl").read_text())
            runs = Path(td) / "muse-runs"
            runs.mkdir()
            entry = {"run_id": "../outside", "provider": "meta",
                     "session_id": "*", "status": "completed",
                     "wall_ms": 1, "calls": [], "error": None,
                     "exit_code": 0}
            (runs / "index.jsonl").write_text(json.dumps(entry) + "\n")
            with mock.patch.object(server, "INDEX", runs / "index.jsonl"), \
                    mock.patch.dict(os.environ,
                                    {"MUSE_SESSIONS_DIR": str(Path(td) / "sessions")}):
                server._SESSION_LOG_CACHE.clear()
                data = server.read_logs("../outside")
            self.assertEqual(data["timeline"], [])
            self.assertEqual(data["xray"], [])
            log = run_muse.muse_log
            with mock.patch.dict(os.environ,
                                 {"MUSE_SESSIONS_DIR": str(Path(td) / "sessions")}):
                for bad in ("*", "../outside", "a/b", "a.b", "a_b", "", None, 3):
                    self.assertIsNone(log.session_log_path(bad), bad)
                self.assertIsNotNone(log.session_log_path("real-session"))


class SharedPidfileTest(unittest.TestCase):
    def _record(self, td, **over):
        record = {"pid": 4242, "port": run_muse.PORT, "version": 79,
                  "started": "t0", "command": "/bin/meta-benchmark serve"}
        record.update(over)
        path = Path(td) / "server.pid"
        path.write_text(json.dumps(record))
        return path

    def test_identity_must_match_exactly(self):
        pidfile = run_muse.pidfile
        same = lambda pid: ("t0", "/bin/meta-benchmark serve")
        with tempfile.TemporaryDirectory() as td:
            path = self._record(td)
            self.assertEqual(
                pidfile.verified(path, run_muse.PORT, 79, same), 4242)
            cases = [
                # A reused pid, another command, and an OS that
                # won't say all leave the process alone.
                (path, run_muse.PORT, 79,
                 lambda pid: ("t1", "/bin/meta-benchmark serve")),
                (path, run_muse.PORT, 79, lambda pid: ("t0", "sleep 60")),
                (path, run_muse.PORT, 79, lambda pid: ("", "")),
                (path, run_muse.PORT + 1, 79, same),
                (path, run_muse.PORT, 78, same),
                (path, run_muse.PORT, None, same),
            ]
            for args in cases:
                self.assertIsNone(pidfile.verified(*args), args[1:])
            path.write_text("4242\n")
            self.assertIsNone(pidfile.verified(path, run_muse.PORT, 79, same))
            # The record this process writes verifies as itself,
            # and a preview port can't clobber it while it lives.
            pidfile.write(path, run_muse.PORT, 80)
            self.assertEqual(pidfile.verified(path, run_muse.PORT, 80),
                             os.getpid())
            pidfile.write(path, run_muse.PORT + 1, 80)
            self.assertEqual(pidfile.read(path)["port"], run_muse.PORT)

    def _restart(self, td, pids):
        killed = []
        def fake_run(cmd, **kwargs):
            if cmd and cmd[0] == "kill":
                killed.append(cmd[1])
        try:
            with mock.patch.object(run_muse, "RUNS", Path(td)), \
                    mock.patch.object(run_muse, "_pids_on_port",
                                      lambda port: pids), \
                    mock.patch.object(run_muse, "_pid_cmdline",
                                      lambda pid: "/bin/meta-benchmark serve"), \
                    mock.patch.object(run_muse, "_pid_cwd",
                                      lambda pid: "/elsewhere"), \
                    mock.patch.object(
                        run_muse.pidfile, "process_identity",
                        lambda pid: ("t0", "/bin/meta-benchmark serve")), \
                    mock.patch.object(run_muse, "start_ui", lambda: None), \
                    mock.patch.object(run_muse, "ui_up", lambda: False), \
                    mock.patch.object(run_muse.subprocess, "run", fake_run), \
                    mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                run_muse.restart_ui(79)
        finally:
            run_muse._ui_blocked = False
        return killed, err.getvalue()

    def test_python_restarts_a_proven_go_server(self):
        with tempfile.TemporaryDirectory() as td:
            self._record(td)
            self.assertEqual(self._restart(td, ["4242"])[0], ["4242"])
            # Proven, but not the process listening here.
            killed, err = self._restart(td, ["5555"])
            self.assertEqual(killed, [])
            self.assertIn("can't prove it started", err)

    def test_python_server_writes_the_shared_pidfile(self):
        import shutil
        import socket
        import subprocess
        import time
        with tempfile.TemporaryDirectory() as td:
            shutil.copytree(ROOT / "lib", Path(td) / "lib",
                            ignore=shutil.ignore_patterns("__pycache__"))
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            proc = subprocess.Popen(
                [sys.executable, str(Path(td) / "lib" / "server.py")],
                env={**os.environ, "PORT": str(port)},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                path = Path(td) / "muse-runs" / "server.pid"
                for _ in range(50):
                    if path.is_file():
                        break
                    time.sleep(0.1)
                record = json.loads(path.read_text())
                self.assertEqual(record["pid"], proc.pid)
                self.assertEqual(record["port"], port)
                self.assertEqual(record["version"], server.VERSION)
                self.assertEqual(
                    run_muse.pidfile.verified(path, port, server.VERSION),
                    proc.pid)
            finally:
                proc.terminate()
                proc.wait(timeout=10)


class GoldenFreshnessTest(unittest.TestCase):
    def test_committed_golden_still_matches_python(self):
        # Go compares against api_logs.json, so a Python change
        # nobody regenerated would leave Go testing a stale
        # contract while both suites stay green.
        make = load("make_golden", ROOT / "testdata" / "golden"
                    / "make_golden.py")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            with mock.patch.object(make, "HERE", out), \
                    mock.patch.object(make, "RUNS", out / "runs"), \
                    mock.patch.dict(os.environ,
                                    {"MUSE_SESSIONS_DIR": str(out / "none")}), \
                    mock.patch("sys.stdout", new_callable=io.StringIO):
                make.main()
            golden = ROOT / "testdata" / "golden"
            made = sorted(p.relative_to(out) for p in out.rglob("*")
                          if p.is_file())
            self.assertTrue(made)
            for rel in made:
                self.assertEqual((out / rel).read_text(),
                                 (golden / rel).read_text(), str(rel))


if __name__ == "__main__":
    unittest.main(verbosity=2)
