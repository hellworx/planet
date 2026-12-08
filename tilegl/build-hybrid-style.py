"""Derive the tileserver-gl "hybrid" label overlay style from OSM Bright.

A transparent tile style meant to sit on top of satellite imagery (the demo's
"Esri - World Imagery" basemap): no land, no water, no roads - only the
cartography that imagery cannot carry, drawn in white with a dark halo because
that is the only scheme that reads over both dark forest and bright farmland:

- **the country border** (``boundary`` ``admin_level=2``, so Poland's border),
  a white line over a dark casing so it stays visible on any ground;
- **wojewodztwo borders** (``admin_level=4``) as a thin, faint dashed line -
  powiat/gmina are dropped, exactly like the other derived styles;
- **place names**: country and continent, capital (Warszawa), cities, towns
  and villages, each at Bright's own zoom gate and hierarchy (OpenMapTiles
  calls a voivodeship "Wojewodztwo <name>", so state labels are left out);
- **water names**: sea, lakes and rivers (Baltic Sea, Vistula, ...) in a pale
  blue so a name on the water still reads as water. River names are pulled
  forward to view z9 - the tilesets only carry `class=river` that early, so a
  stream cannot flood the overview, while Bright's own gate hides the Vistula
  until view z14 on an image that is otherwise unlabelled;
- **mountain peaks and passes**: name over elevation (`Rysy` / `2499 m`), which
  is the one thing satellite imagery cannot convey - a slope is a texture, a
  summit is a fact. OpenMapTiles has no peak layer in Bright, so the layers
  are written here from the `mountain_peak` source layer.

Reads  ${DATA_DIR}/tilegl/styles/osm-bright/style.json (+ sprites)
Writes ${DATA_DIR}/tilegl/styles/hybrid/style.json (+ sprites)

Only a whitelist of Bright's layers is kept, so a Bright upgrade that adds new
layers cannot silently paint them on top of the imagery - a layer only joins
the overlay when it is added here. Bright's widths, fonts, label placement and
zoom gates are kept as they are (they are already tuned for the renderer);
only colours, halos, the two boundary layers and the river gate are rewritten.
The peak layers have no Bright original and are written here (:func:`peak_layers`).
"""

from __future__ import annotations

import argparse
import copy
import json
import logging
import shutil
import sys
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_DATA_DIR = '/nvme/planet/tilegl'
SOURCE_STYLE = 'osm-bright'
TARGET_STYLE = 'hybrid'

# White text on a dark halo: the only scheme that reads over every kind of
# satellite ground. The halo is Bright's own halo widened ~60%.
TEXT_COLOR = '#ffffff'
HALO_COLOR = 'rgba(0, 0, 0, 0.85)'
HALO_WIDTH_SCALE = 1.6
HALO_BLUR = 0.5
# water names get a pale blue instead of white - a name on the sea should still
# read as water, not as a place
WATER_TEXT_COLOR = '#cfe6ff'
# country border: white over a dark casing
BORDER_COLOR = '#ffffff'
BORDER_CASING_COLOR = 'rgba(0, 0, 0, 0.6)'
BORDER_CASING_EXTRA_WIDTH = 2.6
# Bright's border ramp grows to 9 px by z12, which is a fat band over imagery -
# 25 % of that weight is dropped from view z9 upwards. The renderer evaluates
# width stops one zoom below the view zoom (measured), so the stop sits at 8.
BORDER_WIDTH_STOPS = ((0, 0.8), (4, 1.8), (5, 2.4), (12, 9))
BORDER_THIN_FROM_STYLE_ZOOM = 8
BORDER_THIN_FACTOR = 0.75

# Bright layers that make up the overlay, in Bright's own order.
WHITELIST = (
    'boundary-land-level-4',
    'boundary-land-level-2',
    'place-continent',
    'place-country-other',
    'place-country-3',
    'place-country-2',
    'place-country-1',
    'place-city-capital',
    'place-city',
    'place-town',
    'place-village',
    'water-name-ocean',
    'water-name-lakeline',
    'water-name-other',
    'waterway-name',
)

