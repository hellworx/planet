import {
  AfterViewInit,
  Component,
  ElementRef,
  OnDestroy,
  effect,
  input,
  output,
  signal,
  viewChild,
} from '@angular/core';
import {
  GeoJSONSource,
  GlobeControl,
  Map as MlMap,
  MapMouseEvent,
  MapOptions,
  NavigationControl,
  setWorkerUrl,
} from 'maplibre-gl';
import { NominatimResult } from '../nominatim';

/*
 * MapLibre runs tile parsing in a web worker and locates it next to its own
 * module (`new URL('./maplibre-gl-worker.mjs', import.meta.url)`). After the
 * Angular/esbuild bundling `import.meta.url` is the bundle, so the default
 * lookup 404s and nginx answers with index.html - the worker then dies with a
 * MIME error and geojson sources (markers) never render. The worker file is
 * copied to /maplibre/ by the assets entry in angular.json.
 */
setWorkerUrl('/maplibre/maplibre-gl-worker.mjs');

/**
 * basemap id - 'osm' is the renderd stack, 'basic' ... 'offroad' are
 * tileserver-gl styles, 'osm-org' is the official osm.org tile service and
 * 'esri-imagery' is third-party satellite imagery
 */
export type BasemapId =
  | 'osm'
  | 'basic'
  | 'positron'
  | 'dark-matter'
  | 'light'
  | 'dark'
  | 'white'
  | 'black'
  | 'offroad'
  | 'osm-org'
  | 'esri-imagery';

/** a point picked on the map - WGS84 lon/lat plus the zoom it was picked at */
export interface MapPick {
  lon: number;
  lat: number;
  zoom: number;
}

/** one entry of the base-map switcher */
export interface BasemapOption {
  id: BasemapId;
  label: string;
  /**
   * what has to be running for the entry to work (see availableBasemaps);
   * 'online' is a third-party service the browser fetches directly
   */
  kind: 'renderd' | 'tileserver' | 'esri' | 'online';
}

/**
 * The switcher is capability-driven, not hardcoded: the same image runs on the
 * dev stack (renderd + nine GL styles) and on the planet stack (six GL styles,
 * no renderer at all). `availableBasemaps()` keeps only the entries this
 * deployment can actually render, so a deployment never shows a dead option
 * that would paint a blank canvas.
 */
const BASEMAP_OPTIONS: ReadonlyArray<BasemapOption> = [
  { id: 'osm', label: 'OpenStreetMap (renderd)', kind: 'renderd' },
  { id: 'basic', label: 'Tileserver GL · OSM Bright', kind: 'tileserver' },
  { id: 'positron', label: 'Tileserver GL · Positron', kind: 'tileserver' },
  { id: 'dark-matter', label: 'Tileserver GL · Dark Matter', kind: 'tileserver' },
  { id: 'light', label: 'Tileserver GL · OSM Light', kind: 'tileserver' },
  { id: 'dark', label: 'Tileserver GL · OSM Dark', kind: 'tileserver' },
  { id: 'white', label: 'Tileserver GL · OSM White', kind: 'tileserver' },
  { id: 'black', label: 'Tileserver GL · OSM Black', kind: 'tileserver' },
  { id: 'offroad', label: 'Tileserver GL · OSM Offroad', kind: 'tileserver' },
  // the reference carto style as served by the OSM Foundation - lets a reader
  // compare our own rendering against an independent one. Kept at the end of
  // the list on purpose: the switcher falls back to its first entry, and the
  // default basemap must stay one of ours.
  { id: 'osm-org', label: 'OpenStreetMap · osm.org (online)', kind: 'online' },
  { id: 'esri-imagery', label: 'Esri · World Imagery + labels', kind: 'esri' },
];

/**
 * Which basemaps this deployment serves:
 *
 *  - GL styles: the ids in tileserver-gl's `/styles.json`, so a style missing
 *    from this deployment's tileserver config disappears from the switcher;
 *  - renderd ('osm'): a HEAD probe of a z1 tile at /tiles/osm/ - a deployment
 *    without the tileosm service answers 404, which hides the entry;
 *  - Esri and osm.org: always (third party, fetched by the browser, no
 *    server-side dependency - so the probe cannot tell whether it works).
 *
 * Falls back to the full list when the probe cannot run at all, so a network
 * hiccup never empties the switcher.
 */
