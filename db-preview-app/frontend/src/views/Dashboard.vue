<template>
  <div>
    <div class="dash-header">
      <h1>Analytics Management Platform</h1>
      <div class="dash-actions">
        <input v-model="search" type="text" placeholder="Search tables..." class="search-input" />
        <select v-model="sortBy" class="sort-select">
          <option value="latest">Latest</option>
          <option value="oldest">Oldest</option>
          <option value="name_asc">Name A–Z</option>
          <option value="name_desc">Name Z–A</option>
          <option value="size_desc">Largest</option>
          <option value="rows_desc">Most Rows</option>
        </select>
        <button class="refresh-btn" @click="load">Refresh</button>
      </div>
    </div>

    <p v-if="loading" class="status-msg">Loading tables...</p>
    <p v-else-if="error" class="status-msg error">{{ error }}</p>
    <template v-else>
      <section v-if="spatialTables.length > 0" class="table-section">
        <h2 class="section-title">Spatial Data</h2>
        <div class="card-grid">
          <div v-for="t in spatialTables" :key="t.name" class="table-card" @click="go(t.name)">
            <div class="menu-wrap" @click.stop>
              <button class="menu-btn" @click="toggleMenu(t.name)">•••</button>
              <div v-if="openMenu === t.name" class="dropdown">
                <button class="drop-item" @click="go(t.name); openMenu = null">View Data</button>
                <button class="drop-item" @click="openRename(t.name)">Rename</button>
                <button class="drop-item" @click="exportCsv(t.name); openMenu = null">Export Table</button>
                <button class="drop-item danger" @click="openMenu = null">Delete Data</button>
                <button class="drop-item" @click="openMenu = null">Publish to MD Dashboard</button>
              </div>
            </div>
            <div class="card-top-row">
              <div class="card-icon card-icon-spatial">
                <img :src="spatialIconSrc" alt="Spatial" class="card-icon-img" />
              </div>
            </div>
            <div class="card-name">{{ t.name }}</div>
            <div class="card-info">{{ t.columns.length }} columns &nbsp; {{ t.rowCount.toLocaleString() }} rows</div>
            <div class="card-info">{{ formatDate(t.dateCreated) }}</div>
            <div class="card-info">{{ formatSize(t.sizeBytes) }}</div>
          </div>
        </div>
      </section>

      <section v-if="nonSpatialTables.length > 0" class="table-section">
        <h2 class="section-title">Non - Spatial Data</h2>
        <div class="card-grid">
          <div v-for="t in nonSpatialTables" :key="t.name" class="table-card" @click="go(t.name)">
            <div class="menu-wrap" @click.stop>
              <button class="menu-btn" @click="toggleMenu(t.name)">•••</button>
              <div v-if="openMenu === t.name" class="dropdown">
                <button class="drop-item" @click="go(t.name); openMenu = null">View Data</button>
                <button class="drop-item" @click="openRename(t.name)">Rename Data</button>
                <button class="drop-item danger" @click="openMenu = null">Delete Data</button>
                <button class="drop-item" @click="openMenu = null">Publish to MD Dashboard</button>
              </div>
            </div>
            <div class="card-top-row">
              <div class="card-icon card-icon-nonspatial">
                <img :src="nonspatialIconSrc" alt="Non Spatial" class="card-icon-img" />
              </div>
            </div>
            <div class="card-name">{{ t.name }}</div>
            <div class="card-info">{{ t.columns.length }} columns &nbsp; {{ t.rowCount.toLocaleString() }} rows</div>
            <div class="card-info">{{ formatDate(t.dateCreated) }}</div>
            <div class="card-info">{{ formatSize(t.sizeBytes) }}</div>
          </div>
        </div>
      </section>

      <p v-if="!spatialTables.length && !nonSpatialTables.length" class="status-msg">No tables found.</p>
    </template>

    <!-- Rename modal -->
    <div v-if="renameTarget" class="modal-overlay" @click.self="closeRename">
      <div class="modal">
        <h3 class="modal-title">Rename Table</h3>
        <p class="modal-sub">Current name: <strong>{{ renameTarget }}</strong></p>
        <input
          v-model="renameValue"
          class="modal-input"
          placeholder="New table name"
          @keyup.enter="submitRename"
          ref="renameInputEl"
        />
        <p v-if="renameError" class="modal-error">{{ renameError }}</p>
        <div class="modal-actions">
          <button class="modal-btn" @click="closeRename">Cancel</button>
          <button class="modal-btn primary" :disabled="renameLoading || !renameValue.trim()" @click="submitRename">
            {{ renameLoading ? 'Renaming...' : 'Rename' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, nextTick } from 'vue';
import { useRouter } from 'vue-router';
import { fetchTables, renameTable } from '../api/client';
import spatialIconSrc from '../assets/spatial.png';
import nonspatialIconSrc from '../assets/nonspatial.png';

const router  = useRouter();
const tables  = ref([]);
const loading = ref(true);
const topbarHeight = ref('0px');
const error   = ref('');
const search  = ref('');
const sortBy  = ref('latest');
const openMenu = ref(null);

// Rename modal state
const renameTarget   = ref(null);
const renameValue    = ref('');
const renameLoading  = ref(false);
const renameError    = ref('');
const renameInputEl  = ref(null);

function formatDate(val) {
  if (!val) return '—';
  const d = new Date(val);
  const pad = n => String(n).padStart(2, '0');
  return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

const filteredTables = computed(() => {
  const q = search.value.trim().toLowerCase();
  const list = q ? tables.value.filter(t => t.name.toLowerCase().includes(q)) : [...tables.value];
  switch (sortBy.value) {
    case 'oldest':    return list.slice().reverse();
    case 'name_asc':  return list.slice().sort((a, b) => a.name.localeCompare(b.name));
    case 'name_desc': return list.slice().sort((a, b) => b.name.localeCompare(a.name));
    case 'size_desc': return list.slice().sort((a, b) => (b.sizeBytes || 0) - (a.sizeBytes || 0));
    case 'rows_desc': return list.slice().sort((a, b) => (b.rowCount || 0) - (a.rowCount || 0));
    default:          return list;
  }
});
const spatialTables    = computed(() => filteredTables.value.filter(t =>  t.hasGeometry));
const nonSpatialTables = computed(() => filteredTables.value.filter(t => !t.hasGeometry));

function formatSize(bytes) {
  if (!bytes) return '0 B';
  const mb = bytes / (1024 * 1024);
  if (mb >= 1) return mb.toFixed(1) + ' MB';
  return (bytes / 1024).toFixed(1) + ' KB';
}

function go(name) { router.push({ name: 'table-detail', params: { name } }); }

function exportCsv(name) {
  const a = document.createElement('a');
  a.href = `/api/tables/${encodeURIComponent(name)}/export/csv`;
  a.download = `${name}.csv`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
}

function toggleMenu(name) {
  openMenu.value = openMenu.value === name ? null : name;
}

function closeAll() { openMenu.value = null; }

function openRename(name) {
  renameTarget.value = name;
  renameValue.value  = name;
  renameError.value  = '';
  openMenu.value     = null;
  nextTick(() => renameInputEl.value?.select());
}

function closeRename() {
  renameTarget.value  = null;
  renameValue.value   = '';
  renameError.value   = '';
  renameLoading.value = false;
}

async function submitRename() {
  if (!renameValue.value.trim()) return;
  renameLoading.value = true;
  renameError.value   = '';
  try {
    await renameTable(renameTarget.value, renameValue.value.trim());
    await load();
    closeRename();
  } catch (e) {
    renameError.value = e?.response?.data?.error || e.message || 'Rename failed';
    renameLoading.value = false;
  }
}

async function load() {
  loading.value = true;
  error.value = '';
  try   { tables.value = await fetchTables(); }
  catch (e) { error.value = e?.response?.data?.error || e.message || 'Failed to load'; }
  finally   { loading.value = false; }
}

onMounted(() => {
  const topbar = document.querySelector('.topbar');
  if (topbar) topbarHeight.value = topbar.offsetHeight + 'px';
  load();
  window.addEventListener('click', closeAll);
});
onBeforeUnmount(() => window.removeEventListener('click', closeAll));
</script>

<style scoped>
/* ── Page header ─────────────────────────────────────────────── */
.dash-header {
  position: sticky;
  top: v-bind(topbarHeight);
  z-index: 50;
  background: var(--bg);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 0;
  margin-bottom: 0;
  flex-wrap: wrap;
  gap: 12px;
}
.dash-header h1 { font-size: 22px; font-weight: 700; margin: 0; }
.dash-actions { display: flex; gap: 10px; }

.search-input {
  background: var(--panel);
  border: 1px solid var(--panel-border);
  color: var(--text);
  border-radius: 8px;
  padding: 8px 12px;
  font-size: 14px;
  min-width: 200px;
}
.search-input:focus { outline: none; border-color: var(--accent); }

.refresh-btn {
  background: var(--panel);
  border: 1px solid var(--panel-border);
  color: var(--text);
  border-radius: 8px;
  padding: 8px 16px;
  cursor: pointer;
  font-size: 14px;
}
.refresh-btn:hover { border-color: var(--accent); color: var(--accent); }

.sort-select {
  background: var(--panel);
  border: 1px solid var(--panel-border);
  color: var(--text);
  border-radius: 8px;
  padding: 8px 12px;
  font-size: 14px;
  cursor: pointer;
}
.sort-select:focus { outline: none; border-color: var(--accent); }

.status-msg { color: var(--text-muted); }
.status-msg.error { color: var(--red); }

/* ── Section ─────────────────────────────────────────────────── */
.table-section { margin-bottom: 36px; }
.section-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-muted);
  text-transform: uppercase;
  letter-spacing: 0.07em;
  margin: 0 0 14px;
}

