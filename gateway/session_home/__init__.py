"""The home session: one conversation per profile that the principal's inputs on every surface land in.

With ``home_session.enabled`` on for a profile, a DM from the principal (the user id
``home_session.principals`` maps for that platform) runs in the profile's home session instead of
its per-chat one, as do the apps attached to it and the scheduled jobs and webhook routes the profile
opts in as triggers. Each response goes where the response-target policy says. Group chats, threads
outside the principal's DM and DMs from anyone else keep their per-origin sessions. With the switch
off nothing here changes a key, a prompt or ``tools[]``.

The routing lives in :func:`gateway.session.build_session_key`, the one place every key builder
already agrees on: for a principal DM it answers the profile's home key ``agent:<ns>:home``. From
there the existing machinery does the rest: the home pointer IS the routing entry of the home key
(its first message creates an empty session; compression moves the entry onto the child); each
profile's keys live in its own namespace and state.db; the per-origin key is never derived for a
principal DM. The key carries no platform slot, so readers that parse a chat out of a key
(``gateway.run._parse_session_key``) find none: nothing addressed only by the key is delivered.

Modules (callers import from them; this facade exports nothing):

- ``settings``: each profile's ``home_session`` section, registered by key namespace; home keys.
- ``profile``: registering a profile's section when its session authority starts.
- ``routing``: which inputs run on the home key (:func:`~gateway.session_home.routing.home_route_of`).
- ``surface``: the ``Surface`` value, a source's surface, app surfaces.
- ``app``: app clients as surfaces (their inputs' and commands' sources, following ``/new``).
- ``activity``: the principal's last input per surface, kept in ``state_meta``.
- ``folded``: the inputs a turn took in (its opener, then each steer or redirect folded in).
- ``labels``: recording each input's source and arming each turn's response target.
- ``policy``: the pure response-target policy.
- ``routes``: how a response reaches a surface, the home channel included.
- ``turn``: the home turn an execution runs.
- ``target``: the agent's own choice of target (the ``home_session`` toolset).
- ``delivery``: planning, sending and recording each home-session reply.
- ``env``: the surface "here" means for a turn's session variables.
- ``prompt``: a context block and agent identity that stay the same on every surface.
- ``media``: durable copies of home-session attachments, voice notes marked.
- ``history``: which sessions have been the home session (``/resume``, the apps' default).
- ``commands``: slash commands from app surfaces; ``/resume`` on the home session.
- ``trigger``: admitting a one-way input into the home session; ``cron``, ``webhook``: its producers.
- ``rotation``: queued triggers following the home session to a fresh one on ``/new``.
"""
