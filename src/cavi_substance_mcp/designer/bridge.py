"""Loopback client for the Designer live plugin."""

import json
import os
import stat
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

STATE_NAME = "designer-bridge.json"
TIMEOUT = 5.0
PROTOCOL = 2


def state_path() -> Path:
    override = os.environ.get("CAVI_DESIGNER_BRIDGE_STATE")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path.home() / ".local/share"
    return base / "cavi-substance-mcp" / STATE_NAME


def load_state():
    path = state_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    port, token = data.get("port"), data.get("token")
    if type(port) is not int or not 1 <= port <= 65535 or not isinstance(token, str) or not token:
        return None
    return {"port": port, "token": token}


def request_directory():
    folder = state_path().with_suffix(".requests")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or (
        hasattr(os, "getuid") and (info.st_uid != os.getuid() or info.st_mode & 0o077)
    ):
        raise RuntimeError("Designer bridge requests require an owner-only directory")
    return folder


def take_request(request_id):
    """Consume a request the host staged in the private directory."""
    if not isinstance(request_id, str) or len(request_id) != 32:
        raise ValueError("Invalid Designer bridge request ID")
    name = f"{request_id}.json"
    for candidate in request_directory().iterdir():
        if candidate.name == name and stat.S_ISREG(candidate.lstat().st_mode):
            payload = json.loads(candidate.read_text(encoding="utf-8"))
            candidate.unlink()
            return payload
    raise ValueError("Designer bridge request is missing or already consumed")


def available() -> bool:
    state = load_state()
    if state is None:
        return False
    try:
        reply = _request(state, "GET", "/health", None, TIMEOUT)
    except (OSError, TimeoutError, ValueError, urllib.error.URLError):
        return False
    return reply.get("ok") is True and reply.get("protocol") == PROTOCOL


def call(request: dict, timeout_seconds: float) -> dict:
    state = load_state()
    if state is None:
        raise RuntimeError("Designer live plugin is not reachable")
    # The client and plugin share the system monotonic clock on this host.
    deadline = time.monotonic() + timeout_seconds
    request_id = uuid.uuid4().hex
    path = request_directory() / f"{request_id}.json"
    stream = path.open("x", encoding="utf-8")
    try:
        with stream:
            json.dump({"deadline": deadline, "request": request}, stream)
        reply = _request(state, "POST", "/run", {"id": request_id}, timeout_seconds)
    finally:
        path.unlink(missing_ok=True)
    if not reply.get("ok"):
        error = str(reply.get("error") or "Designer live plugin failed")
        kind, _, message = error.partition(": ")
        mapped = {"ValueError": ValueError, "FileExistsError": FileExistsError,
                  "TypeError": TypeError, "TimeoutError": TimeoutError}.get(kind, RuntimeError)
        raise mapped(message or error)
    result = reply.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("Designer live plugin returned no result")
    return result


def _request(state, method, path, payload, timeout):
    body = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{state['port']}{path}",
        data=body,
        method=method,
        headers={"Authorization": f"Bearer {state['token']}",
                 "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            data = json.loads(raw.decode())
        except ValueError as err:
            raise RuntimeError(f"Designer live plugin HTTP {exc.code}") from err
        if isinstance(data, dict):
            return data
        raise RuntimeError(f"Designer live plugin HTTP {exc.code}") from exc
    data = json.loads(raw.decode())
    if not isinstance(data, dict):
        raise RuntimeError("Designer live plugin returned a non-object")
    return data
