"""Webhook triggers into the home session (verygoodapps/hermes-dev#7, spec #1).

A webhook route opted in through ``home_session.webhook_routes`` no longer gives each delivery a
session of its own: the delivery's input joins the home session's queue with the route as its
source, and never interrupts or steers a turn in progress. Its output follows the trigger rules (the
most recently active surface, else the home channel; nothing on ``[SILENT]``). A route that is not
opted in behaves as before, its ``deliver`` option included.

REAL gateway serving the Telegram and Discord stand-ins plus the webhook listener, fake model;
deliveries are POSTed to the gateway's own webhook entry point (``/webhooks/<route>``, loopback,
``INSECURE_NO_AUTH``). Assertions are what each surface was sent, what the model received, and what
state.db holds.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from typing import Any, Optional

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig
from tests.fakes.fake_llm_provider import Text
from tests.fakes.platforms._standin import wait_until

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}
TG_SURFACE = f"telegram:{TelegramDriver.user_id}"
OPTED_IN = "github"
NOT_OPTED_IN = "alerts"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _route(**extra: Any) -> dict[str, Any]:
    return {"secret": "INSECURE_NO_AUTH", "prompt": "{text}", **extra}


def _config(port: int) -> dict[str, Any]:
    return {
        "home_session": {"enabled": True, "principals": PRINCIPALS, "home_channel": "telegram",
                         "webhook_routes": [OPTED_IN]},
        "display": {"busy_input_mode": "interrupt"},
        "platforms": {"webhook": {"enabled": True, "extra": {
            "host": "127.0.0.1", "port": port,
            "routes": {
                OPTED_IN: _route(),
                # Not opted in: today's behaviour, its deliver option included.
                NOT_OPTED_IN: _route(deliver="telegram",
                                     deliver_extra={"chat_id": TelegramDriver.home_channel}),
            }}}},
    }


class Hooks:
    """The gateway's webhook entry point, from the outside."""

    def __init__(self, port: int) -> None:
        self.base = f"http://127.0.0.1:{port}"

    def up(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.base}/health", timeout=5) as resp:
                return resp.status == 200
        except (OSError, urllib.error.URLError):
            return False

    def post(self, route: str, text: str, delivery_id: Optional[str] = None) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json", "X-GitHub-Event": "push"}
        if delivery_id:
            headers["X-Request-ID"] = delivery_id
        req = urllib.request.Request(f"{self.base}/webhooks/{route}", data=json.dumps({"text": text}).encode(),
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")


@pytest.fixture(scope="module")
def rig(tmp_path_factory: pytest.TempPathFactory):
    port = _free_port()
    home = start_home_rig(tmp_path_factory.mktemp("hook"), _config(port))
    hooks = Hooks(port)
    try:
        wait_until(hooks.up, "webhook listener up", timeout=C.TURN_TIMEOUT, on_timeout=home.ctx)
    except BaseException:
        stop_home_rig(home)
        raise
    yield home, hooks
    stop_home_rig(home)


def _visible(drv: Any, chat_id: str, aid: str) -> bool:
    return any(C.foot(aid) in C.norm(v.text) for v in drv.visible(chat_id))


def _target_of(home: HomeRig, aid: str) -> Any:
    rows = home.query("SELECT display_metadata FROM messages WHERE role='assistant' AND content LIKE ?",
                      (f"%{C.head(aid)}%",))
    assert len(rows) == 1, rows
    return json.loads(rows[0][0] or "{}").get("response_target")


def _home_session(home: HomeRig) -> str:
    rows = home.query("SELECT id FROM sessions WHERE session_key LIKE 'agent:%:home' AND ended_at IS NULL")
    assert len(rows) == 1, rows
    return rows[0][0]


def _user_rows(home: HomeRig, token: str) -> list[tuple]:
    return home.query("SELECT session_id, display_metadata FROM messages WHERE role='user' AND content LIKE ?",
                      (f"%[in:{token}]%",))


def _reached_model(home: HomeRig, token: str) -> None:
    wait_until(lambda: token in home.director.requests, f"{token}: its turn reached the model",
               timeout=C.TURN_TIMEOUT, on_timeout=home.ctx)


def test_an_opted_in_delivery_runs_in_the_home_session_with_the_route_as_its_source(rig) -> None:
    """The delivery sees what the principal said on a DM, is labelled with its route, and its output
    goes to the most recently active surface."""
    home, hooks = rig
    home.turn(home.tg, "wh-handled", "the failing build on main is already fixed")

    aid = "A-wh-push"
    home.director.script("wh-push", C.answer(aid, "nothing to do"))
    status, body = hooks.post(OPTED_IN, "a push to main [in:wh-push]")
    assert status == 202, body
    home.wait_reply(home.tg, TelegramDriver.user_id, aid)
    home.gw.wait_idle()

    seen = home.seen_by_model("wh-push")
    assert "the failing build on main is already fixed" in seen, seen
    assert f"[from trigger webhook:{OPTED_IN}]" in seen, seen
    rows = _user_rows(home, "wh-push")
    assert len(rows) == 1, rows
    assert rows[0][0] == home.session_of("wh-handled")[0] == _home_session(home)
    assert json.loads(rows[0][1] or "{}").get("input_source") == {
        "kind": "trigger", "platform": "webhook", "surface": None, "trigger": f"webhook:{OPTED_IN}"}
    assert _target_of(home, aid) == {"kind": "surface", "platform": "telegram", "surface": TG_SURFACE,
                                     "chosen_by": "policy"}


def test_a_route_not_opted_in_still_gets_a_session_per_delivery_and_its_deliver_target(rig) -> None:
    home, hooks = rig
    aid = "A-wh-alert"
    home.director.script("wh-alert", C.answer(aid, "disk is fine"))
    status, body = hooks.post(NOT_OPTED_IN, "disk usage alert [in:wh-alert]")
    assert status == 202, body
    home.wait_reply(home.tg, TelegramDriver.home_channel, aid)  # the route's own deliver target
    home.gw.wait_idle()

    sid, key = home.query("SELECT s.id, s.session_key FROM messages m JOIN sessions s ON s.id = m.session_id "
                          "WHERE m.role='user' AND m.content LIKE '%[in:wh-alert]%'")[0]
    assert ":home" not in key and "webhook" in key, key
    assert sid != _home_session(home)
    assert "[from trigger" not in home.seen_by_model("wh-alert")
    assert not _visible(home.tg, TelegramDriver.user_id, aid)


def test_an_opted_in_delivery_with_nothing_to_say_sends_nothing_and_records_it(rig) -> None:
    home, hooks = rig
    discord = home.turn(home.dc, "wh-quiet-warm", "hi from discord")
    chats = ((home.tg, TelegramDriver.user_id), (home.tg, TelegramDriver.home_channel), (home.dc, discord.chat_id))
    before = [len(drv.visible(chat)) for drv, chat in chats]
    home.director.script("wh-quiet", Text("[SILENT]"))
    status, body = hooks.post(OPTED_IN, "a routine push [in:wh-quiet]")
    assert status == 202, body
    _reached_model(home, "wh-quiet")
    home.gw.wait_idle()

    assert [len(drv.visible(chat)) for drv, chat in chats] == before, "a silent webhook turn sent something"
    content, metadata = home.query("SELECT content, display_metadata FROM messages WHERE role='assistant' "
                                   "AND session_id=? ORDER BY id DESC LIMIT 1", (_home_session(home),))[0]
    assert "SILENT" in content
    assert json.loads(metadata or "{}").get("response_target") == {
        "kind": "silent", "platform": None, "surface": None, "chosen_by": "policy"}


def test_an_opted_in_delivery_never_interrupts_or_steers_a_turn_in_progress(rig) -> None:
    home, hooks = rig
    home.gate.hold("wh-held")
    home.director.script("wh-held", C.answer("A-wh-held", "done thinking"))
    home.director.script("wh-busy", C.answer("A-wh-busy", "checked"))
    home.gate.peak = 0
    inbound = home.tg.dm("think about this for a while [in:wh-held]")
    home.gate.wait_arrived("wh-held")

    status, body = hooks.post(OPTED_IN, "a push during the turn [in:wh-busy]")
    assert status == 202, body
    assert "wh-busy" not in home.director.requests, "the delivery ran beside the held turn"
    home.gate.release("wh-held")
    home.wait_reply(home.tg, inbound.chat_id, "A-wh-held")
    _reached_model(home, "wh-busy")
    home.gw.wait_idle()

    assert home.gate.peak == 1
    held = [json.dumps(record) for record in home.director.requests["wh-held"]]
    assert not any("wh-busy" in record for record in held), "the delivery steered into the held turn"
    assert not any("Redirected" in v.text or "Steered" in v.text for v in home.tg.visible(inbound.chat_id))


def test_a_provider_retry_of_an_opted_in_delivery_is_queued_once(rig) -> None:
    home, hooks = rig
    home.director.script("wh-retry", C.answer("A-wh-retry", "seen once"))
    first = hooks.post(OPTED_IN, "a release was published [in:wh-retry]", delivery_id="gh-delivery-7")
    _reached_model(home, "wh-retry")
    home.gw.wait_idle()
    again = hooks.post(OPTED_IN, "a release was published [in:wh-retry]", delivery_id="gh-delivery-7")
    home.gw.wait_idle()

    assert first[0] == 202 and first[1].get("status") == "accepted", first
    assert again[0] == 200 and again[1].get("status") == "duplicate", again
    assert len(_user_rows(home, "wh-retry")) == 1
    assert home.director.turns.get("wh-retry") == 1
