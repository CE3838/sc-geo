import {
  DETAIL_MINZOOM, IMAGERY_BOUNDS, MAX_BOUNDS, NAIP_SOURCES, SC_BOUNDS,
  firstPopupItem, formatCoords, formatScale, onStyleReady, scaleDenominator, shouldFallBack, streetViewUrl,
} from './geo.js';
import { IMAGERY_PROTOCOL, IMAGERY_TILE_URL, createImageryLoader } from './imagery.js';
import { setupGeology } from './geology-ui.js';
import { setupMergedGeology } from './merged-ui.js';
import { setupFaults } from './faults-ui.js';
import { setupWater } from './water-ui.js';
import { setupHydro } from './hydro-ui.js';
import { HYDRO_FOLDER } from './hydro.js';
import { setupRoads } from './roads-ui.js';
import { setupParcels } from './parcels-ui.js';
import { createSidebar } from './sidebar.js';
import { setupCard } from './card-ui.js';
import { setupSection } from './section-ui.js';
import { confidenceLevel } from './card.js';
import { formatStatePlane } from './stateplane.js';
import { EPQS_CITATION, EPQS_SOURCE, elevationAt, formatElevation } from './elevation.js';
import { el } from './dom.js';

const BACKGROUND = '#1b1f23';
// A touch more contrast; NAIP tends to look flat on screen.
const RASTER_PAINT = { 'raster-contrast': 0.1, 'raster-fade-duration': 150 };
// The cached imagery is dark and dull at state scale: lift shadows and add
// a little color there, easing back to neutral by street scale.
const OVERVIEW_PAINT = {
  ...RASTER_PAINT,
  'raster-brightness-min': ['interpolate', ['linear'], ['zoom'], 6, 0.12, 13, 0],
  'raster-saturation': ['interpolate', ['linear'], ['zoom'], 6, 0.25, 13, 0],
  'raster-contrast': ['interpolate', ['linear'], ['zoom'], 6, 0.2, 13, 0.1],
};
const OVERVIEW = NAIP_SOURCES.find((s) => s.id === 'usgs-imagery-basemap');

const map = new maplibregl.Map({
  container: 'map',
  bounds: SC_BOUNDS,
  fitBoundsOptions: { padding: 20 },
  maxBounds: MAX_BOUNDS,
  minZoom: 5,
  // Collapsed to an (i) button so the credits do not cover the map bottom.
  attributionControl: { compact: true },
  style: {
    version: 8,
    // Noto Sans glyphs (SIL OFL) for road names and parcel IDs, served with the viewer.
    glyphs: `${new URL('fonts/', window.location.href).href}{fontstack}/{range}.pbf`,
    sources: {
      overview: {
        type: 'raster',
        tiles: [OVERVIEW.url],
        tileSize: 256,
        maxzoom: 16,
        bounds: IMAGERY_BOUNDS.flat(),
        attribution: OVERVIEW.attribution,
      },
      region: { type: 'geojson', data: 'data/sc-region.geojson' },
    },
    layers: [
      { id: 'background', type: 'background', paint: { 'background-color': BACKGROUND } },
      // Cached imagery: fast at state scale, and shown under NAIP while it loads.
      { id: 'overview', type: 'raster', source: 'overview', maxzoom: DETAIL_MINZOOM + 2, paint: OVERVIEW_PAINT },
      // Neighboring states are hidden so South Carolina stands alone.
      {
        id: 'mask', type: 'fill', source: 'region',
        filter: ['==', ['get', 'role'], 'mask'],
        paint: { 'fill-color': BACKGROUND, 'fill-antialias': false },
      },
      {
        id: 'sc-outline-casing', type: 'line', source: 'region',
        filter: ['==', ['get', 'role'], 'state'],
        paint: { 'line-color': '#000', 'line-width': 4, 'line-opacity': 0.4 },
      },
      {
        id: 'sc-outline', type: 'line', source: 'region',
        filter: ['==', ['get', 'role'], 'state'],
        paint: { 'line-color': '#fff', 'line-width': 1.5 },
      },
    ],
  },
});

// --- layout: sidebar drawer (phones), property card --------------------------

const panels = document.getElementById('panels');
const sidebar = createSidebar(panels);
const toggle = document.getElementById('panels-toggle');
const phone = window.matchMedia('(max-width: 700px)');
function setDrawer(open) {
  panels.classList.toggle('open', open);
  toggle.setAttribute('aria-expanded', String(open));
}
toggle.addEventListener('click', () => setDrawer(!panels.classList.contains('open')));
setDrawer(false);

const card = setupCard(document.getElementById('card'), {
  // The card takes room from the map on wide screens; keep the map sized.
  onToggle: () => { if (!phone.matches) map.resize(); },
});

// --- imagery ------------------------------------------------------------------