export async function availableBasemaps(): Promise<BasemapOption[]> {
  const head = (url: string): Promise<boolean> =>
    fetch(url, { method: 'HEAD' })
      .then((r) => r.ok)
      .catch(() => false);

  const [styles, renderd] = await Promise.all([
    fetch('/tiles/gl/styles.json')
      .then((r) => (r.ok ? r.json() : null))
      .then((list: Array<{ id?: string }> | null) =>
        Array.isArray(list) ? new Set(list.map((s) => s.id)) : null,
      )
      .catch(() => null),
    head('/tiles/osm/1/0/0.png'),
  ]);

  if (!styles) {
    return [...BASEMAP_OPTIONS];
  }
  return BASEMAP_OPTIONS.filter(
    (b) =>
      b.kind === 'esri' ||
      b.kind === 'online' ||
      (b.kind === 'renderd' && renderd) ||
      (b.kind === 'tileserver' && styles.has(b.id)),
  );
}

interface Basemap {
  url: string;
  attribution: string;
  /** tileserver-gl serves @{n}x variants of its raster tiles (renderd does not) */
  hidpi?: boolean;
}

/**
 * Space behind the globe. Near-black rather than pure black so the atmosphere
 * rim still has something to blend into, and deliberately the same for every
 * basemap - a planet should look like it floats in space whatever the map skin.
 */
const SPACE = '#05070d';

const OSM_ATTRIBUTION =
  'Map data © <a href="https://www.openstreetmap.org/">OpenStreetMap</a> contributors';
const GL_ATTRIBUTION =
  '© <a href="https://openmaptiles.org/">OpenMapTiles</a> © OpenStreetMap contributors';

/**
 * All self-hosted basemaps go through the stack's nginx router (see
 * nginx/nginx.conf): /tiles/osm/ -> tileosm, /tiles/gl/ -> tileserver-gl.
 * 'osm-org' and
 * 'esri-imagery' are the exceptions - the browser fetches them from the third
 * party directly.
 */
const BASEMAPS: Record<BasemapId, Basemap> = {
  osm: {
    url: '/tiles/osm/{z}/{x}/{y}.png',
    attribution: OSM_ATTRIBUTION,
  },
  basic: {
    url: '/tiles/gl/styles/basic/{z}/{x}/{y}.png',
    attribution: GL_ATTRIBUTION,
    hidpi: true,
  },
  // upstream Positron (dev stack only)
  positron: {
    url: '/tiles/gl/styles/positron/{z}/{x}/{y}.png',
    attribution: GL_ATTRIBUTION,
    hidpi: true,
  },
  // upstream Dark Matter (dev stack only)
  'dark-matter': {
    url: '/tiles/gl/styles/dark-matter/{z}/{x}/{y}.png',
    attribution: GL_ATTRIBUTION,
    hidpi: true,
  },
  // derived from OSM Bright: recoloured for a dark canvas
  dark: {
    url: '/tiles/gl/styles/dark/{z}/{x}/{y}.png',
    attribution: GL_ATTRIBUTION,
    hidpi: true,
  },
  // derived from OSM Bright: the light counterpart, higher contrast than Bright
  light: {
    url: '/tiles/gl/styles/light/{z}/{x}/{y}.png',
    attribution: GL_ATTRIBUTION,
    hidpi: true,
  },
  // derived from OSM Bright: monochrome, printable with black toner only
  white: {
    url: '/tiles/gl/styles/white/{z}/{x}/{y}.png',
    attribution: GL_ATTRIBUTION,
    hidpi: true,
  },
  // derived from OSM Bright: the exact inversion of white
  black: {
    url: '/tiles/gl/styles/black/{z}/{x}/{y}.png',
    attribution: GL_ATTRIBUTION,
    hidpi: true,
  },
  // derived from OSM Bright: tracks / unpaved roads / trails emphasised
  offroad: {
    url: '/tiles/gl/styles/offroad/{z}/{x}/{y}.png',
    attribution: GL_ATTRIBUTION,
    hidpi: true,
  },
  // The OSM Foundation's own tile service - the reference carto style, fetched
  // by the browser straight from osm.org, so the same map can be compared with
  // the self-hosted renderings side by side. Constraints that come with their
  // tile usage policy (operations.osmfoundation.org/policies/tiles):
  //   - browser requests only: the tile server answers non-browser clients
  //     (curl, a server-side proxy) with a placeholder image plus an
  //     `x-blocked` header, and expects a Referer, which browsers send;
  //   - never mirror it into /tiles/ or the nginx cache - bulk seeding
  //     of osm.org tiles is explicitly forbidden;
  //   - 256 px, no @2x variant, z0-19 (so no hidpi entry, and MAX_ZOOM fits);
  //   - fine for this demo and for evaluation, NOT for load tests or a public
  //     product - use a commercial provider or a self-hosted mirror then.
  'osm-org': {
    url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    attribution: OSM_ATTRIBUTION,
  },
  // third-party satellite imagery - the browser fetches it from Esri directly
  // (CORS-enabled, so it also works as a WebGL texture). 256 px tiles, no @2x
  // variant, and real coverage stops around z19-21 (z23 answers with blank
  // tiles) - so MAX_ZOOM fits it. The self-hosted HYBRID_ID overlay adds
  // borders and place names on top.
  'esri-imagery': {
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    attribution: 'Source: Esri, ArcGIS World Imagery',
  },
};

