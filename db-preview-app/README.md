# DB Preview App

A small app to preview tables from a Postgres/PostGIS database: a dashboard card grid
listing all tables (like a dataset gallery), a paginated table viewer, and a map view
for tables with geometry/geography columns.

## Structure

- `backend/` — Node + Express API (talks to Postgres via `pg`)
- `frontend/` — Vue 3 + Vite app

## 1. Backend setup

```bash
cd backend
npm install
cp .env.example .env   # already created with defaults — edit if needed
npm start
```

Edit `.env` with your Postgres connection info:

```
PGHOST=localhost
PGPORT=5432
PGDATABASE=postgres
PGUSER=postgres
PGPASSWORD=postgres
PORT=3001
```

The API will run at `http://localhost:3001`.

### Endpoints

- `GET /api/tables` — list all tables in the `public` schema with column info,
  row counts, and whether they have geometry/geography columns (PostGIS).
- `GET /api/tables/:name?page=1&pageSize=50` — paginated rows for a table.
  Geometry columns are returned as GeoJSON strings.
- `GET /api/tables/:name/geojson?column=geom&limit=1000` — a GeoJSON
  FeatureCollection for a geometry/geography column, for map rendering.

## 2. Frontend setup

```bash
cd frontend
npm install
npm run dev
```

Open the printed local URL (usually `http://localhost:5173`). The Vite dev
server proxies `/api` requests to the backend at `http://localhost:3001`
(see `vite.config.js`).

## Notes

- The dashboard shows every table in the `public` schema as a card. Tables with
  a `geometry`/`geography` column get a "PostGIS" badge and a Map tab on their
  detail page.
- The map view uses Leaflet + OpenStreetMap tiles and renders up to 2000 features
  per table (configurable via the `limit` query param).
- For production, run `npm run build` in `frontend/` and serve the `dist/`
  folder behind whatever serves your backend, or update the API base URL.
