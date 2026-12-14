"""Telegram call security: webhook secret, silent drops, rate limits, replay protection, token hygiene."""
from __future__ import annotations

import hmac
import json
import logging

import pytest
from conftest import FRIEND, OWNER, STRANGER, TOKEN, talk

from telegram_agent.bot import SECRET_HEADER, WebhookApp, ensure_webhook_secret, run_polling
from telegram_agent.config import Config
from telegram_agent.security import RateLimiter, redact, secrets_equal, valid_secret_token
from telegram_agent.telegram_api import TelegramAPI, TelegramError

SECRET = "s3cret-token_ABCDEFGHIJKLMNOP"


def upd(update_id, user=OWNER, text="/whoami", chat_type="private"):
    return json.dumps({"update_id": update_id, "message": {"message_id": 1, "from": {"id": user, "is_bot": False},
                                                            "chat": {"id": user, "type": chat_type}, "text": text}}).encode()


# ---- webhook secret_token header
def test_webhook_rejects_missing_wrong_and_accepts_right_secret(bot):
    agent, tg, _ = bot
    app = WebhookApp(agent, SECRET)
    assert app.handle("POST", "/webhook", {}, upd(10))[0] == 403
    assert app.handle("POST", "/webhook", {"X-Telegram-Bot-Api-Secret-Token": "wrong"}, upd(10))[0] == 403
    assert app.handle("POST", "/webhook", {"X-Telegram-Bot-Api-Secret-Token": SECRET[:-1]}, upd(10))[0] == 403
    assert not tg.sent  # nothing was processed
    assert app.handle("POST", "/webhook", {"x-telegram-bot-api-secret-token": SECRET}, upd(10))[0] == 200  # header names are case-insensitive
    assert any("owner" in t for _, t in tg.sent)


def test_secret_compare_is_constant_time(monkeypatch):
    calls = []
    real = hmac.compare_digest
    monkeypatch.setattr(hmac, "compare_digest", lambda a, b: (calls.append((a, b)), real(a, b))[1])
    assert secrets_equal(SECRET, SECRET) and not secrets_equal(SECRET, "x" + SECRET[1:])
    assert calls and all(isinstance(a, bytes) and isinstance(b, bytes) for a, b in calls)
    assert not secrets_equal(None, SECRET) and not secrets_equal("", "") and not secrets_equal(SECRET, None)


def test_webhook_other_paths_methods_and_bad_bodies(bot):
    agent, _, _ = bot
    app = WebhookApp(agent, SECRET)
    ok = {SECRET_HEADER: SECRET}
    assert app.handle("GET", "/webhook", ok, b"")[0] == 404
    assert app.handle("POST", "/other", ok, upd(11))[0] == 404
    assert app.handle("POST", "/webhook", ok, b"not json")[0] == 400
    assert app.handle("POST", "/webhook", ok, b"x" * 1_000_001)[0] == 413
    poll_only = WebhookApp(agent, SECRET, webhook_enabled=False)
    assert poll_only.handle("POST", "/webhook", ok, upd(12))[0] == 404


def test_health_is_public_but_leaks_no_ids_or_secrets(bot):
    agent, _, _ = bot
    app = WebhookApp(agent, SECRET)
    code, body = app.handle("GET", "/health", {}, b"")
    text = body.decode()
    assert code == 200 and json.loads(text)["owner_claimed"] is True
    for forbidden in (TOKEN, SECRET, str(OWNER)):
        assert forbidden not in text


def test_webhook_secret_generated_validated_and_persisted(make):
    agent, _, _ = make()
    s1 = ensure_webhook_secret(agent.cfg, agent.store)
    assert valid_secret_token(s1) and len(s1) >= 32
    assert ensure_webhook_secret(agent.cfg, agent.store) == s1
    bad = Config.from_env({"TELEGRAM_BOT_TOKEN": TOKEN, "WEBHOOK_SECRET": "short"})
    with pytest.raises(ValueError):
        ensure_webhook_secret(bad, agent.store.__class__(":memory:"))
    assert not valid_secret_token("has spaces and !! chars 1234567890")


