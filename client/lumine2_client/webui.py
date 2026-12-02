"""Local control panel: choose the game and its window in a browser, then start and stop the client.

The panel is a page served on 127.0.0.1. It runs the command-line client as a
child process, so a run started here behaves like one started in a terminal,
and Stop sends the same interrupt as Ctrl+C.

A run hands keyboard and mouse to the model and sends the screen to the model
server. Every request therefore needs the session token from the page address,
and requests that name another host or origin are refused, so that neither
another local user nor a website open in the same browser can start one.
"""

import argparse
from collections import deque
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit
import webbrowser

from lumine2_client.cli import list_games
from lumine2_client.config import read_config
from lumine2_client.paths import CLIENT_ROOT

DEFAULT_PORT = 8765
PAGE_PATH = Path(__file__).with_name("webui.html")
LOG_LINES = 1000
MAX_BODY_BYTES = 64 * 1024
INTERRUPT_GRACE_SECONDS = 10  # for the client to release its inputs after the interrupt
TERMINATE_GRACE_SECONDS = 5
SERVER_CHECK_SECONDS = 3


class PanelError(Exception):
    """A request the panel refuses; the message is shown to the operator."""

    def __init__(self, message, status=HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


class ClientRunner:
    """Runs one client process at a time and keeps the tail of its output."""

    def __init__(self, command=None, cwd=None, *, interrupt_grace=INTERRUPT_GRACE_SECONDS,
                 terminate_grace=TERMINATE_GRACE_SECONDS):
        self._command = list(command or (sys.executable, "-u", "-m", "lumine2_client"))
        self._cwd = cwd or CLIENT_ROOT
        self._interrupt_grace, self._terminate_grace = interrupt_grace, terminate_grace
        self._lock = threading.Lock()
        self._lines = deque(maxlen=LOG_LINES)  # (index, text)
        self._next_line = 0
        self._process = None
        self._reader = None
        self._stopping = False
        self.run = 0  # counts started runs, so the page can tell them apart
        self.game = None
        self.exit_code = None

    def start(self, arguments, environment, game):
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                raise PanelError("The client is already running; stop it first.",
                                 HTTPStatus.CONFLICT)
            # A session of its own: Ctrl+C in the panel's terminal must reach the
            # client once, through stop(), and not a second time during its cleanup.
            process = subprocess.Popen(
                [*self._command, *arguments], cwd=self._cwd,
                env={**os.environ, **environment, "PYTHONUNBUFFERED": "1"},
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                encoding="utf-8", errors="replace", start_new_session=True)
            self._process, self._stopping = process, False
            self.run += 1
            self.game, self.exit_code = game, None
            self._lines.clear()
            self._reader = threading.Thread(target=self._read, args=(process,),
                                            name="client-output", daemon=True)
            self._reader.start()

    def _append(self, text):
        self._lines.append((self._next_line, text))
        self._next_line += 1

    def _read(self, process):
        for line in process.stdout:
            with self._lock:
                self._append(line.rstrip("\r\n"))
        process.stdout.close()
        code = process.wait()
        with self._lock:
            if self._process is process:  # not already replaced by a newer run
                self.exit_code = code
                self._append("The client has stopped." if code == 0 else
                             f"The client ended with an error (exit code {code}).")

    def stop(self):
        """Interrupt the client like Ctrl+C; force it only if it does not exit."""
        with self._lock:
            process = self._process
            if process is None or process.poll() is not None or self._stopping:
                return
            self._stopping = True
            process.send_signal(signal.SIGINT)
        threading.Thread(target=self._force_stop, args=(process,), daemon=True).start()

    def _force_stop(self, process):
        # The kernel releases every key of the virtual input device when the
        # process ends, so a forced stop cannot leave keys held either.
        for grace, force in ((self._interrupt_grace, process.terminate),
                             (self._terminate_grace, process.kill)):
            try:
                process.wait(timeout=grace)
                return
            except subprocess.TimeoutExpired:
                force()

    def status(self):
        process = self._process
        if process is None or process.poll() is not None:
            return "idle"
        return "stopping" if self._stopping else "running"

    def snapshot(self, after=0):
        """Status plus the output lines numbered `after` or later."""
        with self._lock:
            lines = [text for index, text in self._lines if index >= after]
            return {"status": self.status(), "run": self.run, "game": self.game,
                    "exit_code": self.exit_code, "lines": lines, "next_line": self._next_line}

    def close(self):
        self.stop()
        process, reader = self._process, self._reader
        if process is not None:
            try:
                process.wait(timeout=self._interrupt_grace + self._terminate_grace + 5)
            except subprocess.TimeoutExpired:
                process.kill()
        if reader is not None:
            reader.join(timeout=2)


def default_server_url():
    """The model server address the client itself would use (environment, then .env)."""
    from lumine2_client.model import client

    client._load_dotenv()
    return client._resolve_api_url().removesuffix("/v1/chat/completions")


def check_server_url(url):
    if not isinstance(url, str):
        raise PanelError("Enter the model server address.")
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise PanelError("The model server address must start with http:// or https://")
    return url


def health_url(server_url):
    url = server_url.rstrip("/")
    for suffix in ("/chat/completions", "/v1"):
        url = url.removesuffix(suffix)
    return url + "/health"


def check_server(server_url):
    """Ask the model server for its mode; return (reachable, message)."""
    address = health_url(check_server_url(server_url))
    try:
        with urllib.request.urlopen(address, timeout=SERVER_CHECK_SECONDS) as response:
            health = json.loads(response.read(MAX_BODY_BYTES))
    except (OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or exc
        return False, f"No answer from {address}: {reason}. Is the server started?"
    if not isinstance(health, dict) or not isinstance(health.get("reasoning"), bool):
        return False, f"{address} answered, but not like a Lumine 2 server."
    return True, f"Server is ready ({'reasoning' if health['reasoning'] else 'instant'} mode)."


def read_options():
    """Everything the page needs to fill its form."""
    games = list_games()
    config, config_error = {"games": {}}, None
    try:
        config = read_config(None, games)
    except ValueError as exc:
        config_error = str(exc)
    entries = []
    for game in games:
        settings = config["games"].get(game, {})
        entries.append({"name": game,
                        "instruction": settings.get("instruction",
                                                    config.get("default_instruction", "")),
                        "process_name": settings.get("process_name", "")})
    wayland = bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE") == "wayland"
    return {"games": entries, "config_error": config_error, "server_url": default_server_url(),
            "session": "wayland" if wayland else "x11"}


def list_windows():
    from lumine2_client.env import linux_desktop

    own = os.getpid()
    return [window for window in linux_desktop.list_windows() if window["pid"] != own]


def _number(settings, name, kind, low, high, label):
    value = settings.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PanelError(f"{label} must be a number.")
    if kind is int and value != int(value):
        raise PanelError(f"{label} must be a whole number.")
    if not math.isfinite(value) or not low <= value <= high:
        raise PanelError(f"{label} must be between {low} and {high}.")
    return kind(value)


def client_arguments(settings, games):
    """Translate the page's settings into (arguments, environment) for the client.

    Values are joined to their option with '=', so text that starts with a
    dash cannot be read as another option.
    """
    if not isinstance(settings, dict):
        raise PanelError("Expected a JSON object with the run settings.")
    game = settings.get("game")
    if game not in games:
        raise PanelError("Choose a game from the list.")
    instruction = settings.get("instruction")
    if not isinstance(instruction, str) or not instruction.strip():
        raise PanelError("Enter an instruction for the model.")
    arguments = [f"--game={game}", f"--instruction={instruction.strip()}"]

    target = settings.get("target")
    if target == "window":
        window = settings.get("window_id")
        if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
            raise PanelError("Choose the game window from the list.")
        arguments.append(f"--window-id={window}")
    elif target == "process":
        process_name = settings.get("process_name")
        if not isinstance(process_name, str) or not process_name.strip():
            raise PanelError("Enter the name of the game's executable.")
        arguments.append(f"--process-name={process_name.strip()}")
    elif target == "manual":
        arguments.append("--manual-focus")
    else:
        raise PanelError("Choose how the game window is found.")

    arguments += [
        f"--start-delay={_number(settings, 'start_delay', float, 0, 600, 'The start delay')}",
        f"--max-steps={_number(settings, 'max_steps', int, 0, 10_000_000, 'The step limit')}",
        f"--monitor-index={_number(settings, 'monitor_index', int, 1, 16, 'The monitor number')}",
    ]
    return arguments, {"MODEL_API_URL": check_server_url(settings.get("server_url"))}


class PanelServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port, runner):
        super().__init__(("127.0.0.1", port), PanelHandler)
        self.runner = runner
        self.token = secrets.token_urlsafe(24)
        port = self.server_address[1]
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.url = f"http://127.0.0.1:{port}/?token={self.token}"


class PanelHandler(BaseHTTPRequestHandler):
    server_version = "Lumine2Panel"

    def log_message(self, *arguments):
        """Requests are not logged: the page polls once a second."""

    def do_GET(self):
        self._handle({"/": self._page, "/api/options": self._options, "/api/state": self._state,
                      "/api/windows": self._windows})

    def do_POST(self):
        self._handle({"/api/start": self._start, "/api/stop": self._stop,
                      "/api/check-server": self._check_server, "/api/quit": self._quit})

    def _handle(self, routes):
        url = urlsplit(self.path)
        self.query = parse_qs(url.query)
        try:
            self._authorize(url.path)
            route = routes.get(url.path)
            if route is None:
                raise PanelError("Not found.", HTTPStatus.NOT_FOUND)
            route()
        except PanelError as exc:
            self._send_json({"error": str(exc)}, exc.status)
        except Exception as exc:  # report instead of dropping the connection
            self._send_json({"error": f"{type(exc).__name__}: {exc}"},
                            HTTPStatus.INTERNAL_SERVER_ERROR)

    def _authorize(self, path):
        # A page of another website can make this browser send requests here.
        # It cannot set the Host or Origin headers, and it cannot read the token.
        if self.headers.get("Host") not in self.server.hosts:
            raise PanelError("This address is not the control panel's.", HTTPStatus.FORBIDDEN)
        origin = self.headers.get("Origin")
        if origin is not None and origin.removeprefix("http://") not in self.server.hosts:
            raise PanelError("Requests from other sites are refused.", HTTPStatus.FORBIDDEN)
        token = self.query.get("token", [""])[0] if path == "/" else self.headers.get("X-Lumine-Token", "")
        if not hmac.compare_digest(token.encode(), self.server.token.encode()):
            raise PanelError("Open the control panel with the address printed in its terminal; "
                             "it carries this session's access token.", HTTPStatus.FORBIDDEN)

    def _body(self):
        if self.headers.get_content_type() != "application/json":
            raise PanelError("Expected a JSON request.", HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise PanelError("Expected a JSON request.") from None
        if not 0 <= length <= MAX_BODY_BYTES:
            raise PanelError("The request is too large.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            raise PanelError("Expected a JSON request.") from None

    def _send(self, body, content_type, status=HTTPStatus.OK, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload, status=HTTPStatus.OK):
        self._send(json.dumps(payload).encode(), "application/json", status)

    def _page(self):
        # The page is one file with inline style and script, and loads nothing else.
        policy = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                  "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
                  "frame-ancestors 'none'")
        self._send(PAGE_PATH.read_bytes(), "text/html; charset=utf-8",
                   headers=[("Content-Security-Policy", policy)])

    def _options(self):
        self._send_json(read_options())

    def _state(self):
        try:
            after = max(0, int(self.query.get("after", ["0"])[0]))
        except ValueError:
            after = 0
        self._send_json(self.server.runner.snapshot(after))

    def _windows(self):
        try:
            self._send_json({"windows": list_windows()})
        except RuntimeError as exc:
            self._send_json({"windows": [], "error": str(exc)})

    def _start(self):
        settings = self._body()
        arguments, environment = client_arguments(settings, list_games())
        self.server.runner.start(arguments, environment, settings["game"])
        self._send_json(self.server.runner.snapshot())

    def _stop(self):
        self.server.runner.stop()
        self._send_json(self.server.runner.snapshot())

    def _check_server(self):
        reachable, message = check_server(self._body().get("server_url"))
        self._send_json({"ok": reachable, "message": message})

    def _quit(self):
        self._send_json({})
        # shutdown() waits for serve_forever(), which is waiting for this request.
        threading.Thread(target=self.server.shutdown, daemon=True).start()


def open_server(port, runner):
    try:
        return PanelServer(port, runner)
    except OSError:
        if not port:
            raise
        print(f"Port {port} is in use; using another free port.", flush=True)
        return PanelServer(0, runner)


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Open the Lumine 2 control panel: choose the game and its window in a "
                    "browser, then start and stop the client. Press Ctrl+C to close the panel.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help="Local port (default: %(default)s; 0 picks a free one)")
    parser.add_argument("--no-browser", action="store_true",
                        help="Print the panel address without opening a browser")
    args = parser.parse_args(argv)
    if not sys.platform.startswith("linux"):
        parser.exit(1, "The control panel runs on Linux only for now; on Windows, start the "
                       "client with run.py.\n")
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")

    runner = ClientRunner()
    server = open_server(args.port, runner)
    # Closing the terminal or ending the session must stop a running client too.
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, _interrupt)
    print(f"Control panel: {server.url}", flush=True)
    print("Press Ctrl+C here to close the panel; a running client is stopped first.", flush=True)
    serve(server, open_browser=not args.no_browser)


def serve(server, *, open_browser=False):
    """Answer requests until Ctrl+C or the page's close button, then stop the client."""
    try:
        if open_browser:
            webbrowser.open(server.url)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        print("Closing the control panel.", flush=True)
        server.runner.close()
        server.server_close()


if __name__ == "__main__":
    main()
