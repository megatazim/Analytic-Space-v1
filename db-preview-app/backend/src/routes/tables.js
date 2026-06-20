import express from 'express';
import { pool } from '../db.js';

const router = express.Router();

// ── Metadata table ────────────────────────────────────────────────────────────
// _md_meta tracks dateCreated / dateUpdated for every user table.
// It auto-initialises on startup and is updated by rename and future operations.
async function initMetaTable() {
  try {
    // Create table with nullable date columns (no default so unknown dates stay NULL)
    await pool.query(`
      CREATE TABLE IF NOT EXISTS _md_meta (
        table_name   TEXT PRIMARY KEY,
        date_created TIMESTAMPTZ,
        date_updated TIMESTAMPTZ
      )
    `);
    // If table existed with NOT NULL columns, make them nullable
    await pool.query(`ALTER TABLE _md_meta ALTER COLUMN date_created DROP NOT NULL`).catch(() => {});
    await pool.query(`ALTER TABLE _md_meta ALTER COLUMN date_updated DROP NOT NULL`).catch(() => {});
    await pool.query(`ALTER TABLE _md_meta ALTER COLUMN date_created DROP DEFAULT`).catch(() => {});
    await pool.query(`ALTER TABLE _md_meta ALTER COLUMN date_updated DROP DEFAULT`).catch(() => {});

    // Seed any tables not yet tracked — use NULL because we don't know the real date
    await pool.query(`
      INSERT INTO _md_meta (table_name, date_created, date_updated)
      SELECT c.relname, NULL, NULL
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
      WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname <> '_md_meta'
      ON CONFLICT (table_name) DO NOTHING
    `);

    console.log('[meta] _md_meta ready');
  } catch (e) {
    console.warn('[meta] Could not initialise _md_meta:', e.message);
  }
}

// Fire-and-forget on startup
initMetaTable();

async function touchMeta(tableName, { created = false } = {}) {
  try {
    if (created) {
      await pool.query(
        `INSERT INTO _md_meta (table_name, date_created, date_updated)
         VALUES ($1, NOW(), NOW())
         ON CONFLICT (table_name) DO UPDATE SET date_updated = NOW()`,
        [tableName]
      );
    } else {
      await pool.query(
        `INSERT INTO _md_meta (table_name, date_created, date_updated)
         VALUES ($1, NOW(), NOW())
         ON CONFLICT (table_name) DO UPDATE SET date_updated = NOW()`,
        [tableName]
      );
    }
  } catch { /* ignore */ }
}

// Cache the (slow, full-table-scan) SRID/extent detection per table+column so
// repeated map loads don't re-run ST_Extent over the whole table every time.
const geojsonMetaCache = new Map();

// Whitelist a table name against actual tables in the DB to avoid SQL injection
// since table/column identifiers can't be parameterized.
async function assertValidTable(tableName) {
  const result = await pool.query(
    `SELECT c.relname FROM pg_class c
     JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname = $1
       AND c.relname NOT IN ('smregister','smimgregister','smbandregister','smdatasourceinfo','smfieldinfo','smtoporelation','smtoporules','smuserinfo','smsequencemanage','smentityrelation','smpyramidcolumns','smgroupitems','smdatasetlock','smversions','smhistoricalmoments','smversiondtitems','smversionconflicts','smreplicas','smadditionalinfo','smdomains','smrangedomains','smcodedomains','smdomainfield','_md_meta','spatial_ref_sys')\``,
    [tableName]
  );
  if (result.rowCount === 0) {
    throw Object.assign(new Error('Table not found'), { status: 404 });
  }
}

// Look up the SRID of a geometry/geography column. Falls back to inspecting
// an actual row if it isn't registered in geometry_columns/geography_columns.
async function getColumnSrid(tableName, columnName) {
  try {
    const reg = await pool.query(
      `SELECT srid FROM (
         SELECT f_table_name AS table_name, f_geometry_column AS column_name, srid FROM geometry_columns
         UNION ALL
         SELECT f_table_name AS table_name, f_geography_column AS column_name, srid FROM geography_columns
       ) g
       WHERE g.table_name = $1 AND g.column_name = $2
       LIMIT 1`,
      [tableName, columnName]
    );
    if (reg.rowCount > 0 && reg.rows[0].srid) {
      return Number(reg.rows[0].srid);
    }
  } catch (e) {
    // ignore, fall through to row inspection
  }

  try {
    const row = await pool.query(
      `SELECT ST_SRID("${columnName}") AS srid FROM "${tableName}" WHERE "${columnName}" IS NOT NULL LIMIT 1`
    );
    if (row.rowCount > 0 && row.rows[0].srid) {
      return Number(row.rows[0].srid);
    }
  } catch (e) {
    // ignore
  }

  return 0;
}

