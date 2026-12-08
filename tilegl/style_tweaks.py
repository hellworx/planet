"""Structural fixes shared by the osm-light and osm-dark style builders.

The two derived styles are OSM Bright recolours: the builders rewrite colours
through an explicit palette, but Bright's cartography itself has weaknesses
that cannot be fixed by choosing a different colour:

- every administrative boundary from admin_level 3 to 8 is painted by the
  single ``boundary-land-level-4`` layer, all of it with the same grey dashed
  line, so a country view becomes a mesh of small-unit borders. Powiat/gmina
  borders are dropped completely and the wojewodztwo line is thinned down so
  the country border stays the only strong admin line;
- city, town and village names are small and set in Noto Sans Regular with a
  1.2 px halo, which loses against the warm road network around them;
- ``highway=pedestrian`` roads (OpenMapTiles: ``class=path,
  subclass=pedestrian``) are drawn as thin dashed paths, so a paved street such
  as the Morskie Oko access road disappears - openstreetmap-carto draws it as a
  road, and so does :func:`add_pedestrian_roads`;
- the landing focus of a mobile basemap is the built-up area: the translucent
  residential/commercial/industrial overlays and the building fill ramp need
  to read a bit stronger.

So both builders call :func:`apply` after the palette has been mapped. Only
structure and emphasis change here, never hue: the colours are arguments, so
each style keeps its own curated palette as the single source of colour truth.

Nothing in here is OSM Bright-mapbox specific beyond the layer ids of the
generated osm-bright style, and a missing layer is a warning (not an error),
so a future Bright upgrade degrades instead of crashing.
"""

from __future__ import annotations

import logging
from typing import Any, Sequence

log = logging.getLogger(__name__)

BOUNDARY_MAJOR_LAYER = 'boundary-land-level-4'  # Bright's one admin-boundary layer
COUNTRY_LAYER = 'boundary-land-level-2'
WOOD_LAYER = 'landcover-wood'
PEDESTRIAN_INSERT_BEFORE = 'highway-minor'
PLACE_LAYERS = ('place-city', 'place-city-capital', 'place-town', 'place-village')

#: admin levels painted by the major (solid) layer: country-adjacent and
#: wojewodztwo-equivalent divisions (Polish admin_level 3 = regional, 4 = voivodeship)
MAJOR_LEVELS = (3, 4)


def _find(style: dict[str, Any], layer_id: str) -> dict[str, Any] | None:
    layer = next((l for l in style['layers'] if l['id'] == layer_id), None)
    if layer is None:
        log.warning('structural tweak target missing: %s', layer_id)
    return layer


def _level_filter(low: int, high: int) -> list[Any]:
    """Bright's admin-boundary filter narrowed to one admin_level range."""
    return ['all', ['>=', 'admin_level', low], ['<=', 'admin_level', high],
            ['!=', 'maritime', 1]]


def simplify_admin_boundaries(style: dict[str, Any], *, color: str,
                              width_stops: Sequence[Sequence[float]]) -> None:
    """Keep only the solid wojewodztwo tier, thin and calm.

    Bright's one dashed layer covering admin 3-8 becomes a solid line for
    admin 3-4 at reduced width - powiat/gmina borders (admin 5-8) are dropped
    completely, they were pure noise at every zoom. The country border
    (``boundary-land-level-2``) keeps Bright's placement but its width can be
    scaled down by :func:`weaken_country_border`; it stays the strongest
    administrative line on the map.
    """
    layer = _find(style, BOUNDARY_MAJOR_LAYER)
    if layer is None:
        return
    layer['filter'] = _level_filter(*MAJOR_LEVELS)
    paint = layer.setdefault('paint', {})
    paint['line-color'] = color
    paint.pop('line-dasharray', None)  # solid: the wojewodztwo tier
    paint['line-width'] = {'base': 1, 'stops': [list(stop) for stop in width_stops]}
    log.info('admin boundaries: %.0f%% of Bright\'s width, admin %d-%d only',
             100 * width_stops[-1][1] / 3.0, *MAJOR_LEVELS)


def strengthen_forests(style: dict[str, Any], *, opacity_stops: Sequence[Sequence[float]]) -> None:
    """Set ``landcover-wood`` opacity (Bright ships 0.1; a small lift only)."""
    layer = _find(style, WOOD_LAYER)
    if layer is None:
        return
    layer.setdefault('paint', {})['fill-opacity'] = {
        'base': 1,
        'stops': [list(stop) for stop in opacity_stops],
    }
    log.info('forests: %s fill-opacity -> %s', WOOD_LAYER, list(opacity_stops))


