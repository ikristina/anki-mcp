"""Minimal AnkiConnect client (https://foosoft.net/projects/anki-connect/)."""

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from mcp.server.mcpserver.exceptions import ToolError
from opentelemetry.trace import SpanKind

from anki_mcp.telemetry import ankiconnect_duration, operation

ANKI_URL = os.environ.get("ANKI_CONNECT_URL", "http://127.0.0.1:8765")
LAUNCH_WAIT = 60  # seconds to wait for AnkiConnect after opening Anki
LAUNCH_COOLDOWN = 120  # don't reopen Anki again within this window if the last attempt didn't bring it up
_launch_lock = threading.Lock()
_last_launch: float | None = None  # monotonic() counts from boot, so 0.0 would mean "just launched" on a fresh machine


class AnkiError(ToolError):
    """Anticipated failure. Subclassing ToolError is what lets the message reach the model;
    any other exception type is reduced to a generic 'Error executing tool' in MCP SDK 2.x."""


class AnkiUnreachable(AnkiError):
    """AnkiConnect didn't answer (not running, stuck on a dialog, timed out). add_notes queues notes on this."""


def autolaunch_enabled() -> bool:
    """Open Anki when it isn't running: macOS, AnkiConnect on this machine, and not turned off."""
    if os.environ.get("ANKI_MCP_AUTOLAUNCH", "1").lower() in ("0", "false", "no", "off"):
        return False
    return sys.platform == "darwin" and urllib.parse.urlparse(ANKI_URL).hostname in ("127.0.0.1", "localhost", "::1")


def _post(action: str, params: dict, timeout: float) -> dict:
    payload = json.dumps({"action": action, "version": 6, "params": params}).encode()
    req = urllib.request.Request(ANKI_URL, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def _launch_anki() -> str | None:
    """Open Anki in the background and wait for AnkiConnect. Returns None when it answers, else why not."""
    global _last_launch
    with _launch_lock:  # concurrent tool calls share one launch
        try:
            _post("version", {}, 2)
            return None  # another call already brought it up
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            pass
        if _last_launch is not None and time.monotonic() - _last_launch < LAUNCH_COOLDOWN:
            return "it was opened moments ago and AnkiConnect still isn't answering"
        _last_launch = time.monotonic()
        app = os.environ.get("ANKI_MCP_ANKI_APP", "Anki")
        try:
            subprocess.run(["open", "-g", "-a", app], capture_output=True, check=True, timeout=15)
        except (subprocess.SubprocessError, OSError) as e:
            return f"`open -a {app}` failed ({getattr(e, 'stderr', b'') or e})"
        deadline = time.monotonic() + LAUNCH_WAIT
        while time.monotonic() < deadline:
            time.sleep(1)
            try:
                _post("version", {}, 2)
                return None
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                continue
        return f"Anki was opened but AnkiConnect didn't answer within {LAUNCH_WAIT}s"


def invoke(action: str, timeout: float = 30, **params):
    with operation(f"ankiconnect {action}", ankiconnect_duration, {"anki.action": action}, SpanKind.CLIENT):
        if os.environ.get("ANKI_BACKEND") == "ankiweb":  # Phase 6: own collection copy, synced with AnkiWeb
            from anki_mcp import headless

            return headless.invoke(action, **params)
        try:
            try:
                body = _post(action, params, timeout)
            except urllib.error.URLError as e:
                if isinstance(e.reason, TimeoutError) or not autolaunch_enabled():
                    raise
                why = _launch_anki()
                if why:
                    raise AnkiUnreachable(
                        f"Cannot reach AnkiConnect at {ANKI_URL}: Anki wasn't running, and {why}. It may be showing "
                        "the profile picker, an update notice or another dialog: ask the user to check the Anki window."
                    ) from e
                body = _post(action, params, timeout)
        except TimeoutError as e:
            raise AnkiUnreachable(
                f"AnkiConnect did not answer '{action}' within {timeout:g}s. Anki is busy or showing a dialog "
                "(AnkiConnect waits for it to close): ask the user to check the Anki window."
            ) from e
        except urllib.error.URLError as e:
            raise AnkiUnreachable(
                f"Cannot reach AnkiConnect at {ANKI_URL} ({e.reason}). "
                "Anki is probably not running: ask the user to open Anki (with the AnkiConnect add-on) and retry."
            ) from e
        if body.get("error"):
            raise AnkiError(f"AnkiConnect error on '{action}': {body['error']}")
        return body["result"]