# ---- owner / allowlist only, silent drop
def test_strangers_get_no_reply_at_all(bot):
    agent, tg, _ = bot
    for text in ("/start", "hello", "/buy /v1/nasa/donki", "/verify", "/allow 2002"):
        disp, replies = talk(agent, tg, STRANGER, text)
        assert disp == "dropped" and replies == []
    assert tg.sent == []
    assert agent.store.allowed() == []


def test_allowlisted_user_is_served_but_cannot_use_owner_commands(bot):
    agent, tg, _ = bot
    talk(agent, tg, OWNER, f"/allow {FRIEND}")
    disp, r = talk(agent, tg, FRIEND, "/whoami")
    assert disp == "handled" and "allowed" in r[0]
    for cmd in ("/buy /v1/nasa/donki", "/stop", "/allow 5", "/verify", "/spend"):
        assert "owner only" in talk(agent, tg, FRIEND, cmd)[1][0]
    assert agent.store.allowed() == [FRIEND]
    talk(agent, tg, OWNER, f"/deny {FRIEND}")
    assert talk(agent, tg, FRIEND, "/whoami")[0] == "dropped"


def test_groups_channels_and_bots_are_ignored(bot):
    agent, tg, _ = bot
    assert talk(agent, tg, OWNER, "/whoami", chat_type="group", chat_id=-100)[0] == "ignored"
    assert talk(agent, tg, OWNER, "/whoami", chat_type="supergroup", chat_id=-101)[0] == "ignored"
    assert agent.process_update({"update_id": 777, "message": {"text": "x", "from": {"id": OWNER, "is_bot": True},
                                                                "chat": {"id": OWNER, "type": "private"}}}) == "ignored"
    assert agent.process_update({"update_id": 778}) == "ignored"
    assert agent.process_update("junk") == "ignored"
    assert agent.process_update({"update_id": "1", "message": {}}) == "ignored"
    assert tg.sent == []


# ---- rate limits
def test_rate_limiter_window():
    now = [0.0]
    rl = RateLimiter(3, 10, clock=lambda: now[0])
    assert [rl.allow("a") for _ in range(4)] == [True, True, True, False]
    assert rl.allow("b")  # other chats unaffected
    now[0] = 10.0
    assert rl.allow("a")
    assert rl.should_notify("a") and not rl.should_notify("a")


def test_per_chat_rate_limit_throttles_owner_with_one_notice(make):
    agent, tg, _ = make(RATE_LIMIT_MAX="3", RATE_LIMIT_WINDOW="3600")
    talk(agent, tg, OWNER, "/start")
    tg.sent.clear()
    results = [talk(agent, tg, OWNER, "/whoami") for _ in range(6)]
    assert [d for d, _ in results].count("handled") == 2  # the claim used one slot
    assert [d for d, _ in results].count("ratelimited") == 4
    notices = [t for _, t in tg.sent if "Slow down" in t]
    assert len(notices) == 1


def test_rate_limit_is_per_chat(make):
    agent, tg, _ = make(RATE_LIMIT_MAX="2", RATE_LIMIT_WINDOW="3600")
    talk(agent, tg, OWNER, "/start")
    talk(agent, tg, OWNER, f"/allow {FRIEND}")
    assert talk(agent, tg, OWNER, "/whoami")[0] == "ratelimited"
    assert talk(agent, tg, FRIEND, "/whoami")[0] == "handled"


# ---- replay / duplicate update_id
def test_duplicate_update_id_is_processed_once(bot):
    agent, tg, _ = bot
    u = tg.say(OWNER, "/whoami", update_id=500)
    tg.queue.clear()
    assert agent.process_update(u) == "handled"
    assert agent.process_update(u) == "duplicate"
    assert agent.process_update(json.loads(upd(500, text="/stop"))) == "duplicate"  # same id, different text: still a replay
    assert not agent.store.killed()
    assert len([1 for _, t in tg.sent if "owner" in t]) == 1


