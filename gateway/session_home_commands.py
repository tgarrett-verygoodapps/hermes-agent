"""Slash commands on the home session: every surface acts on it through the shared dispatch.

A principal DM keys the home session (gateway/session_home.py), so a command typed there already
runs the messaging handler against the home key. An app client attached to the home session
(``slash.exec`` / ``command.dispatch`` on ``/api/ws``, gateway/session_commands.py) runs the SAME
messaging handler, with its own app surface on the event's source (:func:`app_command_source`, the
source a viewer's input runs with, gateway/session_home_app.py). The chat fields stay the home
session's, so the handler's key is the home key: ``/new`` resets the home pointer, ``/resume``
moves it, ``/title`` names the home session, whichever surface typed it.

A short, fixed list of commands, :data:`SURFACE_COMMANDS` (``sethome``, ``voice``, ``mute``),
stays on the surface it was typed on: each sets the chat's own state (its home-channel mark, voice
replies, silence), keyed by the chat rather than the session, so on a DM it already acts on that DM
alone. An app gets an ``unsupported_command`` refusal naming the rule (:func:`home_verdict`): its
source's chat fields name a DM, so the handler would set that DM's state. The list is not
configurable: a principal DM has no conversation of its own to send any other command to (its
per-chat session is never created), so only a chat-keyed command can stay on its surface.
"""
from __future__ import annotations

from typing import Any, Optional

# The commands that act on the chat they were typed in, never the home session.
SURFACE_COMMANDS = frozenset({'sethome', 'voice', 'mute'})
# Messaging idle-path commands with a bespoke ``_hm_cmd_<name>`` flow that an app may run on the home
# session: the handler itself, without the chat's destructive-command confirmation button (the app
# confirms on its own side, as for a local ``/new``).
_BESPOKE_HANDLERS = {'new': '_handle_reset_command'}


def app_command_source(connection: Any, live: Any) -> Optional[Any]:
    """The source an app client's command on the home session runs with (its app surface on the home
    session's chat source); None when *live* is not the home session."""
    from gateway.session_home import is_home_key
    if not is_home_key(getattr(live, 'route', None)) or live.source is None:
        return None
    from gateway.session_home_app import surface_for_client
    from gateway.session_identity import replace_source
    return replace_source(live.source, app_surface=surface_for_client(getattr(connection, 'client', None)),
                          message_id=None)


def home_verdict(authority: Any, canonical: str, verdict: Optional[str]) -> Optional[str]:
    """``read`` / ``control`` / ``refused`` for an app's command on the home session: a surface-only
    command is refused (``unsupported_command``, with the rule as its detail); any command the
    messaging gateway handles runs as on a DM; the rest keep the local-session verdict."""
    from agent.i18n import t
    from persistence.core.errors import AuthorityRefusal
    if canonical in SURFACE_COMMANDS:
        raise AuthorityRefusal('unsupported_command', detail=t('gateway.home_session.surface_command',
                                                               command=canonical))
    if verdict in {'read', 'control'}:
        return verdict
    runner = authority.runner
    handled = {*runner._PLAIN_COMMANDS, *runner._IDLE_COMMANDS, *_BESPOKE_HANDLERS}
    return 'control' if canonical in handled else verdict


def home_command(connection: Any, ref: Any, definition: Any, canonical: str,
                 verdict: Optional[str]) -> tuple[Optional[Any], Optional[str]]:
    """``(source, verdict)`` for an app's command on *ref*: on the home session its app surface's
    source and, for a registry command, :func:`home_verdict`; elsewhere ``(None, verdict)``."""
    authority = connection.authority
    source = app_command_source(connection, authority.sessions.get(ref.session_id))
    if source is None:
        return None, verdict
    # A skill or plugin command (no registry entry) keeps its own path, as for any session.
    return source, home_verdict(authority, canonical, verdict) if definition is not None else verdict


def command_handler(runner: Any, canonical: str) -> Any:
    """The messaging handler a command typed in an app runs: the runner's handler table, plus the
    bespoke ``/new`` only the home session lets through (:func:`home_verdict`)."""
    if canonical in _BESPOKE_HANDLERS:
        return getattr(runner, _BESPOKE_HANDLERS[canonical])
    return runner._command_handler_table((canonical,))[canonical]


async def resume_rows(runner: Any, source: Any, session_key: str, search_query: Optional[str]) -> list[dict]:
    """``/resume``'s listing on the home session: the sessions that have been the home session
    (gateway/session_home_history.py), named or not, the current one marked, newest activity first.
    ``all`` / ``full`` widen nothing: per-surface sessions, trigger runs and the apps' own sessions
    are never listed here."""
    import asyncio
    from gateway.session_home_history import only_home
    from hermes_cli.session_listing import query_session_listing
    store = runner.persistence
    current = await runner.async_session_store.get_or_create_session(source)

    def rows() -> list[dict]:
        listed = query_session_listing(
            store, persistence=store, source=None, session_key=session_key, current_session_id=current.session_id,
            include_current_session=True, include_all_sources=True, include_unnamed=True, search_query=search_query,
            order_by_last_active=True, limit=50, exclude_sources=['tool', 'cron'])
        return only_home(store, listed)[:10]
    return await asyncio.to_thread(rows)


async def resume_refusal(runner: Any, target_id: str, name: str) -> Optional[str]:
    """None when *target_id* has been the home session (so ``/resume`` may make it home again), else
    the reply saying it never was."""
    import asyncio
    from agent.i18n import t
    from gateway.session_home_history import has_been_home
    if await asyncio.to_thread(has_been_home, runner.persistence, target_id):
        return None
    return t('gateway.home_session.resume_not_home', name=name)
