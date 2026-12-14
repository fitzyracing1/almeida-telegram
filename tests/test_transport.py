"""Long polling, webhook startup, Telegram API client, config, SQLite store and the scripted demo."""
from __future__ import annotations

import json
import threading

import pytest
from conftest import OWNER, STRANGER, TOKEN, make_env

from telegram_agent import __main__ as cli
from telegram_agent.bot import WebhookApp, build_agent, main, run_polling
from telegram_agent.config import Config
from telegram_agent.fakes import FakeQuno, FakeTelegram
from telegram_agent.httpx import HttpResponse
from telegram_agent.store import Store
from telegram_agent.telegram_api import TelegramAPI, TelegramError, split_message


def test_polling_processes_updates_persists_offset_and_deletes_webhook(make):
    agent, tg, _ = make()
    tg.say(OWNER, "/start"); tg.say(OWNER, "/whoami"); tg.say(STRANGER, "psst")
    assert run_polling(agent, max_cycles=1) == 3
    assert "deleteWebhook" in tg.calls
    assert agent.store.owner() == OWNER and any("owner" in t for _, t in tg.sent) and all(c == OWNER for c, _ in tg.sent)
    off = int(agent.store.get("poll_offset"))
    agent2, tg2, _ = make()
    tg2.say(OWNER, "/whoami", update_id=off - 1)  # redelivered after restart
    run_polling(agent2, max_cycles=1)
    assert tg2.sent == []  # dropped as a duplicate


def test_polling_backs_off_on_errors_and_keeps_going(make):
    agent, tg, _ = make()
    tg.fail_next_get_updates = 2
    tg.say(OWNER, "/start")
    sleeps = []
    assert run_polling(agent, max_cycles=4, sleep=sleeps.append) == 1
    assert sleeps == [1.0, 2.0]


def test_polling_stops_on_event(make):
    agent, _, _ = make()
    ev = threading.Event(); ev.set()
    assert run_polling(agent, stop=ev) == 0


def test_one_bad_update_does_not_stop_the_loop(make):
    agent, tg, _ = make()
    tg.queue.extend([{"update_id": 5, "message": "bad"}, tg.say(OWNER, "/start")])
    tg.queue.pop()  # say() queued it once already
    tg.queue.insert(1, {"update_id": 6, "message": {"text": "/start", "from": {"id": OWNER}, "chat": {"id": OWNER, "type": "private"}}})
    assert run_polling(agent, max_cycles=1) >= 2 and agent.store.owner() == OWNER


def test_main_webhook_mode_registers_secret(monkeypatch, tmp_path):
    import telegram_agent.bot as botmod
    tg = FakeTelegram()
    monkeypatch.setattr(botmod, "TelegramAPI", lambda *a, **k: tg)
    served = {}
    monkeypatch.setattr(botmod, "serve", lambda app, port, host="0.0.0.0": served.update(app=app, port=port))
    monkeypatch.setattr(threading.Event, "wait", lambda self, *a: True)
    env = make_env(tmp_path, TELEGRAM_MODE="webhook", WEBHOOK_URL="https://agent.example.com/", PORT="8080")
    assert main(env) == 0
    assert tg.webhook["url"] == "https://agent.example.com/webhook" and len(tg.webhook["secret_token"]) >= 32
    assert served["port"] == 8080 and isinstance(served["app"], WebhookApp)
    # the secret Telegram will send back is the one the app enforces
    code = served["app"].handle("POST", "/webhook", {"X-Telegram-Bot-Api-Secret-Token": tg.webhook["secret_token"]}, b"{}")[0]
    assert code == 200
    assert served["app"].handle("POST", "/webhook", {}, b"{}")[0] == 403


def test_main_requires_token_and_a_webhook_url(tmp_path, capsys):
    assert main({}) == 2 and "TELEGRAM_BOT_TOKEN" in capsys.readouterr().out


def test_main_startup_error_does_not_print_secrets(monkeypatch, tmp_path, capsys):
    import telegram_agent.bot as botmod

    def boom(*a, **k):
        raise RuntimeError(f"bad {TOKEN}")
    monkeypatch.setattr(botmod, "build_agent", boom)
    assert main(make_env(tmp_path)) == 1
    out = capsys.readouterr().out
    assert TOKEN not in out and "startup failed" in out


