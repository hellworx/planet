# Planet

A **dockerized planet-scale OpenStreetMap stack**: classic raster tiles,
MapLibre GL vector/raster tiles with custom map styles, a Nominatim geocoder,
an nginx caching router and a demo web app — all built from one OSM PBF
extract on a single host, with no third-party tile or geocoding service.

```
browser ─► nginx router :19080 ─┬─► /tiles/osm/  -> tileosm     (openstreetmap-carto raster tiles)
                                ├─► /tiles/gl/   -> tilegl      (vector tiles + 9 GL styles as raster)
                                ├─► /nominatim/  -> nominatim   (search + reverse geocoding)
                                └─► /            -> demo        (Angular map + search app)
                          postgresql :19543 (osm + nominatim databases)
```

## What's inside

| service | what it is | where its data lives |
|---|---|---|
| `nginx` | the entry point: routing + on-disk tile caches (`/tiles/gl/` per style for 1 year, `/tiles/osm/` 1 day, `/nominatim/` uncached) | `${DATA_DIR}/cache` |
| `tileosm` | apache + mod_tile + renderd + mapnik + openstreetmap-carto v5.9.0 (raster tiles at `/tiles/osm/`) | `${DATA_DIR}/tiles` |
| `tilegl` | tileserver-gl v5.7.0 — vector tiles (OpenMapTiles) + 9 GL styles rendered to raster (at `/tiles/gl/`) | `${DATA_DIR}/tilegl` |
| `nominatim` | Nominatim 5.3.2 geocoder API in its own container; imports run as a one-shot of the same image | `${DATA_DIR}/nominatim` |
| `postgresql` | PostGIS 17-3.5, hosts the `osm` and `nominatim` databases | `${DATA_DIR}/database` |
| `tools` | osm2pgsql / osmium / GDAL / psql / python workbench for imports and scripts | `${DATA_DIR}/flat-nodes` |
| `demo` | Angular 21 + MapLibre GL JS map app (3D globe at low zoom, basemap switcher, search) | — (static build) |

`DATA_DIR` defaults to `/nvme/planet` (set it in `.env`). PBFs live in the
host's `/data/osm` and are never copied into the repo.

## Requirements

