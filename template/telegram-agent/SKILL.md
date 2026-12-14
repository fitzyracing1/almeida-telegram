---
name: telegram-agent
description: >-
  Use when the owner asks about their Telegram agent: its status, who may talk to it, its spend caps or kill switch,
  payments mode, call log, or a redeploy or rollback of the Railway service.
---
# Telegram agent (ongoing)

The deployed agent is this repo's runtime (Python, standard library only). You manage its Railway service for the owner; the agent itself is controlled by the owner in Telegram.

## What you can check without asking
- `GET <domain>/health`: bot username, mode, whether an owner is claimed, payments backend, kill switch, updates handled. No ids or secrets in it.
- Railway: `describeService`, `listDeployments`, `getDeploymentDiagnosis` for failures.

## Commands the owner types to the bot (not you)
`/status` `/spend` `/stop` (kill switch: no payments, no LLM calls) `/resume` `/allow <id>` `/deny <id>` `/allowed` `/verify` (hash-chain check of the call log) `/calls` `/catalog` `/quote <route>` `/buy <route>` `/forget`.

## Things only the owner can change, and only on their explicit say-so in this chat
- Payments mode: `dry-run` (default) or `base-sepolia` (testnet; throwaway key through a secret request as `X402_TESTNET_PRIVATE_KEY`). There is no mainnet backend. Say so if asked.
- Spend caps: `SPEND_CAP_PER_CALL_USD`, `SPEND_CAP_PER_DAY_USD`, `SPEND_CAP_TOTAL_USD`. Defaults are $0.05, $0.25, $1.00. Do not raise them on your own.
- An LLM: `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY` (secret request). Without them the agent runs in no-key rule mode.
- `KILL_SWITCH=1` stops payments and LLM calls until it is unset and the service is redeployed.

## Hard rules
- Only the owner's own bot. Never operate on a token you did not get from the owner in this chat's secret box.
- Never print, store or log a token or key. Never make a real payment. Never touch a mainnet wallet.
- Rollback = `redeploy` the previous deployment; the volume at `/data` keeps memory and the call log.
