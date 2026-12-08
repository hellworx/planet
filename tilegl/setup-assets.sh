#!/usr/bin/env bash
# Download + prepare everything tileserver-gl needs besides the vector tiles:
# GL styles, sprites and glyphs (fonts). Run once from the repo root:
#
#   make tilegl-assets            # honours DATA_DIR from .env
#   make tilegl-assets ARGS=--force
#
# Layout produced under ${DATA_DIR}/tilegl (mounted as /data):
#   styles/osm-bright/{style.json,sprite*}    -> config style "basic"
#   styles/positron/{style.json,sprite*}      -> config style "positron"
#   styles/dark-matter/{style.json,sprite*}   -> config style "dark-matter"
#   fonts/<font stack>/<range>.pbf            -> served at /fonts/{fontstack}/{range}.pbf
#
# The stock openmaptiles styles point their source at api.maptiler.com (needs
# a key) and their glyphs at the MapTiler font API; the script rewrites both to
# the local MBTiles source and the local glyphs, and pulls the sprite files
# that the styles otherwise load from GitHub Pages.
set -euo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
DATA_DIR=${DATA_DIR:-/nvme/planet}
DEST=${DATA_DIR}/tilegl
CACHE=${DEST}/.cache

# pinned upstream versions (bump deliberately, then re-run with --force)
FONTS_TAG=v2.0
OSM_BRIGHT_TAG=v1.20
POSITRON_TAG=v1.9
DARK_MATTER_TAG=v1.9
NODE_IMAGE=${NODE_IMAGE:-node:20-alpine}

FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

# single-family glyph dirs taken from the fonts release, and the multi-family
# stacks the styles ask for (font stack = space-joined family names)
FONT_FAMILIES=(
    "Noto Sans Regular" "Noto Sans Bold" "Noto Sans Italic"
    "Metropolis Light" "Metropolis Light Italic" "Metropolis Medium Italic"
    "Metropolis Regular"
)
FONT_STACKS=(
    "Noto Sans Bold=Noto Sans Bold"
    "Noto Sans Italic=Noto Sans Italic"
    "Noto Sans Regular=Noto Sans Regular"
    "Metropolis Light Italic Noto Sans Italic=Metropolis Light Italic|Noto Sans Italic"
    "Metropolis Light Noto Sans Regular=Metropolis Light|Noto Sans Regular"
    "Metropolis Medium Italic Noto Sans Italic=Metropolis Medium Italic|Noto Sans Italic"
    "Metropolis Regular Noto Sans Regular=Metropolis Regular|Noto Sans Regular"
)

log() { echo "[assets] $*"; }
die() { echo "[assets] ERROR: $*" >&2; exit 1; }

# tileserver-gl refuses to start when any configured path is missing; sprites
# are pulled into styles/<name>/ (referenced as {styleJsonFolder}/sprite), but
# the sprites && files roots still have to exist
mkdir -p "${DEST}" "${CACHE}" "${DEST}/sprites" "${DEST}/files"

# --- glyphs (fonts) ---------------------------------------------------------
if [ "${FORCE}" = 1 ] || [ ! -d "${DEST}/fonts/Noto Sans Regular" ]; then
    ZIP=${CACHE}/fonts-${FONTS_TAG}.zip
    if [ ! -f "${ZIP}" ]; then
        log "downloading openmaptiles fonts ${FONTS_TAG} (74 MB)"
        curl -fsSL -o "${ZIP}.part" \
            "https://github.com/openmaptiles/fonts/releases/download/${FONTS_TAG}/v${FONTS_TAG#v}.zip"
        mv "${ZIP}.part" "${ZIP}"
    fi
    log "extracting glyphs into ${DEST}/fonts"
    rm -rf "${DEST}/fonts"
    mkdir -p "${DEST}/fonts"
    for family in "${FONT_FAMILIES[@]}"; do
        unzip -q -o "${ZIP}" "${family}/*" -d "${DEST}/fonts"
    done
else
    log "glyphs already present - skipping (use --force to redo)"
fi

# --- composited font stacks -------------------------------------------------
if [ "${FORCE}" = 1 ] || [ ! -d "${DEST}/fonts/Metropolis Light Noto Sans Regular" ]; then
    log "compositing font stacks (${NODE_IMAGE})"
    docker run --rm \
        -v "${DEST}/fonts:/fonts" \
        -v "${REPO_DIR}/tilegl/compose-glyphs.js:/compose-glyphs.js:ro" \
        -w /tmp "${NODE_IMAGE}" \
        sh -c 'cp /compose-glyphs.js /tmp/ && npm install --silent --no-audit --no-fund @mapbox/glyph-pbf-composite >/dev/null
               node /tmp/compose-glyphs.js /fonts "$@"' sh "${FONT_STACKS[@]}"
