"""App clients (desktop, webapp, mobile, TUI) as surfaces of the home session.

An app attaches to the home session like any viewer of a messaging-routed session
(``session.resume``, then ``prompt.submit``; the owner may submit into it, ``SessionAuthority.authorize``).
Without this module its input ran with the session's chat source (``LiveSession.source``: the first
DM the home session heard from), so the reply went to that DM and the input was labelled as coming
from it.

With the home session, a viewer's own input (``is_viewer_input``) runs with its own source instead
(:func:`viewer_source`): a copy of the session's source carrying the app surface it came from
(``SessionSource.app_surface``, wire-invisible, never serialized). The chat fields stay the home
session's, so every key builder still answers the home key and the input shares the one queue,
running slot and cached agent with the principal's DMs. The pin then decides what is per surface:

* delivery goes to the profile's ``LocalSessionAdapter`` (``_delivery_adapter_for``), whose sends
  publish nothing: the app viewers read the canonical event stream, as for a desktop session, and the
  DM gets nothing;
* status, notices and approvals render on that stream too (``local_viewer_turn``);
* the input's recorded source is the app surface (:func:`app_surface_record`), and the agent runs on
  the app's platform (``desktop``, ``tui``), so the stock surface-switch note announces the change.

The surface id is ``<client kind>:<client name>`` from the label the connection announced
(``client.capabilities``, owner-stamped onto the admission as ``surface_v1.client``): attribution, the
same label a desktop session already records. It names the surface; it grants nothing. A client that
announced none is ``app``.
"""
from __future__ import annotations

from typing import Any, Optional

_APP_PLATFORM = 'app'
# The interface the agent is told it runs on (``agent.prompt_builder.PLATFORM_HINTS``), as a desktop
# session's frozen policy maps it (``gateway.session_policy.SURFACES``): the TUI has its own.
_AGENT_PLATFORM = {'tui': 'tui'}
_KIND_NAMES = {'desktop': 'desktop app', 'webapp': 'web app', 'mobile': 'mobile app', 'tui': 'terminal UI'}


def app_surface_of(source: Any) -> Optional[str]:
    """*source*'s pinned app surface; None for any other source (duck-typed test sources too)."""
    surface = getattr(source, 'app_surface', None)
    return surface if isinstance(surface, str) else None


def surface_for_client(client: Any) -> str:
    """The surface id of an app client label (``{"name", "kind"}``): ``<kind>:<name>``."""
    client = client if isinstance(client, dict) else {}
    kind, name = client.get('kind') or _APP_PLATFORM, client.get('name')
    return f'{kind}:{name}' if name else kind


def _kind(surface: str) -> str:
    return surface.split(':', 1)[0]


def viewer_source(authority: Any, live: Any, row: Any) -> Any:
    """The source an admitted row runs with when it carries no source of its own: an app viewer's
    input on the home session runs as that app's surface; anything else keeps the session's."""
    from gateway.session_home import is_home_key
    from gateway.session_operator import is_viewer_input
    if not is_home_key(live.route) or live.source is None or not is_viewer_input(row):
        return live.source
    from gateway.session_identity import replace_source
    from gateway.session_local_recovery import local_adapter
    local_adapter(authority)  # its delivery; a messaging-only gateway has none until first use
    client = (row['payload'].get('surface_v1') or {}).get('client')
    # No reply anchor: the chat's last message is not this input's.
    return replace_source(live.source, app_surface=surface_for_client(client), message_id=None)


def app_surface_record(source: Any) -> Optional[tuple[str, str, list[str]]]:
    """``(platform, surface, context lines)`` of an app-surface source, else None."""
    surface = app_surface_of(source)
    if surface is None:
        return None
    kind = _kind(surface)
    name = surface.split(':', 1)[1] if ':' in surface else None
    described = f"the Hermes {_KIND_NAMES.get(kind, 'app')}" + (f' ({name})' if name else '')
    return kind, surface, [f'**Source:** {described}, signed in as the user']


def agent_platform(source: Any, default: str) -> str:
    """The platform an app-surface turn's agent runs on, else *default*."""
    surface = app_surface_of(source)
    return default if surface is None else _AGENT_PLATFORM.get(_kind(surface), 'desktop')
