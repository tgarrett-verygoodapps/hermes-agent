"""Home session is per profile and off by default.

REAL gateway serving the Telegram and Discord stand-ins at once, fake model:

* with ``home_session.enabled: false`` (principals mapped all the same) the principal's DMs on each
  platform keep their own per-origin sessions, exactly as without the section;
* on a multiplexed gateway, two profiles each with the switch on get one home session each, in
  their own state.db, and neither sees the other's history; each keeps its home session's
  attachments under its own home.
"""

from __future__ import annotations

import re

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}
WORK_PRINCIPAL = TelegramDriver.stream_users[0]  # routed to the `work` profile below
WORK_HOME = "998"  # the `work` profile's own Telegram home channel (the launch profile's is 999)


def test_switch_off_keeps_per_origin_sessions(tmp_path_factory: pytest.TempPathFactory) -> None:
    rig = start_home_rig(tmp_path_factory.mktemp("hoff"),
                         {"home_session": {"enabled": False, "principals": PRINCIPALS}})
    try:
        rig.turn(rig.tg, "off-tg", "the parking spot is B12")
        rig.turn(rig.dc, "off-dc", "where did I park?")
        (tg_sid, tg_key), (dc_sid, dc_key) = rig.session_of("off-tg"), rig.session_of("off-dc")
        assert tg_sid != dc_sid, "the switch is off, yet both DMs share a session"
        assert ":telegram:dm:" in tg_key and ":discord:dm:" in dc_key, (tg_key, dc_key)
        assert "B12" not in rig.seen_by_model("off-dc"), "the Discord turn saw the Telegram DM"
        assert rig.query("SELECT id FROM sessions WHERE session_key LIKE '%:home'") == []
    finally:
        stop_home_rig(rig)


@pytest.fixture(scope="module")
def two_profiles(tmp_path_factory: pytest.TempPathFactory):
    config = {
        "home_session": {"enabled": True, "principals": PRINCIPALS},
        "gateway": {"multiplex_profiles": True, "profile_routes": [
            {"name": "work-dm", "platform": "telegram", "user_id": WORK_PRINCIPAL, "profile": "work"}]},
    }
    # active_window_minutes 0: no surface is ever active, so a `work` trigger always goes to its home channel.
    work = {"home_session": {"enabled": True, "principals": {"telegram": WORK_PRINCIPAL}, "cron_jobs": ["work-check"],
                             "active_window_minutes": 0},
            "platforms": {"telegram": {"home_channel": {"platform": "telegram", "chat_id": WORK_HOME,
                                                        "name": "work home"}}}}
    rig = start_home_rig(tmp_path_factory.mktemp("hprof"), config, profiles={"work": work})
    with open(rig.gw.hermes_home / "profiles" / "work" / ".env", "a", encoding="utf-8") as env:
        env.write(f"\nTELEGRAM_HOME_CHANNEL={WORK_HOME}\n")
    yield rig
    stop_home_rig(rig)


def test_each_profile_has_its_own_home_session(two_profiles: HomeRig) -> None:
    rig = two_profiles
    work_db = rig.gw.hermes_home / "profiles" / "work" / "state.db"
    rig.turn(rig.tg, "p-main", "the main secret is heron")
    rig.turn(rig.tg, "p-work", "the work secret is badger", user_id=WORK_PRINCIPAL)
    rig.turn(rig.dc, "p-main2", "what is the secret?")
    rig.turn(rig.tg, "p-work2", "what is the secret?", user_id=WORK_PRINCIPAL)

    main_sid, main_key = rig.session_of("p-main")
    work_sid, work_key = rig.session_of("p-work", db=work_db)
    assert main_key.endswith(":home") and work_key.endswith(":home"), (main_key, work_key)
    assert main_key != work_key and main_sid != work_sid
    assert rig.session_of("p-main2") == (main_sid, main_key)
    assert rig.session_of("p-work2", db=work_db) == (work_sid, work_key)
    assert "heron" in rig.seen_by_model("p-main2") and "badger" not in rig.seen_by_model("p-main2")
    assert "badger" in rig.seen_by_model("p-work2") and "heron" not in rig.seen_by_model("p-work2")
    for db in (rig.gw.db_path, work_db):
        live = rig.query("SELECT id FROM sessions WHERE session_key LIKE '%:home' AND ended_at IS NULL", db=db)
        assert len(live) == 1, f"{db}: expected exactly one live home session, got {live}"


def test_each_profile_keeps_its_home_session_attachments_under_its_own_home(two_profiles: HomeRig) -> None:
    rig = two_profiles
    for token, user_id, home in (("pm-main", None, rig.gw.hermes_home),
                                 ("pm-work", WORK_PRINCIPAL, rig.gw.hermes_home / "profiles" / "work")):
        data = f"notes for {token}\n".encode()
        rig.director.script(token, C.answer(f"A-{token}", f"ack {token}"))
        inbound = rig.tg.document(f"{token}.pdf", data, "application/pdf", caption=f"keep [in:{token}]", user_id=user_id)
        rig.wait_reply(rig.tg, inbound.chat_id, f"A-{token}")
        rig.gw.wait_idle()
        said = rig.seen_by_model(token)
        given = [p.rstrip(".") for p in re.findall(r"saved at: (/[^\s\]]+)", said)]
        store = str(home / "home-session" / "media") + "/"
        assert len(given) == 1 and given[0].startswith(store), f"{token}: not under {store}: {said}"
        with open(given[0], "rb") as stored:
            assert stored.read() == data



def test_a_profiles_trigger_output_goes_to_its_own_home_channel(two_profiles: HomeRig) -> None:
    """With no active surface, a `work` trigger's output goes to the `work` profile's home channel,
    never the launch profile's."""
    rig = two_profiles
    aid = "A-p-work-trigger"
    out = rig.gw.run_cli("-p", "work", "cron", "create", "every 24h", "check [in:p-work-trigger]", "--name", "work-check")
    assert out.returncode == 0, f"{out.stdout}\n{out.stderr}"
    rig.director.script("p-work-trigger", C.answer(aid, "report"))
    out = rig.gw.run_cli("-p", "work", "cron", "run", "work-check")
    assert out.returncode == 0, f"{out.stdout}\n{out.stderr}\n{rig.ctx()}"
    rig.wait_reply(rig.tg, WORK_HOME, aid)
    rig.gw.wait_idle()

    assert not C.copies(rig.tg.visible(TelegramDriver.home_channel), aid), "the work output reached main's home channel"
