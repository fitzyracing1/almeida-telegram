"""Wiring and transports: long polling and webhook mode, plus a small /health endpoint."""
from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Mapping

from .agent import COMMANDS, Agent
from .calllog import CallLog, clean_agent_id
from .config import Config
from .httpx import Fetcher, urllib_fetch
from .llm import make_llm
from .payments import SpendPolicy, make_backend
from .quno import QunoClient
from .security import redact, secrets_equal, valid_secret_token
from .store import Store
from .telegram_api import TelegramAPI, TelegramError

log = logging.getLogger("telegram_agent")
MAX_BODY = 1_000_000
SECRET_HEADER = "x-telegram-bot-api-secret-token"


def build_agent(cfg: Config, api: Any = None, fetch: Fetcher = urllib_fetch, store: "Store | None" = None) -> Agent:
    api = api or TelegramAPI(cfg.token, cfg.telegram_api_base, fetch)
    store = store or Store(cfg.db_path)
    agent_id = clean_agent_id(cfg.agent_id or "telegram:" + str(api.get_me().get("username") or "agent"))
    calllog = CallLog(cfg.call_log, agent_id, store)
    backend = make_backend(cfg.payment_backend, cfg.testnet_private_key)
    policy = SpendPolicy(store, backend.name, cfg.cap_per_call_usd, cfg.cap_per_day_usd, cfg.cap_total_usd, env_kill=cfg.kill_switch)
    quno = QunoClient(cfg.quno_base_url, fetch, backend, policy, calllog, store)
    llm = make_llm(cfg.llm_base_url, cfg.llm_api_key, cfg.llm_model, fetch, calllog)
    agent = Agent(cfg, api, store, llm, quno, calllog, policy)
    agent.bot_username = str(api.get_me().get("username") or "")  # type: ignore[attr-defined]
    return agent


# ------------------------------------------------------------------ long polling
def run_polling(agent: Agent, stop: "threading.Event | None" = None, max_cycles: "int | None" = None,
                sleep: Callable[[float], None] = time.sleep, poll_timeout: int = 30) -> int:
    """Poll getUpdates until stop is set. Returns the number of updates seen. Errors back off and never expose the token."""
    stop = stop or threading.Event()
    try:
        agent.api.delete_webhook()  # polling and webhooks are mutually exclusive on Telegram's side
    except TelegramError as e:
        log.warning("deleteWebhook failed: %s", e)
    offset = int(agent.store.get("poll_offset") or 0) or None
    seen, cycles, backoff = 0, 0, 1.0
    while not stop.is_set() and (max_cycles is None or cycles < max_cycles):
        cycles += 1
        try:
            updates = agent.api.get_updates(offset=offset, timeout=poll_timeout)
            backoff = 1.0
        except TelegramError as e:
            log.warning("getUpdates failed: %s", redact(str(e), [agent.cfg.token]))
            sleep(backoff)
            backoff = min(backoff * 2, 60.0)
            continue
        for upd in updates:
            seen += 1
            try:
                agent.process_update(upd)
            except Exception as e:  # noqa: BLE001
                log.warning("update failed: %s", type(e).__name__)
            if isinstance(upd.get("update_id"), int):
                offset = upd["update_id"] + 1
                agent.store.set("poll_offset", str(offset))
    return seen


# ------------------------------------------------------------------ webhook
def ensure_webhook_secret(cfg: Config, store: Store) -> str:
    """The secret_token Telegram sends back in X-Telegram-Bot-Api-Secret-Token. Generated and stored if not provided."""
    sec = cfg.webhook_secret or store.get("webhook_secret") or secrets.token_urlsafe(32)
    if not valid_secret_token(sec):
        raise ValueError("WEBHOOK_SECRET must be 16-256 characters of A-Z a-z 0-9 _ -")
    store.set("webhook_secret", sec)
    return sec


class WebhookApp:
    """Transport-independent request handler (so it can be tested without sockets)."""

    def __init__(self, agent: Agent, secret: str, webhook_enabled: bool = True) -> None:
        self.agent, self._secret, self.webhook_enabled = agent, secret, webhook_enabled

    def health(self) -> dict:
        a = self.agent
        return {"ok": True, "bot": getattr(a, "bot_username", ""), "mode": "webhook" if self.webhook_enabled else "poll",
                "owner_claimed": a.owner_id() is not None, "llm": a.llm.name, "payments": a.policy.backend,
                "kill_switch": a.policy.killed(), "updates_handled": a.handled}

    def handle(self, method: str, path: str, headers: Mapping[str, str], body: bytes) -> tuple[int, bytes]:
        h = {k.lower(): v for k, v in headers.items()}
        if method == "GET" and path == "/health":
            return 200, json.dumps(self.health()).encode()
        if not (self.webhook_enabled and method == "POST" and path == "/webhook"):
            return 404, b""
        if not secrets_equal(h.get(SECRET_HEADER), self._secret):  # constant-time; missing header never matches
            return 403, b""
        if len(body) > MAX_BODY:
            return 413, b""
        try:
            update = json.loads(body)
        except ValueError:
            return 400, b""
        try:
            self.agent.process_update(update)
        except Exception as e:  # noqa: BLE001
            log.warning("update failed: %s", type(e).__name__)
        return 200, b"ok"  # always 200 once authenticated, so Telegram does not retry-flood us


def serve(app: WebhookApp, port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _run(self, method: str) -> None:
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if 0 <= n <= MAX_BODY + 1 else b""
            status, out = app.handle(method, self.path.split("?", 1)[0], dict(self.headers.items()), body)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self) -> None:  # noqa: N802
            self._run("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._run("POST")

        def log_message(self, *a: Any) -> None:  # never log request lines (they can carry paths/headers)
            pass

    srv = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main(env: "Mapping[str, str] | None" = None) -> int:
    cfg = Config.from_env(env)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not cfg.token:
        print("TELEGRAM_BOT_TOKEN is not set. Create a bot with @BotFather (send /newbot) and set the token as an env var.")
        return 2
    try:
        agent = build_agent(cfg)
    except Exception as e:  # noqa: BLE001
        print("startup failed:", redact(f"{type(e).__name__}: {e}", [cfg.token, cfg.testnet_private_key]))
        return 1
    me = agent.api.get_me()
    log.info("agent %s online as @%s (mode=%s, payments=%s, llm=%s)", agent.calllog.agent_id, me.get("username"),
             cfg.mode, agent.policy.backend, agent.llm.name)
    try:
        agent.api.set_my_commands(COMMANDS)
    except TelegramError:
        pass
    secret = ensure_webhook_secret(cfg, agent.store)
    app = WebhookApp(agent, secret, webhook_enabled=cfg.mode == "webhook")
    if cfg.port or cfg.mode == "webhook":
        serve(app, cfg.port or 8080)
    if cfg.mode == "webhook":
        if not cfg.webhook_url:
            print("webhook mode needs WEBHOOK_URL (public https URL) or RAILWAY_PUBLIC_DOMAIN")
            return 2
        agent.api.set_webhook(cfg.webhook_url + "/webhook", secret)
        log.info("webhook set; waiting for updates")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        return 0
    try:
        run_polling(agent)
    except KeyboardInterrupt:
        pass
    return 0
