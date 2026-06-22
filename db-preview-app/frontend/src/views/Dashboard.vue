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
                <button class="drop-item" @click="openPublish(t.name)">Publish to MD Dashboard</button>
                <button v-if="t.publishStatus === 'published'" class="drop-item danger" @click="openUnpublish(t.name)">Unpublish</button>
              </div>
            </div>
            <div class="card-top-row">
              <div class="card-icon card-icon-spatial">
                <img :src="spatialIconSrc" alt="Spatial" class="card-icon-img" />
              </div>
            </div>
            <div v-if="t.publishStatus === 'published'" class="pub-badge pub-ok">
              <svg viewBox="0 0 16 16" fill="none" width="10" height="10"><circle cx="8" cy="8" r="7" fill="#3fb950" opacity=".18"/><path d="M4.5 8.2l2.2 2.2 4.3-4.8" stroke="#3fb950" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
              Published
            </div>
            <div v-else-if="t.publishStatus === 'failed'" class="pub-badge pub-fail">
              <svg viewBox="0 0 16 16" fill="none" width="10" height="10"><circle cx="8" cy="8" r="7" fill="#f85149" opacity=".18"/><path d="M5.5 5.5l5 5M10.5 5.5l-5 5" stroke="#f85149" stroke-width="1.6" stroke-linecap="round"/></svg>
              Failed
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
                <button class="drop-item" @click="openPublish(t.name)">Publish to MD Dashboard</button>
                <button v-if="t.publishStatus === 'published'" class="drop-item danger" @click="openUnpublish(t.name)">Unpublish</button>
              </div>
            </div>
            <div class="card-top-row">
              <div class="card-icon card-icon-nonspatial">
                <img :src="nonspatialIconSrc" alt="Non Spatial" class="card-icon-img" />
              </div>
            </div>
            <div v-if="t.publishStatus === 'published'" class="pub-badge pub-ok">
              <svg viewBox="0 0 16 16" fill="none" width="10" height="10"><circle cx="8" cy="8" r="7" fill="#3fb950" opacity=".18"/><path d="M4.5 8.2l2.2 2.2 4.3-4.8" stroke="#3fb950" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
              Published
            </div>
            <div v-else-if="t.publishStatus === 'failed'" class="pub-badge pub-fail">
              <svg viewBox="0 0 16 16" fill="none" width="10" height="10"><circle cx="8" cy="8" r="7" fill="#f85149" opacity=".18"/><path d="M5.5 5.5l5 5M10.5 5.5l-5 5" stroke="#f85149" stroke-width="1.6" stroke-linecap="round"/></svg>
              Failed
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

    <!-- Unpublish dialog -->
    <div v-if="ud.show" class="modal-overlay">
      <div class="modal pub-modal">
        <template v-if="ud.step === 'confirm'">
          <div class="pub-icon-wrap" style="background:rgba(248,81,73,0.1)">
            <svg viewBox="0 0 24 24" fill="none" class="pub-svg">
              <path d="M12 21v-10M12 21l-4-4M12 21l4-4" stroke="#f85149" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
              <path d="M4 10V5a1 1 0 011-1h14a1 1 0 011 1v5" stroke="#f85149" stroke-width="2" stroke-linecap="round"/>
            </svg>
          </div>
          <h3 class="modal-title">Unpublish from MD Dashboard</h3>
          <p class="modal-sub">Remove <strong>{{ ud.name }}</strong> from MD Dashboard? This will delete the data resource.</p>
          <div class="modal-actions">
            <button class="modal-btn" @click="closeUd">Cancel</button>
            <button class="modal-btn danger-btn" @click="doUnpublish">Unpublish</button>
          </div>
        </template>
        <template v-else-if="ud.step === 'loading'">
          <div class="pub-icon-wrap">
            <div class="pub-spinner"></div>
          </div>
          <h3 class="modal-title">Unpublishing…</h3>
          <p class="modal-sub">Removing <strong>{{ ud.name }}</strong> from MD Dashboard</p>
        </template>
        <template v-else-if="ud.step === 'success'">
          <div class="result-icon result-ok">
            <svg viewBox="0 0 24 24" fill="none">
              <circle cx="12" cy="12" r="10" fill="rgba(63,185,80,0.15)" stroke="#3fb950" stroke-width="1.5"/>
              <path d="M7 12.5l3.5 3.5 6.5-7" stroke="#3fb950" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
            </svg>
          </div>
          <h3 class="modal-title">Unpublish Successful</h3>
          <p class="modal-sub"><strong>{{ ud.name }}</strong> has been removed from MD Dashboard.</p>
          <div class="modal-actions" style="justify-content:center">
            <button class="modal-btn primary" @click="closeUd">Done</button>
          </div>
        </template>
      </div>
    </div>

    <!-- Publish dialog (confirm / loading / success / fail) -->
    <div v-if="pd.show" class="modal-overlay">
      <div class="modal pub-modal">

        <!-- confirm -->
        <template v-if="pd.step === 'confirm'">
          <div class="pub-icon-wrap">
            <svg viewBox="0 0 24 24" fill="none" class="pub-svg">
              <path d="M12 3v10M12 3L8 7M12 3l4 4" stroke="#2dd4bf" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
              <path d="M4 14v5a1 1 0 001 1h14a1 1 0 001-1v-5" stroke="#2dd4bf" stroke-width="2" stroke-linecap="round"/>
            </svg>
          </div>
          <h3 class="modal-title">Publish to MD Dashboard</h3>
          <p class="modal-sub">Register <strong>{{ pd.name }}</strong> as a data resource in MD Dashboard.</p>
          <div class="modal-actions">
            <button class="modal-btn" @click="closePd">Cancel</button>
            <button class="modal-btn primary" @click="doPublish">Publish</button>
          </div>
        </template>

        <!-- loading -->
        <template v-else-if="pd.step === 'loading'">
          <div class="pub-icon-wrap">
            <div class="pub-spinner"></div>
          </div>
          <h3 class="modal-title">Publishing…</h3>
          <p class="modal-sub">Registering <strong>{{ pd.name }}</strong> in MD Dashboard</p>
        </template>

        <!-- success -->
        <template v-else-if="pd.step === 'success'">
          <div class="result-icon result-ok">
            <svg viewBox="0 0 24 24" fill="none">
              <circle cx="12" cy="12" r="10" fill="rgba(63,185,80,0.15)" stroke="#3fb950" stroke-width="1.5"/>
              <path d="M7 12.5l3.5 3.5 6.5-7" stroke="#3fb950" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
            </svg>
          </div>
          <h3 class="modal-title">Publish Successful</h3>
          <p class="modal-sub"><strong>{{ pd.name }}</strong> has been registered in MD Dashboard.</p>

          <!-- Copy buttons for service URLs -->
          <div v-if="pd.isServerUrl || pd.proxiedUrl" class="copy-btn-group">
            <button v-if="pd.isServerUrl" class="copy-url-btn" @click="copyUrl(pd.isServerUrl, 'address')">
              <svg viewBox="0 0 16 16" fill="none" width="13" height="13"><rect x="5" y="5" width="9" height="9" rx="1.5" stroke="currentColor" stroke-width="1.4"/><path d="M3 11H2a1 1 0 01-1-1V2a1 1 0 011-1h8a1 1 0 011 1v1" stroke="currentColor" stroke-width="1.4"/></svg>
              {{ copied === 'address' ? '✓ Copied!' : 'Copy Address' }}
            </button>
            <button v-if="pd.proxiedUrl" class="copy-url-btn copy-url-primary" @click="copyUrl(pd.proxiedUrl, 'service')">
              <svg viewBox="0 0 16 16" fill="none" width="13" height="13"><rect x="5" y="5" width="9" height="9" rx="1.5" stroke="currentColor" stroke-width="1.4"/><path d="M3 11H2a1 1 0 01-1-1V2a1 1 0 011-1h8a1 1 0 011 1v1" stroke="currentColor" stroke-width="1.4"/></svg>
              {{ copied === 'service' ? '✓ Copied!' : 'Copy Service URL' }}
            </button>
            <p class="svc-info-hint" style="margin:6px 0 0;text-align:center">Use <strong>Service URL</strong> in MapStudio for field classification</p>
          </div>

          <div class="modal-actions" style="justify-content:center">
            <button class="modal-btn primary" @click="closePd">Done</button>
          </div>
        </template>

        <!-- fail -->
        <template v-else-if="pd.step === 'fail'">
          <div class="result-icon result-fail">
            <svg viewBox="0 0 24 24" fill="none">
              <circle cx="12" cy="12" r="10" fill="rgba(248,81,73,0.12)" stroke="#f85149" stroke-width="1.5"/>
              <path d="M8 8l8 8M16 8l-8 8" stroke="#f85149" stroke-width="2.5" stroke-linecap="round"/>
            </svg>
          </div>
          <h3 class="modal-title" style="color:#f85149">Failed to Publish</h3>
          <p class="modal-sub"><strong>{{ pd.name }}</strong> could not be registered in iPortal.</p>
          <p class="fail-reason">{{ pd.reason }}</p>
          <div class="modal-actions" style="justify-content:center">
            <button class="modal-btn" @click="closePd">Close</button>
            <button class="modal-btn primary" @click="pd.step = 'confirm'">Retry</button>
          </div>
        </template>

      </div>
    </div>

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
import { fetchTables, renameTable, publishTable, unpublishTable } from '../api/client';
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