def test_telegram_api_client_shapes_requests(tmp_path):
    seen = []

    def fetch(method, url, headers, body, timeout):
        seen.append((method, url, json.loads(body)))
        return HttpResponse(200, {}, json.dumps({"ok": True, "result": [{"update_id": 1}] if "getUpdates" in url else {"id": 1, "username": "b"}}).encode())
    api = TelegramAPI(TOKEN, "https://api.telegram.org", fetch)
    assert api.get_me()["username"] == "b"
    assert api.get_updates(offset=7, timeout=5) == [{"update_id": 1}]
    api.send_message(5, "hi"); api.set_webhook("https://x/webhook", "S" * 20); api.delete_webhook()
    methods = [u.rsplit("/", 1)[1] for _, u, _ in seen]
    assert methods == ["getMe", "getUpdates", "sendMessage", "setWebhook", "deleteWebhook"]
    assert seen[1][2] == {"offset": 7, "timeout": 5, "allowed_updates": ["message"]}
    assert seen[3][2]["secret_token"] == "S" * 20
    with pytest.raises(TelegramError):
        TelegramAPI("")


def test_long_messages_are_split():
    parts = split_message("line\n" * 2000)
    assert len(parts) > 1 and all(len(p) <= 4096 for p in parts) and "".join(parts).replace("\n", "") == "line" * 2000
    assert split_message("x" * 10000)[0] == "x" * 4096 and split_message("") == ["(empty)"]


def test_config_parsing_and_validation():
    c = Config.from_env({"OWNER_CHAT_ID": "42", "SPEND_CAP_PER_CALL_USD": "$0.10", "TELEGRAM_MODE": "webhook", "RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app",
                         "OPENAI_BASE_URL": "https://api.example/v1/", "PORT": "9"})
    assert c.owner_chat_id == 42 and str(c.cap_per_call_usd) == "0.10" and c.webhook_url == "https://x.up.railway.app"
    assert c.llm_base_url == "https://api.example/v1" and c.payment_backend == "dry-run" and c.port == 9
    for bad in ({"OWNER_CHAT_ID": "abc"}, {"TELEGRAM_MODE": "carrier-pigeon"}, {"SPEND_CAP_TOTAL_USD": "lots"}, {"SPEND_CAP_PER_DAY_USD": "-1"}):
        with pytest.raises(ValueError):
            Config.from_env(bad)


def test_store_persists_and_prunes(tmp_path):
    p = str(tmp_path / "s.sqlite3")
    s = Store(p); s.add_message(1, "user", "a"); s.set_owner(9); s.allow(5); s.close()
    s2 = Store(p)
    assert s2.history(1) == [{"role": "user", "content": "a"}] and s2.owner() == 9 and s2.allowed() == [5]
    for i in range(1, 30):
        assert s2.mark_update_seen(i, keep=10)
    assert s2.mark_update_seen(29, keep=10) is False and s2.mark_update_seen(3, keep=10) is False


def test_cli_graph_verify_and_check(tmp_path, capsys, monkeypatch, bot):
    agent, _, _ = bot
    agent.quno.catalog()
    monkeypatch.setenv("AGENT_CALL_LOG", str(agent.calllog.path))
    assert cli.cli(["verify"]) == 0 and "OK" in capsys.readouterr().out
    assert cli.cli(["graph"]) == 0 and "quno:/v1/catalog" in capsys.readouterr().out
    assert cli.cli(["graph", "--mermaid"]) == 0 and "graph LR" in capsys.readouterr().out
    agent.calllog.path.write_text(agent.calllog.path.read_text().replace("catalog", "cat", 1))
    assert cli.cli(["verify"]) == 1
    assert cli.cli(["nope"]) == 2


def test_scripted_demo_runs_clean(capsys):
    from telegram_agent.demo import run_demo
    assert run_demo() == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "FAILED VERIFICATION" in out and "dropped" in out and "payment headers sent to Quno: 0" in out
    assert "123456:DEMO" not in out
