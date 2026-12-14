"""Triggers into the home session: a one-way input (a scheduled job's run, a webhook delivery) joins the
home session's queue with the trigger as its source, instead of running in a session of its own.

The producers are ``gateway.session_home.cron`` and ``gateway.session_home.webhook``. Each admits its
input through the existing internal-event path (``SessionAuthority.admit_automation``), which queues
and never interrupts or steers. The home turn's output goes where the response-target policy's
unprompted rules say (``gateway.session_home.delivery``).

A trigger borrows no committed human input (a brand-new home session has none): its admission rides
``local_automation_v1`` on the home session's own source (:func:`snapshot_home_trigger`), and the home
session is created when the first trigger finds none (:func:`home_source`).
"""
from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from typing import Any, Mapping, Optional

from agent.message_labels import INPUT_SOURCE, trigger_source
from gateway.config import Platform
from gateway.platforms.event import MessageEvent, MessageType
from gateway.session import SessionSource
from gateway.session_contract import AdmissionReceipt
from gateway.session_detached import route_entry
from gateway.session_home.routes import profile_gateway_config
from gateway.session_home.settings import (
    HomeSettings, authority_home_key, home_key, is_home_key, namespace_of, settings_of)
from persistence.core.errors import AuthorityRefusal

PRODUCER = 'home-trigger'
TRIGGER_METADATA = 'home_trigger'  # the trigger's input-source record, on the admitted event


def trigger_identity(key: str, request_id: str) -> str:
    """The admission identity of one fire (*request_id* names the run, e.g. the cron admission's
    ``cron:<job>:<run>``), so a retried fire of the same run dedupes onto the input already queued."""
    return json.dumps([PRODUCER, key, request_id], separators=(',', ':'))


def is_trigger_identity(identity: Any) -> bool:
    try:
        parts = json.loads(identity) if isinstance(identity, str) else None
    except ValueError:
        return False
    return isinstance(parts, list) and len(parts) == 3 and parts[0] == PRODUCER


# ── admission ──────────────────────────────────────────────────────────────────

def _synthesized_source(authority: Any, settings: HomeSettings) -> Optional[SessionSource]:
    """A principal DM source for a home session no input has reached yet: the home channel's platform
    first, else the first mapped platform. A Telegram DM's chat is its user; on platforms where it is
    not, the chat id is only the session's recorded origin: every reply goes where the policy says."""
    config = profile_gateway_config(authority)
    names = [settings.home_channel] if settings.home_channel in settings.principals else []
    for name in [*names, *settings.principals]:
        try:
            platform = Platform(name)
        except ValueError:
            continue
        principal = settings.principals[name]
        channel = config.get_home_channel(platform) if config is not None else None
        chat_id = str(channel.chat_id) if channel is not None and channel.chat_id and name == 'telegram' else principal
        return SessionSource(platform=platform, chat_id=chat_id, chat_type='dm', user_id=principal)
    return None


def home_source(authority: Any, settings: HomeSettings, key: str) -> Optional[SessionSource]:
    """The source the home session's trigger turns run under: the live session's own, else its routing
    entry's recorded origin, else (no home session yet) a principal DM source that starts it."""
    entry = authority.runner.session_store.lookup_by_session_key(key)
    if entry is not None:
        live = authority.sessions.get(authority.logical_owner(entry.session_id))
        if live is not None and live.route == key:
            return live.source
        restored = authority.runner._restored_source(entry)
        if restored is not None:
            return restored
    return _synthesized_source(authority, settings)


