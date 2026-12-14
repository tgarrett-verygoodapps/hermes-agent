"""App clients as surfaces of the home session, one lane across every surface.

With the switch on, the desktop / webapp / mobile apps attach to the profile's home session on the
gateway's ``/api/ws`` like any viewer, and their inputs carry their own source. Every surface (the
principal's Telegram and Discord DMs plus an app client) feeds the home session's one queue: two
inputs never run at once, and the configured busy mode applies whichever surface an input came from.
The system prompt (and the agent built for it) stays byte-identical across surfaces, so the cached
prefix survives every switch; what differs per surface rides the per-turn note on the user message.

REAL gateway serving the Telegram and Discord stand-ins plus a ticketed WebSocket client, fake model;
assertions are what the model received, what each surface was sent and what state.db holds.
"""

from __future__ import annotations

import difflib
from typing import Any

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._home_app import AppClient
from tests.e2e.core.platforms._helpers import Director
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}
TG_SURFACE = f"telegram:{TelegramDriver.user_id}"  # a Telegram DM's chat is the user
APP_SURFACE = "desktop:hermes-desktop"  # the app's announced client kind and name


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory):
    rig = start_home_rig(tmp_path_factory.mktemp("ha"), {"home_session": {"enabled": True, "principals": PRINCIPALS}})
    yield rig
    stop_home_rig(rig)


@pytest.fixture(scope="module")
def app(home: HomeRig):
    client = AppClient(home.gw.hermes_home, name="hermes-desktop", kind="desktop")
    yield client
    client.close()


def _home_sid(app: AppClient) -> str:
    """The session the app opens by default (``session.most_recent``), attached."""
    sid = app.call("session.most_recent")["session_id"]
    assert sid, "the app found no session to open"
    app.call("session.resume", session_id=sid)
    return sid


def _app_turn(rig: HomeRig, app: AppClient, token: str, text: str) -> str:
    """Send ``text [in:token]`` from the app into the session it opens by default and wait for the
    scripted reply on the app's event stream. Returns the session id."""
    aid = f"A-{token}"
    rig.director.script(token, C.answer(aid, f"ack {token}"))
    sid = _home_sid(app)
    since = app.submit(sid, f"{text} [in:{token}]", f"in-{token}")
    app.wait_complete(sid, C.foot(aid), since)
    rig.gw.wait_idle()
    return sid


def _system(rig: HomeRig, token: str) -> str:
    """The system message of the first model request ``token``'s turn made."""
    found = [m for m in rig.director.requests[token][0]["messages"] if m.get("role") == "system"]
    assert len(found) == 1, found
    return found[0]["content"] if isinstance(found[0]["content"], str) else repr(found[0]["content"])


def _last_user(rig: HomeRig, token: str) -> str:
    users = [m for m in rig.director.requests[token][0]["messages"] if m.get("role") == "user"]
    return Director._text(users[-1])


def _same_prefix(rig: HomeRig, first: str, *later: str) -> None:
    """The system prompt and tools[] of each later turn's request are byte-identical to the first's."""
    for token in later:
        a, b = _system(rig, first), _system(rig, token)
        diff = "\n".join(difflib.unified_diff(a.splitlines(), b.splitlines(), first, token, lineterm=""))
        assert a == b, f"the system prompt changed between {first} and {token}:\n{diff}"
        tools_a, tools_b = (rig.director.requests[t][0].get("tools") for t in (first, token))
        assert tools_a == tools_b, f"tools[] changed between {first} and {token}"


def test_the_system_prompt_is_byte_identical_on_every_surface(home: HomeRig) -> None:
    home.turn(home.tg, "sp-tg", "hello from telegram")
    home.turn(home.dc, "sp-dc", "hello from discord")

    _same_prefix(home, "sp-tg", "sp-dc")
    assert "Discord" not in _system(home, "sp-dc")


def test_the_current_surface_is_described_on_the_message_not_the_system_prompt(home: HomeRig) -> None:
    home.turn(home.tg, "sf-tg", "on telegram")
    home.turn(home.dc, "sf-dc", "on discord")
    home.turn(home.dc, "sf-dc2", "still on discord")

    switched = _last_user(home, "sf-dc")
    assert '**Source:** Discord ("DM with' in switched and "**Platform notes:** You are running inside Discord" in switched, switched
    assert "different interface: discord" in switched, switched  # the stock surface-switch note
    assert "**Source:**" not in _last_user(home, "sf-dc2"), "the surface context repeats on the same surface"


def test_an_app_client_opens_the_home_session_by_default(home: HomeRig, app: AppClient) -> None:
    home.turn(home.tg, "op-tg", "hello")
    home_sid, home_key = home.session_of("op-tg")
    # A newer conversation of the app's own: the default is still the home session.
    other = app.call("session.create", request_id="op-other", source="cli")["session_id"]
    home.director.script("op-other", C.answer("A-op-other", "ack"))
    app.wait_complete(other, C.foot("A-op-other"), app.submit(other, "elsewhere [in:op-other]", "in-op-other"))
    home.gw.wait_idle()

    assert home_key.endswith(":home"), home_key
    assert app.call("session.most_recent")["session_id"] == home_sid


def test_an_app_input_is_labelled_with_its_own_source_and_answered_on_the_app(home: HomeRig, app: AppClient) -> None:
    home.turn(home.tg, "lab-tg", "my locker code is 4417")
    sid = _app_turn(home, app, "lab-app", "what was my locker code?")

    assert sid == home.session_of("lab-tg")[0]
    seen = home.seen_by_model("lab-app")
    assert "my locker code is 4417 [in:lab-tg]" in seen, seen  # the Telegram turn is in the app's request
    assert _last_user(home, "lab-app").startswith(f"[from {APP_SURFACE}]"), _last_user(home, "lab-app")
    # Answered on the app only: nothing of it reached the Telegram DM the session first heard from.
    assert not C.copies(home.tg.visible(TelegramDriver.user_id), "A-lab-app"), home.ctx()
    stored = home.query("SELECT display_metadata FROM messages WHERE role='user' AND content LIKE ?", ("%[in:lab-app]%",))
    assert len(stored) == 1 and f'"surface": "{APP_SURFACE}"' in stored[0][0], stored


def test_what_the_app_said_is_visible_on_each_dm_and_the_reverse(home: HomeRig, app: AppClient) -> None:
    _app_turn(home, app, "vis-app", "remember the word heliotrope")
    home.turn(home.tg, "vis-tg", "which word?")
    home.turn(home.dc, "vis-dc", "and the number 31")
    _app_turn(home, app, "vis-app2", "what number?")

    assert f"[from {APP_SURFACE}]\nremember the word heliotrope [in:vis-app]" in home.seen_by_model("vis-tg")
    assert "remember the word heliotrope [in:vis-app]" in home.seen_by_model("vis-dc")
    assert "and the number 31 [in:vis-dc]" in home.seen_by_model("vis-app2")


def test_the_prompt_prefix_survives_telegram_then_discord_then_the_app(home: HomeRig, app: AppClient) -> None:
    """The cached home-session agent is reused across the switches (``align_home_agent`` points it at the new
    surface and re-runs the stored-prompt restore): the system prompt and tools[] stay byte-identical, and
    the switch is told on the message. Without that realignment this test fails."""
    home.turn(home.tg, "pf-tg", "one")
    home.turn(home.dc, "pf-dc", "two")
    _app_turn(home, app, "pf-app", "three")

    _same_prefix(home, "pf-tg", "pf-dc", "pf-app")
    assert "different interface: desktop" in _last_user(home, "pf-app"), _last_user(home, "pf-app")
