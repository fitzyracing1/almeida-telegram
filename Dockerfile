FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 AGENT_DB=/data/agent.sqlite3 AGENT_CALL_LOG=/data/calls.jsonl
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY telegram_agent ./telegram_agent
# eth-account is only needed for PAYMENT_BACKEND=base-sepolia; build with --build-arg TESTNET=0 for a standard-library-only image
ARG TESTNET=1
RUN if [ "$TESTNET" = "1" ]; then pip install --no-cache-dir ".[testnet]"; else pip install --no-cache-dir .; fi \
 && useradd --create-home --uid 10001 agent && mkdir -p /data && chown agent /data
USER agent
VOLUME ["/data"]
# Railway/hosts set PORT; /health answers there. Secrets (TELEGRAM_BOT_TOKEN, keys) come from env only, never the image.
CMD ["python", "-m", "telegram_agent", "run"]
