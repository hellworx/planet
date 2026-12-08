# Nominatim geocoder - nominatim-db/nominatim-api pinned release from PyPI
# (the two packages are versioned together), plus the osm2pgsql + psql
# clients needed for the import. Talks to the stack's shared postgresql
# service - no database lives in this image.

#############################################
# Stage 1: build the Python virtualenv
#############################################
FROM ubuntu:24.04 AS builder

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential pkg-config ca-certificates \
        python3 python3-venv python3-dev \
        libicu-dev libpq-dev libxml2-dev libxslt-dev zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

# Pin the release - keep it explicit so upgrades are visible
ARG NOMINATIM_VERSION=5.3.2

# venv path is identical in builder and runtime so the COPY just works
RUN python3 -m venv /opt/nominatim-venv \
    && /opt/nominatim-venv/bin/pip install --no-cache-dir --upgrade pip wheel

# psycopg[binary] first: gives the fast binary libpq driver
RUN /opt/nominatim-venv/bin/pip install --no-cache-dir "psycopg[binary]"

# db backend (import/admin CLI) + api frontend + web stack.
# NB: no osmium bindings on purpose - they are only needed for the optional
# continuous-update (replication) path, not for import or serving.
RUN /opt/nominatim-venv/bin/pip install --no-cache-dir \
        "nominatim-db==${NOMINATIM_VERSION}" \
        "nominatim-api==${NOMINATIM_VERSION}" \
        "falcon>=3.0" uvicorn gunicorn \
    && /opt/nominatim-venv/bin/nominatim --version

#############################################
# Stage 2: slim runtime
#############################################
FROM ubuntu:24.04

ARG DEBIAN_FRONTEND=noninteractive
ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/nominatim-venv/bin:$PATH \
    NOMINATIM_PROJECT_DIR=/srv/nominatim/project

# osm2pgsql >= 1.8 is required by Nominatim 5.x (Ubuntu 24.04 ships 1.8.0)
# + psql client for role/db setup in import.sh + curl for healthchecks
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        osm2pgsql postgresql-client libicu74 curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && osm2pgsql --version

COPY --from=builder /opt/nominatim-venv /opt/nominatim-venv
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN mkdir -p /srv/nominatim/project /data /flatnode

WORKDIR /srv/nominatim/project
EXPOSE 8088

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["serve"]
