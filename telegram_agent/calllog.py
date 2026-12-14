"""Agent-call logging, compatible with the fitzyracing1/agent-call-system call graph (as used by quno-calls).

Two things are compatible:
  * the wire: every outgoing request carries  X-Agent-Id: <agent id>  and  X-Agent-Call: {"call_id", "caller", "program"}
    (the agent-call-system envelope), so a service running quno-calls records this agent as  agent:<id>  in its graph;
  * the local log: an append-only JSONL file with the same event fields quno-calls writes (ts, method, path, route,
    status, ok, kind, outcome, caller, caller_source, agent_id, payer, agent_call_id, ms, ...), so
    `python -m quno_api.calls graph --log calls.jsonl` (or `python -m telegram_agent graph`) draws caller -> service:route.
Only public facts are logged. Never a token, key, signature or payment payload.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

AGENT_ID_RE = re.compile(r"^[A-Za-z0-9._:@/+-]{1,128}$")


def clean_agent_id(raw: str) -> str:
    raw = re.sub(r"[^A-Za-z0-9._:@/+-]", "-", (raw or "").strip())[:128]
    return raw or "telegram-agent"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_call_id() -> str:
    return "tg-" + uuid.uuid4().hex[:16]


def envelope_headers(agent_id: str, program: str, call_id: "str | None" = None) -> tuple[dict[str, str], str]:
    cid = call_id or new_call_id()
    env = {"call_id": cid, "caller": agent_id, "program": program[:200]}
    return {"X-Agent-Id": agent_id, "X-Agent-Call": json.dumps(env, separators=(",", ":"))}, cid


GENESIS = "0" * 64


def canonical(obj: Any) -> str:
    """Same canonical JSON as agent-call-system (sorted keys, compact, no ASCII escaping)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(obj: Any) -> str:
    """sha256 of the canonical JSON: the same digest agent-call-system seals its state with."""
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def entry_hash(event: dict) -> str:
    return digest({k: v for k, v in event.items() if k != "hash"})


def verify_chain(path: "str | Path", anchor: "str | None" = None) -> tuple[bool, str]:
    """Check the hash chain of a call log. anchor is '<count>:<head hash>' kept outside the file (catches tail truncation)."""
    p = Path(path)
    if not p.exists():
        return (anchor is None, "no call log yet" if anchor is None else "call log is MISSING but an anchor says it had entries")
    prev, n = GENESIS, 0
    for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        try:
            ev = json.loads(line)
        except ValueError:
            return False, f"line {lineno}: not valid JSON (log was edited or corrupted)"
        if not isinstance(ev, dict) or ev.get("prev_hash") != prev:
            return False, f"line {lineno}: chain broken (an entry was removed, reordered or inserted before it)"
        if ev.get("hash") != entry_hash(ev):
            return False, f"line {lineno}: entry hash mismatch (entry was edited)"
        if ev.get("seq") != n + 1:
            return False, f"line {lineno}: sequence number out of order"
        prev, n = ev["hash"], n + 1
    if anchor:
        try:
            a_n, a_head = anchor.split(":", 1)
            if int(a_n) != n or a_head != prev:
                return False, f"head is {n}:{prev[:12]}... but the anchor says {a_n}:{a_head[:12]}... (log was truncated or replaced)"
        except ValueError:
            return False, "anchor is unreadable"
    return True, f"ok: {n} entries, head {prev[:16]}"


