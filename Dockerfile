# ── Stage 1: build the SvelteKit frontend ─────────────────────────────────────
FROM oven/bun:1-alpine AS frontend-build
WORKDIR /app
COPY frontend/package.json frontend/bun.lock ./
RUN bun install --frozen-lockfile
COPY frontend/ ./
RUN bun run build

# ── Stage 1b: the pinned ffmpeg (tunatale-xnv9.10) ─────────────────────────────
# Its own stage, copied from one file: the layer is reused until a pin or a flag moves.
# Trixie's full image has the compiler and zlib; the binary needs only zlib and libc there.
FROM buildpack-deps:trixie AS ffmpeg-build
RUN apt-get update && apt-get install -y --no-install-recommends nasm && rm -rf /var/lib/apt/lists/*
COPY build-ffmpeg.sh /src/
RUN TT_FFMPEG_HOME=/opt/tt-ffmpeg /src/build-ffmpeg.sh && install -D /opt/tt-ffmpeg/*/bin/ffmpeg /out/ffmpeg

# ── Stage 2: what the API image and its built data share ─────────────────────
# Python is uv's own build, the one the laptop and CI run, at the version in
# backend/.python-version; it carries its own SQLite and OpenSSL, so those match
# too. The uv:python3.14-* bases bring Docker's Python instead, at whatever patch
# the tag was last built with: ten months old on 2026-12-18 (tunatale-fc8f).
FROM ghcr.io/astral-sh/uv:0.13.12-trixie AS api-base
# Outside /root, so appuser can run it; and nothing else may stand in for it.
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_PYTHON_PREFERENCE=only-managed

RUN apt-get update && apt-get install -y --no-install-recommends curl zlib1g \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY --link --from=ffmpeg-build /out/ffmpeg /usr/local/bin/ffmpeg
RUN ffmpeg -version

COPY backend/.python-version ./
RUN uv python install

COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-group slovene --no-group norwegian --no-group alignment

# ── Stage 3: the built data, as a layer that changes only when the data does ─
# Every built-not-committed data file (the lemma tables' SQLite indexes, the NST
# lexicon and the compact Wolff lexicon): ~125 MB that the box used to pull again
# on every deploy. A layer is named by its bytes, so the same data must give the
# same bytes: the fixed hash seed makes the Wolff pickle identical from build to
# build (set order), and the fixed times do the same for the layer.
FROM api-base AS api-data

COPY backend/app ./app
RUN PYTHONHASHSEED=0 /app/.venv/bin/python -m app.build_data \
    && mkdir /built \
    && find app -path '*/data/*' \( -name '*.sqlite3' -o -name '*.pickle' \) -exec cp --parents {} /built/ \; \
    && find /built -exec touch -d @0 {} +

# ── Stage 4: production Python API ───────────────────────────────────────────
FROM api-base AS api

COPY --link --from=api-data /built/ /app/
COPY backend/app ./app

# The data is built above, so the running container never writes into /app
# (appuser does not own it) and the first request is not slow. The NST lexicon was
# missing from every image before app.build_data existed (tunatale-ip8q). The
# check runs in the final image: a build the running app would not accept as
# current, or a file the copy above missed, fails here, not as a four-minute
# restart on the box (tunatale-ote1).
RUN /app/.venv/bin/python -m app.build_data --check

RUN useradd --home-dir /data --no-create-home appuser \
    && chown appuser:appuser /app

USER appuser

EXPOSE 8000

CMD ["/app/.venv/bin/python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# ── Stage 5: Caddy reverse-proxy + static SPA ───────────────────────────────
FROM caddy:2-alpine AS web

COPY Caddyfile /etc/caddy/Caddyfile
COPY --from=frontend-build /app/build /srv

EXPOSE 80 443 443/udp
