// GitHub Pages preview — uses GeoJSON samples, no PMTiles required

// ── Datasets ──────────────────────────────────────────────────
const FLAG_CDN = 'https://cdn.jsdelivr.net/gh/HatScripts/circle-flags@latest/flags/';
const flagSrc  = code => `${FLAG_CDN}${code}.svg`;

const DATASETS = {
    uk: {
        label: 'United Kingdom', flagCode: 'gb',
        short: '🇬🇧 United Kingdom',
        center: [-2.5, 54.0], zoom: 5.5,
        sampleUrl: 'sample/uk.geojson',
        accent: '#002868', available: true,
        doi: 'https://doi.org/10.5281/zenodo.20009115',
    },
    canada: {
        label: 'Canada', flagCode: 'ca',
        short: '🇨🇦 Canada',
        center: [-96.0, 56.0], zoom: 4.0,
        sampleUrl: 'sample/canada.geojson',
        accent: '#c8102e', available: true,
        doi: 'https://doi.org/10.5281/zenodo.20009008',
    },
    turkey: {
        label: 'Türkiye', flagCode: 'tr',
        short: '🇹🇷 Türkiye',
        center: [35.0, 39.0], zoom: 5.5,
        sampleUrl: 'sample/turkey.geojson',
        accent: '#E30A17', available: true,
        doi: 'https://doi.org/10.5281/zenodo.20013733',
    },
    australia: {
        label: 'Australia', flagCode: 'au',
        short: '&#127462;&#127482; Australia',
        center: [134.0, -25.5], zoom: 4.0,
        sampleUrl: 'sample/australia.geojson',
        accent: '#00843D', available: true,
        doi: 'https://doi.org/10.5281/zenodo.20013770',
    },
    germany: {
        label: 'Germany', flagCode: 'de',
        short: '🇩🇪 Germany',
        center: [10.4, 51.2], zoom: 6.0,
        sampleUrl: 'sample/germany.geojson',
        accent: '#FFCE00', available: true,
        doi: 'https://doi.org/10.5281/zenodo.20013689',
    },
    netherlands: {
        label: 'Netherlands', flagCode: 'nl',
        short: '🇳🇱 Netherlands',
        center: [5.3, 52.3], zoom: 7.0,
        sampleUrl: 'sample/netherlands.geojson',
        accent: '#FF6200', available: true,
        doi: 'https://doi.org/10.5281/zenodo.20013826',
    },
};

const SATELLITE_TILES = 'https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';

const BASEMAP_STYLES = {
    map:  'https://tiles.openfreemap.org/styles/positron',
    dark: 'https://tiles.openfreemap.org/styles/liberty',
    satellite: null,   // built inline below
};

let TAXONOMY = {};

// ── State ─────────────────────────────────────────────────────
const hiddenTier1    = new Set();
const hiddenTier2    = new Set();
const t1CheckboxRefs = new Map();
const t2CheckboxRefs = new Map();

let minConfidence  = 0.3;
let currentRegion  = 'uk';
let currentBasemap = 'map';
let sourceFilter   = 'all';       // 'all' | 'osm' | 'overture'
let sizeByConf     = false;
let sprayMode      = false;
let colorByConf    = false;
let loadTimer      = null;

// Single GeoJSON layer (no zoom-split tiles in sample mode)
const POI_LAYERS = [
    { id: 'atpois-pois', minzoom: 0, maxzoom: 24 },
];
const _geojsonCache = {};

// ── Map ───────────────────────────────────────────────────────
const map = new maplibregl.Map({
    container: 'map',
    style:  BASEMAP_STYLES.map,
    center: DATASETS.uk.center,
    zoom:   DATASETS.uk.zoom,
    hash:   true,
});

map.addControl(new maplibregl.NavigationControl(), 'top-left');
map.addControl(new maplibregl.ScaleControl({ maxWidth: 140, unit: 'metric' }), 'bottom-right');

