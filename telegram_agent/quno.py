"""Quno client: free /health and /v1/catalog, and paid routes through x402 (with caps, kill switch, dry-run default)."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from .calllog import CallLog, envelope_headers
from .httpx import Fetcher, HttpResponse
from .payments import (PaymentBackend, PaymentError, PaymentRefused, SpendDenied, SpendPolicy, fmt_usd,
                       parse_payment_required)

SERVICE = "quno"
MAX_TEXT = 3500


@dataclass
class QunoResult:
    ok: bool
    kind: str  # free | offer | dry-run | paid | refused | failed | error
    status: int = 0
    text: str = ""
    price_atomic: "int | None" = None
    network: "str | None" = None
    note: str = ""

    def render(self) -> str:
        head = {"free": "", "offer": "", "paid": "Paid. ", "dry-run": "", "refused": "Not paid: ",
                "failed": "Payment failed: ", "error": "Error: "}.get(self.kind, "")
        body = (self.note + ("\n" if self.note and self.text else "") + self.text).strip()
        return (head + body)[:MAX_TEXT]


def safe_route(base_url: str, route: str) -> str:
    """Only same-host paths on the configured Quno URL; no schemes, no host tricks."""
    route = (route or "").strip()
    if not route.startswith("/") or route.startswith("//") or "\\" in route or "@" in route or "\n" in route:
        raise ValueError("route must be a path on Quno, like /v1/catalog")
    url = base_url.rstrip("/") + route
    if urlparse(url).netloc != urlparse(base_url).netloc:
        raise ValueError("route must stay on the Quno host")
    return url


class QunoClient:
    def __init__(self, base_url: str, fetch: Fetcher, backend: PaymentBackend, policy: SpendPolicy, calllog: CallLog,
                 store: Any, timeout: float = 20.0) -> None:
        self.base_url, self._fetch, self.backend, self.policy = base_url.rstrip("/"), fetch, backend, policy
        self.log, self.store, self.timeout = calllog, store, timeout

    # one HTTP request, always logged as an agent call
    def _req(self, route: str, program: str, extra_headers: "dict[str, str] | None" = None, **log_extra: Any) -> tuple[HttpResponse, str]:
        url = safe_route(self.base_url, route)
        headers, cid = envelope_headers(self.log.agent_id, program)
        headers["Accept"] = "application/json"
        headers.update(extra_headers or {})
        t0 = time.monotonic()
        resp = self._fetch("GET", url, headers, None, self.timeout)
        self._last_ms = (time.monotonic() - t0) * 1000
        return resp, cid

    def _log(self, route: str, resp: HttpResponse, cid: str, kind: str, outcome: "str | None" = None, **extra: Any) -> None:
        self.log.record(service=SERVICE, method="GET", path=route, status=resp.status, kind=kind, outcome=outcome,
                        agent_call_id=cid, ms=getattr(self, "_last_ms", 0.0), **extra)

    def health(self) -> QunoResult:
        try:
            resp, cid = self._req("/health", "quno health")
        except Exception as e:  # noqa: BLE001
            return QunoResult(False, "error", note=f"could not reach Quno: {type(e).__name__}")
        self._log("/health", resp, cid, "free")
        return QunoResult(resp.status < 400, "free", resp.status, resp.text[:MAX_TEXT])

    def catalog(self) -> QunoResult:
        try:
            resp, cid = self._req("/v1/catalog", "quno catalog")
        except Exception as e:  # noqa: BLE001
            return QunoResult(False, "error", note=f"could not reach Quno: {type(e).__name__}")
        self._log("/v1/catalog", resp, cid, "free")
        if resp.status >= 400:
            return QunoResult(False, "error", resp.status, resp.text[:300])
        try:
            routes = json.loads(resp.text).get("routes", [])
            lines = [f"{r.get('price', '?'):>8}  {r.get('path')}" + (f" - {r['description'][:70]}" if r.get('description') else "")
                     for r in routes]
            return QunoResult(True, "free", 200, "Quno routes (price, path):\n" + "\n".join(lines))
        except Exception:  # noqa: BLE001
            return QunoResult(True, "free", 200, resp.text[:MAX_TEXT])

    def _challenge(self, route: str, program: str):
        resp, cid = self._req(route, program)
        if resp.status != 402:
            kind = "free" if resp.status < 400 else "rejected"
            self._log(route, resp, cid, kind)
            return resp, cid, None
        pr = parse_payment_required(resp.headers, resp.text)
        return resp, cid, pr

    def quote(self, route: str) -> QunoResult:
        """What would this route cost? Never pays."""
        try:
            resp, cid, pr = self._challenge(route, f"quno quote {route}")
        except ValueError as e:
            return QunoResult(False, "error", note=str(e))
        except PaymentRefused as e:
            return QunoResult(False, "error", 402, note=str(e))
        except Exception as e:  # noqa: BLE001
            return QunoResult(False, "error", note=f"could not reach Quno: {type(e).__name__}")
        if pr is None:
            return QunoResult(resp.status < 400, "free", resp.status, resp.text[:MAX_TEXT], note="(no payment needed)" if resp.status < 400 else "")
        offer = pr.accepts[0] if pr.accepts else None
        self._log(route, resp, cid, "offer", "declined", price_usd=float(offer.amount) / 1e6 if offer else None,
                  amount_atomic=str(offer.amount) if offer else None, network=offer.network if offer else None, asset="USDC")
        if offer is None:
            return QunoResult(False, "error", 402, note="402 without usable offers")
        return QunoResult(True, "offer", 402, price_atomic=offer.amount, network=offer.network,
                          note=f"{route} costs {fmt_usd(offer.amount)} USDC on {offer.network} (pay to {offer.pay_to[:8]}...{offer.pay_to[-4:]}). "
                               f"Backend: {self.backend.name}. Use /buy {route} to purchase.")

    def buy(self, route: str) -> QunoResult:
        """Pay for a route if the backend accepts the offer and every cap allows it."""
        try:
            resp, cid, pr = self._challenge(route, f"quno buy {route}")
        except ValueError as e:
            return QunoResult(False, "error", note=str(e))
        except PaymentRefused as e:
            return QunoResult(False, "refused", 402, note=str(e))
        except Exception as e:  # noqa: BLE001
            return QunoResult(False, "error", note=f"could not reach Quno: {type(e).__name__}")
        if pr is None:
            return QunoResult(resp.status < 400, "free", resp.status, resp.text[:MAX_TEXT])
        offers = [o for o in pr.accepts if self.backend.accepts(o)]
        first = pr.accepts[0] if pr.accepts else None
        price_usd = float(first.amount) / 1e6 if first else None
        if not offers:
            nets = ", ".join(sorted({o.network for o in pr.accepts})) or "none"
            self._log(route, resp, cid, "offer", "declined", price_usd=price_usd, network=first.network if first else None, asset="USDC")
            return QunoResult(False, "refused", 402, note=(
                f"the {self.backend.name} backend can't pay any of this route's offers (networks offered: {nets}). "
                f"Nothing was paid."))
        offer = offers[0]
        try:
            self.policy.check(offer.amount)
        except SpendDenied as e:
            self._log(route, resp, cid, "offer", "declined", price_usd=offer.amount / 1e6, amount_atomic=str(offer.amount),
                      network=offer.network, asset="USDC")
            return QunoResult(False, "refused", 402, price_atomic=offer.amount, network=offer.network, note=f"spend cap: {e}")
        try:
            auth = self.backend.authorize(offer, pr)
        except PaymentError as e:
            return QunoResult(False, "refused", 402, note=str(e))
        if auth.simulated:
            self.store.ledger_add(self.backend.name, route, offer.network, offer.amount, "simulated")
            self._log(route, resp, cid, "offer", "declined", price_usd=offer.amount / 1e6, amount_atomic=str(offer.amount),
                      network=offer.network, asset="USDC", dry_run=True)
            return QunoResult(True, "dry-run", 402, price_atomic=offer.amount, network=offer.network, note=(
                f"DRY RUN: would pay {fmt_usd(offer.amount)} USDC on {offer.network} for {route}. No payment was made. "
                f"Set PAYMENT_BACKEND=base-sepolia to pay on testnet."))
        row = self.store.ledger_add(self.backend.name, route, offer.network, offer.amount, "pending")
        try:
            resp2, cid2 = self._req(route, f"quno buy {route}", auth.headers)
        except Exception as e:  # noqa: BLE001
            self.store.ledger_set_status(row, "unknown")  # keep counting it: the signed auth may still settle
            return QunoResult(False, "failed", note=f"payment sent but no answer ({type(e).__name__}); counted against caps")
        if resp2.status < 400:
            self.store.ledger_set_status(row, "paid")
            self._log(route, resp2, cid2, "payment", "paid", payer=auth.payer, price_usd=offer.amount / 1e6,
                      amount_atomic=str(offer.amount), network=offer.network, asset="USDC")
            return QunoResult(True, "paid", resp2.status, resp2.text[:MAX_TEXT], price_atomic=offer.amount, network=offer.network,
                              note=f"{fmt_usd(offer.amount)} USDC on {offer.network}.")
        self.store.ledger_set_status(row, "failed")
        self._log(route, resp2, cid2, "payment", "failed", payer=auth.payer, price_usd=offer.amount / 1e6,
                  amount_atomic=str(offer.amount), network=offer.network, asset="USDC")
        return QunoResult(False, "failed", resp2.status, resp2.text[:300], price_atomic=offer.amount, network=offer.network)
