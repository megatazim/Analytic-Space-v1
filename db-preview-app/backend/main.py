"""
DB_View — FastAPI backend
Replaces the previous Node.js/Express server.
Run: uvicorn main:app --host 0.0.0.0 --port 3001 --reload
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import time
from contextlib import asynccontextmanager
from typing import Optional

import asyncpg
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

load_dotenv()

# ── Database pool ─────────────────────────────────────────────────────────────

pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    if pool is None:
        raise RuntimeError("DB pool not initialised")
    return pool


# ── _md_meta bootstrap ────────────────────────────────────────────────────────

async def init_meta_table(conn: asyncpg.Connection) -> None:
    try:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS _md_meta (
                table_name   TEXT PRIMARY KEY,
                date_created TIMESTAMPTZ,
                date_updated TIMESTAMPTZ
            )
        """)
        for stmt in [
            "ALTER TABLE _md_meta ALTER COLUMN date_created DROP NOT NULL",
            "ALTER TABLE _md_meta ALTER COLUMN date_updated DROP NOT NULL",
            "ALTER TABLE _md_meta ALTER COLUMN date_created DROP DEFAULT",
            "ALTER TABLE _md_meta ALTER COLUMN date_updated DROP DEFAULT",
        ]:
            try:
                await conn.execute(stmt)
            except Exception:
                pass

        # Seed any untracked tables with NULL dates — DO NOTHING means we never
        # overwrite dates that were already properly recorded by the listing route.
        await conn.execute("""
            INSERT INTO _md_meta (table_name, date_created, date_updated)
            SELECT c.relname, NULL, NULL
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname <> '_md_meta'
            ON CONFLICT (table_name) DO NOTHING
        """)

        print("[meta] _md_meta ready")
    except Exception as exc:
        print(f"[meta] Could not initialise _md_meta: {exc}")


# ── App lifespan ──────────────────────────────────────────────────────────────

