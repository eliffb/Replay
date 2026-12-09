# Two stages: the first one has uv and installs the dependencies; the second one
# only gets the result, so uv and its caches are not in the image that runs.
FROM python:3.12-slim AS build

WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

# Dependencies first: this layer is rebuilt only when the lock file changes.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
COPY mock_llm ./mock_llm
COPY migrations ./migrations
RUN uv sync --locked --no-dev


FROM python:3.12-slim

# A process that gets taken over cannot change the image or install anything.
RUN useradd --system --uid 10001 --create-home --shell /usr/sbin/nologin replay \
    && mkdir /sandbox && chown replay /sandbox

WORKDIR /app
# The project is installed in place (editable): the migrations are found next
# to the source, so the paths have to stay the same in this stage.
COPY --from=build /app /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    REPLAY_SANDBOX=/sandbox

USER replay
EXPOSE 8000

# Meant for the API (the default command). Worker and publisher have no port;
# compose turns the check off for them.
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz', timeout=2)"]

CMD ["uvicorn", "replay.main:app", "--host", "0.0.0.0", "--port", "8000"]