// ── Filter ────────────────────────────────────────────────────
function buildFilter() {
    const filters = [['>=', ['get', 'confidence_score'], minConfidence]];

    if (hiddenTier1.size > 0)
        filters.push(['!', ['in', ['get', 'tier1'], ['literal', [...hiddenTier1]]]]);
    if (hiddenTier2.size > 0)
        filters.push(['!', ['in', ['get', 'tier2'], ['literal', [...hiddenTier2]]]]);

    // sources field is stored as "osm", "overture", or "osm,overture" (comma-separated plain string)
    if (sourceFilter === 'osm')
        filters.push(['>', ['index-of', 'osm', ['get', 'sources']], -1]);
    else if (sourceFilter === 'overture')
        filters.push(['>', ['index-of', 'overture', ['get', 'sources']], -1]);

    return filters.length === 1 ? filters[0] : ['all', ...filters];
}

function applyFilters() {
    const f = buildFilter();
    POI_LAYERS.forEach(({ id }) => { if (map.getLayer(id)) map.setFilter(id, f); });
    updateStats();
}

// ── Paint ─────────────────────────────────────────────────────
function getColorExpr() {
    if (colorByConf) {
        return [
            'step', ['to-number', ['get', 'confidence_score']],
            '#ef4444', 0.4, '#f59e0b', 0.7, '#22c55e',
        ];
    }
    const pairs = Object.entries(TAXONOMY).flatMap(([k, v]) => [k, v.color]);
    // match requires at least one input-output pair; fall back to literal if empty
    if (pairs.length === 0) return '#4ecdc4';
    return ['match', ['get', 'tier1'], ...pairs, '#888888'];
}

function getPaint() {
    const color = getColorExpr();

    if (sprayMode) {
        return {
            'circle-radius': [
                'interpolate', ['linear'], ['zoom'],
                4, 6, 8, 12, 12, 20, 16, 34,
            ],
            'circle-color':        color,
            'circle-opacity':      0.22,
            'circle-stroke-width': 0,
            'circle-blur':         0.9,
        };
    }

    const radius = sizeByConf
        ? ['interpolate', ['linear'], ['get', 'confidence_score'], 0.1, 2, 0.5, 5, 0.9, 11]
        : ['interpolate', ['linear'], ['zoom'], 4, 2, 8, 3.5, 12, 6, 16, 11];

    return {
        'circle-radius':       radius,
        'circle-color':        color,
        'circle-opacity':      ['interpolate', ['linear'], ['get', 'confidence_score'], 0.1, 0.3, 0.9, 1.0],
        'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 8, 0.5, 14, 1.5],
        'circle-stroke-color': '#ffffff',
        'circle-blur':         0,
    };
}

function applyPaint() {
    const paint = getPaint();
    POI_LAYERS.forEach(({ id }) => {
        if (!map.getLayer(id)) return;
        Object.entries(paint).forEach(([prop, val]) =>
            map.setPaintProperty(id, prop, val));
    });
}

// ── Stats ─────────────────────────────────────────────────────
function updateStats() {
    const active = POI_LAYERS.map(l => l.id).filter(id => map.getLayer(id));
    const features = active.length ? map.queryRenderedFeatures({ layers: active }) : [];

    document.getElementById('stat-count').textContent = features.length.toLocaleString();
    document.getElementById('stat-region').textContent = DATASETS[currentRegion].short;

    if (features.length > 0) {
        const avg = features.reduce((s, f) => s + (f.properties.confidence_score || 0), 0) / features.length;
        document.getElementById('stat-avg').textContent = avg.toFixed(3);
    } else {
        document.getElementById('stat-avg').textContent = '–';
    }
}

// ── Loading ───────────────────────────────────────────────────
function setLoading(on) {
    const el = document.getElementById('loading-overlay');
    if (on) {
        el.removeAttribute('hidden');
        loadTimer = setTimeout(() => el.setAttribute('hidden', ''), 14000);
    } else {
        if (loadTimer) { clearTimeout(loadTimer); loadTimer = null; }
        el.setAttribute('hidden', '');
    }
}

