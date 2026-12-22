import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  DEFAULT_BUFFER_FT, LOGS_URL, MAX_BUFFER_FT, MIN_BUFFER_FT, clampBuffer, collectSites, formatAlong,
  projectOnLine, publicSites, sitesNear, wellsChart,
} from '../../web/section-wells.js';
import { fromStatePlane, toStatePlane } from '../../web/stateplane.js';

// A straight east-west line 10,000 ft long in State Plane feet, and points placed by offsets from it.
const O = toStatePlane(-79.95, 32.85);
const at = (de, dn) => { const p = fromStatePlane(O.e + de, O.n + dn); return [p.lng, p.lat]; };
const LINE = [at(0, 0), at(10000, 0)];
const SRC = { citation: 'Doe, J., and Roe, R., 1998, Ground water near Summerville: USGS WRIR 98-1.',
  url: 'https://ngmdb.usgs.gov/Prodesc/proddesc_78.htm' };

function wells(features) {
  return { type: 'FeatureCollection', sources: { 'ngmdb:78': SRC }, features };
}
function well(id, lngLat, props = {}) {
  return { type: 'Feature', geometry: { type: 'Point', coordinates: lngLat },
    properties: { id, l: { B7: 'B-7' }[id.split('#')[1]] ?? id.split('#')[1], k: 'well', s: 'ngmdb:78', p: 3, q: '33.05, -80.12', ci: 1, r: 300, ...props } };
}

const EL = { v: '20 ft', ft: 20, p: 3, q: 'altitude 20 ft', c: 0.8, i: 0, m: 'llm', d: 'NGVD29',
  n88: { ft: 19.1, c: 0.6, i: 1, m: 'datum_conversion', cv: 'VERTCON', p: 3 } };
const LOGS = { sites: {
  'ngmdb:78#B7': { l: 'B-7', s: 'ngmdb:78',
    iv: [{ t: 0, b: 12, ref: 'land surface', u: 'Wando Formation', ds: 'sand, fine', p: 3, q: '0-12 sand', c: 0.8, i: 1 },
      { t: 40, b: 50, ref: 'land surface', ds: 'well screen', p: 4, q: 'screen 40-50', c: 0.8, i: 0 },
      { t: 5, b: -3, ref: 'elevation', p: 5, q: '5 to -3', c: 0.8, i: 0 }],
    tp: [{ u: 'Cooper Group', bd: 'top', dp: 30, ref: 'land surface', p: 3, q: 'top of Cooper at 30 ft', c: 0.8, i: 1 },
      { u: 'Wando Formation', bd: 'base', el: -2, d: 'NAVD88', n88: { ft: -2, c: 0.64, i: 1, cv: 'none' }, p: 3, q: 'base -2', c: 0.8, i: 0 },
      { u: 'Ashley', bd: 'top', el: -60, d: 'MSL', p: 6, q: 'Ashley -60', c: 0.8, i: 0 }],
    wl: [{ v: '12.5 ft below land surface', ft: 12.5, ref: 'land surface', rb: 'printed with the value', dt: 'May 3, 1990',
      p: 3, q: 'water level 12.5 ft', c: 0.8, i: 0, ri: 1 },
    { v: 'declined 5 ft', ft: null, ref: null, rb: 'a change in level, not a level', p: 2, q: 'declined 5 ft', c: 0.8, i: 0, ri: 1 }] },
} };

test('the default distance is 1,000 ft and user values are kept within limits', () => {
  assert.equal(DEFAULT_BUFFER_FT, 1000);
  assert.equal(clampBuffer('2500'), 2500);
  assert.equal(clampBuffer(1), MIN_BUFFER_FT);
  assert.equal(clampBuffer(1e9), MAX_BUFFER_FT);
  assert.equal(clampBuffer('abc'), DEFAULT_BUFFER_FT);
  assert.equal(clampBuffer('1,500'), 1500);
  assert.equal(LOGS_URL, 'data/sites/well-logs.json');
});