async def _init_conn(conn: asyncpg.Connection) -> None:
    """Register JSON codecs on every pool connection so jsonb is decoded to Python dicts."""
    await conn.set_type_codec("json",  encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(
        host=os.getenv("PGHOST", "localhost"),
        port=int(os.getenv("PGPORT", "5432")),
        database=os.getenv("PGDATABASE", "postgres"),
        user=os.getenv("PGUSER", "postgres"),
        password=os.getenv("PGPASSWORD", "postgres"),
        min_size=2,
        max_size=10,
        init=_init_conn,
    )
    async with pool.acquire() as conn:
        await init_meta_table(conn)
    yield
    await pool.close()


# ── FastAPI app ───────────────────────────────────────────────────────────────

app = FastAPI(title="DB_View API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── In-memory caches ──────────────────────────────────────────────────────────

bounds_cache: dict = {}
geojson_meta_cache: dict = {}
geojson_response_cache: dict = {}
GEOJSON_CACHE_TTL = 5 * 60  # seconds
proj4_cache: dict = {}

# ── Helpers ───────────────────────────────────────────────────────────────────

# Exact SuperMap system table names to hide (NOT a prefix filter — user tables
# like "smpdn_bandar_10" must not be caught by a broad sm% pattern)
SM_SYSTEM_TABLES = (
    "smregister", "smimgregister", "smbandregister", "smdatasourceinfo",
    "smfieldinfo", "smtoporelation", "smtoporules", "smuserinfo",
    "smsequencemanage", "smentityrelation", "smpyramidcolumns", "smgroupitems",
    "smdatasetlock", "smversions", "smhistoricalmoments", "smversiondtitems",
    "smversionconflicts", "smreplicas", "smadditionalinfo", "smdomains",
    "smrangedomains", "smcodedomains", "smdomainfield",
    "_md_meta", "spatial_ref_sys",
)

SM_SYSTEM_TABLES_SQL = ", ".join(f"'{t}'" for t in SM_SYSTEM_TABLES)


async def assert_valid_table(name: str) -> None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(f"""
            SELECT c.relname FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname = $1
              AND c.relname NOT IN ({SM_SYSTEM_TABLES_SQL})
        """, name)
    if not row:
        raise HTTPException(status_code=404, detail="Table not found")


def srid_label(srid: int) -> str:
    if not srid or srid == 0:
        return "Unknown / unspecified"
    if srid == 4326:
        return "EPSG:4326 (WGS 84)"
    if srid == 3857:
        return "EPSG:3857 (Web Mercator)"
    return f"EPSG:{srid}"


async def get_column_srid(conn: asyncpg.Connection, table_name: str, col_name: str) -> int:
    try:
        row = await conn.fetchrow("""
            SELECT srid FROM (
                SELECT f_table_name AS t, f_geometry_column AS c, srid FROM geometry_columns
                UNION ALL
                SELECT f_table_name, f_geography_column, srid FROM geography_columns
            ) g WHERE g.t = $1 AND g.c = $2 LIMIT 1
        """, table_name, col_name)
        if row and row["srid"]:
            return int(row["srid"])
    except Exception:
        pass
    try:
        row = await conn.fetchrow(
            f'SELECT ST_SRID("{col_name}") AS srid FROM "{table_name}" WHERE "{col_name}" IS NOT NULL LIMIT 1'
        )
        if row and row["srid"]:
            return int(row["srid"])
    except Exception:
        pass
    return 0


async def get_cassini_proj4(conn: asyncpg.Connection, srid: int) -> str | None:
    if srid in proj4_cache:
        return proj4_cache[srid]
    row = await conn.fetchrow(
        "SELECT srtext, proj4text FROM spatial_ref_sys WHERE srid = $1", srid
    )
    if not row:
        proj4_cache[srid] = None
        return None
    srtext = row["srtext"] or ""
    proj4text = (row["proj4text"] or "").strip()
    if proj4text:
        proj4_cache[srid] = None
        return None
    if "Cassini" not in srtext:
        proj4_cache[srid] = None
        return None

    def num(param: str) -> str:
        m = re.search(rf'PARAMETER\["{param}",([^\]]+)\]', srtext, re.I)
        return m.group(1) if m else "0"

    lat0 = num("latitude_of_origin")
    lon0 = num("central_meridian") or num("longitude_of_center")
    x0 = num("false_easting")
    y0 = num("false_northing")
    proj4 = f"+proj=cass +lat_0={lat0} +lon_0={lon0} +x_0={x0} +y_0={y0} +ellps=GRS80 +towgs84=0,0,0,0,0,0,0 +units=m +no_defs"
    proj4_cache[srid] = proj4
    return proj4


def serialize_value(v):
    """Convert asyncpg-returned values to JSON-safe types."""
    if v is None:
        return None
    if isinstance(v, (str, int, float, bool)):
        return v
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


# ── Routes ────────────────────────────────────────────────────────────────────

@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/debug/tables")
async def debug_tables():
    """Shows ALL tables in public schema with no filters — for diagnosing missing tables."""
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT
                c.relname AS name,
                c.oid,
                CASE WHEN c.relname LIKE 'sm%%' THEN true ELSE false END AS filtered_sm,
                CASE WHEN c.relname IN ('_md_meta','spatial_ref_sys') THEN true ELSE false END AS filtered_system,
                EXISTS (SELECT 1 FROM _md_meta m WHERE m.table_name = c.relname) AS in_meta
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r'
            ORDER BY c.oid DESC
        """)
        return {
            "total": len(rows),
            "tables": [dict(r) for r in rows],
        }


@app.get("/api/tables")
async def list_tables():
    async with pool.acquire() as conn:
        # Auto-register newly uploaded tables
        try:
            await conn.execute(f"""
                INSERT INTO _md_meta (table_name, date_created, date_updated)
                SELECT c.relname, NOW(), NOW()
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'r'
                  AND c.relname NOT IN ({SM_SYSTEM_TABLES_SQL})
                  AND NOT EXISTS (SELECT 1 FROM _md_meta m WHERE m.table_name = c.relname)
            """)
        except Exception:
            pass

        rows = await conn.fetch(f"""
            SELECT c.relname AS table_name, m.date_created, m.date_updated
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN _md_meta m ON m.table_name = c.relname
            WHERE n.nspname = 'public' AND c.relkind = 'r'
              AND c.relname NOT IN ({SM_SYSTEM_TABLES_SQL})
            ORDER BY c.oid DESC
        """)

        tables = []
        for row in rows:
            name = row["table_name"]
            date_created = row["date_created"].isoformat() if row["date_created"] else None
            date_updated = row["date_updated"].isoformat() if row["date_updated"] else None

            columns = await conn.fetch("""
                SELECT column_name, data_type, udt_name
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = $1
                ORDER BY ordinal_position
            """, name)

            geometry_columns = []
            for col in columns:
                if col["udt_name"] in ("geometry", "geography"):
                    srid = await get_column_srid(conn, name, col["column_name"])
                    geometry_columns.append({
                        "name": col["column_name"],
                        "srid": srid,
                        "label": srid_label(srid),
                    })

            row_count = 0
            try:
                cr = await conn.fetchrow(f'SELECT COUNT(*)::bigint AS c FROM "{name}"')
                row_count = int(cr["c"])
            except Exception:
                pass

            size_bytes = 0
            try:
                sr = await conn.fetchrow(
                    "SELECT pg_total_relation_size($1::text) AS s", f'"{name}"'
                )
                size_bytes = int(sr["s"])
            except Exception:
                pass

            tables.append({
                "name": name,
                "columns": [
                    {"name": c["column_name"], "type": c["data_type"], "udtName": c["udt_name"]}
                    for c in columns
                ],
                "rowCount": row_count,
                "sizeBytes": size_bytes,
                "hasGeometry": len(geometry_columns) > 0,
                "geometryColumns": geometry_columns,
                "dateCreated": date_created,
                "dateUpdated": date_updated,
            })

    return {"tables": tables}


@app.get("/api/tables/{name}")
async def get_table(
    name: str,
    page: int = Query(1, ge=1),
    pageSize: int = Query(25, ge=1, le=200),
):
    await assert_valid_table(name)
    offset = (page - 1) * pageSize

    async with pool.acquire() as conn:
        meta = await conn.fetchrow(
            "SELECT date_created, date_updated FROM _md_meta WHERE table_name = $1", name
        )
        date_created = meta["date_created"].isoformat() if meta and meta["date_created"] else None
        date_updated = meta["date_updated"].isoformat() if meta and meta["date_updated"] else None

        columns = await conn.fetch("""
            SELECT column_name, data_type, udt_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = $1
            ORDER BY ordinal_position
        """, name)

        srid_map = {}
        geometry_columns_info = []
        for col in columns:
            if col["udt_name"] in ("geometry", "geography"):
                srid = await get_column_srid(conn, name, col["column_name"])
                srid_map[col["column_name"]] = {"srid": srid, "label": srid_label(srid)}
                geometry_columns_info.append({
                    "name": col["column_name"], "srid": srid, "label": srid_label(srid)
                })

        total_rows = 0
        try:
            tr = await conn.fetchrow(f'SELECT COUNT(*)::bigint AS c FROM "{name}"')
            total_rows = int(tr["c"])
        except Exception:
            pass

        # Geometry columns → show type string instead of raw WKB
        select_parts = []
        for col in columns:
            cn = col["column_name"]
            if col["udt_name"] in ("geometry", "geography"):
                select_parts.append(f'ST_GeometryType("{cn}") AS "{cn}"')
            else:
                select_parts.append(f'"{cn}"')

        data_rows = await conn.fetch(
            f'SELECT {", ".join(select_parts)} FROM "{name}" LIMIT $1 OFFSET $2',
            pageSize, offset,
        )

        rows_list = []
        for dr in data_rows:
            rows_list.append({k: serialize_value(v) for k, v in dict(dr).items()})

    return {
        "table": name,
        "columns": [
            {
                "name": c["column_name"],
                "type": c["data_type"],
                "udtName": c["udt_name"],
                **({"srid": srid_map[c["column_name"]]["srid"],
                    "sridLabel": srid_map[c["column_name"]]["label"]}
                   if c["column_name"] in srid_map else {}),
            }
            for c in columns
        ],
        "rows": rows_list,
        "page": page,
        "pageSize": pageSize,
        "totalRows": total_rows,
        "totalPages": max(1, -(-total_rows // pageSize)),  # ceiling division
        "geometryColumns": geometry_columns_info,
        "dateCreated": date_created,
        "dateUpdated": date_updated,
    }


@app.get("/api/tables/{name}/bounds")
async def get_bounds(name: str):
    await assert_valid_table(name)

    if name in bounds_cache:
        return bounds_cache[name]

    async with pool.acquire() as conn:
        col_row = await conn.fetchrow("""
            SELECT column_name, udt_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = $1
              AND udt_name IN ('geometry', 'geography')
            ORDER BY ordinal_position LIMIT 1
        """, name)

        if not col_row:
            return {"bounds": None}

        col = col_row["column_name"]
        udt = col_row["udt_name"]
        srid = await get_column_srid(conn, name, col)
        ext_expr = f'"{col}"::geometry' if udt == "geography" else f'"{col}"'

        ext = await conn.fetchrow(
            f'SELECT ST_XMin(e) xmin, ST_XMax(e) xmax, ST_YMin(e) ymin, ST_YMax(e) ymax'
            f' FROM (SELECT ST_Extent({ext_expr}) e FROM "{name}") t'
        )
        if ext["xmin"] is None:
            return {"bounds": None}

        xmin, xmax, ymin, ymax = float(ext["xmin"]), float(ext["xmax"]), float(ext["ymin"]), float(ext["ymax"])
        looks_like_deg = xmin >= -180 and xmax <= 180 and ymin >= -90 and ymax <= 90

        if looks_like_deg or srid == 4326 or udt == "geography":
            bounds = {"west": xmin, "south": ymin, "east": xmax, "north": ymax}
        elif srid and srid != 0:
            tr = await conn.fetch(
                f"SELECT ST_X(p) lon, ST_Y(p) lat FROM ("
                f"  SELECT ST_Transform(ST_SetSRID(ST_MakePoint($1,$3),{srid}),4326) p"
                f"  UNION ALL"
                f"  SELECT ST_Transform(ST_SetSRID(ST_MakePoint($2,$4),{srid}),4326) p"
                f") t",
                xmin, xmax, ymin, ymax,
            )
            lons = [float(r["lon"]) for r in tr]
            lats = [float(r["lat"]) for r in tr]
            bounds = {"west": min(lons), "east": max(lons), "south": min(lats), "north": max(lats)}
        else:
            bounds = None

    payload = {"bounds": bounds}
    bounds_cache[name] = payload
    return payload


@app.get("/api/tables/{name}/geojson")
async def get_geojson(
    name: str,
    column: Optional[str] = None,
    limit: int = Query(5000, le=50000),
    simplify: float = Query(0.0001, ge=0),
    properties: bool = False,
):
    await assert_valid_table(name)

    cache_key = json.dumps({"name": name, "column": column, "limit": limit,
                            "simplify": simplify, "properties": properties})
    cached = geojson_response_cache.get(cache_key)
    if cached and time.time() - cached["time"] < GEOJSON_CACHE_TTL:
        return cached["data"]

    async with pool.acquire() as conn:
        all_cols = await conn.fetch("""
            SELECT column_name, udt_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = $1
        """, name)

        geom_cols = [c for c in all_cols if c["udt_name"] in ("geometry", "geography")]
        if not geom_cols:
            raise HTTPException(status_code=400, detail="Table has no geometry/geography column")

        geo_col_name = column or geom_cols[0]["column_name"]
        if not any(c["column_name"] == geo_col_name for c in geom_cols):
            raise HTTPException(status_code=400, detail="Invalid geometry column")

        col_type = next(c["udt_name"] for c in geom_cols if c["column_name"] == geo_col_name)

        # SRID & coordinate detection (cached per table.column)
        meta_key = f"{name}.{geo_col_name}"
        if meta_key in geojson_meta_cache:
            srid = geojson_meta_cache[meta_key]["srid"]
            coords_look_like_degrees = geojson_meta_cache[meta_key]["coords_look_like_degrees"]
        else:
            srid = await get_column_srid(conn, name, geo_col_name)
            coords_look_like_degrees = False
            try:
                ext_expr = f'"{geo_col_name}"::geometry' if col_type == "geography" else f'"{geo_col_name}"'
                ext = await conn.fetchrow(
                    f'SELECT ST_XMin(e) xmin, ST_XMax(e) xmax, ST_YMin(e) ymin, ST_YMax(e) ymax'
                    f' FROM (SELECT ST_Extent({ext_expr}) e FROM "{name}") t'
                )
                if (ext["xmin"] is not None
                        and float(ext["xmin"]) >= -180 and float(ext["xmax"]) <= 180
                        and float(ext["ymin"]) >= -90  and float(ext["ymax"]) <= 90):
                    coords_look_like_degrees = True
            except Exception:
                pass
            geojson_meta_cache[meta_key] = {"srid": srid, "coords_look_like_degrees": coords_look_like_degrees}

        cassini = await get_cassini_proj4(conn, srid) if srid else None

        if col_type == "geography":
            geom_expr = f'"{geo_col_name}"::geometry'
        elif coords_look_like_degrees:
            geom_expr = f'ST_SetSRID("{geo_col_name}", 4326)'
        elif cassini:
            geom_expr = f"ST_Transform(ST_SetSRID(\"{geo_col_name}\", {srid}), '{cassini}', 4326)"
        elif srid and srid not in (0, 4326):
            geom_expr = f'ST_Transform("{geo_col_name}", 4326)'
        else:
            geom_expr = f'ST_SetSRID("{geo_col_name}", 4326)'

        effective_srid = 4326 if coords_look_like_degrees else srid
        effective_label = srid_label(effective_srid)
        simplified_expr = f"ST_Simplify({geom_expr}, {simplify})"

        if properties:
            other_cols = [f'"{c["column_name"]}"' for c in all_cols if c["column_name"] != geo_col_name]
            props_expr = f"to_jsonb(t) - '{geo_col_name}'" if other_cols else "'{}'::jsonb"
        else:
            props_expr = "'{}'::jsonb"

        query = f"""
            SELECT jsonb_build_object(
                'type', 'FeatureCollection',
                'crs', jsonb_build_object('type','name','properties',
                           jsonb_build_object('name','EPSG:4326')),
                'srid', {effective_srid},
                'sridLabel', $1::text,
                'features', COALESCE(jsonb_agg(
                    jsonb_build_object(
                        'type', 'Feature',
                        'geometry', ST_AsGeoJSON({simplified_expr}, 6)::jsonb,
                        'properties', ({props_expr})
                    )
                ), '[]'::jsonb)
            ) AS geojson
            FROM (
                SELECT {'*' if properties else f'"{geo_col_name}"'}
                FROM "{name}"
                WHERE "{geo_col_name}" IS NOT NULL
                LIMIT {limit}
            ) t
        """

        try:
            row = await conn.fetchrow(query, effective_label)
            geojson = row["geojson"]
            geojson_response_cache[cache_key] = {"data": geojson, "time": time.time()}
            return geojson
        except Exception as exc:
            print(f"[geojson] Error for table '{name}': {exc}")
            if "inverse operation" in str(exc).lower():
                return {
                    "type": "FeatureCollection",
                    "srid": srid,
                    "sridLabel": srid_label(srid),
                    "features": [],
                    "error": (
                        f"Unable to reproject geometry from EPSG:{srid} to WGS84 "
                        "(PROJ has no inverse transform for this projection). "
                        "The data itself is unaffected."
                    ),
                }
            raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/tables/{name}/export/csv")
async def export_csv(name: str):
    await assert_valid_table(name)

    async with pool.acquire() as conn:
        columns = await conn.fetch("""
            SELECT column_name, udt_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = $1
            ORDER BY ordinal_position
        """, name)

        select_parts = []
        for col in columns:
            cn = col["column_name"]
            if col["udt_name"] == "geometry":
                select_parts.append(f'ST_AsText("{cn}") AS "{cn}"')
            elif col["udt_name"] == "geography":
                select_parts.append(f'ST_AsText("{cn}"::geometry) AS "{cn}"')
            else:
                select_parts.append(f'"{cn}"')

        rows = await conn.fetch(
            f'SELECT {", ".join(select_parts)} FROM "{name}"'
        )

    col_names = [c["column_name"] for c in columns]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(col_names)
    for row in rows:
        writer.writerow([
            "" if v is None else (v.isoformat() if hasattr(v, "isoformat") else str(v))
            for v in row.values()
        ])

    filename = re.sub(r'[^\w\-.]', '_', name)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
    )


class RenameBody(BaseModel):
    newName: str


@app.patch("/api/tables/{name}/rename")
async def rename_table(name: str, body: RenameBody):
    if not body.newName or not body.newName.strip():
        raise HTTPException(status_code=400, detail="newName is required")

    safe_name = re.sub(r"[^a-zA-Z0-9_]", "_", body.newName.strip())
    if not safe_name:
        raise HTTPException(status_code=400, detail="Invalid table name")

    await assert_valid_table(name)

    async with pool.acquire() as conn:
        await conn.execute('ALTER TABLE "' + name + '" RENAME TO "' + safe_name + '"')
        await conn.execute(
            "UPDATE _md_meta SET table_name = $2, date_updated = NOW() WHERE table_name = $1",
            name, safe_name,
        )

    bounds_cache.pop(name, None)
    for key in list(geojson_meta_cache):
        if key.startswith(name + "."):
            del geojson_meta_cache[key]
    for key in list(geojson_response_cache):
        if ('"' + name + '"') in key:
            del geojson_response_cache[key]

    return {"success": True, "newName": safe_name}