async def admit_trigger(authority: Any, text: str, record: Mapping[str, Any], request_id: str,
                        replay: Any = None) -> AdmissionReceipt:
    """Queue *text* into the profile's home session as an input from trigger *record*. Returns the
    admission's ``AdmissionReceipt`` (an existing one for a retried fire; *replay*, an
    ``AdmissionReplay``, says which)."""
    namespace = namespace_of(authority)
    settings = settings_of(namespace)
    if settings is None or not namespace:
        raise AuthorityRefusal('not_found')
    key = home_key(namespace)
    source = home_source(authority, settings, key)
    if source is None or authority.runner.session_store._generate_session_key(source) != key:
        raise AuthorityRefusal('not_found')  # no principal mapped on a platform this gateway serves
    sid, route = await asyncio.to_thread(authority._reserve_route, source)
    ref = authority._publish_route(source, sid, route)
    live = authority.sessions[ref.session_id]
    entry = route_entry(authority, key)
    identity = trigger_identity(key, request_id)
    event = MessageEvent(text=text, message_type=MessageType.TEXT, source=live.source, internal=True,
                         allow_gateway_control=False, message_id=identity,
                         metadata={'gateway_session_key': key, 'gateway_session_id': entry.session_id,
                                   TRIGGER_METADATA: dict(record)})
    return await authority.admit_automation(authority.runner._adapter_for_source(live.source), event, identity,
                                            replay=replay)


def trigger_recovery_route(authority: Any, session_id: str, rows: list, source: Any) -> tuple[Any, str]:
    """``(source, route)`` that boot recovery binds a home session to when every admission it holds is a
    trigger (no DM reached it yet, so there is no native row to take them from): the routing entry's
    origin and the home key. Anything else is ``not_found``, as without a native row."""
    key = authority_home_key(authority)
    entry = authority.runner.session_store.lookup_by_session_key(key) if key else None
    if (key is None or source is None or entry is None or authority.logical_owner(entry.session_id) != session_id or not rows
            or not all(is_trigger_identity(row['request_id']) for row in rows)):
        raise AuthorityRefusal('not_found')
    return source, key


def snapshot_home_trigger(authority: Any, adapter: Any, event: Any, identity: str, entry: Any) -> tuple:
    """The admission payload of a trigger's input into the home session (``snapshot_automation``):
    ``local_automation_v1`` on the home session's own source, the trigger recorded in its descriptor.
    Nothing is borrowed from an earlier input, so a home session with none takes it too."""
    record = event.metadata.get(TRIGGER_METADATA)
    if (not is_home_key(entry.session_key) or not is_trigger_identity(identity) or not isinstance(record, Mapping)
            or record.get('kind') != 'trigger' or not isinstance(record.get('trigger'), str)
            or adapter is None or authority.runner._adapter_for_source(event.source) is not adapter):
        raise AuthorityRefusal('invalid_params')
    descriptor = {'identity': identity, 'owner': authority.logical_owner(entry.session_id),
                  'route': entry.session_key, 'target': entry.session_id,
                  TRIGGER_METADATA: trigger_source(str(record.get('platform')), record['trigger'])}
    return {'text': event.text, 'local_automation_v1': descriptor}, entry


def restore_trigger(event: Any, descriptor: Mapping[str, Any]) -> Any:
    """A restored trigger admission's event carries its trigger again; it expects no reply, so a turn
    that ends on the silence marker stays silent."""
    record = descriptor.get(TRIGGER_METADATA)
    if isinstance(record, Mapping):
        event.metadata[TRIGGER_METADATA] = deepcopy(dict(record))
        event.reply_expected = False
    return event


# ── the input's source ─────────────────────────────────────────────────────────

def unprompted_source(event: Any) -> Optional[dict[str, Any]]:
    """The source record of an input on the home session that no principal sent: the trigger's own,
    or, for another producer's result (a background process, a delegation), one naming that
    producer. None for anything else (a principal's input, any other session)."""
    metadata = getattr(event, 'metadata', None) or {}
    if not getattr(event, 'internal', False) or not is_home_key(metadata.get('gateway_session_key')):
        return None
    record = metadata.get(TRIGGER_METADATA)
    if isinstance(record, Mapping) and record.get('kind') == 'trigger':
        return dict(record)
    origin = event.turn_origin() if hasattr(event, 'turn_origin') else None
    return trigger_source('background', f"background:{origin or 'notification'}")


def trigger_input_metadata(event: Any) -> dict[str, Any]:
    """The user row's display metadata an unprompted home input adds: its source."""
    record = unprompted_source(event)
    return {INPUT_SOURCE: record} if record is not None else {}