test('a point is projected perpendicular onto the line, in State Plane feet', () => {
  const left = projectOnLine(LINE, at(2500, 400));
  assert.ok(Math.abs(left.along - 2500) < 0.5, left.along);
  assert.ok(Math.abs(left.offset - 400) < 0.5, left.offset);
  assert.equal(left.side, 'left');
  const right = projectOnLine(LINE, at(7000, -150));
  assert.equal(right.side, 'right');
  assert.ok(Math.abs(right.offset - 150) < 0.5);
  assert.equal(projectOnLine(LINE, at(-300, 0)).beyond, true);    // before the start: no perpendicular foot
  assert.equal(projectOnLine(LINE, at(10300, 0)).beyond, true);
  // A bend: distance along counts the first segment, the nearest segment wins.
  const bent = [at(0, 0), at(5000, 0), at(5000, 5000)];
  const p = projectOnLine(bent, at(5200, 2000));
  assert.ok(Math.abs(p.along - 7000) < 0.5 && Math.abs(p.offset - 200) < 0.5, JSON.stringify(p));
  assert.equal(p.beyond, false);
});

test('sitesNear keeps sites within the distance, ordered along the line', () => {
  const sites = [{ id: 'a', lng: at(6000, 900)[0], lat: at(6000, 900)[1] },
    { id: 'b', lng: at(1000, -100)[0], lat: at(1000, -100)[1] },
    { id: 'c', lng: at(3000, 1200)[0], lat: at(3000, 1200)[1] },
    { id: 'd', lng: at(-200, 0)[0], lat: at(-200, 0)[1] }];
  assert.deepEqual(sitesNear(LINE, sites, 1000).map((s) => s.id), ['b', 'a']);
  assert.deepEqual(sitesNear(LINE, sites, 1500).map((s) => s.id), ['b', 'c', 'a']);
  assert.deepEqual(sitesNear(LINE, sites, 1000)[0].along > 999, true);
  assert.deepEqual(sitesNear([LINE[0]], sites, 1000), []);
});

test('publicSites turns wells and logs into columns in NAVD 88 feet, every item cited', () => {
  const [s] = publicSites(wells([well('ngmdb:78#B7', at(5000, 200), { el: EL, td: { v: '61 ft', ft: 61, p: 3, q: 'td 61', c: 0.8, i: 0 } })]), LOGS);
  assert.equal(s.label, 'B-7');
  assert.equal(s.source.ref, 'Doe and Roe, 1998');
  assert.equal(s.source.url, SRC.url);
  assert.equal(JSON.stringify({ ...s, id: null }).includes('ngmdb:78'), false);   // no raw record ids in what is shown
  assert.deepEqual(s.located, { inferred: true, radiusFt: 984, page: 3, quote: '33.05, -80.12', note: null });
  assert.equal(s.ground.ft, 19.1);
  assert.equal(s.ground.derived, true);                           // the stored NAVD 88 conversion, inferred
  assert.equal(s.bottom.ft, 19.1 - 61);
  const [sand, screen, elev] = s.intervals;
  assert.equal(sand.top, 19.1);
  assert.ok(Math.abs(sand.bottom - 7.1) < 1e-9);
  assert.equal(sand.derived, true);
  assert.equal(sand.inferred, true);
  assert.equal(sand.label, 'Wando Formation: sand, fine');
  assert.equal(sand.text, '0–12 ft below land surface');
  assert.equal(sand.page, 3);
  assert.equal(screen.screen, true);
  assert.equal(elev.top, null);                                   // elevations with no NAVD 88 value: listed, not drawn
  assert.match(elev.text, /elevation/);
  const [cooper, wando, ashley] = s.tops;
  assert.equal(cooper.label, 'Top of Cooper Group');
  assert.ok(Math.abs(cooper.ft - (19.1 - 30)) < 1e-9);
  assert.equal(cooper.derived, true);
  assert.equal(wando.label, 'Base of Wando Formation');
  assert.equal(wando.ft, -2);
  assert.equal(ashley.ft, null);
  assert.match(ashley.text, /MSL/);
  const [level, change] = s.water;
  assert.ok(Math.abs(level.ft - 6.6) < 1e-9);
  assert.equal(level.inferred, true);                            // its reference is inferred
  assert.equal(level.date, 'May 3, 1990');
  assert.equal(change.ft, null);
  assert.match(change.text, /change/);
});