// Live NAIP from DETAIL_MINZOOM up. Each tile goes through web/imagery.js:
// a server that hangs or fails is timed out per tile and that tile comes from
// the next server; after a few failures in a row the layer stays on the next
// server for the session. The credits name every server that served tiles.
let stats = { errors: 0, loaded: 0 };
let imageryOn = true;

function setImageryAttribution(text) {
  const src = map.getSource('naip');
  if (!src || src.attribution === text) return;
  src.attribution = text;
  // The attribution control re-reads source credits on a metadata event.
  map.fire('sourcedata', { dataType: 'source', sourceDataType: 'metadata', sourceId: 'naip' });
}

const imagery = createImageryLoader(NAIP_SOURCES, {
  pixelRatio: window.devicePixelRatio,
  onChange: (info) => {
    if (info.switchedTo) console.warn(`NAIP server "${info.switchedFrom}" is not answering; using "${info.switchedTo}".`);
    setImageryAttribution(info.attribution);
  },
});
maplibregl.addProtocol(IMAGERY_PROTOCOL, imagery.load);

onStyleReady(map, () => {
  map.addSource('naip', {
    type: 'raster',
    tiles: [IMAGERY_TILE_URL],
    tileSize: 256,
    bounds: IMAGERY_BOUNDS.flat(),
    attribution: imagery.attribution(),
  });
  // Above the cached imagery; below geology, the mask, outline and add-on layers.
  const above = ['merged-bedrock-fill', 'geology-fill', 'mask'].find((id) => map.getLayer(id));
  map.addLayer({ id: 'naip', type: 'raster', source: 'naip', minzoom: DETAIL_MINZOOM, paint: RASTER_PAINT,
    layout: { visibility: imageryOn ? 'visible' : 'none' } }, above);
});

map.on('data', (e) => {
  if (e.sourceId === 'naip' && e.tile) stats.loaded += 1;
});

// A tile error means every server failed for that tile.
map.on('error', (e) => {
  if (e.sourceId !== 'naip') return;
  stats.errors += 1;
  if (shouldFallBack(stats)) document.getElementById('imagery-notice').hidden = false;
});

sidebar.addLayer({
  id: 'imagery', label: 'Aerial Imagery (NAIP)', order: 90,
  onChange: (on) => {
    imageryOn = on;
    for (const id of ['overview', 'naip']) {
      if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', on ? 'visible' : 'none');
    }
  },
});

map.addControl(new maplibregl.NavigationControl(), 'top-right');
map.addControl(new maplibregl.ScaleControl({ unit: 'imperial' }), 'bottom-left');

// --- geology, faults, roads and parcels ------------------------------------------

// Merged geology if the build produced it; otherwise the SGMC layer.
let geology = { unitAt: () => null, describe: () => null, card: () => null };
setupMergedGeology(map, sidebar)
  .then((g) => { geology = g; window.scGeo.geology = g; })
  .catch((err) => {
    console.warn('Merged geology not available, using SGMC:', err.message);
    geology = setupGeology(map, sidebar);
    window.scGeo.geology = geology;
  });
const faults = setupFaults(map, sidebar);
const roads = setupRoads(map, sidebar);
const parcels = setupParcels(map, sidebar);
// Hydro folder: known wells and water tests of the documents (served with the
// viewer), and the live USGS water monitoring stations (added after roads so
// they draw on top; a click on a station opens its chart instead of the callout).
const hydro = sidebar.addFolder(HYDRO_FOLDER);
const wells = setupHydro(map, hydro, { phone });
const water = setupWater(map, hydro, { phone });
// Section lines (drawn, named and saved in this browser; no requests), with the surface
// geology strips, the known wells near the line and any sites add-ons supply
// (window.scGeo.sectionSites).
const section = setupSection(map, panels, {
  geology: () => geology, wellsData: () => wells.data(), sites: () => window.scGeo?.sectionSites ?? [],
});

// Catalog records with footprints (merge/references.py), loaded on first use.
let references = null;
function loadReferences() {
  references ??= fetch('data/geology/references.json')
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
    .then((d) => d.records ?? [])
    .catch((err) => { console.warn('References not available:', err.message); return []; });
  return references;
}

// Handle for debugging, the viewer smoke test (scripts/viewer_smoke.mjs) and
// add-ons. popupItems: functions (click event) => DOM node or null; the click
// popup shows the first non-null item instead of the geology summary.
// sectionSites: functions ({ coords, bufferFt }) => sites (or a Promise of
// them) in the form web/section-wells.js describes; the section tool shows
// those within the distance next to the public wells.
window.scGeo = { map, geology, popupItems: [], sectionSites: [] };
// A known well under the click shows its record (add-ons' items come after it).
window.scGeo.popupItems.push((e) => wells.popupItem(e));

// --- status bar: cursor position and scale ------------------------------------

