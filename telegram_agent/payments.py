"""x402 payments: parse a 402 challenge, enforce spend caps and the kill switch, sign on testnet.

Backends
  dry-run       (default) never signs and never pays. Records what it WOULD have paid.
  base-sepolia  signs an EIP-3009 transferWithAuthorization for USDC on Base Sepolia (chain 84532) with a key
                the owner supplies in X402_TESTNET_PRIVATE_KEY. It refuses every other network, so it can
                never pay on Base mainnet. There is no mainnet backend in this version.
"""
from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Mapping

USDC_DECIMALS = 6
BASE_SEPOLIA_CHAIN_ID = 84532
BASE_SEPOLIA_USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
SEPOLIA_NETWORKS = ("eip155:84532", "base-sepolia")


class PaymentError(Exception):
    """Base class: a payment was not made."""


class PaymentRefused(PaymentError):
    """The backend will not pay this offer (wrong network, asset, scheme...)."""


class SpendDenied(PaymentError):
    """A spend cap or the kill switch blocked the payment."""


class PaymentUnavailable(PaymentError):
    """The backend cannot run (missing key or library)."""


def usd_to_atomic(usd: Decimal) -> int:
    return int((Decimal(usd) * (10 ** USDC_DECIMALS)).to_integral_value())


def fmt_usd(atomic: int) -> str:
    d = (Decimal(atomic) / (10 ** USDC_DECIMALS)).normalize()
    return "$" + format(d, "f")


@dataclass
class Requirement:
    scheme: str
    network: str
    asset: str
    amount: int  # atomic units
    pay_to: str
    max_timeout: int = 300
    extra: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)


@dataclass
class PaymentRequired:
    version: int
    resource: dict
    accepts: list[Requirement]
    error: str = ""


def _b64json(value: str) -> Any:
    value = value.strip()
    pad = "=" * (-len(value) % 4)
    return json.loads(base64.b64decode(value.replace("-", "+").replace("_", "/") + pad))


def parse_payment_required(headers: Mapping[str, str], body: str = "") -> PaymentRequired:
    """Read a 402 challenge: x402 v2 PAYMENT-REQUIRED header (base64 JSON) or a v1 JSON body."""
    doc: Any = None
    h = headers.get("payment-required")
    if h:
        try:
            doc = _b64json(h)
        except Exception as e:  # noqa: BLE001
            raise PaymentRefused(f"unreadable PAYMENT-REQUIRED header: {type(e).__name__}") from None
    elif body:
        try:
            doc = json.loads(body)
        except ValueError:
            doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("accepts"), list):
        raise PaymentRefused("402 response carried no x402 payment requirements")
    version = int(doc.get("x402Version", 1))
    out: list[Requirement] = []
    for a in doc["accepts"]:
        if not isinstance(a, dict):
            continue
        amt = a.get("amount", a.get("maxAmountRequired"))
        try:
            amount = int(str(amt))
        except (TypeError, ValueError):
            continue
        out.append(Requirement(
            scheme=str(a.get("scheme", "")), network=str(a.get("network", "")), asset=str(a.get("asset", "")),
            amount=amount, pay_to=str(a.get("payTo", "")), max_timeout=int(a.get("maxTimeoutSeconds") or 300),
            extra=a.get("extra") if isinstance(a.get("extra"), dict) else {}, raw=a))
    resource = doc.get("resource") if isinstance(doc.get("resource"), dict) else {}
    return PaymentRequired(version, resource, out, str(doc.get("error", "")))


@dataclass
class Authorization:
    headers: dict[str, str]
    payer: "str | None"
    simulated: bool


class PaymentBackend:
    name = "base"
    real = False

    def accepts(self, req: Requirement) -> bool:
        raise NotImplementedError

    def authorize(self, req: Requirement, pr: PaymentRequired) -> Authorization:
        raise NotImplementedError


class DryRunBackend(PaymentBackend):
    """Default. Never signs, never pays."""

    name = "dry-run"
    real = False

    def accepts(self, req: Requirement) -> bool:
        return req.scheme == "exact"

    def authorize(self, req: Requirement, pr: PaymentRequired) -> Authorization:
        return Authorization({}, None, True)