const BASEMAP_IDS = Object.keys(BASEMAPS) as BasemapId[];
const MAX_ZOOM = 19;
// below z1 the globe shrinks to a marble in a sea of background
const MIN_ZOOM = 1;
/** source/layer id of a basemap ("basemap-osm", "basemap-offroad", ...) */
const basemapId = (id: BasemapId): string => `basemap-${id}`;

/**
 * Transparent label overlay drawn on top of the satellite imagery: country and
 * voivodeship borders, capitals, cities, towns, villages and water names, in
 * white with a dark halo. tileserver-gl renders it from OSM data (the "hybrid"
 * style), so the labels are self-hosted and localised - unlike Esri's own
 * reference layer. It is only shown together with 'esri-imagery' (Google-style
 * hybrid mode) and never over a map style that already has labels.
 */
const HYBRID_ID = 'labels-hybrid';
const HYBRID_URL = '/tiles/gl/styles/hybrid/{z}/{x}/{y}.png';
const HYBRID_ATTRIBUTION =
  'Labels © <a href="https://openmaptiles.org/">OpenMapTiles</a> © OpenStreetMap contributors';
const LABELLED_BASEMAP: BasemapId = 'esri-imagery';

/**
 * Globe -> flat handoff. The whole point of the demo: a 3D sphere at world
 * zoom, morphing into plain Web Mercator as soon as curvature stops meaning
 * anything. MapLibre interpolates the projection per zoom, and the raster
 * tiles stay ordinary Mercator tiles - the reprojection happens on the GPU.
 */
const PROJECTION = [
  'interpolate',
  ['linear'],
  ['zoom'],
  5,
  'vertical-perspective',
  6,
  'mercator',
] as const;

/** ~1 m resolution is plenty for reading a position off the map */
const COORD_DECIMALS = 5;
const NO_POSITION = '–';
// Krakow - same default view as the renderer's Leaflet demo
const CENTER: [number, number] = [19.94, 50.06];
const ZOOM = 7;
const FLY_DURATION_MS = 500;
const FIT_MAX_ZOOM = 16;
const FIT_PADDING = 40;

const BACKGROUND_ID = 'background';
const SEARCH_MARKER_ID = 'search-marker';
const PICKED_ID = 'picked-point';

type GeoJsonData = Parameters<GeoJSONSource['setData']>[0];

const EMPTY_COLLECTION: GeoJsonData = { type: 'FeatureCollection', features: [] };

/** WGS84 lon/lat -> "52.22970° N, 21.01220° E" (shared with the sidebar panel) */
export function formatLonLat(lon: number, lat: number): string {
  const ns = lat >= 0 ? 'N' : 'S';
  const ew = lon >= 0 ? 'E' : 'W';
  return (
    `${Math.abs(lat).toFixed(COORD_DECIMALS)}° ${ns}, ` +
    `${Math.abs(lon).toFixed(COORD_DECIMALS)}° ${ew}`
  );
}

/** a world copy or a globe edge can hand back |lon| > 180 - wrap it */
function wrapLon(lon: number): number {
  return ((((lon + 180) % 360) + 360) % 360) - 180;
}

@Component({
  selector: 'app-map',
  templateUrl: './map.html',
  styleUrl: './map.scss',
})
export class MapComponent implements AfterViewInit, OnDestroy {
  private readonly host = viewChild.required<ElementRef<HTMLDivElement>>('mapElement');
  private map?: MlMap;
  /** which basemap layer is visible - driven by the sidebar switcher */
  private current?: BasemapId;
  /** last pointer position in pixels - lets a zoom update the coordinate readout */
  private lastPixel: [number, number] | null = null;

  /** which basemap is visible - driven by the sidebar switcher (default: offroad) */
  readonly basemap = input<BasemapId>('offroad');

  /** emitted on every map click and on a clicked search result */
  readonly pick = output<MapPick>();