/* ── Grid ────────────────────────────────────────────────────── */
.card-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: 16px;
}

/* ── Card ────────────────────────────────────────────────────── */
.table-card {
  background: var(--panel);
  border: 1px solid var(--panel-border);
  border-radius: 14px;
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  cursor: pointer;
  position: relative;
  transition: border-color 0.15s, box-shadow 0.15s;
}
.table-card:hover {
  border-color: var(--accent);
  box-shadow: 0 0 0 1px var(--accent);
}

.menu-wrap {
  position: absolute;
  top: 10px;
  right: 12px;
}

.card-top-row {
  display: flex;
  justify-content: center;
  margin-bottom: 10px;
}

.card-icon {
  display: flex;
  justify-content: center;
  align-items: center;
  width: 80px;
  height: 64px;
  border-radius: 12px;
  overflow: hidden;
}
.card-icon-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
  border-radius: 12px;
}

.menu-btn {
  background: none;
  border: none;
  color: var(--text-muted);
  font-size: 16px;
  letter-spacing: 2px;
  cursor: pointer;
  padding: 2px 4px;
  border-radius: 6px;
  line-height: 1;
}
.menu-btn:hover { background: rgba(255,255,255,0.08); color: var(--text); }

.dropdown {
  position: absolute;
  top: 15px;
  right: 0;
  z-index: 300;
  background: #1a232c;
  border: 1px solid var(--panel-border);
  border-radius: 5px;
  padding: 3px;
  min-width: 150px;
  box-shadow: 0 10px 32px rgba(0,0,0,0.65);
  display: flex;
  flex-direction: column;
  gap: 0.5px;
}
.drop-item {
  background: none;
  border: none;
  color: var(--text);
  text-align: left;
  padding: 9px 12px;
  font-size: 13px;
  cursor: pointer;
  border-radius: 7px;
  width: 100%;
}
.drop-item:hover { background: rgba(255,255,255,0.07); }
.drop-item.danger { color: var(--red); }