// Publish dialog state — one reactive object, one v-if
const pd = ref({ show: false, step: 'confirm', name: '', reason: '', isServerUrl: '', proxiedUrl: '' });
const copied = ref('');

function openPublish(name) {
  openMenu.value = null;
  pd.value = { show: true, step: 'confirm', name, reason: '', isServerUrl: '', proxiedUrl: '' };
}

function closePd() {
  pd.value = { show: false, step: 'confirm', name: '', reason: '', isServerUrl: '', proxiedUrl: '' };
  copied.value = '';
}

function copyVal(text, e) {
  navigator.clipboard.writeText(text).then(() => {
    const el = e.currentTarget;
    el.classList.add('copied');
    setTimeout(() => el.classList.remove('copied'), 1500);
  });
}

function copyUrl(text, key) {
  navigator.clipboard.writeText(text).then(() => {
    copied.value = key;
    setTimeout(() => { copied.value = ''; }, 2000);
  });
}

async function doPublish() {
  const name = pd.value.name;
  pd.value.step = 'loading';
  try {
    const res = await publishTable(name);
    pd.value.step = 'success';
    pd.value.isServerUrl = res?.isServerUrl || '';
    pd.value.proxiedUrl  = res?.proxiedUrl  || '';
    await load();
  } catch (e) {
    const reason = e?.response?.data?.detail || e.message || 'Unknown error';
    pd.value = { show: true, step: 'fail', name, reason, isServerUrl: '', proxiedUrl: '' };
  }
}