def test_stale_update_id_replay_is_rejected_and_survives_restart(bot, make, tmp_path):
    agent, tg, _ = bot
    assert agent.process_update(json.loads(upd(100000))) == "handled"
    assert agent.process_update(json.loads(upd(10))) == "duplicate"  # far behind the newest id: replay
    # a restarted agent with the same database still remembers
    agent2, _, _ = make()
    assert agent2.process_update(json.loads(upd(100000))) == "duplicate"


def test_replay_through_webhook_is_dropped_too(bot):
    agent, tg, _ = bot
    app = WebhookApp(agent, SECRET)
    h = {SECRET_HEADER: SECRET}
    app.handle("POST", "/webhook", h, upd(600))
    n = len(tg.sent)
    assert app.handle("POST", "/webhook", h, upd(600))[0] == 200  # still 200 so Telegram stops retrying
    assert len(tg.sent) == n


# ---- token hygiene
def test_redact_strips_known_secrets_and_token_shapes():
    out = redact(f"failed https://api.telegram.org/bot{TOKEN}/getMe with key abcdef123456", [TOKEN, "abcdef123456"])
    assert TOKEN not in out and "abcdef123456" not in out
    assert "<bot-token>" in redact("x 987654321:AAH-abcdefghijklmnopqrstuvwxyz0123456 y")


def test_telegram_errors_never_contain_the_token():
    def boom(method, url, headers, body, timeout):
        raise OSError(f"connection to {url} failed")
    api = TelegramAPI(TOKEN, fetch=boom)
    with pytest.raises(TelegramError) as ei:
        api.get_me()
    assert TOKEN not in str(ei.value) and "<token>" in str(ei.value)

    from telegram_agent.httpx import HttpResponse
    api2 = TelegramAPI(TOKEN, fetch=lambda *a: HttpResponse(401, {}, json.dumps({"ok": False, "error_code": 401, "description": f"Unauthorized {TOKEN}"}).encode()))
    with pytest.raises(TelegramError) as ei2:
        api2.get_me()
    assert TOKEN not in str(ei2.value)


def test_config_repr_and_logs_do_not_show_secrets(tmp_path, caplog, make):
    cfg = Config.from_env({"TELEGRAM_BOT_TOKEN": TOKEN, "LLM_API_KEY": "sk-secretsecretsecret", "X402_TESTNET_PRIVATE_KEY": "0x" + "ab" * 32,
                           "OWNER_CLAIM_CODE": "claimclaim", "WEBHOOK_SECRET": SECRET})
    text = repr(cfg)
    for s in (TOKEN, "sk-secretsecretsecret", "ab" * 32, "claimclaim", SECRET):
        assert s not in text
    assert TOKEN not in cfg.redact(f"url=https://x/bot{TOKEN}/y")
    caplog.set_level(logging.DEBUG)
    agent, tg, quno = make()
    tg.fail_next_get_updates = 1
    tg.say(OWNER, "/start")
    run_polling(agent, max_cycles=3, sleep=lambda s: None)
    assert TOKEN not in caplog.text
    assert TOKEN not in json.dumps(quno.requests, default=str)  # the token is never sent to Quno or an LLM


def test_polling_logs_scrub_token_from_telegram_errors(make, caplog):
    agent, tg, _ = make()
    caplog.set_level(logging.WARNING)

    def bad(offset=None, timeout=30):
        raise TelegramError(f"getUpdates failed: https://api.telegram.org/bot{TOKEN}/getUpdates")
    tg.get_updates = bad
    run_polling(agent, max_cycles=2, sleep=lambda s: None)
    assert "getUpdates failed" in caplog.text and TOKEN not in caplog.text
