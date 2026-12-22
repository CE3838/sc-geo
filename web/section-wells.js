// Wells and borings on a section line: sites within a user-set distance of
// the line, projected perpendicular onto it (distance along and offset, SC
// State Plane feet), and drawn as columns on the profile's distance axis with
// their logged or screened intervals, unit tops and water levels in NAVD 88
// feet. Pure (no DOM, no map, no network) so it can be tested with
// `node --test`; web/section-wells-ui.js draws it.
//
// Sites are in one plain form, so add-ons (the desktop app's own borings)
// can supply theirs through window.scGeo.sectionSites (see app.js):
//   { id, label, kind, lng, lat,
//     source: { ref, url },                       short citation and link
//     located: { inferred, radiusFt, page, quote, note },
//     ground, bottom: { ft, text, page, quote, locator, inferred, derived },
//     intervals: [{ top, bottom, text, label, screen, page, quote, locator, inferred, derived }],
//     tops:      [{ ft, text, label, page, quote, locator, inferred, derived }],
//     water:     [{ ft, text, date, page, quote, locator, inferred, derived }] }
// Elevations (ft, top, bottom) are NAVD 88 feet, or null when the data does
// not give one: such items are listed with their citation but not drawn.
// `derived` marks a value computed here (a depth below a converted land
// surface); `inferred` one inferred anywhere along the way. Nothing is
// interpolated between sites.
import { shortRef } from './card.js';
import { safeHttpsUrl } from './geology.js';
import { KIND_TEXT } from './hydro.js';
import { toStatePlane } from './stateplane.js';
import { niceTicks } from './water-chart.js';

export const LOGS_URL = 'data/sites/well-logs.json';
export const DEFAULT_BUFFER_FT = 1000;
export const MIN_BUFFER_FT = 50;
export const MAX_BUFFER_FT = 10560; // two miles
const FT_PER_M = 1 / 0.3048;
const FEET = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 });
const NUM = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 });

// A distance typed by the user ("1,500"), kept within MIN..MAX; the default when unreadable.
export function clampBuffer(value) {
  const n = Number(String(value ?? '').replace(/,/g, '').trim());
  if (!Number.isFinite(n) || n <= 0 || String(value ?? '').trim() === '') return DEFAULT_BUFFER_FT;
  return Math.min(MAX_BUFFER_FT, Math.max(MIN_BUFFER_FT, Math.round(n)));
}

// Perpendicular projection of [lng, lat] onto the line, in State Plane feet:
// { along, offset, side ('left' | 'right' of the line's direction), beyond }.
// `beyond` is true when the point lies past either end (no perpendicular foot).
export function projectOnLine(coords, [lng, lat]) {
  if (!coords || coords.length < 2) return null;
  const pl = coords.map(([x, y]) => toStatePlane(x, y));
  const p = toStatePlane(lng, lat);
  let best = null;
  let cum = 0;
  for (let i = 1; i < pl.length; i += 1) {
    const a = pl[i - 1];
    const b = pl[i];
    const dx = b.e - a.e;
    const dy = b.n - a.n;
    const len2 = dx * dx + dy * dy;
    const len = Math.sqrt(len2);
    const raw = len2 > 0 ? ((p.e - a.e) * dx + (p.n - a.n) * dy) / len2 : 0;
    const t = Math.min(1, Math.max(0, raw));
    const fx = a.e + t * dx;
    const fy = a.n + t * dy;
    const dist = Math.hypot(p.e - fx, p.n - fy);
    const cross = dx * (p.n - a.n) - dy * (p.e - a.e);
    const beyond = (i === 1 && raw < 0) || (i === pl.length - 1 && raw > 1);
    if (!best || dist < best.offset - 1e-9) {
      best = { along: cum + t * len, offset: dist, side: cross >= 0 ? 'left' : 'right', beyond };
    }
    cum += len;
  }
  return best;
}

// Sites within `bufferFt` of the line and not past its ends, with their
// projection, ordered by distance along the line.
export function sitesNear(coords, sites, bufferFt = DEFAULT_BUFFER_FT) {
  if (!coords || coords.length < 2) return [];
  const out = [];
  for (const site of sites ?? []) {
    if (!Number.isFinite(site?.lng) || !Number.isFinite(site?.lat)) continue;
    const pr = projectOnLine(coords, [site.lng, site.lat]);
    if (pr && !pr.beyond && pr.offset <= bufferFt) out.push({ ...site, ...pr });
  }
  return out.sort((a, b) => a.along - b.along);
}

export function formatAlong({ along, offset, side }) {
  const where = Math.round(offset) === 0 ? 'on the line' : `${FEET.format(offset)} ft ${side} of the line`;
  return `${FEET.format(along)} ft along, ${where}`;
}

// --- the public document wells (merge/wells.py) ----------------------------------

const ft = (x) => (typeof x === 'number' && Number.isFinite(x) ? x : null);
const span = (t, b) => {
  const a = t == null ? null : NUM.format(t);
  const z = b == null ? null : NUM.format(b);
  return a != null && z != null && a !== z ? `${a}–${z}` : (a ?? z ?? '');
};

