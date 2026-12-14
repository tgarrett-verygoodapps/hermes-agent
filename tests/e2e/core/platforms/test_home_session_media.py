"""Media in the shared pipeline for home-session inputs.

Voice notes, images and files the principal sends on any messaging platform reach the home session
already normalized, with no adapter changes: voice through the shared transcription, labeled as a
voice note in the input's source; images and files copied to durable storage under the profile's
home and handed to the agent as attachments it can still open in a later turn.
REAL gateway serving the Telegram and Discord stand-ins at once, fake model and a command STT
provider; assertions are what the model received, what its tools could open and what state.db holds.
"""

from __future__ import annotations

import json
import shutil
import re
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._helpers import Director
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig
from tests.fakes.fake_llm_provider import ToolCall
from tests.fakes.platforms._standin import wait_until

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}
TG_SURFACE = f"telegram:{TelegramDriver.user_id}"
# The stand-in STT provider "transcribes" a clip as its bytes after the 4-byte OGG magic.
MEDIA_CONFIG = {
    "stt": {"enabled": True, "provider": "standin",
            "providers": {"standin": {"type": "command", "command": "tail -c +5 {input_path}"}}},
    "agent": {"image_input_mode": "native"},
}


def _clip(transcript: str) -> bytes:
    return b"OggS" + transcript.encode()


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory):
    rig = start_home_rig(tmp_path_factory.mktemp("hm"), {
        **MEDIA_CONFIG, "home_session": {"enabled": True, "principals": PRINCIPALS}})
    yield rig
    stop_home_rig(rig)


def _user_message(rig: HomeRig, token: str) -> str:
    """The text of the user message ``token``'s first model request ends with."""
    users = [m for m in rig.director.requests[token][0]["messages"] if m.get("role") == "user"]
    return Director._text(users[-1])


def _send_and_wait(rig: HomeRig, drv: Any, token: str, send) -> Any:
    aid = f"A-{token}"
    rig.director.script(token, C.answer(aid, f"ack {token}"))
    inbound = send()
    rig.wait_reply(drv, inbound.chat_id, aid)
    rig.gw.wait_idle()
    return inbound


def _input_sources(rig: HomeRig, token: str) -> list[dict[str, Any]]:
    rows = rig.query("SELECT display_metadata FROM messages WHERE role='user' AND content LIKE ?", (f"%[in:{token}]%",))
    return [json.loads(meta or "{}").get("input_source") for (meta,) in rows]


@pytest.mark.parametrize("platform", ["telegram", "discord"])
def test_a_voice_note_reaches_the_home_session_as_a_transcript_marked_as_a_voice_note(
        home: HomeRig, platform: str) -> None:
    drv = home.tg if platform == "telegram" else home.dc
    token = f"vn-{platform}"
    inbound = _send_and_wait(home, drv, token, lambda: drv.voice(_clip(f"the gate code is 2468 [in:{token}]")))

    said = _user_message(home, token)
    surface = TG_SURFACE if platform == "telegram" else f"discord:{inbound.chat_id}"
    assert said.startswith(f"[voice note from {surface}]\n"), said
    assert "the gate code is 2468" in said, said
    heard = re.findall(r"\[User sent audio: ([^\]]+)\]", said)
    assert heard and [Path(p) for p in heard] == _stored_paths(home, said), said
    assert _input_sources(home, token) == [
        {"kind": "surface", "platform": platform, "surface": surface, "trigger": None, "voice_note": True}]


# A 1x1 PNG: real image bytes, so the adapters and native vision routing accept it.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c63f8cfc0f01f00050001ff89993d1d0000000049454e44ae426082")


def _stored_paths(rig: HomeRig, text: str) -> list[Path]:
    """Every path under the profile's durable home-session media store that *text* names."""
    root = re.escape(str(rig.gw.hermes_home / "home-session" / "media"))
    return [Path(found.rstrip(".")) for found in re.findall(rf"{root}/[^\s\]'\"]+", text)]  # a sentence's period


@pytest.mark.parametrize("platform", ["telegram", "discord"])
def test_an_image_is_stored_under_the_profile_and_attached(home: HomeRig, platform: str) -> None:
    drv = home.tg if platform == "telegram" else home.dc
    token = f"im-{platform}"
    _send_and_wait(home, drv, token, lambda: drv.photo(PNG, caption=f"what is this? [in:{token}]"))

    said = _user_message(home, token)
    attached = re.findall(r"\[Image attached at: ([^\]]+)\]", said)
    assert attached and [Path(p) for p in attached] == _stored_paths(home, said), said
    assert all(Path(p).read_bytes() == PNG for p in attached), said