// Some local/Esri SRIDs (e.g. SRID 104993, "GDM_2000_State_Cassini_Pahang")
// are registered in spatial_ref_sys with an EMPTY proj4text, so ST_Transform
// has no definition to work with and fails. These are Cassini-Soldner
// projections whose parameters are available in the srtext (WKT) column -
// build a proj4 string from those parameters on the fly.
const proj4Cache = new Map();

async function getCassiniProj4(srid) {
  if (proj4Cache.has(srid)) return proj4Cache.get(srid);

  const result = await pool.query(
    `SELECT srtext, proj4text FROM spatial_ref_sys WHERE srid = $1`,
    [srid]
  );
  if (result.rowCount === 0) {
    proj4Cache.set(srid, null);
    return null;
  }
  const { srtext, proj4text } = result.rows[0];
  if (proj4text && proj4text.trim()) {
    // Already has a usable proj4 definition - nothing to build.
    proj4Cache.set(srid, null);
    return null;
  }
  if (!srtext || !/Cassini/i.test(srtext)) {
    proj4Cache.set(srid, null);
    return null;
  }

  const num = (name) => {
    const m = srtext.match(new RegExp(`PARAMETER\\["${name}",([\\-0-9.eE]+)\\]`, 'i'));
    return m ? m[1] : null;
  };

  const lat0 = num('latitude_of_origin') || '0';
  const lon0 = num('central_meridian') || num('longitude_of_center') || '0';
  const x0 = num('false_easting') || '0';
  const y0 = num('false_northing') || '0';

  const proj4 = `+proj=cass +lat_0=${lat0} +lon_0=${lon0} +x_0=${x0} +y_0=${y0} +ellps=GRS80 +towgs84=0,0,0,0,0,0,0 +units=m +no_defs`;
  proj4Cache.set(srid, proj4);
  return proj4;
}

// Human-friendly label for common SRIDs
function sridLabel(srid) {
  if (!srid || srid === 0) return 'Unknown / unspecified';
  if (srid === 4326) return 'EPSG:4326 (WGS 84)';
  if (srid === 3857) return 'EPSG:3857 (Web Mercator)';
  return `EPSG:${srid}`;
}

// TEMP DEBUG: GET /api/tables/_debug/srid/:srid - inspect spatial_ref_sys entry
router.get('/_debug/srid/:srid', async (req, res, next) => {
  try {
    const srid = parseInt(req.params.srid, 10);
    const result = await pool.query(
      `SELECT srid, auth_name, auth_srid, proj4text, srtext FROM spatial_ref_sys WHERE srid = $1`,
      [srid]
    );
    res.json(result.rows[0] || { error: 'not found' });
  } catch (err) {
    next(err);
  }
});

// TEMP DEBUG: GET /api/tables/_debug/extent/:name/:column - raw coordinate extent
router.get('/_debug/extent/:name/:column', async (req, res, next) => {
  try {
    const { name, column } = req.params;
    await assertValidTable(name);
    const colInfo = await pool.query(
      `SELECT udt_name FROM information_schema.columns WHERE table_schema='public' AND table_name=$1 AND column_name=$2`,
      [name, column]
    );
    if (colInfo.rowCount === 0) return res.status(404).json({ error: 'column not found' });
    const udt = colInfo.rows[0].udt_name;
    const expr = udt === 'geography' ? `"${column}"::geometry` : `"${column}"`;
    const srid = await getColumnSrid(name, column);
    const extentResult = await pool.query(
      `SELECT ST_XMin(e) AS xmin, ST_XMax(e) AS xmax, ST_YMin(e) AS ymin, ST_YMax(e) AS ymax
       FROM (SELECT ST_Extent(${expr}) AS e FROM "${name}") t`
    );
    res.json({ srid, extent: extentResult.rows[0] });
  } catch (err) {
    next(err);
  }
});

