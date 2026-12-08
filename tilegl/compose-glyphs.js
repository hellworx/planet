'use strict';

// Merge per-range glyph PBFs of several single-family glyph directories into
// one directory named after the MapLibre font stack - the space-joined family
// names, which is exactly what tileserver-gl looks up at
// /fonts/{fontstack}/{range}.pbf.
//
// usage: node compose-glyphs.js <glyphs dir> "<Stack Name>=<Family A>|<Family B>" ...
//
// Example: the positron / dark-matter styles ask for the stack
// "Metropolis Light Noto Sans Regular", so the glyphs of "Metropolis Light"
// and "Noto Sans Regular" are composited into that directory (Metropolis has
// the Latin glyphs, Noto fills in everything else).

const fs = require('fs');
const path = require('path');
const glyphCompose = require('@mapbox/glyph-pbf-composite');

const [, , outRoot, ...specs] = process.argv;
if (!outRoot || specs.length === 0) {
  console.error('usage: node compose-glyphs.js <glyphs dir> "<stack>=<family>|<family>" ...');
  process.exit(1);
}

for (const spec of specs) {
  const eq = spec.indexOf('=');
  const name = spec.slice(0, eq);
  const sources = spec.slice(eq + 1).split('|').map((family) => path.join(outRoot, family));
  const outDir = path.join(outRoot, name);

  const ranges = new Set();
  for (const dir of sources) {
    for (const file of fs.readdirSync(dir)) {
      if (file.endsWith('.pbf')) ranges.add(file);
    }
  }
  if (ranges.size === 0) {
    console.error(`no glyphs found in ${sources.join(', ')}`);
    process.exit(1);
  }

  fs.mkdirSync(outDir, { recursive: true });
  for (const range of ranges) {
    const parts = [];
    for (const dir of sources) {
      const file = path.join(dir, range);
      if (fs.existsSync(file)) parts.push(fs.readFileSync(file));
    }
    fs.writeFileSync(path.join(outDir, range), glyphCompose.combine(parts));
  }
  console.log('%s <- %s (%d ranges)', name, sources.map((d) => path.basename(d)).join(' + '), ranges.size);
}
