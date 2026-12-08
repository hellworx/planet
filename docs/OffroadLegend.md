# Offroad Style Legend

What every symbol on the `offroad` basemap means, and why it is drawn that way.
This is the reader-facing legend for the semi-topographic map built by
`tilegl/build-offroad-style.py` (served as
`/styles/offroad/{z}/{x}/{y}.png` by tileserver-gl, shown in the demo app as
**Offroad**).

The map is made for planning offroad trips: **unpaved roads are the subject**,
everything else is context that tells you whether the day is possible —
terrain, water, protected areas, and relief.

Contents:

1. [How to read this legend](#1-how-to-read-this-legend)
2. [Paved roads](#2-paved-roads)
3. [Unpaved ways — the quality tiers](#3-unpaved-ways--the-quality-tiers)
4. [Terrain and land cover](#4-terrain-and-land-cover)
5. [Water](#5-water)
6. [Relief](#6-relief)
7. [Borders and protected areas](#7-borders-and-protected-areas)
8. [Topographic POIs](#8-topographic-pois)
9. [Labels and text](#9-labels-and-text)
10. [Deliberately not drawn](#10-deliberately-not-drawn)
11. [Where the values come from](#11-where-the-values-come-from)

---

## 1. How to read this legend

- **Zooms are view zooms**, the zoom number you see in the URL / the app.
  Vector tiles are fetched one zoom below the view (512 px tiles), so a layer
  whose style `minzoom` is `N` first appears at view zoom `N + 1`. Entries for
  the offroad-specific layers are exact; base-layer entries are marked `≈`
  because the tiles themselves also filter by zoom.
- **Hex codes are sRGB base colours.** Where a symbol has an opacity, the hex
  is the colour before compositing (e.g. a forest fill at 55 % opacity).
- **The canvas is paper** (`#f2efe9`): every line has to separate from it by
  value, not only by hue — the map is read in sunlight, on a phone.
- **Line widths** are screen pixels. The dash arrays are screen pixels too, so
  a dash pattern keeps its physical period at every zoom.

---

## 2. Paved roads

Motorised roads must stay clearly stronger than any track: you always need to
see where you can actually drive. OSM Bright's own road colours (`#fc8`, `#fea`,
`#fff`) are nearly the same value as the land, so the whole ramp was
re-saturated and every class got a dark warm casing.

| Symbol | What it is | From zoom |
|---|---|---|
| Red fill `#e8827a` over casing `#bf5a55` | **Motorway** (and motorway link) — the strongest line on the map | ≈ 6 |
| Orange fill `#f09a68` over casing `#c87a4c` | **Trunk** | ≈ 6 |
| Yellow-orange fill `#f6c66e` over casing `#c99a45` | **Primary** | ≈ 8 |
| Pale yellow fill `#f7e79a` over casing `#c2b25c` | **Secondary / tertiary** | ≈ 9–10 |
| White fill over warm-grey casing `#b7a695` | **Minor / residential / service / unclassified** — a white fill on a paper canvas needs the casing to be a line and not a rumour | ≈ 12–13 |
| Solid white line over grey casing `#7d7d7d` (55 % opacity) | **Paved street closed to motor traffic** (`highway=pedestrian`) — "this is a road, but you may not drive it". OpenMapTiles files these as a path class, so they come from the overlay instead of the basemap | z12 |
| Grey `#bbb` line, with perpendicular hatching above ~z15 | **Railway** (transit/service included) — context only | ≈ 14 |

Bridges keep the same ramp; on a bridge the casing is the visible part, so it
carries the colour. Tunnels are dashed/faint and drawn under everything else.

---

## 3. Unpaved ways — the quality tiers

This is the core of the map. Every track and unpaved road is **one thin brown
line** (`#8a4a00`) over a **white 40 % halo**, and the **dash pattern is its
quality** (the openstreetmap-carto idiom, in a darker brown so it holds against
the green). No solid casing underneath: a dark solid casing would fill the gaps
and make every tier look identical.

Every dashed tier is a **3:1 duty cycle — 75 % brown, 25 % white**. The tier is
carried by the **dash period**, not by how much white shows. (Earlier versions
used 50/50 and 15/85 arrays; at z12 that read as a field of white gaps with
brown specks.)

| Symbol (≈ pattern, not to scale) | Meaning | `tracktype` / tags behind it | From zoom |
|---|---|---|---|
| `━━━━━━━━` solid | **Good** — driveable at speed in a normal car | `tracktype=grade1`, or a gravel-ish surface (`compacted`, `gravel`, `fine_gravel`, `pebblestone`, …) | z12 |
| `━━━━━━━ ━━━━━━━` — 12 px period | **Grade 2** — firm surface, minor maintenance | `tracktype=grade2` | z12 |
| `━━━━━━ ━━━━━━` — 8 px period | **Unknown** — no quality information at all; treat as rough until you know better | no `tracktype`, no usable `surface` | z12 |
| `━━━━ ━━━━` — 5.3 px period | **Grade 3** — uneven, needs ground clearance | `tracktype=grade3` | z12 |
| `━━ ━━ ━━` — 3.2 px period | **Bad** — 4×4 / enduro territory, or likely to be impassable | `tracktype=grade4`/`grade5`, `surface=dirt/mud/sand/grass/ground`, or a bad `smoothness` | z12 |
| Any of the above in **grey** `#5f5f5f` | **Same quality, closed to motor traffic** (`access=private/no`, `motor_vehicle=private/no`, …). Very common for tracks inside national parks | as tagged | z12 |
| `━━━━━━━━` thin dim brown, no halo | **Overview line** — the whole network as one calm solid line, no quality claim yet: at ~1.5 px a dash pattern is not a signal, it is speckle | all tracks | z11 only |
| Same tiers, one zoom class later | **Trails** (`path`, `footway`, `bridleway`, `cycleway`, `steps`) — drawn with the identical tier system | as tagged | z14 |

**How the tier is chosen** (first match wins):

1. `tracktype` — the explicit, mapped statement of quality.
2. `smoothness` — a `smoothness` of `bad`/`very_bad`/`horrible`/`impassable`
   demotes the way, so a `grade2` track that is `very_bad` in reality lands in
   the 3.2 px tier.
3. `surface` — the fallback: `gravel`-family → good, `dirt`/`mud`/`sand`/
   `grass` → bad.

A few things worth knowing:

- **The whole unpaved family is dimmed 20 %** (`UNPAVED_DIM = 0.8`): brown line
  0.8 opacity, grey restricted 0.68, halo 0.4, overview 0.4/0.32. The tracks
  were too loud against the terrain fills and the relief; the *relative*
  hierarchy inside the family is unchanged.
- **Widths** (view z11/z13/z15/z19): line 1.6 / 2.3 / 3.1 / 5.2 px, halo
  3.4 / 4.3 / 5.3 / 7.6 px. Thin on purpose — this is a network, not a route.
- **Tracks are not drawn at all before view z11** — below that the overlay has
  nothing to say and a country-scale view should be about terrain.
- **Bridges are drawn, tunnels are not** (a buried track is not a plan).
- The unpaved data comes from a dedicated overlay tileset
  (`offroad.mbtiles`): `planet.mbtiles` only knows `surface=paved|unpaved` and
  keeps no `tracktype`/`smoothness`, so the tiers cannot be built from it.

---

## 4. Terrain and land cover

These fills are what make the map readable in sunlight: a forest must be
greener and darker than the field next to it, and a bog must be visible before
you drive into it.

| Symbol | What it is | From zoom |
|---|---|---|
| `#f2efe9` paper | **Base land / nothing mapped** | all |
| `#f5f1c6` pale yellow | **Farmland / fields** (`class=farmland`) — flat and open, the "you can cross this" colour | ≈ z9 |
| `#3f9426` at 55 % | **Forest / wood** — a real green, not Bright's 10 % hint; forest edges matter for navigation | ≈ z8 |
| `#dce9c6` light green | **Grassland / meadow / park** | ≈ z8 |
| `#c6d7a4` olive | **Scrub / rough grazing** — passable, but slow | ≈ z11 |
| `#e0d8cc` warm grey | **Rock, scree, bare ground** — Bright has no layer for this at all, which left the Tatras blank | ≈ z8 |
| `#b5d0c4` sage at 90 % | **Wetland / bog / marsh** — impassable more often than not. Sage, not blue: water is blue. OpenMapTiles drops most marsh polygons, so these come from the overlay | ≈ z10 |
| `#f4ecc4` sand | **Sand / beach / dune** | ≈ z8 |
| `hsla(30, 14 %, 86 %, 0.55)` warm grey | **Residential / urban fabric** — background texture only | ≈ z7 |
| `hsla(0, 55 %, 88 %, 0.35)` pink | **Commercial / retail areas** | ≈ z9 |
| `hsla(40, 45 %, 88 %, 0.45)` tan | **Industrial areas** | ≈ z9 |
| `#f2eae2` → `#dfdbd7` | **Buildings** — deliberately late and pale; a town must not out-shout a track | ≈ z15 |

---

## 5. Water

| Symbol | What it is | From zoom |
|---|---|---|
| `#7db1e4` (deep, z0) → `#8fbbe9` (working fill, z7) | **Sea, lakes, reservoirs** — the low zoom deepens towards openstreetmap-carto's blue so a country-scale view is a map, not blank paper | all |
| `#7faee6` | **Rivers, streams, canals, lake outlines** — a shade darker than the fill so a river stays visible crossing a lake | all |
| `#5f9fdd` text, italic | **Water names** (lakes, seas, rivers) | ≈ z8 |
| — | **The hatched `water-pattern` is hidden**: a diagonal hatch over the ocean turns country scale into a stripe texture | never |

---

## 6. Relief

Relief is the "semi-topographic" half: it tells you where the mountains are and
how steep the day will be, without taking over the map.

| Symbol | What it is | From zoom |
|---|---|---|
| Soft grey shading of slopes | **Hillshade** — SRTM-derived, alpha-coded so flat ground stays paper. Fades in with zoom: 0.06 (z5) → 0.10 (z10) → 0.20 (z13) → 0.30 (z16). It is context for the tracks, not the subject | ≈ z5 |
| `#73736f` line at 32 % — dark, every 5th line | **Index contour** (Poland: 100 m; planet build: 500 m) | z11 |
| `#9c9c98` line at 22 % — lighter, between index lines | **Minor contour** (Poland: 20 m). Warm pale grey, not brown: brown is the tracks' colour | z14 |
| `#63635d` small text on the line | **Elevation label** `2499 m` — only on index contours, like a paper topo map | z14 |

Contours are background texture: they must never read as lines you have to
decode, and they sit below water and roads so a contour cannot cut through a
lake or a road casing.

---

## 7. Borders and protected areas

On an unpaved-road map you must always know **which country you are in** and
**whether the track ahead is legal** — park tracks are usually closed to motor
vehicles (and then they are drawn in grey, see §3).

| Symbol | What it is | From zoom |
|---|---|---|
| Black `#000000` line (~3 px at z12) over a white 65 % glow (`boundary-country-casing`) | **Country border** — full opacity, the strongest boundary tier by a wide margin, with the glow so it separates from forest, water and hillshade | all |
| Muted mauve `#aca0ab` thin solid line | **Voivodeship / region border** (admin 3–4). Purple reads "administrative"; brown is reserved for ways | z4 |
| Faded grey dashed line (40 % opacity) | **Disputed border** — present, not shouting | all |
| `#2e8b57` tint at 10 % + `#4a8f5f` outline + **bold uppercase name** `#2f6b45` | **National park** — strict access rules, often a permit or a fee | area z9, name z10 |
| `#4f9e74` tint at 6 % + `#6aa87f` outline + *italic* name `#47795e` | **Nature reserve** — smaller protected areas, often the reason a track ends | area z11, name z12 |

Park fills sit above the relief but **below every line**, so a tint never hides
a contour and a boundary never hides a track.

---

## 8. Topographic POIs

OpenMapTiles' own POI layer is about shops and cafés, and only from tile z14 —
useless for trip planning. These come from the overlay tileset's `offroad_poi`
layer instead. Text-only on purpose: the sprite has no icons for most of these
classes, and a wrong icon is worse than a label.

| Symbol | What it is | From zoom |
|---|---|---|
| Bold uppercase `RYSY` over `2499 m` (`#4a3b2a`) | **Peak / saddle / volcano**, with its elevation where mapped | z13 |
| Bold uppercase `NAME`, no elevation | Same, when `ele` is not mapped | z13 |
| Small *italic* name (`#4f5c45`) | **Alpine hut, wilderness hut, campsite, shelter, viewpoint, spring, drinking water, waterfall, cave entrance** | z14 |

Peaks are held back to view z13 on purpose: at z12 the Tatra becomes a wall of
labels and the tracks disappear underneath them.

---

## 9. Labels and text

| Symbol | What it is | From zoom |
|---|---|---|
| `#4a4a4a`, 0.85 × Bright's size | **Country name** — small and grey at country scale, never the loudest thing on the map | all |
| `#8d7d95` muted purple | **Region / voivodeship name** — paired with the mauve border. Bright draws these from z0, which buried the low zooms in huge uppercase labels | z7 |
| Noto Sans **Bold**, 1.5 px halo, 1.15 × Bright | **City / town / village names** — bold with a wide halo is the single biggest readability win on a phone in sunlight | all (by class) |
| `#5f9fdd`, italic | **Water names** | ≈ z8 |
| Regular text with casing-matched halo | **Road names** — major roads on the line (≈ z13), minor roads and paths beside it (≈ z16+) | z13+ |
| Small `#63635d` text | **Contour elevation labels** | z14 |

Labels are placed above all lines; the offroad overlay intentionally sits
*below* the first label layer so a track never runs through a place name.

---

## 10. Deliberately not drawn

A map is also what it leaves out. Each of these was drawn, looked wrong, and
was removed:

- **Powiat / gmina borders** (admin 5–8). Bright paints every admin level with
  one grey dashed layer; on this map they were pure noise on top of the tracks.
- **The hatched ocean pattern** — see §5.
- **Trails before view z14.** In a town, half of the `path`/`footway` features
  are park paths; below z14 they are speckle, not information.
- **The quality tiers at view z11.** They need ~1.5 px of line to read; one
  zoom class lower they collapse into a dotted web. Hence the single overview
  line (§3).
- **Bright's generic track/path lines.** `highway-minor*` and `highway-path*`
  are filter-trimmed, because Bright draws a track as a wide white road and a
  path as a grey dashed line — both show through the dash gaps and flatten every
  tier into "solid white line with brown marks".
- **Buildings before z15** and **urban POIs** — a town is not an offroad
  destination.

---

## 11. Where the values come from

Everything in this legend is defined in
[`tilegl/build-offroad-style.py`](../tilegl/build-offroad-style.py):

| Knob | What it controls |
|---|---|
| `TIERS` | The five unpaved quality tiers and their dash arrays |
| `UNPAVED_DIM` | The 20 % dimming of the whole unpaved family |
| `BROWN_COLOR`, `RESTRICTED_COLOR`, `CASING_*` | Unpaved line, halo and grey restricted variants |
| `WIDTH`, `CASING_WIDTH` | Zoom-interpolated line and halo widths |
| `OVERVIEW_*` | The view-z11 overview band |
| `PARK_*`, `RESERVE_*`, `POI_*` | Protected areas and topographic POIs |
| `CONTOUR_*`, `HILLSHADE_*` | Relief |
| `LAND`, `FARMLAND`, `FOREST`, `SCRUB`, `WETLAND`, `ROCK`, `WATER_*` | Terrain and water |
| `ROAD_TWEAKS` | The paved road ramp |
| `BOUNDARY_TWEAKS`, `COUNTRY_CASING_LAYER` | Borders and the country glow |

To change a colour or a dash, edit the builder, then:

```bash
python3 tilegl/build-offroad-style.py --data-dir /nvme/planet/tileserver
docker compose restart tilegl
docker compose exec nginx sh -c "find /var/cache/nginx/styles -mindepth 2 -maxdepth 2 -exec rm -rf {} +; find /var/cache/nginx/shared -mindepth 1 -maxdepth 1 -exec rm -rf {} +"
```

Never hand-edit the generated `styles/offroad/style.json`. The structural and
data-side reference (tileset schema, style format, zoom-gating quirks) is
[`TileServerStyleReference.md`](TileServerStyleReference.md).
