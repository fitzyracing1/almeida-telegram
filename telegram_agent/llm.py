"""LLM backends: any OpenAI-compatible chat endpoint, or a no-key rule/echo fallback that runs with zero keys."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .calllog import CallLog, envelope_headers
from .httpx import Fetcher


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class LLMReply:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


TOOLS = [
    {"type": "function", "function": {"name": "quno_catalog", "description": "List Quno's routes and prices (free).",
                                      "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "quno_health", "description": "Check that Quno is up (free).",
                                      "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "quno_quote", "description": "Ask what a Quno route costs, without paying.",
                                      "parameters": {"type": "object", "properties": {"route": {"type": "string"}},
                                                     "required": ["route"]}}},
    {"type": "function", "function": {"name": "quno_buy", "description": "Request a PAID Quno route. The owner must confirm "
                                      "in chat before anything is bought, and spend caps apply.",
                                      "parameters": {"type": "object", "properties": {"route": {"type": "string"}},
                                                     "required": ["route"]}}},
]


class LLMBackend:
    name = "base"

    def complete(self, messages: list[dict], tools: "list[dict] | None" = None) -> LLMReply:
        raise NotImplementedError


class RuleBackend(LLMBackend):
    """Zero-key fallback. Understands a few intents and shows it remembers the chat."""

    name = "rules"

    def complete(self, messages: list[dict], tools: "list[dict] | None" = None) -> LLMReply:
        last = messages[-1]
        if last["role"] == "tool":  # a tool just answered: relay it
            return LLMReply(text=last["content"])
        text = (last.get("content") or "").strip()
        low = text.lower()
        users = [m["content"] for m in messages if m["role"] == "user"]
        if re.search(r"\b(catalog|routes|what do you sell|what can you buy|prices?)\b", low):
            return LLMReply(tool_calls=[ToolCall("r1", "quno_catalog", {})])
        if re.search(r"\b(health|is quno up|quno status)\b", low):
            return LLMReply(tool_calls=[ToolCall("r1", "quno_health", {})])
        m = re.search(r"\b(?:cost|quote|price of)\s+(/\S+)", low)
        if m:
            return LLMReply(tool_calls=[ToolCall("r1", "quno_quote", {"route": m.group(1)})])
        if re.search(r"what did i (?:just )?(?:say|ask)|what was my last", low):
            prev = users[-2] if len(users) >= 2 else None
            return LLMReply(text=f"You said: {prev!r}" if prev else "We haven't talked before this message.")
        if re.match(r"(hi|hello|hey)\b", low):
            return LLMReply(text="Hello. I'm your agent. Try /help, or ask me for the Quno catalog.")
        return LLMReply(text=(f"(no LLM configured, rule mode) You said: {text[:300]}\n"
                              f"I remember {max(len(users) - 1, 0)} earlier message(s) in this chat. "
                              f"Ask for the catalog, or /help."))


class OpenAICompatBackend(LLMBackend):
    name = "openai-compat"

    def __init__(self, base_url: str, api_key: str, model: str, fetch: Fetcher, calllog: "CallLog | None" = None,
                 timeout: float = 60.0) -> None:
        self.base_url, self._key, self.model, self._fetch, self.log, self.timeout = (
            base_url.rstrip("/"), api_key, model, fetch, calllog, timeout)

    def complete(self, messages: list[dict], tools: "list[dict] | None" = None) -> LLMReply:
        body: dict[str, Any] = {"model": self.model, "messages": _to_openai(messages)}
        if tools:
            body["tools"] = tools
        headers = {"Content-Type": "application/json"}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        extra, cid = envelope_headers(self.log.agent_id, "llm chat") if self.log else ({}, None)
        t0 = time.monotonic()
        resp = self._fetch("POST", f"{self.base_url}/chat/completions", {**headers, **extra}, json.dumps(body).encode(), self.timeout)
        if self.log:
            self.log.record(service="llm", method="POST", path="/chat/completions", status=resp.status, kind="llm",
                            agent_call_id=cid, ms=(time.monotonic() - t0) * 1000, model=self.model)
        if resp.status >= 400:
            raise RuntimeError(f"LLM endpoint answered HTTP {resp.status}")
        msg = json.loads(resp.text)["choices"][0]["message"]
        calls = []
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except ValueError:
                args = {}
            calls.append(ToolCall(tc.get("id", "t"), tc["function"]["name"], args if isinstance(args, dict) else {}))
        return LLMReply(text=msg.get("content") or "", tool_calls=calls)


def _to_openai(messages: list[dict]) -> list[dict]:
    out = []
    for m in messages:
        if m["role"] == "assistant" and m.get("tool_calls"):
            out.append({"role": "assistant", "content": m.get("content") or None, "tool_calls": [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.args)}}
                for c in m["tool_calls"]]})
        elif m["role"] == "tool":
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        else:
            out.append({"role": m["role"], "content": m["content"]})
    return out


def make_llm(base_url: str, api_key: str, model: str, fetch: Fetcher, calllog: "CallLog | None") -> LLMBackend:
    if base_url:
        return OpenAICompatBackend(base_url, api_key, model, fetch, calllog)
    return RuleBackend()
