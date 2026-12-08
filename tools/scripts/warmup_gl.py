#!/usr/bin/env python3
"""Warm tileserver-gl rendered tiles (raster styles) for a zoom range.

Runs inside the *tools* container and drives tileserver-gl over HTTP. Unlike
the renderd warmup (`warmup_osm.py`, which fills the mod_tile disk cache)
tileserver-gl caches nothing by itself - the only durable cache is the nginx
router service in front of it (per-style caches on disk, under
`${DATA_DIR}/cache`). So the default target is the router hop, and a tile
that is already cached comes back with `X-Cache-Status: HIT`, which makes a
re-run cheap and a killed run resumable for free.

From the host:

    make warmup-gl ARGS="--style offroad --zoom 5-10"
    make warmup-gl ARGS="--style all --zoom 0-8 --bbox 14.1,49.0,24.2,54.9"
    make warmup-gl ARGS="--style light --zoom 0-12 --retina"

or directly in the container:

    python3 /opt/scripts/warmup_gl.py --help

Parallelism ceiling: raster tiles are rendered by MapLibre GL on llvmpipe
(software GL) through a renderer pool sized by `maxRendererPoolSizes` in
`tilegl/config.json` (currently [2]/[4] on the 16 GB dev box), so
`--concurrency` above the pool only queues. The pool is not the real limit
either: one tileserver-gl process saturates its own Node event loop at
~20-70 tiles/s (measured on the planet tilesets), so a big host is used by
running several tileserver-gl replicas and pointing --url at them, not by
growing the pool.
"""
from __future__ import annotations

import argparse
import collections
import http.client
import logging
import math
import os
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, Future

log = logging.getLogger('warmup-gl')

MAX_ZOOM = 20
# latitude limit of the Web Mercator grid
LAT_LIMIT = 85.05113
WORLD_BBOX = (-180.0, -LAT_LIMIT, 180.0, LAT_LIMIT)
# renderer pool in tilegl/config.json (maxRendererPoolSizes) - above this
# extra HTTP concurrency only fills the queue
POOL_CEILING = 4
# measured per-process throughput on the planet tilesets: a
# single tileserver-gl is event-loop bound, so this range - not the core count
# or the pool - is what a warmup is really limited by
MEASURED_RATE = '20-70'
DEFAULT_URL = 'http://nginx/tiles/gl'

_local = threading.local()


class Config:
    """Immutable settings shared by all worker threads."""

    def __init__(self, url: str, retina: bool, timeout: float,
                 max_load: float, user_agent: str) -> None:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != 'http':
            sys.exit(f"only http:// URLs are supported, got {url!r}")
        self.host = parts.hostname or 'localhost'
        self.port = parts.port or 80
        self.prefix = parts.path.rstrip('/')
        self.retina = '@2x' if retina else ''
        self.timeout = timeout
        self.max_load = max_load
        self.user_agent = user_agent
        self.base = url.rstrip('/')


class Throttle:
    """Back off while the host load average is above a limit."""

    def __init__(self, max_load: float) -> None:
        self.max_load = max_load
        self._lock = threading.Lock()
        self._last_check = 0.0
        self._waiting = False

    def wait(self) -> None:
        if self.max_load <= 0:
            return
        with self._lock:
            now = time.monotonic()
            if now - self._last_check < 1.0:
                return
            self._last_check = now
            load = os.getloadavg()[0]
            if load <= self.max_load:
                if self._waiting:
                    log.info("load %.1f back under %.1f, resuming", load, self.max_load)
                    self._waiting = False
                return
            if not self._waiting:
                log.info("load %.1f above %.1f, throttling", load, self.max_load)
                self._waiting = True
        time.sleep(1.0)