function groundOf(el) {
  if (!el) return { ft: null, text: 'Land-surface elevation not printed', page: null, quote: null, inferred: false, derived: false };
  const n88 = ft(el.n88?.ft);
  const printed = typeof el.v === 'number' ? `${NUM.format(el.v)} ft` : (el.v ?? (ft(el.ft) != null ? `${NUM.format(el.ft)} ft` : ''));
  const asPrinted = `${printed} ${el.d ?? '(datum not printed)'}`.trim();
  if (n88 != null) {
    const kept = /datum not stated/i.test(el.n88.cv ?? '');
    return { ft: n88, text: kept ? `${asPrinted}; datum not stated, used as NAVD 88 (they differ by about a foot)`
      : `${asPrinted}; NAVD 88 ${NUM.format(n88)} ft (converted)`, page: el.p ?? null,
      quote: el.q ?? null, inferred: true, derived: true };
  }
  const navd = el.d === 'NAVD88' && ft(el.ft) != null;
  return { ft: navd ? el.ft : null, text: navd ? asPrinted : `${asPrinted}; no NAVD 88 value`, page: el.p ?? null,
    quote: el.q ?? null, inferred: Boolean(el.i), derived: false };
}

// Elevation of a depth below land surface, when the land surface is in NAVD 88.
const below = (ground, depth) => (ground.ft != null && ft(depth) != null ? ground.ft - depth : null);

function intervalOf(iv, ground) {
  const label = [iv.u, iv.ds].filter(Boolean).join(': ') || 'Interval';
  const screen = /\bscreen/i.test(iv.ds ?? '');
  const base = { label, screen, page: iv.p ?? null, quote: iv.q ?? null, inferred: Boolean(iv.i || iv.ri) };
  if (iv.ref === 'elevation') {
    const top = ft(iv.tn);
    const bottom = ft(iv.bn);
    return { ...base, top, bottom: top != null || bottom != null ? bottom : null,
      text: `${span(iv.t, iv.b)} ft elevation${top == null && bottom == null ? ' (no NAVD 88 value)' : ''}`,
      inferred: base.inferred || top != null || bottom != null, derived: false };
  }
  const top = below(ground, iv.t);
  const bottom = below(ground, iv.b);
  return { ...base, top, bottom, text: `${span(iv.t, iv.b)} ft below land surface`,
    derived: top != null || bottom != null, inferred: base.inferred || top != null || bottom != null };
}

function topOf(tp, ground) {
  const what = tp.u || tp.sf || 'unit';
  const label = `${tp.bd === 'base' ? 'Base' : 'Top'} of ${what}`;
  const base = { label, page: tp.p ?? null, quote: tp.q ?? null, inferred: Boolean(tp.i) };
  if (ft(tp.el) != null) {
    const n88 = ft(tp.n88?.ft) ?? (tp.d === 'NAVD88' ? tp.el : null);
    return { ...base, ft: n88, text: `${NUM.format(tp.el)} ft ${tp.d ?? '(datum not printed)'}`
      + `${n88 == null ? '; no NAVD 88 value' : (tp.d === 'NAVD88' ? '' : `; NAVD 88 ${NUM.format(n88)} ft (converted)`)}`,
    inferred: base.inferred || (tp.n88 ? Boolean(tp.n88.i) : false), derived: false };
  }
  const v = below(ground, tp.dp);
  return { ...base, ft: v, text: `${NUM.format(tp.dp)} ft below land surface`, derived: v != null,
    inferred: base.inferred || v != null };
}

function waterOf(wl, ground) {
  const base = { date: wl.dt ?? null, page: wl.p ?? null, quote: wl.q ?? null, inferred: Boolean(wl.i || wl.ri) };
  if (wl.ref === 'elevation') {
    const v = ft(wl.n88?.ft);
    return { ...base, ft: v, text: `${wl.v} (elevation${wl.d ? `, ${wl.d}` : ''}; reference inferred)`
      + `${v == null ? '; no NAVD 88 value' : (wl.d === 'NAVD88' ? '' : `; NAVD 88 ${NUM.format(v)} ft (converted)`)}`,
    derived: v != null && wl.d !== 'NAVD88' };
  }
  if (wl.ref === 'land surface') {
    const v = below(ground, wl.ft);
    return { ...base, ft: v, text: `${wl.v} (below land surface; reference inferred: ${wl.rb})`, derived: v != null };
  }
  return { ...base, ft: null, text: `${wl.v} (not drawn: ${wl.rb})`, derived: false };
}