class BaseSepoliaBackend(PaymentBackend):
    """Signs x402 'exact' payments for USDC on Base Sepolia only. The key is held in memory, never logged."""

    name = "base-sepolia"
    real = True

    def __init__(self, private_key: str, clock: Callable[[], float] = time.time,
                 nonce_fn: Callable[[], bytes] = lambda: os.urandom(32)) -> None:
        if not private_key:
            raise PaymentUnavailable("X402_TESTNET_PRIVATE_KEY is not set (use a throwaway Base Sepolia key; "
                                     "never a key that holds real funds)")
        try:
            from eth_account import Account  # lazy: optional dependency
        except ImportError:
            raise PaymentUnavailable("the base-sepolia backend needs eth-account: pip install 'telegram-agent[testnet]'") from None
        try:
            self._account = Account.from_key(private_key)
        except Exception:  # noqa: BLE001 - never echo the key in the message
            raise PaymentUnavailable("X402_TESTNET_PRIVATE_KEY is not a valid private key") from None
        self._clock = clock
        self._nonce = nonce_fn

    @property
    def address(self) -> str:
        return self._account.address

    def accepts(self, req: Requirement) -> bool:
        return (req.scheme == "exact" and req.network in SEPOLIA_NETWORKS
                and req.asset.lower() == BASE_SEPOLIA_USDC.lower())

    def authorize(self, req: Requirement, pr: PaymentRequired) -> Authorization:
        if req.scheme != "exact":
            raise PaymentRefused(f"unsupported scheme {req.scheme!r}")
        if req.network not in SEPOLIA_NETWORKS:
            raise PaymentRefused(f"testnet backend only pays Base Sepolia; this offer is on {req.network!r}")
        if req.asset.lower() != BASE_SEPOLIA_USDC.lower():
            raise PaymentRefused("offer is not for Base Sepolia USDC")
        if not (req.pay_to.startswith("0x") and len(req.pay_to) == 42):
            raise PaymentRefused("offer has no valid payTo address")
        from eth_account.messages import encode_typed_data

        now = int(self._clock())
        auth = {"from": self._account.address, "to": req.pay_to, "value": req.amount,
                "validAfter": now - 600, "validBefore": now + max(30, req.max_timeout), "nonce": self._nonce()}
        domain = {"name": req.extra.get("name") or "USDC", "version": req.extra.get("version") or "2",
                  "chainId": BASE_SEPOLIA_CHAIN_ID, "verifyingContract": BASE_SEPOLIA_USDC}
        types = {"TransferWithAuthorization": [
            {"name": "from", "type": "address"}, {"name": "to", "type": "address"},
            {"name": "value", "type": "uint256"}, {"name": "validAfter", "type": "uint256"},
            {"name": "validBefore", "type": "uint256"}, {"name": "nonce", "type": "bytes32"}]}
        signed = self._account.sign_message(encode_typed_data(domain, types, auth))
        sig = signed.signature.hex()
        sig = sig if sig.startswith("0x") else "0x" + sig
        wire = {"from": auth["from"], "to": auth["to"], "value": str(auth["value"]),
                "validAfter": str(auth["validAfter"]), "validBefore": str(auth["validBefore"]),
                "nonce": "0x" + auth["nonce"].hex()}
        payload = {"signature": sig, "authorization": wire}
        if pr.version >= 2:
            doc = {"x402Version": 2, "resource": pr.resource, "accepted": req.raw, "payload": payload}
            name = "PAYMENT-SIGNATURE"
        else:
            doc = {"x402Version": 1, "scheme": "exact", "network": req.network, "payload": payload}
            name = "X-PAYMENT"
        value = base64.b64encode(json.dumps(doc, separators=(",", ":")).encode()).decode()
        return Authorization({name: value}, self._account.address, False)


def make_backend(name: str, testnet_private_key: str = "") -> PaymentBackend:
    n = (name or "dry-run").strip().lower()
    if n in ("dry-run", "dryrun", "dry_run"):
        return DryRunBackend()
    if n in ("base-sepolia", "sepolia", "testnet"):
        return BaseSepoliaBackend(testnet_private_key)
    raise PaymentUnavailable(f"unknown or unsupported PAYMENT_BACKEND {name!r}: this version supports 'dry-run' and "
                             f"'base-sepolia' only (no mainnet backend)")


class SpendPolicy:
    """Per-agent spend caps and the kill switch, applied to the active backend's ledger."""

    def __init__(self, store: Any, backend_name: str, per_call: Decimal, per_day: Decimal, total: Decimal,
                 env_kill: bool = False, clock: Callable[[], float] = time.time) -> None:
        self.store, self.backend, self.clock, self.env_kill = store, backend_name, clock, env_kill
        self.per_call, self.per_day, self.total = (usd_to_atomic(per_call), usd_to_atomic(per_day), usd_to_atomic(total))

    def killed(self) -> bool:
        return self.env_kill or self.store.killed()

    def check(self, amount: int) -> None:
        if self.killed():
            raise SpendDenied("kill switch is on (send /resume to turn payments back on)")
        if amount <= 0:
            raise SpendDenied("offer has no positive amount")
        if amount > self.per_call:
            raise SpendDenied(f"{fmt_usd(amount)} is over the per-call cap of {fmt_usd(self.per_call)}")
        day = self.store.spent(self.backend, since=self.clock() - 86400)
        if day + amount > self.per_day:
            raise SpendDenied(f"would pass the daily cap: {fmt_usd(day)} spent in 24h of {fmt_usd(self.per_day)}")
        tot = self.store.spent(self.backend)
        if tot + amount > self.total:
            raise SpendDenied(f"would pass the total cap: {fmt_usd(tot)} spent of {fmt_usd(self.total)}")

    def summary(self) -> dict:
        return {"backend": self.backend, "per_call": fmt_usd(self.per_call), "per_day": fmt_usd(self.per_day),
                "total": fmt_usd(self.total), "spent_24h": fmt_usd(self.store.spent(self.backend, self.clock() - 86400)),
                "spent_total": fmt_usd(self.store.spent(self.backend)), "killed": self.killed()}
