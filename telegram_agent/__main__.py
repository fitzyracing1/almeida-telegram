"""CLI:  python -m telegram_agent [run | check | graph | verify | demo]"""
from __future__ import annotations

import sys

from .bot import main
from .calllog import CallLog, build_graph, render_graph, verify_chain
from .config import Config


def _demo() -> int:
    from .demo import run_demo
    return run_demo()


def cli(argv: "list[str] | None" = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "run"
    if cmd == "run":
        return main()
    if cmd == "demo":
        return _demo()
    cfg = Config.from_env()
    if cmd == "check":  # getMe only: confirms the token works and prints the bot link
        from .telegram_api import TelegramAPI, TelegramError
        try:
            me = TelegramAPI(cfg.token, cfg.telegram_api_base).get_me()
        except TelegramError as e:
            print("check failed:", e)
            return 1
        print(f"ok: @{me.get('username')}  https://t.me/{me.get('username')}")
        return 0
    if cmd in ("graph", "verify"):
        path = argv[1] if len(argv) > 1 and not argv[1].startswith("--") else cfg.call_log
        if cmd == "verify":
            ok, msg = verify_chain(path)
            print(("OK " if ok else "FAILED ") + msg)
            return 0 if ok else 1
        fmt = "mermaid" if "--mermaid" in argv else "table"
        print(render_graph(build_graph(CallLog(path, "x").events()), fmt))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(cli())