class Stats:
    """Thread-safe-enough counters (mutated from the submitter thread only)."""

    def __init__(self) -> None:
        self.ok = 0
        self.hit = 0
        self.miss = 0
        self.uncached = 0
        self.missing = 0
        self.errors = 0
        self.bytes = 0
        self.error_samples: list[str] = []
        self.missing_samples: list[str] = []
        self.status_counts: collections.Counter = collections.Counter()
        self.per_style: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])

    @staticmethod
    def sample(res: 'Result') -> str:
        """One-line description of a non-OK tile, with a body snippet (a 503's
        `Renderer timeout` body is the actual diagnosis, HTTP codes alone lie)."""
        snippet = ''
        if res.body:
            snippet = res.body[:64].decode('utf-8', 'replace').strip()
        elif res.error:
            snippet = res.error
        return f"{res.style} {res.z}/{res.x}/{res.y}: {res.status or 'conn'} {snippet}".strip()

    def add(self, res: 'Result') -> None:
        style = res.style
        self.status_counts[res.status or 'conn'] += 1
        if res.status == 200:
            self.ok += 1
            self.bytes += len(res.body)
            if res.cache == 'HIT':
                self.hit += 1
            elif res.cache in ('MISS', 'EXPIRED', 'UPDATING', 'REVALIDATED'):
                self.miss += 1
            else:
                self.uncached += 1
            self.per_style[style][0] += 1
            if res.cache == 'HIT':
                self.per_style[style][1] += 1
        elif res.status == 404:
            self.missing += 1
            if len(self.missing_samples) < 3:
                self.missing_samples.append(self.sample(res))
        else:
            self.errors += 1
            # a long run must not be silent about a server-side failure: the
            # first one is logged the moment it happens, the rest as a rate
            # in the periodic line
            if self.errors == 1:
                log.error("first error: %s", self.sample(res))
            elif self.errors == 10:
                log.error("10th error, last: %s", self.sample(res))
            if len(self.error_samples) < 8:
                self.error_samples.append(self.sample(res))

    def problem_summary(self) -> str:
        """Non-200 status codes seen so far, e.g. `503x412 404x9 connx2`."""
        parts = [f'{code}x{count}' for code, count in self.status_counts.items()
                 if code != 200]
        return ' [' + ' '.join(parts) + ']' if parts else ''


class Result:
    __slots__ = ('z', 'x', 'y', 'style', 'status', 'cache', 'body', 'error')

    def __init__(self, z: int, x: int, y: int, style: str, status: int,
                 cache: str, body: bytes, error: str = '') -> None:
        self.z = z
        self.x = x
        self.y = y
        self.style = style
        self.status = status
        self.cache = cache
        self.body = body
        self.error = error


def deg_to_tile_x(lon: float, zoom: int) -> int:
    """Slippy-map (OSM) tile x for a longitude in degrees."""
    return int((1 << zoom) * (lon + 180.0) / 360.0)


