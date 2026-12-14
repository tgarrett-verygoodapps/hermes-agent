"""Home session tracer bullet (NousResearch/hermes-agent#4335): with ``home_session.enabled``, a
DM from the principal on any messaging platform runs its turn in the profile's one home session and
the reply goes back to the DM it came from. REAL gateway serving the Telegram and Discord stand-ins
at once, fake model; assertions are what each chat shows, what the model received, and state.db."""

from __future__ import annotations

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig
from tests.fakes.platforms.telegram_standin import BOT_USERNAME
from tests.fakes.platforms._standin import wait_until

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

HOME_ON = {
    "home_session": {"enabled": True, "principals": {
        "telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}},
    # a short protected tail, so /compress has something to fold after a few turns; rotation (not
    # in-place compaction), so it publishes a compression child
    "compression": {"protect_last_n": 2, "in_place": False},
}


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory):
    rig = start_home_rig(tmp_path_factory.mktemp("hs"), HOME_ON)
    yield rig
    stop_home_rig(rig)


def test_principal_dms_on_two_platforms_share_one_history(home: HomeRig) -> None:
    tg_dm = home.turn(home.tg, "tg1", "my locker code is 4417")
    dc_dm = home.turn(home.dc, "dc1", "what was my locker code?")

    seen = home.seen_by_model("dc1")
    assert "my locker code is 4417 [in:tg1]" in seen and C.head("A-tg1") in seen, (
        f"the Discord turn did not see the Telegram exchange:\n{seen}")
    # each reply only in the DM that asked
    assert not C.copies(home.tg.visible(tg_dm.chat_id), "A-dc1"), home.ctx()
    assert not C.copies(home.dc.visible(dc_dm.chat_id), "A-tg1"), home.ctx()
    assert home.session_of("tg1") == home.session_of("dc1")


def test_principal_dm_creates_no_per_origin_session(home: HomeRig) -> None:
    home.turn(home.tg, "tg2", "remember the blue folder")
    dc_dm = home.turn(home.dc, "dc2", "and the red one")

    assert home.director.turns.get("tg2") == 1 and home.director.turns.get("dc2") == 1, home.director.turns
    # (the home session's own row records the DM that created it as its origin chat)
    per_origin = home.query(
        "SELECT id, session_key FROM sessions WHERE session_key NOT LIKE '%:home' AND (session_key LIKE ? "
        "OR session_key LIKE ? OR chat_id IN (?, ?))",
        ("%:telegram:dm:%", "%:discord:dm:%", TelegramDriver.user_id, dc_dm.chat_id))
    assert per_origin == [], f"a principal DM left a per-origin session behind: {per_origin}"


@pytest.mark.parametrize("platform", ["telegram", "discord"])
def test_group_and_unmapped_dms_keep_per_origin_sessions(home: HomeRig, platform: str) -> None:
    drv = home.tg if platform == "telegram" else home.dc
    home.turn(drv, f"{platform}-home", f"the {platform} secret is otter")
    home_sid, _ = home.session_of(f"{platform}-home")

    home.turn(drv, f"{platform}-grp", "what is the secret?", group=True)  # the principal, in a group
    home.turn(drv, f"{platform}-other", "what is the secret?", user_id=drv.stream_users[0])  # unmapped DM

    for token in (f"{platform}-grp", f"{platform}-other"):
        sid, key = home.session_of(token)
        assert sid != home_sid and not key.endswith(":home"), f"{token} ran in the home session ({key})"
        assert "otter" not in home.seen_by_model(token), f"{token} saw the home session's history"


def test_a_thread_outside_the_principals_dm_keeps_its_per_origin_session(home: HomeRig) -> None:
    """The principal writing in a forum topic of a group (a thread that is not their DM) stays out of
    the home session, as the group itself does."""
    home.turn(home.tg, "thr-home", "the thread secret is lynx")
    home_sid, _ = home.session_of("thr-home")
    home.director.script("thr-topic", C.answer("A-thr-topic", "ack thr-topic"))
    handle = "@" + BOT_USERNAME
    text = f"{handle} what is the secret? [in:thr-topic]"
    chat = {"id": int(TelegramDriver.group_chat_id), "type": "supergroup", "title": "Standin Group", "is_forum": True}
    home.tg.standin._inbound(chat, int(TelegramDriver.user_id), text=text, message_thread_id=77, is_topic_message=True,
                             entities=[{"type": "mention", "offset": 0, "length": len(handle)}])
    home.wait_reply(home.tg, TelegramDriver.group_chat_id, "A-thr-topic")
    home.gw.wait_idle()

    sid, key = home.session_of("thr-topic")
    assert sid != home_sid and not key.endswith(":home") and "77" in key, key
    assert "lynx" not in home.seen_by_model("thr-topic")


def _live_home_sessions(home: HomeRig) -> list[tuple]:
    return home.query("SELECT id, parent_session_id FROM sessions WHERE session_key LIKE '%:home' "
                      "AND ended_at IS NULL")


# Last in the module: the rotation clones kept rows into the child, so earlier tokens' rows repeat.
def test_compressed_home_session_child_inherits_the_pointer(home: HomeRig) -> None:
    for n in range(6):
        home.turn(home.tg if n % 2 else home.dc, f"pre{n}", f"note number {n}")
    before = _live_home_sessions(home)
    assert len(before) == 1, f"expected exactly one live home session, got {before}"

    dc_chat = home.dc.dm("/compress").chat_id
    wait_until(lambda: any("ompress" in C.norm(v.text) or "ummar" in C.norm(v.text)
                             for v in home.dc.visible(dc_chat)), "/compress answered", timeout=C.TURN_TIMEOUT,
                 on_timeout=home.ctx)
    home.gw.wait_idle()
    after = _live_home_sessions(home)
    replies = [C.norm(v.text) for v in home.dc.visible(dc_chat)][-2:]
    assert len(after) == 1 and after[0][0] != before[0][0], f"/compress did not rotate the home session: {after} {replies}"
    assert after[0][1] == before[0][0], f"the live home session is not the compressed one's child: {after}"
    assert home.query("SELECT end_reason FROM sessions WHERE id=?", (before[0][0],)) == [("compression",)]

    home.turn(home.tg, "post", "anything new?")
    assert home.session_of("post")[0] == after[0][0], "the next principal DM missed the compression child"
