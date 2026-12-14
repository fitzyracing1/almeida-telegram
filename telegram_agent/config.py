"""Configuration, read from environment variables. Secrets never appear in repr()."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Mapping

QUNO_URL = "https://quno-production.up.railway.app"


def _dec(env: Mapping[str, str], key: str, default: str) -> Decimal:
    raw = (env.get(key) or default).strip().lstrip("$")
    try:
        v = Decimal(raw)
    except InvalidOperation as e:
        raise ValueError(f"{key} must be a number of USD, got {raw!r}") from e
    if v < 0:
        raise ValueError(f"{key} must not be negative")
    return v


def _truthy(v: "str | None") -> bool:
    return (v or "").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    token: str = field(default="", repr=False)
    owner_chat_id: "int | None" = None
    claim_code: str = field(default="", repr=False)
    db_path: str = "./data/agent.sqlite3"
    agent_id: str = ""  # derived from the bot username when empty
    mode: str = "poll"  # poll | webhook
    port: int = 0
    webhook_url: str = ""
    webhook_secret: str = field(default="", repr=False)
    llm_base_url: str = ""
    llm_api_key: str = field(default="", repr=False)
    llm_model: str = "gpt-4o-mini"
    quno_base_url: str = QUNO_URL
    payment_backend: str = "dry-run"  # dry-run | base-sepolia
    testnet_private_key: str = field(default="", repr=False)
    cap_per_call_usd: Decimal = Decimal("0.05")
    cap_per_day_usd: Decimal = Decimal("0.25")
    cap_total_usd: Decimal = Decimal("1.00")
    call_log: str = "./data/calls.jsonl"
    history_limit: int = 20
    telegram_api_base: str = "https://api.telegram.org"
    kill_switch: bool = False
    rate_limit_max: int = 20  # messages per chat per window
    rate_limit_window: float = 60.0

    @classmethod
    def from_env(cls, env: "Mapping[str, str] | None" = None) -> "Config":
        e = os.environ if env is None else env
        owner = (e.get("OWNER_CHAT_ID") or "").strip()
        if owner and not owner.lstrip("-").isdigit():
            raise ValueError("OWNER_CHAT_ID must be a number")
        mode = (e.get("TELEGRAM_MODE") or "").strip().lower()
        wh = (e.get("WEBHOOK_URL") or "").strip()
        if not wh and e.get("RAILWAY_PUBLIC_DOMAIN") and mode == "webhook":
            wh = "https://" + e["RAILWAY_PUBLIC_DOMAIN"].strip()
        if not mode:
            mode = "poll"
        if mode not in ("poll", "webhook"):
            raise ValueError("TELEGRAM_MODE must be 'poll' or 'webhook'")
        port = int((e.get("PORT") or "0").strip() or 0)
        return cls(
            token=(e.get("TELEGRAM_BOT_TOKEN") or "").strip(),
            owner_chat_id=int(owner) if owner else None,
            claim_code=(e.get("OWNER_CLAIM_CODE") or "").strip(),
            db_path=(e.get("AGENT_DB") or "./data/agent.sqlite3").strip(),
            agent_id=(e.get("AGENT_ID") or "").strip(),
            mode=mode,
            port=port,
            webhook_url=wh.rstrip("/"),
            webhook_secret=(e.get("WEBHOOK_SECRET") or "").strip(),
            llm_base_url=(e.get("LLM_BASE_URL") or e.get("OPENAI_BASE_URL") or "").strip().rstrip("/"),
            llm_api_key=(e.get("LLM_API_KEY") or e.get("OPENAI_API_KEY") or "").strip(),
            llm_model=(e.get("LLM_MODEL") or "gpt-4o-mini").strip(),
            quno_base_url=(e.get("QUNO_BASE_URL") or QUNO_URL).strip().rstrip("/"),
            payment_backend=(e.get("PAYMENT_BACKEND") or "dry-run").strip().lower(),
            testnet_private_key=(e.get("X402_TESTNET_PRIVATE_KEY") or "").strip(),
            cap_per_call_usd=_dec(e, "SPEND_CAP_PER_CALL_USD", "0.05"),
            cap_per_day_usd=_dec(e, "SPEND_CAP_PER_DAY_USD", "0.25"),
            cap_total_usd=_dec(e, "SPEND_CAP_TOTAL_USD", "1.00"),
            call_log=(e.get("AGENT_CALL_LOG") or "./data/calls.jsonl").strip(),
            history_limit=int((e.get("HISTORY_LIMIT") or "20").strip()),
            telegram_api_base=(e.get("TELEGRAM_API_BASE") or "https://api.telegram.org").strip().rstrip("/"),
            kill_switch=_truthy(e.get("KILL_SWITCH")),
            rate_limit_max=int((e.get("RATE_LIMIT_MAX") or "20").strip()),
            rate_limit_window=float((e.get("RATE_LIMIT_WINDOW") or "60").strip()),
        )

    def redact(self, text: str) -> str:
        for secret in (self.token, self.llm_api_key, self.testnet_private_key, self.webhook_secret, self.claim_code):
            if secret and len(secret) >= 6:
                text = text.replace(secret, "<redacted>")
        return text
