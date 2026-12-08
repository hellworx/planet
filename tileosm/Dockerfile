FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
ENV LANG=C.UTF-8
ENV LC_ALL=C.UTF-8

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates gnupg lsb-release locales wget \
    && locale-gen C.UTF-8 \
    && apt-get upgrade -y

# Tile server stack (apache + mod_tile + renderd + mapnik + carto)
# Based on https://switch2osm.org/serving-tiles/manually-building-a-tile-server-18-04-lts/
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        apache2 \
        libapache2-mod-tile \
        renderd \
        git \
        curl \
        gdal-bin \
        libmapnik-dev \
        mapnik-utils \
        node-carto \
        patch \
        python3 \
        python-is-python3 \
        python3-mapnik \
        python3-psycopg2 \
        python3-requests \
        python3-yaml \
        unzip \
        fonts-hanazono \
        fonts-noto-cjk \
        fonts-noto-hinted \
        fonts-noto-unhinted \
        fonts-unifont \
    && apt-get clean autoclean \
    && apt-get autoremove --yes \
    && rm -rf /var/lib/{apt,dpkg,cache,log}/

# OpenStreetMap Carto style (pinned tag - keep in sync with tools/Dockerfile)
RUN git clone --single-branch --branch v5.9.0 --depth 1 \
        https://github.com/gravitystorm/openstreetmap-carto.git /opt/openstreetmap-carto \
    && rm -rf /opt/openstreetmap-carto/.git
COPY project.mml.patch.v5.9.0 /tmp/project.mml.patch
RUN cd /opt/openstreetmap-carto \
    && patch -p0 < /tmp/project.mml.patch \
    && carto project.mml > mapnik.xml.orig \
    && rm /tmp/project.mml.patch

# Carto font downloads (best effort - a missing font just degrades labels)
RUN cd /opt/openstreetmap-carto \
    && (scripts/get-fonts.sh || true) \
    && mkdir -p fonts \
    && (mv fonts/* /usr/share/fonts/truetype/ 2>/dev/null || true)

# Renderd + Apache configuration
COPY renderd.conf /etc/renderd.conf
COPY index.html /var/www/html/index.html
COPY apache.conf /etc/apache2/sites-available/000-default.conf
RUN echo "LoadModule tile_module /usr/lib/apache2/modules/mod_tile.so" >> /etc/apache2/conf-available/mod_tile.conf \
    && echo "LoadModule headers_module /usr/lib/apache2/modules/mod_headers.so" >> /etc/apache2/conf-available/mod_headers.conf \
    && a2enconf mod_tile \
    && a2enconf mod_headers \
    && ln -sf /dev/stdout /var/log/apache2/access.log \
    && ln -sf /dev/stderr /var/log/apache2/error.log

# Tile cache: /data/tiles is bind-mounted at runtime,
# symlinked into renderd's tile directory
RUN mkdir -p /var/cache/renderd /data/tiles /run/renderd \
    && rm -rf /var/cache/renderd/tiles \
    && ln -s /data/tiles /var/cache/renderd/tiles \
    && chown -R _renderd:_renderd /data/tiles

COPY run.sh /run.sh
RUN chmod +x /run.sh
WORKDIR /
CMD ["/run.sh"]
