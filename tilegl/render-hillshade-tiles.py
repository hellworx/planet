#!/usr/bin/env python3
"""Cut the planet hillshade PNG tile tree straight from the band RGBA GeoTIFFs.

Why this exists instead of gdal2tiles / gdal_translate: both go through GDAL's
tiling/warping paths, and on a 58-source VRT they read at ~5 MB/s on a single
core - millions of tiles would take days. None of `-multi`, `--processes` or
`NUM_THREADS` worked (measured: 4.8 tiles/s/core on the VRT, 27 on a single
band file, and the flattening warps stayed single-core too). This script reads
windowed pixels directly from the band GeoTIFFs (already EPSG:3857 at
92.7662 m/px, so a tile is a simple affine crop), composes neighbouring bands
where a tile straddles a 2-degree boundary - no seams - and encodes PNG in
parallel processes.

    python3 render-hillshade-tiles.py --bands DIR --out DIR \
        --minzoom 4 --maxzoom 11 --processes 32 [--alpha-boost 1.0]

Output: <out>/<z>/<x>/<y>.png in xyz row order (the MBTiles packer flips y to
TMS). Fully transparent tiles are skipped, so oceans cost nothing.

--alpha-boost exists because the shading strength is decided by two independent
factors: the alpha ramp baked into the band rasters (gdaldem color-relief) and
the layer's raster-opacity in the style. The planet build shipped band rasters
whose alpha was 3.6x weaker than the dev build the style was tuned against, so
the relief came out nearly invisible. gdaldem color-relief interpolates
linearly row by row, so scaling alpha here is *identical* to rebuilding every
cell with the stronger ramp (verified: diff <= 0.25 alpha units, no clamping) -
minutes instead of the ~20 h warp+hillshade chain, and re-runnable without
touching the 134 GB band directory.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from multiprocessing import Pool

import numpy as np
from osgeo import gdal

gdal.UseExceptions()
gdal.SetConfigOption('GDAL_CACHEMAX', '256')

MERC = 20037508.342789244
EARTH_CIRC = 2 * MERC
TILE = 256

log = logging.getLogger('tiles')


def band_extents(bands_dir: str) -> list[tuple[str, float, float]]:
    """[(path, mercator_top, mercator_bottom)] sorted north to south."""
    out = []
    for name in sorted(os.listdir(bands_dir)):
        path = os.path.join(bands_dir, name, 'hillshade-rgba.tif')
        if not os.path.exists(path):
            continue
        ds = gdal.Open(path, gdal.GA_ReadOnly)
        gt = ds.GetGeoTransform()
        top = gt[3]
        bottom = gt[3] + gt[5] * ds.RasterYSize  # gt[5] < 0
        out.append((path, top, bottom))
        ds = None
    out.sort(key=lambda item: -item[1])
    return out


_SOURCES: dict[str, gdal.Dataset] = {}
_CACHE: dict = {}


def _open(path: str) -> gdal.Dataset:
    ds = _SOURCES.get(path)
    if ds is None:
        ds = gdal.Open(path, gdal.GA_ReadOnly)
        _SOURCES[path] = ds
    return ds


def _row_bands(bands, z: int) -> dict[int, list]:
    """tile y -> the bands intersecting it, for one zoom."""
    cached = _CACHE.get(('rows', z))
    if cached is not None:
        return cached
    tile_size = EARTH_CIRC / (1 << z)
    rows: dict[int, list] = {}
    for band in bands:
        top, bottom = band[1], band[2]
        y_start = int((MERC - top) // tile_size)
        y_end = int((MERC - bottom) // tile_size)
        for y in range(max(0, y_start - 1), min((1 << z) - 1, y_end + 1) + 1):
            rows.setdefault(y, []).append(band)
    _CACHE[('rows', z)] = rows
    return rows


def render_column(task: tuple) -> tuple[int, int, int]:
    """Render one (zoom, x) column of tiles; return (z, x, tiles_written)."""
    z, x, bands, out_dir, alpha_boost = task
    tile_size = EARTH_CIRC / (1 << z)
    x0 = -MERC + x * tile_size
    x1 = x0 + tile_size
    rows = _row_bands(bands, z)
    written = 0
    for y, row_bands in rows.items():
        y1 = MERC - y * tile_size
        y0 = y1 - tile_size
        canvas = np.zeros((TILE, TILE, 4), dtype=np.uint8)
        touched = False
        for path, _top, _bottom in row_bands:
            ds = _open(path)
            gt = ds.GetGeoTransform()
            px0 = int(round((x0 - gt[0]) / gt[1]))
            px1 = int(round((x1 - gt[0]) / gt[1]))
            py0 = int(round((y1 - gt[3]) / gt[5]))
            py1 = int(round((y0 - gt[3]) / gt[5]))
            sx0, sx1 = max(0, px0), min(ds.RasterXSize, px1)
            sy0, sy1 = max(0, py0), min(ds.RasterYSize, py1)
            if sx1 <= sx0 or sy1 <= sy0:
                continue
            dx = int(round((sx0 - px0) * TILE / (px1 - px0)))
            dy = int(round((sy0 - py0) * TILE / (py1 - py0)))
            dw = max(1, int(round((sx1 - sx0) * TILE / (px1 - px0))))
            dh = max(1, int(round((sy1 - sy0) * TILE / (py1 - py0))))
            patch = ds.ReadRaster(sx0, sy0, sx1 - sx0, sy1 - sy0,
                                  buf_xsize=dw, buf_ysize=dh,
                                  buf_type=gdal.GDT_Byte,
                                  band_list=[1, 2, 3, 4])
            # ReadRaster with a band_list is band-sequential (BSQ): band 1 of
            # the whole window, then band 2, ... Reshaping it straight to
            # (dh, dw, 4) therefore reads the alpha channel out of the green
            # band - every tile came out opaque and tinted. Transpose to
            # pixel-interleaved first.
            src = (np.frombuffer(patch, dtype=np.uint8)
                   .reshape(4, dh, dw).transpose(1, 2, 0))
            if alpha_boost != 1.0:
                # scale the alpha, never the colour: the hue of the shading
                # (dark shadow / white highlight) is set by the ramp and must
                # not shift, only its strength. Clipping at 255 is exactly
                # what a rebuild with a stronger ramp would do.
                #
                # .copy() is required: np.frombuffer gives a read-only view.
                src = src.copy()
                src[:, :, 3] = np.minimum(
                    src[:, :, 3].astype(np.uint16) * alpha_boost, 255
                ).astype(np.uint8)
            h = min(dh, TILE - dy)
            w = min(dw, TILE - dx)
            target = canvas[dy:dy + h, dx:dx + w]
            empty = target[:, :, 3] == 0
            target[empty] = src[:h, :w][empty]
            touched = True
        if not touched or not canvas[:, :, 3].any():
            continue
        mem = gdal.GetDriverByName('MEM').Create('', TILE, TILE, 4,
                                                 gdal.GDT_Byte)
        # WriteRaster is band-sequential as well - hand it BSQ, not the
        # interleaved canvas, or the four bands land in the wrong planes and the
        # tile comes out with alpha taken from a colour band.
        mem.WriteRaster(0, 0, TILE, TILE,
                        np.ascontiguousarray(canvas.transpose(2, 0, 1)).tobytes())
        # PNG *file bytes*, not ReadRaster() (that returns decoded pixels:
        # 256x256x4 = 256 KB per "tile")
        gdal.Translate('/vsimem/t.png', mem, format='PNG',
                       creationOptions=['ZLEVEL=6'])
        size = gdal.VSIStatL('/vsimem/t.png').size
        handle = gdal.VSIFOpenL('/vsimem/t.png', 'rb')
        png = gdal.VSIFReadL(1, size, handle)
        gdal.VSIFCloseL(handle)
        gdal.Unlink('/vsimem/t.png')
        directory = os.path.join(out_dir, str(z), str(x))
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, f'{y}.png'), 'wb') as fh:
            fh.write(png)
        written += 1
    return z, x, written


def main() -> int:
    parser = argparse.ArgumentParser(description='planet hillshade tiler')
    parser.add_argument('--bands', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--minzoom', type=int, default=4)
    parser.add_argument('--maxzoom', type=int, default=11)
    parser.add_argument('--processes', type=int, default=24)
    parser.add_argument(
        '--alpha-boost', type=float, default=1.0,
        help='multiply the shading alpha (default 1.0 = use the ramp as baked;'
             ' 3.6 raises the planet build to the strength the offroad style'
             ' was tuned against)')
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(message)s')
    bands = band_extents(args.bands)
    log.info('%d bands, mercator y %.0f .. %.0f', len(bands),
             min(b[2] for b in bands), max(b[1] for b in bands))

    tasks = [(z, x, bands, args.out, args.alpha_boost)
             for z in range(args.minzoom, args.maxzoom + 1)
             for x in range(1 << z)]
    log.info('%d column tasks over z%d-%d, %d processes, alpha x%.2f',
             len(tasks), args.minzoom, args.maxzoom, args.processes,
             args.alpha_boost)

    done = written = 0
    with Pool(args.processes) as pool:
        for _z, _x, count in pool.imap_unordered(render_column, tasks,
                                                 chunksize=4):
            done += 1
            written += count
            if done % 500 == 0:
                log.info('%d/%d columns, %d tiles', done, len(tasks), written)
    log.info('done: %d columns, %d tiles', done, written)
    return 0


if __name__ == '__main__':
    sys.exit(main())