// ── Basemap ───────────────────────────────────────────────────
function addBasemapLayers() {
    // No-op: map already loads an OFM vector style on init.
    // POI layers are added on top in addPOILayers().
}

function setBasemap(key) {
    if (key === currentBasemap) return;
    currentBasemap = key;

    let style;
    if (key === 'satellite') {
        style = {
            version: 8,
            sources: {
                sat: { type: 'raster', tiles: [SATELLITE_TILES], tileSize: 256,
                       attribution: 'Tiles &copy; Esri' }
            },
            layers: [{ id: 'sat-bg', type: 'raster', source: 'sat' }],
        };
    } else {
        style = BASEMAP_STYLES[key] || BASEMAP_STYLES.map;
    }

    map.setStyle(style);
    // Re-attach POI layers after the new style finishes loading
    map.once('style.load', () => addPOILayers());
}

// ── POI layers ────────────────────────────────────────────────
async function addPOILayers() {
    removePOILayers();
    const d = DATASETS[currentRegion];
    if (!_geojsonCache[currentRegion]) {
        try {
            const resp = await fetch(d.sampleUrl);
            _geojsonCache[currentRegion] = await resp.json();
        } catch (e) {
            console.warn('Could not load sample:', d.sampleUrl, e);
            setLoading(false);
            return;
        }
    }
    map.addSource('atpois', {
        type: 'geojson',
        data: _geojsonCache[currentRegion],
        attribution: '© OpenStreetMap contributors · © Overture Maps Foundation',
    });
    const paint = getPaint();
    POI_LAYERS.forEach(({ id, minzoom, maxzoom }) => {
        map.addLayer({
            id, type: 'circle', source: 'atpois',
            minzoom, maxzoom,
            paint, filter: buildFilter(),
        });
    });
    attachPoiEvents();
    setLoading(false);
}

function removePOILayers() {
    POI_LAYERS.forEach(({ id }) => { if (map.getLayer(id)) map.removeLayer(id); });
    if (map.getSource('atpois')) map.removeSource('atpois');
}

// ── Region ────────────────────────────────────────────────────
function applyAccent(accent) {
    document.documentElement.style.setProperty('--active-accent', accent);
    syncSliderFill();
}

function loadRegion(key) {
    const d = DATASETS[key];
    if (!d || !d.available) return;
    currentRegion = key;
    applyAccent(d.accent);

    // Swap flag inside the navbar pin logo
    const pinFlag = document.getElementById('pin-flag-nav');
    if (pinFlag) pinFlag.src = flagSrc(d.flagCode);
    document.getElementById('stat-region').textContent = d.short;

    // Update dataset card UI
    document.querySelectorAll('.dataset-card').forEach(el => {
        el.classList.toggle('active', el.dataset.region === key);
        const badge = el.querySelector('.dc-badge');
        if (badge) {
            badge.textContent = el.dataset.region === key ? 'Active' : 'Available';
            badge.className = 'dc-badge ' + (el.dataset.region === key ? 'active' : 'available');
        }
    });

    removePOILayers();
    setLoading(true);
    map.flyTo({ center: d.center, zoom: d.zoom, duration: 1500 });
    addPOILayers();  // async — sets loading false when done
}

// ── Dataset cards ─────────────────────────────────────────────
function buildDatasetList() {
    const list = document.getElementById('dataset-list');
    list.innerHTML = '';

    Object.entries(DATASETS).forEach(([key, d]) => {
        const btn = document.createElement('button');
        btn.className = 'dataset-card' + (key === currentRegion ? ' active' : '');
        btn.dataset.region = key;
        btn.disabled = !d.available;
        btn.title = d.available ? d.label : `${d.label} — Coming Soon`;
        btn.innerHTML = `
            <img src="${flagSrc(d.flagCode)}" width="18" height="18"
                 style="border-radius:50%;flex-shrink:0;display:block" alt="">
            ${d.label}
        `;
        if (d.available) btn.addEventListener('click', () => loadRegion(key));
        list.appendChild(btn);
    });
}


