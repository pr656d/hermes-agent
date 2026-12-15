"""A keyed plugin wake into a route an allowed bot spoke last in is authorized as that bot, and a refused
wake is refused before the plugin gets True.

The stored routing origin never keeps ``is_bot``, so in a thread where a teammate bot spoke last it read as
an unlisted person, ``{PLATFORM}_ALLOW_BOTS`` never applied, and every wake was denied at dispatch, after
``inject_message`` had already returned ``True``. That sender's own committed envelope still records the
flag; nothing else is taken from it.
"""

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gateway.config import Platform
from gateway.run import GatewayRunner
from gateway.session import SessionEntry, SessionSource

KEY = "agent:main:discord:thread:7:7"
HOME = Path("/profiles/main")
BOT = "900"  # a teammate bot, admitted by DISCORD_ALLOW_BOTS, never listed in DISCORD_ALLOWED_USERS


def _entry() -> SessionEntry:
    origin = SessionSource(platform=Platform.DISCORD, chat_id="7", chat_type="thread", user_id=BOT,
                           thread_id="7", parent_chat_id="5")
    now = datetime.now()
    return SessionEntry(session_key=KEY, session_id="s-1", created_at=now, updated_at=now, origin=origin,
                        platform=Platform.DISCORD)


def _envelope(*, is_bot: bool, user_id: str = BOT) -> dict:
    return {"source": {"platform": "discord", "chat_id": "7", "chat_name": None, "chat_type": "thread",
                       "user_id": user_id, "user_name": "Teammate", "thread_id": "7", "chat_topic": None,
                       "parent_chat_id": "5", "is_bot": is_bot},
            "route": KEY}


def _runner(monkeypatch, *, envelope, admits):
    entry = _entry()
    runner = object.__new__(GatewayRunner)
    runner.session_store = SimpleNamespace(lookup_by_session_key=lambda key: entry if key == KEY else None)
    runner._async_session_store = SimpleNamespace(_store=runner.session_store,
                                                  lookup_by_session_key=AsyncMock(return_value=entry))
    runner.config = SimpleNamespace(multiplex_profiles=False)
    runner.adapters, runner._profile_adapters = {}, {}
    runner._running, runner._draining, runner._background_tasks = True, False, set()
    runner._restored_source = lambda stored: stored.origin
    runner._served_profile_for_home = lambda home: "main" if home == HOME else None
    runner._delivery_adapter_for = lambda source: None  # dispatch stops after authorization
    asked = []

    def authorize(source, *, allow_adapter_delegation=True):
        asked.append((source.user_id, source.is_bot, allow_adapter_delegation))
        return admits(source)

    runner._is_user_authorized_for_source = authorize
    authority = object()
    import gateway.session_authorities as authorities
    import gateway.session_automation as automation
    monkeypatch.setattr(authorities, "authority_for_home", lambda _runner, home: authority if home == HOME else None)
    def committed(held, stored, *, human_only=False, user_id=None):
        sender = (envelope or {}).get("source", {}).get("user_id")
        return envelope if held is authority and stored is entry and (user_id is None or user_id == sender) else None

    monkeypatch.setattr(automation, "committed_route_envelope", committed)
    return runner, asked


def _bots_only(source):
    return source.is_bot  # DISCORD_ALLOW_BOTS=mentions with no allowlist entry for the bot


def test_a_wake_where_a_bot_spoke_last_is_authorized_as_that_bot(monkeypatch):
    runner, asked = _runner(monkeypatch, envelope=_envelope(is_bot=True), admits=_bots_only)
    assert runner._plugin_session_key_admissible(KEY, plugin_home=HOME, plugin_id="podium") is True
    assert asked == [(BOT, True, False)]  # the stored bot sender; adapter-time grants still do not count


def test_a_wake_today_s_authorization_refuses_is_refused_before_the_plugin_gets_true(monkeypatch):
    runner, asked = _runner(monkeypatch, envelope=_envelope(is_bot=True), admits=lambda source: False)
    assert runner._plugin_session_key_admissible(KEY, plugin_home=HOME, plugin_id="podium") is False
    assert asked == [(BOT, True, False)]


def test_a_person_unlisted_today_is_still_refused(monkeypatch):
    runner, _ = _runner(monkeypatch, envelope=_envelope(is_bot=False), admits=_bots_only)
    assert runner._plugin_session_key_admissible(KEY, plugin_home=HOME, plugin_id="podium") is False


def test_another_sender_s_committed_message_is_never_borrowed(monkeypatch):
    runner, asked = _runner(monkeypatch, envelope=_envelope(is_bot=True, user_id="901"), admits=_bots_only)
    assert runner._plugin_session_key_admissible(KEY, plugin_home=HOME, plugin_id="podium") is False
    assert asked == [(BOT, False, False)]


def test_without_a_committed_sender_the_stored_origin_is_judged(monkeypatch):
    runner, asked = _runner(monkeypatch, envelope=None, admits=_bots_only)
    assert runner._plugin_session_key_admissible(KEY, plugin_home=HOME, plugin_id="podium") is False
    assert asked == [(BOT, False, False)]


@pytest.mark.asyncio
async def test_dispatch_rechecks_with_the_bot_flag(monkeypatch):
    runner, asked = _runner(monkeypatch, envelope=_envelope(is_bot=True), admits=_bots_only)
    # Authorized, then no adapter: False, but only after the bot sender passed authorization.
    assert await runner._dispatch_plugin_message_injection(
        session_key=KEY, content="T3 thread done", plugin_id="podium", plugin_home=HOME) is False
    assert asked == [(BOT, True, False)]
