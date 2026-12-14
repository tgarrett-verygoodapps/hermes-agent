"""An app client (desktop / webapp / mobile) on the gateway's ticketed ``/api/ws``, for the home-session suite.

The same wire the apps use: a ticket from the gateway's control socket, the ``hermes-gateway-v1``
subprotocol, JSON-RPC requests and pushed ``event`` frames. A reader thread records every frame.
Modeled on ``tests/e2e/core/chaos/test_gateway_ws_drop_mid_turn.py``.
"""

from __future__ import annotations

import json
import socket
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from websockets.sync.client import connect

from gateway.control_socket import resolve_client_socket_path
from tests.waiting import wait_until

TIMEOUT = 90.0


def control(home: Path, verb: str, params: Optional[dict] = None) -> dict:
    path = resolve_client_socket_path(home)
    if path is None:
        raise OSError("control socket absent")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(10)
        peer.connect(str(path))
        peer.sendall(json.dumps({"protocol": 1, "id": 1, "verb": verb, "params": params or {}}).encode() + b"\n")
        with peer.makefile("rb") as stream:
            reply = json.loads(stream.readline())
    assert reply.get("ok"), reply
    return reply["result"]


def _identify(home: Path) -> Optional[dict]:
    try:
        desc = control(home, "identify")
    except (OSError, ValueError, AssertionError):
        return None
    return desc if desc.get("state") == "ready" else None


class AppClient:
    """One ticketed connection to ``/api/ws`` that announced itself as an app (``client.capabilities``)."""

    def __init__(self, hermes_home: Path, *, name: str = "hermes-desktop", kind: str = "desktop") -> None:
        desc = wait_until(lambda: _identify(hermes_home), timeout=TIMEOUT, what="gateway control socket ready")
        grant = control(hermes_home, "session-ticket", {"profile_id": str(hermes_home.resolve()),
                                                        "instance_id": desc["instance_id"], "purpose": "interactive"})
        url = desc["api_origin"].replace("http:", "ws:") + "/api/ws"
        self._ws = connect(url, subprotocols=["hermes-gateway-v1", "hermes-gateway-ticket." + grant["ticket"]],
                           open_timeout=60, max_size=None, ping_interval=None, close_timeout=2)
        self.frames: list[dict] = []
        self._cond = threading.Condition()
        self._next = 0
        self._thread = threading.Thread(target=self._read, name="home-app-ws", daemon=True)
        self._thread.start()
        self.call("client.capabilities", client={"name": name, "kind": kind})

    def _read(self) -> None:
        while True:
            try:
                raw = self._ws.recv()
            except Exception:  # the socket is gone: stop reading
                return
            for line in str(raw).splitlines():
                if line.strip():
                    with self._cond:
                        self.frames.append(json.loads(line))
                        self._cond.notify_all()

    def wait_for(self, pred: Callable[[dict], bool], what: str, since: int = 0) -> dict:
        def first() -> Optional[dict]:
            return next((f for f in self.frames[since:] if pred(f)), None)
        with self._cond:
            frame = self._cond.wait_for(first, timeout=TIMEOUT)
        if frame is None:
            raise AssertionError(f"timed out after {TIMEOUT:.0f}s waiting for {what}")
        return frame

    def request(self, method: str, **params: Any) -> dict:
        """The whole JSON-RPC reply frame (``result`` or ``error``)."""
        self._next += 1
        rid = self._next
        self._ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}))
        return self.wait_for(lambda f: f.get("id") == rid and "method" not in f, f"{method} reply")

    def call(self, method: str, **params: Any) -> dict:
        reply = self.request(method, **params)
        assert "result" in reply, f"{method}: {reply}"
        return reply["result"]

    def submit(self, session_id: str, text: str, input_id: str) -> int:
        """Send a prompt; returns the frame index to wait for its completion from."""
        since = len(self.frames)
        self.call("prompt.submit", session_id=session_id, text=text, input_id=input_id)
        return since

    def wait_complete(self, session_id: str, needle: str, since: int = 0) -> dict:
        """The ``message.complete`` event of *session_id* whose payload holds *needle*."""
        return self.wait_for(
            lambda f: f.get("method") == "event" and (f.get("params") or {}).get("session_id") == session_id
            and f["params"].get("type") == "message.complete" and needle in json.dumps(f["params"]),
            f"message.complete holding {needle!r}", since)

    def close(self) -> None:
        try:
            self._ws.close()
        except OSError:
            pass
