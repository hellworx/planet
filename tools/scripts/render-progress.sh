#!/usr/bin/env bash
# Live tile-cache warmup progress, per zoom, as metatiles.
#
# renderd renders 8x8-tile METATILES, one .meta file per metatile in the tile
# cache, and its stats file counts metatiles per zoom (ZoomRenderedNN). This
# script derives the expected metatile count for each zoom of the whole planet
# and prints done/expected + percent + elapsed-since-zoom-start, so progress
# inside a long zoom (where warmup_osm.py only logs on completion) is visible.
# For smaller extents (the default Poland bbox) "expected" is the planet
# count, so read the done column and the warmup_osm.py log for the real ETA.
#
#   ./tools/scripts/render-progress.sh          # from the repo root
#   TILEOSM=planet-tileosm ./tools/scripts/render-progress.sh
set -uo pipefail
TILEOSM=${TILEOSM:-planet-tileosm}
TILEDIR=${TILEDIR:-/var/cache/renderd/tiles/default}
STATS=${STATS:-/run/renderd/renderd.stats}

docker exec "$TILEOSM" sh -c '
TILEDIR='"$TILEDIR"'; STATS='"$STATS"'
[ -f "$STATS" ] || { echo "no $STATS - is renderd running?"; exit 1; }
printf "%-4s %-11s %-11s %-7s %s\n" zoom done expected pct bar
total_done=0; total_exp=0
for z in $(seq 0 12); do
  tiles=$((1 << z))                       # 2^z tiles per side
  metas=$(( (tiles + 7) / 8 ))            # metatiles per side (8x8 tiles)
  expected=$(( metas * metas ))
  done_now=$(find "$TILEDIR/$z" -name "*.meta" 2>/dev/null | wc -l)
  total_done=$((total_done + done_now)); total_exp=$((total_exp + expected))
  [ "$done_now" -gt "$expected" ] && done_now=$expected
  pct=$(( done_now * 100 / expected ))
  filled=$(( pct / 5 )); empty=$(( 20 - filled ))
  bar=$(printf "%${filled}s" "" | tr " " "#")$(printf "%${empty}s" "" | tr " " ".")
  printf "%-4s %-11s %-11s %-7s %s\n" "z$z" "$done_now" "$expected" "${pct}%" "$bar"
done
printf "%-4s %-11s %-11s %-7s\n" all "$total_done" "$total_exp" "$(( total_done * 100 / total_exp ))%"
echo
grep -E "^(Req[A-Za-z]*QueueLength|Req[A-Za-z]*Rendered|DirtyRendered)" "$STATS" | grep -vE "Time"
'
