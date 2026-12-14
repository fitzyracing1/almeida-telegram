# telegram-agent

**A bot to secure Telegram calls, then turn it into an agent.** Everybody gets a bot; this makes the bot safe to talk to, then gives it a brain, memory and a wallet with a leash.

> **Status: template draft, local only.** Built and tested against a fake Telegram API. Not yet run against a real bot token, not deployed, not published. **License: all rights reserved, source-available for viewing only** (see [LICENSE](LICENSE), [NOTICE](NOTICE), [IDEA.md](IDEA.md)). It is not a registry and has no master or oversight bot: each agent stands alone.

Python 3.10+, standard library only (the optional testnet payment backend needs [eth-account](https://pypi.org/project/eth-account/)).

## Part 1: secure the calls

Every update goes through the same gate before anything else happens (see [SECURITY.md](SECURITY.md)):

| Protection | How |
| --- | --- |
| **Webhook authenticity** | Telegram's `secret_token` comes back in the `X-Telegram-Bot-Api-Secret-Token` header. It is compared with `hmac.compare_digest` (constant time); missing or wrong gets 403 and nothing runs. The secret is generated (32 random bytes) and stored if you don't set one |
| **Owner / allowlist only, silent drop** | The first `/start` claims ownership (optionally needing a claim code), or set `OWNER_CHAT_ID`. The owner can `/allow` others. Everyone else gets **no reply at all**: a stranger can't tell a bot is there. Groups, channels and other bots are ignored |
| **Per-chat rate limits** | Sliding window per chat (default 20 messages / 60 s). The owner gets one "slow down" notice per window; excess is dropped |
| **Replay / duplicate protection** | Every `update_id` is remembered in SQLite (survives restarts). A duplicate, or an id far behind the newest, is dropped. Webhook still answers 200 so Telegram stops retrying |
| **Token hygiene** | The token is read only from `TELEGRAM_BOT_TOKEN`. Errors and logs are scrubbed (`<token>`), config `repr` hides every secret, access logs are off, the token is never sent to Quno or an LLM |
| **Tamper-evident call log** | Every outgoing call is a JSONL entry with `prev_hash` and `hash` (sha256 over the agent-call-system canonical JSON). Edit, delete, insert or reorder an entry and `/verify` says so; an anchor in SQLite also catches tail truncation |
| **Compatible call graph** | Entries use the quno-calls event fields and requests carry `X-Agent-Id` and `X-Agent-Call` (the agent-call-system envelope), so these agents show up in a call graph |

```bash
python -m telegram_agent graph          # caller -> service:route table
python -m telegram_agent graph --mermaid
python -m telegram_agent verify         # check the hash chain from the shell
```

## Part 2: turn the bot into an agent

- **Memory:** per-chat history in SQLite (`AGENT_DB`), sent to the LLM (last `HISTORY_LIMIT` messages), wipe with `/forget`.
- **LLM:** any OpenAI-compatible endpoint (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`) with tool calling; with no keys it runs in a rule/echo mode, and falls back to it if the endpoint fails.
- **Tools:** a Quno client for https://quno-production.up.railway.app: free `/health` and `/v1/catalog`, quotes, and paid routes via x402. An LLM asking to buy something only creates a pending purchase; the owner must `/confirm`. Only same-host paths are allowed.
- **Payments** ([payments.py](telegram_agent/payments.py)): `PAYMENT_BACKEND=dry-run` (default) never signs or pays and records what it would have paid. `base-sepolia` signs an EIP-3009 USDC authorization on Base Sepolia only, using a key **you** supply in `X402_TESTNET_PRIVATE_KEY`; it refuses any other network, so it cannot pay Quno's mainnet routes. There is no mainnet backend. The code never creates, prints or stores a key.
- **Spend caps:** per call $0.05, per day $0.25, total $1.00 by default (`SPEND_CAP_*_USD`), kept in a SQLite ledger. **Kill switch:** `/stop` halts payments and LLM calls until `/resume` (`KILL_SWITCH=1` forces it from the environment).

### Commands
Owner: `/help /status /spend /stop /resume /allow <id> /deny <id> /allowed /verify /calls /buy <route> /confirm /cancel /catalog /health /quote <route> /forget /whoami`. Allowlisted users: `/catalog /health /quote /forget /whoami /help` and chat.

## Run it

```bash
pip install -e ".[dev]"       # pytest + eth-account; the runtime itself needs nothing
python -m pytest -q           # 69 tests, no network (sockets are blocked during tests)
python -m telegram_agent demo # scripted run against the FAKE Telegram API and fake Quno

export TELEGRAM_BOT_TOKEN=...      # from @BotFather: send /newbot
python -m telegram_agent check     # getMe only; prints the bot link
python -m telegram_agent run       # long polling (default); TELEGRAM_MODE=webhook for webhook mode
```

Long polling needs no public URL. Webhook mode needs `WEBHOOK_URL` (or `RAILWAY_PUBLIC_DOMAIN`), serves `POST /webhook` and `GET /health` on `$PORT` and registers the webhook with the generated secret. See [.env.example](.env.example) for every variable.

## Deploy (Railway, one-click-ish)

1. Create a bot with @BotFather (`/newbot`) and keep the token.
2. Railway: **New Project → Deploy from GitHub repo** (your copy of this repo). It builds the [Dockerfile](Dockerfile); [railway.json](railway.json) sets the `/health` check.
3. Variables: `TELEGRAM_BOT_TOKEN` (secret), `TELEGRAM_MODE=webhook`, `OWNER_CLAIM_CODE` (recommended), `PAYMENT_BACKEND=dry-run`. Generate a domain and set `WEBHOOK_URL` to it.
4. Add a **volume mounted at `/data`** (small monthly cost) so memory, the allowlist, replay state and the call log survive redeploys. Without it they reset on every deploy.
5. Open your bot in Telegram, send `/start <claim code>`, then `/verify`.

Anywhere that runs a container works the same way (Fly.io, Render, a VPS): `docker build -t telegram-agent . && docker run -e TELEGRAM_BOT_TOKEN -v agent-data:/data telegram-agent`. (The Dockerfile has not been built on the box this was written on: no Docker there.)

## "Use this template" and the Grok Bot flow

- **Grok Bot:** [template/](template/) is the Grok Bot setup. Someone imports it, says **yes**, sends `/newbot` to @BotFather (the one step Telegram only allows from their own account; the bot can guide them through Telegram Web), pastes the token into a secure secret box (never chat), and the bot deploys this runtime on Railway, verifies `getMe` plus a `/start` test message, and reports the bot link. Rules: only bots the user owns, spend caps on, testnet first.
- **GitHub:** once the repo is published and marked a template (Settings → General → *Template repository*), **Use this template → Create a new repository** gives each person their own copy to deploy. Note the licence: this copy is all rights reserved, so using it needs the owner's written permission.

## What a live test needs

A real bot token from @BotFather, a place to run it (Railway project + a small volume), and you sending `/start`. For testnet payments, also a throwaway Base Sepolia key funded with test USDC and a testnet x402 service (Quno itself quotes Base mainnet, which the testnet backend refuses by design, so against Quno you will see "can't pay" or a dry run). For the LLM, an OpenAI-compatible key. None of that has been done yet.

## Layout

`telegram_agent/` (`bot.py` wiring, polling, webhook · `agent.py` gate and commands · `security.py` · `calllog.py` hash-chained log and graph · `quno.py` · `payments.py` · `llm.py` · `store.py` SQLite · `telegram_api.py` · `fakes.py` and `demo.py` for offline runs) · `tests/` · `template/` · `Dockerfile` · `railway.json`