// ── Category tree ─────────────────────────────────────────────
function buildCategoryTree() {
    const tree = document.getElementById('cat-tree');
    tree.innerHTML = '';

    Object.entries(TAXONOMY).forEach(([t1, { color, subtypes }]) => {
        const group = document.createElement('div');
        group.className = 't1-group';

        const row = document.createElement('div');
        row.className = 't1-row';
        row.setAttribute('role', 'treeitem');
        row.setAttribute('aria-expanded', 'false');

        const cb = document.createElement('input');
        cb.type = 'checkbox'; cb.className = 't1-cb'; cb.checked = true;
        cb.addEventListener('click', e => { e.stopPropagation(); onT1Toggle(t1); });

        const dot = document.createElement('span');
        dot.className = 't1-dot'; dot.style.background = color;

        const name = document.createElement('span');
        name.className = 't1-name'; name.textContent = t1;

        const caret = document.createElement('span');
        caret.className = 't1-caret'; caret.textContent = '›';
        caret.setAttribute('aria-hidden', 'true');

        row.append(cb, dot, name, caret);
        row.addEventListener('click', e => {
            if (e.target === cb) return;
            const open = group.classList.toggle('open');
            row.setAttribute('aria-expanded', String(open));
        });

        const t2List = document.createElement('div');
        t2List.className = 't2-list'; t2List.setAttribute('role', 'group');

        const t2Map = new Map();
        subtypes.forEach(t2 => {
            const lbl = document.createElement('label'); lbl.className = 't2-row';
            const t2Cb = document.createElement('input');
            t2Cb.type = 'checkbox'; t2Cb.className = 't2-cb'; t2Cb.checked = true;
            t2Cb.addEventListener('change', () => onT2Toggle(t1, t2));
            const t2Name = document.createElement('span');
            t2Name.className = 't2-name'; t2Name.textContent = t2;
            lbl.append(t2Cb, t2Name);
            t2List.appendChild(lbl);
            t2Map.set(t2, t2Cb);
        });

        group.append(row, t2List);
        tree.appendChild(group);
        t1CheckboxRefs.set(t1, cb);
        t2CheckboxRefs.set(t1, t2Map);
    });
}

function onT1Toggle(t1) {
    const cb = t1CheckboxRefs.get(t1);
    const subtypes = TAXONOMY[t1].subtypes;
    if (cb.checked) {
        hiddenTier1.delete(t1);
        subtypes.forEach(s => hiddenTier2.delete(s));
        t2CheckboxRefs.get(t1).forEach(c => { c.checked = true; c.indeterminate = false; });
    } else {
        hiddenTier1.add(t1);
        subtypes.forEach(s => hiddenTier2.add(s));
        t2CheckboxRefs.get(t1).forEach(c => { c.checked = false; c.indeterminate = false; });
    }
    applyFilters();
}

function onT2Toggle(t1, t2) {
    const t2Cb = t2CheckboxRefs.get(t1).get(t2);
    if (t2Cb.checked) hiddenTier2.delete(t2); else hiddenTier2.add(t2);
    const subtypes = TAXONOMY[t1].subtypes;
    const n = subtypes.filter(s => hiddenTier2.has(s)).length;
    const t1Cb = t1CheckboxRefs.get(t1);
    if (n === 0)              { t1Cb.checked = true;  t1Cb.indeterminate = false; hiddenTier1.delete(t1); }
    else if (n === subtypes.length) { t1Cb.checked = false; t1Cb.indeterminate = false; hiddenTier1.add(t1); }
    else                      { t1Cb.checked = false; t1Cb.indeterminate = true;  hiddenTier1.delete(t1); }
    applyFilters();
}

function resetAllCategories() {
    hiddenTier1.clear(); hiddenTier2.clear();
    t1CheckboxRefs.forEach(cb => { cb.checked = true; cb.indeterminate = false; });
    t2CheckboxRefs.forEach(m  => m.forEach(cb => { cb.checked = true; cb.indeterminate = false; }));
    applyFilters();
}

