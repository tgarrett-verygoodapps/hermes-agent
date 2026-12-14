"""Source and response-target labels in the home session (verygoodapps/hermes-dev#3, spec #1).

Every input that lands in the home session records where it came from, and every response records
where it was sent, as structured data on the stored message. The model request carries a short
label rendered from that data on each message; the stored text stays what was typed and said.
REAL gateway serving the Telegram and Discord stand-ins at once, fake model; assertions are what
the model received and what state.db holds.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._helpers import Director
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}
TG_SURFACE = f"telegram:{TelegramDriver.user_id}"  # a Telegram DM's chat is the user


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory):
    rig = start_home_rig(tmp_path_factory.mktemp("hl"), {"home_session": {"enabled": True, "principals": PRINCIPALS}})
    yield rig
    stop_home_rig(rig)


def _request(rig: HomeRig, token: str) -> list[dict[str, Any]]:
    """The non-system messages of the first model request ``token``'s turn made."""
    return [m for m in rig.director.requests[token][0]["messages"] if m.get("role") != "system"]


def _message(messages: list[dict[str, Any]], role: str, needle: str) -> str:
    found = [Director._text(m) for m in messages if m.get("role") == role and needle in Director._text(m)]
    assert len(found) == 1, f"expected one {role} message holding {needle!r}, got {found}"
    return found[0]


def test_model_sees_where_each_input_came_from_and_where_each_reply_went(home: HomeRig) -> None:
    home.turn(home.tg, "lb-tg", "my locker code is 4417")
    dc_dm = home.turn(home.dc, "lb-dc", "what was my locker code?")

    sent = _request(home, "lb-dc")
    assert _message(sent, "user", "[in:lb-tg]").startswith(f"[from {TG_SURFACE}]"), sent
    assert _message(sent, "assistant", C.head("A-lb-tg")).startswith(f"[sent to {TG_SURFACE}]"), sent
    assert _message(sent, "user", "[in:lb-dc]").startswith(f"[from discord:{dc_dm.chat_id}]"), sent


def test_stored_messages_keep_the_text_as_typed(home: HomeRig) -> None:
    home.turn(home.tg, "st-tg", "the spare key is under the mat")

    users = home.query("SELECT content FROM messages WHERE role='user' AND content LIKE ?", ("%[in:st-tg]%",))
    assert users == [("the spare key is under the mat [in:st-tg]",)], users
    replies = home.query("SELECT content FROM messages WHERE role='assistant' AND content LIKE ?",
                         (f"%{C.head('A-st-tg')}%",))
    assert replies == [(f"{C.head('A-st-tg')} ack st-tg {C.foot('A-st-tg')}",)], replies


def test_a_message_renders_the_same_label_on_every_later_request(home: HomeRig) -> None:
    # Same platform both turns, so the system prompt matches too: the whole earlier request must be
    # the byte-for-byte prefix of the later one (prompt caching), labels included.
    home.turn(home.tg, "pc-1", "first")
    home.turn(home.tg, "pc-2", "second")

    first, second = home.director.requests["pc-1"][0]["messages"], home.director.requests["pc-2"][0]["messages"]
    assert second[:len(first)] == first, f"the earlier request is not a prefix of the later one:\n{first}\n{second}"
    assert Director._text(second[len(first)]).startswith(f"[sent to {TG_SURFACE}]\n{C.head('A-pc-1')}")
    assert Director._text(second[len(first) + 1]).startswith(f"[from {TG_SURFACE}]\nsecond [in:pc-2]")


def test_switch_off_renders_no_labels_and_records_nothing(tmp_path_factory: pytest.TempPathFactory) -> None:
    rig = start_home_rig(tmp_path_factory.mktemp("hloff"),
                         {"home_session": {"enabled": False, "principals": PRINCIPALS}})
    try:
        rig.turn(rig.tg, "off-1", "the parking spot is B12")
        rig.turn(rig.tg, "off-2", "where did I park?")
        sent = _request(rig, "off-2")
        assert _message(sent, "user", "[in:off-1]").startswith("the parking spot is B12"), sent
        assert _message(sent, "assistant", C.head("A-off-1")).startswith(C.head("A-off-1")), sent
        assert _message(sent, "user", "[in:off-2]").startswith("where did I park?"), sent
        recorded = rig.query("SELECT role, display_metadata FROM messages WHERE display_metadata LIKE ? "
                             "OR display_metadata LIKE ?", ("%input_source%", "%response_target%"))
        assert recorded == [], f"the switch is off, yet messages recorded labels: {recorded}"
    finally:
        stop_home_rig(rig)


# Last in the module: it restarts the module's gateway.
def test_labels_still_reach_the_model_after_a_restart(home: HomeRig) -> None:
    home.turn(home.tg, "rs-1", "the wifi password is otter")
    home.gw.stop()
    home.gw.start()
    dc_dm = home.turn(home.dc, "rs-2", "what is the wifi password?")

    sent = _request(home, "rs-2")
    assert _message(sent, "user", "[in:rs-1]").startswith(f"[from {TG_SURFACE}]\n"), sent
    assert _message(sent, "assistant", C.head("A-rs-1")).startswith(f"[sent to {TG_SURFACE}]\n"), sent
    assert _message(sent, "user", "[in:rs-2]").startswith(f"[from discord:{dc_dm.chat_id}]\n"), sent
