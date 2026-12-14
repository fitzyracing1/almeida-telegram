"""Shared fixtures. Every test runs with the network blocked: any socket connection fails the test."""
from __future__ import annotations

import socket
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from telegram_agent.bot import build_agent  # noqa: E402
from telegram_agent.config import Config  # noqa: E402
from telegram_agent.fakes import FakeQuno, FakeTelegram  # noqa: E402

TOKEN = "123456:TESTTOKEN-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
OWNER, STRANGER, FRIEND = 1001, 2002, 3003


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("test tried to use the network")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def make_env(tmp_path, **over):
    env = {"TELEGRAM_BOT_TOKEN": TOKEN, "AGENT_DB": str(tmp_path / "a.sqlite3"), "AGENT_CALL_LOG": str(tmp_path / "calls.jsonl")}
    env.update(over)
    return env


@pytest.fixture
def make(tmp_path):
    def _make(**over):
        cfg = Config.from_env(make_env(tmp_path, **over))
        tg, quno = FakeTelegram(), FakeQuno()
        agent = build_agent(cfg, api=tg, fetch=quno)
        return agent, tg, quno
    return _make


@pytest.fixture
def bot(make):
    """An agent whose owner (OWNER) has already claimed it."""
    agent, tg, quno = make()
    tg.say(OWNER, "/start")
    for u in tg.get_updates():
        agent.process_update(u)
    tg.sent.clear()
    return agent, tg, quno


def talk(agent, tg, who, text, **kw):
    """Send one message, process it, return the agent's replies to that chat."""
    n = len(tg.sent)
    upd = tg.say(who, text, **kw)
    tg.queue.clear()
    disp = agent.process_update(upd)
    return disp, [t for c, t in tg.sent[n:] if c == (kw.get("chat_id") or who)]
