"""Derive the tileserver-gl "osm-white" and "osm-black" styles from OSM Bright.

Two monochrome styles that are exact inverses of each other:

- **osm-white** - white paper, black linework, and exactly four greys. A map
  that survives a black-toner-only printer: no colour carries meaning, so
  every feature is separated by value and by line weight. Vegetation, water,
  built-up areas and secondary line work each get one grey; everything you
  navigate by (roads, borders, text) is pure black.
- **osm-black** - the inversion of the same palette (255 - channel, alpha
  preserved): black paper, white linework, the four greys mirrored. Same
  geometry, same widths, same cartography - only the ink is reversed.

Both are generated in one run from the same role table, so they can never
drift apart.

Reads  ${DATA_DIR}/tilegl/styles/osm-bright/style.json (+ sprites)
Writes ${DATA_DIR}/tilegl/styles/osm-white/style.json (+ sprites)
       ${DATA_DIR}/tilegl/styles/osm-black/style.json (+ sprites)

Colours are remapped through an explicit role table keyed on the canonical
form of the colour (#rgb / #rrggbb / rgb() / rgba() / hsl() / hsla() are all
normalised to #rrggbb + alpha first), then each role becomes a concrete colour
per theme. Alpha is always preserved - a 20% landuse wash stays a 20% wash,
just in the monochrome equivalent.

Bright's own cartography is kept (every layer, width and label placement),
apart from the fixes shared with the other derived styles (see
style_tweaks.py) and the print-specific road idiom: white paper and white road
fills are the same ink, so the paved road ramp is drawn the way printed maps
do it - a white fill inside a black casing for the major classes, plain black
for the minor ones. On osm-black the same rule inverts: a black fill inside a
white casing.

Unmapped colours (e.g. added by a future OSM Bright upgrade) are desaturated
and snapped to the nearest role grey and logged as warnings, so a new colour
can never silently ship as a colour patch on a monochrome map.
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

# --------------------------------------------------------------------------
# the role table - the single source of truth for both themes
# --------------------------------------------------------------------------
# White theme: white paper, black ink, four greys. Printing this on a black
# toner printer loses nothing but the anti-aliasing, which is the point.
WHITE_THEME: dict[str, str] = {
    'paper': '#ffffff',      # canvas, label halos
    'ink': '#000000',        # everything you navigate by: roads, borders, text
    'veg': '#e4e4e4',        # forest / grass / park / sand - texture, not signal
    'water': '#bdbdbd',      # lakes, sea - clearly darker than any land fill
    'built': '#d2d2d2',      # urban washes, buildings, aeroways
    'line': '#6e6e6e',       # secondary line work: paths, rail, minor admin
}

# Black theme: the exact inversion, built by :func:`invert_theme`.


# Bright colour -> role. Keys are canonicalised at import, so '#fc8' and
# '#ffcc88' are the same entry.
PALETTE_ROLES: dict[str, str] = {
    # --- surfaces -----------------------------------------------------------
    '#f8f4f0': 'paper',   # background, piers, path road-name halo
    '#ffffff': 'paper',   # label halos, minor road fills / runways (overridden)
    '#bfd9f2': 'water',   # water fill          hsl(210, 67%, 85%)
    '#a0c8f0': 'line',    # waterway lines, water coast offset
    '#9abdd6': 'line',    # water boundary
    '#6c9fb6': 'line',    # ferry route
    # --- landcover / landuse ------------------------------------------------
    '#66aa44': 'veg',     # wood (#6a4)
    '#d8e8c8': 'veg',     # grass, park
    '#e0e4dd': 'veg',     # cemetery
    '#f5eebc': 'veg',     # sand (rgba(245, 238, 188, 1))
    '#f0e8f8': 'paper',   # school - a colour on Bright, noise on a print map
    '#ffddee': 'paper',   # hospital
    '#eae6e1': 'built',   # residential overlay
    '#f2caca': 'built',   # commercial overlay
    '#fff4c2': 'built',   # industrial overlay
    '#f2eae2': 'built',   # building fill
    '#dfdbd7': 'built',   # building fill / outline
    '#e3e3e3': 'built',   # highway-area fill (translucent)
    # --- roads --------------------------------------------------------------
    '#ffcc88': 'road_fill',   # motorway, motorway link (#fc8)
    '#ffeeaa': 'road_fill',   # trunk / primary / secondary / tertiary / link (#fea)
    # tunnels are dimmed on Bright - here they are the secondary line grey
    '#ffdaa6': 'line',        # tunnel motorway
    '#fff4c6': 'line',        # tunnel trunk/primary/secondary/tertiary/link
    '#f4d19e': 'line',        # tunnel motorway link (rgba(244, 209, 158, 1))
    '#ccbbaa': 'line',        # path (#cba)
    # casings: the black (white on osm-black) outline of the paved ramp
    '#e9ac77': 'casing',
    '#e6a76b': 'casing',      # bridge trunk/primary casing
    '#eba76b': 'casing',      # ... and its sibling (Bright uses both)
    '#c89366': 'line',        # tunnel motorway link casing
    '#cfcdca': 'casing',      # minor road casings, highway-area outline
    # --- rail, cable, airport ----------------------------------------------
    '#bbbbbb': 'line',        # railway
    '#bababa': 'line',        # transit / service railway
    '#999999': 'line',        # aeroway casings (rgba(153, 153, 153, 1))
    '#b2b2b2': 'line',        # cableway
    '#b3b3b3': 'line',        # hsl(0, 0%, 70%) - cablecar / cablecar-dash
    # --- administrative boundaries -----------------------------------------
    '#9e9cab': 'line',        # admin level 4 (thinned by style_tweaks)
    '#a4a2ae': 'ink',         # country border - the strongest admin line
    '#afadb8': 'line',        # disputed border
    # --- text --------------------------------------------------------------
    '#333333': 'ink',         # city / town / village
    '#333344': 'ink',         # country, continent
    '#663333': 'ink',         # state, other places
    '#666666': 'ink',         # POI, airport labels
    '#776655': 'ink',         # road names
    '#b49e88': 'ink',         # path names (#cba? no - the label colour)
    '#74aee9': 'ink',         # water names
    '#000000': 'ink',         # wood outline, shield text (rgba(0, 0, 0, 1))
}

COLOR_RE = re.compile(r'^(#|rgb\(|rgba\(|hsl\(|hsla\()')

# Non-colour fixes: Bright's diagonal wave hatch over the sea is a texture that
# turns into noise on a monochrome map - printed maps use a flat grey sea.
LAYER_LAYOUT: dict[str, dict[str, Any]] = {
    'water-pattern': {'visibility': 'none'},
}

# structural fixes shared with the other derived styles (see style_tweaks.py)
BOUNDARY_WIDTH_STOPS = ((4, 0.3), (5, 0.5), (12, 1.5))  # Bright: [5,1] ... [12,3]
COUNTRY_WIDTH_FACTOR = 0.8   # Bright's country line is too bold
WOOD_OPACITY_STOPS = ((4, 1.0), (12, 1.0))  # a print forest is a flat tint
PLACE_HALO_WIDTH = 1.5
PLACE_SIZE_FACTOR = 1.15


# --------------------------------------------------------------------------
# colour plumbing (same canonicalisation the osm-dark / osm-light use)
# --------------------------------------------------------------------------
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
        r, g, b = (round(v * 255) for v in
                   colorsys.hls_to_rgb(parts[0] / 360, parts[2] / 100,
                                       parts[1] / 100))
    return f'#{r:02x}{g:02x}{b:02x}', alpha


def emit(hex_color: str, alpha: float) -> str:
    """Render a canonical colour back to a style string, preserving alpha."""
    if alpha >= 0.999:
        return hex_color
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return f'rgba({r}, {g}, {b}, {alpha:g})'


def _canonical_roles() -> dict[str, str]:
    """PALETTE_ROLES with every key canonicalised to '#rrggbb'."""
    table: dict[str, str] = {}
    for color, role in PALETTE_ROLES.items():
        parsed = split_color(color)
        if parsed is None:
            raise SystemExit(f'bad palette key: {color}')
        table[parsed[0]] = role
    return table


CANONICAL_ROLES = _canonical_roles()


def invert_theme(theme: dict[str, str]) -> dict[str, str]:
    """Mirror every role across mid-grey (255 - channel)."""
    inverted: dict[str, str] = {}
    for role, color in theme.items():
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
        inverted[role] = f'#{255 - r:02x}{255 - g:02x}{255 - b:02x}'
    return inverted


WHITE = {**WHITE_THEME, 'road_fill': '#ffffff', 'casing': '#000000'}
BLACK = invert_theme(WHITE)

THEMES: dict[str, dict[str, str]] = {'osm-white': WHITE, 'osm-black': BLACK}


def theme_palette(theme: dict[str, str]) -> dict[str, str]:
    """Resolve the role table into {source colour: target colour}."""
    return {src: theme[role] for src, role in CANONICAL_ROLES.items()}


def layer_overrides(theme: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Layers where a colour's role is not what the palette would guess.

    White is the majority role on a print map (paper and halos), so Bright's
    white road fills, runways and glaciers need their own role. The urban
    overlays get an explicit alpha so built-up areas read as a wash at every
    zoom, and the tunnel casings drop to the secondary line grey so a tunnel
    is visibly not a surface road.
    """
    ink, built, line = theme['ink'], theme['built'], theme['line']
    # the urban wash is drawn in the ink colour, so built-up areas stay a
    # texture of the paper they sit on (black on white, white on black)
    wash_rgb = '255, 255, 255' if ink == '#ffffff' else '0, 0, 0'
    wash = f'rgba({wash_rgb}, {{}})'
    overrides: dict[str, dict[str, Any]] = {
        # minor roads / steps keep Bright's white core inside the casing - the
        # casing ramp is 1-15 px, so painting these solid ink would turn every
        # residential street into a fat black bar. Cased is the print idiom.
        layer: {'line-color': theme['road_fill']} for layer in (
            'highway-minor', 'bridge-minor', 'tunnel-minor',
            'tunnel-service-track', 'highway-path-steps', 'bridge-path-steps',
            'tunnel-path-steps')
    }
    overrides.update({layer: {'line-color': line} for layer in (
        'tunnel-motorway-casing', 'tunnel-motorway-link-casing',
        'tunnel-trunk-primary-casing', 'tunnel-secondary-tertiary-casing',
        'tunnel-link-casing', 'tunnel-minor-casing',
        'tunnel-service-track-casing', 'tunnel-path-steps-casing')})
    overrides.update({
        # ice is bright on Bright; here it is the vegetation tint
        'landcover-glacier': {'fill-color': theme['veg']},
        'landcover-ice-shelf': {'fill-color': theme['veg']},
        # runways and aprons are strips of built-up ground
        'aeroway-area': {'fill-color': built},
        'aeroway-runway': {'line-color': built},
        'aeroway-taxiway': {'line-color': built},
        # built-up washes: readable at every zoom, never a solid block
        'landuse-residential': {'fill-color': {'base': 1, 'stops': [
            [12, wash.format(0.14)], [16, wash.format(0.08)]]}},
        'landuse-commercial': {'fill-color': wash.format(0.08)},
        'landuse-industrial': {'fill-color': wash.format(0.06)},
        'landuse-railway': {'fill-color': wash.format(0.10)},
        'highway-area': {'fill-color': wash.format(0.10)},
        # the shield sprites come from Bright (light backgrounds): their
        # label stays black in both themes so the sprite still reads
        'highway-shield-us-interstate': {'text-color': '#000000'},
        'highway-shield-us-other': {'text-color': '#000000'},
    })
    return overrides


