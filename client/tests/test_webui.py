"""Control panel tests: access checks, settings validation and the client process.

The client itself is replaced by a small script that prints its arguments and
runs until interrupted. Rendering the page in a browser is not covered here.
"""

from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lumine2_client import cli, config, webui

# Stands in for the client: reports how it was started, then "plays" until Ctrl+C.
FAKE_CLIENT = '''
import json, os, signal, sys, time
print(json.dumps({"arguments": sys.argv[1:], "server": os.environ.get("MODEL_API_URL"),
                  "stdin_is_empty": sys.stdin.read() == "", "session": os.getsid(0),
                  "cwd": os.getcwd()}), flush=True)
if os.environ.get("FAKE_FAIL"):
    sys.exit(3)
if os.environ.get("FAKE_IGNORE_INTERRUPT"):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
try:
    step = 0
    while True:
        print(f"step {step}", flush=True)
        step += 1
        time.sleep(0.02)
except KeyboardInterrupt:
    print("Stopped. Model-controlled keys and mouse buttons released.", flush=True)
'''

SETTINGS = {"game": "cyberpunk_2077_en", "instruction": "Progress through the main storyline",
            "target": "window", "window_id": 0x2A00007, "process_name": "",
            "server_url": "http://127.0.0.1:8000", "start_delay": 3, "max_steps": 0,
            "monitor_index": 1}


