<template>
  <div>
    <router-link to="/" class="back-link">&larr; Back to tables</router-link>

    <div class="detail-layout">
      <aside class="metadata-panel">
        <h2 class="panel-title">Metadata Detail</h2>

        <div class="meta-row">
          <span class="meta-key">Name Model</span>
          <span class="meta-sep">:</span>
          <span class="meta-val">{{ name }}</span>
        </div>
        <div class="meta-row">
          <span class="meta-key">Name Table</span>
          <span class="meta-sep">:</span>
          <span class="meta-val">{{ name }}</span>
        </div>
        <div class="meta-row">
          <span class="meta-key">Total Rows</span>
          <span class="meta-sep">:</span>
          <span class="meta-val">{{ loading ? '…' : data.totalRows.toLocaleString() }}</span>
        </div>
        <div class="meta-row">
          <span class="meta-key">Total Columns</span>
          <span class="meta-sep">:</span>
          <span class="meta-val">{{ loading ? '…' : data.columns.length }}</span>
        </div>
        <div class="meta-row">
          <span class="meta-key">Geometry Column</span>
          <span class="meta-sep">:</span>
          <span class="meta-val">{{ geometryColumnNames || '—' }}</span>
        </div>
        <div class="meta-row" v-if="hasGeometry">
          <span class="meta-key">Source Projection</span>
          <span class="meta-sep">:</span>
          <span class="meta-val">{{ sridLabel || 'Detecting...' }}</span>
        </div>
        <div class="meta-row">
          <span class="meta-key">Date created</span>
          <span class="meta-sep">:</span>
          <span class="meta-val">{{ loading ? '…' : formatDate(data.dateCreated) }}</span>
        </div>
        <div class="meta-row">
          <span class="meta-key">Date updated</span>
          <span class="meta-sep">:</span>
          <span class="meta-val">{{ loading ? '…' : formatDate(data.dateUpdated) }}</span>
        </div>
        <div class="meta-row">
          <span class="meta-key">Keyword/Tagging</span>
          <span class="meta-sep">:</span>
          <span class="meta-val">No keywords</span>
        </div>
        <div class="meta-row meta-row-wrap">
          <span class="meta-key">Url api data</span>
          <span class="meta-sep">:</span>
          <span class="meta-val meta-url">{{ apiUrl }}</span>
        </div>
        <button class="publish-btn">Publish to MD Dashboard</button>
        <button class="export-btn" @click="exportCsv">Export Table</button>
      </aside>

      <section class="result-panel">
        <div class="detail-header">
          <h1>Result Data Model</h1>
          <div class="view-toggle">
            <button
              :class="['toggle-btn', { active: activeTab === 'table' }]"
              @click="activeTab = 'table'"
            >
              <span class="toggle-icon">▦</span> Table
            </button>
            <button
              v-if="hasGeometry"
              :class="['toggle-btn', { active: activeTab === 'map' }]"
              @click="activeTab = 'map'"
            >
              <span class="toggle-icon">🗺</span> Preview Map
            </button>
          </div>
        </div>

        <div v-if="activeTab === 'table'">
          <p v-if="loading" class="status-msg">Loading data...</p>
          <p v-else-if="error" class="status-msg error">{{ error }}</p>
          <template v-else>
            <div class="table-wrap">
              <div class="table-header-scroll" ref="headerScrollEl">
                <table class="data-table header-table" ref="headerTableEl" :style="tableStyle">
                  <colgroup v-if="columnWidths.length">
                    <col v-for="(w, i) in columnWidths" :key="i" :style="{ width: w + 'px' }" />
                  </colgroup>
                  <thead>
                    <tr>
                      <th class="row-num-col">#</th>
                      <th v-for="col in data.columns" :key="col.name">
                        <div class="th-content">
                          <span class="col-name">{{ col.name }}</span>
                          <span :class="['col-type', { 'col-type-geo': isGeomType(col.udtName) }]">{{ col.udtName }}</span>
                        </div>
                      </th>
                    </tr>
                  </thead>
                </table>
              </div>
              <div class="table-body-scroll" ref="bodyScrollEl" @scroll="onBodyScroll">
                <table class="data-table body-table" ref="bodyTableEl" :style="tableStyle">
                  <colgroup v-if="columnWidths.length">
                    <col v-for="(w, i) in columnWidths" :key="i" :style="{ width: w + 'px' }" />
                  </colgroup>
                  <tbody>
                    <tr v-for="(row, i) in data.rows" :key="i">
                      <td class="row-num-col">{{ (page - 1) * pageSize.value + i + 1 }}</td>
                      <td v-for="col in data.columns" :key="col.name" :class="{ 'cell-empty': isEmpty(row[col.name]) }">
                        {{ formatCell(row[col.name]) }}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

            <div class="pagination-bar">
              <div class="row-col-indicator">
                Row {{ data.rows.length }} / Column {{ data.columns.length }}
              </div>
              <div class="pagination">
                <div class="page-size-select">
                  <label for="pageSize">Show</label>
                  <select id="pageSize" v-model.number="pageSize">
                    <option v-for="opt in pageSizeOptions" :key="opt" :value="opt">{{ opt }}</option>
                  </select>
                  <span>rows</span>
                </div>
                <button :disabled="page <= 1" @click="page = 1">&laquo; First</button>
                <button :disabled="page <= 1" @click="page--">&lsaquo; Prev</button>
                <span>Page {{ page }} of {{ data.totalPages || 1 }} ({{ data.totalRows.toLocaleString() }} rows)</span>
                <button :disabled="page >= data.totalPages" @click="page++">Next &rsaquo;</button>
                <button :disabled="page >= data.totalPages" @click="page = data.totalPages">Last &raquo;</button>
              </div>
            </div>
          </template>
        </div>

        <div v-else-if="activeTab === 'map'" class="map-tab">
          <div ref="mapEl" class="map-container">
            <!-- Overlay spinner while geojson data is loading - basemap is already visible underneath -->
            <div v-if="mapDataLoading" class="map-overlay-loading">
              <span class="spinner"></span>
              <span>{{ mapProgress !== null ? `Loading data ${mapProgress}%` : 'Loading data...' }}</span>
            </div>
          </div>
          <p v-if="mapError" class="status-msg error" style="margin-top:8px">{{ mapError }}</p>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted, nextTick } from 'vue';
