// Wells and borings on the section (web/section-wells.js holds the logic):
// a distance box, a chart of the columns on the profile's distance axis and
// a list with every value cited (short citation and page, never a record id).
// Data: the known wells the Hydro folder has already loaded and
// data/sites/well-logs.json, fetched once on first use from this site; no
// other requests. Add-ons add sites through `providers` (app.js passes
// window.scGeo.sectionSites). All text from the data is added as text nodes.
import { el, svg } from './dom.js';
import {
  DEFAULT_BUFFER_FT, LOGS_URL, MAX_BUFFER_FT, MIN_BUFFER_FT, clampBuffer, collectSites, formatAlong, publicSites,
  sitesNear, wellsChart,
} from './section-wells.js';

const WIDTH = 262;
const MAX_LISTED = 40;
const NOTE = 'Wells and borings of the documents within the distance, projected at right angles onto the line '
  + '(SC State Plane feet). Elevations in feet, NAVD 88; dashed: inferred or converted. Only what the documents '
  + 'hold is drawn: nothing is interpolated between sites. Provided as is, without warranty.';

let logsLoad = null;
function loadLogs() {
  logsLoad ??= fetch(LOGS_URL)
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
    .catch((err) => { console.warn('Well logs not available:', err.message); return null; });
  return logsLoad;
}

const inferredTag = () => el('span', { class: 'hydro-inferred', title: 'Inferred or converted, not read directly' }, 'inferred');

// "Doe and Roe, 1998, p. 3" linked to the source record; the quote as its tooltip.
function cite(site, item) {
  const where = item?.page != null ? `p. ${item.page}` : (item?.locator ? String(item.locator) : null);
  if (!where) return null;
  const text = `${site.source?.ref ?? 'Source'}, ${where}`;
  const attrs = item.quote ? { title: `“${item.quote}”` } : {};
  const url = site.source?.url;
  return el('span', { class: 'hydro-cite' }, ' (',
    url ? el('a', { href: url, target: '_blank', rel: 'noopener noreferrer', ...attrs }, text) : el('span', attrs, text), ')');
}

const drawn = (item) => ('ft' in item ? item.ft != null : item.top != null && item.bottom != null);

function line(site, label, item, extra = null) {
  const flag = item.inferred || item.derived;
  return el('li', {}, label ? `${label}: ` : '', item.text ?? '', extra, flag ? ' ' : '', flag ? inferredTag() : null,
    drawn(item) ? null : el('span', { class: 'card-muted' }, ' (not drawn)'), cite(site, item));
}

function siteEntry(site) {
  const loc = site.located ?? {};
  const locText = loc.inferred
    ? `placed ${loc.radiusFt != null ? `within about ${loc.radiusFt.toLocaleString('en-US')} ft` : '(precision unknown)'}`
    : 'exact coordinates';
  const items = [
    el('li', {}, `Location: ${locText}${loc.note ? `, ${loc.note}` : ''}`, loc.inferred ? ' ' : '',
      loc.inferred ? inferredTag() : null, cite(site, loc)),
    site.ground && line(site, 'Land surface', site.ground),
    site.bottom && line(site, null, site.bottom),
    ...(site.intervals ?? []).map((i) => line(site, i.screen ? 'Screen' : i.label, i)),
    ...(site.tops ?? []).map((t) => line(site, t.label, t)),
    ...(site.water ?? []).map((w) => line(site, 'Water level', w, w.date ? `, ${w.date}` : null)),
  ];
  const n = (site.intervals?.length ?? 0) + (site.tops?.length ?? 0) + (site.water?.length ?? 0);
  return el('li', { class: 'sw-site' }, el('details', {},
    el('summary', {}, el('strong', {}, site.label ?? 'Site'),
      el('span', { class: 'card-muted' }, ` ${site.kind ?? ''} · ${formatAlong(site)} · ${site.source?.ref ?? 'source'}`
        + `${n ? ` · ${n} value${n === 1 ? '' : 's'}` : ''}`)),
    el('ul', { class: 'sw-items' }, ...items)));
}