  /** pointer position (WGS84 lon/lat) and zoom, shown in the corner readout */
  readonly pointer = signal<string>(NO_POSITION);
  readonly zoom = signal<string>(ZOOM.toFixed(1));

  constructor() {
    // the effect runs before ngAfterViewInit once - showBasemap is a no-op then
    effect(() => this.showBasemap(this.basemap()));
  }

  ngAfterViewInit(): void {
    // the map host element only exists once the view is initialised
    this.map = this.createMap();
    this.showBasemap(this.basemap());
  }

  ngOnDestroy(): void {
    this.map?.remove();
  }

  /** drop a marker on the result and fly to its bounding box */
  show(result: NominatimResult): void {
    const lon = Number(result.lon);
    const lat = Number(result.lat);
    if (!this.map || !Number.isFinite(lon) || !Number.isFinite(lat)) {
      return;
    }
    this.setSourceData(SEARCH_MARKER_ID, lon, lat);
    // a clicked search result is also "the selected point" - the sidebar then
    // describes it with the same reverse-geocoding panel
    this.select(lon, lat);

    const view = this.map;
    const [south, north, west, east] = (result.boundingbox ?? []).map(Number);
    if ([south, north, west, east].every(Number.isFinite) && south < north && west < east) {
      view.fitBounds(
        [
          [west, south],
          [east, north],
        ],
        {
          padding: FIT_PADDING,
          maxZoom: FIT_MAX_ZOOM,
          duration: FLY_DURATION_MS,
        },
      );
    } else {
      view.flyTo({ center: [lon, lat], zoom: 13, duration: FLY_DURATION_MS });
    }
  }

  /** remove the picked point (sidebar "clear" button) */
  clearPick(): void {
    this.pickedSource()?.setData(EMPTY_COLLECTION);
  }

  private createMap(): MlMap {
    const target = this.host().nativeElement;
    // tileserver-gl renders @2x tiles on demand - on HiDPI screens (phones,
    // retina laptops) request them instead of upscaling blurry @1x ones.
    // Decided once at startup; a window moved to another monitor is not worth
    // a resize listener.
    const retina = window.devicePixelRatio >= 2;

    const sources: Record<string, unknown> = {
      [SEARCH_MARKER_ID]: { type: 'geojson', data: EMPTY_COLLECTION },
      [PICKED_ID]: { type: 'geojson', data: EMPTY_COLLECTION },
    };
    // "space" behind the globe / past the world edge - without it the canvas
    // clears to transparent and the page background shines through
    const layers: Record<string, unknown>[] = [
      {
        id: BACKGROUND_ID,
        type: 'background',
        paint: { 'background-color': SPACE },
      },
    ];

    for (const id of BASEMAP_IDS) {
      const basemap = BASEMAPS[id];
      const hidpi = retina && basemap.hidpi === true;
      sources[basemapId(id)] = {
        type: 'raster',
        tiles: [hidpi ? basemap.url.replace('{y}.png', '{y}@2x.png') : basemap.url],
        // a @2x tile carries twice the pixels for the same ground area
        tileSize: hidpi ? 512 : 256,
        maxzoom: MAX_ZOOM,
        attribution: basemap.attribution,
      };
      layers.push({
        id: basemapId(id),
        type: 'raster',
        source: basemapId(id),
        layout: { visibility: id === this.basemap() ? 'visible' : 'none' },
      });
    }

    // the hybrid overlay does not exist without the imagery, so it is not a
    // basemap - one source, shown only when the satellite basemap is active
    sources[HYBRID_ID] = {
      type: 'raster',
      tiles: [retina ? HYBRID_URL.replace('{y}.png', '{y}@2x.png') : HYBRID_URL],
      tileSize: retina ? 512 : 256,
      maxzoom: MAX_ZOOM,
      attribution: HYBRID_ATTRIBUTION,
    };

    layers.push(
      // labels + borders over the imagery, above every basemap and below the
      // markers; hidden unless the satellite basemap is the visible one
      {
        id: HYBRID_ID,
        type: 'raster',
        source: HYBRID_ID,
        layout: {
          visibility: this.basemap() === LABELLED_BASEMAP ? 'visible' : 'none',
        },
      },
      {
        id: SEARCH_MARKER_ID,
        type: 'circle',
        source: SEARCH_MARKER_ID,
        paint: {
          'circle-radius': 8,
          'circle-color': 'rgba(214, 51, 108, 0.85)',
          'circle-stroke-color': '#ffffff',
          'circle-stroke-width': 2,
        },
      },
      {
        id: PICKED_ID,
        type: 'circle',
        source: PICKED_ID,
        paint: {
          'circle-radius': 7,
          'circle-color': 'rgba(13, 110, 253, 0.95)',
          'circle-stroke-color': '#ffffff',
          'circle-stroke-width': 2.5,
        },
      },
    );

    const style = {
      version: 8,
      name: 'planet demo (globe below z6)',
      sources,
      layers,
      projection: { type: PROJECTION as unknown as string },
      // The blue rim around the planet comes from MapLibre's atmosphere
      // shader; `atmosphere-blend` fades it out as the map flattens, otherwise
      // the ring would stay painted around a flat map. The sky colours are the
      // dark space behind it (the space backdrop itself is CSS, see map.scss -
      // the canvas is transparent outside the globe).
      sky: {
        'sky-color': '#01020a',
        'horizon-color': '#16283f',
        'fog-color': '#16283f',
        'sky-horizon-blend': 0.6,
        'horizon-fog-blend': 0.7,
        'fog-ground-blend': 0.5,
        'atmosphere-blend': ['interpolate', ['linear'], ['zoom'], 0, 1, 6, 1, 7, 0],
      },
      // maplibre-gl does not re-export the style-spec types, so the style is
      // assembled untyped and handed over as-is
    } as unknown as NonNullable<MapOptions['style']>;

    const map = new MlMap({
      container: target,
      style,
      center: CENTER,
      zoom: ZOOM,
      minZoom: MIN_ZOOM,
      maxZoom: MAX_ZOOM,
      // the globe replaces the "two worlds side by side" trick at low zoom
      renderWorldCopies: false,
    });

    map.addControl(new NavigationControl({ visualizePitch: true }), 'top-right');
    map.addControl(new GlobeControl(), 'top-right');

    // maplibre fires 'click' only when the pointer did not drag
    // (clickTolerance), so panning never triggers a reverse lookup
    map.on('click', (event: MapMouseEvent) => this.onClick(event));

    // keep the corner readout in sync with the pointer and the view
    map.on('mousemove', (event: MapMouseEvent) => {
      this.lastPixel = [event.point.x, event.point.y];
      this.showLngLat(event.lngLat.lng, event.lngLat.lat);
    });
    map.getCanvas().addEventListener('pointerleave', () => {
      this.lastPixel = null;
      this.pointer.set(NO_POSITION);
    });
    map.on('move', () => {
      const zoom = map.getZoom();
      const label = zoom.toFixed(1);
      if (this.zoom() !== label) {
        this.zoom.set(label);
      }
      // moving under a resting pointer changes the coordinate too
      if (this.lastPixel) {
        const lngLat = map.unproject(this.lastPixel);
        this.showLngLat(lngLat.lng, lngLat.lat);
      }
    });

    return map;
  }

