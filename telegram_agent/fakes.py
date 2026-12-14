"""In-memory fakes: a fake Telegram Bot API, a fake Quno (x402 402 challenges), and a fake OpenAI-compatible LLM.
Used by the tests and by `python -m telegram_agent demo`. None of them touch the network."""
from __future__ import annotations

import base64
import json
from typing import Any

from .httpx import HttpResponse
from .telegram_api import TelegramError, split_message

ADDR = "0x4619eEBe22C199197dC430b10220447aBd7a8D58"
MAINNET_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
SEPOLIA_USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"


class FakeTelegram:
    """Same interface as TelegramAPI. Queue incoming messages with say(), read the bot's replies in .sent."""

    def __init__(self, username: str = "demo_agent_bot") -> None:
        self.username = username
        self.queue: list[dict] = []
        self.sent: list[tuple[int, str]] = []
        self.webhook: "dict | None" = None
        self.commands: list[dict] = []
        self.calls: list[str] = []
        self._next = 100
        self.fail_next_get_updates = 0

    def say(self, user_id: int, text: str, chat_type: str = "private", chat_id: "int | None" = None, update_id: "int | None" = None) -> dict:
        self._next += 1
        upd = {"update_id": update_id if update_id is not None else self._next,
               "message": {"message_id": self._next, "from": {"id": user_id, "is_bot": False, "first_name": "U"},
                           "chat": {"id": chat_id if chat_id is not None else user_id, "type": chat_type},
                           "date": 0, "text": text}}
        self.queue.append(upd)
        return upd

    def get_me(self) -> dict:
        self.calls.append("getMe")
        return {"id": 123456, "is_bot": True, "username": self.username, "first_name": "Demo Agent"}

    def get_updates(self, offset: "int | None" = None, timeout: int = 30) -> list[dict]:
        self.calls.append("getUpdates")
        if self.fail_next_get_updates:
            self.fail_next_get_updates -= 1
            raise TelegramError("getUpdates failed: URLError")
        out = [u for u in self.queue if offset is None or u["update_id"] >= offset]
        self.queue = []
        return out

    def send_message(self, chat_id: int, text: str) -> list[dict]:
        for part in split_message(text):
            self.sent.append((chat_id, part))
        return []

    def set_webhook(self, url: str, secret_token: str) -> bool:
        self.webhook = {"url": url, "secret_token": secret_token}
        return True

    def delete_webhook(self) -> bool:
        self.calls.append("deleteWebhook")
        self.webhook = None
        return True

    def set_my_commands(self, commands: list[dict]) -> bool:
        self.commands = commands
        return True

    def replies(self, chat_id: int) -> list[str]:
        return [t for c, t in self.sent if c == chat_id]


class FakeQuno:
    """A fetcher that behaves like Quno and an OpenAI-compatible endpoint. Records every request in .requests."""

    def __init__(self, network: str = "eip155:8453", asset: str = MAINNET_USDC, amount: int = 5000, paid_status: int = 200) -> None:
        self.network, self.asset, self.amount, self.paid_status = network, asset, amount, paid_status
        self.requests: list[dict] = []
        self.llm_reply: "dict | None" = None
        self.llm_status = 200

    def challenge(self, url: str) -> str:
        doc = {"x402Version": 2, "error": "Payment required", "resource": {"url": url, "mimeType": "application/json"},
               "accepts": [{"scheme": "exact", "network": self.network, "asset": self.asset, "amount": str(self.amount),
                            "payTo": ADDR, "maxTimeoutSeconds": 300, "extra": {"name": "USDC", "version": "2"}}]}
        return base64.b64encode(json.dumps(doc).encode()).decode()

    def __call__(self, method: str, url: str, headers: Any, body: "bytes | None", timeout: float) -> HttpResponse:
        h = {k.lower(): v for k, v in dict(headers).items()}
        path = "/" + url.split("//", 1)[1].split("/", 1)[1] if "//" in url and "/" in url.split("//", 1)[1] else "/"
        self.requests.append({"method": method, "url": url, "path": path, "headers": h, "body": body})
        if url.endswith("/chat/completions"):
            if self.llm_status >= 400:
                return HttpResponse(self.llm_status, {}, b"{}")
            msg = self.llm_reply or {"role": "assistant", "content": "hello from the fake llm"}
            return HttpResponse(200, {}, json.dumps({"choices": [{"message": msg}]}).encode())
        if path == "/health":
            return HttpResponse(200, {}, b'{"ok":true,"service":"quno","network":"eip155:8453"}')
        if path == "/v1/catalog":
            routes = [{"method": "GET", "path": "/health", "price": "$0"}, {"method": "GET", "path": "/v1/catalog", "price": "$0"},
                      {"method": "GET", "path": "/v1/nasa/donki", "price": "$0.005", "description": "Latest NASA DONKI notifications."},
                      {"method": "GET", "path": "/v1/weather/zip/02740", "price": "$0.004", "description": "NWS forecast for ZIP 02740."}]
            return HttpResponse(200, {}, json.dumps({"service": "quno", "routes": routes}).encode())
        if path.startswith("/v1/"):
            if h.get("payment-signature") or h.get("x-payment"):
                return HttpResponse(self.paid_status, {}, b'{"product":"fake","data":"paid content"}' if self.paid_status < 400 else b"{}")
            return HttpResponse(402, {"payment-required": self.challenge(url)}, b"{}")
        return HttpResponse(404, {}, b"{}")
