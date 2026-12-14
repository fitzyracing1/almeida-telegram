"""A scripted local run against the fake Telegram API and a fake Quno. No network, no keys, no payments."""
from __future__ import annotations

import tempfile
from pathlib import Path

from .bot import WebhookApp, build_agent, ensure_webhook_secret, run_polling
from .calllog import build_graph, render_graph
from .config import Config
from .fakes import FakeQuno, FakeTelegram

OWNER, STRANGER = 4242, 666


def run_demo() -> int:
    with tempfile.TemporaryDirectory() as d:
        env = {"TELEGRAM_BOT_TOKEN": "123456:DEMO-not-a-real-token-0000000000000000", "AGENT_DB": f"{d}/agent.sqlite3",
               "AGENT_CALL_LOG": f"{d}/calls.jsonl", "OWNER_CLAIM_CODE": ""}
        cfg = Config.from_env(env)
        tg, quno = FakeTelegram(), FakeQuno()
        agent = build_agent(cfg, api=tg, fetch=quno)

        def turn(who: int, text: str, label: "str | None" = None, update_id: "int | None" = None) -> None:
            before = len(tg.sent)
            tg.say(who, text, update_id=update_id)
            disp = [agent.process_update(u) for u in tg.get_updates()]
            name = label or ("owner" if who == OWNER else "stranger")
            print(f"[{name}] {text}")
            new = tg.sent[before:]
            for _, t in new:
                for line in t.splitlines() or [""]:
                    print(f"   agent> {line}")
            if not new:
                print(f"   (no reply: {disp[0]})")

        print("== local run against the FAKE Telegram API and FAKE Quno (no network, no payments) ==")
        turn(STRANGER, "hello?", "stranger, before anyone owns the bot")
        turn(OWNER, "/start", "owner (first /start claims the bot)")
        turn(STRANGER, "/buy /v1/nasa/donki", "stranger, after the claim")
        turn(OWNER, "hi")
        turn(OWNER, "what did I just say")
        turn(OWNER, "show me the catalog")
        turn(OWNER, "/quote /v1/nasa/donki")
        turn(OWNER, "/buy /v1/nasa/donki")
        turn(OWNER, "/spend")
        turn(OWNER, "/stop")
        turn(OWNER, "/buy /v1/nasa/donki")
        turn(OWNER, "/resume")
        dup = tg.say(OWNER, "/health")
        tg.queue.clear()  # delivered directly below, not via polling
        agent.process_update(dup)
        print("[replay] the same update_id /health delivered twice ->", agent.process_update(dup))
        turn(OWNER, "/verify")
        print("\n== webhook mode: secret_token check ==")
        secret = ensure_webhook_secret(cfg, agent.store)
        app = WebhookApp(agent, secret)
        body = b'{"update_id": 200, "message": {"text": "/whoami", "from": {"id": 4242}, "chat": {"id": 4242, "type": "private"}}}'
        print("POST /webhook without the secret header ->", app.handle("POST", "/webhook", {}, body)[0])
        print("POST /webhook with a wrong secret       ->", app.handle("POST", "/webhook", {"X-Telegram-Bot-Api-Secret-Token": "x" * 32}, body)[0])
        print("POST /webhook with the right secret     ->", app.handle("POST", "/webhook", {"X-Telegram-Bot-Api-Secret-Token": secret}, body)[0])
        print("\n== tamper-evident call log ==")
        log = Path(cfg.call_log)
        print("verify:", agent.calllog.verify())
        text = log.read_text().replace('"status":200', '"status":201', 1)
        log.write_text(text)
        print("after editing one entry by hand, /verify says:")
        turn(OWNER, "/verify")
        print("\n== call graph (compatible with agent-call-system / quno-calls) ==")
        print(render_graph(build_graph(agent.calllog.events())))
        print("\nrequests the fake Quno saw carried X-Agent-Id:", sorted({r["headers"].get("x-agent-id") for r in quno.requests if r['headers'].get('x-agent-id')}))
        print("payment headers sent to Quno:", sum(1 for r in quno.requests if "payment-signature" in r["headers"]))
    return 0