WATER_LAYERS = frozenset(
    {'water-name-ocean', 'water-name-lakeline', 'water-name-other', 'waterway-name'})

SOURCE_NAME = 'openmaptiles'

# Rivers are named as soon as the tileset carries them: the `waterway` layer
# only holds `class=river` below tile z13 (streams enter at z13, i.e. view
# z14), so lowering the gate cannot turn the overview into a hairball of
# stream names. Bright's own gate is 13 (view z14) because a road map has
# enough other labels; here the river name may be the only one on the tile.
RIVER_MINZOOM = 8  # view z9

# --- mountain peaks / saddles ---------------------------------------------
# `mountain_peak` exists from tile z7 (view z8) and carries `class`
# (peak / saddle / volcano), `ele` in metres, `name:*` and `rank`. A Tatra tile
# holds ~35 named peaks at *every* zoom (measured z8-13), so the overlay gates
# twice instead of painting a wall of names:
#
# - from view z9, only a *landmark*: `rank` 1-2 **and** at least 1000 m. The
#   rank is local prominence (the most prominent summit within its own tile),
#   which alone put "Biała Góra 104 m" 40 km from Warsaw on the country view -
#   at country scale a summit below 1000 m is a bump, and a `rank` 1 hut-sized
#   hill is still a hill. Measured: named peaks in this extract virtually
#   always carry an `ele` (38/38, 16/16, 38/38 in the sampled tiles), so the
#   landmark tier can require one instead of needing a nameless-value twin;
# - from view z12 every named summit (with or without a surveyed elevation),
#   and saddles - passes are route-planning detail rather than a landmark, so
#   they join only here.
#
# The renderer reads tiles one zoom below the view zoom, hence style minzooms
# 8 and 11.
PEAK_SOURCE_LAYER = 'mountain_peak'
PEAK_SIGNIFICANT_RANKS = (1, 2)
PEAK_SIGNIFICANT_MIN_ELEV = 1000
PEAK_SIGNIFICANT_MINZOOM = 8   # view z9
PEAK_MINZOOM = 11              # view z12
PEAK_SIGNIFICANT_CLASSES = ('peak', 'volcano')
PEAK_ALL_CLASSES = ('peak', 'volcano', 'saddle')
PEAK_TEXT_SIZE = {'base': 1, 'stops': [[8, 9], [16, 13]]}
PEAK_TEXT_MAX_WIDTH = 6


def style_text(layer: dict[str, Any]) -> None:
    """White text + a wide dark halo, everywhere in the overlay."""
    paint = layer.setdefault('paint', {})
    water = layer['id'] in WATER_LAYERS
    paint['text-color'] = WATER_TEXT_COLOR if water else TEXT_COLOR
    paint['text-halo-color'] = HALO_COLOR
    paint['text-halo-width'] = round(paint.get('text-halo-width', 1.2) * HALO_WIDTH_SCALE, 2)
    paint['text-halo-blur'] = HALO_BLUR


def width_at(stops: tuple[tuple[float, float], ...], zoom: float) -> float:
    """Linear-in-zoom width at ``zoom`` (every ramp here uses ``'base': 1``)."""
    if zoom <= stops[0][0]:
        return stops[0][1]
    for (z0, w0), (z1, w1) in zip(stops, stops[1:]):
        if z0 <= zoom <= z1:
            return w0 + (w1 - w0) * (zoom - z0) / (z1 - z0)
    return stops[-1][1]


def thin_stops(stops: tuple[tuple[float, float], ...], from_zoom: float,
               factor: float) -> list[list[float]]:
    """Scale a width ramp by ``factor`` at and above ``from_zoom``.

    A stop is inserted at ``from_zoom`` so the ramp stays continuous: below it
    the original widths apply, above it everything - the line and the casing,
    because both ramps go through here - is ``factor`` thinner.
    """
    out = [[z, w] for z, w in stops if z < from_zoom]
    out.append([from_zoom, round(width_at(stops, from_zoom) * factor, 2)])
    out.extend([z, round(w * factor, 2)] for z, w in stops if z > from_zoom)
    return out