// GET /api/tables - list all tables in public schema with metadata
router.get('/', async (req, res, next) => {
  try {
    // Auto-register any new tables not yet in _md_meta.
    // date_created = NOW() is correct here: these are tables uploaded since the last
    // server start, so NOW() is the closest timestamp we have to the actual upload time.
    await pool.query(`
      INSERT INTO _md_meta (table_name, date_created, date_updated)
      SELECT c.relname, NOW(), NOW()
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
      WHERE n.nspname = 'public' AND c.relkind = 'r'
        AND c.relname NOT IN ('smregister','smimgregister','smbandregister','smdatasourceinfo','smfieldinfo','smtoporelation','smtoporules','smuserinfo','smsequencemanage','smentityrelation','smpyramidcolumns','smgroupitems','smdatasetlock','smversions','smhistoricalmoments','smversiondtitems','smversionconflicts','smreplicas','smadditionalinfo','smdomains','smrangedomains','smcodedomains','smdomainfield','_md_meta','spatial_ref_sys')
        AND NOT EXISTS (SELECT 1 FROM _md_meta m WHERE m.table_name = c.relname)
    `).catch(() => {});

    const tablesResult = await pool.query(`
      SELECT
        c.relname AS table_name,
        m.date_created,
        m.date_updated
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
      LEFT JOIN _md_meta m ON m.table_name = c.relname
      WHERE n.nspname = 'public' AND c.relkind = 'r'
        AND c.relname NOT IN ('smregister','smimgregister','smbandregister','smdatasourceinfo','smfieldinfo','smtoporelation','smtoporules','smuserinfo','smsequencemanage','smentityrelation','smpyramidcolumns','smgroupitems','smdatasetlock','smversions','smhistoricalmoments','smversiondtitems','smversionconflicts','smreplicas','smadditionalinfo','smdomains','smrangedomains','smcodedomains','smdomainfield','_md_meta','spatial_ref_sys')
      ORDER BY c.oid DESC
    `);

    const tables = [];

    for (const row of tablesResult.rows) {
      const tableName   = row.table_name;
      const dateCreated = row.date_created ?? null;
      const dateUpdated = row.date_updated ?? row.date_created ?? null;

      const columnsResult = await pool.query(
        `SELECT column_name, data_type, udt_name
         FROM information_schema.columns
         WHERE table_schema = 'public' AND table_name = $1
         ORDER BY ordinal_position`,
        [tableName]
      );

      const geometryColumnRows = columnsResult.rows.filter(
        (c) => c.udt_name === 'geometry' || c.udt_name === 'geography'
      );

      const geometryColumns = [];
      for (const c of geometryColumnRows) {
        const srid = await getColumnSrid(tableName, c.column_name);
        geometryColumns.push({
          name: c.column_name,
          srid,
          label: sridLabel(srid),
        });
      }

      let rowCount = 0;
      try {
        const countResult = await pool.query(
          `SELECT COUNT(*)::bigint AS count FROM "${tableName}"`
        );
        rowCount = Number(countResult.rows[0].count);
      } catch (e) {
        rowCount = 0;
      }

      let sizeBytes = 0;
      try {
        const sizeResult = await pool.query(
          `SELECT pg_total_relation_size($1::text) AS size`,
          [`"${tableName}"`]
        );
        sizeBytes = Number(sizeResult.rows[0].size);
      } catch (e) {
        sizeBytes = 0;
      }

      tables.push({
        name: tableName,
        columns: columnsResult.rows.map((c) => ({
          name: c.column_name,
          type: c.data_type,
          udtName: c.udt_name,
        })),
        rowCount,
        sizeBytes,
        hasGeometry: geometryColumns.length > 0,
        geometryColumns,
        dateCreated,
        dateUpdated,
      });
    }

    res.json({ tables });
  } catch (err) {
    next(err);
  }
});

