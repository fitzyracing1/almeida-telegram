# The idea: everybody gets a bot, then the bot becomes an agent

**Dated:** December 13, 2026 (America/New_York; evening, local time of the working draft)
**Author / owner:** Joshua Almeida (GitHub: fitzyracing1)
**Status:** template draft, built locally. Not published, not deployed. All rights reserved (see LICENSE).

## The concept in one paragraph

Telegram lets anyone make a bot in about 30 seconds through @BotFather. This project is a **bot to secure Telegram
calls, and then turn that bot into an agent**. The secured part comes first: every update that reaches the bot is
authenticated, deduplicated, rate-limited and answered only for its owner (and anyone the owner allows), and every
outgoing call the bot makes is recorded in a tamper-evident log. The agent part comes second: with the calls secured,
the bot gets memory, an LLM (any OpenAI-compatible endpoint, or none), tools, and the ability to buy data from services
such as Quno over x402, behind spend caps and a kill switch.

It ships as a **Grok Bot template**: a person imports it and says "yes", their Grok Bot walks them through the one
step only they can do (@BotFather's /newbot), takes the token through a secret box, deploys the runtime, verifies it
and hands back a bot link. One agent per person, for that person.

## What it is not

- **Not a registry** and not a directory of agents.
- **No master bot, no oversight, no central control.** Nothing phones home. Each agent is independent.
- Not a way to attach agents to other people's bots. Only bots the user owns.
- Not a way to move real money yet: payments are dry-run by default, Base Sepolia testnet as the first real option,
  with no mainnet backend.

## Building blocks

| Block | Where |
| --- | --- |
| Secured Telegram calls (secret_token check, silent drop, rate limits, replay protection, token redaction) | `telegram_agent/security.py`, `agent.py`, `bot.py` |
| Tamper-evident call log, hash-chained with the agent-call-system digest, checked by `/verify` | `telegram_agent/calllog.py` |
| Call graph compatible with fitzyracing1/agent-call-system and quno-calls | `calllog.py`, `python -m telegram_agent graph` |
| Agent: SQLite memory, pluggable LLM, Quno tool | `agent.py`, `llm.py`, `quno.py` |
| Payments: dry-run, Base Sepolia, caps, kill switch | `payments.py` |
| Grok Bot template | `template/` |