else
    log "composited font stacks already present - skipping"
fi

# --- styles + sprites -------------------------------------------------------
install_style() {
    local name=$1 repo=$2 tag=$3
    local dir=${DEST}/styles/${name}
    local sprite_url=https://openmaptiles.github.io/${repo}/sprite

    if [ "${FORCE}" = 0 ] && [ -f "${dir}/style.json" ]; then
        log "style ${name} already present - skipping"
        return
    fi

    log "downloading style ${repo} ${tag}"
    local tgz=${CACHE}/${repo}-${tag}.tar.gz
    if [ ! -f "${tgz}" ]; then
        curl -fsSL -o "${tgz}.part" "https://codeload.github.com/openmaptiles/${repo}/tar.gz/refs/tags/${tag}"
        mv "${tgz}.part" "${tgz}"
    fi

    rm -rf "${dir}"
    mkdir -p "${dir}"
    # archives are <repo>-<tag>/style.json - take just the style, not the icons
    tar xzf "${tgz}" -C "${dir}" --strip-components=1 --wildcards '*/style.json'

    # sprites: 1x/2x json+png, kept next to style.json so tileserver-gl serves
    # them locally instead of hitting openmaptiles.github.io at render time
    for suffix in "" "@2x"; do
        for ext in json png; do
            curl -fsSL -o "${dir}/sprite${suffix}.${ext}" "${sprite_url}${suffix}.${ext}"
        done
    done

    # point the style at the local data + local glyphs + local sprites
    python3 - "${dir}/style.json" <<'PY'
import json
import sys

path = sys.argv[1]
with open(path, encoding='utf-8') as fh:
    style = json.load(fh)

# the stock styles reference api.maptiler.com (source TileJSON + font API)
style['sources'] = {
    'openmaptiles': {'type': 'vector', 'url': 'mbtiles://{openmaptiles}'},
}
style['glyphs'] = '{fontstack}/{range}.pbf'
style['sprite'] = '{styleJsonFolder}/sprite'

with open(path, 'w', encoding='utf-8') as fh:
    json.dump(style, fh, indent=2, ensure_ascii=False)
    fh.write('\n')
PY
}

install_style osm-bright osm-bright-gl-style "${OSM_BRIGHT_TAG}"
install_style positron positron-gl-style "${POSITRON_TAG}"
install_style dark-matter dark-matter-gl-style "${DARK_MATTER_TAG}"

# --- derived styles ---------------------------------------------------------
# offroad, osm-dark, osm-light, osm-white, osm-black and hybrid are generated
# from osm-bright (overlay layers / recoloured palette), so they are rebuilt on
# every run - cheap, and always match their base
log "deriving the offroad style from osm-bright"
python3 "${REPO_DIR}/tilegl/build-offroad-style.py" --data-dir "${DEST}"

log "deriving the osm-dark style from osm-bright"
python3 "${REPO_DIR}/tilegl/build-osm-dark-style.py" --data-dir "${DEST}"

log "deriving the osm-light style from osm-bright"
python3 "${REPO_DIR}/tilegl/build-osm-light-style.py" --data-dir "${DEST}"

log "deriving the osm-white + osm-black styles from osm-bright"
python3 "${REPO_DIR}/tilegl/build-osm-mono-style.py" --data-dir "${DEST}"

log "deriving the hybrid label overlay from osm-bright"
python3 "${REPO_DIR}/tilegl/build-hybrid-style.py" --data-dir "${DEST}"

# --- summary ----------------------------------------------------------------
log "done - ${DEST}"
log "  styles: $(ls -d "${DEST}"/styles/*/ 2>/dev/null | wc -l | tr -d ' ') (served as basic/light/dark/osm-dark/osm-light/osm-white/osm-black/hybrid/offroad - see config.json)"
log "  font stacks: $(ls -d "${DEST}"/fonts/*/ 2>/dev/null | wc -l | tr -d ' ')"
log "  glyph size: $(du -sh "${DEST}/fonts" 2>/dev/null | cut -f1)"
if [ -f "${DEST}/planet.mbtiles" ]; then
    log "  vector tiles: $(du -h "${DEST}/planet.mbtiles" | cut -f1)"
else
    log "  vector tiles: MISSING - run 'make tilegl-generate file=<name>.pbf'"
fi
