"""Ownership, allowlist, per-chat memory, commands, kill switch, tools and LLM backends."""
from __future__ import annotations

import json

from conftest import FRIEND, OWNER, STRANGER, talk

from telegram_agent.llm import OpenAICompatBackend, RuleBackend, make_llm


def test_first_start_claims_ownership_once(make):
    agent, tg, _ = make()
    assert talk(agent, tg, STRANGER, "hi")[0] == "dropped"  # unowned bot: only /start can claim
    disp, r = talk(agent, tg, OWNER, "/start")
    assert disp == "handled" and "owner" in r[0] and agent.store.owner() == OWNER
    assert talk(agent, tg, STRANGER, "/start")[0] == "dropped"  # too late
    assert agent.store.owner() == OWNER
    assert tg.commands  # command menu registered


def test_owner_chat_id_env_disables_claiming(make):
    agent, tg, _ = make(OWNER_CHAT_ID=str(OWNER))
    assert talk(agent, tg, STRANGER, "/start")[0] == "dropped" and agent.store.owner() is None
    assert talk(agent, tg, OWNER, "/whoami")[1] == [f"You are owner (id {OWNER})."]


def test_claim_code_required_when_configured(make):
    agent, tg, _ = make(OWNER_CLAIM_CODE="open-sesame-42")
    assert talk(agent, tg, STRANGER, "/start")[0] == "dropped"
    assert talk(agent, tg, STRANGER, "/start wrong")[0] == "dropped"
    assert talk(agent, tg, OWNER, "/start open-sesame-42")[0] == "handled" and agent.store.owner() == OWNER


def test_claim_is_atomic(make):
    agent, _, _ = make()
    assert agent.store.claim_owner(1) is True and agent.store.claim_owner(2) is False and agent.store.owner() == 1


def test_memory_is_per_chat_persistent_and_forgettable(make):
    agent, tg, _ = make()
    talk(agent, tg, OWNER, "/start")
    talk(agent, tg, OWNER, f"/allow {FRIEND}")
    talk(agent, tg, OWNER, "my favourite colour is teal")
    talk(agent, tg, FRIEND, "secret friend note")
    assert [m["content"] for m in agent.store.history(OWNER) if m["role"] == "user"] == ["my favourite colour is teal"]
    assert all("teal" not in m["content"] for m in agent.store.history(FRIEND))
    assert "my favourite colour" in talk(agent, tg, OWNER, "what did I just say")[1][0]
    agent2, tg2, _ = make()  # new process, same database
    assert any("teal" in m["content"] for m in agent2.store.history(OWNER))
    assert "Forgot" in talk(agent, tg, OWNER, "/forget")[1][0] and agent.store.history(OWNER) == []
    assert agent.store.history(FRIEND)


def test_history_is_sent_to_the_llm_with_a_limit(make):
    agent, tg, quno = make(LLM_BASE_URL="https://llm.invalid/v1", LLM_API_KEY="sk-test-test-test", LLM_MODEL="m1", HISTORY_LIMIT="4")
    assert isinstance(agent.llm, OpenAICompatBackend)
    talk(agent, tg, OWNER, "/start")
    for i in range(5):
        talk(agent, tg, OWNER, f"message {i}")
    req = [r for r in quno.requests if r["url"].endswith("/chat/completions")][-1]
    body = json.loads(req["body"])
    assert body["model"] == "m1" and body["messages"][0]["role"] == "system"
    assert len(body["messages"]) == 1 + 4 and body["messages"][-1]["content"] == "message 4"
    assert req["headers"]["authorization"] == "Bearer sk-test-test-test"
    assert req["headers"]["x-agent-id"].startswith("telegram:")  # LLM calls are logged as agent calls too
    assert any(e["service"] == "llm" for e in agent.calllog.events())


