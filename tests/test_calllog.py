"""Tamper-evident call log: hash chain, /verify, graph and agent-call-system compatibility."""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest
from conftest import OWNER, talk

from telegram_agent.calllog import (AGENT_ID_RE, GENESIS, CallLog, build_graph, canonical, digest, entry_hash, envelope_headers,
                                    render_graph, verify_chain)
from telegram_agent.store import Store

REQUIRED = {"ts", "method", "path", "route", "status", "ok", "kind", "outcome", "caller", "caller_source", "agent_id",
            "payer", "agent_call_id", "ms"}  # the quno-calls event fields


def mk(tmp_path, n=4, store=None):
    log = CallLog(str(tmp_path / "c.jsonl"), "telegram:testbot", store)
    for i in range(n):
        log.record(service="quno", method="GET", path=f"/v1/r{i}", status=402 if i % 2 else 200, kind="offer" if i % 2 else "free",
                   outcome="declined" if i % 2 else None, price_usd=0.005)
    return log


def test_entries_are_chained_from_genesis_and_verify(tmp_path):
    log = mk(tmp_path)
    evs = log.events()
    assert evs[0]["prev_hash"] == GENESIS
    assert all(evs[i]["prev_hash"] == evs[i - 1]["hash"] for i in range(1, len(evs)))
    assert all(e["hash"] == entry_hash(e) for e in evs)
    assert verify_chain(log.path) == (True, f"ok: 4 entries, head {evs[-1]['hash'][:16]}")


def test_hash_uses_agent_call_system_canonical_digest():
    ev = {"b": 1, "a": "é", "prev_hash": GENESIS}
    assert canonical(ev) == '{"a":"é","b":1,"prev_hash":"' + GENESIS + '"}'
    assert entry_hash({**ev, "hash": "zzz"}) == digest(ev)
    acs = Path("/workspace/agent-call-system")
    if acs.exists():  # same function as the real repo, when it is on this box
        sys.path.insert(0, str(acs))
        from agent_call_system.call import digest as real_digest
        assert real_digest(ev) == digest(ev)


def test_editing_an_entry_is_detected(tmp_path):
    log = mk(tmp_path)
    p = log.path
    p.write_text(p.read_text().replace('"status":402', '"status":200', 1))
    ok, msg = verify_chain(p)
    assert not ok and "hash mismatch" in msg


def test_editing_and_rehashing_one_entry_breaks_the_next_link(tmp_path):
    log = mk(tmp_path)
    lines = log.path.read_text().splitlines()
    ev = json.loads(lines[1])
    ev["status"] = 200
    ev["hash"] = entry_hash(ev)  # attacker fixes this entry's own hash...
    lines[1] = json.dumps(ev, separators=(",", ":"))
    log.path.write_text("\n".join(lines) + "\n")
    ok, msg = verify_chain(log.path)
    assert not ok and "line 3" in msg and "chain broken" in msg  # ...but the next entry no longer links


def test_deleting_inserting_and_reordering_are_detected(tmp_path):
    log = mk(tmp_path, 5)
    lines = log.path.read_text().splitlines()
    for name, mutated in (("delete", lines[:2] + lines[3:]), ("reorder", [lines[0], lines[2], lines[1]] + lines[3:]),
                          ("duplicate", lines[:2] + [lines[1]] + lines[2:]), ("garbage", lines[:2] + ["{oops"] + lines[2:])):
        log.path.write_text("\n".join(mutated) + "\n")
        assert verify_chain(log.path)[0] is False, name
    log.path.write_text("\n".join(lines) + "\n")
    assert verify_chain(log.path)[0] is True


def test_tail_truncation_needs_and_uses_the_anchor(tmp_path):
    store = Store(":memory:")
    log = mk(tmp_path, 5, store)
    lines = log.path.read_text().splitlines()
    log.path.write_text("\n".join(lines[:3]) + "\n")
    assert verify_chain(log.path)[0] is True  # a chain alone cannot see this
    ok, msg = log.verify()
    assert not ok and "truncated" in msg
    log.path.unlink()
    assert not log.verify()[0]


def test_log_resumes_the_chain_after_restart(tmp_path):
    store = Store(":memory:")
    mk(tmp_path, 2, store)
    log2 = CallLog(str(tmp_path / "c.jsonl"), "telegram:testbot", store)
    log2.record(service="quno", method="GET", path="/health", status=200, kind="free")
    assert verify_chain(log2.path) == log2.verify()
    assert log2.verify()[0] and len(log2.events()) == 3


def test_events_have_the_quno_calls_fields_and_graph_shape(tmp_path):
    log = mk(tmp_path)
    for ev in log.events():
        assert REQUIRED <= set(ev), REQUIRED - set(ev)
        assert ev["caller"] == "agent:telegram:testbot" and ev["callee"] == "quno:" + ev["route"]
        assert AGENT_ID_RE.match(ev["agent_id"])
    g = build_graph(log.events())
    assert set(g["nodes"]) == {"agent:telegram:testbot"} and len(g["edges"]) == 4
    assert "agent:telegram:testbot" in render_graph(g) and "-->" in render_graph(g, "mermaid")


def test_graph_matches_the_quno_calls_graph_builder_when_present(tmp_path):
    p = Path("/workspace/quno-calls/quno_api/calls.py")
    if not p.exists():
        pytest.skip("quno-calls is not on this machine")
    sys.path.insert(0, "/workspace/quno-calls"); sys.path.insert(0, "/workspace/quno-calls/vendor")
    spec = importlib.util.spec_from_file_location("quno_calls_mod", p)
    try:
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    except Exception as e:  # its own deps (fastapi...) may be missing here
        pytest.skip(f"quno-calls not importable here: {type(e).__name__}")
    log = mk(tmp_path)
    theirs = mod.build_graph(log.events())
    ours = build_graph(log.events())
    assert {(e["caller"], e["route"]) for e in theirs["edges"].values()} == {(e["caller"], e["callee"].split(":", 1)[1]) for e in ours["edges"].values()}


def test_envelope_headers_follow_agent_call_system():
    h, cid = envelope_headers("telegram:testbot", "quno buy /v1/x")
    env = json.loads(h["X-Agent-Call"])
    assert h["X-Agent-Id"] == "telegram:testbot" and AGENT_ID_RE.match(h["X-Agent-Id"])
    assert env == {"call_id": cid, "caller": "telegram:testbot", "program": "quno buy /v1/x"} and re.match(r"^tg-[0-9a-f]{16}$", cid)


def test_verify_command_reports_ok_then_failure(bot):
    agent, tg, _ = bot
    talk(agent, tg, OWNER, "/catalog")
    assert "verified" in talk(agent, tg, OWNER, "/verify")[1][0]
    p = agent.calllog.path
    p.write_text(p.read_text().replace("/v1/catalog", "/v1/evil", 1))
    assert "FAILED" in talk(agent, tg, OWNER, "/verify")[1][0]


def test_calllog_never_records_secrets(bot):
    agent, tg, quno = bot
    talk(agent, tg, OWNER, "/catalog"); talk(agent, tg, OWNER, "/buy /v1/nasa/donki")
    blob = agent.calllog.path.read_text()
    assert "TESTTOKEN" not in blob and "signature" not in blob.lower() and "private" not in blob.lower()
