"""Derive the tileserver-gl "osm-dark" style from the generated OSM Bright style.

The result keeps OSM Bright's cartography - every layer, width and label
placement stays, only the colours are rewritten for a dark canvas: dark land,
deep-blue water, muted landuse fills, a glowing road ramp, light labels with
dark halos. The proven Bright layout is never touched, apart from the
structural fixes both derived styles share (see style_tweaks.py): only the
wojewodztwo admin line (thin, solid) and the country border, forests lifted
just above Bright's 10% opacity, and bold, slightly larger place labels.

Reads  ${DATA_DIR}/tilegl/styles/osm-bright/style.json (+ sprites)
Writes ${DATA_DIR}/tilegl/styles/osm-dark/style.json (+ sprites)

Colours are remapped through an explicit palette keyed on the canonical form
of the colour (#rgb / #rrggbb / rgb() / rgba() / hsl() / hsla() are all
normalised to #rrggbb + alpha first). OSM Bright v1.20 uses ~45 distinct
colours, so every one of them gets a curated dark counterpart and the result
is fully reviewable here. Alpha is always preserved.

Unmapped colours (e.g. added by a future OSM Bright upgrade) fall back to a
hue-preserving luminance inversion and are logged as warnings, so a new bright
colour can never silently ship as a glaring patch on the dark map.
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
TARGET_STYLE = 'osm-dark'

# canonical source colour -> dark counterpart (curated, see each role)
PALETTE: dict[str, str] = {
    # land and water surfaces
    '#f8f4f0': '#14161c',  # background, piers, path road-name halo
    '#bfd9f2': '#225076',  # water fill (15% dimmer than the first pass)
    '#a0c8f0': '#346495',  # waterway lines, water coast offset
    # landcover / landuse fills - same hues, dropped into the dark
    '#66aa44': '#2f5226',  # wood (opacity raised too, see style_tweaks)
    '#d8e8c8': '#2d3d26',  # grass, park
    '#e0e4dd': '#242b21',  # cemetery
    '#f0e8f8': '#2c2636',  # school
    '#ffddee': '#35262d',  # hospital
    '#f5eebc': '#423c22',  # sand
    '#eae6e1': '#332c24',  # residential overlay (translucent)
    '#f2caca': '#3d2327',  # commercial overlay (translucent)
    '#fff4c2': '#443f22',  # industrial overlay (translucent)
    '#f2eae2': '#31333b',  # building fill ramp (lighter: built-up areas read)
    '#dfdbd7': '#3c3e46',  # building fill ramp / outline
    # road fills - the bright warm ramp must read on dark land
    '#ffcc88': '#d57e33',  # motorway
    '#ffdaa6': '#a3652f',  # tunnel motorway (upstream renders it dimmer)
    '#f4d19e': '#a3652f',  # tunnel motorway link
    '#ffeeaa': '#dfb23f',  # trunk / primary / secondary / tertiary / link
    '#fff4c6': '#a9892f',  # tunnel versions of the above
    '#ccbbaa': '#7f6553',  # path
    '#e3e3e3': '#5c6069',  # highway-area fill (translucent)
    # casings and outlines
    '#e9ac77': '#6f4626',  # major road casing
    '#eba76b': '#6f4626',  # bridge trunk/primary casing
    '#c89366': '#6f4626',  # tunnel motorway link casing
    '#cfcdca': '#212429',  # minor road casings, highway-area outline
    # rail, ferry, airport, cableway
    '#bbbbbb': '#5e626d',  # railway
    '#bababa': '#5e626d',  # transit/service railways (translucent)
    '#999999': '#3a3d44',  # aeroway casings
    '#b2b2b2': '#8f929a',  # cableway
    '#6c9fb6': '#5588a5',  # ferry route
    '#9abdd6': '#2e4962',  # water boundary
    # administrative boundaries - country line (level 2) stays Bright's strong
    # one, the wojewodztwo line is calmed down by style_tweaks
    '#9e9cab': '#54525e',  # land boundary level 4 (major, solid after tweaks)
    '#a4a2ae': '#93919e',  # land boundary level 2 (country: strongest line)
    '#afadb8': '#4c4b58',  # disputed boundary
    # text
    '#333333': '#e9e7e2',  # city / town / village
    '#333344': '#dad7e4',  # country, continent
    '#663333': '#d9ada4',  # state, other places
    '#666666': '#c9c7ce',  # POI and airport labels
    '#776655': '#cdba9c',  # major/minor road names
    '#b49e88': '#c9b49a',  # path names
    '#74aee9': '#82b6ea',  # water body names
    '#000000': '#ffffff',  # wood outline at 3% alpha (US shields overridden)
    # text halos: white is the majority role on the light map -> near-black;
    # the minority roles of white (road fills, glacier, aeroways) are fixed
    # by LAYER_OVERRIDES below
    '#ffffff': '#0a0c11',
}

# layers whose white/black colour plays a different role than the palette
# guess: {layer id: {paint-or-layout property: final colour}}
LAYER_OVERRIDES: dict[str, dict[str, Any]] = {
    # white road fills -> the minor-road grey (palette maps white to halo dark)
    'highway-minor': {'line-color': '#5c6069'},
    'bridge-minor': {'line-color': '#5c6069'},
    'tunnel-minor': {'line-color': '#5c6069'},
    'tunnel-service-track': {'line-color': '#5c6069'},
    'highway-path-steps': {'line-color': '#5c6069'},
    'bridge-path-steps': {'line-color': '#5c6069'},
    # ice should stay visibly bright on a dark map
    'landcover-glacier': {'fill-color': '#8fa6bd'},
    'landcover-ice-shelf': {'fill-color': '#8fa6bd'},
    # airport aprons/runways read as light grey strips
    'aeroway-area': {'fill-color': '#a8acb5'},
    'aeroway-taxiway': {'line-color': '#a8acb5'},
    'aeroway-runway': {'line-color': '#a8acb5'},
    # black-on-white shield icons - keep the shield text black
    'highway-shield-us-interstate': {'text-color': 'rgba(0, 0, 0, 1)'},
    'highway-shield-us-other': {'text-color': 'rgba(0, 0, 0, 1)'},
    # urban overlays: +20% alpha so built-up areas separate from open land
    'landuse-residential': {'fill-color': {'base': 1, 'stops': [
        [12, 'rgba(51, 44, 36, 0.48)'], [16, 'rgba(51, 44, 36, 0.24)']]}},
    'landuse-commercial': {'fill-color': 'rgba(61, 35, 39, 0.28)'},
    'landuse-industrial': {'fill-color': 'rgba(68, 63, 34, 0.40)'},
}

COLOR_RE = re.compile(r'^(#|rgb\(|rgba\(|hsl\(|hsla\()')

# structural fixes that are not colour choices (see style_tweaks.py)
BOUNDARY_MAJOR_COLOR = '#54525e'  # wojewodztwo: solid, calm - country stays strong
BOUNDARY_WIDTH_STOPS = ((4, 0.3), (5, 0.5), (12, 1.5))  # Bright: [5,1] ... [12,3]
COUNTRY_WIDTH_FACTOR = 0.8  # Bright's country line is too bold - 20% thinner
WOOD_OPACITY_STOPS = ((4, 0.15), (12, 0.15))  # Bright ships 0.1 - just a nudge
PLACE_HALO_WIDTH = 1.5  # Bright ships 1.2 - city/town names need more lift
PLACE_SIZE_FACTOR = 1.15  # +15% type: readable on a phone in sunlight
# highway=pedestrian is class=path/subclass=pedestrian in OpenMapTiles, so
# Bright never draws it as a road (Morskie Oko case) - same look as a minor road
PEDESTRIAN_FILL = '#5c6069'
PEDESTRIAN_CASING = '#212429'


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


def invert(hex_color: str) -> str:
    """Fallback for unmapped colours: keep hue, mirror lightness into the dark."""
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lightness, hue, saturation = colorsys.rgb_to_hls(r, g, b)
    lightness = min(max(1.0 - lightness, 0.06), 0.94)
    saturation *= 0.85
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
        return emit(invert(hex_color), alpha)


def build_style(styles_dir: Path) -> dict[str, Any]:
    """Return the derived style JSON (OSM Bright recoloured for dark)."""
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
        log.warning('unmapped colour %s inverted (%s) - add it to PALETTE',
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

    style['name'] = 'OSM Dark'
    style['metadata'] = {**(style.get('metadata') or {}),
                         'generated-by': 'tilegl/build-osm-dark-style.py',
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
