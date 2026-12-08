# Makefile - planet: a dockerized planet-scale OpenStreetMap stack
#
# Configuration (ports, credentials, threads, memory caps) lives in .env

.PHONY: all build up down logs prepare bash psql import cache-flush \
        warmup-osm warmup-gl \
        nominatim-import nominatim-psql tilegl-assets tilegl-generate \
        tilegl-generate-offroad tilegl-generate-elevation \
        tilegl-generate-elevation-skadi

# the finer SRTM1 (~30 m) set, and where its gunzipped .hgt tiles land
SRTM_SKADI ?= /mnt/shared/srtm/skadi
SRTM_SKADI_DIR ?= /data/srtm/skadi-hgt

# default extract for this dev box (bare names resolve in /data/osm)
file ?= poland-20261206.osm.pbf

-include .env

all: build

build:
	docker compose build

up:
	docker compose up -d

down:
	docker compose down

logs:
	docker compose logs -f

# create the DATA_DIR tree once (bind mounts must pre-exist)
prepare:
	sudo mkdir -p $(DATA_DIR)/database $(DATA_DIR)/tiles $(DATA_DIR)/flat-nodes \
	    $(DATA_DIR)/nominatim/project $(DATA_DIR)/nominatim/flatnode \
	    $(DATA_DIR)/tilegl $(DATA_DIR)/cache
	sudo chown -R $(USER) $(DATA_DIR)

bash:
	docker compose exec tools bash

psql:
	docker compose exec tools ./psql.sh

# Import a PBF into postgres (render database) as a one-shot tools
# container, so TOOLS_MEM/OSM2PGSQL_CACHE from .env size the import
# directly (a cap only binds when the container is created). Destructive.
# Bare filenames are resolved in /data/import (bind-mounted from the
# host's /data/osm). Stop the renderers first (README "Import caveat"):
#   docker compose stop tileosm tilegl && make import file=poland-20261206.osm.pbf
import:
	docker compose run --rm --entrypoint bash tools -c "./import.sh $(file)"

# Flush every router cache zone: the carto `osm` zone, the per-style GL
# zones and the `shared` zone (style.json, sprites, glyphs, vector pbf).
# After a database re-import also expire the renderd cache:
#   docker compose exec tileosm touch /data/tiles/planet-import-complete
cache-flush:
	docker compose exec nginx sh -c "cd /var/cache/nginx && rm -rf osm styles shared && mkdir -p osm styles shared"

# Warm the renderd tile cache: render the configured extent (Poland bbox,
# zoom 0-12 by default) through render_list. LONG-RUNNING (hours) - it
# renders inside the tileosm container. Extra flags pass through, e.g.:
#   make warmup-osm ARGS="--force --zoom 8-10 --threads 4"
warmup-osm:
	docker compose exec -T tileosm python3 /opt/scripts/warmup_osm.py $(ARGS)

# Warm tileserver-gl rendered (raster) tiles through the nginx router - the
# only durable cache tileserver-gl has (the renderd cache above does not
# cover the GL styles). Long-running; a re-run skips what is already cached
# (X-Cache-Status: HIT). Examples:
#   make warmup-gl ARGS="--style offroad --zoom 5-10"
#   make warmup-gl ARGS="--style all --zoom 0-8"
#   make warmup-gl ARGS="--dry-run --style all --zoom 0-12"   # tile math only
warmup-gl:
	docker compose exec -T tools python3 /opt/scripts/warmup_gl.py $(ARGS)

# Import a PBF into the Nominatim database (shared postgresql service).
# Runs as a one-shot container from the same image as the nominatim API,
# so a raised NOMINATIM_MEM applies directly. Destructive: drops and
# recreates the nominatim database. LONG-RUNNING (~1-2 h for a
# country-sized PBF). Stop tileosm + tilegl first, e.g.:
#   NOMINATIM_MEM=6g make nominatim-import file=<name>.osm.pbf
nominatim-import:
	docker compose run --rm nominatim import $(file)

# psql into the nominatim database (as superuser, via the tools container)
nominatim-psql:
	docker compose exec tools ./psql.sh -d nominatim

# tileserver-gl assets: GL styles + sprites + glyphs (fonts) into
# ${DATA_DIR}/tilegl. One-off, needs the network; re-run with
# ARGS=--force to pick up a newer style/fonts pin.
tilegl-assets:
	DATA_DIR=$(DATA_DIR) ./tilegl/setup-assets.sh $(ARGS)

# Build the vector tiles (OpenMapTiles schema MBTiles) that tileserver-gl
# serves, from a PBF in the host's /data/osm. One-shot planetiler container.
# Overwrites ${DATA_DIR}/tilegl/planet.mbtiles. Poland: ~10-20 min, 1.7 GB.
# Extra planetiler flags pass through, e.g. ARGS="--maxzoom=12".
tilegl-generate:
	DATA_DIR=$(DATA_DIR) ./tilegl/generate-mbtiles.sh $(file) $(ARGS)

# Build the offroad overlay MBTiles (single `offroad` layer: tracks / trails /
# unpaved roads from z11 with raw surface + tracktype tags) that the offroad
# style draws its quality tiers from. Overwrites
# ${DATA_DIR}/tilegl/offroad.mbtiles. Poland: a few minutes, ~200 MB.
tilegl-generate-offroad:
	DATA_DIR=$(DATA_DIR) ./tilegl/generate-offroad-mbtiles.sh $(file) $(ARGS)

# Build the SRTM-derived relief tilesets the offroad style draws from: 20 m
# contour lines (contours.mbtiles) + hillshade (hillshade.mbtiles) out of the
# DEM in ${SRTM_ROOT} (default /data/srtm). One-shot GDAL (tools image) +
# planetiler container, no OSM PBF involved. Overwrites both files in
# ${DATA_DIR}/tilegl and rebuilds the offroad style. Poland: ~15-40 min.
#   make tilegl-generate-elevation
#   make tilegl-generate-elevation ARGS="--skip-hillshade --force"
tilegl-generate-elevation:
	DATA_DIR=$(DATA_DIR) ./tilegl/generate-elevation-mbtiles.sh $(ARGS)

# Same relief, from the finer SRTM1 (~30 m) skadi set at ${SRTM_SKADI}: the
# 66 Poland tiles (N49-N54 x E014-E024) are gunzipped into ${SRTM_SKADI_DIR}
# first, because the SRTMHGT driver cannot read .hgt.gz. The script rebuilds
# the cached DEM by itself when SRTM_PATTERN changes, so no --force needed.
#   make tilegl-generate-elevation-skadi
#   make tilegl-generate-elevation-skadi ARGS="--skip-hillshade"
tilegl-generate-elevation-skadi:
	@mkdir -p $(SRTM_SKADI_DIR)
	@for lat in 49 50 51 52 53 54; do for lon in 014 015 016 017 018 019 020 021 022 023 024; do \
	    f=$(SRTM_SKADI_DIR)/N$${lat}E$${lon}.hgt; \
	    [ -s $$f ] || gzip -dc $(SRTM_SKADI)/N$${lat}/N$${lat}E$${lon}.hgt.gz > $$f; \
	done; done
	@echo "SRTM1 tiles: $$(ls $(SRTM_SKADI_DIR)/*.hgt | wc -l)"
	DATA_DIR=$(DATA_DIR) SRTM_PATTERN='$(SRTM_SKADI_DIR)/*.hgt' \
	    ./tilegl/generate-elevation-mbtiles.sh $(ARGS)