def wait_for(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("Condition was not met in time")


class RunnerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        script = Path(self.tmp.name) / "fake_client.py"
        script.write_text(FAKE_CLIENT)
        self.runner = webui.ClientRunner([sys.executable, str(script)], cwd=self.tmp.name,
                                         interrupt_grace=0.4, terminate_grace=0.4)
        self.addCleanup(self.runner.close)

    def started(self):
        """The fake client's report of how it was started."""
        return json.loads(wait_for(lambda: self.runner.snapshot()["lines"])[0])

    def wait_until_idle(self):
        wait_for(lambda: self.runner.snapshot()["exit_code"] is not None)
        return self.runner.snapshot()


@unittest.skipUnless(sys.platform.startswith("linux"), "The control panel runs on Linux")
class RunnerTests(RunnerCase):
    def test_stop_interrupts_the_client_like_ctrl_c(self):
        self.runner.start(["--game=demo"], {"MODEL_API_URL": "http://server:8000"}, "demo")
        report = self.started()
        self.assertEqual(report["arguments"], ["--game=demo"])
        self.assertEqual(report["server"], "http://server:8000")
        self.assertTrue(report["stdin_is_empty"])  # the client can never wait for typed input
        self.assertEqual(os.path.realpath(report["cwd"]), os.path.realpath(self.tmp.name))
        # Its own session: Ctrl+C in the panel's terminal does not reach it a second time.
        self.assertNotEqual(report["session"], os.getsid(0))
        self.assertEqual(self.runner.snapshot()["status"], "running")
        self.runner.stop()
        self.runner.stop()  # a second request must not interrupt the client's cleanup
        state = self.wait_until_idle()
        self.assertEqual((state["status"], state["exit_code"]), ("idle", 0))
        self.assertEqual(state["lines"][-2:], [
            "Stopped. Model-controlled keys and mouse buttons released.", "The client has stopped."])

    def test_only_one_client_runs_at_a_time(self):
        self.runner.start([], {}, "demo")
        with self.assertRaises(webui.PanelError) as refused:
            self.runner.start([], {}, "demo")
        self.assertEqual(refused.exception.status, 409)

    def test_a_client_that_ignores_the_interrupt_is_forced_to_stop(self):
        with patch.dict(os.environ, {"FAKE_IGNORE_INTERRUPT": "1"}):
            self.runner.start([], {}, "demo")
        wait_for(lambda: len(self.runner.snapshot()["lines"]) > 2)
        self.runner.stop()
        self.assertEqual(self.runner.snapshot()["status"], "stopping")
        state = self.wait_until_idle()
        self.assertEqual(state["status"], "idle")
        self.assertNotEqual(state["exit_code"], 0)
        self.assertRegex(state["lines"][-1], r"ended with an error \(exit code -\d+\)")

    def test_a_failed_run_reports_its_exit_code(self):
        with patch.dict(os.environ, {"FAKE_FAIL": "1"}):
            self.runner.start([], {}, "demo")
        state = self.wait_until_idle()
        self.assertEqual(state["exit_code"], 3)
        self.assertEqual(state["lines"][-1], "The client ended with an error (exit code 3).")

    def test_a_new_run_starts_a_fresh_log_and_lines_are_served_incrementally(self):
        with patch.dict(os.environ, {"FAKE_FAIL": "1"}):
            self.runner.start([], {}, "first")
            first = self.wait_until_idle()
            self.runner.start([], {}, "second")
            second = self.wait_until_idle()
        self.assertEqual((first["run"], second["run"], second["game"]), (1, 2, "second"))
        self.assertEqual(len(second["lines"]), 2)  # only the second run's report and outcome
        newer = self.runner.snapshot(after=second["next_line"] - 1)
        self.assertEqual(newer["lines"], second["lines"][-1:])
        self.assertEqual(self.runner.snapshot(after=second["next_line"])["lines"], [])


class ArgumentTests(unittest.TestCase):
    """What the panel sends is what the command-line client accepts."""

    def setUp(self):
        self.games = cli.list_games()

    def parse(self, **changes):
        arguments, environment = webui.client_arguments({**SETTINGS, **changes}, self.games)
        args = cli.parse_args(arguments)
        config.apply_config(args, self.games)
        return args, environment

    def test_a_picked_window_overrides_the_configured_process_name(self):
        args, environment = self.parse()
        self.assertEqual((args.window_id, args.process_name, args.manual_focus),
                         (0x2A00007, None, False))
        self.assertEqual((args.game, args.start_delay, args.max_steps, args.monitor_index),
                         ("cyberpunk_2077_en", 3, 0, 1))
        self.assertEqual(environment, {"MODEL_API_URL": "http://127.0.0.1:8000"})

    def test_a_process_name_or_manual_focus_can_be_chosen_instead(self):
        args, _ = self.parse(target="process", process_name=" Game.exe ")
        self.assertEqual((args.window_id, args.process_name), (None, "Game.exe"))
        args, _ = self.parse(target="manual")
        self.assertEqual((args.window_id, args.process_name, args.manual_focus), (None, None, True))

    def test_the_command_line_takes_one_way_to_find_the_window(self):
        self.assertEqual(cli.parse_args(["--window-id", "0x2a"]).window_id, 42)
        with redirect_stdout(io.StringIO()), patch("sys.stderr", io.StringIO()):
            for arguments in (["--window-id", "7", "--process-name", "Game.exe"],
                              ["--manual-focus", "--window-id", "7"],
                              ["--window-id", "window"], ["--window-id", "0"]):
                with self.assertRaises(SystemExit):
                    cli.parse_args(arguments)
        args = cli.parse_args(["--game", "cyberpunk_2077_en"])
        config.apply_config(args, self.games)
        self.assertEqual(args.process_name, "Cyberpunk2077.exe")  # the default is unchanged

    def test_text_that_looks_like_an_option_stays_text(self):
        args, _ = self.parse(instruction="--config=/etc/passwd", target="process",
                             process_name="--manual-focus")
        self.assertEqual(args.instruction, "--config=/etc/passwd")
        self.assertEqual(args.process_name, "--manual-focus")
        self.assertIsNone(args.config)
        self.assertFalse(args.manual_focus)

    def test_incomplete_or_invalid_settings_are_refused_with_a_reason(self):
        cases = [({"game": "no_such_game"}, "Choose a game"),
                 ({"instruction": "  "}, "Enter an instruction"),
                 ({"target": "window", "window_id": None}, "Choose the game window"),
                 ({"target": "window", "window_id": True}, "Choose the game window"),
                 ({"target": "process", "process_name": ""}, "name of the game's executable"),
                 ({"target": "elsewhere"}, "how the game window is found"),
                 ({"start_delay": -1}, "start delay must be between"),
                 ({"start_delay": "soon"}, "start delay must be a number"),
                 ({"max_steps": 1.5}, "step limit must be a whole number"),
                 ({"monitor_index": 0}, "monitor number must be between"),
                 ({"server_url": "file:///etc/passwd"}, "must start with http"),
                 ({"server_url": None}, "Enter the model server address")]
        for changes, message in cases:
            with self.subTest(changes=changes), self.assertRaisesRegex(webui.PanelError, message):
                webui.client_arguments({**SETTINGS, **changes}, self.games)
        with self.assertRaisesRegex(webui.PanelError, "JSON object"):
            webui.client_arguments(["--game"], self.games)

    def test_health_address_follows_the_client_rules(self):
        for address in ("http://host:8000", "http://host:8000/", "http://host:8000/v1",
                        "http://host:8000/v1/chat/completions"):
            self.assertEqual(webui.health_url(address), "http://host:8000/health")
        self.assertEqual(webui.health_url("https://host/lumine/v1"), "https://host/lumine/health")


class HealthHandler(BaseHTTPRequestHandler):
    reply = {"reasoning": False, "force_thinking_steps": -1}

    def log_message(self, *arguments):
        pass

    def do_GET(self):
        body = json.dumps(self.reply).encode()
        self.send_response(200 if self.path == "/health" else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(sys.platform.startswith("linux"), "The control panel runs on Linux")
class PanelTests(RunnerCase):
    def setUp(self):
        super().setUp()
        self.server = webui.PanelServer(0, self.runner)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        self.addCleanup(self.shut_down)

    def serve(self):
        with redirect_stdout(io.StringIO()):
            webui.serve(self.server)

    def shut_down(self):
        if self.thread.is_alive():
            self.server.shutdown()
            self.thread.join(timeout=10)

    def request(self, path, body=None, *, token=True, headers=None):
        """Return (status, parsed JSON or page text, response headers)."""
        headers = dict(headers or {})
        if token:
            headers.setdefault("X-Lumine-Token", self.server.token)
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            headers.setdefault("Content-Type", "application/json")
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                                         headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                status, text, reply_headers = response.status, response.read().decode(), response.headers
        except urllib.error.HTTPError as error:
            status, text, reply_headers = error.code, error.read().decode(), error.headers
        if reply_headers.get_content_type() == "application/json":
            return status, json.loads(text), reply_headers
        return status, text, reply_headers

    def test_every_request_needs_the_session_token(self):
        self.assertEqual(self.request("/", token=False)[0], 403)
        self.assertEqual(self.request("/?token=guess", token=False)[0], 403)
        status, reply, _ = self.request("/api/options", token=False)
        self.assertEqual(status, 403)
        self.assertIn("access token", reply["error"])
        self.assertEqual(self.request("/api/start", SETTINGS, token=False)[0], 403)
        self.assertEqual(self.request("/api/start", SETTINGS,
                                      headers={"X-Lumine-Token": "guess"})[0], 403)
        # The token in the address opens the page only; the API wants the header.
        self.assertEqual(self.request(f"/api/state?token={self.server.token}", token=False)[0], 403)
        self.assertEqual(self.runner.run, 0)

    def test_requests_for_another_host_or_from_another_site_are_refused(self):
        # DNS rebinding: a foreign name that resolves to 127.0.0.1.
        self.assertEqual(self.request("/api/options", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request("/api/options",
                                      headers={"Host": f"evil.example:{self.port}"})[0], 403)
        # Cross-site request from a page in the same browser.
        for origin in ("https://evil.example", "null", f"http://evil.example:{self.port}"):
            self.assertEqual(self.request("/api/start", SETTINGS, headers={"Origin": origin})[0], 403)
        self.assertEqual(self.runner.run, 0)
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            status, _, _ = self.request("/api/state", headers={"Host": host,
                                                               "Origin": f"http://{host}"})
            self.assertEqual(status, 200)

    def test_page_is_self_contained(self):
        status, page, headers = self.request(f"/?token={self.server.token}", token=False)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "text/html")
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("Lumine 2 control panel", page)
        self.assertIsNone(re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", page))
        self.assertNotIn("innerHTML", page)  # window titles and output are inserted as text

    def test_options_offer_the_games_with_their_configured_defaults(self):
        environment = {"MODEL_API_URL": "http://10.0.0.5:9000/v1/chat/completions",
                       "WAYLAND_DISPLAY": "wayland-0"}
        with patch.dict(os.environ, environment):
            status, options, _ = self.request("/api/options")
        self.assertEqual(status, 200)
        self.assertEqual([game["name"] for game in options["games"]], cli.list_games())
        game = next(game for game in options["games"] if game["name"] == "cyberpunk_2077_en")
        self.assertEqual(game, {"name": "cyberpunk_2077_en", "process_name": "Cyberpunk2077.exe",
                                "instruction": "Progress through the main storyline"})
        self.assertEqual(options["server_url"], "http://10.0.0.5:9000")
        self.assertEqual((options["session"], options["config_error"]), ("wayland", None))

    def test_a_broken_config_is_reported_on_the_page_instead_of_failing(self):
        with patch.object(webui, "read_config", side_effect=ValueError("config.json is not valid JSON")):
            status, options, _ = self.request("/api/options")
        self.assertEqual(status, 200)
        self.assertEqual(options["config_error"], "config.json is not valid JSON")
        self.assertEqual([game["name"] for game in options["games"]], cli.list_games())

    def test_start_and_stop_through_the_page(self):
        status, state, _ = self.request("/api/start", SETTINGS)
        self.assertEqual((status, state["status"], state["game"]), (200, "running", SETTINGS["game"]))
        report = self.started()
        self.assertEqual(report["arguments"], [
            "--game=cyberpunk_2077_en", "--instruction=Progress through the main storyline",
            f"--window-id={0x2A00007}", "--start-delay=3.0", "--max-steps=0", "--monitor-index=1"])
        self.assertEqual(report["server"], "http://127.0.0.1:8000")
        status, reply, _ = self.request("/api/start", SETTINGS)
        self.assertEqual(status, 409)
        self.assertIn("already running", reply["error"])
        seen = self.request("/api/state?after=0")[1]
        self.assertEqual(self.request("/api/stop", {})[0], 200)
        self.wait_until_idle()
        final = self.request(f"/api/state?after={seen['next_line']}")[1]
        self.assertEqual((final["status"], final["exit_code"]), ("idle", 0))
        self.assertEqual(final["lines"][-1], "The client has stopped.")
        self.assertNotIn(seen["lines"][0], final["lines"])  # only lines the page has not seen

    def test_invalid_requests_start_nothing(self):
        status, reply, _ = self.request("/api/start", {**SETTINGS, "instruction": ""})
        self.assertEqual((status, reply["error"]), (400, "Enter an instruction for the model."))
        self.assertEqual(self.request("/api/start", b"{not json")[0], 400)
        self.assertEqual(self.request("/api/start", b"game=x",
                                      headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.request("/api/start", b"x" * (webui.MAX_BODY_BYTES + 1))[0], 413)
        self.assertEqual(self.request("/api/unknown")[0], 404)
        self.assertEqual(self.runner.run, 0)

    def test_server_check_tells_a_lumine_server_from_anything_else(self):
        health = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
        threading.Thread(target=health.serve_forever, daemon=True).start()
        self.addCleanup(health.server_close)
        self.addCleanup(health.shutdown)
        address = f"http://127.0.0.1:{health.server_address[1]}"
        reply = self.request("/api/check-server", {"server_url": address + "/v1/chat/completions"})[1]
        self.assertEqual(reply, {"ok": True, "message": "Server is ready (instant mode)."})
        with patch.object(HealthHandler, "reply", {"status": "ok"}):
            reply = self.request("/api/check-server", {"server_url": address})[1]
        self.assertFalse(reply["ok"])
        self.assertIn("not like a Lumine 2 server", reply["message"])
        health.shutdown()
        health.server_close()
        reply = self.request("/api/check-server", {"server_url": address})[1]
        self.assertFalse(reply["ok"])
        self.assertIn("Is the server started?", reply["message"])
        self.assertEqual(self.request("/api/check-server", {"server_url": "file:///etc/passwd"})[0], 400)

    def test_window_list_leaves_out_the_panel_and_reports_a_missing_x_server(self):
        windows = [{"id": 1, "title": "Game", "wm_class": "game", "pid": 4242, "process": "Game.exe"},
                   {"id": 2, "title": "Panel", "wm_class": "", "pid": os.getpid(), "process": "python"}]
        with patch("lumine2_client.env.linux_desktop.list_windows", return_value=windows):
            self.assertEqual(self.request("/api/windows")[1], {"windows": windows[:1]})
        with patch("lumine2_client.env.linux_desktop.list_windows",
                   side_effect=RuntimeError("No X server is reachable")):
            self.assertEqual(self.request("/api/windows")[1],
                             {"windows": [], "error": "No X server is reachable"})

    def test_closing_the_panel_stops_a_running_client_first(self):
        self.request("/api/start", SETTINGS)
        self.started()
        self.assertEqual(self.request("/api/quit", {})[0], 200)
        self.thread.join(timeout=10)
        self.assertFalse(self.thread.is_alive())
        state = self.runner.snapshot()
        self.assertEqual((state["status"], state["exit_code"]), ("idle", 0))
        self.assertIn("Stopped. Model-controlled keys and mouse buttons released.", state["lines"])
        with self.assertRaises(OSError):
            urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=2)

    def test_a_taken_port_falls_back_to_a_free_one(self):
        with redirect_stdout(io.StringIO()) as output:
            other = webui.open_server(self.port, self.runner)
        self.addCleanup(other.server_close)
        self.assertNotEqual(other.server_address[1], self.port)
        self.assertIn(f"Port {self.port} is in use", output.getvalue())
        self.assertTrue(other.url.startswith(f"http://127.0.0.1:{other.server_address[1]}/?token="))


@unittest.skipUnless(sys.platform.startswith("linux"), "The control panel runs on Linux")
class EntryPointTests(unittest.TestCase):
    def test_gui_script_serves_the_page_until_it_is_told_to_end(self):
        environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), "PYTHONUNBUFFERED": "1"}
        panel = subprocess.Popen([sys.executable, str(ROOT / "gui.py"), "--no-browser", "--port", "0"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 env=environment, cwd=tempfile.gettempdir())
        self.addCleanup(panel.stdout.close)
        self.addCleanup(panel.kill)
        address = panel.stdout.readline().strip()
        self.assertRegex(address, r"^Control panel: http://127\.0\.0\.1:\d+/\?token=[\w-]{20,}$")
        with urllib.request.urlopen(address.removeprefix("Control panel: "), timeout=10) as response:
            self.assertIn("Lumine 2 control panel", response.read().decode())
        panel.send_signal(signal.SIGTERM)  # the desktop session ends, or the terminal closes
        self.assertEqual(panel.wait(timeout=20), 0)
        self.assertIn("Closing the control panel.", panel.stdout.read())


if __name__ == "__main__":
    unittest.main()