class CallLog:
    """Append-only JSONL call log. Every entry carries prev_hash and hash (sha256 chain), so edits, deletions,
    reordering and inserts are detectable; an optional anchor (kept in the SQLite store) also catches tail truncation.
    The extra fields are additive: the entries still satisfy the quno-calls / agent-call-system event format."""

    def __init__(self, path: str, agent_id: str, store: Any = None) -> None:
        self.path = Path(path)
        self.agent_id = clean_agent_id(agent_id)
        self.store = store
        self._lock = threading.Lock()
        self._seq, self._prev = 0, GENESIS
        if self.path.exists():
            last = None
            with self.path.open(encoding="utf-8") as f:
                for line in f:
                    self._seq += 1
                    last = line
            try:
                if last:
                    self._prev = json.loads(last).get("hash") or GENESIS
            except ValueError:
                self._prev = GENESIS

    def anchor(self) -> "str | None":
        return self.store.get("call_log_anchor") if self.store else None

    def verify(self) -> tuple[bool, str]:
        return verify_chain(self.path, self.anchor())

    def record(self, *, service: str, method: str, path: str, status: int, kind: str, outcome: "str | None" = None,
               payer: "str | None" = None, agent_call_id: "str | None" = None, ms: float = 0.0, **extra: Any) -> dict:
        route = path.split("?", 1)[0].rstrip("/") or "/"
        with self._lock:
            self._seq += 1
            ev = {"seq": self._seq, "ts": now_iso(), "method": method, "path": path, "route": route, "service": service,
                  "callee": f"{service}:{route}", "status": status, "ok": status < 400, "kind": kind, "outcome": outcome,
                  "caller": f"agent:{self.agent_id}", "caller_source": "x-agent-id", "agent_id": self.agent_id,
                  "payer": payer, "agent_call_id": agent_call_id, "ms": round(ms, 1), **extra, "prev_hash": self._prev}
            ev["hash"] = entry_hash(ev)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(ev, separators=(",", ":"), ensure_ascii=False) + "\n")
            self._prev = ev["hash"]
            if self.store:
                self.store.set("call_log_anchor", f"{self._seq}:{self._prev}")
        return ev

    def events(self, limit: "int | None" = None) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out[-limit:] if limit else out


def build_graph(events: list[dict]) -> dict:
    """caller -> callee edges with counts, same shape as quno-calls' graph."""
    graph: dict[str, Any] = {"edges": {}, "nodes": {}}
    for ev in events:
        if "caller" not in ev or "route" not in ev:
            continue
        callee = ev.get("callee") or f"{ev.get('service', 'quno')}:{ev['route']}"
        e = graph["edges"].setdefault(f"{ev['caller']} -> {callee}", {
            "caller": ev["caller"], "callee": callee, "calls": 0, "ok": 0, "error": 0, "paid": 0,
            "declined": 0, "paid_usd": 0.0})
        e["calls"] += 1
        e["ok" if ev.get("ok") else "error"] += 1
        if ev.get("outcome") == "paid":
            e["paid"] += 1
            e["paid_usd"] = round(e["paid_usd"] + float(ev.get("price_usd") or 0), 6)
        elif ev.get("outcome") == "declined":
            e["declined"] += 1
        n = graph["nodes"].setdefault(ev["caller"], {"calls": 0})
        n["calls"] += 1
    return graph


def render_graph(graph: dict, fmt: str = "table") -> str:
    edges = sorted(graph["edges"].values(), key=lambda e: (-e["calls"], e["caller"], e["callee"]))
    if fmt == "mermaid":
        ids: dict[str, str] = {}

        def mid(s: str) -> str:
            return ids.setdefault(s, f"n{len(ids)}")
        lines = ["graph LR"]
        for e in edges:
            lines.append(f'  {mid(e["caller"])}["{e["caller"]}"] -->|"{e["calls"]} calls, {e["paid"]} paid"| '
                         f'{mid(e["callee"])}["{e["callee"]}"]')
        return "\n".join(lines)
    rows = [["caller", "callee", "calls", "ok", "error", "paid", "declined", "paid_usd"]]
    rows += [[e["caller"], e["callee"], e["calls"], e["ok"], e["error"], e["paid"], e["declined"], e["paid_usd"]] for e in edges]
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(str(c).ljust(widths[i]) for i, c in enumerate(r)).rstrip() for r in rows)