function chartNode(c, show) {
  const text = (x, y, s, anchor = 'middle', extra = {}) => svg('text', { x, y, 'text-anchor': anchor, class: 'pf-label', ...extra },
    document.createTextNode(s));
  const hover = (node, msg) => {
    node.append(svg('title', {}, document.createTextNode(msg)));
    for (const ev of ['mouseenter', 'click', 'focus']) node.addEventListener(ev, () => show(msg));
    node.setAttribute('tabindex', '0');
    return node;
  };
  const cls = (base, item) => `${base}${item.inferred || item.derived ? ' sw-inferred' : ''}`;
  const { plot } = c;
  return svg('svg', { width: c.width, height: c.height, viewBox: `0 0 ${c.width} ${c.height}`, role: 'img',
    'aria-label': 'Wells and borings along the line: elevation in feet NAVD 88 against distance along the line' },
  svg('rect', { x: plot.x, y: plot.y, width: plot.w, height: plot.h, class: 'pf-plot' }),
  ...c.yTicks.map((t) => svg('g', {},
    svg('line', { x1: plot.x, x2: plot.x + plot.w, y1: t.pos, y2: t.pos, class: 'pf-grid' }),
    text(plot.x - 4, t.pos + 3.5, t.label, 'end'))),
  ...c.xTicks.map((t) => text(t.pos, plot.y + plot.h + 12, t.label)),
  c.groundPath && svg('path', { d: c.groundPath, class: 'sw-ground' }),
  ...c.columns.flatMap((col) => {
    const s = col.site;
    const name = `${s.label} (${s.source?.ref ?? 'source'})`;
    return [
      hover(svg('rect', { x: col.x - 3, y: col.top, width: 6, height: Math.max(1, col.bottom - col.top), class: 'sw-col' }),
        `${name}: ${formatAlong(s)}`),
      ...col.intervals.map((i) => hover(svg('rect', { x: col.x - 3, y: i.y, width: 6, height: i.h,
        class: cls(i.item.screen ? 'sw-screen' : 'sw-iv', i.item) }), `${name}: ${i.item.label}, ${i.item.text}`)),
      ...col.tops.map((t) => hover(svg('line', { x1: col.x - 7, x2: col.x + 7, y1: t.y, y2: t.y, class: cls('sw-top', t.item) }),
        `${name}: ${t.item.label}, ${t.item.text}`)),
      ...col.water.map((w) => hover(svg('path', { d: `M${col.x - 4} ${w.y - 5} L${col.x + 4} ${w.y - 5} L${col.x} ${w.y} Z`,
        class: cls('sw-water', w.item) }), `${name}: water level ${w.item.text}${w.item.date ? `, ${w.item.date}` : ''}`)),
    ];
  }),
  ...c.unplaced.map((u) => hover(svg('line', { x1: u.x, x2: u.x, y1: plot.y, y2: plot.y + 6, class: 'sw-unplaced' }),
    `${u.site.label} (${u.site.source?.ref ?? 'source'}): ${formatAlong(u.site)}; no elevation in NAVD 88, not drawn`)),
  text(plot.x + plot.w / 2, c.height - 3, 'Distance along the line, ft'),
  text(10, plot.y + plot.h / 2, 'ft (NAVD88)', 'middle', { transform: `rotate(-90 10 ${plot.y + plot.h / 2})` }));
}

// `wellsData`: () => Promise of wells.geojson (hydro-ui.js); `providers`: () => add-on functions.
export function setupSectionWells({ wellsData = () => Promise.resolve(null), providers = () => [] } = {}) {
  let line = null;
  let ground = null;
  let buffer = DEFAULT_BUFFER_FT;
  let shownKey = null;
  let run = 0;
  let base = null; // public sites, built once
  const input = el('input', { type: 'number', class: 'sw-buffer', min: String(MIN_BUFFER_FT), max: String(MAX_BUFFER_FT),
    step: '100', value: String(DEFAULT_BUFFER_FT), 'aria-label': 'Distance from the line, feet',
    onchange: () => { buffer = clampBuffer(input.value); input.value = String(buffer); render(); } });
  const status = el('p', { class: 'card-muted sw-status', role: 'status' });
  const info = el('p', { class: 'card-muted sw-info' });
  const chart = el('div', { class: 'sw-chart' });
  const list = el('ul', { class: 'sw-list' });
  const node = el('div', { class: 'section-wells', hidden: true },
    el('h3', { class: 'section-sub' }, 'Wells and borings'),
    el('label', {}, 'Within ', input, ' ft of the line (SC State Plane)'),
    status, chart, info, list, el('p', { class: 'geo-cite' }, NOTE));

  async function sites() {
    if (!base) {
      const [wells, logs] = await Promise.all([wellsData(), loadLogs()]);
      base = publicSites(wells, logs);
    }
    return collectSites(base, providers(), { coords: line.coords.map((c) => [...c]), bufferFt: buffer });
  }

  async function render() {
    if (!line) { node.hidden = true; shownKey = null; return; }
    node.hidden = false;
    const key = JSON.stringify([line.coords, buffer, Boolean(ground)]);
    if (key === shownKey) return;
    shownKey = key;
    const me = ++run;
    status.textContent = 'Finding wells and borings…';
    let all = [];
    let errors = [];
    try {
      ({ sites: all, errors } = await sites());
    } catch (err) {
      errors = [err.message];
    }
    if (me !== run) return;
    const near = sitesNear(line.coords, all, buffer);
    const c = wellsChart(near, { length: line.length, width: WIDTH, height: 210, ground });
    status.textContent = `${near.length ? near.length.toLocaleString('en-US') : 'No'} site${near.length === 1 ? '' : 's'} `
      + `within ${buffer.toLocaleString('en-US')} ft of the line`
      + `${near.length && !c ? '; none has an elevation in NAVD 88 to draw' : ''}.`
      + `${errors.length ? ` Some sites could not be added: ${errors.join('; ')}.` : ''}`;
    info.textContent = c ? 'Point at or tap a column for its values.' : '';
    chart.replaceChildren(...(c ? [chartNode(c, (t) => { info.textContent = t; })] : []));
    list.replaceChildren(...near.slice(0, MAX_LISTED).map(siteEntry),
      ...(near.length > MAX_LISTED ? [el('li', { class: 'card-muted' },
        `First ${MAX_LISTED} of ${near.length} sites along the line; narrow the distance for the rest.`)] : []));
  }

  return {
    node,
    // The finished line ({ coords, length } in State Plane feet), or null while drawing or with no line.
    update(next) { line = next; if (!next) ground = null; render(); },
    // Ground profile points ({ d, feet }) for this line, or null.
    setGround(points) { ground = points; render(); },
    get bufferFt() { return buffer; },
  };
}
