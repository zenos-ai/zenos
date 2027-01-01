# syntax=docker/dockerfile:1
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_HTTP_TIMEOUT=120

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir uv==0.9.26

WORKDIR /app
# Exactly the versions in uv.lock, the ones the tests run on. Before the code, so a code change
# does not download them again; the cache keeps finished downloads if a build is interrupted.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv export --frozen --no-dev --extra connect --no-emit-project -o /tmp/requirements.txt \
    && uv pip install --system --require-hashes -r /tmp/requirements.txt

COPY zenos ./zenos
RUN --mount=type=cache,target=/root/.cache/uv uv pip install --system --no-deps .

EXPOSE 8989
VOLUME ["/data"]
CMD ["python", "-m", "zenos.public.server", "--store", "/data/public.duckdb", "--host", "0.0.0.0"]
