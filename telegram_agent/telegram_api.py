"""Telegram Bot API client (JSON over HTTPS). The token never appears in errors or logs."""
from __future__ import annotations

import json
from typing import Any

from .httpx import Fetcher, urllib_fetch

MAX_MESSAGE = 4096


class TelegramError(Exception):
    pass


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    text = text or ""
    if len(text) <= limit:
        return [text or "(empty)"]
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts


class TelegramAPI:
    def __init__(self, token: str, base: str = "https://api.telegram.org", fetch: Fetcher = urllib_fetch) -> None:
        if not token:
            raise TelegramError("TELEGRAM_BOT_TOKEN is not set")
        self._token = token
        self._base = base.rstrip("/")
        self._fetch = fetch

    def _scrub(self, s: str) -> str:
        return s.replace(self._token, "<token>")

    def call(self, method: str, _http_timeout: float = 30.0, **params: Any) -> Any:
        url = f"{self._base}/bot{self._token}/{method}"
        body = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
        try:
            resp = self._fetch("POST", url, {"Content-Type": "application/json"}, body, _http_timeout)
        except Exception as e:  # noqa: BLE001
            raise TelegramError(self._scrub(f"{method} failed: {type(e).__name__}: {e}")) from None
        try:
            data = json.loads(resp.text)
        except ValueError:
            raise TelegramError(f"{method}: HTTP {resp.status} with a non-JSON body") from None
        if not data.get("ok"):
            raise TelegramError(self._scrub(f"{method}: {data.get('error_code', resp.status)} {data.get('description', '')}"))
        return data.get("result")

    def get_me(self) -> dict:
        return self.call("getMe")

    def get_updates(self, offset: "int | None" = None, timeout: int = 30) -> list[dict]:
        return self.call("getUpdates", _http_timeout=timeout + 10, offset=offset, timeout=timeout,
                         allowed_updates=["message"]) or []

    def send_message(self, chat_id: int, text: str) -> list[dict]:
        return [self.call("sendMessage", chat_id=chat_id, text=part) for part in split_message(text)]

    def set_webhook(self, url: str, secret_token: str) -> bool:
        return bool(self.call("setWebhook", url=url, secret_token=secret_token, allowed_updates=["message"]))

    def delete_webhook(self) -> bool:
        return bool(self.call("deleteWebhook", drop_pending_updates=False))

    def set_my_commands(self, commands: list[dict]) -> bool:
        return bool(self.call("setMyCommands", commands=commands))
