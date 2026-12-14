import json
import pytest
from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._home_rig import start_home_rig, stop_home_rig
from tests.fakes.fake_llm_provider import Error, Text
from tests.fakes.platforms._standin import wait_until
pytestmark = [pytest.mark.spawns_gateway_lookalike, pytest.mark.platforms("posix")]
PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}

@pytest.mark.parametrize("kind", ["error", "empty"])
def test_debug(tmp_path, kind):
    rig = start_home_rig(tmp_path, {"home_session": {"enabled": True, "principals": PRINCIPALS, "home_channel": "telegram",
                                                      "cron_jobs": ["x"]}})
    try:
        rig.turn(rig.tg, "d1", "hello")
        out = rig.gw.run_cli("cron", "create", "every 24h", "check [in:d2]", "--name", "x")
        assert out.returncode == 0
        rig.director.script("d2", *([Error(400, "invalid request: scripted")] * 4 if kind == "error" else [Text("")] * 4))
        rig.gw.run_cli("cron", "run", "x")
        wait_until(lambda: "d2" in rig.director.requests, "x", timeout=60)
        rig.gw.wait_idle()
        rig.dc.dm("hi [in:d3]")
        rig.director.script("d3", *([Error(400, "invalid request: scripted")] * 4 if kind == "error" else [Text("")] * 4))
        wait_until(lambda: "d3" in rig.director.requests, "y", timeout=60)
        rig.gw.wait_idle()
        for row in rig.query("SELECT id, role, substr(content,1,80), display_metadata FROM messages ORDER BY id"):
            print("ROW", row)
        print("TG", [v.text for v in rig.tg.visible(TelegramDriver.user_id)], [v.text for v in rig.tg.visible(TelegramDriver.home_channel)])
        assert False
    finally:
        stop_home_rig(rig)
