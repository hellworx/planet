"""Derive the tileserver-gl "osm-light" style from the generated OSM Bright style.

The opposite of osm-dark: a LIGHT canvas with more definition than OSM
Bright. The brief is Bright's own cartography (every layer, width and label
placement stays) with its weakness fixed - Bright's fills and text are too
pale to read on a phone screen outdoors. So the land gets a touch deeper
(white minor roads and label halos still pop against it), landuse/landcover
fills separate from each other, built-up areas and their building fills read
clearly stronger (the urban overlays get +20% alpha), lakes and rivers take a
saturated blue, the warm road ramp gains saturation, casings get visible, and
every label colour moves towards black. Territorial divisions are calmed
down: powiat/gmina borders are dropped, the wojewodztwo line is a thin solid
one, only the country border stays strong (see style_tweaks.py).

Reads  ${DATA_DIR}/tilegl/styles/osm-bright/style.json (+ sprites)
Writes ${DATA_DIR}/tilegl/styles/osm-light/style.json (+ sprites)

Colours are remapped through an explicit palette keyed on the canonical form
of the colour (#rgb / #rrggbb / rgb() / rgba() / hsl() / hsla() are all
normalised to #rrggbb + alpha first). OSM Bright v1.20 uses 43 distinct
colours, so every one of them gets a curated light counterpart and the result
is fully reviewable here. Alpha is always preserved.

Unlike the dark map, white and black keep their majority role on a light
canvas (halos / minor-road fills / runways / shields), so they map to
themselves and no LAYER_OVERRIDES are needed.

Unmapped colours (e.g. added by a future OSM Bright upgrade) fall back to a
hue-preserving contrast boost - the same "deepen" the curated palette applies
- and are logged as warnings, so a future Bright colour can never silently
ship washed out.
"""

from __future__ import annotations

import argparse
import colorsys
import json
import logging
import re
import shutil
import sys
from pathlib import Path
from typing import Any

import style_tweaks

log = logging.getLogger(__name__)

DEFAULT_DATA_DIR = '/nvme/planet/tilegl'
SOURCE_STYLE = 'osm-bright'
TARGET_STYLE = 'osm-light'

# canonical source colour -> crisper light counterpart (curated, see each role)
PALETTE: dict[str, str] = {
    # land and water surfaces - the deeper land is what makes everything
    # else (white roads, white halos, pale fills) read without going dark
    '#f8f4f0': '#f2ece4',  # background, piers, path road-name halo
    '#bfd9f2': '#9ec4e7',  # water fill (15% dimmer than the first pass)
    '#a0c8f0': '#6799cc',  # waterway lines, water coast offset
    # landcover / landuse fills - same hues, pulled apart from each other
    '#66aa44': '#4a9432',  # wood (opacity raised too, see style_tweaks)
    '#d8e8c8': '#c9dfb2',  # grass, park
    '#e0e4dd': '#d2dac6',  # cemetery
    '#f0e8f8': '#e5d8f4',  # school
    '#ffddee': '#ffcfe4',  # hospital
    '#f5eebc': '#efe4a0',  # sand
    '#eae6e1': '#d9cebf',  # residential overlay (translucent)
    '#f2caca': '#eeb8b8',  # commercial overlay (translucent)
    '#fff4c2': '#f7e79e',  # industrial overlay (translucent)
    '#f2eae2': '#e0d4c4',  # building fill ramp (deeper: built-up areas read)
    '#dfdbd7': '#c5b7a4',  # building fill ramp / outline
    # road fills - the warm ramp gains the saturation Bright lacks
    '#ffcc88': '#f7b24e',  # motorway
    '#ffdaa6': '#eab268',  # tunnel motorway (upstream renders it dimmer)
    '#f4d19e': '#eab268',  # tunnel motorway link
    '#ffeeaa': '#f9dc6a',  # trunk / primary / secondary / tertiary / link
    '#fff4c6': '#ecd183',  # tunnel versions of the above
    '#ccbbaa': '#b59d80',  # path
    '#e3e3e3': '#d9d9d9',  # highway-area fill (translucent)
    # casings and outlines - Bright's are nearly invisible, one shared warm
    # casing colour keeps the hierarchy but finally shows up
    '#e9ac77': '#d68a3c',  # major road casing
    '#eba76b': '#d68a3c',  # bridge trunk/primary casing
    '#c89366': '#d68a3c',  # tunnel motorway link casing
    '#cfcdca': '#b9b2a8',  # minor road casings, highway-area outline
    # rail, ferry, airport, cableway
    '#bbbbbb': '#a3a3a3',  # railway
    '#bababa': '#a3a3a3',  # transit/service railways (translucent)
    '#999999': '#8a8a8a',  # aeroway casings
    '#b2b2b2': '#9a9a9a',  # cableway
    '#6c9fb6': '#5b93ad',  # ferry route
    '#9abdd6': '#90b3cd',  # water boundary
    # administrative boundaries - the country border stays Bright's strong line,
    # the wojewodztwo line is calmed down by style_tweaks (solid, 50% width)
    '#9e9cab': '#a5a2af',  # land boundary level 4 (major, solid after tweaks)
    '#a4a2ae': '#6c6873',  # land boundary level 2 (country: strongest line)
    '#afadb8': '#8f8d9a',  # disputed boundary
    # text - the biggest mobile-readability lever: everything darkens
    '#333333': '#1f1f1f',  # city / town / village
    '#333344': '#22222e',  # country, continent
    '#663333': '#4a2424',  # state, other places
    '#666666': '#444444',  # POI and airport labels
    '#776655': '#59493a',  # major/minor road names
    '#b49e88': '#8a745c',  # path names
    '#74aee9': '#4a8ec9',  # water body names
    # majority-role colours: on a light canvas they stay what they are
    '#000000': '#000000',  # US shield text, wood outline at 3% alpha
    '#ffffff': '#ffffff',  # halos, minor-road fills, runways, glacier
}

