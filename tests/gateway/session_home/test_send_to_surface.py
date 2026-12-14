"""``send_to_surface`` for an app: the apps read a reply on the session's event stream, so it counts as
delivered only while an app of that surface is attached. There is no push to a closed app."""

import asyncio
from types import SimpleNamespace

from gateway.session_home import delivery
from gateway.session_home.routes import SurfaceRoute
from gateway.session_home.surface import Surface

APP = Surface("mobile", "mobile:hermes-ios")


def _send(monkeypatch, attached: dict) -> bool:
    monkeypatch.setattr(delivery, "viewer_surfaces", lambda authority, session_id: attached)
    return asyncio.run(delivery.send_to_surface(SimpleNamespace(), "agent:p:home", SurfaceRoute(APP), "hi",
                                                session_id="s1"))


def test_an_app_reply_is_accepted_while_that_app_is_attached(monkeypatch) -> None:
    assert _send(monkeypatch, {APP.id: False}) is True


def test_an_app_reply_is_refused_when_no_viewer_of_that_app_is_attached(monkeypatch) -> None:
    assert _send(monkeypatch, {}) is False
    assert _send(monkeypatch, {"desktop:hermes-desktop": True}) is False
