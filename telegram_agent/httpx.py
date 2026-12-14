"""Tiny HTTP layer. Everything that talks to the network goes through a Fetcher so tests can swap it."""
from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Mapping


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)  # lower-cased keys
    body: bytes = b""

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


# fetcher(method, url, headers, body, timeout) -> HttpResponse
Fetcher = Callable[[str, str, Mapping[str, str], "bytes | None", float], HttpResponse]


def urllib_fetch(method: str, url: str, headers: Mapping[str, str], body: "bytes | None", timeout: float) -> HttpResponse:
    req = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - https/http URLs only, built by us
            return HttpResponse(resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read(4_000_000))
    except urllib.error.HTTPError as e:  # 402 and friends are normal answers here
        return HttpResponse(e.code, {k.lower(): v for k, v in e.headers.items()}, e.read(4_000_000))
