"""Slash commands on the home session: every surface acts on it through the shared dispatch.

A principal DM keys the home session, so a command typed there already runs the messaging handler
against the home key. An app client attached to the home session (``slash.exec`` /
``command.dispatch`` on ``/api/ws``, gateway/session_commands.py) runs the SAME messaging handler,
with its own app surface on the event's source (``gateway.session_home.app.app_command_source``). The
chat fields stay the home session's, so the handler's key is the home key: ``/new`` resets the home
pointer, ``/resume`` moves it, ``/title`` names the home session, whichever surface typed it.

A short, fixed list of commands stays on the surface it was typed on: the registry entries marked
``surface_scoped`` (``/sethome``, ``/voice``, ``/mute``). Each sets the chat's own state (its
home-channel mark, voice replies, silence), keyed by the chat rather than the session, so on a DM it
already acts on that DM alone. An app has no chat of its own on the home session (its source's chat
fields name a DM, so the handler would set that DM's state), so it gets an ``unsupported_command``
refusal saying where the setting lives instead (:func:`home_verdict`): the apps already keep these
out of their command list (``desktop="messaging"``) or answer them with their own voice control
(``desktop="composer-voice"``).
"""
from __future__ import annotations

import asyncio
from typing import Any, Optional

from agent.i18n import t
from gateway.session_home.app import app_command_source
from gateway.session_home.history import has_been_home, only_home
from hermes_cli.session_listing import query_session_listing
from persistence.core.errors import AuthorityRefusal

# Messaging idle-path commands with a bespoke ``_hm_cmd_<name>`` flow that an app may run on the home
# session: the handler itself, without the chat's destructive-command confirmation button (the app
# confirms on its own side, as for a local ``/new``).
_BESPOKE_HANDLERS = {'new': '_handle_reset_command'}


def home_verdict(authority: Any, definition: Any, verdict: Optional[str]) -> Optional[str]:
    """``read`` / ``control`` / ``refused`` for an app's registry command on the home session: a
    surface-scoped command is refused (``unsupported_command``, with the rule as its detail); any
    command the messaging gateway handles runs as on a DM; the rest keep the local-session verdict."""
    if definition.surface_scoped:
        raise AuthorityRefusal('unsupported_command', detail=t('gateway.home_session.surface_command',
                                                               command=definition.name))
    if verdict in {'read', 'control'}:
        return verdict
    runner = authority.runner
    handled = {*runner._PLAIN_COMMANDS, *runner._IDLE_COMMANDS, *_BESPOKE_HANDLERS}
    return 'control' if definition.name in handled else verdict


def home_command(connection: Any, ref: Any, definition: Any,
                 verdict: Optional[str]) -> tuple[Optional[Any], Optional[str]]:
    """``(source, verdict)`` for an app's command on *ref*: on the home session its app surface's
    source and, for a registry command, :func:`home_verdict`; elsewhere ``(None, verdict)``."""
    authority = connection.authority
    source = app_command_source(connection, authority.sessions.get(ref.session_id))
    if source is None:
        return None, verdict
    # A skill or plugin command (no registry entry) keeps its own path, as for any session.
    return source, home_verdict(authority, definition, verdict) if definition is not None else verdict


def command_handler(runner: Any, canonical: str) -> Any:
    """The messaging handler a command typed in an app runs: the runner's handler table, plus the
    bespoke ``/new`` only the home session lets through (:func:`home_verdict`)."""
    if canonical in _BESPOKE_HANDLERS:
        return getattr(runner, _BESPOKE_HANDLERS[canonical])
    return runner._command_handler_table((canonical,))[canonical]


async def resume_rows(runner: Any, source: Any, session_key: str, search_query: Optional[str]) -> list[dict]:
    """``/resume``'s listing on the home session: the sessions that have been the home session, named
    or not, the current one marked, newest activity first. ``all`` / ``full`` widen nothing:
    per-surface sessions, trigger runs and the apps' own sessions are never listed here."""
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
    if await asyncio.to_thread(has_been_home, runner.persistence, target_id):
        return None
    return t('gateway.home_session.resume_not_home', name=name)
