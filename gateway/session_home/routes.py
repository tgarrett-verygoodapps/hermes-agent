"""How a home-session response reaches a surface: an adapter and an event addressed to its chat, or (an
app surface) the apps attached to the session, which read every turn on its event stream.

Any known surface can be a target: a turn's inputs, every surface in the activity store and the home
channel (:func:`home_channel_route`, the platform ``home_session.home_channel`` names, else the first
principal platform with a ``platforms.<p>.home_channel``).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from gateway.config import Platform, load_gateway_config
from gateway.platforms.event import MessageEvent
from gateway.session import SessionSource
from gateway.session_authorities import owner_scope
from gateway.session_home.settings import HomeSettings, authority_settings
from gateway.session_home.surface import Surface


@dataclass(frozen=True)
class SurfaceRoute:
    """One surface a home-session response can go to, and the adapter and event that address it (both
    None for an app surface)."""

    surface: Surface
    adapter: Any = None
    event: Any = None

    @property
    def app(self) -> bool:
        return self.surface.is_app


def profile_gateway_config(authority: Any) -> Any:
    """The gateway config of the profile that owns *authority*: the runner's own on a single-profile
    gateway, else that profile's, read in its runtime scope (as a webhook delivery bound to a profile
    reads it), so a multiplexed profile's home channel is its own, never the launch profile's."""
    runner = authority.runner
    config = getattr(runner, 'config', None)
    if not getattr(config, 'multiplex_profiles', False):
        return config
    with owner_scope(authority):
        return load_gateway_config()


def home_channel_route(authority: Any, settings: HomeSettings) -> Optional[SurfaceRoute]:
    """The route of the home channel the profile's replies fall back to, else None."""
    runner = authority.runner
    config = profile_gateway_config(authority)
    candidates = [settings.home_channel] if settings.home_channel else list(settings.principals)
    for name in candidates:
        try:
            platform = Platform(name)
        except ValueError:
            continue
        channel = config.get_home_channel(platform) if config is not None else None
        if channel is None or not channel.chat_id:
            continue
        source = SessionSource(platform=platform, chat_id=str(channel.chat_id), chat_type='dm',
                               thread_id=channel.thread_id, user_id=channel.user_id, chat_name=channel.name)
        return SurfaceRoute(Surface(name, f'{name}:{channel.chat_id}'), runner._adapter_for_source(source),
                            MessageEvent(text='', source=source))
    return None


def surface_route(authority: Any, surface: Surface) -> Optional[SurfaceRoute]:
    """How to reach *surface* (``"<platform>:<chat id>"``, or an app surface ``"<kind>:<name>"``) on
    *authority*'s home session, else None (a platform this gateway does not serve). A messaging surface
    is addressed as the principal's DM with that chat; an app surface is the attached apps."""
    if surface.is_app:
        return SurfaceRoute(surface)
    prefix, _, chat_id = surface.id.partition(':')
    try:
        known = Platform(surface.platform)
    except ValueError:
        return None
    if prefix != surface.platform or not chat_id:
        return None
    settings = authority_settings(authority)
    principal = settings.principals.get(surface.platform) if settings is not None else None
    source = SessionSource(platform=known, chat_id=chat_id, chat_type='dm', user_id=principal)
    adapter = authority.runner._adapter_for_source(source)
    return None if adapter is None else SurfaceRoute(surface, adapter, MessageEvent(text='', source=source))