// GET /api/tables/:name - paginated rows for a table
router.get('/:name', async (req, res, next) => {
  try {
    const { name } = req.params;
    await assertValidTable(name);

    const page = Math.max(1, parseInt(req.query.page, 10) || 1);
    const pageSize = Math.min(200, Math.max(1, parseInt(req.query.pageSize, 10) || 25));
    const offset = (page - 1) * pageSize;

    const columnsResult = await pool.query(
      `SELECT column_name, data_type, udt_name
       FROM information_schema.columns
       WHERE table_schema = 'public' AND table_name = $1
       ORDER BY ordinal_position`,
      [name]
    );

    // Replace geometry/geography columns with a short GeoJSON-type summary
    // (not the full geometry) to keep table rows lightweight.
    const selectParts = columnsResult.rows.map((c) => {
      if (c.udt_name === 'geometry' || c.udt_name === 'geography') {
        return `ST_GeometryType("${c.column_name}") AS "${c.column_name}"`;
      }
      return `"${c.column_name}"`;
    });

    const countResult = await pool.query(`SELECT COUNT(*)::bigint AS count FROM "${name}"`);
    const totalRows = Number(countResult.rows[0].count);

    const dataResult = await pool.query(
      `SELECT ${selectParts.join(', ')} FROM "${name}" LIMIT $1 OFFSET $2`,
      [pageSize, offset]
    );

    // SRID info for geometry/geography columns
    const geomCols = columnsResult.rows.filter(
      (c) => c.udt_name === 'geometry' || c.udt_name === 'geography'
    );
    const sridMap = {};
    for (const c of geomCols) {
      const srid = await getColumnSrid(name, c.column_name);
      sridMap[c.column_name] = { srid, label: sridLabel(srid) };
    }

    let dateCreated = null, dateUpdated = null;
    try {
      const metaRes = await pool.query(
        `SELECT date_created, date_updated FROM _md_meta WHERE table_name = $1`,
        [name]
      );
      dateCreated = metaRes.rows[0]?.date_created ?? null;
      dateUpdated = metaRes.rows[0]?.date_updated ?? null;
    } catch { /* ignore */ }

    res.json({
      table: name,
      columns: columnsResult.rows.map((c) => ({
        name: c.column_name,
        type: c.data_type,
        udtName: c.udt_name,
        ...(sridMap[c.column_name] ? { srid: sridMap[c.column_name].srid, sridLabel: sridMap[c.column_name].label } : {}),
      })),
      rows: dataResult.rows,
      page,
      pageSize,
      totalRows,
      totalPages: Math.ceil(totalRows / pageSize),
      dateCreated,
      dateUpdated,
    });
  } catch (err) {
    next(err);
  }
});

// GET /api/tables/:name/bounds - WGS84 bounding box for a geometry column
// Used by the dashboard to generate Mapbox static-image thumbnails.
const boundsCache = new Map();
router.get('/:name/bounds', async (req, res, next) => {
  try {
    const { name } = req.params;
    await assertValidTable(name);

    if (boundsCache.has(name)) return res.json(boundsCache.get(name));

    const colResult = await pool.query(
      `SELECT column_name, udt_name FROM information_schema.columns
       WHERE table_schema='public' AND table_name=$1
       AND udt_name IN ('geometry','geography')
       LIMIT 1`,
      [name]
    );
    if (colResult.rowCount === 0) return res.json({ bounds: null });

    const col = colResult.rows[0].column_name;
    const udt = colResult.rows[0].udt_name;
    const srid = await getColumnSrid(name, col);

    const extExpr = udt === 'geography' ? `"${col}"::geometry` : `"${col}"`;
    const extResult = await pool.query(
      `SELECT ST_XMin(e) xmin, ST_XMax(e) xmax, ST_YMin(e) ymin, ST_YMax(e) ymax
       FROM (SELECT ST_Extent(${extExpr}) e FROM "${name}") t`
    );
    const ext = extResult.rows[0];
    if (ext.xmin === null) return res.json({ bounds: null });

    let bounds;
    const looksLikeDeg = ext.xmin >= -180 && ext.xmax <= 180 && ext.ymin >= -90 && ext.ymax <= 90;
    if (looksLikeDeg || srid === 4326 || udt === 'geography') {
      bounds = { west: ext.xmin, south: ext.ymin, east: ext.xmax, north: ext.ymax };
    } else if (srid && srid !== 0) {
      // Transform extent corners to 4326 via PostGIS
      const tr = await pool.query(
        `SELECT ST_X(p) lon, ST_Y(p) lat FROM (
          SELECT ST_Transform(ST_SetSRID(ST_MakePoint($1,$3),${srid}),4326) p UNION ALL
          SELECT ST_Transform(ST_SetSRID(ST_MakePoint($2,$4),${srid}),4326) p
         ) t`,
        [ext.xmin, ext.xmax, ext.ymin, ext.ymax]
      );
      const lons = tr.rows.map(r => r.lon), lats = tr.rows.map(r => r.lat);
      bounds = { west: Math.min(...lons), east: Math.max(...lons), south: Math.min(...lats), north: Math.max(...lats) };
    } else {
      bounds = null;
    }

    const payload = { bounds };
    boundsCache.set(name, payload);
    res.json(payload);
  } catch (err) {
    next(err);
  }
});

