#!/usr/bin/env bash
set -euo pipefail

# Configure renderd threads
sed -i -E "s/num_threads=[0-9]+/num_threads=${THREADS:-4}/g" /etc/renderd.conf

# Render mapnik.xml from the template with the database connection details
CARTO_DIR=/opt/openstreetmap-carto
cp "${CARTO_DIR}/mapnik.xml.orig" "${CARTO_DIR}/mapnik.xml"
sed -i \
    -e "s|%POSTGRES_HOST%|${POSTGRES_HOST}|g" \
    -e "s|%POSTGRES_PORT%|${POSTGRES_PORT}|g" \
    -e "s|%POSTGRES_DB%|${OSM_DB}|g" \
    -e "s|%POSTGRES_USER%|${OSM_DB_USER}|g" \
    -e "s|%POSTGRES_PASSWORD%|${OSM_DB_PASSWORD}|g" \
    "${CARTO_DIR}/mapnik.xml"

# Tile-expiry marker ("planet-import-complete") for mod_tile/renderd: cached
# tiles older than this file's mtime count as expired. Without the file,
# mod_tile falls back to "now - 3 days", so the whole cache quietly expires
# and every browsed tile is re-rendered (and renderd gets re-render requests
# for tiles it just sent). The epoch mtime means "static data - cached tiles
# stay current". After re-importing the database, expire the whole cache with:
#   docker compose exec tileosm touch /data/tiles/planet-import-complete
[ -e /data/tiles/planet-import-complete ] \
    || touch -a -m -d "@1" /data/tiles/planet-import-complete

# apache in the background, renderd in the foreground
service apache2 start
exec renderd -f -c /etc/renderd.conf
