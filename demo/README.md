# demo - Planet map app

Angular + MapLibre GL JS + Bootstrap demo UI for the tile servers and the
Nominatim geocoder of this repository's docker stack.

- **Map**: openstreetmap-carto tiles from the `tileosm` service, the raster
  tiles that `tileserver-gl` renders from its MapLibre GL styles (OSM Bright /
  Positron / Dark Matter / OSM Dark / OSM Light / OSM White / OSM Black /
  OSM Offroad - the last five are derived from OSM Bright; OSM White is the
  black-toner printable monochrome map and OSM Black its exact inversion; see
  the root README and [docs/OffroadLegend.md](../docs/OffroadLegend.md)), the
  official `tile.openstreetmap.org` service, or Esri ArcGIS World Imagery
  satellite tiles. All eleven potential basemaps are plain XYZ raster sources
  in one inline MapLibre style, so switching basemaps is a layer-visibility
  toggle and never reloads the map.
- **Capability-driven switcher**: the list above is the *potential* list; the
  switcher only offers what the deployment actually serves, resolved once at
  startup by `availableBasemaps()` in `map.ts` and rendered with `@for`:
  GL styles are filtered against tileserver-gl's `/tiles/gl/styles.json`, the
  renderd entry against a `HEAD /tiles/osm/1/0/0.png` probe (a deployment
  without the tileosm service answers `404`, hiding the entry); Esri and
  osm.org are always shown, because both are fetched by the browser and the
  probe cannot tell whether they work. If the probe cannot run at all (no
  `styles.json`) the full list is used. This is what lets one image serve a
  partial deployment (renderd only, a subset of the GL styles, or both)
  without a fork.
  Two consequences worth knowing when debugging a "missing" entry: a style
  absent from `tilegl/config.json` (or whose MBTiles failed to build)
  simply does not appear, and an empty switcher means `/tiles/gl/styles.json`
  answered with a non-array. The map opens on **`offroad`**; if a deployment
  does not serve that style the `basemap` signal falls back to the first
  available entry. The `<select>` keeps that value even though the option list
  resolves asynchronously: each `<option>` carries `[selected]`, which is
  applied as the option is created, and an `effect` re-asserts the value after
  later renders (`[value]` on the select alone is applied before the options
  exist and is silently dropped)