.card-name {
  font-weight: 700;
  font-size: 15px;
  color: var(--text);
  text-align: center;
  word-break: break-all;
}
.card-info {
  font-size: 12px;
  color: var(--text-muted);
  line-height: 1.5;
  text-align: center;
}

/* ── Rename modal ────────────────────────────────────────────── */
.modal-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0,0,0,0.6);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 400;
}
.modal {
  background: #141b22;
  border: 1px solid var(--panel-border);
  border-radius: 14px;
  padding: 24px;
  width: 380px;
  max-width: 95vw;
}
.modal-title { font-size: 17px; font-weight: 700; margin: 0 0 6px; }
.modal-sub   { font-size: 13px; color: var(--text-muted); margin: 0 0 16px; }
.modal-input {
  width: 100%;
  background: var(--bg);
  border: 1px solid var(--panel-border);
  border-radius: 8px;
  padding: 9px 12px;
  color: var(--text);
  font-size: 14px;
  font-family: inherit;
  box-sizing: border-box;
}
.modal-input:focus { outline: none; border-color: var(--accent); }
.modal-error { color: var(--red); font-size: 13px; margin: 8px 0 0; }
.modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 18px; }
.modal-btn {
  background: var(--panel);
  border: 1px solid var(--panel-border);
  color: var(--text);
  border-radius: 8px;
  padding: 8px 18px;
  font-size: 14px;
  cursor: pointer;
  font-family: inherit;
}
.modal-btn:hover { border-color: var(--accent); }
.modal-btn.primary { background: var(--accent); border-color: var(--accent); color: #0d1117; font-weight: 600; }
.modal-btn.primary:hover { background: #26b9a6; }
.modal-btn:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