test('a land surface kept as printed for want of a datum says so', () => {
  const el = { ...EL, d: null, n88: { ft: 20, c: 0.4, i: 1, m: 'datum_conversion', cv: 'none (datum not stated)', p: 3 } };
  const [s] = publicSites(wells([well('ngmdb:78#B7', at(5000, 200), { el })]), null);
  assert.equal(s.ground.ft, 20);
  assert.match(s.ground.text, /datum not stated, used as NAVD 88/);
  assert.equal(s.ground.inferred, true);
});

test('without a NAVD 88 land surface, depths are listed but not drawn', () => {
  const [s] = publicSites(wells([well('ngmdb:78#B7', at(5000, 200), { el: { ...EL, n88: undefined } })]), LOGS);
  assert.equal(s.ground.ft, null);
  assert.equal(s.intervals[0].top, null);
  assert.equal(s.tops[0].ft, null);
  assert.equal(s.tops[1].ft, -2);                                // a NAVD 88 elevation is still placed
  assert.equal(s.water[0].ft, null);
  const ngvdOnly = publicSites(wells([well('ngmdb:78#X1', at(1, 1), { el: { ...EL, n88: undefined, d: 'NAVD88' } })]), { sites: {} });
  assert.equal(ngvdOnly[0].ground.ft, 20);
  assert.equal(ngvdOnly[0].ground.derived, false);
});

test('a site without logs still appears with its location and total depth', () => {
  const [s] = publicSites(wells([well('ngmdb:78#Z9', at(10, 10), { ci: 0, r: null })]), null);
  assert.deepEqual(s.intervals, []);
  assert.equal(s.located.inferred, false);
  assert.equal(s.located.radiusFt, null);
});

test('collectSites adds sites from add-on providers and reports the ones that fail', async () => {
  const pub = [{ id: 'p1', lng: 0, lat: 0 }];
  const extra = () => [{ id: 'x1', lng: 1, lat: 1, source: { ref: 'boring log.csv' } }];
  const later = async ({ bufferFt }) => [{ id: `y${bufferFt}`, lng: 2, lat: 2 }];
  const bad = () => { throw new Error('nope'); };
  const { sites, errors } = await collectSites(pub, [extra, later, bad, 'not a function'], { coords: LINE, bufferFt: 500 });
  assert.deepEqual(sites.map((s) => s.id), ['p1', 'x1', 'y500']);
  assert.deepEqual(errors, ['nope']);
});

test('wellsChart places columns on the profile distance axis with NAVD 88 elevations', () => {
  const sites = publicSites(wells([well('ngmdb:78#B7', at(5000, 200), { el: EL, td: { ft: 61, p: 3 } }),
    well('ngmdb:78#Q1', at(8000, -100))]), LOGS);
  const near = sitesNear(LINE, sites, 1000);
  const ground = [{ d: 0, feet: 25 }, { d: 5000, feet: 19 }, { d: 10000, feet: null }];
  const c = wellsChart(near, { length: 10000, width: 262, height: 200, ground });
  assert.ok(c);
  // Same x axis as the profile (profile.js): 0..10,000 over the plot width.
  assert.equal(c.xTicks[0].label, '0');
  assert.equal(c.xTicks.at(-1).label, '10,000');
  const col = c.columns.find((x) => x.site.label === 'B-7');
  assert.ok(Math.abs(col.x - (c.plot.x + c.plot.w / 2)) < 0.5);
  assert.ok(col.top < col.bottom);                                // ground above the bottom (pixels grow down)
  assert.equal(col.intervals.length, 2);                          // the unconverted elevation interval is not drawn
  assert.equal(col.tops.length, 2);
  assert.equal(col.water.length, 1);
  assert.ok(c.y.lo <= 19.1 - 61 && c.y.hi >= 25);
  assert.ok(c.groundPath.startsWith('M'));
  // A site with nothing in NAVD 88 is marked on the axis, not given a column.
  assert.deepEqual(c.unplaced.map((u) => u.site.label), ['Q1']);
  assert.equal(wellsChart([], { length: 10000 }), null);
});

test('formatAlong states distance along and offset in State Plane feet', () => {
  assert.equal(formatAlong({ along: 2500.4, offset: 400.2, side: 'left' }), '2,500 ft along, 400 ft left of the line');
  assert.equal(formatAlong({ along: 0, offset: 0.2, side: 'right' }), '0 ft along, on the line');
});