// ── Slider ────────────────────────────────────────────────────
function syncSliderFill() {
    const el  = document.getElementById('confidence-slider');
    const pct = ((+el.value - +el.min) / (+el.max - +el.min)) * 100;
    document.getElementById('slider-fill').style.width = `${pct}%`;
}

// ── Geocoding search ──────────────────────────────────────────
let searchTimer = null;

async function doSearch(q) {
    try {
        const url = `https://nominatim.openstreetmap.org/search?q=${encodeURIComponent(q)}&format=json&limit=6&addressdetails=1`;
        const r = await fetch(url, { headers: { 'Accept-Language': 'en' } });
        const results = await r.json();
        renderSearchResults(results);
    } catch { /* ignore network errors */ }
}

function renderSearchResults(results) {
    const box = document.getElementById('search-results');
    box.innerHTML = '';
    if (!results.length) { box.hidden = true; return; }

    results.forEach(res => {
        const parts = res.display_name.split(', ');
        const main  = parts.slice(0, 2).join(', ');
        const sub   = parts.slice(2, 4).join(', ');

        const btn = document.createElement('button');
        btn.className = 'search-result-item';
        btn.innerHTML = `<span class="result-main">${esc(main)}</span>${sub ? `<span class="result-sub">${esc(sub)}</span>` : ''}`;
        btn.addEventListener('click', () => {
            map.flyTo({ center: [+res.lon, +res.lat], zoom: 14, duration: 1200 });
            document.getElementById('search-input').value = main;
            box.hidden = true;
            document.getElementById('search-clear').hidden = false;
        });
        box.appendChild(btn);
    });
    box.hidden = false;
}

// ── Popup ─────────────────────────────────────────────────────
function onPoiClick(e) {
    const f = e.features[0].properties;
    // sources is "osm", "overture", or "osm,overture" — plain CSV, not JSON
    const sources = (f.sources || '').split(',').map(s => s.trim()).filter(Boolean);

    const score     = f.confidence_score || 0;
    const confColor = score >= 0.7 ? '#16a34a' : score >= 0.4 ? '#d97706' : '#dc2626';
    const t1Color   = TAXONOMY[f.tier1]?.color || '#888888';
    const isMerged  = sources.includes('osm') && sources.includes('overture');

    let sourceBadges = '';
    if (isMerged) {
        sourceBadges += `<span class="src-badge src-merged">&#10003; OSM + Overture</span>`;
    } else {
        if (sources.includes('osm'))      sourceBadges += `<span class="src-badge src-osm">OpenStreetMap</span>`;
        if (sources.includes('overture')) sourceBadges += `<span class="src-badge src-overture">Overture Maps</span>`;
    }
    if (f.wikidata) sourceBadges += `<span class="src-badge src-wikidata">Wikidata</span>`;

    const attrs = [
        f.website       && `<div class="attr-row"><span class="attr-key">Web</span><span class="attr-val"><a class="attr-link" href="${esc(f.website)}" target="_blank" rel="noopener">${esc(f.website).replace(/^https?:\/\//, '')}</a></span></div>`,
        f.phone         && `<div class="attr-row"><span class="attr-key">Phone</span><span class="attr-val">${esc(f.phone)}</span></div>`,
        f.opening_hours && `<div class="attr-row"><span class="attr-key">Hours</span><span class="attr-val">${esc(f.opening_hours)}</span></div>`,
        f.brand         && `<div class="attr-row"><span class="attr-key">Brand</span><span class="attr-val">${esc(f.brand)}</span></div>`,
    ].filter(Boolean).join('');

    new maplibregl.Popup({ maxWidth: '290px' })
        .setLngLat(e.lngLat)
        .setHTML(`
            <div class="pop-name">${esc(f.name) || '<em>Unnamed POI</em>'}</div>
            <div class="pop-crumb">
                <span class="pop-crumb-dot" style="background:${t1Color}"></span>
                <span>${esc(f.tier1) || '–'}</span>
                <span class="pop-crumb-sep">›</span>
                <span>${esc(f.tier2) || '–'}</span>
            </div>
            <div class="pop-conf">
                <span class="pop-conf-label">Confidence</span>
                <div class="conf-bar-bg"><div class="conf-bar-fill" style="width:${score*100}%;background:${confColor}"></div></div>
                <span class="pop-conf-val" style="color:${confColor}">${(score*100).toFixed(1)}%</span>
            </div>
            ${sourceBadges ? `<div class="pop-sources">${sourceBadges}</div>` : ''}
            ${attrs         ? `<div class="pop-attrs">${attrs}</div>`         : ''}
        `)
        .addTo(map);
}