def deg_to_tile_y(lat: float, zoom: int) -> int:
    """Slippy-map (OSM) tile y for a latitude in degrees (Web Mercator)."""
    rad = math.radians(lat)
    n = 1 << zoom
    return int(n * (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0)


def tile_range(bbox: tuple[float, float, float, float], zoom: int) -> tuple[int, int, int, int]:
    """Inclusive tile (x0, x1, y0, y1) range covering bbox, clamped to the grid."""
    min_lon, min_lat, max_lon, max_lat = bbox
    max_tile = (1 << zoom) - 1
    x0 = min(max_tile, max(0, deg_to_tile_x(min_lon, zoom)))
    x1 = min(max_tile, max(0, deg_to_tile_x(max_lon, zoom)))
    # the larger latitude maps to the smaller tile y
    y0 = min(max_tile, max(0, deg_to_tile_y(max_lat, zoom)))
    y1 = min(max_tile, max(0, deg_to_tile_y(min_lat, zoom)))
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
    if not -LAT_LIMIT - 0.01 <= min_lat < max_lat <= LAT_LIMIT + 0.01:
        raise argparse.ArgumentTypeError(
            f"invalid latitude range in bbox {spec!r} (must stay inside -85..85)")
    return (min_lon, max(min_lat, -LAT_LIMIT), max_lon, min(max_lat, LAT_LIMIT))


def iter_style_tiles(styles: list[str], bbox, zoom: int):
    """Every (z, style, x, y) for one zoom, style-major so each style finishes."""
    x0, x1, y0, y1 = tile_range(bbox, zoom)
    for style in styles:
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                yield zoom, style, x, y


def _connection(cfg: Config) -> http.client.HTTPConnection:
    conn = getattr(_local, 'conn', None)
    if conn is None:
        conn = http.client.HTTPConnection(cfg.host, cfg.port, timeout=cfg.timeout)
        _local.conn = conn
    return conn


def fetch_tile(task: tuple[int, str, int, int], cfg: Config,
               throttle: Throttle) -> Result:
    """GET one rendered tile, reusing a per-thread keep-alive connection."""
    z, style, x, y = task
    path = f'{cfg.prefix}/styles/{style}/{z}/{x}/{y}{cfg.retina}.png'
    headers = {'User-Agent': cfg.user_agent, 'Accept-Encoding': 'identity'}
    throttle.wait()
    last_error = ''
    for _attempt in range(2):
        conn = _connection(cfg)
        try:
            conn.request('GET', path, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            return Result(z, x, y, style, resp.status,
                          (resp.getheader('X-Cache-Status') or '-').upper(), body)
        except (ConnectionError, TimeoutError, OSError,
                http.client.HTTPException) as exc:
            # nginx dropped the keep-alive connection while it was idle - one
            # fresh connect retry is the normal path for a long run
            last_error = f'{type(exc).__name__}: {exc}'
            try:
                conn.close()
            except Exception:
                pass
            _local.conn = None
    return Result(z, x, y, style, 0, '-', b'', last_error)


def probe_style(cfg: Config, style: str) -> bool:
    """Check that the style renders at all (z0 tile) before a long run."""
    conn = http.client.HTTPConnection(cfg.host, cfg.port, timeout=cfg.timeout)
    path = f'{cfg.prefix}/styles/{style}/0/0/0{cfg.retina}.png'
    try:
        conn.request('GET', path, headers={'User-Agent': cfg.user_agent})
        resp = conn.getresponse()
        body = resp.read()
    except OSError as exc:
        log.error("style %-9s unreachable at %s (%s)", style, cfg.base, exc)
        return False
    finally:
        conn.close()
    if resp.status == 200:
        log.info("style %-9s OK (%d B for the z0 tile)", style, len(body))
        return True
    log.error("style %-9s failed: HTTP %d for %s", style, resp.status, path)
    return False


def human_count(n: int) -> str:
    return f'{n:,}'.replace(',', ' ')


def format_duration(seconds: float) -> str:
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f'{hours} h {minutes:02d} m'
    if minutes:
        return f'{minutes} m {secs:02d} s'
    return f'{secs} s'


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    ap = argparse.ArgumentParser(
        description="Warm tileserver-gl rendered tiles (raster styles) through the "
                    "nginx caching router.")
    ap.add_argument('--style', default='basic',
                    help="style name, comma-separated list, or 'all' "
                         "(basic,positron,dark-matter,light,dark,white,black,hybrid,offroad; "
                         "default: basic)")
    ap.add_argument('--zoom', type=parse_zoom, default='0-8',
                    help="zoom level or range, e.g. '10' or '0-12' (default: 0-8)")
    ap.add_argument('--bbox', type=parse_bbox, default=WORLD_BBOX,
                    metavar='MINLON,MINLAT,MAXLON,MAXLAT',
                    help="WGS84 extent to warm (default: whole world)")
    ap.add_argument('--concurrency', type=int, default=POOL_CEILING,
                    help=f"parallel tile requests (default: {POOL_CEILING}, the "
                         "tilegl renderer pool size)")
    ap.add_argument('--retina', action='store_true',
                    help="warm @2x tiles (what the demo requests on hidpi screens)")
    ap.add_argument('--url', default=os.environ.get('TILEGL_URL', DEFAULT_URL),
                    help=f"base URL (default: {DEFAULT_URL} - the nginx router; "
                         "use http://tilegl:8080 to bypass it)")
    ap.add_argument('--timeout', type=float, default=300.0,
                    help="per-request timeout in seconds (default: 300)")
    ap.add_argument('--max-load', type=float, default=0.0,
                    help="pause while the host load average is above this "
                         "(default: 0 = no throttling)")
    ap.add_argument('--dry-run', action='store_true',
                    help="print the tile counts per zoom and exit without fetching")
    args = ap.parse_args()

    styles = (['basic', 'positron', 'dark-matter', 'light', 'dark',
               'white', 'black', 'hybrid', 'offroad']
              if args.style == 'all'
              else [s.strip() for s in args.style.split(',') if s.strip()])
    if not styles:
        sys.exit("--style needs at least one style name")
    if args.concurrency < 1:
        sys.exit("--concurrency must be at least 1")

    cfg = Config(args.url, args.retina, args.timeout, args.max_load,
                 'planet-warmup-tilegl/0.1 (self-hosted stack)')

    world = args.bbox == WORLD_BBOX
    log.info("warming %s: zoom %s, bbox (%.3f, %.3f, %.3f, %.3f)%s",
             ','.join(styles), args.zoom, *args.bbox,
             ' [whole world]' if world else '')
    log.info("target: %s%s; %d concurrent requests", cfg.base,
             ' (@2x)' if args.retina else '', args.concurrency)
    if args.concurrency > POOL_CEILING:
        log.warning("concurrency %d > renderer pool %d - extra requests only queue; "
                    "one tileserver-gl is event-loop bound near %s tiles/s anyway, "
                    "so scale with more replicas, not a bigger pool",
                    args.concurrency, POOL_CEILING, MEASURED_RATE)

    totals = {}
    grand_total = 0
    for z in args.zoom:
        x0, x1, y0, y1 = tile_range(args.bbox, z)
        count = (x1 - x0 + 1) * (y1 - y0 + 1) * len(styles)
        totals[z] = count
        grand_total += count
        log.info("  zoom %2d: x %8d..%8d, y %8d..%8d -> %s tiles (%s per style)",
                 z, x0, x1, y0, y1, human_count(count),
                 human_count(count // len(styles)))
    log.info("total: %s tiles", human_count(grand_total))
    if grand_total > 2_000_000:
        log.warning("that is a lot - at the measured %s tiles/s per tileserver-gl "
                    "this is a many-hour run; narrow --zoom/--bbox or expect to resume",
                    MEASURED_RATE)

    if args.dry_run:
        log.info("dry run - nothing fetched")
        return

    if not all(probe_style(cfg, style) for style in styles):
        sys.exit("aborting: a requested style does not render (check tilegl "
                 "logs / that its style assets exist)")

    throttle = Throttle(args.max_load)
    stats = Stats()
    started = time.monotonic()
    last_report = started
    pending: collections.deque[Future] = collections.deque()

    def consume(future: Future) -> None:
        nonlocal last_report
        stats.add(future.result())
        now = time.monotonic()
        if now - last_report >= 10.0:
            last_report = now
            elapsed = now - started
            rate = stats.ok / elapsed if elapsed else 0.0
            log.info("%s tiles, %d hit / %d miss, %d missing, %d errors (%.0f tiles/s)%s",
                     human_count(stats.ok), stats.hit, stats.miss,
                     stats.missing, stats.errors, rate, stats.problem_summary())

    def drain() -> None:
        while pending:
            consume(pending.popleft())

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        try:
            for z in args.zoom:
                z_started = time.monotonic()
                z_before = stats.ok
                log.info("zoom %2d: %s tiles", z, human_count(totals[z]))
                for task in iter_style_tiles(styles, args.bbox, z):
                    while len(pending) >= args.concurrency * 4:
                        consume(pending.popleft())
                    pending.append(pool.submit(fetch_tile, task, cfg, throttle))
                drain()
                span = time.monotonic() - z_started
                done = stats.ok - z_before
                log.info("zoom %2d done in %s: %s tiles (%.0f tiles/s)",
                         z, format_duration(span), human_count(done),
                         done / span if span else 0.0)
        except KeyboardInterrupt:
            log.warning("interrupted - waiting for %d in-flight requests",
                        len(pending))
            drain()
            raise

    elapsed = time.monotonic() - started
    log.info("=" * 66)
    log.info("finished: %s tiles in %s (%.0f tiles/s), %.1f MB fetched",
             human_count(stats.ok), format_duration(elapsed),
             stats.ok / elapsed if elapsed else 0.0, stats.bytes / 1048576.0)
    log.info("cache: %d hit, %d miss, %d uncached (direct tilegl?)",
             stats.hit, stats.miss, stats.uncached)
    if stats.missing:
        log.info("missing: %d tiles answered 404 (style/zoom outside its data)",
                 stats.missing)
        for sample in stats.missing_samples:
            log.info("  %s", sample)
    if stats.errors:
        log.warning("errors: %d tiles failed%s", stats.errors,
                    stats.problem_summary())
        for sample in stats.error_samples:
            log.warning("  %s", sample)
    for style in styles:
        served, hits = stats.per_style[style]
        log.info("  %-9s %s tiles (%d already cached)", style,
                 human_count(served), hits)
    log.info("=" * 66)


if __name__ == '__main__':
    main()