import { fetchTableData, fetchTableGeoJson } from '../api/client';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';

const props = defineProps({ name: { type: String, required: true } });

const activeTab = ref('table');
const page = ref(1);
const pageSize = ref(15);
const pageSizeOptions = [15, 30, 50, 80];
const loading = ref(true);
const error = ref('');
const data = ref({ columns: [], rows: [], totalRows: 0, totalPages: 0, dateCreated: null, dateUpdated: null });
const hasGeometry = ref(false);

const headerScrollEl = ref(null);
const bodyScrollEl = ref(null);
const headerTableEl = ref(null);
const bodyTableEl = ref(null);
const columnWidths = ref([]);
const tableStyle = computed(() =>
  columnWidths.value.length ? { tableLayout: 'fixed' } : {}
);

function onBodyScroll() {
  if (headerScrollEl.value && bodyScrollEl.value) {
    headerScrollEl.value.scrollLeft = bodyScrollEl.value.scrollLeft;
  }
}

// Measure natural column widths once (auto layout) so the header table and
// body table - now in separate scroll containers so the header doesn't
// scroll with the body - line up under a shared fixed table-layout.
async function recomputeColumnWidths() {
  columnWidths.value = [];
  await nextTick();
  await nextTick();
  const headerTable = headerTableEl.value;
  const bodyTable = bodyTableEl.value;
  if (!headerTable || !bodyTable) return;
  const headerCells = headerTable.querySelectorAll('thead > tr > th');
  const bodyRow = bodyTable.querySelector('tbody > tr');
  const bodyCells = bodyRow ? bodyRow.querySelectorAll('td') : [];
  const widths = [];
  for (let i = 0; i < headerCells.length; i++) {
    const hw = headerCells[i].getBoundingClientRect().width;
    const bw = bodyCells[i] ? bodyCells[i].getBoundingClientRect().width : 0;
    widths.push(Math.max(hw, bw, 60));
  }
  columnWidths.value = widths;
}

