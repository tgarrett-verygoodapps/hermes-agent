"""Surfaces of the home session: where an input came from and where a response can go.

A messaging surface is the principal's DM on one platform, ``"<platform>:<chat id>"`` (a thread
inside the DM is the same surface; replies still go back to the thread). An app surface is
``"<client kind>:<client name>"`` from the label the app connection announced (attribution, the
same label a desktop session already records); it names the surface and grants nothing. A source
carries its app surface on ``SessionSource.app_surface`` (wire-invisible, never serialized).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from gateway.session_client import CLIENT_KINDS
from gateway.session_detached import detached_route_of

APP_PLATFORM = 'app'
# The interface the agent is told it runs on (``agent.prompt_builder.PLATFORM_HINTS``), as a desktop
# session's frozen policy maps it (``gateway.session_policy.SURFACES``): the TUI has its own.
_AGENT_PLATFORM = {'tui': 'tui'}
_KIND_NAMES = {'desktop': 'desktop app', 'webapp': 'web app', 'mobile': 'mobile app', 'tui': 'terminal UI'}


@dataclass(frozen=True)
class Surface:
    """One surface: its platform (a messaging platform, or an app client kind) and its id."""

    platform: str
    id: str

    @property
    def is_app(self) -> bool:
        return self.platform in CLIENT_KINDS or self.platform == APP_PLATFORM


def app_surface_of(source: Any) -> Optional[str]:
    """*source*'s pinned app surface; None for any other source (duck-typed test sources too)."""
    surface = getattr(source, 'app_surface', None)
    return surface if isinstance(surface, str) else None


def delivers_to_app_viewers(source: Any) -> bool:
    """Whether a turn on *source* answers its app viewers only (the local adapter's event-stream
    delivery, never the chat): a conversation its chat moved past (``gateway.session_detached``), or
    an app's own input on the home session."""
    return bool(detached_route_of(source)) or app_surface_of(source) is not None


def surface_for_client(client: Any) -> str:
    """The surface id of an app client label (``{"name", "kind"}``): ``<kind>:<name>``."""
    client = client if isinstance(client, dict) else {}
    kind, name = client.get('kind') or APP_PLATFORM, client.get('name')
    return f'{kind}:{name}' if name else kind


def _kind(surface: str) -> str:
    return surface.split(':', 1)[0]


def messaging_surface_id(source: Any) -> Optional[str]:
    """The surface id of a messaging *source*: ``"<platform>:<chat id>"``."""
    platform = getattr(getattr(source, 'platform', None), 'value', None)
    chat_id = getattr(source, 'chat_id', None)
    if not isinstance(platform, str) or chat_id in (None, ''):
        return None
    return f'{platform}:{chat_id}'


def source_surface(source: Any) -> Optional[Surface]:
    """The surface a home-session input on *source* came from (its app surface, else its DM)."""
    app = app_surface_of(source)
    if app is not None:
        return Surface(_kind(app), app)
    surface = messaging_surface_id(source)
    return None if surface is None else Surface(source.platform.value, surface)


def app_context_lines(source: Any) -> Optional[list[str]]:
    """The context lines an app surface's input renders with; None for a messaging chat (the session
    context renders those)."""
    surface = app_surface_of(source)
    if surface is None:
        return None
    kind = _kind(surface)
    name = surface.split(':', 1)[1] if ':' in surface else None
    described = f"the Hermes {_KIND_NAMES.get(kind, 'app')}" + (f' ({name})' if name else '')
    return [f'**Source:** {described}, signed in as the user']


def agent_platform(source: Any, default: str) -> str:
    """The platform an app-surface turn's agent runs on, else *default*."""
    surface = app_surface_of(source)
    return default if surface is None else _AGENT_PLATFORM.get(_kind(surface), 'desktop')
