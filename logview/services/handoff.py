# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Hand a file list to the LogView that is already running.

Plain-English picture: LogView keeps a tiny note in its data folder -
``instance.json`` - that says "I am on this port, and this is my secret".
When a second LogView starts (``LogView.exe second.log``, or a double-click
through "Open with"), it reads that note and posts the paths to the running
one over the loopback interface (127.0.0.1) with the secret in the request
header.  The running window opens them and comes to the front; the second
process exits quietly.

Why a token: any local program can reach a loopback port.  The random token
(``secrets.token_urlsafe``) is written to a file only the user can read
(``0o600`` on POSIX), and compared in constant time, so another local user or
a web page cannot drive the running window.

Why no system proxy: ``urllib`` normally honours ``HTTP_PROXY``.  On a
corporate PC that proxy would try to reach ``127.0.0.1`` and fail (or worse,
see the token).  The request therefore uses an opener with an empty
``ProxyHandler`` and never leaves the machine.

The module is standard library only: no NiceGUI, no web framework.  The
server side lives in ``logview/ui/app.py``; this side only talks to it.
"""

import hmac
import http.client
import json
import os
import secrets
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

INSTANCE_FILE = "instance.json"
"""Name of the note inside the application data folder."""

HANDOFF_PATH = "/api/internal/handoff"
"""Loopback endpoint of the running LogView."""

DEFAULT_TIMEOUT_S = 2.0
"""Seconds to wait for the running LogView; a stuck app never blocks start-up."""

MAX_PATHS = 500
"""Most paths one hand-off may carry (the same cap as one folder load)."""

MAX_PATH_LENGTH = 4096
"""Longest path accepted from another process."""

MAX_WORKSPACE_LENGTH = 4096
"""Longest Workspace name accepted from another process."""


def generate_token():
    """A fresh, unguessable bearer token for one running LogView."""
    return secrets.token_urlsafe(32)


def verify_token(provided, expected):
    """True when ``provided`` equals ``expected``, compared in constant time.

    Byte strings are used for the comparison so non-ASCII header values cannot
    make ``hmac.compare_digest`` raise.  Empty values never match.
    """
    if not isinstance(provided, str) or not isinstance(expected, str):
        return False

    if not provided or not expected:
        return False

    try:
        return hmac.compare_digest(
            provided.encode("utf-8"), expected.encode("utf-8")
        )
    except (UnicodeError, TypeError):
        return False


def instance_path(app_dir):
    """Path of ``instance.json`` inside ``app_dir``."""
    return Path(app_dir) / INSTANCE_FILE


def write_instance_info(app_dir, port, token, pid=None):
    """Write ``instance.json`` atomically and return its path.

    The file holds ``{"pid", "port", "token"}``.  A temp file in the same
    folder is written first and then renamed, so a reader never sees half a
    file.  On POSIX the file is readable by the user only (``0o600``).
    """
    port = int(port)

    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")

    token = str(token)

    if not token:
        raise ValueError("token must not be empty")

    resolved_pid = os.getpid() if pid is None else int(pid)
    folder = Path(app_dir)
    folder.mkdir(parents=True, exist_ok=True)
    target = instance_path(folder)
    payload = {"pid": resolved_pid, "port": port, "token": token}

    handle, temp_name = tempfile.mkstemp(
        prefix=".instance-", suffix=".tmp", dir=folder
    )

    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(payload, stream)

        if os.name == "posix":
            os.chmod(temp_name, 0o600)

        os.replace(temp_name, target)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise

    return target


def read_instance_info(app_dir):
    """The running instance's ``{"pid", "port", "token"}``, or None.

    None means there is no usable note: the file is missing, is not JSON, is
    not an object, or holds an invalid port or an empty token.
    """
    try:
        raw = instance_path(app_dir).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None

    if not isinstance(data, dict):
        return None

    port = data.get("port")

    if isinstance(port, bool) or not isinstance(port, int):
        return None

    if not 1 <= port <= 65535:
        return None

    token = data.get("token")

    if not isinstance(token, str) or not token.strip():
        return None

    pid = data.get("pid")

    if isinstance(pid, bool) or not isinstance(pid, int):
        pid = None

    return {"pid": pid, "port": port, "token": token}


def remove_instance_info(app_dir):
    """Delete ``instance.json`` on clean shutdown; never raises.

    Returns True when a file was removed.
    """
    try:
        instance_path(app_dir).unlink()
        return True
    except OSError:
        return False


def validate_handoff_payload(payload):
    """Turn an untrusted hand-off body into ``(paths, workspace)``.

    Paths must be non-empty strings without NUL bytes and at most
    ``MAX_PATH_LENGTH`` characters; at most ``MAX_PATHS`` are kept, in order.
    A workspace is an optional string, stripped and capped.  Anything else is
    ignored, so a malformed post can never crash the running app.
    """
    if not isinstance(payload, dict):
        return [], ""

    raw_paths = payload.get("paths", [])
    paths = []

    if isinstance(raw_paths, (list, tuple)):
        for item in raw_paths:
            if len(paths) >= MAX_PATHS:
                break

            if not isinstance(item, str):
                continue

            text = item.strip()

            if not text or "\x00" in text or len(text) > MAX_PATH_LENGTH:
                continue

            paths.append(text)

    raw_workspace = payload.get("workspace", "")
    workspace = raw_workspace.replace("\x00", "") if isinstance(
        raw_workspace, str
    ) else ""
    workspace = workspace.strip()[:MAX_WORKSPACE_LENGTH]

    return paths, workspace


def _loopback_opener():
    """A urllib opener that never consults a system proxy."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def send_handoff(app_dir, paths, workspace="", timeout_s=DEFAULT_TIMEOUT_S):
    """Ask the running LogView to open ``paths``; True when it accepted.

    Returns False (never raises) when there is no instance note, the note is
    stale, the port refuses the connection, the token is wrong, or the answer
    is not HTTP 200 with ``{"ok": true}``.  The caller then falls back to its
    normal "already running" message.
    """
    info = read_instance_info(app_dir)

    if info is None:
        return False

    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]

    try:
        wanted = [str(path) for path in paths]
    except TypeError:
        return False

    body = json.dumps(
        {"paths": wanted, "workspace": str(workspace or ""), "focus": True}
    ).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{info['port']}{HANDOFF_PATH}",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {info['token']}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )

    try:
        with _loopback_opener().open(request, timeout=timeout_s) as response:
            if response.status != 200:
                return False

            answer = json.loads(response.read().decode("utf-8"))
    except (
        OSError,
        ValueError,
        urllib.error.URLError,
        http.client.HTTPException,
    ):
        return False

    return isinstance(answer, dict) and answer.get("ok") is True