def style_boundaries(layer: dict[str, Any]) -> list[dict[str, Any]]:
    """Restyle the admin layers; return them as a list (may add a casing)."""
    paint = layer.setdefault('paint', {})
    if layer['id'] == 'boundary-land-level-4':
        # only wojewodztwo (admin 4) - Bright's admin 3-8 mesh is too noisy on
        # top of imagery
        layer['filter'] = ['all', ['==', 'admin_level', 4], ['!=', 'maritime', 1]]
        # the renderer draws one zoom below the view zoom, so minzoom 6 == view 7
        layer['minzoom'] = 6
        paint['line-color'] = 'rgba(255, 255, 255, 0.4)'
        paint['line-dasharray'] = [4, 2]
        paint['line-width'] = {'base': 1, 'stops': [[6, 0.6], [10, 1.1], [14, 2]]}
        return [layer]

    # boundary-land-level-2: the country border, white over a dark casing so it
    # stays visible on both dark forest and bright farmland
    paint['line-color'] = BORDER_COLOR
    paint['line-width'] = {'base': 1, 'stops': thin_stops(
        BORDER_WIDTH_STOPS, BORDER_THIN_FROM_STYLE_ZOOM, BORDER_THIN_FACTOR)}
    casing = copy.deepcopy(layer)
    casing['id'] = 'boundary-country-casing'
    casing['paint']['line-color'] = BORDER_CASING_COLOR
    # the casing is wider by a constant, so it peeks out on both sides at every
    # zoom instead of only proportionally; it is thinned by the same factor, so
    # the border as a whole loses exactly 25 % above the threshold
    casing['paint']['line-width'] = {'base': 1, 'stops': thin_stops(
        tuple((z, round(w + BORDER_CASING_EXTRA_WIDTH, 2))
              for z, w in BORDER_WIDTH_STOPS),
        BORDER_THIN_FROM_STYLE_ZOOM, BORDER_THIN_FACTOR)}
    return [casing, layer]


def restyle(layer: dict[str, Any]) -> list[dict[str, Any]]:
    """Apply the overlay styling to one kept Bright layer (already a copy)."""
    if layer['type'] == 'symbol':
        if layer['id'] == 'place-city-capital':
            # Bright draws the capital with a dark grey star sprite, which is
            # invisible on imagery - the bold type carries it instead
            layout = layer.setdefault('layout', {})
            for key in ('icon-image', 'icon-size', 'text-anchor', 'text-offset'):
                layout.pop(key, None)
            layout['text-font'] = ['Noto Sans Bold']
        if layer['id'] == 'place-village':
            # a village label only helps once a village is a few hundred metres
            # of ground: view 12 (see the zoom offset above)
            layer['minzoom'] = 11
        if layer['id'] == 'waterway-name':
            layer['minzoom'] = RIVER_MINZOOM
        style_text(layer)
        return [layer]
    if layer['type'] == 'line':
        return style_boundaries(layer)
    return [layer]


def peak_layer(layer_id: str, classes: tuple[str, ...], minzoom: int,
               with_ele: bool, extra_filter: list[Any] | None = None) -> dict[str, Any]:
    """One peak/pass symbol layer (``with_ele`` = name over `2499 m`)."""
    layer_filter: list[Any] = ['all', ['==', '$type', 'Point'],
                               ['in', 'class', *classes], ['has', 'name'],
                               ['has', 'ele'] if with_ele else ['!has', 'ele']]
    if extra_filter:
        layer_filter.extend(extra_filter)
    layer = {
        'id': layer_id,
        'type': 'symbol',
        'source': SOURCE_NAME,
        'source-layer': PEAK_SOURCE_LAYER,
        'minzoom': minzoom,
        'filter': layer_filter,
        'layout': {
            # a missing template token would hide the whole label, hence the
            # with/without-`ele` split rather than one optional token
            'text-field': ('{name:latin}\n{ele} m' if with_ele else '{name:latin}'),
            'text-font': ['Noto Sans Bold'],
            'text-size': dict(PEAK_TEXT_SIZE),
            'text-max-width': PEAK_TEXT_MAX_WIDTH,
            'text-padding': 2,
        },
        'paint': {},
    }
    style_text(layer)
    return layer


