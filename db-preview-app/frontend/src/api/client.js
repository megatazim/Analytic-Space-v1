import axios from 'axios';

const api = axios.create({
  baseURL: '/api',
});

export function fetchTables() {
  return api.get('/tables').then((r) => r.data.tables);
}

export function fetchTableData(name, { page = 1, pageSize = 50 } = {}) {
  return api.get(`/tables/${encodeURIComponent(name)}`, { params: { page, pageSize } }).then((r) => r.data);
}

export function fetchTableBounds(name) {
  return api.get(`/tables/${encodeURIComponent(name)}/bounds`).then((r) => r.data.bounds);
}

export function renameTable(oldName, newName) {
  return api.patch(`/tables/${encodeURIComponent(oldName)}/rename`, { newName }).then((r) => r.data);
}

export function fetchTableGeoJson(name, { column, limit, onProgress } = {}) {
  return api
    .get(`/tables/${encodeURIComponent(name)}/geojson`, {
      params: { column, limit },
      onDownloadProgress: onProgress
        ? (e) => {
            const percent = e.total ? Math.round((e.loaded / e.total) * 100) : null;
            onProgress(percent, e.loaded);
          }
        : undefined,
    })
    .then((r) => r.data);
}

export function publishTable(name) {
  return api.post(`/tables/${encodeURIComponent(name)}/publish`).then((r) => r.data);
}

export function unpublishTable(name) {
  return api.post(`/tables/${encodeURIComponent(name)}/unpublish`).then((r) => r.data);
}

export default api;
