"""Quno client, x402 parsing, spend caps, dry-run default, Base Sepolia signing (offline)."""
from __future__ import annotations

import base64
import json

import pytest
from conftest import OWNER, make_env, talk

from telegram_agent.bot import build_agent
from telegram_agent.config import Config
from telegram_agent.fakes import ADDR, MAINNET_USDC, SEPOLIA_USDC, FakeQuno, FakeTelegram
from telegram_agent.payments import (BASE_SEPOLIA_CHAIN_ID, BaseSepoliaBackend, DryRunBackend, PaymentRefused, PaymentUnavailable,
                                     fmt_usd, make_backend, parse_payment_required, usd_to_atomic)
from telegram_agent.quno import safe_route

eth_account = pytest.importorskip("eth_account")


def test_parse_v2_header_and_v1_body():
    q = FakeQuno()
    pr = parse_payment_required({"payment-required": q.challenge("https://x/v1/a")})
    assert pr.version == 2 and pr.accepts[0].amount == 5000 and pr.accepts[0].network == "eip155:8453" and pr.accepts[0].pay_to == ADDR
    v1 = json.dumps({"x402Version": 1, "accepts": [{"scheme": "exact", "network": "base-sepolia", "maxAmountRequired": "7000",
                                                    "asset": SEPOLIA_USDC, "payTo": ADDR}]})
    assert parse_payment_required({}, v1).accepts[0].amount == 7000
    for bad in ({}, {"payment-required": "!!!"}):
        with pytest.raises(PaymentRefused):
            parse_payment_required(bad, "")


def test_money_helpers():
    assert usd_to_atomic(__import__("decimal").Decimal("0.005")) == 5000 and fmt_usd(5000) == "$0.005" and fmt_usd(1000000) == "$1"


def test_free_routes_are_free_and_carry_agent_headers(bot):
    agent, tg, quno = bot
    assert "Quno routes" in talk(agent, tg, OWNER, "/catalog")[1][0]
    assert '"ok":true' in talk(agent, tg, OWNER, "/health")[1][0]
    for r in quno.requests:
        env = json.loads(r["headers"]["x-agent-call"])
        assert r["headers"]["x-agent-id"] == env["caller"] == agent.calllog.agent_id
        assert "payment-signature" not in r["headers"] and "x-payment" not in r["headers"]


def test_default_backend_is_dry_run_and_never_pays(bot):
    agent, tg, quno = bot
    assert isinstance(agent.quno.backend, DryRunBackend)
    assert "costs $0.005" in talk(agent, tg, OWNER, "/quote /v1/nasa/donki")[1][0]
    r = talk(agent, tg, OWNER, "/buy /v1/nasa/donki")[1][0]
    assert r.startswith("DRY RUN") and "No payment was made" in r
    assert not any("payment-signature" in x["headers"] for x in quno.requests)
    assert agent.store.ledger()[0]["status"] == "simulated"


def test_route_must_stay_on_quno():
    base = "https://quno-production.up.railway.app"
    assert safe_route(base, "/v1/catalog") == base + "/v1/catalog"
    for bad in ("v1/catalog", "//evil.com/x", "https://evil.com/", "/x@evil.com", "/a\\b", "/a\nb", ""):
        with pytest.raises(ValueError):
            safe_route(base, bad)


def test_bad_route_is_reported_not_fetched(bot):
    agent, tg, quno = bot
    n = len(quno.requests)
    assert "route must be a path" in talk(agent, tg, OWNER, "/buy //evil.com/x")[1][0]
    assert len(quno.requests) == n


def test_per_call_cap(make):
    agent, tg, quno = make(SPEND_CAP_PER_CALL_USD="0.001")
    talk(agent, tg, OWNER, "/start")
    r = talk(agent, tg, OWNER, "/buy /v1/nasa/donki")[1][0]
    assert "per-call cap" in r and agent.store.ledger() == []


def test_daily_and_total_caps_accumulate(make):
    agent, tg, _ = make(SPEND_CAP_PER_DAY_USD="0.012", SPEND_CAP_TOTAL_USD="1")
    talk(agent, tg, OWNER, "/start")
    assert "DRY RUN" in talk(agent, tg, OWNER, "/buy /v1/a")[1][0]
    assert "DRY RUN" in talk(agent, tg, OWNER, "/buy /v1/b")[1][0]
    assert "daily cap" in talk(agent, tg, OWNER, "/buy /v1/c")[1][0]
    agent2, tg2, _ = make(SPEND_CAP_PER_DAY_USD="10", SPEND_CAP_TOTAL_USD="0.011")
    assert "total cap" in talk(agent2, tg2, OWNER, "/buy /v1/d", update_id=9001)[1][0]  # the two simulated buys already count (same db)


def test_unknown_and_mainnet_backends_are_refused():
    for name in ("base", "mainnet", "eip155:8453", "real"):
        with pytest.raises(PaymentUnavailable):
            make_backend(name, "0x" + "11" * 32)
    with pytest.raises(PaymentUnavailable):
        make_backend("base-sepolia", "")
    with pytest.raises(PaymentUnavailable) as e:
        make_backend("base-sepolia", "not-a-key-zzz")
    assert "not-a-key-zzz" not in str(e.value)


