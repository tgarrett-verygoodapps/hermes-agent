"""Which inputs run in the home session: the principal's personal DMs, keyed ``agent:<ns>:home``.

``gateway.session.build_session_key`` asks :func:`home_route_of` before anything else derives a key,
so every key builder (adapter busy guard, runner, store, authority FIFO, envelope route) agrees.
"""
from __future__ import annotations

from typing import Any, Optional

from gateway.session_home.settings import home_key, is_home_key, settings_of
from gateway.session_identity import receiving_bridge_home
from gateway.whatsapp_identity import canonical_whatsapp_identifier

# Sources keyed "dm" whose chat is not one person's (mirrors gateway.session._BROADCAST_DM_PLATFORMS).
_NOT_PERSONAL_DM_PLATFORMS = frozenset({'ntfy', 'raft', 'a2a'})


def _ids(source: Any, platform: str, *ids: Any) -> set[str]:
    """*ids* as given plus, on WhatsApp, their canonical form (phone, JID and LID aliases match)."""
    found = {str(uid) for uid in ids if uid}
    if platform == 'whatsapp':
        found |= {canonical_whatsapp_identifier(uid, receiving_bridge_home(source)) for uid in set(found)}
    return found - {''}


def home_route_of(source: Any, namespace: str) -> Optional[str]:
    """The home key *source* runs under, or None when it keeps its per-origin key: the profile's
    switch is on, it is a personal DM (a thread inside it included), and its sender is the
    principal mapped for its platform."""
    settings = settings_of(namespace)
    if settings is None or getattr(source, 'chat_type', None) != 'dm' or getattr(source, 'shared_session', False):
        return None
    platform = getattr(getattr(source, 'platform', None), 'value', None)
    if not isinstance(platform, str) or platform in _NOT_PERSONAL_DM_PLATFORMS:
        return None
    principal = settings.principals.get(platform)
    sender = _ids(source, platform, getattr(source, 'user_id', None), getattr(source, 'user_id_alt', None))
    if principal is None or not _ids(source, platform, principal) & sender:
        return None
    return home_key(namespace)


def row_adapter(runner: Any, route: str, row_source: Any, adapter: Any) -> Any:
    """The adapter a queued row on *route* must still reach. A per-origin route has one chat, so
    the session's adapter (*adapter*) answers it; the home route takes rows from DMs on several
    platforms, so each row is checked against the adapter of the DM that sent it."""
    return runner._adapter_for_source(row_source) if is_home_key(route) else adapter