const statusSp = document.getElementById('status-sp');
const statusSpLabel = document.getElementById('status-sp-label');
const statusLl = document.getElementById('status-ll');
const statusScale = document.getElementById('status-scale');
function showPosition({ lng, lat }, label = 'SC State Plane') {
  statusSpLabel.textContent = label;
  statusSp.textContent = formatStatePlane(lng, lat);
  statusLl.textContent = formatCoords(lng, lat);
}
function showScale() {
  statusScale.textContent = formatScale(scaleDenominator(map.getZoom(), map.getCenter().lat));
}
const hover = window.matchMedia('(hover: hover)');
map.on('mousemove', (e) => { if (hover.matches) showPosition(e.lngLat); });
// Without a mouse, show the map center.
map.on('move', () => { if (!hover.matches) showPosition(map.getCenter(), 'Center (SC State Plane)'); });
map.on('move', showScale);
onStyleReady(map, () => {
  showScale();
  showPosition(map.getCenter(), hover.matches ? 'SC State Plane' : 'Center (SC State Plane)');
});

// --- click callout ---------------------------------------------------------------

const popup = new maplibregl.Popup({ closeOnClick: false, maxWidth: '300px' });
let elevationCtrl = null;

function openCard(feature, lng, lat) {
  const model = feature ? geology.card(feature, lng, lat, []) : null;
  card.open(model, { lng, lat });
  // On phones the card is a bottom sheet; the callout would sit on top of it.
  if (phone.matches) { setDrawer(false); popup.remove(); }
  // Fill in the key references once the list has loaded.
  if (feature) {
    loadReferences().then((records) => {
      if (records.length && card.isOpen) card.open(geology.card(feature, lng, lat, records), { lng, lat });
    });
  }
}

function geologySummary(feature, lng, lat) {
  const m = geology.card?.(feature, lng, lat, []);
  if (!m) return geology.describe(feature);
  const level = m.confidence && confidenceLevel(m.confidence.value);
  return el('div', { class: 'feature-info' },
    el('div', { class: 'feature-layer' }, m.title, m.group && el('span', { class: 'card-group' }, ` (${m.group})`)),
    el('div', { class: 'callout-sub' }, [m.age, m.ma].filter(Boolean).join(' · ') || m.subtitle),
    level && el('span', { class: `badge badge-${level.level.toLowerCase()}` }, level.text));
}

map.on('click', (e) => {
  // While a section line is being drawn, clicks edit the line (section-ui.js).
  if (section.isEditing) return;
  const { lng, lat } = e.lngLat;
  if (phone.matches) setDrawer(false);

  const item = firstPopupItem(window.scGeo.popupItems, e);
  if (!item && water.openAt(e)) {
    popup.remove();
    if (phone.matches) card.close();
    return;
  }
  const unit = geology.unitAt(e.point);
  const fault = faults.faultAt(e.point);
  const parcel = parcels.parcelAt(e.point);
  const road = roads.roadAt(e.point);

  const elevation = el('dd', { class: 'callout-elev' }, 'Loading…');
  const content = el('div', { class: 'click-popup callout' },
    el('div', { class: 'callout-title' }, 'Clicked point'),
    item ?? (unit && geologySummary(unit, lng, lat)),
    !item && fault && faults.describe(fault),
    !item && parcel && parcels.describe(parcel),
    !item && road && roads.describe(road),
    el('dl', { class: 'callout-coords' },
      el('dt', {}, 'Lat/lon'), el('dd', { class: 'coords' }, formatCoords(lng, lat)),
      el('dt', {}, 'State Plane'), el('dd', {}, formatStatePlane(lng, lat)),
      el('dt', {}, 'Ground'), elevation),
    el('div', { class: 'callout-actions' },
      el('button', { type: 'button', class: 'btn btn-primary callout-card', onclick: () => openCard(unit, lng, lat) }, 'Card'),
      el('button', { type: 'button', class: 'btn', onclick: () => window.open(streetViewUrl(lng, lat), '_blank', 'noopener') },
        'Open Street View')));
  // A well record holds a small table; give it a little more room.
  popup.setMaxWidth(item?.classList?.contains('hydro-site') ? '400px' : '300px');
  popup.setLngLat(e.lngLat).setDOMContent(content).addTo(map);
  if (card.isOpen) openCard(unit, lng, lat);

  elevationCtrl?.abort();
  const ctrl = new AbortController();
  elevationCtrl = ctrl;
  elevationAt(lng, lat, { signal: ctrl.signal })
    .then((r) => {
      if (ctrl.signal.aborted) return;
      elevation.replaceChildren(formatElevation(r ? r.feet : null),
        r && ' ', r && el('span', { class: 'geo-cite', title: `${EPQS_SOURCE} (${r.locator})` }, EPQS_CITATION));
    })
    .catch(() => { if (!ctrl.signal.aborted) elevation.textContent = 'Elevation unavailable'; });
});
