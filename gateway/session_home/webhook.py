"""Webhook routes as triggers into the home session.

A route is a trigger when the routed profile's ``home_session.webhook_routes`` names it: each delivery
is queued into the home session (``gateway.session_home.trigger``) instead of getting a session of its
own, and the route's ``deliver`` / ``mirror_to_session`` options do not apply to it.

Opting a route in declares its content to be the principal's own (a voice-note pipeline from the
principal's wearable, say): it becomes an input with the home session's memory and tools. A route that
carries text anyone else wrote (a third-party service, an email relay) must never be opted in.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from agent.message_labels import trigger_source
from gateway.platforms.event import MessageEvent, MessageType
from gateway.platforms.webhook_ingress import producer_scope
from gateway.session_automation import AdmissionReplay
from gateway.session_home.settings import authority_settings, webhook_route_opted_in
from gateway.session_home.trigger import admit_trigger

logger = logging.getLogger(__name__)


def webhook_trigger_name(route: str) -> str:
    return 'webhook:' + route


async def admit_webhook_trigger(adapter: Any, source: Any, prompt: str, route: str,
                                delivery_id: str) -> Optional[str]:
    """Queue one delivery of webhook *route* into its profile's home session when that profile opts the
    route in: ``"accepted"`` / ``"duplicate"`` (a provider retry of a queued delivery), else None (not
    a trigger: the delivery takes its ordinary path). *source* is the delivery's admission source;
    routing it (``producer_scope``) names the profile, exactly as the ordinary admission would.
    Refusals propagate (the caller answers a retryable error)."""
    if not webhook_route_opted_in(route):
        return None
    probe = MessageEvent(text=prompt, message_type=MessageType.TEXT, source=source, message_id=delivery_id,
                         allow_gateway_control=False)
    async with producer_scope(adapter, probe) as authority:
        settings = authority_settings(authority)
        if settings is None or route not in settings.webhook_routes:
            return None
        replay = AdmissionReplay()
        name = webhook_trigger_name(route)
        await admit_trigger(authority, prompt, trigger_source('webhook', name), f'{name}:{delivery_id}', replay)
    logger.info("[webhook] delivery %s on route %s queued into the home session", delivery_id, route)
    return 'duplicate' if replay.created is False else 'accepted'
