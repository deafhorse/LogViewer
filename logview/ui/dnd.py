# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Native drag-and-drop of files and folders from the desktop (window mode).

pywebview 6.2 receives the real paths of dropped items from the operating
system (``pywebviewFullPath``).  NiceGUI's native mode already bridges the DOM
``drop`` event from its window process and sends::

    NativeEventArguments(type="drop", args={"files": ["C:/logs/a.log", ...]})

This helper attaches one handler to that bridge and turns the paths into an
``Event("open_paths", paths=...)`` in the normal event hub, so the page opens
them through its usual checks - no file content is ever uploaded.

It is deliberately small and defensive:

* browser-tab mode has no native window -> it does nothing;
* an older pywebview without ``pywebviewFullPath`` sends empty strings ->
  they are dropped (never guesses a path, never falls back to a 1 GB HTTP
  upload);
* any error while attaching -> it does nothing and the app keeps working.

The spike gate is the full-path value itself: only a runtime that sends real
local paths gets usable events.  A direct pywebview window (``window=`` test
seam) is supported too, through its DOM drop event.
"""

import threading

from nicegui import app

from logview.services.events import Event

MAX_DROPPED_PATHS = 500
"""Most paths one drop may carry (the same cap as a handed-over file list)."""

_LOCK = threading.Lock()
_ATTACHED = set()
"""Identity of the native window (or "nicegui-native") already listening."""


def _clean_paths(items):
    """Keep non-empty local paths, at most MAX_DROPPED_PATHS, never raise."""
    if not isinstance(items, (list, tuple)):
        return []

    paths = []

    for item in items:
        if len(paths) >= MAX_DROPPED_PATHS:
            break

        if not isinstance(item, str):
            continue

        path = item.strip()

        if path and "\x00" not in path:
            paths.append(path)

    return paths


def paths_from_drop(event):
    """The real local paths in a drop event, in order.  Never raises.

    Two shapes are understood: NiceGUI's native bridge
    (``{"type": "drop", "args": {"files": [...]}}`` or an object with an
    ``args`` dict) and a direct pywebview DOM event with ``pywebviewFullPath``
    on each file.  Items without a full path are ignored.
    """
    data = event if isinstance(event, dict) else getattr(event, "args", None)

    if not isinstance(data, dict):
        return []

    # NiceGUI native bridge: already a list of full paths ("" if unavailable).
    files = data.get("files")

    if isinstance(files, list):
        return _clean_paths(files)

    # Direct pywebview DOM event.
    try:
        dom_files = data.get("dataTransfer", {}).get("files", [])
    except AttributeError:
        return []

    if not isinstance(dom_files, list):
        return []

    paths = [item.get("pywebviewFullPath") for item in dom_files if isinstance(item, dict)]

    return _clean_paths(paths)


def handle_drop(event, hub):
    """Forward the paths of one drop to the page; returns how many were sent."""
    paths = paths_from_drop(event)

    if paths:
        hub.put(Event("open_paths", paths=tuple(paths)))

    return len(paths)


def _attach_window_dom(window, hub):
    """Attach a listener to a real pywebview window; True when it is in place."""
    try:
        target = getattr(window.dom, "document", None) or window.dom.body
        target.on("drop", lambda event: handle_drop(event, hub))
        return True
    except Exception:
        return False


def _attach_native_bridge(hub):
    """Attach to NiceGUI's native drop bridge; True when it is in place."""
    try:
        native = app.native

        if getattr(native, "main_window", None) is None:
            return False  # browser-tab mode: there is no desktop window

        native.on("drop", lambda event: handle_drop(event, hub))
        return True
    except Exception:
        return False


def attach_native_drop(hub, window=None):
    """Attach the native drop listener once; True when it is in place.

    ``window`` is a test seam for a real pywebview window.  Without one the
    NiceGUI native bridge is used; in browser-tab mode there is no window and
    the call simply returns False.
    """
    if window is not None:
        key = id(window)
    else:
        key = "nicegui-native"

    with _LOCK:
        if key in _ATTACHED:
            return False

        if window is None:
            # Check before claiming the key, so a later tab/page can retry
            # after the window has been created.
            try:
                if getattr(app.native, "main_window", None) is None:
                    return False
            except Exception:
                return False

        _ATTACHED.add(key)

    if window is None:
        attached = _attach_native_bridge(hub)
    else:
        attached = _attach_window_dom(window, hub)

    if not attached:
        with _LOCK:
            _ATTACHED.discard(key)

    return attached
