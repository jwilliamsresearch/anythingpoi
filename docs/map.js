// The public map: selected POIs from each country. The background map is OpenFreeMap (no key, commercial use allowed).
import * as maplibregl from './shared/map/maplibre-gl.mjs';

const STYLE = { light: 'https://tiles.openfreemap.org/styles/positron', dark: 'https://tiles.openfreemap.org/styles/dark' };
const COUNTRIES = {
  uk: ['United Kingdom', [-2.5, 54.4], 5], germany: ['Germany', [10.4, 51.2], 5.3], canada: ['Canada', [-96, 56], 3],
  turkey: ['Türkiye', [35, 39], 5], netherlands: ['Netherlands', [5.3, 52.2], 6.6], australia: ['Australia', [134, -26.5], 3.4],
};
const FOUND = { both: 'In both maps', osm: 'Only in OpenStreetMap', overture: 'Only in Overture' };
const $ = (id) => document.getElementById(id);
const cache = {}; const hidden = new Set();
let colours = {}; let country = 'uk'; let source = ''; let bySource = false;

const map = new maplibregl.Map({ container: 'map', style: STYLE.light, center: COUNTRIES.uk[1], zoom: COUNTRIES.uk[2] });
map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-left');

const filter = () => ['all', source ? ['==', ['get', 'sources'], source] : true, ['!', ['in', ['get', 'group'], ['literal', [...hidden]]]]];
const colour = () => bySource
  ? ['match', ['get', 'sources'], 'both', '#149f87', 'osm', '#2343dc', '#f0a020']
  : ['match', ['get', 'group'], ...Object.entries(colours).flat(), '#888888'];

async function draw() {
  const wanted = country;
  cache[wanted] ??= await fetch(`sample/${wanted}.geojson`).then((r) => r.json());
  if (wanted !== country) return;
  if (map.getSource('places')) { map.getSource('places').setData(cache[wanted]); return; }
  map.addSource('places', { type: 'geojson', data: cache[wanted], attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>, © <a href="https://overturemaps.org/">Overture Maps Foundation</a>' });
  map.addLayer({ id: 'places', type: 'circle', source: 'places', filter: filter(), paint: {
    'circle-color': colour(), 'circle-radius': ['interpolate', ['linear'], ['zoom'], 3, 2, 8, 4, 14, 9],
    'circle-stroke-color': '#fff', 'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 6, 0, 12, 1.5] } });
}

function details(e) {
  const p = e.features[0].properties; const box = document.createElement('div'); box.className = 'pop';
  const add = (tag, text) => { const n = document.createElement(tag); n.textContent = text; box.append(n); };
  const kind = p.kind.replaceAll('_', ' ');
  add('strong', p.name); add('span', kind[0].toUpperCase() + kind.slice(1)); add('span', FOUND[p.sources]);
  new maplibregl.Popup({ maxWidth: '280px' }).setLngLat(e.features[0].geometry.coordinates).setDOMContent(box).addTo(map);
}

function count() {
  if (map.getLayer('places')) $('stat-count').textContent = map.queryRenderedFeatures({ layers: ['places'] }).length.toLocaleString();
}
const refresh = () => { if (map.getLayer('places')) { map.setFilter('places', filter()); map.setPaintProperty('places', 'circle-color', colour()); } };

const { groups } = await fetch('taxonomy.json').then((r) => r.json());
const shown = Object.entries(groups).filter(([k]) => ['food_drink', 'shops', 'stays', 'culture_fun', 'sport_outdoors', 'transport', 'public_services', 'money'].includes(k));
colours = Object.fromEntries(shown.map(([k, v]) => [k, v.color]));
for (const [k, { name, color: c }] of shown) {
  const label = document.createElement('label'); label.className = 'check';
  const box = document.createElement('input'); box.type = 'checkbox'; box.checked = true;
  box.addEventListener('change', () => { hidden[box.checked ? 'delete' : 'add'](k); refresh(); });
  const dot = document.createElement('span'); dot.className = 'dot'; dot.style.background = c;
  label.append(box, dot, name); $('cat-tree').append(label);
}
for (const [k, [name]] of Object.entries(COUNTRIES)) $('region').add(new Option(name, k));

$('region').addEventListener('change', (e) => { country = e.target.value; const [, center, zoom] = COUNTRIES[country]; map.jumpTo({ center, zoom }); draw(); });
$('source').addEventListener('change', (e) => { source = e.target.value; refresh(); });
$('by-source').addEventListener('change', (e) => { bySource = e.target.checked; refresh(); });
$('viz-dark').addEventListener('change', (e) => { map.setStyle(e.target.checked ? STYLE.dark : STYLE.light, { diff: false }); map.once('style.load', draw); });
$('reset-cats-btn').addEventListener('click', () => { hidden.clear(); $('cat-tree').querySelectorAll('input').forEach((b) => { b.checked = true; }); refresh(); });

map.on('click', 'places', details);
map.on('mouseenter', 'places', () => { map.getCanvas().style.cursor = 'pointer'; });
map.on('mouseleave', 'places', () => { map.getCanvas().style.cursor = ''; });
map.on('idle', count);
if (map.isStyleLoaded()) draw(); else map.once('load', draw);