  private onClick(event: MapMouseEvent): void {
    this.select(wrapLon(event.lngLat.lng), event.lngLat.lat);
  }

  /** move the picked point and tell the sidebar about it */
  private select(lon: number, lat: number): void {
    this.setSourceData(PICKED_ID, lon, lat);
    this.pick.emit({ lon, lat, zoom: this.map?.getZoom() ?? ZOOM });
  }

  private showBasemap(id: BasemapId): void {
    const map = this.map;
    if (!map || this.current === id) {
      return;
    }
    this.current = id;
    for (const key of BASEMAP_IDS) {
      // the layers only exist once the style has loaded
      if (map.getLayer(basemapId(key))) {
        map.setLayoutProperty(basemapId(key), 'visibility', key === id ? 'visible' : 'none');
      }
    }
    // the label overlay belongs to the satellite basemap only
    if (map.getLayer(HYBRID_ID)) {
      map.setLayoutProperty(HYBRID_ID, 'visibility',
        id === LABELLED_BASEMAP ? 'visible' : 'none');
    }
  }

  private pickedSource(): GeoJSONSource | undefined {
    return this.map?.getSource<GeoJSONSource>(PICKED_ID);
  }

  private setSourceData(sourceId: string, lon: number, lat: number): void {
    this.map?.getSource<GeoJSONSource>(sourceId)?.setData({
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          geometry: { type: 'Point', coordinates: [lon, lat] },
          properties: {},
        },
      ],
    });
  }

  /** WGS84 lon/lat -> coordinate readout */
  private showLngLat(lon: number, lat: number): void {
    if (!Number.isFinite(lon) || !Number.isFinite(lat)) {
      return;
    }
    const label = formatLonLat(wrapLon(lon), lat);
    if (this.pointer() !== label) {
      this.pointer.set(label);
    }
  }
}
