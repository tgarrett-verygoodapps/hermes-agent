"""The home session: one conversation per profile that the principal's DMs on every platform land in.

With ``home_session.enabled`` on for a profile, a DM from the principal (the user id
``home_session.principals`` maps for that platform) runs in the profile's home session instead of
its per-chat one, and the reply goes back to the DM it came from. Group chats, threads outside the
principal's DM and DMs from anyone else keep their per-origin sessions. With the switch off nothing
here changes a key.

The routing lives in :func:`gateway.session.build_session_key`, the one place every key builder
(adapter busy guard, runner, store, authority FIFO, envelope route) already agrees on: for a
principal DM it answers the profile's home key ``agent:<ns>:home`` (:func:`home_route_of`). From
there the existing machinery does the rest:

* the home pointer IS the routing entry of the home key: its first message creates an empty
  session, and compression moves the entry onto the child (``SessionStore.adopt_compression_child``),
  so the child inherits the pointer;
* each profile's keys live in its own namespace and state.db, so two profiles never share one;
* the per-origin key is never derived for a principal DM, so its per-chat session gets no row;
* delivery resolves the adapter from each row's own source (``_adapter_for_source``), so a reply
  goes back to the DM that sent it, whichever platform the home session last heard from.

The key carries no platform slot, so readers that parse a chat out of a key
(``gateway.run._parse_session_key``) find none: nothing addressed only by the key is delivered.

Settings are registered per key namespace when a profile's session authority starts
(:func:`register_profile`), read from that profile's own ``config.yaml``; key derivation never reads
YAML or the ambient profile.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Optional

from gateway.session_identity import receiving_bridge_home
from gateway.whatsapp_identity import canonical_whatsapp_identifier

_SLOT = 'home'


@dataclass(frozen=True)
class HomeSettings:
    """One profile's ``home_session`` section, parsed."""

    enabled: bool = False
    # platform value -> the principal's user id on that platform
    principals: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    # the platform whose ``platforms.<p>.home_channel`` a response falls back to ("" = the first
    # principal platform that has one)
    home_channel: str = ''
    # a surface the principal sent an input from within this long counts as active (trigger output)
    active_window_minutes: float = 30.0
    # names or ids of the scheduled jobs whose runs are triggers into the home session
    cron_jobs: frozenset[str] = frozenset()
    # names of the webhook routes whose deliveries are triggers into the home session
    webhook_routes: frozenset[str] = frozenset()

    def runs_cron_job(self, job: Mapping[str, Any]) -> bool:
        """Whether scheduled *job* is opted in (named here by its id or its name)."""
        names = {str(job.get(key) or '').strip() for key in ('id', 'name')} - {''}
        return bool(names & self.cron_jobs)

    @classmethod
    def from_config(cls, config: Mapping[str, Any] | None) -> HomeSettings:
        from hermes_cli.config_schema import HomeSessionSection
        section = HomeSessionSection.from_config(config)
        principals = {str(platform).strip().lower(): str(uid).strip()
                      for platform, uid in section.principals.items()
                      if uid is not None and str(uid).strip()}
        window = section.active_window_minutes
        return cls(enabled=section.enabled, principals=MappingProxyType(principals),
                   home_channel=str(section.home_channel or '').strip().lower(),
                   active_window_minutes=float(window) if isinstance(window, (int, float)) and window >= 0 else 30.0,
                   cron_jobs=_names(section.cron_jobs), webhook_routes=_names(section.webhook_routes))


def _names(value: Any) -> frozenset[str]:
    """A configured list of names, blanks dropped; anything but a list names nothing."""
    items = value if isinstance(value, (list, tuple)) else ()
    return frozenset(str(name).strip() for name in items if str(name).strip())


# key namespace (``agent:<ns>``) -> that profile's settings. Keyed by namespace, never by the
# ambient profile: one gateway process serves many profiles.
_SETTINGS: dict[str, HomeSettings] = {}
# session authority profile id (its home path) -> the key namespace its sessions use
_NAMESPACES: dict[str, str] = {}


def register_profile(namespace: str, settings: HomeSettings) -> None:
    """Record *namespace*'s settings; a profile with the switch off is simply not routed."""
    if settings.enabled:
        _SETTINGS[namespace] = settings
    else:
        _SETTINGS.pop(namespace, None)


def settings_of(namespace: Optional[str]) -> Optional[HomeSettings]:
    """*namespace*'s settings, or None when its switch is off."""
    return _SETTINGS.get(namespace) if namespace else None


def namespace_of(authority: Any) -> Optional[str]:
    """The key namespace of the profile *authority* serves (registered by :func:`register_authority`)."""
    return _NAMESPACES.get(str(getattr(authority, 'profile_id', '')))


def webhook_route_opted_in(route: str) -> bool:
    """Whether any profile this process serves names webhook *route* in ``home_session.webhook_routes``
    (a cheap pre-check: which profile a delivery belongs to is only known once it is routed)."""
    return any(route in settings.webhook_routes for settings in _SETTINGS.values())


def home_key(namespace: str) -> str:
    """The home session's routing key in *namespace*."""
    return f'{namespace}:{_SLOT}'


def enabled_home_keys() -> tuple[str, ...]:
    """The home key of every profile this process serves with the switch on. A profile's sessions
    live in its own state.db, so in any one store at most one of them names a session."""
    return tuple(home_key(namespace) for namespace in sorted(_SETTINGS))


def settings_for(key: Any) -> Optional[HomeSettings]:
    """The settings of the profile whose home key *key* is, else None."""
    return _SETTINGS.get(key.rsplit(':', 1)[0]) if is_home_key(key) else None


def is_home_key(key: Any) -> bool:
    parts = key.split(':') if isinstance(key, str) else ()
    return len(parts) == 3 and parts[0] == 'agent' and parts[2] == _SLOT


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
    settings = _SETTINGS.get(namespace)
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


def register_authority(runner: Any, name: str, authority: Any) -> None:
    """Read profile *name*'s ``home_session`` section (its own ``config.yaml``, through *authority*)
    and register it under the namespace its keys use: ``agent:main`` on a standalone gateway,
    ``agent:<name>`` multiplexed (``RoutingIdentity.session_key_profile``)."""
    from gateway.session import _session_key_namespace
    from gateway.session_policy import profile_config
    multiplexed = bool(getattr(getattr(runner, 'config', None), 'multiplex_profiles', False))
    namespace = _session_key_namespace(name if multiplexed else None)
    _NAMESPACES[str(authority.profile_id)] = namespace
    register_profile(namespace, HomeSettings.from_config(profile_config(authority)))


def row_adapter(runner: Any, route: str, row_source: Any, adapter: Any) -> Any:
    """The adapter a queued row on *route* must still reach. A per-origin route has one chat, so
    the session's adapter (*adapter*) answers it; the home route takes rows from DMs on several
    platforms, so each row is checked against the adapter of the DM that sent it."""
    return runner._adapter_for_source(row_source) if is_home_key(route) else adapter
