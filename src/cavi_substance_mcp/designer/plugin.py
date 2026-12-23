"""Designer plugin that serves graph requests on loopback.

Adobe loads this through initializeSDPlugin(). The host talks to 127.0.0.1 only.
"""

import json
import math
import os
import secrets
import tempfile
import threading
import time
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .bridge import PROTOCOL, state_path, take_request
from .graph_native import run

_SERVER = None
_THREAD = None
_MAIN = None


def _qt():
    try:
        from PySide6 import QtCore
        return QtCore
    except ImportError:
        from PySide2 import QtCore
        return QtCore


class _MainThread:
    def __init__(self):
        qt = _qt()
        self._qt = qt
        app = qt.QCoreApplication.instance()
        if app is None:
            raise RuntimeError("Designer Qt application is not running")
        self._invoker = _Invoker()
        self._invoker.moveToThread(app.thread())

    def call(self, request, deadline):
        _check_deadline(deadline)
        if self._qt.QThread.currentThread() is self._invoker.thread():
            return _run_live(request, deadline)
        box = {"done": threading.Event()}
        self._invoker.submitted.emit((request, deadline, box))
        if not box["done"].wait(timeout=max(0, deadline - time.monotonic())):
            raise TimeoutError("Designer live plugin timed out")
        if "error" in box:
            raise box["error"]
        return box["result"]


def _check_deadline(deadline):
    if time.monotonic() >= deadline:
        raise TimeoutError("Designer live graph request expired before it started")


def _run_live(request, deadline):
    if request["action"] not in ("create", "edit"):
        return run(request)
    output = Path(request["output"])
    # The client can time out and remove its result directory during a native save.
    # Keep the SDK's writes in a sibling directory owned by this call until it finishes.
    with tempfile.TemporaryDirectory(
        prefix=".cavi-designer-save-", dir=output.parent.parent
    ) as tmp:
        staged = Path(tmp) / output.name
        result = run({**request, "output": str(staged)})
        if time.monotonic() >= deadline:
            raise TimeoutError("Designer live graph request expired while authoring")
        staged.replace(output)
        return result


def _invoker_class():
    qt = _qt()

    class Invoker(qt.QObject):
        submitted = qt.Signal(object)

        def __init__(self):
            super().__init__()
            self.submitted.connect(self._run, qt.Qt.QueuedConnection)

        def _run(self, payload):
            request, deadline, box = payload
            try:
                _check_deadline(deadline)
                box["result"] = _run_live(request, deadline)
            except BaseException as exc:  # noqa: BLE001 -- envelope boundary
                box["error"] = exc
            box["done"].set()

    return Invoker


_Invoker = None


def _write_state(port, token):
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        staged = Path(directory) / path.name
        staged.write_text(json.dumps({"port": port, "token": token}), encoding="utf-8")
        staged.chmod(0o600)
        staged.replace(path)


def _clear_state():
    path = state_path()
    if path.is_file():
        path.unlink()


class Handler(BaseHTTPRequestHandler):
    token = ""

    def log_message(self, *_args):
        return

    def _authorized(self):
        header = self.headers.get("Authorization", "")
        return header == f"Bearer {self.token}"

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._authorized():
            self._send(401, {"ok": False, "error": "RuntimeError: unauthorized"})
            return
        if self.path != "/health":
            self._send(404, {"ok": False, "error": "RuntimeError: not found"})
            return
        self._send(200, {"ok": True, "protocol": PROTOCOL})

    def do_POST(self):
        if not self._authorized():
            self._send(401, {"ok": False, "error": "RuntimeError: unauthorized"})
            return
        if self.path != "/run":
            self._send(404, {"ok": False, "error": "RuntimeError: not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 128:
                raise ValueError("Designer bridge request body is invalid")
            message = json.loads(self.rfile.read(length).decode())
            if not isinstance(message, dict) or message.keys() != {"id"}:
                raise ValueError("Designer bridge accepts a request ID")
            payload = take_request(message["id"])
            deadline = payload.get("deadline")
            if type(deadline) not in (int, float) or not math.isfinite(deadline):
                raise ValueError("request must include a finite deadline")
            result = _MAIN.call(payload["request"], deadline)
            reply = {"ok": True, "result": result}
        except Exception as exc:  # noqa: BLE001 -- envelope boundary
            reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        # A client can time out before the plugin sends its reply.
        with suppress(BrokenPipeError, ConnectionResetError):
            self._send(200, reply)


def start():
    global _SERVER, _THREAD, _MAIN
    if _SERVER is not None:
        return
    global _Invoker
    if _Invoker is None:
        _Invoker = _invoker_class()
    _MAIN = _MainThread()
    token = secrets.token_hex(16)
    Handler.token = token
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    _write_state(server.server_address[1], token)
    thread = threading.Thread(target=server.serve_forever, name="cavi-designer-bridge",
                              daemon=True)
    thread.start()
    _SERVER, _THREAD = server, thread


def stop():
    global _SERVER, _THREAD, _MAIN
    if _SERVER is not None:
        _SERVER.shutdown()
        _SERVER.server_close()
    _clear_state()
    _SERVER = _THREAD = _MAIN = None


def initializeSDPlugin():
    start()


def uninitializeSDPlugin():
    stop()


def plugin_source(package_root: Path) -> str:
    return (
        "import sys\n"
        f"sys.path.insert(0, {str(package_root)!r})\n"
        "from cavi_substance_mcp.designer.plugin import "
        "initializeSDPlugin, uninitializeSDPlugin\n"
    )


def default_plugin_dir() -> Path:
    override = os.environ.get("CAVI_DESIGNER_PLUGIN_DIR")
    if override:
        return Path(override).expanduser()
    return (Path.home() / "Documents" / "Adobe" / "Adobe Substance 3D Designer"
            / "python" / "sduserplugins")
