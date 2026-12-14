"""One REAL gateway serving the Telegram AND Discord stand-ins, for the home-session suite.

``_suite.rig_fixtures`` binds one platform per gateway; the home session is about one conversation
across platforms, so this rig runs both drivers in one ``hermes gateway run`` child with one fake
model (``Director``). ``config`` is deep-merged over both drivers' gateway config, so a test turns
the home session on with ``{"home_session": {"enabled": True, "principals": {...}}}``.
"""

from __future__ import annotations

import importlib.metadata
import os
import sqlite3
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import hermes_yaml as yaml
import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._helpers import _TOKEN_RE, Director, GatewayUnderTest
from tests.fakes.fake_llm_provider import FakeLLMServer, write_hermes_home
from tests.fakes.platforms._standin import wait_until


class Gate:
    """In front of the ``Director``: holds a token's model requests until the test releases them, and
    records the most model requests the gateway ever had in flight at once (``peak``)."""

    def __init__(self, director: Director) -> None:
        self.director = director
        self._lock = threading.Lock()
        self._in_flight = 0
        self.peak = 0
        self._held: dict[str, threading.Event] = {}
        self.arrived: dict[str, threading.Event] = {}

    def hold(self, token: str) -> None:
        self._held[token], self.arrived[token] = threading.Event(), threading.Event()

    def release(self, token: str) -> None:
        self._held[token].set()

    def release_all(self) -> None:
        """Stop holding anything (a held request whose gateway was stopped answers into a closed socket)."""
        for held in self._held.values():
            held.set()
        self._held.clear()

    def wait_arrived(self, token: str) -> None:
        assert self.arrived[token].wait(C.TURN_TIMEOUT), f"{token}: its turn never reached the model"

    def __call__(self, record: dict) -> Any:
        users = [m for m in record["body"].get("messages", []) if m.get("role") == "user"]
        tokens = _TOKEN_RE.findall(Director._text(users[-1])) if users else []
        token = tokens[-1] if tokens else ""
        with self._lock:
            self._in_flight += 1
            self.peak = max(self.peak, self._in_flight)
        try:
            if token in self._held:
                self.arrived[token].set()
                self._held[token].wait(C.TURN_TIMEOUT)
            return self.director(record)
        finally:
            with self._lock:
                self._in_flight -= 1


@dataclass
class HomeRig:
    gw: GatewayUnderTest
    tg: TelegramDriver
    dc: DiscordDriver
    director: Director
    llm: FakeLLMServer
    gate: Gate = field(default=None)  # type: ignore[assignment]

    def ctx(self) -> str:
        return f"{self.tg.describe()}\n{self.dc.describe()}\n{self.gw.tail(4000)}"

    def wait_reply(self, drv: Any, chat_id: str, aid: str) -> None:
        wait_until(lambda: any(C.foot(aid) in C.norm(v.text) for v in drv.visible(chat_id)),
                     f"reply {aid} visible in {drv.name}:{chat_id}", timeout=C.TURN_TIMEOUT, on_timeout=self.ctx)

    def turn(self, drv: Any, token: str, text: str, *, user_id: Optional[str] = None, group: bool = False) -> Any:
        """Send ``text [in:token]`` (a DM unless ``group``) and wait for the scripted reply."""
        aid = f"A-{token}"
        self.director.script(token, C.answer(aid, f"ack {token}"))
        body = f"{text} [in:{token}]"
        inbound = drv.group(body, mention=True) if group else drv.dm(body, user_id=user_id)
        self.wait_reply(drv, inbound.chat_id, aid)
        self.gw.wait_idle()
        return inbound

    def seen_by_model(self, token: str) -> str:
        """Every non-system message text of the first model request ``token``'s turn made."""
        return "\n".join(Director._text(m) for m in self.director.requests[token][0]["messages"]
                         if m.get("role") != "system")

    def query(self, sql: str, args: tuple = (), db: Optional[Path] = None) -> list[tuple]:
        conn = sqlite3.connect(f"file:{db or self.gw.db_path}?mode=ro", uri=True, timeout=30)
        try:
            return list(conn.execute(sql, args))
        finally:
            conn.close()

    def session_of(self, token: str, db: Optional[Path] = None) -> tuple[str, str]:
        """``(session_id, session_key)`` of the session holding ``token``'s user row."""
        rows = self.query(
            "SELECT s.id, s.session_key FROM messages m JOIN sessions s ON s.id = m.session_id "
            "WHERE m.role='user' AND m.content LIKE ?", (f"%[in:{token}]%",), db)
        assert len(rows) == 1, f"{token}: expected one user row, got {rows}\n{self.ctx()}"
        return rows[0]


def _require_sdks() -> None:
    for sdk in ("python-telegram-bot", "discord.py"):
        try:
            importlib.metadata.version(sdk)
        except importlib.metadata.PackageNotFoundError:
            pytest.fail(f"{sdk} is not installed for {sys.executable}: the test environment lacks the "
                        "`messaging` extra", pytrace=False)


def start_home_rig(root: Path, config: dict[str, Any], *,
                   profiles: Optional[dict[str, dict[str, Any]]] = None) -> HomeRig:
    """Start both stand-ins, the fake model and one gateway serving both. ``profiles`` maps a
    secondary profile name to its own config (merged over a home pointed at the same fake model)."""
    _require_sdks()
    tg, dc = TelegramDriver(), DiscordDriver()
    tg.start()
    dc.start()
    director = Director()
    gate = Gate(director)
    llm = FakeLLMServer(gate)
    llm.start()
    cfg = C.merge(C.merge(tg.gateway_config(), dc.gateway_config()), config)
    gw = GatewayUnderTest(root, llm_base_url=llm.base_url, config=cfg,
                          env={**tg.gateway_env(), **dc.gateway_env()},
                          ready=lambda: tg.connected() and dc.connected())
    for name, profile_cfg in (profiles or {}).items():
        cfg_path = write_hermes_home(gw.hermes_home / "profiles" / name, llm.base_url) / "config.yaml"
        merged = C.merge(yaml.safe_load(cfg_path.read_text()), profile_cfg)
        cfg_path.write_text(yaml.safe_dump(merged, sort_keys=False), encoding="utf-8")
    rig = HomeRig(gw=gw, tg=tg, dc=dc, director=director, llm=llm, gate=gate)
    try:
        gw.start()
    except BaseException:
        stop_home_rig(rig)
        raise
    return rig


def stop_home_rig(rig: HomeRig) -> None:
    rig.gw.stop()
    for pid in rig.gw.pids:
        try:
            os.kill(pid, 9)
        except (ProcessLookupError, PermissionError):
            pass
    rig.llm.stop()
    rig.tg.stop()
    rig.dc.stop()
