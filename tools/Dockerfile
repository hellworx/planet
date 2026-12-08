FROM debian:bookworm
ENV DEBIAN_FRONTEND=noninteractive
ENV LANG=C.UTF-8
ENV LC_ALL=C.UTF-8

# Postgres client tooling from PGDG
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates gnupg locales wget \
    && locale-gen C.UTF-8 \
    && wget --quiet -O - https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        | gpg --dearmor -o /usr/share/keyrings/pgdg.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/pgdg.gpg] http://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get upgrade -y

# OSM import tooling + Python for ad-hoc scripts
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl \
        iputils-ping \
        nano \
        unzip \
        git \
        postgresql-client-17 \
        osm2pgsql \
        osmium-tool \
        gdal-bin \
        python3 \
        python-is-python3 \
        python3-dev \
        python3-lxml \
        python3-mapnik \
        python3-pip \
        python3-psycopg2 \
        python3-requests \
        python3-yaml \
    && apt-get clean autoclean \
    && apt-get autoremove --yes \
    && rm -rf /var/lib/{apt,dpkg,cache,log}/

# OpenStreetMap Carto style + import SQL (pinned tag - keep in sync with tileosm/Dockerfile)
RUN git clone --single-branch --branch v5.9.0 --depth 1 \
        https://github.com/gravitystorm/openstreetmap-carto.git /opt/openstreetmap-carto \
    && rm -rf /opt/openstreetmap-carto/.git

# Scripts are bind-mounted from ./tools/scripts at runtime
WORKDIR /opt/scripts
ENTRYPOINT ["sleep", "infinity"]