def test_llm_tool_loop_and_confirmation_gate(make):
    agent, tg, quno = make(LLM_BASE_URL="https://llm.invalid/v1")
    talk(agent, tg, OWNER, "/start")
    quno.llm_reply = {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "quno_buy", "arguments": json.dumps({"route": "/v1/nasa/donki"})}}]}
    disp, r = talk(agent, tg, OWNER, "buy me the nasa data")
    # the fake LLM keeps asking for the tool, so the loop stops after 3 rounds; nothing is bought without /confirm
    assert not any("payment-signature" in x["headers"] for x in quno.requests)
    assert agent.store.pop_pending(OWNER) == "/v1/nasa/donki"
    agent.store.set_pending(OWNER, "/v1/nasa/donki")
    assert "DRY RUN" in talk(agent, tg, OWNER, "/confirm")[1][0]
    assert "Nothing is waiting" in talk(agent, tg, OWNER, "/confirm")[1][0]
    agent.store.set_pending(OWNER, "/v1/x")
    assert talk(agent, tg, OWNER, "/cancel")[1] == ["Cancelled."]


def test_allowed_user_cannot_make_the_llm_buy(make):
    agent, tg, quno = make(LLM_BASE_URL="https://llm.invalid/v1")
    talk(agent, tg, OWNER, "/start"); talk(agent, tg, OWNER, f"/allow {FRIEND}")
    quno.llm_reply = {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "quno_buy", "arguments": json.dumps({"route": "/v1/nasa/donki"})}}]}
    talk(agent, tg, FRIEND, "please buy")
    assert agent.store.pop_pending(FRIEND) is None and agent.store.pop_pending(OWNER) is None


def test_llm_failure_falls_back_to_rule_mode(make):
    agent, tg, quno = make(LLM_BASE_URL="https://llm.invalid/v1")
    talk(agent, tg, OWNER, "/start")
    quno.llm_status = 500
    r = talk(agent, tg, OWNER, "tell me about teal")[1][0]
    assert "rule mode" in r and "tell me about teal" in r


def test_zero_keys_runs_in_rule_mode(make):
    agent, tg, _ = make()
    assert isinstance(agent.llm, RuleBackend) and isinstance(make_llm("", "", "m", None, None), RuleBackend)
    talk(agent, tg, OWNER, "/start")
    assert "Quno routes" in talk(agent, tg, OWNER, "what's in the catalog?")[1][0]
    assert "costs $0.005" in talk(agent, tg, OWNER, "what would it cost /v1/nasa/donki")[1][0]


def test_kill_switch_stops_chat_and_payments_until_resume(bot):
    agent, tg, quno = bot
    assert "STOPPED" in talk(agent, tg, OWNER, "/stop")[1][0] and agent.store.killed()
    assert "stopped" in talk(agent, tg, OWNER, "anything")[1][0]
    assert "kill switch" in talk(agent, tg, OWNER, "/buy /v1/nasa/donki")[1][0]
    assert "Resumed" in talk(agent, tg, OWNER, "/resume")[1][0]
    assert "DRY RUN" in talk(agent, tg, OWNER, "/buy /v1/nasa/donki")[1][0]


def test_env_kill_switch_cannot_be_resumed_from_chat(make):
    agent, tg, _ = make(KILL_SWITCH="1")
    talk(agent, tg, OWNER, "/start")
    assert "KILL_SWITCH=1" in talk(agent, tg, OWNER, "/resume")[1][0]
    assert "kill switch" in talk(agent, tg, OWNER, "/buy /v1/nasa/donki")[1][0]


def test_kill_switch_persists_across_restart(make):
    agent, tg, _ = make()
    talk(agent, tg, OWNER, "/start"); talk(agent, tg, OWNER, "/stop")
    agent2, _, _ = make()
    assert agent2.policy.killed()


def test_misc_commands(bot):
    agent, tg, _ = bot
    assert "/stop" in talk(agent, tg, OWNER, "/help")[1][0]
    assert "Unknown command" in talk(agent, tg, OWNER, "/nope")[1][0]
    assert "Usage" in talk(agent, tg, OWNER, "/allow abc")[1][0]
    assert "empty" in talk(agent, tg, OWNER, "/allowed")[1][0]
    assert "Backend: dry-run" in talk(agent, tg, OWNER, "/spend")[1][0]
    assert "Owner: you" in talk(agent, tg, OWNER, "/status")[1][0]
    assert "No calls" in talk(agent, tg, OWNER, "/calls")[1][0]
    assert "Usage" in talk(agent, tg, OWNER, "/buy")[1][0]
    assert "Usage" in talk(agent, tg, OWNER, "/quote")[1][0]