function onPoiEnter() { map.getCanvas().style.cursor = 'pointer'; }
function onPoiLeave() { map.getCanvas().style.cursor = '';        }

function attachPoiEvents() {
    POI_LAYERS.forEach(({ id }) => {
        map.off('click',      id, onPoiClick);
        map.off('mouseenter', id, onPoiEnter);
        map.off('mouseleave', id, onPoiLeave);
        map.on ('click',      id, onPoiClick);
        map.on ('mouseenter', id, onPoiEnter);
        map.on ('mouseleave', id, onPoiLeave);
    });
}

function esc(s) {
    if (!s) return '';
    return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

// ── Bootstrap ─────────────────────────────────────────────────
const mapReady = new Promise(r => map.once('load', r));

const taxonomyReady = fetch('taxonomy.json')
    .then(r => { if (!r.ok) throw new Error(r.status); return r.json(); })
    .then(data => {
        for (const [t1, info] of Object.entries(data.taxonomy))
            TAXONOMY[t1] = { color: info.color || '#888888', subtypes: Object.keys(info.tier2) };
    })
    .catch(err => console.warn('taxonomy.json unavailable:', err));

Promise.all([mapReady, taxonomyReady]).then(() => {
    addBasemapLayers();
    buildDatasetList();
    buildCategoryTree();
    syncSliderFill();
    loadRegion('uk');
    map.on('moveend', updateStats);
    map.on('idle',    updateStats);
});

// ── Event wiring ──────────────────────────────────────────────

// Basemap
document.querySelectorAll('.seg-btn[data-basemap]').forEach(btn => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('.seg-btn[data-basemap]').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        setBasemap(btn.dataset.basemap);
    });
});

// Source filter
document.querySelectorAll('.seg-btn[data-source]').forEach(btn => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('.seg-btn[data-source]').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        sourceFilter = btn.dataset.source;
        applyFilters();
    });
});

// Confidence slider
document.getElementById('confidence-slider').addEventListener('input', e => {
    minConfidence = parseFloat(e.target.value);
    document.getElementById('conf-val').textContent = `≥ ${minConfidence.toFixed(2)}`;
    syncSliderFill();
    applyFilters();
});

// Viz tools
document.getElementById('viz-conf-size').addEventListener('change', e => {
    sizeByConf = e.target.checked;
    applyPaint();
});
document.getElementById('viz-spray').addEventListener('change', e => {
    sprayMode = e.target.checked;
    applyPaint();
});
document.getElementById('viz-conf-color').addEventListener('change', e => {
    colorByConf = e.target.checked;
    applyPaint();
});

// Category reset
document.getElementById('reset-cats-btn').addEventListener('click', resetAllCategories);

// Search
const searchInput = document.getElementById('search-input');
const searchClear = document.getElementById('search-clear');
const searchResults = document.getElementById('search-results');

searchInput.addEventListener('input', e => {
    const q = e.target.value.trim();
    searchClear.hidden = !q;
    clearTimeout(searchTimer);
    if (q.length < 3) { searchResults.hidden = true; return; }
    searchTimer = setTimeout(() => doSearch(q), 320);
});

searchClear.addEventListener('click', () => {
    searchInput.value = '';
    searchClear.hidden = true;
    searchResults.hidden = true;
    searchInput.focus();
});

document.addEventListener('click', e => {
    if (!document.getElementById('search-wrap').contains(e.target))
        searchResults.hidden = true;
});

searchInput.addEventListener('keydown', e => {
    if (e.key === 'Escape') { searchResults.hidden = true; searchInput.blur(); }
});