def weaken_country_border(style: dict[str, Any], *, width_factor: float) -> None:
    """Scale the country border width (Bright's line is too bold for the demo)."""
    layer = _find(style, COUNTRY_LAYER)
    if layer is None:
        return
    paint = layer.setdefault('paint', {})
    width = paint.get('line-width')
    if isinstance(width, dict) and isinstance(width.get('stops'), list):
        paint['line-width'] = {**width, 'stops': [
            [stop[0], round(stop[1] * width_factor, 2)] for stop in width['stops']]}
    elif isinstance(width, (int, float)):
        paint['line-width'] = round(width * width_factor, 2)
    log.info('country border: width x%.2f', width_factor)


def add_pedestrian_roads(style: dict[str, Any], *, fill_color: str,
                         casing_color: str) -> None:
    """Draw ``highway=pedestrian`` as a real road, like openstreetmap-carto does.

    OpenMapTiles classifies pedestrian streets as ``class=path,
    subclass=pedestrian``, so Bright's ``highway-minor`` filter never sees them
    and they fall through to the dashed 1.2 px ``highway-path`` layer - a road
    such as the Morskie Oko access road (``highway=pedestrian`` +
    ``surface=asphalt`` + ``motor_vehicle=private``) ends up invisible. This
    inserts a casing + white fill pair right under ``highway-minor`` with the
    same width ramp, so a pedestrian street reads as a road at z13-14.
    """
    layers = style['layers']
    index = next((i for i, l in enumerate(layers)
                  if l['id'] == PEDESTRIAN_INSERT_BEFORE), None)
    if index is None:
        log.warning('structural tweak target missing: %s', PEDESTRIAN_INSERT_BEFORE)
        return

    layer_filter = ['all', ['==', '$type', 'LineString'],
                    ['!=', 'brunnel', 'tunnel'],
                    ['==', 'class', 'path'],
                    ['in', 'subclass', 'pedestrian']]
    common = {
        'type': 'line',
        'source': 'openmaptiles',
        'source-layer': 'transportation',
        'filter': layer_filter,
        'layout': {'line-cap': 'round', 'line-join': 'round'},
    }
    casing = {
        **common,
        'id': 'highway-pedestrian-casing',
        'paint': {
            'line-color': casing_color,
            'line-opacity': {'stops': [[12, 0], [12.5, 1]]},
            'line-width': {'base': 1.2, 'stops': [[12, 0.8], [13, 1.6],
                                                  [14, 4], [20, 15]]},
        },
    }
    fill = {
        **common,
        'id': 'highway-pedestrian',
        'paint': {
            'line-color': fill_color,
            'line-width': {'base': 1.2, 'stops': [[13, 1.2], [14, 3],
                                                  [20, 12]]},
        },
    }
    layers[index:index] = [casing, fill]
    log.info('pedestrian roads: added %s + %s before %s', casing['id'],
             fill['id'], PEDESTRIAN_INSERT_BEFORE)


def _scaled_size(size: Any, factor: float) -> Any:
    """Scale a ``text-size`` value (scalar or legacy zoom stops)."""
    if isinstance(size, (int, float)):
        return round(size * factor)
    if isinstance(size, dict) and isinstance(size.get('stops'), list):
        stops = [[stop[0], round(stop[1] * factor)] for stop in size['stops']]
        return {**size, 'stops': stops}
    return size


def strengthen_place_labels(style: dict[str, Any], *, halo_width: float = 1.5,
                            size_factor: float = 1.15) -> None:
    """Bold city/town/village names, wider halo and slightly larger type."""
    for layer_id in PLACE_LAYERS:
        layer = _find(style, layer_id)
        if layer is None:
            continue
        layout = layer.setdefault('layout', {})
        layout['text-font'] = ['Noto Sans Bold']
        if 'text-size' in layout:
            layout['text-size'] = _scaled_size(layout['text-size'], size_factor)
        layer.setdefault('paint', {})['text-halo-width'] = halo_width
    log.info('place labels: bold + %.1f px halo, text-size x%.2f on %s',
             halo_width, size_factor, ', '.join(PLACE_LAYERS))


def apply(style: dict[str, Any], *, boundary_color: str,
          boundary_width_stops: Sequence[Sequence[float]],
          wood_opacity_stops: Sequence[Sequence[float]],
          pedestrian_fill: str, pedestrian_casing: str,
          country_width_factor: float = 1.0,
          place_halo_width: float = 1.5,
          place_size_factor: float = 1.15) -> None:
    """Apply every structural tweak in place (mutates ``style['layers']``)."""
    simplify_admin_boundaries(style, color=boundary_color,
                              width_stops=boundary_width_stops)
    weaken_country_border(style, width_factor=country_width_factor)
    strengthen_forests(style, opacity_stops=wood_opacity_stops)
    add_pedestrian_roads(style, fill_color=pedestrian_fill,
                         casing_color=pedestrian_casing)
    strengthen_place_labels(style, halo_width=place_halo_width,
                            size_factor=place_size_factor)