// Columns from wells.geojson (`wells`) and well-logs.json (`logs`, may be null).
export function publicSites(wells, logs) {
  const sources = wells?.sources ?? {};
  return (wells?.features ?? []).filter((f) => f?.geometry?.type === 'Point').map((f) => {
    const p = f.properties ?? {};
    const log = logs?.sites?.[p.id] ?? {};
    const src = sources[p.s] ?? null;
    const ground = groundOf(p.el);
    const td = p.td && ft(p.td.ft) != null ? p.td : null;
    const bottom = td ? { ft: below(ground, td.ft), text: `Total depth ${NUM.format(td.ft)} ft`, page: td.p ?? null,
      quote: td.q ?? null, inferred: Boolean(td.i) || (ground.ft != null && ground.inferred), derived: ground.ft != null } : null;
    return {
      id: `public:${p.id}`,
      label: p.l ?? KIND_TEXT[p.k] ?? 'Site',
      kind: KIND_TEXT[p.k] ?? 'Site',
      lng: f.geometry.coordinates[0],
      lat: f.geometry.coordinates[1],
      source: { ref: src ? shortRef(src) : 'Source document', url: safeHttpsUrl(src?.url) },
      located: { inferred: Boolean(p.ci), radiusFt: ft(p.r) != null ? Math.round(p.r * FT_PER_M) : null,
        page: p.p ?? null, quote: p.q ?? null, note: p.mt ? 'located by well ID match' : null },
      ground,
      bottom,
      intervals: (log.iv ?? []).map((iv) => intervalOf(iv, ground)),
      tops: (log.tp ?? []).map((tp) => topOf(tp, ground)),
      water: (log.wl ?? []).map((wl) => waterOf(wl, ground)),
    };
  });
}

// The public sites plus those of add-on providers (functions ({ coords,
// bufferFt }) => sites or a Promise of them). A provider that throws is
// skipped and its message returned in `errors`.
export async function collectSites(publicList, providers, ctx) {
  const sites = [...(publicList ?? [])];
  const errors = [];
  for (const fn of providers ?? []) {
    if (typeof fn !== 'function') continue;
    try {
      const got = await fn(ctx);
      if (Array.isArray(got)) sites.push(...got.filter((s) => s && typeof s === 'object'));
    } catch (err) {
      errors.push(err?.message ?? String(err));
    }
  }
  return { sites, errors };
}

// --- chart geometry ----------------------------------------------------------------

const MARGIN = { l: 44, r: 18, t: 10, b: 30 };

// Pixel geometry for the columns of `near` (sitesNear output) on the same
// distance axis as the ground profile (profile.js: 0 to the line length,
// four nice ticks). `ground` is the profile's points ({d, feet}) when one has
// been fetched; it is drawn for reference and sets the vertical range too.
// null when no site has an elevation in NAVD 88 feet.
export function wellsChart(near, { length, width = 262, height = 200, ground = null, margin = MARGIN } = {}) {
  const placed = [];
  const unplaced = [];
  for (const site of near ?? []) {
    const vals = [site.ground?.ft, site.bottom?.ft, ...(site.intervals ?? []).flatMap((i) => [i.top, i.bottom]),
      ...(site.tops ?? []).map((t) => t.ft), ...(site.water ?? []).map((w) => w.ft)].filter((v) => ft(v) != null);
    (vals.length ? placed : unplaced).push({ site, vals });
  }
  if (!placed.length) return null;
  const groundVals = (ground ?? []).map((g) => g.feet).filter((v) => ft(v) != null);
  const all = [...placed.flatMap((p) => p.vals), ...groundVals];
  const plot = { x: margin.l, y: margin.t, w: width - margin.l - margin.r, h: height - margin.t - margin.b };
  const x = niceTicks(0, length || 1, 4);
  const y = niceTicks(Math.min(...all), Math.max(...all), 5);
  const px = (d) => plot.x + ((d - x.lo) / (x.hi - x.lo)) * plot.w;
  const py = (v) => plot.y + plot.h - ((v - y.lo) / (y.hi - y.lo)) * plot.h;
  const columns = placed.map(({ site, vals }) => {
    const top = py(Math.max(...vals));
    const bottom = py(Math.min(...vals));
    return {
      site, x: px(site.along), top, bottom,
      intervals: (site.intervals ?? []).filter((i) => ft(i.top) != null && ft(i.bottom) != null).map((i) => ({
        item: i, y: py(Math.max(i.top, i.bottom)), h: Math.max(1, Math.abs(py(i.top) - py(i.bottom))) })),
      tops: (site.tops ?? []).filter((t) => ft(t.ft) != null).map((t) => ({ item: t, y: py(t.ft) })),
      water: (site.water ?? []).filter((w) => ft(w.ft) != null).map((w) => ({ item: w, y: py(w.ft) })),
      ground: ft(site.ground?.ft) != null ? py(site.ground.ft) : null,
    };
  });
  let groundPath = '';
  if (ground) {
    let pen = false;
    for (const g of ground) {
      if (ft(g.feet) == null) { pen = false; continue; }
      groundPath += `${pen ? 'L' : (groundPath ? ' M' : 'M')}${px(g.d).toFixed(1)} ${py(g.feet).toFixed(1)}`;
      pen = true;
    }
  }
  return {
    width, height, plot, x, y, columns, groundPath,
    unplaced: unplaced.map(({ site }) => ({ site, x: px(site.along) })),
    xTicks: x.ticks.map((v) => ({ v, pos: px(v), label: v.toLocaleString('en-US') })),
    yTicks: y.ticks.map((v) => ({ v, pos: py(v), label: v.toLocaleString('en-US') })),
  };
}
