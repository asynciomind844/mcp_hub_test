FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HUB_DB=/data/hub.sqlite PATH="/app/.venv/bin:$PATH"
COPY pyproject.toml uv.lock ./
RUN --mount=type=secret,id=ca,target=/run/secrets/ca \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca SSL_CERT_FILE=/run/secrets/ca; fi && \
    pip install --no-cache-dir uv==0.13.9 && uv sync --locked --no-dev --no-cache --no-install-project \
    && mkdir /data && chown 10001:10001 /data
COPY --chmod=644 auth.py connections.py demo.py hub.py journal.py stdio_clock.py upstream.py ./
COPY --chown=10001:10001 templates/ templates/
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "hub:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
