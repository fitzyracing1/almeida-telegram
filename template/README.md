# template/: the Grok Bot setup

This folder is the Grok Bot template that goes with the runtime in the repo root.

| File | What it is |
| --- | --- |
| `templates.config.json` | Template id, bot name, short description and which skills it installs (same shape as the siteless templates) |
| `telegram-agent-getting-started/SKILL.md` | Runs on the first chat: yes, one manual BotFather step, secret token, Railway deploy, getMe and test message, bot link |
| `telegram-agent/SKILL.md` | Ongoing skill: status, caps, kill switch, payments mode, redeploy and rollback |
| `DESCRIPTION.md` | The one-paragraph bot description |

Flow: someone imports the template, the bot says hi, they say **yes**, they send `/newbot` to @BotFather (the one step Telegram only allows from their own account), paste the token into a secret box (never chat), and the bot deploys the runtime, checks `getMe`, has them send `/start` as the test message, and reports the bot link.

Rules baked in: only bots the user owns, spend caps always on, testnet first (dry-run by default, no mainnet backend), no token or key in chat, memory, logs or commits, and no registry or oversight bot.

Status: written and reviewed locally. Not yet imported into a live Grok Bot, and the Railway steps have not been run against a real account (see "What a live test needs" in the root README).