- **Satellite basemap**: `Esri · World Imagery + labels` is the one basemap
  whose *imagery* does not come from the stack - the browser fetches it
  straight from `server.arcgisonline.com` (CORS-enabled, so MapLibre can also
  use it as a WebGL texture and it renders on the globe). Consequences: the
  client needs internet access, Esri's terms/rate limits apply, imagery tiles
  are 256 px with no `@2x` variant, real coverage stops around z19-21 (deeper
  zooms answer with blank tiles, so the source `maxzoom` is the map's 19), and
  the router cache does not cover it. The endpoint sits in
  `BASEMAPS['esri-imagery']` in `map.ts` - a self-hosted mirror
  (`https://cdn.devgrid.net/esri/{z}/{x}/{y}`) was checked working and is a
  one-line swap.
- **Official OSM tiles**: `OpenStreetMap · osm.org (online)` is the OSM
  Foundation's own tile service (`https://tile.openstreetmap.org/{z}/{x}/{y}.png`),
  i.e. the reference openstreetmap-carto rendering - useful for judging the
  self-hosted styles against an independent one. Browser-direct and
  CORS-enabled (so it renders on the globe too), 256 px, z0-19, no `@2x`.
  Its [tile usage policy](https://operations.osmfoundation.org/policies/tiles/)
  forbids bulk download, so the endpoint is never routed through the caching
  router and must not be used for load tests; the tile server also answers
  non-browser clients (curl, a server-side proxy) with a placeholder image and
  an `x-blocked` header, and expects a `Referer` - both of which browsers
  provide. Entry: `BASEMAPS['osm-org']` in `map.ts`.
- **Attribution**: MapLibre's own attribution control (bottom-right, added by
  default) credits whichever sources are loaded, so it follows the switcher:
  `Map data © OpenStreetMap contributors` for renderd and osm.org,
  `© OpenMapTiles © OpenStreetMap contributors` for the GL styles, and for the
  satellite basemap both `Source: Esri` and the hybrid label layer's credit.
  The OSM tile usage policy requires that credit to stay visible - do not
  construct the map with `attributionControl: false`.
- **Hybrid labels**: over that imagery the demo draws a second, transparent
  raster layer - the self-hosted `hybrid` style from tileserver-gl (through the
  router, `@2x` on HiDPI). It carries country borders, voivodeship
  borders, country names, the capital, cities, towns, villages, water names
  (rivers from view z9) and mountain peaks/passes (`Rysy` / `2499 m`, landmark
  summits from view z9, the full set from view z12) in white with a dark halo,
  i.e. exactly what imagery cannot show. It is only
  visible while the satellite basemap is selected (`LABELLED_BASEMAP` in
  `map.ts`) and never over a map style that already has labels
- **3D globe at low zoom**: the style's projection is an expression -
  `vertical-perspective` (the sphere) up to z5, interpolated to `mercator`
  between z5 and z6, plain flat map from z6 on:

  ```js
  projection: {
    type: ['interpolate', ['linear'], ['zoom'], 5, 'vertical-perspective', 6, 'mercator'],
  }
  ```

  MapLibre reprojects the same Mercator tiles on the GPU, so the globe needs no
  extra tiles, no vector data and no server change - the tile/router stack
  is untouched. The planet floats on near-black space (`#05070d`): MapLibre's
  atmosphere shader draws the blue rim around the limb, and the space itself
  has to come from CSS on the map container - the canvas is transparent outside
  the globe and the style's `background` layer only paints the world plane,
  which the globe hides. The halo fades out as the map flattens
  (`atmosphere-blend` 1 below z6, 0 from z7). A `GlobeControl` button
  (top-right) toggles globe/mercator manually. Minimum zoom is 1 so the planet
  cannot shrink to a marble; panning past the world edge at high zoom is not
  repeated (`renderWorldCopies: false`) - the dark background shows instead
- **HiDPI**: at `devicePixelRatio >= 2` the tileserver-gl basemaps are
  requested as `@2x` tiles (`tileSize: 512`) instead of upscaled @1x, so
  they stay sharp on phones and retina screens (the renderd basemap has no
  @2x tileset and always loads @1x)
- **Bottom-left readout**: WGS84 position under the pointer
  (`lat° N, lon° E`, 5 decimals ≈ 1 m) and the current zoom level; it follows
  wheel zooms and clears when the pointer leaves the map
- **Left sidebar**: base map switcher, search box querying the local
  `nominatim` service, results list - clicking a result drops a marker and
  flies to it
- **Click the map to identify a point**: a blue dot marks the click and the
  sidebar shows what is there via Nominatim `/reverse` - coordinates, name,
  type badge, the structured address (road, town, county, postcode, country)
  and a link to the OSM object. The reverse `zoom` follows the map zoom
  (+4, clamped to 10-18), so a country-level click answers with a town and a
  street-level click with the building/POI. Clicks are debounced (300 ms) and
  cancelled (`switchMap`), panning never triggers a lookup (MapLibre
  `clickTolerance`), and "nothing mapped here" is shown as its own state.
  The `x` button clears the point; clicking a search result fills the same
  panel
- **Navbar**: brand "Planet", plus (below Bootstrap's `lg` breakpoint) a
  toggler for the sidebar, which becomes a slide-in drawer so the map uses
  the whole phone screen; the drawer closes on backdrop tap, its Close
  button, a basemap change or a search-result click

nginx serves the static built app only (see `nginx.conf`) - the stack's nginx
router serves it at `/` and routes `/tiles/osm/`, `/tiles/gl/` and
`/nominatim/` to their services on the compose network, so everything is
same-origin for the browser (no CORS). The app is just a static bundle, no
server code. The GL tiles come from the router's long-lived per-style caches
(365 days): the app does not bypass them, so a style/data rebuild needs the
documented cache flush (after which a browser reload shows the new tiles).

The tileserver-gl basemaps need `make tilegl-assets` + `make
tilegl-generate` on the host first; without them the switcher just shows
blank GL basemaps, the OSM basemap and the search keep working.

## Run

From the repository root (the app is part of the compose stack):

```bash
make build up          # or: docker compose build demo && docker compose up -d demo
open http://localhost:19080/
```

Host port is `DOCKER_HTTP_PORT` (the nginx router) in the root `.env`.

## Notes

- Angular 21 (scaffold: `npx @angular/cli@21 new demo`), bootstrap 5.3.8,
  bootstrap-icons 1.13.1, maplibre-gl 6.16.0. Angular 22 is not usable here -
  it requires Node > 22.12 (the dev host version).
- MapLibre needs two build-time workarounds:
  - its tile worker is an ES module that MapLibre normally finds next to its
    own bundle (`new URL('./maplibre-gl-worker.mjs', import.meta.url)`); after
    bundling that URL points next to `main-*.js` and 404s, which silently
    breaks every geojson source (no markers). The `assets` entry in
    `angular.json` copies the worker to `/maplibre/` and `map.ts` pins it with
    `setWorkerUrl()`
  - `nginx.conf` serves `*.mjs` as `text/javascript`; nginx's `mime.types` has
    no `.mjs` entry and a module worker sent as `application/octet-stream` is
    rejected by the browser
- `.npmrc` keeps `legacy-peer-deps=true`: npm 10.9's arborist crashes
  (`edgesOut` of null) resolving the vitest peer set of the Angular 21
  boilerplate. Remove it once the host npm fixes the bug.
- Rebuild after any change under `src/`: `docker compose build demo`
