<template>
  <div class="admin-page">
    <div class="admin-header">
      <h1>Configuration</h1>
      <p class="admin-desc">iServer, iPortal, and PostGIS connection settings for the publish engine.</p>
    </div>

    <div v-if="loading" class="status-msg">Loading configuration…</div>
    <div v-else class="config-form">

      <!-- iServer -->
      <div class="config-section">
        <div class="section-header">
          <div class="section-icon">
            <svg viewBox="0 0 24 24" fill="none"><rect x="2" y="3" width="20" height="14" rx="2" stroke="#2dd4bf" stroke-width="1.8"/><path d="M8 21h8M12 17v4" stroke="#2dd4bf" stroke-width="1.8" stroke-linecap="round"/></svg>
          </div>
          <div>
            <div class="section-title">iServer Configuration</div>
            <div class="section-sub">SuperMap iServer connection for service publication</div>
          </div>
        </div>
        <div class="fields">
          <div class="field">
            <label>iServer URL</label>
            <input v-model="form.iserver_url" type="text" placeholder="http://172.29.160.1:8090/iserver" />
          </div>
          <div class="field">
            <label>Workspace Name</label>
            <input v-model="form.iserver_workspace" type="text" placeholder="Space_Analytic" />
          </div>
          <div class="field-row">
            <div class="field">
              <label>Username</label>
              <input v-model="form.iserver_username" type="text" placeholder="admin" />
            </div>
            <div class="field">
              <label>Password</label>
              <input v-model="form.iserver_password" type="password" placeholder="••••••••" />
            </div>
          </div>
        </div>
      </div>

      <!-- iPortal -->
      <div class="config-section">
        <div class="section-header">
          <div class="section-icon">
            <svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="9" stroke="#58a6ff" stroke-width="1.8"/><ellipse cx="12" cy="12" rx="4" ry="9" stroke="#58a6ff" stroke-width="1.8"/><path d="M3 12h18" stroke="#58a6ff" stroke-width="1.8" stroke-linecap="round"/></svg>
          </div>
          <div>
            <div class="section-title">iPortal Configuration</div>
            <div class="section-sub">SuperMap iPortal for service registration and discovery</div>
          </div>
        </div>
        <div class="fields">
          <div class="field">
            <label>iPortal URL</label>
            <input v-model="form.iportal_url" type="text" placeholder="http://172.29.160.1:8190/iportal" />
          </div>
          <div class="field-row">
            <div class="field">
              <label>Username</label>
              <input v-model="form.iportal_username" type="text" placeholder="mgt09" />
            </div>
            <div class="field">
              <label>Password</label>
              <input v-model="form.iportal_password" type="password" placeholder="••••••••" />
            </div>
          </div>
        </div>
      </div>

      <!-- PostGIS -->
      <div class="config-section">
        <div class="section-header">
          <div class="section-icon">
            <svg viewBox="0 0 24 24" fill="none"><ellipse cx="12" cy="6" rx="9" ry="3" stroke="#d29922" stroke-width="1.8"/><path d="M3 6v6c0 1.657 4.029 3 9 3s9-1.343 9-3V6" stroke="#d29922" stroke-width="1.8"/><path d="M3 12v6c0 1.657 4.029 3 9 3s9-1.343 9-3v-6" stroke="#d29922" stroke-width="1.8"/></svg>
          </div>
          <div>
            <div class="section-title">PostGIS Configuration</div>
            <div class="section-sub">PostgreSQL / PostGIS connection used for Data Resource publishing</div>
          </div>
        </div>
        <div class="fields">
          <div class="field-row">
            <div class="field" style="flex:2">
              <label>Host</label>
              <input v-model="form.pg_host" type="text" placeholder="localhost" />
            </div>
            <div class="field" style="flex:1">
              <label>Port</label>
              <input v-model.number="form.pg_port" type="number" placeholder="5432" />
            </div>
          </div>
          <div class="field-row">
            <div class="field">
              <label>Database</label>
              <input v-model="form.pg_database" type="text" placeholder="postgres" />
            </div>
            <div class="field">
              <label>Schema</label>
              <input v-model="form.pg_schema" type="text" placeholder="public" />
            </div>
          </div>
          <div class="field-row">
            <div class="field">
              <label>Username</label>
              <input v-model="form.pg_username" type="text" placeholder="postgres" />
            </div>
            <div class="field">
              <label>Password</label>
              <input v-model="form.pg_password" type="password" placeholder="••••••••" />
            </div>
          </div>
        </div>
      </div>

      <div class="form-footer">
        <p v-if="saveMsg" class="save-msg" :class="saveError ? 'error' : 'success'">{{ saveMsg }}</p>
        <button class="save-btn" :disabled="saving" @click="save">
          {{ saving ? 'Saving…' : 'Save Configuration' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue';
import { fetchPublishConfig, savePublishConfig } from '../api/client';

const loading = ref(true);
const saving  = ref(false);
const saveMsg = ref('');
const saveError = ref(false);

const form = ref({
  iserver_url: '',
  iserver_workspace: 'Space_Analytic',
  iserver_username: '',
  iserver_password: '',
  iportal_url: '',
  iportal_username: '',
  iportal_password: '',
  pg_host: 'localhost',
  pg_port: 5432,
  pg_database: '',
  pg_schema: 'public',
  pg_username: '',
  pg_password: '',
});

onMounted(async () => {
  try {
    const cfg = await fetchPublishConfig();
    Object.assign(form.value, cfg);
  } catch (e) {
    console.error('Failed to load config', e);
  } finally {
    loading.value = false;
  }
});

async function save() {
  saving.value = true;
  saveMsg.value = '';
  try {
    await savePublishConfig(form.value);
    saveMsg.value = 'Configuration saved successfully.';
    saveError.value = false;
  } catch (e) {
    saveMsg.value = e?.response?.data?.detail || e.message || 'Save failed';
    saveError.value = true;
  } finally {
    saving.value = false;
  }
}
</script>

<style scoped>
.admin-page { max-width: 780px; }

.admin-header {
  padding: 24px 0 20px;
  border-bottom: 1px solid #1e2832;
  margin-bottom: 28px;
}
.admin-header h1 { font-size: 22px; font-weight: 700; margin: 0 0 6px; }
.admin-desc { font-size: 14px; color: #8b949e; margin: 0; }

.config-section {
  background: #141b22;
  border: 1px solid #2a3640;
  border-radius: 14px;
  padding: 22px 24px;
  margin-bottom: 20px;
}

.section-header {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 20px;
}

.section-icon {
  width: 40px;
  height: 40px;
  background: rgba(255,255,255,0.04);
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.section-icon svg { width: 20px; height: 20px; }

.section-title { font-size: 15px; font-weight: 700; color: #e6edf3; }
.section-sub   { font-size: 12px; color: #8b949e; margin-top: 2px; }

.fields { display: flex; flex-direction: column; gap: 14px; }

.field-row { display: flex; gap: 14px; }
.field-row .field { flex: 1; }

.field { display: flex; flex-direction: column; gap: 6px; }
.field label { font-size: 12px; font-weight: 600; color: #8b949e; }

.field input {
  background: #0d1117;
  border: 1px solid #2a3640;
  border-radius: 8px;
  padding: 9px 12px;
  color: #e6edf3;
  font-size: 14px;
  font-family: inherit;
  transition: border-color 0.15s;
}
.field input:focus { outline: none; border-color: #2dd4bf; }
.field input::placeholder { color: #4a5568; }

.form-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 16px;
  padding-top: 8px;
}

.save-msg {
  font-size: 13px;
  margin: 0;
}
.save-msg.success { color: #3fb950; }
.save-msg.error   { color: #f85149; }

.save-btn {
  background: #2dd4bf;
  border: none;
  color: #0d1117;
  font-weight: 700;
  font-size: 14px;
  padding: 10px 24px;
  border-radius: 8px;
  cursor: pointer;
  font-family: inherit;
  transition: background 0.15s;
}
.save-btn:hover   { background: #26b9a6; }
.save-btn:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