# layers whose palette colour is not enough: full paint values. The urban
# overlays are translucent fills whose alpha gets the +20% "more visible"
# boost, so they cannot go through a plain colour swap.
LAYER_OVERRIDES: dict[str, dict[str, Any]] = {
    'landuse-residential': {'fill-color': {'base': 1, 'stops': [
        [12, 'rgba(217, 206, 191, 0.48)'], [16, 'rgba(217, 206, 191, 0.24)']]}},
    'landuse-commercial': {'fill-color': 'rgba(238, 184, 184, 0.28)'},
    'landuse-industrial': {'fill-color': 'rgba(247, 231, 158, 0.40)'},
}

# structural fixes that are not colour choices (see style_tweaks.py)
BOUNDARY_MAJOR_COLOR = '#a5a2af'  # wojewodztwo: solid, calm - country stays strong
BOUNDARY_WIDTH_STOPS = ((4, 0.3), (5, 0.5), (12, 1.5))  # Bright: [5,1] ... [12,3]
COUNTRY_WIDTH_FACTOR = 0.8  # Bright's country line is too bold - 20% thinner
WOOD_OPACITY_STOPS = ((4, 0.15), (12, 0.15))  # Bright ships 0.1 - just a nudge
PLACE_HALO_WIDTH = 1.5  # Bright ships 1.2 - city/town names need more lift
PLACE_SIZE_FACTOR = 1.15  # +15% type: readable on a phone in sunlight
# highway=pedestrian is class=path/subclass=pedestrian in OpenMapTiles, so
# Bright never draws it as a road (Morskie Oko case) - same look as a minor road
PEDESTRIAN_FILL = '#ffffff'
PEDESTRIAN_CASING = '#b9b2a8'

COLOR_RE = re.compile(r'^(#|rgb\(|rgba\(|hsl\(|hsla\()')


def split_color(color: str) -> tuple[str, float] | None:
    """Parse any style colour into ('#rrggbb', alpha); None if not a colour."""
    text = color.strip()
    if text.startswith('#'):
        digits = text[1:]
        if len(digits) == 3:
            digits = ''.join(ch * 2 for ch in digits)
        if len(digits) != 6:
            return None
        return '#' + digits.lower(), 1.0
    match = re.match(r'(rgba?|hsla?)\(([^)]*)\)', text)
    if not match:
        return None
    kind, body = match.group(1), match.group(2)
    parts = [float(p.strip().rstrip('%')) for p in body.split(',')]
    if len(parts) < 3:
        return None
    alpha = parts[3] if len(parts) > 3 else 1.0
    if kind.startswith('rgb'):
        r, g, b = (min(255, max(0, round(p))) for p in parts[:3])
    else:  # hsl/hsla: hue deg, saturation %, lightness %
        r, g, b = (round(v * 255) for v in colorsys.hls_to_rgb(parts[0] / 360, parts[2] / 100, parts[1] / 100))
    return f'#{r:02x}{g:02x}{b:02x}', alpha