@pytest.mark.parametrize("platform", ["telegram", "discord"])
def test_a_file_is_stored_under_the_profile_and_attached(home: HomeRig, platform: str) -> None:
    drv = home.tg if platform == "telegram" else home.dc
    token = f"fl-{platform}"
    data = f"invoice 7731 from {platform}\n".encode()
    _send_and_wait(home, drv, token, lambda: drv.document("invoice.pdf", data, "application/pdf",
                                                          caption=f"file this [in:{token}]"))

    said = _user_message(home, token)
    assert "invoice.pdf" in said, said
    stored = _stored_paths(home, said)
    assert len(stored) == 1 and stored[0].read_bytes() == data, said


def test_a_later_turn_opens_an_attachment_after_the_adapter_cache_is_cleared(home: HomeRig) -> None:
    data = b"the boiler service is booked for 9 March\n"
    _send_and_wait(home, home.tg, "lt-1", lambda: home.tg.document(
        "boiler.txt", data, "text/plain", caption="keep this [in:lt-1]"))
    given = [p.rstrip(".") for p in re.findall(r"saved at: (/[^\s\]]+)", _user_message(home, "lt-1"))]
    assert len(given) == 1, _user_message(home, "lt-1")
    # Every cache the adapters and native admission keep is gone (their sweeps run within a day).
    shutil.rmtree(home.gw.hermes_home / "cache")

    home.director.script("lt-2", ToolCall("read_file", {"path": given[0]}),
                         C.answer("A-lt-2", "it is booked"))
    inbound = home.dc.dm("when is the boiler service? [in:lt-2]")
    home.wait_reply(home.dc, inbound.chat_id, "A-lt-2")
    home.gw.wait_idle()

    opened = [Director._text(m) for m in home.director.requests["lt-2"][-1]["messages"] if m.get("role") == "tool"]
    assert any("booked for 9 March" in result for result in opened), opened


def test_switch_off_media_handling_is_unchanged(tmp_path_factory: pytest.TempPathFactory) -> None:
    rig = start_home_rig(tmp_path_factory.mktemp("hmoff"), {
        **MEDIA_CONFIG, "home_session": {"enabled": False, "principals": PRINCIPALS}})
    try:
        _send_and_wait(rig, rig.tg, "off-vn", lambda: rig.tg.voice(_clip("pick up the parcel [in:off-vn]")))
        _send_and_wait(rig, rig.dc, "off-fl", lambda: rig.dc.document(
            "lease.pdf", b"lease terms\n", "application/pdf", caption="file this [in:off-fl]"))

        voice, document = _user_message(rig, "off-vn"), _user_message(rig, "off-fl")
        assert voice.startswith('"pick up the parcel [in:off-vn]"\n[User sent audio: '), voice
        assert "lease.pdf" in document, document
        cache = str(rig.gw.hermes_home / "cache")
        assert re.search(rf"\[User sent audio: {re.escape(cache)}/", voice), voice
        assert re.search(rf"saved at: {re.escape(cache)}/", document), document
        assert not (rig.gw.hermes_home / "home-session").exists()
        assert _input_sources(rig, "off-vn") == [None] and _input_sources(rig, "off-fl") == [None]
    finally:
        stop_home_rig(rig)


# A command TTS provider that "speaks" the reply text as an OGG clip of it (voice.auto_tts on).
TTS_CONFIG = {
    "voice": {"auto_tts": True},
    "tts": {"provider": "standin", "providers": {"standin": {
        "type": "command", "command": "(printf OggS; cat {input_path}) > {output_path}",
        "output_format": "ogg", "voice_compatible": True}}},
}


@pytest.mark.parametrize("enabled", [False, True], ids=["switch_off", "home_session"])
def test_a_voice_note_is_answered_with_a_spoken_reply(tmp_path_factory: pytest.TempPathFactory, enabled: bool) -> None:
    """With voice.auto_tts on, a voice note gets a spoken reply, home session or not."""
    rig = start_home_rig(tmp_path_factory.mktemp("htts"), {
        **MEDIA_CONFIG, **TTS_CONFIG, "home_session": {"enabled": enabled, "principals": PRINCIPALS}})
    try:
        aid = "A-tts"
        rig.director.script("tts", C.answer(aid, "the parcel is at the door"))
        inbound = rig.tg.voice(_clip("where is the parcel? [in:tts]"))
        wait_until(lambda: rig.tg.standin.calls_of("sendVoice") or rig.tg.standin.calls_of("sendAudio"),
                   "a spoken reply", timeout=C.TURN_TIMEOUT, on_timeout=rig.ctx)
        rig.gw.wait_idle()
        spoken = [*rig.tg.standin.calls_of("sendVoice"), *rig.tg.standin.calls_of("sendAudio")]
        assert len(spoken) == 1, spoken
        assert str(spoken[0].params.get("chat_id")) == inbound.chat_id, spoken
    finally:
        stop_home_rig(rig)
