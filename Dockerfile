# relay gateway image. Built by docker compose; the same image runs the
# demo client (scripts/demo_traffic.py). The `test` stage runs the tests.
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_INDEX_URL=https://pypi.org/simple \
    PATH=/opt/venv/bin:$PATH

RUN pip install --no-cache-dir uv==0.9.9
WORKDIR /app

# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY relay ./relay
COPY scripts ./scripts
COPY deploy ./deploy
COPY relay.yaml ./
RUN uv sync --frozen --no-dev

FROM base AS test
RUN uv sync --frozen
COPY tests ./tests
CMD ["pytest", "-q", "-p", "no:cacheprovider"]

FROM base
RUN useradd --create-home relay
USER relay
EXPOSE 8000
CMD ["uvicorn", "relay.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
