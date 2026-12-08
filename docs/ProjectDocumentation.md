# Planet - project documentation

The manual for the stack: what runs where, how the data gets in, and how to
operate it. Quick start and daily commands live in the
[root README](../README.md); this document explains the machinery.

1. [Architecture](#1-architecture)
2. [Services](#2-services)
3. [Data layout](#3-data-layout)
4. [Data pipelines](#4-data-pipelines)
5. [Caches and refresh cycles](#5-caches-and-refresh-cycles)
6. [Memory budget and imports](#6-memory-budget-and-imports)
7. [The routing table](#7-the-routing-table)
8. [Gotchas](#8-gotchas)

## 1. Architecture

Everything runs in docker compose (project name `planet`). One nginx
container is the only entry point the browser sees; it routes by path prefix
and caches tiles on disk. PostgreSQL carries both databases - the render
database (`osm`, built by osm2pgsql with the openstreetmap-carto style) and
the geocoder database (`nominatim`). Both raster pipelines (renderd and
tileserver-gl) read/render on demand and are fronted by disk caches, so a
warmed deployment answers tile traffic without touching the database.

```
browser ─► nginx :19080 ─┬─► /            demo      (static Angular SPA)
                         ├─► /tiles/osm/  tileosm   (apache + mod_tile -> renderd -> mapnik)   cached 1 d
                         ├─► /tiles/gl/   tilegl    (tileserver-gl: GL styles -> raster, pbf)  cached 365 d / style
                         └─► /nominatim/  nominatim (uvicorn API)                              uncached
postgresql (PostGIS 17) ◄── osm db ◄── tools (osm2pgsql import)
                        ◄── nominatim db ◄── nominatim (one-shot import)
```

Two independent tile pipelines serve the same OSM extract:

- **raster/classic**: osm2pgsql -> `osm` db -> mapnik + openstreetmap-carto
  via renderd, served by apache's mod_tile. Tiles are (re)rendered on demand
  and cached twice: by mod_tile on disk (`${DATA_DIR}/tiles`) and by the
  nginx router (`${DATA_DIR}/cache/osm`).
- **vector/GL**: planetiler -> OpenMapTiles MBTiles -> tileserver-gl, which
  serves the vector pbf tiles and renders nine MapLibre GL styles to raster
  on demand (software GL). Its only durable cache is the nginx router's
  per-style disk cache.

Nominatim shares the PostgreSQL server but keeps its own database and roles;
its API runs in its own container and imports run as a one-shot container of
the same image.

## 2. Services

| service | image/build | key volumes | notes |
|---|---|---|---|
| `postgresql` | `postgis/postgis:17-3.5` + `postgresql/postgresql.conf` | `${DATA_DIR}/database` | runs with `config_file=/etc/postgresql/postgresql.conf`; `user: root` so the entrypoint can chown the bind mount |
| `tileosm` | `tileosm/Dockerfile` (Ubuntu 24.04, libapache2-mod-tile, renderd, mapnik, carto) | `${DATA_DIR}/tiles` -> `/data/tiles` | openstreetmap-carto v5.9.0 compiled to `mapnik.xml` at build time; `run.sh` injects the DB credentials and the `planet-import-complete` expiry marker |
| `tilegl` | `maptiler/tileserver-gl` (pinned) | `${DATA_DIR}/tilegl` -> `/data`, `tilegl/config.json` -> `/data/config.json` | `--ignore-missing-files` so the optional relief tilesets may be absent |
| `nominatim` | `nominatim/Dockerfile` (pip `nominatim-db`/`nominatim-api`, pinned) | `${DATA_DIR}/nominatim/{project,flatnode}` | CMD `serve` = uvicorn API; `import` = one-shot pipeline via `/opt/import.sh` |
| `nginx` | `nginx` alpine (pinned) + `nginx/nginx.conf` | `${DATA_DIR}/cache` -> `/var/cache/nginx` | resolver-based upstream resolution, so upstreams may restart freely |
| `tools` | `tools/Dockerfile` (osm2pgsql, osmium, GDAL, psql, python) | `./tools/scripts` -> `/opt/scripts`, `/data/osm` -> `/data/import` (ro), `${DATA_DIR}/flat-nodes` | idle workbench; `make bash` gets a shell |
| `demo` | multi-stage: node build -> nginx | static bundle only | served by the router at `/` |

## 3. Data layout

All state lives under `DATA_DIR` (default `/nvme/planet`); the repo stays
stateless and PBFs are never copied in (they are read from `/data/osm`).

```
${DATA_DIR}/
├── database/            postgres PGDATA (osm + nominatim)
├── tiles/               mod_tile disk cache (+ planet-import-complete marker)
├── flat-nodes/          osm2pgsql flat-node cache (import) - keyed on the source PBF
├── nominatim/
│   ├── project/         nominatim project dir (settings.env, logs)
│   └── flatnode/        nominatim flatnode cache - keyed on the source PBF
├── tilegl/              planet/offroad/contours/hillshade .mbtiles + styles/ + sprites/ + fonts/
└── cache/               nginx proxy_cache roots: osm/, styles/<style>/, shared/
```

Both flat-node caches are ~8 bytes x the highest node id (a country extract
still preallocates a ~100 GB *sparse* file); they are cleared automatically
by the import scripts when a different PBF is imported.

## 4. Data pipelines

Each pipeline is independent and long-running; run them one at a time on an
16 GB box (section 6). Bare PBF filenames resolve under `/data/osm`.

### 4.1 Render database (`make import file=<name>.pbf`)

`tools/scripts/import.sh`, running in the `tools` container:

1. drop/recreate the `osm` db + role, `CREATE EXTENSION postgis, hstore`
2. osm2pgsql with the openstreetmap-carto `.style` + `.lua` tag transform,
   `--hstore --multi-geometry --flat-nodes ... --cache $OSM2PGSQL_CACHE --drop`
3. `indexes.sql` + `functions.sql` from the pinned carto checkout
4. `get-external-data.py` (Natural Earth etc.) - best effort
5. `ANALYZE` the render tables (without stats the planner seq-scans the
   billion-row tables at low zoom and warmup stalls)

Destructive: the database is dropped. Re-runnable at any time.

### 4.2 Nominatim database (`make nominatim-import file=<name>.pbf`)

One-shot container (`docker compose run --rm nominatim import ...`);
`nominatim/import.sh` drops the db + both roles, recreates them (a
superuser import role + the read-only web role the API uses), then runs the
stock `nominatim import` (style via `NOMINATIM_IMPORT_STYLE`), and finishes
with a search + reverse verify. Destructive. `resume-postprocess.sh`
re-attaches an interrupted postprocess phase.

### 4.3 Vector tiles (`make tilegl-generate file=<name>.pbf`)

One-shot planetiler container writes the OpenMapTiles-schema
`planet.mbtiles` into `${DATA_DIR}/tilegl` (~11 min, 1.7 GB for Poland).
`make tilegl-generate-offroad` adds `offroad.mbtiles`, a single `offroad`
layer (tracks/trails/unpaved roads from z11 with raw tags) that the offroad
style draws its quality tiers from, built from
`tilegl/offroad-overlay.yaml`.

### 4.4 GL styles, sprites, glyphs (`make tilegl-assets`)

`tilegl/setup-assets.sh` downloads the pinned stock styles (OSM Bright,
Positron, Dark Matter) + the font stack, rewrites them to local
sources/glyphs, fetches sprites, then runs the builders (`build-*.py`) that
generate `dark`, `light`, `white`, `black`, `hybrid` and `offroad` from OSM
Bright. Never hand-edit a `style.json` - change the builder, re-run.

### 4.5 Relief (`make tilegl-generate-elevation[-skadi]`)

GDAL (inside the `tools` image) builds a filled DEM from SRTM tiles
(`SRTM_ROOT`, default `/data/srtm`); planetiler turns it into
`contours.mbtiles` (20 m index/10 m minor lines) and `hillshade.mbtiles`.
The skadi variant gunzips the finer SRTM1 set first. Both rebuild the
offroad style so its relief layers point at the new data.

## 5. Caches and refresh cycles

There are four tile caches; knowing which one is stale is 80% of
troubleshooting:

| cache | where | ttl | expired by |
|---|---|---|---|
| mod_tile disk | `${DATA_DIR}/tiles` | tile expiry vs marker file | `docker compose exec tileosm touch /data/tiles/planet-import-complete` (epoch mtime = "static data"; touch after every re-import) |
| nginx `osm` zone | `${DATA_DIR}/cache/osm` | 1 day | time, or `make cache-flush` |
| nginx per-style zones | `${DATA_DIR}/cache/styles/<style>` | 365 days | `make cache-flush` after a style/MBTiles change |
| nginx `shared` zone | `${DATA_DIR}/cache/shared` | 365 days | style.json / sprites / glyphs / pbf data - flushed together with the styles |

- **Re-imported the database?** expire the mod_tile marker + restart tileosm
  + `make cache-flush`.
- **Rebuilt a style or an MBTiles?** `docker compose restart tilegl` (it
  caches open MBTiles headers) + `make cache-flush`.
- `X-Cache-Status` on any `/tiles/...` response shows MISS/HIT/EXPIRED per
  request.

## 6. Memory budget and imports

Serving caps (`.env`, all env-driven): postgres 4g + tileosm 5g + tilegl
2g + nominatim 1g + nginx 128m + demo 64m, plus the tools idle shell (6 g
cap, allocates nothing) - ~12.3 GB of caps on a 16 GB box; live usage is
~7 GB and the rest is page cache (which the MBTiles and the shape files
love). `postgresql/postgresql.conf` is sized for its cap; `RENDER_THREADS`
for renderd (measured ~1.05 GB of mapnik per busy thread);
`minRendererPoolSizes`/`maxRendererPoolSizes` in `tilegl/config.json` for
the GL renderer pool.

Imports break the serving budget by design - the osm2pgsql cache alone
wants more than serving leaves free. Both imports are one-shot `docker
compose run` containers, so `TOOLS_MEM`/`NOMINATIM_MEM` from the
environment size them directly: stop tileosm + tilegl, run one import at a
time (`make import` already runs inside the roomy 6 g tools cap;
`NOMINATIM_MEM=6g make nominatim-import ...`), start the containers again
afterwards. The flat-node caches make a re-import of the same PBF
substantially faster (skip the node pre-scan).

## 7. The routing table

Defined in `nginx/nginx.conf`; every upstream is resolved per request
through the docker DNS (`resolver 127.0.0.11` + variable `proxy_pass`), so
recreated containers never strand the router with a stale IP and the router
starts even when an upstream is down.

| path | upstream | rewrite | cache |
|---|---|---|---|
| `/healthz` | inline | - | - |
| `/tiles/osm/` | `tileosm:80` | none - mod_tile serves this URI natively (`renderd.conf [default] URI`) | `osm` zone, 1 d, `proxy_cache_lock` on |
| `/tiles/gl/` | `tilegl:8080` | prefix stripped; `X-Forwarded-Path: tiles/gl` so style.json/TileJSON URLs keep the prefix | `$tile_cache` map: one zone per style + `shared`, 365 d |
| `/nominatim/` | `nominatim:8088` | prefix stripped | none |
| `/` | `demo:80` | none | none (SPA statics) |

Cold-render timeouts: 300 s on `/tiles/osm/` (mod_tile waits up to 5 min
for renderd), 120 s on `/tiles/gl/`. A client sending `Cache-Control` gets
a cache-bypassed request (hard reloads always see fresh tiles).

## 8. Gotchas

- The openstreetmap-carto **v5.9.0 pin lives in two Dockerfiles**
  (`tileosm/`, `tools/`) - bump together, re-import after a carto bump
  (style + tag transform changed under the hood over versions).
- `mod_tile`'s `ModTileRequestTimeout`/`MissingRequestTimeout` are 300 s in
  `tileosm/apache.conf`. **Never set them to 0**: mod_tile then closes the
  renderd socket before renderd answers and renderd logs fatal
  "Inappropriate ioctl for device" errors.
- tileserver-gl's raster rendering is **software GL only** (llvmpipe);
  throughput saturates at ~20-70 tiles/s per container. Concurrency above
  `maxRendererPoolSizes` only queues - scale with replicas, not pool size.
- tileserver-gl's `allowedHosts` (config.json + `TILESERVER_GL_ALLOWED_HOSTS`
  env) pins the Host header; the router sets `Host tilegl:8080` to match, so
  accessing tilegl directly on another hostname needs the list extended.
- The demo probes `HEAD /tiles/osm/1/0/0.png` and `/tiles/gl/styles.json` at
  startup to build its basemap switcher - a service being down just hides
  its entries.
- The import scripts **drop their databases**. The flat-node caches survive
  and are only cleared when the source PBF changes (`.import_source` marker).
- `docker compose` prefers already-exported shell env vars over `.env` -
  unset stray `POSTGRES_*` exports if the stack "forgets" its password.
- Tile server stack images run as root by convention (bind mounts under
  `DATA_DIR` are root-owned); dev-only credentials, never expose publicly.