def emit(hex_color: str, alpha: float) -> str:
    """Render a canonical colour back to a style string, preserving alpha."""
    if alpha >= 0.999:
        return hex_color
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return f'rgba({r}, {g}, {b}, {alpha:g})'


def deepen(hex_color: str) -> str:
    """Fallback for unmapped colours: keep hue, drop lightness, boost sat."""
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lightness, hue, saturation = colorsys.rgb_to_hls(r, g, b)
    lightness = min(max(lightness * 0.82, 0.05), 0.92)
    saturation = min(saturation * 1.1, 1.0)
    r, g, b = colorsys.hls_to_rgb(hue, lightness, saturation)
    return '#{:02x}{:02x}{:02x}'.format(round(r * 255), round(g * 255), round(b * 255))


class PaletteMapper:
    """Maps style colours through PALETTE, logging anything unmapped."""

    def __init__(self) -> None:
        self.mapped: set[str] = set()
        self.unmapped: dict[str, list[str]] = {}
        self.current_layer = ''

    def value(self, value: Any) -> Any:
        """Recurse through paint/layout values (functions, stops, match...)."""
        if isinstance(value, dict):
            return {k: self.value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.value(v) for v in value]
        if isinstance(value, str) and COLOR_RE.match(value):
            return self.color(value)
        return value

    def color(self, color: str) -> str:
        parsed = split_color(color)
        if parsed is None:  # malformed - leave it for the validator to complain
            return color
        hex_color, alpha = parsed
        if hex_color in PALETTE:
            self.mapped.add(hex_color)
            return emit(PALETTE[hex_color], alpha)
        self.unmapped.setdefault(hex_color, []).append(self.current_layer)
        return emit(deepen(hex_color), alpha)


def build_style(styles_dir: Path) -> dict[str, Any]:
    """Return the derived style JSON (OSM Bright recoloured for crisp light)."""
    source = styles_dir / SOURCE_STYLE / 'style.json'
    if not source.is_file():
        raise SystemExit(f'{source} is missing - run make tilegl-assets first')

    style = json.loads(source.read_text(encoding='utf-8'))

    mapper = PaletteMapper()
    for layer in style['layers']:
        mapper.current_layer = layer['id']
        for section in ('paint', 'layout'):
            if section in layer:
                layer[section] = mapper.value(layer[section])

    overrides = 0
    for layer_id, properties in LAYER_OVERRIDES.items():
        layer = next((l for l in style['layers'] if l['id'] == layer_id), None)
        if layer is None:  # upstream renamed a layer - warn, do not fail
            log.warning('override target missing: %s', layer_id)
            continue
        for prop, color in properties.items():
            for section in ('paint', 'layout'):
                if prop in layer.get(section, {}):
                    layer[section][prop] = color
                    overrides += 1

    for hex_color, layers in sorted(mapper.unmapped.items()):
        log.warning('unmapped colour %s deepened (%s) - add it to PALETTE',
                    hex_color, ', '.join(sorted(set(layers))))

    style_tweaks.apply(style,
                       boundary_color=BOUNDARY_MAJOR_COLOR,
                       boundary_width_stops=BOUNDARY_WIDTH_STOPS,
                       wood_opacity_stops=WOOD_OPACITY_STOPS,
                       pedestrian_fill=PEDESTRIAN_FILL,
                       pedestrian_casing=PEDESTRIAN_CASING,
                       country_width_factor=COUNTRY_WIDTH_FACTOR,
                       place_halo_width=PLACE_HALO_WIDTH,
                       place_size_factor=PLACE_SIZE_FACTOR)

    style['name'] = 'OSM Light'
    style['metadata'] = {**(style.get('metadata') or {}),
                         'generated-by': 'tilegl/build-osm-light-style.py',
                         'generated-note': 'derived from osm-bright - do not edit'}

    log.info('recoloured %d palette colours, %d layer overrides, %d unmapped',
             len(mapper.mapped), overrides, len(mapper.unmapped))
    return style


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

    style = build_style(styles_dir)

    target_dir = styles_dir / TARGET_STYLE
    target_dir.mkdir(parents=True, exist_ok=True)
    for sprite in sorted((styles_dir / SOURCE_STYLE).glob('sprite*')):
        shutil.copy2(sprite, target_dir / sprite.name)

    target = target_dir / 'style.json'
    target.write_text(json.dumps(style, indent=2, ensure_ascii=False) + '\n',
                      encoding='utf-8')
    log.info('wrote %s (%d layers)', target, len(style['layers']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