# --------------------------------------------------------------------------
# the mapper
# --------------------------------------------------------------------------
class PaletteMapper:
    """Maps style colours through a palette, logging anything unmapped."""

    def __init__(self, palette: dict[str, str], theme: dict[str, str]) -> None:
        self.palette = palette
        self.role_colors = sorted(set(theme.values()))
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
        if hex_color in self.palette:
            self.mapped.add(hex_color)
            return emit(self.palette[hex_color], alpha)
        self.unmapped.setdefault(hex_color, []).append(self.current_layer)
        return emit(self.nearest(hex_color), alpha)

    def nearest(self, hex_color: str) -> str:
        """Fallback: desaturate, then snap to the nearest theme grey."""
        r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
        value = round(0.299 * r + 0.587 * g + 0.114 * b)
        best = min(self.role_colors,
                   key=lambda c: abs(int(c[1:3], 16) - value))
        return best


# --------------------------------------------------------------------------
# style building
# --------------------------------------------------------------------------
def build_style(styles_dir: Path, style_id: str) -> dict[str, Any]:
    """Return one derived style JSON (OSM Bright in monochrome)."""
    source = styles_dir / SOURCE_STYLE / 'style.json'
    if not source.is_file():
        raise SystemExit(f'{source} is missing - run make tilegl-assets first')

    theme = THEMES[style_id]
    style = json.loads(source.read_text(encoding='utf-8'))

    mapper = PaletteMapper(theme_palette(theme), theme)
    for layer in style['layers']:
        mapper.current_layer = layer['id']
        for section in ('paint', 'layout'):
            if section in layer:
                layer[section] = mapper.value(layer[section])

    overrides = 0
    for layer_id, properties in layer_overrides(theme).items():
        layer = next((l for l in style['layers'] if l['id'] == layer_id), None)
        if layer is None:  # upstream renamed a layer - warn, do not fail
            log.warning('%s: override target missing: %s', style_id, layer_id)
            continue
        for prop, color in properties.items():
            for section in ('paint', 'layout'):
                if prop in layer.get(section, {}):
                    layer[section][prop] = color
                    overrides += 1

    for hex_color, layers in sorted(mapper.unmapped.items()):
        log.warning('%s: unmapped colour %s snapped to a theme grey (%s) - '
                    'add it to PALETTE_ROLES', style_id, hex_color,
                    ', '.join(sorted(set(layers))))

    for layer_id, properties in LAYER_LAYOUT.items():
        layer = next((l for l in style['layers'] if l['id'] == layer_id), None)
        if layer is None:
            log.warning('%s: layout target missing: %s', style_id, layer_id)
            continue
        layer.setdefault('layout', {}).update(properties)

    style_tweaks.apply(style,
                       boundary_color=theme['line'],
                       boundary_width_stops=BOUNDARY_WIDTH_STOPS,
                       wood_opacity_stops=WOOD_OPACITY_STOPS,
                       pedestrian_fill=theme['road_fill'],
                       pedestrian_casing=theme['casing'],
                       country_width_factor=COUNTRY_WIDTH_FACTOR,
                       place_halo_width=PLACE_HALO_WIDTH,
                       place_size_factor=PLACE_SIZE_FACTOR)

    style['name'] = 'OSM White' if style_id == 'osm-white' else 'OSM Black'
    style['metadata'] = {**(style.get('metadata') or {}),
                         'generated-by': 'tilegl/build-osm-mono-style.py',
                         'generated-note': 'derived from osm-bright - do not edit'}

    log.info('%s: recoloured %d palette colours, %d layer overrides, '
             '%d unmapped', style_id, len(mapper.mapped), overrides,
             len(mapper.unmapped))
    return style


def write_style(styles_dir: Path, style_id: str, style: dict[str, Any]) -> Path:
    """Write the style + its sprites next to it (tileserver-gl needs both)."""
    target_dir = styles_dir / style_id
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

    for style_id in THEMES:
        write_style(styles_dir, style_id, build_style(styles_dir, style_id))
    return 0


if __name__ == '__main__':
    sys.exit(main())
