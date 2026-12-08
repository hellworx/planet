"""Derive the tileserver-gl "offroad" style from the generated OSM Bright style.

OSM Bright is the base map; openstreetmap-carto is the reference for how
unpaved ways should read. This style repaints Bright for planning offroad
trips and is deliberately **not** a street map with brown lines on top:

base map (semi-topographic)
  - a light "paper" canvas with the landcover as the dominant information:
    dark, saturated forest green, a pale yellow farmland, blue-grey wetland,
    grey rock/scree, saturated blue water. Bright paints wood at 10% opacity
    and has no rock or wetland layer at all, which makes the Tatras and the
    Biebrza marshes featureless;
  - SRTM relief (contours.mbtiles + hillshade.mbtiles, built by
    tilegl/generate-elevation-mbtiles.sh): a faint hillshade over the
    fills and 20 m contour lines (100 m index lines darker, labelled from
    view z13) above the fills but below water/roads/tracks;
  - motorized roads keep a warm, saturated ramp with dark casings, so a
    yellow secondary or a white minor road still reads as a road next to a
    brown track. The country border is drawn black on purpose: near a border
    you must know which side you are on.

unpaved ways - the point of the map
  - every track / trail / unpaved road is ONE thin brown line, no casing, and
    its dash pattern is its quality (the carto idiom) in a darker, more
    saturated brown so it contrasts with the forest green. Every dashed tier
    is a 3:1 duty cycle (75 % brown / 25 % white) and the DASH PERIOD is the
    quality - equal white/brown ratios made z12 a field of specks:
      SOLID          = grade1 (or a gravel-ish surface)
      12 px period   = grade2
       8 px period   = no quality tags at all (the honest default)
       5.3 px period = grade3
       3.2 px period = grade4/5, a bad surface, or a bad `smoothness`
    `tracktype` wins, `smoothness=bad|…` demotes, `surface` is the fallback;
    ways closed to motor traffic (`access`/`motor_vehicle`) keep the same
    dash pattern but in grey - the surface quality stays readable, the colour
    says "do not drive here" (national-park tracks are mostly private);
  - they draw from view z11 out of a dedicated overlay tileset
    (offroad.mbtiles, built by tilegl/generate-offroad-mbtiles.sh +
    offroad-overlay.yaml), which keeps the raw OSM surface/tracktype/
    smoothness tags that planet.mbtiles cannot express. Countryside trails
    (`path`/`footway`/…) come one zoom class later (view z14) - at z12 half
    the overlay features in a city are park paths, in the Bieszczady ~12%;
  - Bright's own track/path layers are filter-trimmed: it paints tracks as
    wide white roads and paths as grey dashes, which would show through the
    dash gaps and flatten every tier into one solid line;
  - paved ways closed to motor traffic (`highway=pedestrian`, the Morskie Oko
    access road) come from a second overlay layer and are drawn as a solid
    white line on a grey casing: "a road, but you may not drive it".

Labels are Noto Sans Bold with a wide white halo and 15% larger type, so the
map survives a phone screen in sunlight.

Reads  ${DATA_DIR}/tilegl/styles/osm-bright/style.json (+ sprites)
Writes ${DATA_DIR}/tilegl/styles/offroad/style.json (+ sprites)

Run it through `make tilegl-assets`; it is idempotent and needs only the
standard library.
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_DATA_DIR = '/nvme/planet/tilegl'
SOURCE_STYLE = 'osm-bright'
TARGET_STYLE = 'offroad'
BASE_SOURCE = 'openmaptiles'
OVERLAY_SOURCE = 'offroad'           # data source id in tilegl/config.json
OVERLAY_MBTILES = 'offroad.mbtiles'  # in the same data dir
# paved ways closed to motor traffic (highway=pedestrian) - own tileset layer,
# because the `offroad` layer excludes every paved surface by design
PAVED_SOURCE_LAYER = 'offroad_paved'
# relief tilesets, built by make tilegl-generate-elevation (SRTM -> GDAL)
CONTOUR_SOURCE = 'contours'
CONTOUR_MBTILES = 'contours.mbtiles'
HILLSHADE_SOURCE = 'hillshade'
HILLSHADE_MBTILES = 'hillshade.mbtiles'

# --------------------------------------------------------------------------
# palette - one place, so the style can be retuned without hunting for hexes
# --------------------------------------------------------------------------
# The canvas is a light "paper" base: the map is read in sunlight, on a phone,
# so the terrain fills carry the information and every line has to separate
# from the paper by VALUE, not only by hue.
LAND = '#f2efe9'
FARMLAND = '#f5f1c6'     # open fields: flat, pale yellow
FOREST = '#3f9426'       # Bright's wood is #6a4 at 10% - a hint, not a forest
FOREST_OPACITY = 0.55    # here a forest must be greener than the grass around it
GRASS = '#dce9c6'
SCRUB = '#c6d7a4'        # rough grazing/scrub: darker than grass, lighter than wood
WETLAND = '#b5d0c4'      # a bog is impassable - sage, not blue: water is blue
ROCK = '#e0d8cc'         # scree/bare rock: Bright has no layer for it at all
SAND = '#f4ecc4'
URBAN = 'hsla(30, 14%, 86%, 0.55)'
COMMERCIAL = 'hsla(0, 55%, 88%, 0.35)'
INDUSTRIAL = 'hsla(40, 45%, 88%, 0.45)'
# water: Bright's hsl(210, 67%, 85%) is nearly white; one step deeper keeps the
# lakes obvious against the pale farmland while the lines stay a shade darker
# than the fill (rivers stay readable where they cross a lake). At country
# scale (z0-6) the map is mostly water and land, so the fill deepens there -
# openstreetmap-carto's #aad3df is the reference for "colourful, not blank".
WATER_FILL = '#8fbbe9'
WATER_FILL_LOW = '#7db1e4'
WATER_LINE = '#7faee6'
WATER_LABEL = '#5f9fdd'

# motorized roads: a warm, saturated ramp with dark casings. Bright's fills
# (#fc8 / #fea / #fff) on a #f8f4f0 canvas are nearly the same value as the
# land - a white minor road reads as a gap in the fields on a phone in the sun.
ROAD_TWEAKS: dict[str, dict[str, Any]] = {
    'highway-motorway': {'line-color': '#e8827a'},
    'highway-motorway-casing': {'line-color': '#bf5a55'},
    'highway-trunk': {'line-color': '#f09a68'},
    'highway-trunk-casing': {'line-color': '#c87a4c'},
    'highway-primary': {'line-color': '#f6c66e'},
    'highway-primary-casing': {'line-color': '#c99a45'},
    'highway-secondary-tertiary': {'line-color': '#f7e79a'},
    'highway-secondary-tertiary-casing': {'line-color': '#c2b25c'},
    # white fill, but a darker warm-grey casing than Bright's #cfcdca so the
    # road is a line and not a rumour
    'highway-minor': {'line-color': '#ffffff'},
    'highway-minor-casing': {'line-color': '#b7a695'},
    # the same ramp on bridges (the casings are the visible part there)
    'bridge-motorway-casing': {'line-color': '#bf5a55'},
    'bridge-trunk-primary-casing': {'line-color': '#c87a4c'},
    'bridge-secondary-tertiary-casing': {'line-color': '#c2b25c'},
    'bridge-minor-casing': {'line-color': '#b7a695'},
}

# administrative boundaries: sub-national detail fades back so it stops
# competing with the tracks; the country border is the one exception
BOUNDARY_TWEAKS: dict[str, dict[str, Any]] = {
    # Bright paints admin_level 3-8 as ONE grey dashed layer. On an offroad map
    # powiat/gmina borders are pure noise, so the filter narrows to the
    # wojewodztwo level (3-4) and the dash becomes a thin solid line. At
    # country scale it is what gives the low zooms structure, so it is drawn
    # from z4 in a muted purple-grey like osm-carto (purple reads
    # "administrative" - brown is reserved for ways).
    'boundary-land-level-4': {
        'line-dasharray': None,          # None = remove the property
        'line-color': '#aca0ab',
        'line-opacity': 0.7,
        'line-width': {'base': 1.4, 'stops': [[4, 0.5], [5, 0.8], [12, 1.5]]},
    },
    # ... but on an offroad map you must always know which side of a border
    # you are on, also inside a shaded mountain valley: black, full opacity
    'boundary-land-level-2': {
        'line-color': '#000000',
        'line-opacity': 1.0,
        # Bright's own 8 px at z12 was sized for a pale grey line; a black
        # one at that width is a bar - keep it present but ~3 px at z12
        'line-width': {'base': 1, 'stops': [[0, 0.5], [4, 0.8], [5, 1.2], [12, 3]]},
    },
    'boundary-land-disputed': {'line-opacity': 0.4},
}

# The carto trick for a border that reads on any background: a white glow
# under the black line, so the border separates from forest, water and
# hillshade without getting heavier. Inserted directly under
# `boundary-land-level-2`.
COUNTRY_CASING_LAYER: dict[str, Any] = {
    'id': 'boundary-country-casing',
    'type': 'line',
    'source': BASE_SOURCE,
    'source-layer': 'boundary',
    'minzoom': 2,
    'filter': ['all', ['==', 'admin_level', 2], ['!=', 'maritime', 1],
               ['!=', 'disputed', 1]],
    'layout': {'line-cap': 'round', 'line-join': 'round'},
    'paint': {
        'line-color': '#ffffff',
        'line-opacity': 0.65,
        'line-width': {'base': 1, 'stops': [[0, 1.5], [4, 2.0], [5, 2.6],
                                            [12, 6.5]]},
    },
}

# water, landcover and the rest of the base repaint: {layer id: paint}
BASE_TWEAKS: dict[str, dict[str, Any]] = {
    'background': {'background-color': LAND},
    # a forest has to read greener/darker than grass at a glance
    'landcover-wood': {'fill-color': FOREST, 'fill-opacity': FOREST_OPACITY},
    'landcover-grass': {'fill-color': GRASS},
    'landcover-grass-park': {'fill-color': GRASS, 'fill-opacity': 0.8},
    'landcover-sand': {'fill-color': SAND},
    # urban fabric as background texture (+~20% alpha vs Bright)
    'landuse-residential': {'fill-color': URBAN},
    'landuse-commercial': {'fill-color': COMMERCIAL},
    'landuse-industrial': {'fill-color': INDUSTRIAL},
    # water, fill first, then every line that draws it. The low-zoom stops are
    # what make z0-6 read as a map instead of paper (Osm-carto is blue there,
    # Bright is nearly white); by z7 the shading is back to the working fill.
    'water': {'fill-color': {'base': 1, 'stops': [[0, WATER_FILL_LOW],
                                                  [7, WATER_FILL]]}},
    'water-intermittent': {'fill-color': {'base': 1, 'stops': [[0, WATER_FILL_LOW],
                                                               [7, WATER_FILL]]}},
    'water-offset': {'fill-color': WATER_LINE},
    'waterway-other': {'line-color': WATER_LINE},
    'waterway-other-intermittent': {'line-color': WATER_LINE},
    'waterway-stream-canal': {'line-color': WATER_LINE},
    'waterway-stream-canal-intermittent': {'line-color': WATER_LINE},
    'waterway-river': {'line-color': WATER_LINE},
    'waterway-river-intermittent': {'line-color': WATER_LINE},
    'waterway_tunnel': {'line-color': WATER_LINE},
    'waterway-name': {'text-color': WATER_LABEL},
    'water-name-lakeline': {'text-color': WATER_LABEL},
    'water-name-ocean': {'text-color': WATER_LABEL},
    'water-name-other': {'text-color': WATER_LABEL},
    **ROAD_TWEAKS,
    **BOUNDARY_TWEAKS,
}

# boundary-land-level-4 also carries a filter (admin_level 3-8); narrow it to
# the wojewodztwo tier - dropping the filter would leave powiat/gmina borders.
FILTER_TWEAKS: dict[str, list[Any]] = {
    'boundary-land-level-4': ['all', ['>=', 'admin_level', 3],
                              ['<=', 'admin_level', 4], ['!=', 'maritime', 1]],
}

# Layout-only fixes: Bright's `water-pattern` is a diagonal hatch over the
# sea at low zoom - at country scale it turns every ocean into a striped
# texture that reads as noise. Flat colour is what osm-carto does.
LAYOUT_TWEAKS: dict[str, dict[str, Any]] = {
    'water-pattern': {'visibility': 'none'},
}

# Features Bright already has no layer for (rock) and one it paints too
# coarsely (all class=grass as one green). Inserted above the landuse fills:
# they are terrain, not urban fabric.
LANDCOVER_LAYERS: list[dict[str, Any]] = [
    {
        'id': 'landcover-rock',
        'type': 'fill',
        'source': BASE_SOURCE,
        'source-layer': 'landcover',
        'minzoom': 7,
        'filter': ['==', 'class', 'rock'],
        'paint': {'fill-color': ROCK},
    },
    {
        'id': 'landcover-scrub',
        'type': 'fill',
        'source': BASE_SOURCE,
        'source-layer': 'landcover',
        'minzoom': 10,
        'filter': ['all', ['==', 'class', 'grass'], ['==', 'subclass', 'scrub']],
        'paint': {'fill-color': SCRUB},
    },
]

# fields get their own fill layer, inserted below landcover-wood so a forest
# edge stays in front of the yellow
FARMLAND_LAYER: dict[str, Any] = {
    'id': 'offroad-farmland',
    'type': 'fill',
    'source': BASE_SOURCE,
    'source-layer': 'landcover',
    'minzoom': 8,
    'filter': ['==', 'class', 'farmland'],
    'paint': {'fill-color': FARMLAND, 'fill-antialias': False},
}

# A bog is impassable, so marsh polygons are worth carrying in the overlay
# tileset: OpenMapTiles' landcover layer drops most of them (measured: the
# Biebrza marshes - 429 polygons / 273 km2 in the Polish extract - render as
# empty paper from its tiles at z12-14). Inserted below the forest, so a wood
# still wins where the two overlap.
WETLAND_LAYER: dict[str, Any] = {
    'id': 'offroad-wetland',
    'type': 'fill',
    'source': OVERLAY_SOURCE,
    'source-layer': 'offroad_landcover',
    'minzoom': 9,
    'filter': ['==', '$type', 'Polygon'],
    'paint': {'fill-color': WETLAND, 'fill-opacity': 0.9},
}


# --------------------------------------------------------------------------
# the unpaved overlay - quality tiers
# --------------------------------------------------------------------------
LINE_GEOMETRY = ['==', '$type', 'LineString']
# overlay features without a tunnel tag pass; buried tracks stay hidden under
# the map (bridges are drawn - the overlay covers the base bridge line)
NOT_TUNNEL = ['!in', 'tunnel', 'yes', 'culvert', 'building_crossing']
# belt and braces: the overlay tileset should not contain paved ways at all
NOT_PAVED = ['!in', 'surface', 'paved', 'chipseal', 'asphalt', 'concrete',
             'concrete:plates', 'concrete:lanes', 'paving_stones', 'sett',
             'cobblestone', 'unhewn_cobblestone', 'metal', 'wood',
             'wood_paving', 'grass_paver']
BASE_FILTER = ['all', LINE_GEOMETRY, NOT_TUNNEL, NOT_PAVED,
               # OSM has a few hundred ways tagged only `surface=dirt` with no
               # highway at all (leisure tracks, aprons, ...) - not paths
               ['has', 'highway']]

# Trails and footways are the city-centre noise at overview zooms: at z12 in
# Gdansk half the overlay features are park paths, while in the Bieszczady
# only ~12% are. openstreetmap-carto starts them at z14 as well, so the style
# draws them one zoom-class later than the tracks/unpaved roads above.
TRAIL_CLASSES = ['path', 'footway', 'cycleway', 'bridleway', 'steps']
IS_TRAIL = ['in', 'highway', *TRAIL_CLASSES]
# (layer id suffix, layer minzoom, class condition)
# 11 = visible from view z12 (the renderer reads the tile one zoom below the
# view, so layer minzoom 11 == view zoom 12); 13 == view zoom 14. The whole
# view-z11 band is drawn by OVERVIEW_LAYERS below instead: at ~1.5 px a dash
# pattern is not a quality signal, it is speckle (measured: the densest,
# least readable zoom of the map).
CLASS_SPLIT: list[tuple[str, int, list[Any]]] = [
    ('', 11, ['none', IS_TRAIL]),
    ('-trail', 13, IS_TRAIL),
]

GRADES = ['grade1', 'grade2', 'grade3', 'grade4', 'grade5']
GOOD_SURFACE = ['compacted', 'fine_gravel', 'gravel', 'pebblestone']
BAD_SURFACE = ['dirt', 'mud', 'sand', 'grass', 'rock', 'clay', 'earth',
               'ground', 'woodchips']
SMOOTHNESS_BAD = ['bad', 'very_bad', 'horrible', 'very_horrible', 'impassable']

NO_GRADE = ['none', ['in', 'tracktype', *GRADES]]
# `smoothness` is the second quality axis OSM has: a grade1 track whose
# smoothness is `horrible` is a bad track - it must not be drawn as good.
NO_SMOOTHNESS_BAD = ['none', ['in', 'smoothness', *SMOOTHNESS_BAD]]

# before the tiers: ways closed to motor traffic get their own look instead
IS_RESTRICTED = ['any', ['in', 'access', 'private', 'no'],
                 ['in', 'motor_vehicle', 'private', 'no']]
NOT_RESTRICTED = ['none', IS_RESTRICTED]

# tracktype wins, smoothness demotes, surface is the fallback; a way without
# any of them is "unknown" - exactly the rest of the overlay, so the five
# tiers partition the source with no overlap and no holes
TIER_CONDITIONS: dict[str, list[Any]] = {
    'g1': ['all', NO_SMOOTHNESS_BAD,
           ['any', ['in', 'tracktype', 'grade1'],
            ['all', NO_GRADE, ['in', 'surface', *GOOD_SURFACE]]]],
    'g2': ['all', NO_SMOOTHNESS_BAD, ['in', 'tracktype', 'grade2']],
    'g3': ['all', NO_SMOOTHNESS_BAD, ['in', 'tracktype', 'grade3']],
    'g45': ['any', ['in', 'tracktype', 'grade4', 'grade5'],
            ['all', NO_GRADE, ['in', 'surface', *BAD_SURFACE]],
            ['in', 'smoothness', *SMOOTHNESS_BAD]],
    'unknown': ['all', NO_GRADE, NO_SMOOTHNESS_BAD,
                ['none', ['in', 'surface', *GOOD_SURFACE, *BAD_SURFACE]]],
}

# One brown family - the dash pattern carries the quality, not the hue. The
# brown is deliberately darker and more saturated than openstreetmap-carto's
# #996600 (roughly 3.5:1 against the forest green) because the tracks have to
# read over our own dark forest fill, not carto's pale one.
BROWN_COLOR = '#8a4a00'
RESTRICTED_COLOR = '#5f5f5f'
# openstreetmap-carto's other half of the trick: a thin white halo under every
# track. It separates the brown from the green without hiding the dash gaps,
# and it makes the line readable at overview zooms where the dashes alone are
# 1 px specks.
CASING_COLOR = '#ffffff'
CASING_OPACITY = 0.5
# The whole unpaved family (brown fill, grey restricted fill, white halo and
# the z11 overview line) is dimmed by this factor: the tracks were 20% too
# loud against the terrain fills and the relief (user request). One knob so
# the relative hierarchy inside the family does not drift.
UNPAVED_DIM = 0.8


def width(z11: float, z13: float, z15: float, z19: float) -> dict[str, Any]:
    """Zoom-interpolated line width in px.

    Uses the legacy `{base, stops}` function syntax on purpose: OSM Bright is
    written in it, and the MapLibre GL Native renderer inside tileserver-gl
    validates `line-width` as a legacy function - giving it an `interpolate`
    expression makes it reject the style ("unknown property interpolate").
    """
    return {'base': 1.5, 'stops': [[11, z11], [13, z13], [15, z15], [19, z19]]}


# The quality tiers: one thin brown line per way, no casing - exactly the
# openstreetmap-carto idiom (a dark solid casing under a dashed fill hides the
# gaps and makes every tier look the same). The dash pattern is the only
# carrier of quality, so the gaps show the map underneath and the patterns
# stay legible at 1-2 px.
#
# minzoom 10 on purpose: tileserver-gl's MapLibre-native renderer reads vector
# source tiles one zoom BELOW the view zoom (512px vector tiles), so the z11
# view draws from overzoomed z10 tiles - the overlay tileset therefore starts
# at min_zoom 10 (offroad-overlay.yaml). Filters and paint zoom functions are
# evaluated at the TILE zoom there, so the appearance cannot be gated at the
# view zoom from the style; the tracks end up visible from view zoom 10.
TIERS: list[tuple[str, list[float] | None, str]] = [
    # (layer suffix, dasharray - None = solid, legend text)
    #
    # Every dashed tier is a 3:1 duty cycle - 75% brown, 25% white. The old
    # arrays were 50/50 (unknown 3/3), 53/47 (g3 1.8/1.6) and a 15/85 dot
    # pattern (g45), so at z12 the map read as a field of white gaps with
    # brown specks: that was the noise. The tier is now carried by the dash
    # PERIOD (12 / 8 / 5.3 / 3.2 px at any zoom, since dash arrays are in
    # screen px), not by how much white shows.
    ('g1', None, 'good: grade1 / gravel, compacted'),
    ('g2', [9, 3], 'grade2: long dashes'),
    ('unknown', [6, 2], 'untagged: medium dashes (no quality info)'),
    ('g3', [4, 1.33], 'grade3: short dashes'),
    ('g45', [2.4, 0.8], 'bad: grade4-5 / dirt, mud, sand / bad smoothness'),
]
TIER_STYLE: dict[str, Any] = {
    'type': 'line',
    'source': OVERLAY_SOURCE,
    'source-layer': OVERLAY_SOURCE,
}
# thin, osm-like: carto draws grade1 tracks ~1.2 px at z15; sized up so the
# tracks hold up against the darker forest fill and the shortest tier (g45,
# 2.4 px dashes) stays visible on a phone in sunlight
WIDTH = width(1.6, 2.3, 3.1, 5.2)
# ... the halo is always ~2 px wider than the line, so the brown never sits
# directly on the green
CASING_WIDTH = width(3.4, 4.3, 5.3, 7.6)

OFFROAD_LAYERS: list[dict[str, Any]] = []
for kind, minzoom, class_condition in CLASS_SPLIT:
    class_filter = ['all', BASE_FILTER, class_condition]
    OFFROAD_LAYERS.append({
        # the carto halo: one thin white line under the whole way, so the dash
        # gaps read as "pale" instead of "background" and the brown pops
        'id': f'offroad-casing{kind}',
        'type': 'line',
        'source': OVERLAY_SOURCE,
        'source-layer': OVERLAY_SOURCE,
        'minzoom': minzoom,
        'filter': class_filter,
        'layout': {'line-cap': 'round', 'line-join': 'round'},
        'paint': {
            'line-color': CASING_COLOR,
            'line-width': CASING_WIDTH,
            'line-opacity': CASING_OPACITY * UNPAVED_DIM,
        },
    })
    for suffix, dash, _legend in TIERS:
        # the quality tiers and, right above them, the same tier in grey for
        # ways closed to motor traffic: the DASH still says how good the
        # surface is, the COLOUR says you may not drive it. A single
        # grey-dots layer would throw the quality away exactly where the
        # decisions are made (national-park tracks are mostly `private`).
        for restricted, color in ((False, BROWN_COLOR),
                                  (True, RESTRICTED_COLOR)):
            layer = dict(TIER_STYLE)
            layer['id'] = (f'offroad-restricted-{suffix}{kind}' if restricted
                           else f'offroad-{suffix}{kind}')
            layer['minzoom'] = minzoom
            layer['filter'] = ['all', class_filter,
                               IS_RESTRICTED if restricted else NOT_RESTRICTED,
                               TIER_CONDITIONS[suffix]]
            # round caps only for the dots; dashes keep crisp butt ends like carto
            layer['layout'] = {
                'line-cap': 'round' if dash and dash[0] < 1 else 'butt'}
            layer['paint'] = {'line-color': color, 'line-width': WIDTH,
                              'line-opacity': (0.85 if restricted else 1.0)
                              * UNPAVED_DIM}
            if dash:
                layer['paint']['line-dasharray'] = dash
            OFFROAD_LAYERS.append(layer)

# --- overview band (view z11 only) ------------------------------------------
# The tier system needs ~1.5 px of line to be legible; below that the dashes
# collapse into a dotted web and the map reads as noise instead of a network
# (this is the zoom the user flagged as "9.5 to 11"). So for the single zoom
# class where the overlay first appears the network is drawn as one narrow,
# dim, SOLID line - "this is where the roads are", no quality claim yet - and
# the dash tiers take over at view z12, where the widths separate cleanly.
OVERVIEW_MINZOOM = 10      # tile-based gate: tile z10 == view z11
# the native renderer compares `maxzoom` against the VIEW zoom while `minzoom`
# follows the tile zoom (measured - with maxzoom 10 the layer vanished
# completely), so 11 is what keeps it to view z11 only
OVERVIEW_MAXZOOM = 11
OVERVIEW_WIDTH = 1.25
OVERVIEW_COLOR = BROWN_COLOR
OVERVIEW_OPACITY = 0.5 * UNPAVED_DIM
OVERVIEW_RESTRICTED_COLOR = '#6b6b6b'
OVERVIEW_RESTRICTED_OPACITY = 0.4 * UNPAVED_DIM

OVERVIEW_LAYERS: list[dict[str, Any]] = []
for restricted, color, opacity in (
        (False, OVERVIEW_COLOR, OVERVIEW_OPACITY),
        (True, OVERVIEW_RESTRICTED_COLOR, OVERVIEW_RESTRICTED_OPACITY)):
    OVERVIEW_LAYERS.append({
        'id': ('offroad-overview-restricted' if restricted
               else 'offroad-overview'),
        'type': 'line',
        'source': OVERLAY_SOURCE,
        'source-layer': OVERLAY_SOURCE,
        'minzoom': OVERVIEW_MINZOOM,
        'maxzoom': OVERVIEW_MAXZOOM,
        # trails stay out: at this scale a national park is a web of park
        # paths and the point of the band is the road network
        'filter': ['all', BASE_FILTER, ['none', IS_TRAIL],
                   IS_RESTRICTED if restricted else NOT_RESTRICTED],
        'layout': {'line-cap': 'round', 'line-join': 'round'},
        'paint': {
            'line-color': color,
            'line-width': OVERVIEW_WIDTH,
            'line-opacity': opacity,
        },
    })

# Paved ways closed to motor traffic (highway=pedestrian): solid light line -
# "this is a road, but you may not drive it". Drawn above the tracks.
PAVED_CASING_COLOR = '#7d7d7d'
PAVED_FILL_COLOR = '#ffffff'
PAVED_LAYERS: list[dict[str, Any]] = [
    {
        'id': 'offroad-paved-casing',
        'type': 'line',
        'source': OVERLAY_SOURCE,
        'source-layer': PAVED_SOURCE_LAYER,
        'minzoom': 11,
        'filter': ['all', LINE_GEOMETRY, NOT_TUNNEL],
        'layout': {'line-cap': 'round', 'line-join': 'round'},
        'paint': {
            'line-color': PAVED_CASING_COLOR,
            'line-opacity': 0.55,
            'line-width': width(2.8, 3.8, 5.0, 7.6),
        },
    },
    {
        'id': 'offroad-paved',
        'type': 'line',
        'source': OVERLAY_SOURCE,
        'source-layer': PAVED_SOURCE_LAYER,
        'minzoom': 11,
        'filter': ['all', LINE_GEOMETRY, NOT_TUNNEL],
        'layout': {'line-cap': 'round', 'line-join': 'round'},
        'paint': {
            'line-color': PAVED_FILL_COLOR,
            'line-width': width(1.6, 2.4, 3.2, 5.2),
        },
    },
]

# --------------------------------------------------------------------------
# relief - the "semi-topographic" half of the map
# --------------------------------------------------------------------------
# SRTM-derived relief from make tilegl-generate-elevation: a hillshade
# raster under the lines, contour lines above the landcover fills. Both go
# *below* water and roads: a contour must not cut through a lake fill or a
# road casing, and the tracks have to stay the strongest line on the map.
#
# terrain lines are a warm pale GREY, not brown - brown sat right next to the
# tracks' #8a4a00 and the two read as the same feature at a glance. Warm on
# purpose so the lines do not collide with the blue-grey administrative
# boundaries; index contours one step darker, labels darker still.
CONTOUR_MINOR_COLOR = '#9c9c98'
CONTOUR_INDEX_COLOR = '#73736f'
CONTOUR_LABEL_COLOR = '#63635d'
# the hillshade tiles are RGBA: their alpha carries the shading (flat ground is
# fully transparent, slopes get colour), so this opacity only trims the whole
# texture - it keeps the relief from beating the tracks. The relief is context
# for the tracks, not the subject.
#
# These stops were re-tuned when the alpha ramp started reaching the tiles: the
# packed MBTiles used to carry a binary 0/255 alpha (see the RESAMPLING note in
# generate-elevation-mbtiles.sh), which painted every slope at the full opacity
# as a flat patch - 0.3 read as a mottled grey mass in the Tatra, so it was
# lowered. With a real gradient the same 0.3 is faint, hence the ~1.5x lift;
# measured on the Tatra at z9/z14/z16, still well under the old effective
# strength and now smooth instead of blocky.
HILLSHADE_OPACITY = 0.45

HILLSHADE_LAYER: dict[str, Any] = {
    'id': 'hillshade',
    'type': 'raster',
    'source': HILLSHADE_SOURCE,
    # from z5: at country scale a semi-topographic map has almost nothing to
    # show except water, land and the mountains - the shading is what makes
    # the Carpathians/Alps read instead of a flat beige blob
    'minzoom': 5,
    # fade the shading in with zoom: at low zoom the z13 raster is overzoomed
    # many times over and mountain cells turn into dark blobs - strongest where
    # there is the most to look at (z13+). Above z13 the renderer magnifies the
    # tiles with linear filtering (its default), so the smoothness at z14+ is
    # decided by the tiles: a soft 8-bit alpha ramp (see the hillshade colour
    # ramp in tilegl/generate-elevation-mbtiles.sh), not by anything here.
    'paint': {'raster-opacity': {
        'base': 1, 'stops': [[5, 0.09], [10, 0.15], [13, 0.30],
                             [16, HILLSHADE_OPACITY]]}},
}


def contour_layers() -> list[dict[str, Any]]:
    """Minor + index contour lines and the index line labels."""
    is_line = ['==', '$type', 'LineString']
    return [
        {
            # 20 m lines are 2-3 px apart on a 30 deg slope at z14: they are
            # the finest texture the map can carry, so they start one zoom
            # class later than the 100 m index lines (tile z13 = view z14)
            'id': 'contour-minor',
            'type': 'line',
            'source': CONTOUR_SOURCE,
            'source-layer': 'contour',
            'minzoom': 13,
            'filter': ['all', is_line, ['==', 'kind', 'minor']],
            'layout': {'line-cap': 'round', 'line-join': 'round'},
            'paint': {
                'line-color': CONTOUR_MINOR_COLOR,
                'line-width': width(0.35, 0.45, 0.7, 1.0),
                'line-opacity': 0.22,
            },
        },
        {
            'id': 'contour-index',
            'type': 'line',
            'source': CONTOUR_SOURCE,
            'source-layer': 'contour',
            'minzoom': 10,
            'filter': ['all', is_line, ['==', 'kind', 'index']],
            'layout': {'line-cap': 'round', 'line-join': 'round'},
            'paint': {
                'line-color': CONTOUR_INDEX_COLOR,
                'line-width': width(0.55, 0.75, 1.0, 1.4),
                # background texture - it must never read as a line you have
                # to decode; at z11/z12 the index set is the only one drawn
                'line-opacity': 0.32,
            },
        },
        {
            # elevation labels only on the index lines, like a paper topo map
            'id': 'contour-label',
            'type': 'symbol',
            'source': CONTOUR_SOURCE,
            'source-layer': 'contour',
            'minzoom': 13,
            'filter': ['all', is_line, ['==', 'kind', 'index']],
            'layout': {
                'symbol-placement': 'line',
                'symbol-spacing': 400,
                # `{elev} m` is the legacy token syntax this renderer wants
                # (same as osm-bright's `{name:latin}`), not an expression
                'text-field': '{elev} m',
                'text-font': ['Noto Sans Regular'],
                'text-size': {'base': 1, 'stops': [[13, 8], [16, 10]]},
                'text-padding': 4,
            },
            'paint': {
                'text-color': CONTOUR_LABEL_COLOR,
                'text-halo-color': 'rgba(255,255,255,0.8)',
                'text-halo-width': 1.2,
            },
        },
    ]


# --------------------------------------------------------------------------
# protected areas - the "significant places" of a topographic map
# --------------------------------------------------------------------------
# The OpenMapTiles `park` layer already carries these, with names, from z8
# (national_park) and z10 (nature_reserve) - no tileset work needed. A tinted
# area + a thin outline + a name: on an offroad map you need to know that the
# track ahead is inside a national park (strict access rules) or a reserve
# before you plan the day, the same reason openstreetmap-carto labels them.
PARK_FILL = '#2e8b57'
PARK_OUTLINE = '#4a8f5f'
PARK_LABEL = '#2f6b45'
RESERVE_FILL = '#4f9e74'
RESERVE_OUTLINE = '#6aa87f'
RESERVE_LABEL = '#47795e'


def _park_layer_set(class_name: str, *, minzoom: int, fill: str,
                    fill_opacity: float, outline: str, outline_opacity: float,
                    outline_width: list[list[float]], label_color: str,
                    label_minzoom: int, label_size: list[list[float]],
                    label_font: str) -> list[dict[str, Any]]:
    """Fill + outline + name label for one protected-area class."""
    shape_filter = ['all', ['==', '$type', 'Polygon'],
                    ['==', 'class', class_name]]
    return [
        {
            'id': f'park-{class_name}-fill',
            'type': 'fill',
            'source': BASE_SOURCE,
            'source-layer': 'park',
            'minzoom': minzoom,
            'filter': shape_filter,
            'paint': {'fill-color': fill, 'fill-opacity': fill_opacity},
        },
        {
            'id': f'park-{class_name}-outline',
            'type': 'line',
            'source': BASE_SOURCE,
            'source-layer': 'park',
            'minzoom': minzoom,
            'filter': shape_filter,
            'layout': {'line-cap': 'round', 'line-join': 'round'},
            'paint': {
                'line-color': outline,
                'line-opacity': outline_opacity,
                'line-width': {'base': 1.2, 'stops': outline_width},
            },
        },
        {
            'id': f'park-{class_name}-label',
            'type': 'symbol',
            'source': BASE_SOURCE,
            'source-layer': 'park',
            'minzoom': label_minzoom,
            'filter': ['all', ['==', 'class', class_name], ['has', 'name']],
            'layout': {
                'text-field': '{name}',
                'text-font': [label_font],
                'text-transform': 'uppercase',
                'text-size': {'base': 1.2, 'stops': label_size},
                'text-max-width': 8,
                'text-padding': 4,
            },
            'paint': {
                'text-color': label_color,
                'text-halo-color': 'rgba(255,255,255,0.85)',
                'text-halo-width': 1.4,
            },
        },
    ]


PARK_LAYERS: list[dict[str, Any]] = (
    _park_layer_set(
        'national_park', minzoom=8, fill=PARK_FILL, fill_opacity=0.10,
        outline=PARK_OUTLINE, outline_opacity=0.75,
        outline_width=[[8, 1.2], [12, 2.2]],
        label_color=PARK_LABEL, label_minzoom=9, label_size=[[9, 9], [14, 12]],
        label_font='Noto Sans Bold')
    + _park_layer_set(
        'nature_reserve', minzoom=10, fill=RESERVE_FILL, fill_opacity=0.06,
        outline=RESERVE_OUTLINE, outline_opacity=0.7,
        outline_width=[[10, 1.0], [14, 1.6]],
        label_color=RESERVE_LABEL, label_minzoom=11,
        label_size=[[11, 8], [15, 10]], label_font='Noto Sans Italic')
)

# --------------------------------------------------------------------------
# topographic POIs - peaks, huts, shelters, springs, viewpoints, caves
# --------------------------------------------------------------------------
# OpenMapTiles' `poi` layer carries the urban set and only from tile z14 (view
# z15); the things you plan an offroad day around come from our overlay tileset
# instead (`offroad_poi`, tile z11 == view z12). Text-only on purpose: the
# sprite has no icons for most of these classes, and a bold peak label with
# its elevation reads better than a wrong icon.
POI_TEXT_COLOR = '#4a3b2a'
POI_HUT_COLOR = '#4f5c45'
PEAK_FILTER = ['in', 'natural', 'peak', 'volcano', 'saddle']

POI_LAYERS: list[dict[str, Any]] = [
    {
        # a peak with an elevation: name over `2499 m`
        'id': 'offroad-poi-peak',
        'type': 'symbol',
        'source': OVERLAY_SOURCE,
        'source-layer': 'offroad_poi',
        'minzoom': 12,
        'filter': ['all', ['==', '$type', 'Point'], PEAK_FILTER,
                   ['has', 'name'], ['has', 'ele']],
        'layout': {
            'text-field': '{name}\n{ele} m',
            'text-font': ['Noto Sans Bold'],
            'text-transform': 'uppercase',
            'text-size': {'base': 1, 'stops': [[11, 8], [16, 11]]},
            'text-max-width': 6,
            'text-padding': 2,
        },
        'paint': {
            'text-color': POI_TEXT_COLOR,
            'text-halo-color': 'rgba(255,255,255,0.9)',
            'text-halo-width': 1.3,
        },
    },
    {
        'id': 'offroad-poi-peak-noele',
        'type': 'symbol',
        'source': OVERLAY_SOURCE,
        'source-layer': 'offroad_poi',
        'minzoom': 12,
        'filter': ['all', ['==', '$type', 'Point'], PEAK_FILTER,
                   ['has', 'name'], ['!has', 'ele']],
        'layout': {
            'text-field': '{name}',
            'text-font': ['Noto Sans Bold'],
            'text-transform': 'uppercase',
            'text-size': {'base': 1, 'stops': [[11, 8], [16, 11]]},
            'text-max-width': 6,
            'text-padding': 2,
        },
        'paint': {
            'text-color': POI_TEXT_COLOR,
            'text-halo-color': 'rgba(255,255,255,0.9)',
            'text-halo-width': 1.3,
        },
    },
    {
        # huts / shelters / campsites / springs / waterfalls / caves / viewpoints
        'id': 'offroad-poi',
        'type': 'symbol',
        'source': OVERLAY_SOURCE,
        'source-layer': 'offroad_poi',
        'minzoom': 13,
        'filter': ['all', ['==', '$type', 'Point'], ['has', 'name'],
                   ['none', PEAK_FILTER]],
        'layout': {
            'text-field': '{name}',
            'text-font': ['Noto Sans Italic'],
            'text-size': {'base': 1, 'stops': [[12, 8], [16, 10]]},
            'text-max-width': 8,
            'text-padding': 2,
        },
        'paint': {
            'text-color': POI_HUT_COLOR,
            'text-halo-color': 'rgba(255,255,255,0.85)',
            'text-halo-width': 1.2,
        },
    },
]


# --------------------------------------------------------------------------
# labels
# --------------------------------------------------------------------------
# Bright ships Noto Sans Regular at 12 px with a 1.2 px halo for village names
# and 1.2 for towns - fine on a desktop, gone on a phone in the sun.
PLACE_LAYERS = ('place-city', 'place-city-capital', 'place-town', 'place-village')
PLACE_FONT = ['Noto Sans Bold']
PLACE_HALO_WIDTH = 1.5
PLACE_SIZE_FACTOR = 1.15


def _scaled_size(size: Any, factor: float) -> Any:
    """Scale a legacy size object (or a plain number) by `factor`."""
    if isinstance(size, (int, float)):
        return round(size * factor, 2)
    if isinstance(size, dict) and 'stops' in size:
        scaled = dict(size)
        scaled['stops'] = [[zoom, round(value * factor, 2)]
                           for zoom, value in size['stops']]
        return scaled
    return size


def strengthen_place_labels(style: dict[str, Any]) -> None:
    """Bold place names, a wider halo and +15% type."""
    for layer in style['layers']:
        if layer['id'] not in PLACE_LAYERS:
            continue
        layout = layer.setdefault('layout', {})
        layout['text-font'] = PLACE_FONT
        if 'text-size' in layout:
            layout['text-size'] = _scaled_size(layout['text-size'],
                                               PLACE_SIZE_FACTOR)
        paint = layer.setdefault('paint', {})
        paint['text-halo-width'] = PLACE_HALO_WIDTH
    log.info('place labels: bold + %.1f px halo, text-size x%.2f on %s',
             PLACE_HALO_WIDTH, PLACE_SIZE_FACTOR, ', '.join(PLACE_LAYERS))


# Country scale (z0-5) is where Bright looks like blank paper: its country
# names are 17 px, and `place-state` has NO minzoom at all - at z4 the map
# shows a screenful of 10-14 px uppercase WYJEWODZTWO labels, which is the
# single biggest reason the low zooms looked broken next to osm-carto. Keep a
# small grey country name and small muted-purple region names from z7.
COUNTRY_LAYERS = ('place-country-1', 'place-country-2', 'place-country-3',
                  'place-country-other')
COUNTRY_SIZE_FACTOR = 0.85
COUNTRY_LABEL_COLOR = '#4a4a4a'
STATE_LABEL_COLOR = '#8d7d95'


def retune_low_zoom_labels(style: dict[str, Any]) -> None:
    """Shrink and recolour the country/state labels for the low zooms."""
    changed = 0
    for layer in style['layers']:
        if layer['id'] in COUNTRY_LAYERS:
            layout = layer.setdefault('layout', {})
            if 'text-size' in layout:
                layout['text-size'] = _scaled_size(layout['text-size'],
                                                   COUNTRY_SIZE_FACTOR)
            paint = layer.setdefault('paint', {})
            paint['text-color'] = COUNTRY_LABEL_COLOR
            paint['text-halo-width'] = 1.5
            changed += 1
        elif layer['id'] == 'place-state':
            # Bright draws it from z0 with a 10-14 px size ramp; a region name
            # belongs next to administrative borders, not over the sea at z3
            layer['minzoom'] = 7
            layout = layer.setdefault('layout', {})
            layout['text-size'] = {'base': 1.2, 'stops': [[7, 9], [15, 12]]}
            layer.setdefault('paint', {})['text-color'] = STATE_LABEL_COLOR
            changed += 1
    log.info('low-zoom labels: %d country/state layers retuned '
             '(country x%.2f, state from z7)', changed, COUNTRY_SIZE_FACTOR)


# --------------------------------------------------------------------------
# OSM Bright filter trims
# --------------------------------------------------------------------------
# OSM Bright paints a track inside its generic road layer as a WIDE WHITE line
# (2.5 px at z14) and every path as a grey dashed one. Under a dash pattern
# those show through the gaps and turn "dashed" into "solid white line with
# brown marks" - the exact mush this style has to avoid. So the overlay takes
# those ways over: Bright keeps what the overlay does not draw (paved
# minor/service roads, urban footways/cycleways/steps), everything unpaved or
# path-like is drawn only by the tiers above.
BRIGHT_FILTER_TWEAKS: dict[str, list[Any]] = {
    'highway-minor-casing': ['all', LINE_GEOMETRY, ['!=', 'brunnel', 'tunnel'],
                             ['in', 'class', 'minor', 'service'],
                             ['!=', 'surface', 'unpaved']],
    'highway-minor': ['all', LINE_GEOMETRY, ['!=', 'brunnel', 'tunnel'],
                      ['in', 'class', 'minor', 'service'],
                      ['!=', 'surface', 'unpaved']],
    'bridge-minor-casing': ['all', LINE_GEOMETRY, ['==', 'brunnel', 'bridge'],
                            ['in', 'class', 'minor', 'service'],
                            ['!=', 'surface', 'unpaved']],
    'bridge-minor': ['all', LINE_GEOMETRY, ['==', 'brunnel', 'bridge'],
                     ['in', 'class', 'minor', 'service'],
                     ['!=', 'surface', 'unpaved']],
    # countryside trails come from the overlay; urban footway/cycleway/steps stay
    'highway-path': ['all', LINE_GEOMETRY, ['!in', 'brunnel', 'bridge', 'tunnel'],
                     ['==', 'class', 'path'],
                     ['!in', 'subclass', 'steps', 'path', 'bridleway'],
                     ['!=', 'surface', 'unpaved']],
    'bridge-path-casing': ['all', LINE_GEOMETRY, ['==', 'brunnel', 'bridge'],
                           ['==', 'class', 'path'],
                           ['!in', 'subclass', 'path', 'bridleway']],
    'bridge-path': ['all', LINE_GEOMETRY, ['==', 'brunnel', 'bridge'],
                    ['==', 'class', 'path'],
                    ['!in', 'subclass', 'steps', 'path', 'bridleway'],
                    ['!=', 'surface', 'unpaved']],
}


# --------------------------------------------------------------------------
# mechanics
# --------------------------------------------------------------------------
def _layer(style: dict[str, Any], layer_id: str) -> dict[str, Any] | None:
    return next((l for l in style['layers'] if l['id'] == layer_id), None)


def apply_tweaks(style: dict[str, Any]) -> int:
    """Force-set BASE_TWEAKS paint and FILTER_TWEAKS filters on the base
    layers; returns the number of properties/filters changed.

    A paint value of None removes the property (used to turn Bright's dashed
    administrative boundary into a solid line).
    """
    count = 0
    for layer_id, properties in BASE_TWEAKS.items():
        layer = _layer(style, layer_id)
        if layer is None:  # upstream renamed a layer - warn, do not fail
            log.warning('tweak target missing: %s', layer_id)
            continue
        paint = layer.setdefault('paint', {})
        for key, value in properties.items():
            if value is None:
                paint.pop(key, None)
            else:
                paint[key] = value
            count += 1
    for layer_id, properties in LAYOUT_TWEAKS.items():
        layer = _layer(style, layer_id)
        if layer is None:
            log.warning('layout tweak target missing: %s', layer_id)
            continue
        layer.setdefault('layout', {}).update(properties)
        count += len(properties)
    for layer_id, flt in FILTER_TWEAKS.items():
        layer = _layer(style, layer_id)
        if layer is None:
            log.warning('filter tweak target missing: %s', layer_id)
            continue
        layer['filter'] = flt
        count += 1
    for layer_id, flt in BRIGHT_FILTER_TWEAKS.items():
        layer = _layer(style, layer_id)
        if layer is None:
            log.warning('filter tweak target missing: %s', layer_id)
            continue
        layer['filter'] = flt
        count += 1
    return count


def insert_layer(style: dict[str, Any], layer: dict[str, Any],
                 before_id: str, fallback_to_symbols: bool = True) -> None:
    """Insert `layer` directly before the layer named `before_id`.

    When that anchor is gone (an upstream style rename), fall back to the
    first symbol layer - everything inserted here is a line or a fill and must
    stay below the labels.
    """
    ids = [l['id'] for l in style['layers']]
    if before_id in ids:
        index = ids.index(before_id)
    elif fallback_to_symbols:
        index = next((i for i, l in enumerate(style['layers'])
                      if l['type'] == 'symbol'), len(style['layers']))
    else:  # pragma: no cover
        raise SystemExit(f'insert anchor layer {before_id!r} not found')
    style['layers'][index:index] = [layer]


def relief_layers(style: dict[str, Any], data_dir: Path) -> list[dict[str, Any]]:
    """Register and return the relief layers that have their MBTiles present.

    tileserver-gl refuses to load a style whose source MBTiles is missing, so a
    fresh checkout without the SRTM build must still get a working style.
    """
    layers: list[dict[str, Any]] = []
    if (data_dir / HILLSHADE_MBTILES).is_file():
        style['sources'][HILLSHADE_SOURCE] = {
            'type': 'raster',
            'url': f'mbtiles://{{{HILLSHADE_SOURCE}}}',
            'tileSize': 256,
        }
        layers.append(HILLSHADE_LAYER)
    else:
        log.warning('%s is missing - no hillshade (make tilegl-generate-elevation)',
                    data_dir / HILLSHADE_MBTILES)
    if (data_dir / CONTOUR_MBTILES).is_file():
        style['sources'][CONTOUR_SOURCE] = {
            'type': 'vector',
            'url': f'mbtiles://{{{CONTOUR_SOURCE}}}',
        }
        layers.extend(contour_layers())
    else:
        log.warning('%s is missing - no contour lines (make tilegl-generate-elevation)',
                    data_dir / CONTOUR_MBTILES)
    return layers


def build_style(styles_dir: Path, data_dir: Path) -> dict[str, Any]:
    """Return the derived style JSON (OSM Bright + offroad rework)."""
    source = styles_dir / SOURCE_STYLE / 'style.json'
    if not source.is_file():
        raise SystemExit(f'{source} is missing - run make tilegl-assets first')

    style = json.loads(source.read_text(encoding='utf-8'))
    style['sources'][OVERLAY_SOURCE] = {
        'type': 'vector',
        'url': f'mbtiles://{{{OVERLAY_SOURCE}}}',
    }

    tweaked = apply_tweaks(style)

    # layer order, bottom to top: fills -> fields -> extra landcover ->
    # relief -> protected areas -> water/boundaries/roads (base) ->
    # overlay lines -> labels
    insert_layer(style, COUNTRY_CASING_LAYER, 'boundary-land-level-2')
    insert_layer(style, FARMLAND_LAYER, 'landcover-wood')
    insert_layer(style, WETLAND_LAYER, 'landcover-wood')
    for layer in LANDCOVER_LAYERS:
        insert_layer(style, layer, 'waterway_tunnel')
    relief = relief_layers(style, data_dir)
    for layer in relief:
        insert_layer(style, layer, 'waterway_tunnel')
    # parks sit above the relief but below every line: a tint over a hillside
    # must not hide a contour, and a boundary must not hide a track
    for layer in PARK_LAYERS:
        insert_layer(style, layer, 'waterway_tunnel')

    # tracks go above every basemap line, below the first label layer of the
    # base style (waterway-name - the relief labels are already under them);
    # the paved pedestrian roads are drawn last so they sit above the tracks
    for layer in OVERVIEW_LAYERS + OFFROAD_LAYERS + PAVED_LAYERS:
        insert_layer(style, layer, 'waterway-name')
    for layer in POI_LAYERS:
        insert_layer(style, layer, 'waterway-name')

    strengthen_place_labels(style)
    retune_low_zoom_labels(style)

    style['name'] = 'Offroad (semi-topographic, quality-tiered unpaved ways)'
    log.info('tweaked %d base properties, inserted %d landcover + %d overlay '
             '+ %d overview + %d park + %d poi layers + farmland, '
             '%d relief layers', tweaked, len(LANDCOVER_LAYERS),
             len(OFFROAD_LAYERS) + len(PAVED_LAYERS), len(OVERVIEW_LAYERS),
             len(PARK_LAYERS), len(POI_LAYERS), len(relief))
    return style


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument('--data-dir', default=DEFAULT_DATA_DIR,
                   help='tileserver-gl data dir (also $DATA_DIR/tilegl)')
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(message)s')
    args = parse_args(argv)
    data_dir = Path(args.data_dir)
    styles_dir = data_dir / 'styles'

    if not (data_dir / OVERLAY_MBTILES).is_file():
        log.warning('%s is missing - the offroad style will not render until '
                    'make tilegl-generate-offroad file=<pbf> has run',
                    data_dir / OVERLAY_MBTILES)

    style = build_style(styles_dir, data_dir)

    target_dir = styles_dir / TARGET_STYLE
    target_dir.mkdir(parents=True, exist_ok=True)
    for sprite in sorted((styles_dir / SOURCE_STYLE).glob('sprite*')):
        shutil.copy2(sprite, target_dir / sprite.name)

    target = target_dir / 'style.json'
    target.write_text(json.dumps(style, indent=2, ensure_ascii=False) + '\n',
                      encoding='utf-8')

    log.info('wrote %s (%d layers, %d offroad overlay layers)',
             target, len(style['layers']), len(OFFROAD_LAYERS) + 1)
    return 0


if __name__ == '__main__':
    sys.exit(main())