// Unpublish dialog state
const ud = ref({ show: false, step: 'confirm', name: '' });

function openUnpublish(name) {
  openMenu.value = null;
  ud.value = { show: true, step: 'confirm', name };
}

function closeUd() {
  ud.value = { show: false, step: 'confirm', name: '' };
}

async function doUnpublish() {
  const name = ud.value.name;
  ud.value.step = 'loading';
  try {
    await unpublishTable(name);
    ud.value.step = 'success';
    await load();
  } catch (e) {
    // still show success — local record is removed regardless
    ud.value.step = 'success';
    await load();
  }
}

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
.danger-btn { background: rgba(248,81,73,0.1); border-color: #f85149; color: #f85149; font-weight: 600; }
.danger-btn:hover { background: rgba(248,81,73,0.2); }

/* ── Publish dialog ──────────────────────────────────────────── */
.pub-modal {
  text-align: center;
  padding: 32px 28px 24px;
  min-width: 340px;
}
.pub-icon-wrap {
  width: 56px; height: 56px;
  background: rgba(45,212,191,0.1);
  border-radius: 50%;
  display: flex; align-items: center; justify-content: center;
  margin: 0 auto 16px;
}
.pub-svg { width: 26px; height: 26px; }
.pub-spinner {
  width: 26px; height: 26px;
  border: 3px solid rgba(45,212,191,0.2);
  border-top-color: #2dd4bf;
  border-radius: 50%;
  animation: spin 0.7s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }
.result-icon { width: 64px; height: 64px; margin: 0 auto 16px; }
.result-icon svg { width: 64px; height: 64px; }
.iserver-info {
  background: rgba(45,212,191,0.06);
  border: 1px solid rgba(45,212,191,0.2);
  border-radius: 8px;
  padding: 12px 14px;
  margin: 0 0 18px;
  text-align: left;
}
.iserver-info-label {
  font-size: 11px;
  color: #2dd4bf;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.5px;
  margin-bottom: 8px;
}
.iserver-row {
  display: flex;
  gap: 8px;
  font-size: 12px;
  padding: 3px 0;
}
.iserver-key {
  flex: 0 0 80px;
  color: var(--text-muted);
}
.iserver-val {
  flex: 1;
  color: var(--text);
  word-break: break-all;
  font-family: monospace;
  font-size: 11px;
  cursor: pointer;
  padding: 3px 6px;
  border-radius: 4px;
  border: 1px solid transparent;
  transition: all 0.15s;
  position: relative;
}
.iserver-val:hover { background: rgba(255,255,255,0.06); border-color: rgba(45,212,191,0.3); }
.iserver-val.copied { background: rgba(45,212,191,0.15); border-color: #2dd4bf; color: #2dd4bf; }
.copy-hint {
  display: none;
  position: absolute;
  right: 6px;
  top: 50%;
  transform: translateY(-50%);
  font-size: 10px;
  color: var(--text-muted);
  font-family: sans-serif;
}
.iserver-val:hover .copy-hint { display: inline; }
.iserver-val.copied .copy-hint { display: inline; content: 'Copied!'; color: #2dd4bf; }
.iserver-val.copied::after { content: ' ✓ Copied!'; font-size: 10px; }
.fail-reason {
  font-size: 12px;
  color: #f85149;
  background: rgba(248,81,73,0.08);
  border: 1px solid rgba(248,81,73,0.2);
  border-radius: 8px;
  padding: 8px 12px;
  margin: 8px 0 0;
  word-break: break-word;
  text-align: left;
}

/* ── Service info card (publish success) ─────────────────────── */
.svc-info-card {
  margin: 14px 0 6px;
  border: 1px solid rgba(45,212,191,0.15);
  border-radius: 8px;
  overflow: hidden;
  text-align: left;
}
.svc-info-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 7px 10px;
  border-bottom: 1px solid rgba(255,255,255,0.05);
}
.svc-info-row:last-child { border-bottom: none; }
.svc-info-label {
  flex: 0 0 88px;
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
  padding-top: 2px;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.svc-info-val {
  flex: 1;
  font-size: 11px;
  font-family: monospace;
  color: var(--text);
  word-break: break-all;
  cursor: pointer;
  padding: 2px 5px;
  border-radius: 4px;
  border: 1px solid transparent;
  transition: all 0.15s;
  position: relative;
}
.svc-info-val:hover { background: rgba(255,255,255,0.05); border-color: rgba(45,212,191,0.3); }
.svc-info-val.copied { background: rgba(45,212,191,0.12); border-color: #2dd4bf; color: #2dd4bf; }
.svc-info-val .copy-hint { display: none; font-size: 9px; color: var(--text-muted); margin-left: 4px; font-family: sans-serif; }
.svc-info-val:hover .copy-hint { display: inline; }
.svc-info-val.copied::after { content: ' ✓'; }
.svc-info-hint {
  padding: 5px 10px 6px;
  font-size: 10px;
  color: var(--text-muted);
  background: rgba(45,212,191,0.05);
  border-top: 1px solid rgba(45,212,191,0.1);
}
.svc-info-hint strong { color: #2dd4bf; }

/* ── Copy button group (publish success) ─────────────────────── */
.copy-btn-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 14px 0 6px;
}
.copy-url-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  width: 100%;
  padding: 9px 14px;
  border-radius: 8px;
  border: 1px solid var(--panel-border);
  background: var(--panel);
  color: var(--text);
  font-size: 13px;
  font-family: inherit;
  cursor: pointer;
  transition: all 0.15s;
}
.copy-url-btn:hover { border-color: var(--accent); color: var(--accent); }
.copy-url-btn.copy-url-primary {
  background: rgba(45,212,191,0.08);
  border-color: rgba(45,212,191,0.35);
  color: #2dd4bf;
  font-weight: 600;
}
.copy-url-btn.copy-url-primary:hover { background: rgba(45,212,191,0.16); }

/* ── Publish badge ────────────────────────────────────────────── */
.pub-badge {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  font-size: 10px;
  font-weight: 700;
  padding: 3px 8px;
  border-radius: 20px;
  text-align: center;
  align-self: center;
}
.pub-ok   { background: rgba(63,185,80,0.12);  color: #3fb950; border: 1px solid rgba(63,185,80,0.25); }
.pub-fail { background: rgba(248,81,73,0.12);  color: #f85149; border: 1px solid rgba(248,81,73,0.25); }

/* ── Toast ───────────────────────────────────────────────────── */
.toast {
  position: fixed;
  bottom: 28px;
  right: 28px;
  z-index: 999;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 18px;
  border-radius: 10px;
  font-size: 14px;
  font-weight: 500;
  box-shadow: 0 8px 32px rgba(0,0,0,0.5);
  max-width: 380px;
}
.toast-ok  { background: #1a2e1a; border: 1px solid #3fb950; color: #3fb950; }
.toast-err { background: #2e1a1a; border: 1px solid #f85149; color: #f85149; }
.toast-close {
  background: none; border: none; color: inherit;
  cursor: pointer; font-size: 14px; padding: 0; flex-shrink: 0;
}
.toast-enter-active, .toast-leave-active { transition: all 0.25s ease; }
.toast-enter-from, .toast-leave-to { opacity: 0; transform: translateY(12px); }
</style>
