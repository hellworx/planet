#!/usr/bin/env python3
"""Pre-render (warm) OSM tiles for a geographic extent and zoom range.

Runs inside the *tileosm* container - it drives renderd through the local
`render_list` CLI and the renderd unix socket. From the host:

    make warmup-osm                     # all of Poland, zoom 0-12
    make warmup-osm ARGS="--force --zoom 8-10 --threads 4"

or directly in the container:

    python3 /opt/scripts/warmup_osm.py --help
"""
from __future__ import annotations

import argparse
import logging
import math
import os
import stat
import subprocess
import sys
import time

log = logging.getLogger('warmup')

# WGS84 bounding box of Poland (OSM relation 307740), lon/lat
POLAND_BBOX = (14.123, 48.997, 24.146, 54.842)

# render_list writes tile meta files in 8x8 bundles; the old
# render_list_geo.pl rounded the range's east/south (max-x / max-y) edges
# up to bundle borders to work around an internal render_list bug - keep it.
BUNDLE_SIZE = 8

MAX_ZOOM = 20


def deg_to_tile_x(lon: float, zoom: int) -> int:
    """Slippy-map (OSM) tile x for a longitude in degrees."""
    return int((1 << zoom) * (lon + 180.0) / 360.0)


def deg_to_tile_y(lat: float, zoom: int) -> int:
    """Slippy-map (OSM) tile y for a latitude in degrees (Web Mercator)."""
    rad = math.radians(lat)
    n = 1 << zoom
    return int(n * (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0)


def tile_range(bbox: tuple[float, float, float, float], zoom: int) -> tuple[int, int, int, int]:
    """Tile (x0, x1, y0, y1) range covering bbox (min_lon, min_lat, max_lon, max_lat).

    The max-x (east) and max-y (south) edges are aligned up to meta-bundle
    borders (see BUNDLE_SIZE) and clamped to the valid tile grid for the zoom.
    """
    min_lon, min_lat, max_lon, max_lat = bbox
    max_tile = (1 << zoom) - 1
    x0 = min(max_tile, max(0, deg_to_tile_x(min_lon, zoom)))
    x1 = min(max_tile, max(0, deg_to_tile_x(max_lon, zoom)))
    # note: the larger latitude maps to the smaller tile y
    y0 = min(max_tile, max(0, deg_to_tile_y(max_lat, zoom)))
    y1 = min(max_tile, max(0, deg_to_tile_y(min_lat, zoom)))
    # extend the max-x (east) and max-y (south) edges to the next bundle
    # border, as the old render_list_geo.pl did to work around an internal
    # render_list bug; the guard keeps the edge inside the map border and
    # the range when the range is smaller than one bundle (low zooms)
    x1 = max(x0, min(max_tile, ((x1 // BUNDLE_SIZE) + 1) * BUNDLE_SIZE - 1))
    y1 = max(y0, min(max_tile, ((y1 // BUNDLE_SIZE) + 1) * BUNDLE_SIZE - 1))
    return x0, x1, y0, y1


def parse_zoom(spec: str) -> range:
    """Parse '5' or '2-12' into a range of zoom levels."""
    parts = spec.split('-')
    if len(parts) not in (1, 2):
        raise argparse.ArgumentTypeError(f"invalid zoom spec {spec!r}, use '5' or '2-12'")
    try:
        lo = int(parts[0])
        hi = int(parts[1]) if len(parts) == 2 else lo
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid zoom spec {spec!r}") from None
    if not 0 <= lo <= hi <= MAX_ZOOM:
        raise argparse.ArgumentTypeError(f"zoom spec {spec!r} out of bounds 0-{MAX_ZOOM}")
    return range(lo, hi + 1)


def parse_bbox(spec: str) -> tuple[float, float, float, float]:
    """Parse 'min_lon,min_lat,max_lon,max_lat' into a validated bbox."""
    try:
        min_lon, min_lat, max_lon, max_lat = (float(p) for p in spec.split(','))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid bbox {spec!r}, use 'min_lon,min_lat,max_lon,max_lat'") from None
    if not -180.0 <= min_lon < max_lon <= 180.0:
        raise argparse.ArgumentTypeError(f"invalid longitude range in bbox {spec!r}")
    if not -85.0 <= min_lat < max_lat <= 85.0:
        raise argparse.ArgumentTypeError(
            f"invalid latitude range in bbox {spec!r} (must stay inside -85..85)")
    return min_lon, min_lat, max_lon, max_lat


def check_renderd(sock: str) -> None:
    try:
        mode = os.stat(sock).st_mode
    except OSError as exc:
        sys.exit(f"renderd socket {sock!r} not found: {exc} "
                 "(is the tileosm container running?)")
    if not stat.S_ISSOCK(mode):
        sys.exit(f"{sock!r} exists but is not a unix socket")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    ap = argparse.ArgumentParser(
        description="Pre-render OSM tiles (warm the tile cache) via render_list.")
    ap.add_argument('--zoom', type=parse_zoom, default='0-12',
                    help="zoom level or range, e.g. '8' or '0-12' (default: 0-12)")
    ap.add_argument('--bbox', type=parse_bbox, default=POLAND_BBOX,
                    metavar='MINLON,MINLAT,MAXLON,MAXLAT',
                    help="WGS84 extent to render (default: Poland boundary)")
    ap.add_argument('--threads', type=int,
                    default=int(os.environ.get('THREADS', '4')),
                    help="parallel render_list request threads (default: $THREADS, "
                         "the renderd thread count, or 4)")
    ap.add_argument('--max-load', type=int, default=16,
                    help="maximum system load before render_list sleeps (default: 16)")
    ap.add_argument('--map', default='default', help="renderd map name (default: default)")
    ap.add_argument('--socket', default='/run/renderd/renderd.sock',
                    help="renderd unix socket (default: /run/renderd/renderd.sock)")
    ap.add_argument('--tile-dir', default='/var/cache/renderd/tiles',
                    help="tile cache dir (default: /var/cache/renderd/tiles)")
    ap.add_argument('--force', action='store_true',
                    help="re-render tiles even if they are already current")
    args = ap.parse_args()

    check_renderd(args.socket)

    total = 0
    extent = 'Poland (default)' if args.bbox == POLAND_BBOX else 'custom'
    log.info("warming tiles: zoom %s, bbox (%.3f, %.3f, %.3f, %.3f) [%s]",
             args.zoom, *args.bbox, extent)
    for z in args.zoom:
        x0, x1, y0, y1 = tile_range(args.bbox, z)
        count = (x1 - x0 + 1) * (y1 - y0 + 1)
        total += count
        log.info("  zoom %2d: x %4d..%4d, y %4d..%4d -> %6d tiles", z, x0, x1, y0, y1, count)
    log.info("total: %d tiles, %d render threads", total, args.threads)

    started = time.monotonic()
    for z in args.zoom:
        x0, x1, y0, y1 = tile_range(args.bbox, z)
        cmd = ['render_list', '-a', '-z', str(z), '-Z', str(z),
               '-x', str(x0), '-X', str(x1), '-y', str(y0), '-Y', str(y1),
               '-n', str(args.threads), '-m', args.map, '-l', str(args.max_load),
               '-s', args.socket, '-t', args.tile_dir]
        if args.force:
            cmd.append('-f')
        log.info("zoom %2d: %s", z, ' '.join(cmd))
        z_started = time.monotonic()
        proc = subprocess.run(cmd)
        if proc.returncode != 0:
            sys.exit(f"render_list failed at zoom {z} with exit code {proc.returncode}")
        log.info("zoom %2d done in %.1f s", z, time.monotonic() - z_started)
    log.info("warmup finished: %d tiles in %.1f min", total, (time.monotonic() - started) / 60.0)


if __name__ == '__main__':
    main()

