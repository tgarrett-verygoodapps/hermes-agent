"""Each profile's ``home_session`` settings, registered by key namespace when its authority starts.

Key derivation never reads YAML or the ambient profile: one gateway process serves many profiles, so
the settings are kept per key namespace (``agent:<ns>``), and the home key of a namespace is
``agent:<ns>:home``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Optional

from hermes_cli.config_schema import HomeSessionSection

_SLOT = 'home'
_DEFAULT_WINDOW_MINUTES = 30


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
    active_window_minutes: int = _DEFAULT_WINDOW_MINUTES
    # ids (or names) of the scheduled jobs whose runs are triggers into the home session
    cron_jobs: frozenset[str] = frozenset()
    # names of the webhook routes whose deliveries are triggers into the home session
    webhook_routes: frozenset[str] = frozenset()

    @property
    def active_window_s(self) -> float:
        return self.active_window_minutes * 60.0

    @classmethod
    def from_config(cls, config: Mapping[str, Any] | None) -> HomeSettings:
        section = HomeSessionSection.from_config(config)
        principals = {str(platform).strip().lower(): str(uid).strip()
                      for platform, uid in section.principals.items()
                      if uid is not None and str(uid).strip()}
        window = section.active_window_minutes
        return cls(enabled=section.enabled, principals=MappingProxyType(principals),
                   home_channel=str(section.home_channel or '').strip().lower(),
                   active_window_minutes=window if window >= 0 else _DEFAULT_WINDOW_MINUTES,
                   cron_jobs=_names(section.cron_jobs), webhook_routes=_names(section.webhook_routes))


def _names(value: list[str]) -> frozenset[str]:
    """A configured list of names, blanks dropped."""
    return frozenset(str(name).strip() for name in value if str(name).strip())


# key namespace (``agent:<ns>``) -> that profile's settings. Keyed by namespace, never by the
# ambient profile: one gateway process serves many profiles.
_SETTINGS: dict[str, HomeSettings] = {}
# session authority profile id (its home path) -> the key namespace its sessions use
_NAMESPACES: dict[str, str] = {}


def register_profile(profile_id: str, namespace: str, settings: HomeSettings) -> None:
    """Record that authority *profile_id* keys its sessions under *namespace*, with *settings*; a
    profile with the switch off is simply not routed."""
    _NAMESPACES[profile_id] = namespace
    if settings.enabled:
        _SETTINGS[namespace] = settings
    else:
        _SETTINGS.pop(namespace, None)


def settings_of(namespace: Optional[str]) -> Optional[HomeSettings]:
    """*namespace*'s settings, or None when its switch is off."""
    return _SETTINGS.get(namespace) if namespace else None


def namespace_of(authority: Any) -> Optional[str]:
    """The key namespace of the profile *authority* serves (``gateway.session_home.profile``)."""
    return _NAMESPACES.get(str(getattr(authority, 'profile_id', '')))


def authority_settings(authority: Any) -> Optional[HomeSettings]:
    """The settings of the profile *authority* serves, or None when its switch is off."""
    return settings_of(namespace_of(authority))


def authority_home_key(authority: Any) -> Optional[str]:
    """The home key of *authority*'s profile, or None when it has no registered namespace."""
    namespace = namespace_of(authority)
    return home_key(namespace) if namespace else None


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