const mapLoading = ref(false);
const mapDataLoading = ref(false);
const mapProgress = ref(null);
const mapError = ref('');
const mapEl = ref(null);
const mapSridLabel = ref('');
let mapInstance = null;

function exportCsv() {
  const n = props.name;
  const a = document.createElement('a');
  a.href = `/api/tables/${encodeURIComponent(n)}/export/csv`;
  a.download = `${n}.csv`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
}

function formatDate(val) {
  if (!val) return '—';
  const d = new Date(val);
  const pad = n => String(n).padStart(2, '0');
  return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function formatCell(val) {
  if (val === null || val === undefined) return '—';
  if (typeof val === 'object') return JSON.stringify(val);
  return String(val);
}

function isEmpty(val) {
  return val === null || val === undefined || val === '';
}

function isGeomType(udtName) {
  return udtName === 'geometry' || udtName === 'geography';
}

const geometryColumns = computed(() =>
  data.value.columns.filter((c) => isGeomType(c.udtName)).map((c) => c.name)
);

const geometryColumnNames = computed(() => geometryColumns.value.join(', '));

const sridLabel = computed(() => {
  const geomCol = data.value.columns.find((c) => isGeomType(c.udtName));
  if (!geomCol) return '';
  return geomCol.sridLabel || (mapSridLabel.value || '');
});

const apiUrl = computed(() => `${window.location.origin}/api/tables/${props.name}`);

async function loadTableData() {
  loading.value = true;
  error.value = '';
  try {
    const result = await fetchTableData(props.name, { page: page.value, pageSize: pageSize.value });
    data.value = result;
    hasGeometry.value = result.columns.some(
      (c) => c.udtName === 'geometry' || c.udtName === 'geography'
    );
    recomputeColumnWidths();
  } catch (e) {
    error.value = e?.response?.data?.error || e.message || 'Failed to load table data';
  } finally {
    loading.value = false;
  }
}

async function loadMap() {
  mapError.value = '';
  mapProgress.value = null;

  // 1. Reveal the map container and init Leaflet + Mapbox basemap first
  //    so the user sees tiles immediately while data loads in background.
  await nextTick();
  if (!mapInstance && mapEl.value) {
    mapInstance = L.map(mapEl.value, { attributionControl: false, zoomSnap: 0.25 }).setView([20, 0], 2);
    L.control.attribution({ prefix: false }).addTo(mapInstance);
    const mapboxToken = import.meta.env.VITE_MAPBOX_TOKEN;
    L.tileLayer(
      `https://api.mapbox.com/styles/v1/mapbox/dark-v11/tiles/512/{z}/{x}/{y}{r}?access_token=${mapboxToken}`,
      { attribution: '&copy; Mapbox', maxZoom: 22, tileSize: 512, zoomOffset: -1 }
    ).addTo(mapInstance);
    mapInstance.invalidateSize();
  } else if (mapInstance) {
    // Clear previous data layer only (keep tiles).
    mapInstance.eachLayer((layer) => {
      if (layer instanceof L.GeoJSON) mapInstance.removeLayer(layer);
    });
    mapInstance.invalidateSize();
  }

  // 2. Fetch geojson in background; show overlay progress on the map.
  mapDataLoading.value = true;
  try {
    const geojson = await fetchTableGeoJson(props.name, {
      limit: 50000,
      onProgress: (percent) => { mapProgress.value = percent; },
    });
    mapSridLabel.value = geojson.sridLabel || '';

    if (geojson.error) {
      mapError.value = geojson.error;
      return;
    }

    const layer = L.geoJSON(geojson, {
      style: { color: '#2dd4bf', weight: 2, fillColor: '#2dd4bf', fillOpacity: 0.35 },
      pointToLayer: (feature, latlng) =>
        L.circleMarker(latlng, {
          radius: 5, color: '#2dd4bf', weight: 2,
          fillColor: '#2dd4bf', fillOpacity: 0.6,
        }),
    }).addTo(mapInstance);

    if (geojson.features && geojson.features.length > 0) {
      const bounds = layer.getBounds();
      if (bounds.isValid()) {
        mapInstance.flyToBounds(bounds, { padding: [40, 40], duration: 2, easeLinearity: 0.25 });
      }
    }
  } catch (e) {
    mapError.value = e?.response?.data?.error || e.message || 'Failed to load map data';
  } finally {
    mapDataLoading.value = false;
  }
}

watch(page, loadTableData);
watch(pageSize, () => {
  page.value = 1;
  loadTableData();
});
watch(activeTab, (tab) => {
  if (tab === 'map') {
    loadMap();
  } else if (mapInstance) {
    // The map container <div> is destroyed/recreated by v-else-if when
    // switching tabs, so the existing Leaflet instance would be left bound
    // to a detached element. Tear it down and rebuild fully next time the
    // map tab is opened.
    mapInstance.remove();
    mapInstance = null;
  }
});

watch(
  () => props.name,
  () => {
    page.value = 1;
    activeTab.value = 'table';
    loadTableData();
  }
);

onMounted(loadTableData);
</script>

<style scoped>
.back-link {
  color: var(--accent);
  font-size: 13px;
  display: inline-block;
  margin-bottom: 16px;
}

.detail-layout {
  display: flex;
  gap: 20px;
  align-items: stretch;
}

.metadata-panel {
  flex: 0 0 300px;
  display: flex;
  flex-direction: column;
  background: var(--panel);
  border: 1px solid var(--panel-border);
  border-radius: 14px;
  padding: 18px 20px;
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
  overflow-y: auto;
}

.panel-title {
  margin: 0 0 12px;
  font-size: 16px;
  font-weight: 700;
  line-height: 24px;
}

.meta-row {
  display: flex;
  gap: 8px;
  font-size: 13px;
  padding: 7px 0;
  border-bottom: 1px solid rgba(255, 255, 255, 0.04);
}

.meta-row-wrap {
  flex-wrap: wrap;
}

.meta-key {
  flex: 0 0 110px;
  color: var(--text-muted);
}

.meta-sep {
  color: var(--text-muted);
}

.meta-val {
  flex: 1;
  word-break: break-word;
}

.meta-url {
  color: var(--blue);
  font-size: 12px;
}

.publish-btn {
  margin-top: 16px;
  width: 100%;
  padding: 10px;
  background: var(--accent);
  color: #fff;
  border: none;
  border-radius: 8px;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  transition: opacity 0.15s;
}
.publish-btn:hover { opacity: 0.85; }

.export-btn {
  margin-top: 8px;
  width: 100%;
  padding: 10px;
  background: var(--panel);
  border: 1px solid var(--panel-border);
  color: var(--text);
  border-radius: 8px;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  transition: border-color 0.15s;
}
.export-btn:hover { border-color: var(--accent); color: var(--accent); }

.result-panel {
  flex: 1;
  min-width: 0;
  position: sticky;
  top: 16px;
  background: rgba(22, 29, 37, 0.92);
  backdrop-filter: blur(8px);
  border: 1px solid var(--panel-border);
  border-radius: 14px;
  padding: 18px 20px;
  box-shadow: 0 18px 45px rgba(0, 0, 0, 0.5);
}

.detail-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.detail-header .view-toggle {
  margin-top: -8px;
}

.detail-header h1 {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  line-height: 24px;
}

.view-toggle {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.toggle-btn {
  display: flex;
  align-items: center;
  gap: 6px;
  background: var(--panel);
  border: 1px solid var(--panel-border);
  color: var(--text);
  border-radius: 10px;
  padding: 8px 14px;
  cursor: pointer;
  font-size: 13px;
  font-weight: 600;
  transition: background 0.15s, border-color 0.15s, color 0.15s;
}

.toggle-btn .toggle-icon {
  font-size: 14px;
}

.toggle-btn:hover {
  border-color: var(--accent);
}

.toggle-btn.active {
  background: var(--accent);
  border-color: var(--accent);
  color: #06231f;
}

.status-msg {
  color: var(--text-muted);
}

.status-msg.error {
  color: var(--red);
}

.map-tab {
  position: relative;
}

.map-loading {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  height: 600px;
  color: var(--text-muted);
}

.map-loading .spinner {
  width: 32px;
  height: 32px;
  border-width: 3px;
}

.spinner {
  width: 18px;
  height: 18px;
  border: 2px solid rgba(255, 255, 255, 0.15);
  border-top-color: var(--accent);
  border-radius: 50%;
  display: inline-block;
  animation: spin 0.8s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

.table-wrap {
  display: flex;
  flex-direction: column;
  height: 600px;
  border: 1px solid var(--panel-border);
  border-radius: 10px;
  overflow: hidden;
}

.table-header-scroll {
  overflow: hidden;
  flex: 0 0 auto;
}

.table-body-scroll {
  overflow: auto;
  flex: 1;
  min-height: 0;
}

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  white-space: nowrap;
}

.data-table th,
.data-table td {
  padding: 10px 14px;
  border-bottom: 1px solid var(--panel-border);
  text-align: left;
  overflow: hidden;
  text-overflow: ellipsis;
}

.header-table th {
  background: #1a232c;
  border-bottom: 1px solid var(--panel-border-hover);
}

.body-table tbody tr:last-child td {
  border-bottom: none;
}

.th-content {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.col-name {
  font-weight: 600;
}

.col-type {
  display: block;
  color: var(--text-muted);
  font-size: 10px;
  font-weight: normal;
  text-transform: uppercase;
  letter-spacing: 0.03em;
}

.col-type-geo {
  color: var(--accent);
}

.row-num-col {
  color: var(--text-muted);
  font-size: 11.5px;
  text-align: right;
  width: 1%;
  background: #11171d;
}

.data-table tbody tr:nth-child(even) {
  background: rgba(255, 255, 255, 0.015);
}

.data-table tbody tr:hover {
  background: var(--accent-soft);
}

.cell-empty {
  color: var(--text-muted);
  font-style: italic;
}

.pagination-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 14px;
}

.row-col-indicator {
  color: var(--text-muted);
  font-size: 12px;
}

.page-size-select {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--text-muted);
  font-size: 13px;
}

.page-size-select select {
  background: var(--panel);
  border: 1px solid var(--panel-border);
  color: var(--text);
  border-radius: 8px;
  padding: 5px 10px;
  font-size: 13px;
  cursor: pointer;
}

.pagination {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 10px;
  color: var(--text-muted);
  font-size: 13px;
}

.pagination button {
  background: var(--panel);
  border: 1px solid var(--panel-border);
  color: var(--text);
  border-radius: 8px;
  padding: 6px 14px;
  cursor: pointer;
}

.pagination button:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.map-container {
  position: relative;
  height: 600px;
  border-radius: 10px;
  overflow: hidden;
  border: 1px solid var(--panel-border);
}

.map-overlay-loading {
  position: absolute;
  bottom: 24px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 1000;
  display: flex;
  align-items: center;
  gap: 8px;
  background: rgba(10, 16, 22, 0.82);
  backdrop-filter: blur(6px);
  border: 1px solid var(--panel-border);
  border-radius: 20px;
  padding: 8px 16px;
  font-size: 13px;
  color: var(--text);
  pointer-events: none;
}
</style>