// Cache full geojson responses in memory for a short time - the heavy
// transform/simplify/aggregation work only needs to happen once per
// table+params, and subsequent tab switches/reloads are then instant.
const geojsonResponseCache = new Map();
const GEOJSON_CACHE_TTL_MS = 5 * 60 * 1000;

// GET /api/tables/:name/geojson - GeoJSON FeatureCollection for a geometry column
router.get('/:name/geojson', async (req, res, next) => {
  try {
    const { name } = req.params;
    await assertValidTable(name);

    const cacheKey = JSON.stringify({ name, ...req.query });
    const cached = geojsonResponseCache.get(cacheKey);
    if (cached && Date.now() - cached.time < GEOJSON_CACHE_TTL_MS) {
      return res.json(cached.data);
    }

    const columnsResult = await pool.query(
      `SELECT column_name, udt_name
       FROM information_schema.columns
       WHERE table_schema = 'public' AND table_name = $1`,
      [name]
    );

    const geomColumns = columnsResult.rows.filter(
      (c) => c.udt_name === 'geometry' || c.udt_name === 'geography'
    );

    if (geomColumns.length === 0) {
      return res.status(400).json({ error: 'Table has no geometry/geography column' });
    }

    const geomColumn = req.query.column || geomColumns[0].column_name;
    if (!geomColumns.some((c) => c.column_name === geomColumn)) {
      return res.status(400).json({ error: 'Invalid geometry column' });
    }

    // Allow loading the whole table for the map, but keep geometries
    // simplified so the payload/render stays light on large tables.
    const limit = Math.min(50000, Math.max(1, parseInt(req.query.limit, 10) || 5000));
    const simplifyTolerance = Math.max(0, parseFloat(req.query.simplify) || 0.0001);

    const colType = geomColumns.find((c) => c.column_name === geomColumn).udt_name;

    // SRID/extent detection requires a full-table scan (ST_Extent) - cache the
    // result per table+column so repeated map loads are fast.
    const metaCacheKey = `${name}.${geomColumn}`;
    let srid;
    let coordsLookLikeDegrees;
    if (geojsonMetaCache.has(metaCacheKey)) {
      ({ srid, coordsLookLikeDegrees } = geojsonMetaCache.get(metaCacheKey));
    } else {
      srid = await getColumnSrid(name, geomColumn);

      // Some datasets have a registered SRID (e.g. 3857) but the stored
      // coordinates are actually already plain lon/lat degrees. Transforming
      // those as if they were Web Mercator meters collapses everything near
      // (0, 0). Check the actual coordinate extent and, if it already looks
      // like lon/lat, skip the transform and just relabel as WGS84.
      coordsLookLikeDegrees = false;
      try {
        const extentExpr = colType === 'geography' ? `"${geomColumn}"::geometry` : `"${geomColumn}"`;
        const extentResult = await pool.query(
          `SELECT ST_XMin(e) AS xmin, ST_XMax(e) AS xmax, ST_YMin(e) AS ymin, ST_YMax(e) AS ymax
           FROM (SELECT ST_Extent(${extentExpr}) AS e FROM "${name}") t`
        );
        const ext = extentResult.rows[0];
        if (
          ext.xmin !== null &&
          ext.xmin >= -180 && ext.xmax <= 180 &&
          ext.ymin >= -90 && ext.ymax <= 90
        ) {
          coordsLookLikeDegrees = true;
        }
      } catch (e) {
        // ignore, fall back to SRID-based logic below
      }

      geojsonMetaCache.set(metaCacheKey, { srid, coordsLookLikeDegrees });
    }

    // Some SRIDs (e.g. 104993) have an empty proj4text in spatial_ref_sys -
    // build one from the srtext WKT (Cassini-Soldner) if possible.
    const cassiniProj4 = srid ? await getCassiniProj4(srid) : null;

    // Reproject to WGS84 (4326) for the map if the column is in another SRID.
    // Geography columns are always stored as WGS84 internally.
    let geomExpr = `"${geomColumn}"`;
    if (colType === 'geography') {
      geomExpr = `"${geomColumn}"::geometry`;
    } else if (coordsLookLikeDegrees) {
      geomExpr = `ST_SetSRID("${geomColumn}", 4326)`;
    } else if (cassiniProj4) {
      geomExpr = `ST_Transform(ST_SetSRID("${geomColumn}", ${srid}), '${cassiniProj4}', 4326)`;
    } else if (srid && srid !== 4326 && srid !== 0) {
      geomExpr = `ST_Transform("${geomColumn}", 4326)`;
    } else {
      geomExpr = `ST_SetSRID("${geomColumn}", 4326)`;
    }

    // If we detected the data is really in degrees, report the effective
    // SRID as 4326 to the frontend regardless of what was registered.
    const effectiveSrid = coordsLookLikeDegrees ? 4326 : srid;
    const effectiveSridLabel = coordsLookLikeDegrees ? sridLabel(4326) : sridLabel(srid);

    // Simplify to reduce payload size for dense polygons/lines (skip for points).
    // Plain ST_Simplify (not PreserveTopology) is noticeably faster for map
    // previews where minor topology artifacts don't matter.
    const simplifiedExpr = `ST_Simplify(${geomExpr}, ${simplifyTolerance})`;

    // The map preview doesn't render attribute popups, and serializing all
    // ~50+ columns via to_jsonb(t) for tens of thousands of rows is by far
    // the most expensive part of this query/payload. Skip properties by
    // default; pass ?properties=true to include them.
    const includeProperties = req.query.properties === 'true';
    let propsExpr = `'{}'::jsonb`;
    if (includeProperties) {
      const otherColumns = columnsResult.rows
        .filter((c) => c.column_name !== geomColumn)
        .map((c) => `"${c.column_name}"`);
      propsExpr = otherColumns.length > 0 ? `to_jsonb(t) - '${geomColumn}'` : `'{}'::jsonb`;
    }

    const query = `
      SELECT jsonb_build_object(
        'type', 'FeatureCollection',
        'crs', jsonb_build_object('type', 'name', 'properties', jsonb_build_object('name', 'EPSG:4326')),
        'srid', ${effectiveSrid},
        'sridLabel', $1::text,
        'features', COALESCE(jsonb_agg(
          jsonb_build_object(
            'type', 'Feature',
            'geometry', ST_AsGeoJSON(${simplifiedExpr}, 6)::jsonb,
            'properties', (${propsExpr})
          )
        ), '[]'::jsonb)
      ) AS geojson
      FROM (SELECT ${includeProperties ? '*' : `"${geomColumn}"`} FROM "${name}" WHERE "${geomColumn}" IS NOT NULL LIMIT ${limit}) t
    `;

    try {
      const result = await pool.query(query, [effectiveSridLabel]);
      const geojson = result.rows[0].geojson;
      geojsonResponseCache.set(cacheKey, { data: geojson, time: Date.now() });
      res.json(geojson);
    } catch (err) {
      // PROJ can fail with "No inverse operation (4098)" for some
      // local/Esri SRIDs whose spatial_ref_sys proj4 definition has no
      // working inverse transform. Surface this as a friendly, non-500
      // response so the frontend can show a clear message instead of
      // breaking the table view.
      if (/inverse operation/i.test(err.message)) {
        return res.status(200).json({
          type: 'FeatureCollection',
          srid: srid,
          sridLabel: sridLabel(srid),
          features: [],
          error: `Unable to reproject geometry from EPSG:${srid} to WGS84 for map preview (PROJ has no inverse transform for this projection). The data itself is unaffected.`,
        });
      }
      throw err;
    }
  } catch (err) {
    next(err);
  }
});

// PATCH /api/tables/:name/rename - rename a table in the DB
router.patch('/:name/rename', async (req, res, next) => {
  try {
    const { name } = req.params;
    const { newName } = req.body;
    if (!newName || typeof newName !== 'string') {
      return res.status(400).json({ error: 'newName is required' });
    }
    const safeName = newName.trim().replace(/[^a-zA-Z0-9_]/g, '_');
    if (!safeName) return res.status(400).json({ error: 'Invalid table name' });
    await assertValidTable(name);
    await pool.query(`ALTER TABLE "${name}" RENAME TO "${safeName}"`);
    // Update metadata: rename the row and set date_updated
    await pool.query(
      `UPDATE _md_meta SET table_name = $2, date_updated = NOW() WHERE table_name = $1`,
      [name, safeName]
    );
    boundsCache.delete(name);
    geojsonMetaCache.forEach((_, key) => { if (key.startsWith(`${name}.`)) geojsonMetaCache.delete(key); });
    res.json({ success: true, newName: safeName });
  } catch (err) { next(err); }
});

export default router;