# ---- Base Sepolia (testnet) signing, verified offline
def sepolia_setup(tmp_path, amount=5000, **env):
    key = "0x" + __import__("os").urandom(32).hex()  # throwaway, generated per test run, never stored
    cfg = Config.from_env(make_env(tmp_path, PAYMENT_BACKEND="base-sepolia", X402_TESTNET_PRIVATE_KEY=key, **env))
    tg, quno = FakeTelegram(), FakeQuno("eip155:84532", SEPOLIA_USDC, amount)
    return build_agent(cfg, api=tg, fetch=quno), tg, quno, key


def test_testnet_backend_signs_a_verifiable_eip3009_authorization(tmp_path):
    from eth_account import Account
    from eth_account.messages import encode_typed_data
    agent, tg, quno, key = sepolia_setup(tmp_path)
    talk(agent, tg, OWNER, "/start")
    r = talk(agent, tg, OWNER, "/buy /v1/nasa/donki")[1][0]
    assert r.startswith("Paid.") and "eip155:84532" in r
    paid = [x for x in quno.requests if "payment-signature" in x["headers"]]
    assert len(paid) == 1
    doc = json.loads(base64.b64decode(paid[0]["headers"]["payment-signature"]))
    a = doc["payload"]["authorization"]
    assert doc["x402Version"] == 2 and doc["accepted"]["network"] == "eip155:84532"
    assert a["to"] == ADDR and a["value"] == "5000" and a["from"] == Account.from_key(key).address
    msg = {"from": a["from"], "to": a["to"], "value": int(a["value"]), "validAfter": int(a["validAfter"]),
           "validBefore": int(a["validBefore"]), "nonce": bytes.fromhex(a["nonce"][2:])}
    types = {"TransferWithAuthorization": [{"name": "from", "type": "address"}, {"name": "to", "type": "address"},
             {"name": "value", "type": "uint256"}, {"name": "validAfter", "type": "uint256"},
             {"name": "validBefore", "type": "uint256"}, {"name": "nonce", "type": "bytes32"}]}
    domain = {"name": "USDC", "version": "2", "chainId": BASE_SEPOLIA_CHAIN_ID, "verifyingContract": SEPOLIA_USDC}
    assert Account.recover_message(encode_typed_data(domain, types, msg), signature=doc["payload"]["signature"]) == a["from"]
    # the key is never in the header, the ledger, the log or the reply
    keyhex = key[2:]
    for blob in (json.dumps(paid[0]["headers"]), agent.calllog.path.read_text(), r, json.dumps(agent.store.ledger())):
        assert keyhex not in blob
    assert agent.store.ledger()[0]["status"] == "paid" and agent.store.ledger()[0]["backend"] == "base-sepolia"
    ev = [e for e in agent.calllog.events() if e["kind"] == "payment"][0]
    assert ev["outcome"] == "paid" and ev["payer"] == a["from"] and ev["network"] == "eip155:84532"


def test_testnet_backend_never_pays_mainnet(tmp_path):
    key = "0x" + __import__("os").urandom(32).hex()
    cfg = Config.from_env(make_env(tmp_path, PAYMENT_BACKEND="base-sepolia", X402_TESTNET_PRIVATE_KEY=key))
    tg, quno = FakeTelegram(), FakeQuno()  # the fake Quno quotes Base mainnet, like the real one
    agent = build_agent(cfg, api=tg, fetch=quno)
    talk(agent, tg, OWNER, "/start")
    r = talk(agent, tg, OWNER, "/buy /v1/nasa/donki")[1][0]
    assert "can't pay" in r and "eip155:8453" in r and "Nothing was paid" in r
    assert not any("payment-signature" in x["headers"] for x in quno.requests) and agent.store.ledger() == []
    backend = agent.quno.backend
    from telegram_agent.payments import Requirement
    with pytest.raises(PaymentRefused):
        backend.authorize(Requirement("exact", "eip155:8453", MAINNET_USDC, 5000, ADDR), parse_payment_required({"payment-required": quno.challenge("u")}))


def test_testnet_respects_caps_and_failed_payments_do_not_count(tmp_path):
    agent, tg, quno, _ = sepolia_setup(tmp_path, amount=60000)  # $0.06 > $0.05 per-call cap
    talk(agent, tg, OWNER, "/start")
    assert "per-call cap" in talk(agent, tg, OWNER, "/buy /v1/a")[1][0]
    assert not any("payment-signature" in x["headers"] for x in quno.requests)
    sub = tmp_path / "b"
    sub.mkdir()
    agent2, tg2, quno2, _ = sepolia_setup(sub, amount=5000)
    quno2.paid_status = 500
    talk(agent2, tg2, OWNER, "/start")
    assert "Payment failed" in talk(agent2, tg2, OWNER, "/buy /v1/a")[1][0]
    assert agent2.store.spent("base-sepolia") == 0 and agent2.store.ledger()[0]["status"] == "failed"
