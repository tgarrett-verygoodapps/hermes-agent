"""App clients as surfaces of the home session, one lane across every surface (verygoodapps/hermes-dev#4).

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

from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._helpers import Director
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory):
    rig = start_home_rig(tmp_path_factory.mktemp("ha"), {"home_session": {"enabled": True, "principals": PRINCIPALS}})
    yield rig
    stop_home_rig(rig)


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