def peak_layers() -> list[dict[str, Any]]:
    """Summit and pass labels: name over `2499 m`, white on the dark halo.

    Text only: the sprite's `mountain_11` / `volcano_11` icons are dark grey and
    disappear on imagery, exactly like the capital star that `place-city-capital`
    drops. One landmark tier plus the full pair from view z12.
    """
    landmark_filter = [['in', 'rank', *PEAK_SIGNIFICANT_RANKS],
                       ['>=', 'ele', PEAK_SIGNIFICANT_MIN_ELEV]]
    return [
        peak_layer('hybrid-peak-top', PEAK_SIGNIFICANT_CLASSES,
                   PEAK_SIGNIFICANT_MINZOOM, True, landmark_filter),
        peak_layer('hybrid-peak', PEAK_ALL_CLASSES, PEAK_MINZOOM, True),
        peak_layer('hybrid-peak-noele', PEAK_ALL_CLASSES, PEAK_MINZOOM, False),
    ]


def build_style(styles_dir: Path) -> dict[str, Any]:
    """Return the hybrid overlay style JSON."""
    source = styles_dir / SOURCE_STYLE / 'style.json'
    if not source.is_file():
        raise SystemExit(f'{source} is missing - run make tilegl-assets first')

    bright = json.loads(source.read_text(encoding='utf-8'))
    kept: list[dict[str, Any]] = []
    peaks_inserted = False
    for layer in bright['layers']:
        if layer['id'] not in WHITELIST:
            continue
        if not peaks_inserted and layer['id'].startswith('place-'):
            # peaks sit above the water names and below the place labels, so a
            # big city always wins the collision and the summits fill the gaps
            kept.extend(peak_layers())
            peaks_inserted = True
        kept.extend(restyle(copy.deepcopy(layer)))
    if not peaks_inserted:
        kept.extend(peak_layers())

    missing = set(WHITELIST) - {l['id'] for l in bright['layers']}
    for layer_id in sorted(missing):
        log.warning('%s: whitelisted layer missing upstream: %s', TARGET_STYLE, layer_id)

    style = {
        'version': 8,
        'id': TARGET_STYLE,
        'name': 'Hybrid Labels',
        'metadata': {
            **(bright.get('metadata') or {}),
            'generated-by': 'tilegl/build-hybrid-style.py',
            'generated-note': 'transparent label overlay for satellite imagery - do not edit',
        },
        'center': bright.get('center', [0, 0]),
        'zoom': bright.get('zoom', 1),
        'sources': bright['sources'],
        'sprite': bright.get('sprite'),
        'glyphs': bright['glyphs'],
        'layers': kept,
    }
    log.info('%s: %d layers kept from %d (%d dropped as non-overlay)',
             TARGET_STYLE, len(kept), len(bright['layers']),
             len(bright['layers']) - len(kept))
    return style


def write_style(styles_dir: Path, style: dict[str, Any]) -> Path:
    """Write the style + sprites next to it (tileserver-gl needs both)."""
    target_dir = styles_dir / TARGET_STYLE
    target_dir.mkdir(parents=True, exist_ok=True)
    for sprite in sorted((styles_dir / SOURCE_STYLE).glob('sprite*')):
        shutil.copy2(sprite, target_dir / sprite.name)
    target = target_dir / 'style.json'
    target.write_text(json.dumps(style, indent=2, ensure_ascii=False) + '\n',
                      encoding='utf-8')
    log.info('wrote %s (%d layers)', target, len(style['layers']))
    return target


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument('--data-dir', default=DEFAULT_DATA_DIR,
                        help='tileserver-gl data dir (also $DATA_DIR/tilegl)')
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(message)s')
    args = parse_args(argv)
    styles_dir = Path(args.data_dir) / 'styles'
    write_style(styles_dir, build_style(styles_dir))
    return 0


if __name__ == '__main__':
    sys.exit(main())
