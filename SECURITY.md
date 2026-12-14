# Security notes

Threat model: a stranger finds the bot's username, or sends forged or replayed requests to the webhook URL, or the log or host is tampered with after the fact.

## The gate, in order (agent.py `process_update`, bot.py `WebhookApp`)

1. **Webhook:** `POST /webhook` without the exact `X-Telegram-Bot-Api-Secret-Token` gets 403 before the body is read as JSON (constant-time compare, `security.secrets_equal`). Bodies over 1 MB get 413.
2. **Replay:** the `update_id` must be new (SQLite `seen_updates`, 5000-id window). Duplicates and stale ids are dropped.
3. **Shape:** only private-chat text messages from human users are handled.
4. **Identity:** owner (`OWNER_CHAT_ID` or first `/start`, optionally with `OWNER_CLAIM_CODE`) or allowlisted. Everyone else is dropped with no reply, including a wrong claim code.
5. **Rate limit:** per chat, sliding window.
6. **Commands:** owner-only commands re-check the role. Anything that spends needs the owner, the active backend to accept the offer, all three caps to allow it and the kill switch off.

## Secrets
Token, claim code, webhook secret, LLM key and testnet key are read from the environment only, redacted from errors and logs, never written to the SQLite store or the call log (the generated webhook secret is stored in SQLite so a restart keeps matching Telegram's registration: protect the volume). Rotate the bot token with @BotFather (`/revoke`) if it ever leaks.

## Limits (honest list)
- The hash chain detects edits, deletions, insertions and reordering, and the SQLite anchor detects tail truncation, but someone who can rewrite **both** the log file and the database can forge a new chain. Ship the log elsewhere if that matters.
- The first-`/start` claim is a race against strangers until someone claims. Use `OWNER_CLAIM_CODE` or `OWNER_CHAT_ID`.
- Messages are untrusted input to the LLM. The LLM can only call the four Quno tools, and can't buy without `/confirm`.
- Telegram bot chats are not end-to-end encrypted: Telegram can read them.
- Offline-tested only so far; no external audit.

Report problems privately to the repository owner, not in a public issue.
