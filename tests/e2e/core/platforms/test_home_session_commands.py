"""Slash commands and the home-session lifecycle (verygoodapps/hermes-dev#9).

With the switch on, a command typed on any surface (the principal's Telegram or Discord DM, or an
app client on ``/api/ws``) acts on the profile's home session through the gateway's shared command
dispatch. ``/new`` from any surface starts a fresh home session and moves the pointer to it;
``/resume`` lists only sessions that have been the home session, and the one picked becomes it.
A short, named list of commands (``/sethome``, ``/voice``, ``/mute``: a chat's own state) stays on
the surface it was typed on.

REAL gateway serving the Telegram and Discord stand-ins plus a ticketed WebSocket client, fake model;
assertions are what each surface was sent, what the model received and what state.db holds.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._home_app import AppClient
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig
from tests.fakes.platforms._standin import wait_until

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}
CONFIG = {
    "home_session": {"enabled": True, "principals": PRINCIPALS},
    # /new asks to confirm on messaging by default; the confirmation is not what is under test.
    "approvals": {"destructive_slash_confirm": False},
}


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory):
    rig = start_home_rig(tmp_path_factory.mktemp("hc"), CONFIG)
    yield rig
    stop_home_rig(rig)


@pytest.fixture(scope="module")
def app(home: HomeRig):
    client = AppClient(home.gw.hermes_home, name="hermes-desktop", kind="desktop")
    yield client
    client.close()



def command(rig: HomeRig, drv: Any, text: str) -> str:
    """Type ``text`` (a slash command) in the principal's DM on *drv*; returns the gateway's reply."""
    before = len(drv.visible(drv.user_id))  # a DM's chat, by its user (the Discord driver maps it)
    drv.dm(text)
    sent: list[str] = []

    def replied() -> bool:
        sent[:] = [v.text for v in drv.visible(drv.user_id)[before:]]
        return bool(sent)
    wait_until(replied, f"a reply to {text!r} on {drv.name}", timeout=C.TURN_TIMEOUT, on_timeout=rig.ctx)
    rig.gw.wait_idle()
    return "\n".join(sent)


def home_pointer(rig: HomeRig) -> str:
    """The session the home key names in the routing index (the home-session pointer)."""
    rows = rig.query("SELECT entry_json FROM gateway_routing WHERE session_key LIKE '%:home'")
    assert len(rows) == 1, rows
    return json.loads(rows[0][0])["session_id"]


def live_home_rows(rig: HomeRig) -> list[str]:
    return [r[0] for r in rig.query(
        "SELECT id FROM sessions WHERE session_key LIKE '%:home' AND ended_at IS NULL")]


def test_new_on_a_dm_starts_a_fresh_home_session_that_every_surface_lands_in(home: HomeRig) -> None:
    home.turn(home.tg, "n1-tg", "the old conversation")
    old, _ = home.session_of("n1-tg")

    reply = command(home, home.tg, "/new")
    home.turn(home.dc, "n1-dc", "after new, from discord")
    home.turn(home.tg, "n1-tg2", "after new, from telegram")

    new, key = home.session_of("n1-dc")
    assert "Session reset" in reply or "New session" in reply, reply
    assert new != old and key.endswith(":home"), (old, new, key)
    assert home.session_of("n1-tg2")[0] == new
    assert home_pointer(home) == new
    assert live_home_rows(home) == [new]
    assert "the old conversation" not in home.seen_by_model("n1-dc")


def _home_sid(app: AppClient) -> str:
    """The session the app opens by default (``session.most_recent``), attached."""
    sid = app.call("session.most_recent")["session_id"]
    assert sid, "the app found no session to open"
    app.call("session.resume", session_id=sid)
    return sid


def app_command(app: AppClient, sid: str, text: str) -> dict:
    """Type ``text`` in the app attached to *sid* (``slash.exec``, as Desktop and Ink send it)."""
    return app.call("slash.exec", session_id=sid, command=text)


def app_turn(rig: HomeRig, app: AppClient, token: str, text: str) -> str:
    """Send ``text [in:token]`` from the app into the session it opens by default; returns its id."""
    aid = f"A-{token}"
    rig.director.script(token, C.answer(aid, f"ack {token}"))
    sid = _home_sid(app)
    app.wait_complete(sid, C.foot(aid), app.submit(sid, f"{text} [in:{token}]", f"in-{token}"))
    rig.gw.wait_idle()
    return sid


def test_new_from_an_app_client_moves_the_home_session_for_every_surface(home: HomeRig, app: AppClient) -> None:
    home.turn(home.tg, "n2-tg", "before the app's new")
    old, _ = home.session_of("n2-tg")

    out = app_command(app, _home_sid(app), "/new")
    home.gw.wait_idle()
    home.turn(home.dc, "n2-dc", "after the app's new")
    later = app_turn(home, app, "n2-app", "the app again")

    new, key = home.session_of("n2-dc")
    assert "Session reset" in out.get("output", "") or "New session" in out.get("output", ""), out
    assert new != old and key.endswith(":home")
    assert later == new and home.session_of("n2-app")[0] == new
    assert home_pointer(home) == new and live_home_rows(home) == [new]


def _title(rig: HomeRig, sid: str) -> str:
    return rig.query("SELECT title FROM sessions WHERE id = ?", (sid,))[0][0]


def test_a_command_typed_on_a_dm_or_an_app_acts_on_the_home_session(home: HomeRig, app: AppClient) -> None:
    home.turn(home.tg, "c1-tg", "a conversation to name")
    sid, _ = home.session_of("c1-tg")

    command(home, home.dc, "/title Named on Discord")
    on_discord = _title(home, sid)
    app_command(app, _home_sid(app), "/title Named in the app")

    assert on_discord == "Named on Discord"
    assert _title(home, sid) == "Named in the app"


def _voice_modes(rig: HomeRig) -> dict:
    path = rig.gw.hermes_home / "gateway_voice_mode.json"
    return json.loads(path.read_text()) if path.exists() else {}


def test_a_surface_only_command_stays_on_the_surface_it_was_typed_on(home: HomeRig, app: AppClient) -> None:
    home.turn(home.tg, "c2-tg", "hello")

    command(home, home.tg, "/voice on")
    on_telegram = _voice_modes(home)
    refused = app.request("slash.exec", session_id=_home_sid(app), command="/voice on")

    assert any(TelegramDriver.user_id in key for key in on_telegram), on_telegram
    assert not any("discord" in key for key in on_telegram), on_telegram
    assert refused.get("error", {}).get("message") == "unsupported_command", refused
    assert "/voice acts on the surface it is typed on" in json.dumps(refused["error"].get("data")), refused
    assert _voice_modes(home) == on_telegram  # the app's /voice set nothing, not even the DM's


def test_resume_lists_only_earlier_home_sessions_and_makes_the_pick_home(home: HomeRig, app: AppClient) -> None:
    home.turn(home.tg, "r1-first", "the first home conversation")
    first, _ = home.session_of("r1-first")
    command(home, home.tg, "/title First home")
    command(home, home.tg, "/new")
    home.turn(home.dc, "r1-second", "the second home conversation")
    second, _ = home.session_of("r1-second")
    # Sessions that never were the home session (``/resume full`` would list them, named or not).
    home.turn(home.tg, "r1-group", "a group conversation", group=True)
    group, _ = home.session_of("r1-group")
    own = app.call("session.create", request_id="r1-own", source="cli")["session_id"]
    home.director.script("r1-own", C.answer("A-r1-own", "ack"))
    app.wait_complete(own, C.foot("A-r1-own"), app.submit(own, "the app's own chat [in:r1-own]", "in-r1-own"))
    app_command(app, own, "/title App talk")
    home.gw.wait_idle()

    listing = command(home, home.dc, "/resume")
    widened = command(home, home.dc, "/resume full")
    refused = command(home, home.tg, f"/resume {group}")
    after_refusal = home_pointer(home)
    command(home, home.tg, f"/resume {first}")

    for shown in (listing, widened):
        assert first in shown and second in shown, shown
        assert group not in shown and own not in shown, shown
    assert "never been the home session" in refused, refused
    assert after_refusal == second
    assert home_pointer(home) == first
    home.turn(home.dc, "r1-dc", "back on the first, from discord")
    home.turn(home.tg, "r1-tg", "and from telegram")
    assert home.session_of("r1-dc")[0] == first and home.session_of("r1-tg")[0] == first
    assert "the first home conversation [in:r1-first]" in home.seen_by_model("r1-dc")
    assert app_turn(home, app, "r1-app", "and from the app") == first
    assert home.session_of("r1-app")[0] == first


def test_an_app_left_on_the_previous_home_session_follows_new_typed_on_a_dm(home: HomeRig, app: AppClient) -> None:
    home.turn(home.tg, "f1-tg", "before the dm's new")
    old = _home_sid(app)
    command(home, home.dc, "/new")

    home.director.script("f1-app", C.answer("A-f1-app", "ack f1-app"))
    since = app.submit(old, "typed in the old view [in:f1-app]", "in-f1-app")
    done = app.wait_for(lambda f: f.get("method") == "event" and (f.get("params") or {}).get("type") == "message.complete"
                        and C.foot("A-f1-app") in json.dumps(f["params"]), "the app's reply", since)
    home.gw.wait_idle()

    landed, _ = home.session_of("f1-app")
    assert landed != old and landed == home_pointer(home), (old, landed)
    assert done["params"]["session_id"] == landed
