"""App clients (desktop, webapp, mobile, TUI) as surfaces of the home session.

An app attaches to the home session like any viewer of a messaging-routed session
(``session.resume``, then ``prompt.submit``; the owner may submit into it, ``SessionAuthority.authorize``).
Without this module its input ran with the session's chat source (``LiveSession.source``: the first
DM the home session heard from), so the reply went to that DM and the input was labelled as coming
from it.

With the home session, a viewer's own input (``is_viewer_input``) runs with its own source instead
(:func:`viewer_source`): a copy of the session's source carrying the app surface it came from
(``gateway.session_home.surface``). The chat fields stay the home session's, so every key builder
still answers the home key and the input shares the one queue, running slot and cached agent with
the principal's DMs. The pin then decides what is per surface:

* delivery goes to the profile's ``LocalSessionAdapter`` (``_delivery_adapter_for``), whose sends
  publish nothing: the app viewers read the canonical event stream, as for a desktop session, and the
  DM gets nothing;
* status, notices and approvals render on that stream too (``local_viewer_turn``);
* the input's recorded source is the app surface, and the agent runs on the app's platform
  (``desktop``, ``tui``), so the stock surface-switch note announces the change.

An app is a surface only while it is attached: there is no push channel to an app that is not, so
nothing is ever reported sent to one (``gateway.session_home.delivery``).
"""
from __future__ import annotations

import asyncio
from typing import Any

from gateway.session_home.history import current_root, has_been_home, root_of
from gateway.session_home.settings import authority_settings, is_home_key
from gateway.session_home.surface import surface_for_client
from gateway.session_identity import replace_source
from gateway.session_local_recovery import local_adapter
from gateway.session_operator import is_viewer_input
from gateway.session_persistence import authority_persistence
from gateway.session_route_recovery import messaging_owner_ref


def viewer_source(authority: Any, live: Any, row: Any) -> Any:
    """The source an admitted row runs with when it carries no source of its own: an app viewer's
    input on the home session runs as that app's surface; anything else keeps the session's."""
    if not is_home_key(live.route) or live.source is None or not is_viewer_input(row):
        return live.source
    local_adapter(authority)  # its delivery; a messaging-only gateway has none until first use
    client = (row['payload'].get('surface_v1') or {}).get('client')
    # No reply anchor: the chat's last message is not this input's.
    return replace_source(live.source, app_surface=surface_for_client(client), message_id=None)


def app_command_source(connection: Any, live: Any) -> Any:
    """The source an app client's command on the home session runs with (its app surface on the home
    session's chat source); None when *live* is not the home session."""
    if live is None or not is_home_key(getattr(live, 'route', None)) or live.source is None:
        return None
    return replace_source(live.source, app_surface=surface_for_client(getattr(connection, 'client', None)),
                          message_id=None)


def _current_home_ref(authority: Any, ref: Any) -> Any:
    """The ref of the current home session when *ref* names a session that WAS the home session and
    no longer is (``/new`` or ``/resume`` typed on any surface moved the pointer); else *ref*."""
    if authority_settings(authority) is None:
        return ref
    store = authority_persistence(authority)
    current = current_root(store) if store is not None else None
    if current is None or root_of(store, ref.session_id) == current or not has_been_home(store, ref.session_id):
        return ref
    return messaging_owner_ref(authority, type(ref)(ref.profile_id, store.lineage.tip(current)))


async def follow_home(connection: Any, ref: Any) -> Any:
    """The ref an app's input aimed at *ref* goes to: an earlier home session's view follows the
    pointer, so the input lands in the home session, as every surface's does; the connection is
    attached to it first, so the reply streams to it (``session.resume``)."""
    if ref.session_id not in connection.subscriptions:  # not its view: the stock refusal stands
        return ref
    target = await asyncio.to_thread(_current_home_ref, connection.authority, ref)
    if target.session_id != ref.session_id and target.session_id not in connection.subscriptions:
        await connection.resume(target, {'omit_messages': True})
    return target