- Docker + docker compose plugin
- A disk for `DATA_DIR` (a Poland extract needs ~70 GB for both databases +
  tiles; the planet needs several TB) and the OSM extract in `/data/osm`
  (e.g. from [Geofabrik](https://download.geofabrik.de/))
- 8 GB RAM — the serving stack is sized to fit (see the budget below)
- Dev-only credentials ship in `.env.example` — never expose the stack
  publicly as-is

## Quick start

```bash
git clone <this repo> && cd planet
cp .env.example .env                  # dev-only defaults for an 8 GB box

make prepare            # create the DATA_DIR tree (sudo, once)
make build              # build the images (tileosm compiles mapnik.xml, ~10-20 min)
make up                 # start all seven services
docker compose ps       # postgresql healthy; nominatim/demo stay unhealthy until data exists

# load data (each is independent, all long-running - background them).
# On an 8 GB box stop the serving-heavy containers first (see the budget):
docker compose stop tileosm tilegl
nohup make import file=poland-20261206.osm.pbf > /tmp/import.log 2>&1 &
nohup make nominatim-import file=poland-20261206.osm.pbf > /tmp/nominatim.log 2>&1 &
make tilegl-assets
nohup make tilegl-generate file=poland-20261206.osm.pbf > /tmp/mbtiles.log 2>&1 &
make tilegl-generate-offroad file=poland-20261206.osm.pbf
docker compose start tileosm tilegl

# expire stale caches and reload
docker compose exec tileosm touch /data/tiles/planet-import-complete
docker compose restart tilegl
docker compose exec nginx sh -c "find /var/cache/nginx/styles -mindepth 2 -maxdepth 2 -exec rm -rf {} +; find /var/cache/nginx/shared -mindepth 1 -maxdepth 1 -exec rm -rf {} +"

open http://localhost:19080/
```

Optional: SRTM relief for the `offroad` style
(`make tilegl-generate-elevation`) and tile prerendering (`make warmup-osm`,
`make warmup-gl`).

## Memory budget (8 GB dev box)

| service | cap | notes |
|---|---|---|
| postgresql | 2.5 g | shared_buffers 1 G, sized by postgresql/postgresql.conf |
| tileosm | 2 g | `RENDER_THREADS=2` (mapnik needs ~0.5-1 GB per render thread) |
| tilegl | 1 g | GL renderer pool 1-2 (tilegl/config.json) |
| nominatim | 1 g | 1 uvicorn worker for the API |
| tools | 512 m | idle; raised for imports |
| nginx | 64 m | |
| demo | 64 m | |

**Import caveat:** imports temporarily need more RAM than serving. On an
8 GB box stop `tileosm` + `tilegl` first, then raise the importer over them:

```bash
docker compose stop tileosm tilegl
TOOLS_MEM=4g OSM2PGSQL_CACHE=2048            make import file=<name>.pbf
NOMINATIM_MEM=4g NOMINATIM_OSM2PGSQL_CACHE=2048  make nominatim-import file=<name>.pbf
docker compose start tileosm tilegl
```

(`TOOLS_MEM`/`NOMINATIM_MEM` must take effect at container creation — export
them, run `docker compose up -d tools` / keep the one-shot `run` fresh, and
run only one import at a time.)

## Endpoints

| what | where |
|---|---|
| **Demo app** — map + Nominatim search (main entry point) | <http://localhost:19080/> |
| Carto raster tiles through the router | `:19080/tiles/osm/{z}/{x}/{y}.png` |
| GL raster styles through the router | `:19080/tiles/gl/styles/{basic\|positron\|dark-matter\|light\|dark\|white\|black\|hybrid\|offroad}/{z}/{x}/{y}.png` |
| Nominatim through the router | `:19080/nominatim/search?q=…` |
| tileosm directly (Leaflet index) | <http://localhost:19070/> |
| tileserver-gl viewer, vector tiles, static maps | <http://localhost:19100/> , `/data/openmaptiles/{z}/{x}/{y}.pbf` |
| Nominatim API directly | <http://localhost:19090/> (`/search`, `/reverse`, `/status`) |
| Router cache status header | `curl -sI localhost:19080/tiles/gl/styles/basic/6/33/21.png \| grep X-Cache-Status` |
| PostgreSQL (both databases) | `psql -h localhost -p 19543 -U postgres` |

```bash
curl -s http://localhost:19080/healthz                                   # ok
curl -s http://localhost:19090/status                                    # OK
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:19080/tiles/osm/10/569/346.png
curl -sI http://localhost:19080/tiles/osm/10/569/346.png | grep X-Cache-Status   # MISS, then HIT
```

The first request for a cold tile renders on demand (30–90 s; mod_tile waits
up to 5 minutes); warm tiles serve in <10 ms.

## Daily commands

```bash
make build up            # build + start
make logs                # follow logs
make down                # stop (data stays in DATA_DIR)
make bash                # shell in the tools container
make psql                # psql as superuser
make nominatim-psql      # psql into the nominatim database

make import file=<name>.pbf               # osm2pgsql -> osm DB          (~1 h Poland, destructive)
make nominatim-import file=<name>.pbf     # Nominatim DB                 (1-2 h Poland, destructive)
make tilegl-assets                        # styles, sprites, fonts       (network, minutes)
make tilegl-generate file=<name>.pbf      # OpenMapTiles MBTiles         (~11 min Poland)
make tilegl-generate-offroad file=<name>.pbf  # offroad overlay MBTiles  (~200 MB)
make tilegl-generate-elevation            # SRTM relief (contours + hillshade)
make warmup-osm ARGS="--zoom 0-12"        # prerender renderd tiles      (hours)
make warmup-gl ARGS="--style all --zoom 0-8"  # prerender GL styles      (hours)
```

## Updates, caches and gotchas

- After a **database re-import** expire the renderd cache and flush the
  router; after a **style/MBTiles rebuild** reload tilegl and flush the
  router:

  ```bash
  docker compose exec tileosm touch /data/tiles/planet-import-complete
  docker compose restart tilegl
  docker compose exec nginx sh -c "find /var/cache/nginx/styles -mindepth 2 -maxdepth 2 -exec rm -rf {} +; find /var/cache/nginx/shared -mindepth 1 -maxdepth 1 -exec rm -rf {} +"
  ```

- The import scripts are **destructive** (they drop their database); flat
  node caches are reused only for the same PBF.
- The openstreetmap-carto **v5.9.0 pin is in two Dockerfiles**
  (`tileosm/`, `tools/`) — bump both together.
- tileserver-gl renders through **software GL only** (no GPU path); its
  speed is limited by the process, not by cores.

## The GL styles

| style | what it is |
|---|---|
| `basic`, `positron`, `dark-matter` | stock OSM Bright v1.20 / Positron v1.9 / Dark Matter v1.9, rewritten to local sources |
| `dark`, `light` | OSM Bright recoloured — a rich dark basemap and a high-contrast light one |
| `white`, `black` | monochrome pair for black-toner printing (exact inverses) |
| `hybrid` | transparent label overlay (borders, names, peaks) for satellite imagery |
| `offroad` | semi-topographic map for planning offroad trips: track quality tiers, terrain, relief, parks, POIs |

They are **generated** from OSM Bright by the `tilegl/build-*.py` builders —
never hand-edited. Internals and all tunables:
[`docs/TileServerStyleReference.md`](docs/TileServerStyleReference.md); the
map legend: [`docs/OffroadLegend.md`](docs/OffroadLegend.md).

## Documentation

| document | contents |
|---|---|
| [`docs/ProjectDocumentation.md`](docs/ProjectDocumentation.md) | the manual: architecture, components, data pipelines, operations, gotchas |
| [`docs/TileServerStyleReference.md`](docs/TileServerStyleReference.md) | tileserver-gl internals, style format, offroad/relief deep dive, all tunables |
| [`docs/OffroadLegend.md`](docs/OffroadLegend.md) | what every symbol on the offroad map means |
| [`demo/README.md`](demo/README.md) | demo app behaviour and build notes |
