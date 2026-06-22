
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
try:
    import httpx
except ImportError:
    httpx = None
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse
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


# ── Publish status table ──────────────────────────────────────────────────────

async def init_publish_table(conn: asyncpg.Connection) -> None:
    try:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS _md_publish_status (
                table_name      TEXT PRIMARY KEY,
                iportal_id      TEXT,
                publish_status  TEXT DEFAULT 'draft',
                publish_date    TIMESTAMPTZ,
                error_message   TEXT,
                updated_at      TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        print("[publish] _md_publish_status ready")
    except Exception as exc:
        print(f"[publish] Could not initialise publish table: {exc}")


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
        await init_publish_table(conn)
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
    "_md_meta", "spatial_ref_sys", "_md_publish_status",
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


@app.get("/api/publish/iportal-service-body-probe")
async def iportal_service_body_probe(data_id: str = "935132786"):
    """Try different body formats for POST /web/mycontent/datas/{id}/services.json"""
    if httpx is None:
        return {"error": "httpx not installed"}
    base = "http://172.29.160.1:8190/iportal"
    url = f"{base}/web/mycontent/datas/{data_id}/services.json"

    import json as _json

    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(f"{base}/web/login.json",
            json={"username": os.getenv("IPORTAL_USERNAME","mgt09"),
                  "password": os.getenv("IPORTAL_PASSWORD","Megat@zim09")})

        results = {}

        # Attempt 1: json kwarg (auto Content-Type: application/json)
        r = await client.post(url, json={"serviceType": "RESTDATA"})
        results["json_kwarg"] = {"status": r.status_code, "snippet": r.text[:200]}

        # Attempt 2: raw string body with explicit header
        r = await client.post(url, content=_json.dumps({"serviceType": "RESTDATA"}),
                               headers={"Content-Type": "application/json;charset=UTF-8"})
        results["content+charset"] = {"status": r.status_code, "snippet": r.text[:200]}

        # Attempt 3: form data
        r = await client.post(url, data={"serviceType": "RESTDATA"})
        results["form_data"] = {"status": r.status_code, "snippet": r.text[:200]}

        # Attempt 4: full service object matching existing structure
        full_body = {
            "serviceType": "RESTDATA",
            "serviceNode": "jdbc-data-server",
            "editable": False,
            "serviceSetting": _json.dumps({"isDataEditable": False}),
        }
        r = await client.post(url, json=full_body)
        results["full_body"] = {"status": r.status_code, "snippet": r.text[:200]}

        # Attempt 5: array body
        r = await client.post(url, json=[{"serviceType": "RESTDATA"}])
        results["array_body"] = {"status": r.status_code, "snippet": r.text[:200]}

        # Attempt 6: GET the existing services on known published item
        r = await client.get(f"{base}/web/mycontent/datas/343748015/services.json")
        results["GET_existing_services"] = {"status": r.status_code, "snippet": r.text[:300]}

    return results


@app.get("/api/publish/iportal-publish-service-probe")
async def iportal_publish_service_probe(data_id: str = "935132786"):
    """Try various endpoints to publish an existing data item as a REST service."""
    if httpx is None:
        return {"error": "httpx not installed"}
    base = "http://172.29.160.1:8190/iportal"

    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(f"{base}/web/login.json",
            json={"username": os.getenv("IPORTAL_USERNAME","mgt09"),
                  "password": os.getenv("IPORTAL_PASSWORD","Megat@zim09")})

        results = {}
        service_body = {"serviceType": "RESTDATA"}

        candidates = [
            ("POST", f"/web/mycontent/datas/{data_id}/services.json", service_body),
            ("POST", f"/web/datas/{data_id}/services.json", service_body),
            ("POST", f"/web/mycontent/datas/{data_id}/publishService.json", service_body),
            ("PUT",  f"/web/mycontent/datas/{data_id}.json", {"serviceStatus": "PUBLISHED"}),
            ("POST", f"/web/datas/{data_id}/publishService.json", service_body),
        ]

        for method, path, body in candidates:
            try:
                if method == "POST":
                    r = await client.post(f"{base}{path}", json=body)
                else:
                    r = await client.put(f"{base}{path}", json=body)
                results[f"{method} {path}"] = {
                    "status": r.status_code,
                    "snippet": r.text[:200]
                }
            except Exception as e:
                results[f"{method} {path}"] = {"error": str(e)}

    return results


@app.get("/api/publish/iportal-mycontent-probe")
async def iportal_mycontent_probe(table: str = "test_table"):
    """Send full PostGIS body to /web/mycontent/datas.json and return raw response."""
    if httpx is None:
        return {"error": "httpx not installed"}
    base = "http://172.29.160.1:8190/iportal"
    pg_host = os.getenv("PGHOST", "localhost")
    if pg_host == "127.0.0.1":
        pg_host = "localhost"

    body = {
        "fileName": table,
        "type": "POSTGIS",
        "storageId": "storageId",
        "lastPushedNodeId": "jdbc-data-server",
        "tags": [],
        "dataMetaInfo": {
            "databaseInfo": {
                "connectionInfo": {
                    "schema": "public",
                    "tableNames": [table],
                    "password": os.getenv("PGPASSWORD", ""),
                    "driver": "",
                    "port": int(os.getenv("PGPORT", "5432")),
                    "dbName": os.getenv("PGDATABASE", ""),
                    "host": pg_host,
                    "options": None,
                    "alias": "",
                    "dbType": "POSTGIS",
                    "username": os.getenv("PGUSER", ""),
                }
            }
        },
    }

    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(f"{base}/web/login.json",
            json={"username": os.getenv("IPORTAL_USERNAME","mgt09"),
                  "password": os.getenv("IPORTAL_PASSWORD","Megat@zim09")})
        r = await client.post(f"{base}/web/mycontent/datas.json", json=body)
        try:
            resp_json = r.json()
        except Exception:
            resp_json = None
        return {
            "status": r.status_code,
            "body_sent": {**body, "dataMetaInfo": {
                "databaseInfo": {"connectionInfo": {
                    **body["dataMetaInfo"]["databaseInfo"]["connectionInfo"],
                    "password": "***"
                }}
            }},
            "response_text": r.text[:500],
            "response_json": resp_json,
        }


@app.get("/api/publish/iportal-post-probe")
async def iportal_post_probe():
    """Find which iPortal endpoint accepts POST for creating PostGIS data."""
    if httpx is None:
        return {"error": "httpx not installed"}
    base = "http://172.29.160.1:8190/iportal"
    test_body = {"fileName": "_probe_test", "type": "POSTGIS"}

    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(f"{base}/web/login.json",
            json={"username": os.getenv("IPORTAL_USERNAME","mgt09"),
                  "password": os.getenv("IPORTAL_PASSWORD","Megat@zim09")})

        candidates = [
            "/web/datas.json",
            "/web/mycontent/datas.json",
            "/web/datas/uploadmeta.json",
            "/web/datas/createmeta.json",
            "/web/datas/jdbc.json",
            "/web/datasource.json",
            "/web/dataservices.json",
            "/web/datas/pg.json",
        ]
        results = {}
        for path in candidates:
            try:
                r = await client.post(f"{base}{path}", json=test_body)
                results[path] = {"status": r.status_code, "snippet": r.text[:200]}
            except Exception as e:
                results[path] = {"error": str(e)}

        # Also check OPTIONS on datas.json to see allowed methods
        try:
            r = await client.options(f"{base}/web/datas.json")
            results["OPTIONS /web/datas.json"] = {
                "status": r.status_code,
                "allow": r.headers.get("Allow", ""),
                "snippet": r.text[:100]
            }
        except Exception as e:
            results["OPTIONS"] = {"error": str(e)}

    return results


@app.get("/api/publish/iportal-inspect")
async def iportal_inspect():
    """Login and return full structure of existing datas + services so we know the POST format."""
    if httpx is None:
        return {"error": "httpx not installed"}
    base = "http://172.29.160.1:8190/iportal"
    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(f"{base}/web/login.json",
            json={"username": os.getenv("IPORTAL_USERNAME","mgt09"),
                  "password": os.getenv("IPORTAL_PASSWORD","Megat@zim09")})
        # Get existing data items (full response)
        datas_r = await client.get(f"{base}/web/datas.json")
        services_r = await client.get(f"{base}/web/services.json")

        # Get detail of first data item if any
        data_detail = None
        try:
            datas_json = datas_r.json()
            items = datas_json.get("content") or datas_json.get("list") or []
            if items:
                first_id = items[0].get("id") or items[0].get("dataItemId")
                if first_id:
                    dr = await client.get(f"{base}/web/datas/{first_id}.json")
                    data_detail = dr.json()
        except Exception as e:
            data_detail = {"error": str(e)}

        return {
            "datas": datas_r.json(),
            "services": services_r.json(),
            "first_data_detail": data_detail,
        }


@app.get("/api/publish/iportal-probe")
async def iportal_probe():
    """Login to iPortal and probe available REST endpoints."""
    if httpx is None:
        return {"error": "httpx not installed"}

    base = "http://172.29.160.1:8190/iportal"
    username = os.getenv("IPORTAL_USERNAME", "mgt09")
    password = os.getenv("IPORTAL_PASSWORD", "Megat@zim09")
    result = {"base": base}

    async with httpx.AsyncClient(timeout=15) as client:
        # Step 1: Login
        token = None
        for login_path in ["/web/managerUser/login.json", "/web/login.json"]:
            try:
                r = await client.post(
                    f"{base}{login_path}",
                    json={"username": username, "password": password},
                )
                result[f"login{login_path}"] = {"status": r.status_code, "body": r.text[:200]}
                if r.status_code == 200:
                    try:
                        d = r.json()
                        token = d.get("token") or d.get("tokenValue")
                        result["token_found"] = bool(token)
                    except Exception:
                        pass
                    break
            except Exception as e:
                result[f"login{login_path}"] = {"error": str(e)}

        if not token:
            result["note"] = "Login failed or returned no token — trying cookie-based probes anyway"

        # Step 2: Probe common iPortal REST endpoints
        params = {"token": token} if token else {}
        probes = [
            "/web/services.json",
            "/web/datas.json",
            "/web/mycontent/datas.json",
            "/web/resources.json",
            "/web/maps.json",
        ]
        probe_results = {}
        for path in probes:
            try:
                r = await client.get(f"{base}{path}", params=params)
                probe_results[path] = {"status": r.status_code, "snippet": r.text[:150]}
            except Exception as e:
                probe_results[path] = {"error": str(e)}

        result["endpoint_probes"] = probe_results

    return result


@app.get("/api/publish/test")
async def publish_test(table: str = "test_table"):
    """Debug endpoint — calls LBIRS with dummy data and returns raw response."""
    lbirs_url = os.getenv("LBIRS_URL", "").rstrip("/")
    result = {
        "httpx_installed": httpx is not None,
        "lbirs_url": lbirs_url,
        "endpoint": f"{lbirs_url}/lbirs-synchronize/servive-interaction/iportal/publish-data",
        "pg_host": os.getenv("PGHOST"),
        "pg_database": os.getenv("PGDATABASE"),
    }
    if httpx is None:
        result["error"] = "httpx not installed"
        return result
    if not lbirs_url:
        result["error"] = "LBIRS_URL not set in .env"
        return result

    payload = {
        "id": table,
        "ip": os.getenv("PGHOST", "127.0.0.1"),
        "port": os.getenv("PGPORT", "5432"),
        "databaseName": os.getenv("PGDATABASE", ""),
        "schema": "public",
        "userName": os.getenv("PGUSER", ""),
        "dpCode": os.getenv("PGPASSWORD", ""),
        "tableName": table,
        "databaseTypeName": "POSTGIS",
    }
    result["payload_sent"] = {k: v for k, v in payload.items() if k != "dpCode"}

    base_host = "172.29.160.1"
    # Try path variations on both main ports
    candidates = [
        ("8190", "/lbirs-synchronize/servive-interaction/iportal/publish-data"),
        ("8190", "/lbirs-synchronize/service-interaction/iportal/publish-data"),
        ("8190", "/iportal/lbirs-synchronize/servive-interaction/iportal/publish-data"),
        ("8090", "/lbirs-synchronize/servive-interaction/iportal/publish-data"),
        ("8090", "/lbirs-synchronize/service-interaction/iportal/publish-data"),
        ("8090", "/iserver/lbirs-synchronize/servive-interaction/iportal/publish-data"),
        # Also try a simple GET on the LBIRS root to see if it even exists
        ("8190", "/lbirs-synchronize/"),
        ("8090", "/lbirs-synchronize/"),
    ]

    probe_results = []
    async with httpx.AsyncClient(timeout=8) as client:
        for port, path in candidates:
            url = f"http://{base_host}:{port}{path}"
            try:
                r = await client.post(url, json=payload) if "publish" in path else await client.get(url)
                probe_results.append({
                    "url": url,
                    "status": r.status_code,
                    "snippet": r.text[:80],
                })
            except Exception as e:
                probe_results.append({"url": url, "error": str(e)[:60]})

    result["probe_results"] = probe_results
    return result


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

        # Ensure publish table exists and has all required columns
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS _md_publish_status (
                table_name      TEXT PRIMARY KEY,
                iportal_id      TEXT,
                publish_status  TEXT DEFAULT 'draft',
                publish_date    TIMESTAMPTZ,
                error_message   TEXT,
                updated_at      TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        for col_sql in [
            "ALTER TABLE _md_publish_status ADD COLUMN IF NOT EXISTS iportal_id TEXT",
            "ALTER TABLE _md_publish_status ADD COLUMN IF NOT EXISTS publish_status TEXT DEFAULT 'draft'",
            "ALTER TABLE _md_publish_status ADD COLUMN IF NOT EXISTS publish_date TIMESTAMPTZ",
            "ALTER TABLE _md_publish_status ADD COLUMN IF NOT EXISTS error_message TEXT",
            "ALTER TABLE _md_publish_status ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT NOW()",
        ]:
            try:
                await conn.execute(col_sql)
            except Exception:
                pass

        rows = await conn.fetch(f"""
            SELECT c.relname AS table_name, m.date_created, m.date_updated,
                   ps.publish_status, ps.iportal_id, ps.publish_date
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN _md_meta m ON m.table_name = c.relname
            LEFT JOIN _md_publish_status ps ON ps.table_name = c.relname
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
                "publishStatus": row["publish_status"] or "draft",
                "iportalId": row["iportal_id"],
                "publishDate": row["publish_date"].isoformat() if row["publish_date"] else None,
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


# ── Publish endpoints ─────────────────────────────────────────────────────────

@app.post("/api/tables/{name}/publish")
async def publish_table(name: str):
    if httpx is None:
        raise HTTPException(status_code=500, detail="httpx not installed — run: pip install httpx")
    await assert_valid_table(name)

    lbirs_url = os.getenv("LBIRS_URL", "").rstrip("/")
    if not lbirs_url:
        raise HTTPException(status_code=500, detail="LBIRS_URL not configured in .env")

    payload = {
        "id": name,
        "ip": os.getenv("PGHOST", "127.0.0.1"),
        "port": os.getenv("PGPORT", "5432"),
        "databaseName": os.getenv("PGDATABASE", ""),
        "schema": "public",
        "userName": os.getenv("PGUSER", ""),
        "dpCode": os.getenv("PGPASSWORD", ""),
        "tableName": name,
        "databaseTypeName": "POSTGIS",
    }

    endpoint = f"{lbirs_url}/lbirs-synchronize/servive-interaction/iportal/publish-data"

    iportal_base = os.getenv("IPORTAL_URL", "http://172.29.160.1:8190") + "/iportal"
    iportal_user = os.getenv("IPORTAL_USERNAME", "mgt09")
    iportal_pass = os.getenv("IPORTAL_PASSWORD", "Megat@zim09")

    # pg_host for iPortal — use 'localhost' if our PGHOST is 127.0.0.1
    pg_host = os.getenv("PGHOST", "localhost")
    if pg_host == "127.0.0.1":
        pg_host = "localhost"

    # ── Pre-publish: clean NaN/Inf float values → NULL so iPortal can classify ─
    async with pool.acquire() as conn:
        float_cols = await conn.fetch("""
            SELECT column_name FROM information_schema.columns
            WHERE table_schema='public' AND table_name=$1
              AND udt_name IN ('float4','float8','numeric','decimal','real')
        """, name)
        for fc in float_cols:
            col = fc["column_name"]
            try:
                # In PostgreSQL: NaN = 'NaN'::float, and col = 'NaN'::float detects it
                res = await conn.execute(
                    f'UPDATE "{name}" SET "{col}" = NULL '
                    f'WHERE "{col}" = \'NaN\'::float OR "{col}" = \'Infinity\'::float OR "{col}" = \'-Infinity\'::float'
                )
                if res != "UPDATE 0":
                    print(f"[publish] cleaned NaN/Inf in {name}.{col}: {res}", flush=True)
            except Exception as e:
                print(f"[publish] NaN clean skipped for {col}: {e}", flush=True)

    # ── Detect geometry column + SRID, fix data + metadata ───────────────────
    detected_srid = 0
    async with pool.acquire() as conn:
        geom_cols = await conn.fetch("""
            SELECT column_name, udt_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = $1
              AND udt_name IN ('geometry', 'geography')
        """, name)

        # Populate smarea/smperimeter from actual geometry if they exist and are all 0
        for gcol in geom_cols:
            col_name = gcol["column_name"]
            for sm_field, expr in [
                ("smarea",      f'ST_Area(ST_Transform("{col_name}"::geometry, 3857))'),
                ("smperimeter", f'ST_Perimeter(ST_Transform("{col_name}"::geometry, 3857))'),
            ]:
                has_col = await conn.fetchval(
                    "SELECT COUNT(*) FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name=$1 AND column_name=$2",
                    name, sm_field
                )
                if has_col:
                    all_zero = await conn.fetchval(
                        f'SELECT COUNT(*) FROM "{name}" WHERE "{sm_field}" != 0'
                    )
                    if all_zero == 0:
                        try:
                            await conn.execute(
                                f'UPDATE "{name}" SET "{sm_field}" = {expr}'
                            )
                            print(f"[publish] populated {sm_field} from geometry for {name}", flush=True)
                        except Exception as e:
                            print(f"[publish] {sm_field} populate skipped: {e}", flush=True)

        for gcol in geom_cols:
            col_name = gcol["column_name"]
            srid = await get_column_srid(conn, name, col_name)

            # If SRID is 0/unknown, guess from coordinate values
            if not srid or srid == 0:
                try:
                    pt = await conn.fetchrow(
                        f'SELECT ST_X(ST_Centroid("{col_name}")) AS x, '
                        f'ST_Y(ST_Centroid("{col_name}")) AS y '
                        f'FROM "{name}" WHERE "{col_name}" IS NOT NULL LIMIT 1'
                    )
                    if pt and pt["x"] is not None:
                        x, y = float(pt["x"]), float(pt["y"])
                        if -180 <= x <= 180 and -90 <= y <= 90:
                            srid = 4326
                            print(f"[publish] SRID was 0, coords ({x:.4f},{y:.4f}) → assuming EPSG:4326")
                        else:
                            srid = 3375
                            print(f"[publish] SRID was 0, coords ({x:.4f},{y:.4f}) → assuming EPSG:3375")
                except Exception as e:
                    print(f"[publish] coord sampling failed: {e}")

            if srid and srid != 0:
                detected_srid = srid

                # 1. Fix the SRID embedded in every geometry row
                try:
                    await conn.execute(
                        f'UPDATE "{name}" SET "{col_name}" = ST_SetSRID("{col_name}", $1) '
                        f'WHERE ST_SRID("{col_name}") = 0 OR ST_SRID("{col_name}") IS NULL',
                        srid
                    )
                    print(f"[publish] ST_SetSRID({srid}) applied to rows in {name}.{col_name}")
                except Exception as e:
                    print(f"[publish] ST_SetSRID update skipped: {e}")

                # 2. Fix geometry_columns metadata so iPortal sees correct SRID on connect
                try:
                    await conn.execute(
                        "SELECT UpdateGeometrySRID('public', $1, $2, $3)",
                        name, col_name, srid
                    )
                    print(f"[publish] UpdateGeometrySRID({srid}) done for {name}.{col_name}")
                except Exception as e:
                    print(f"[publish] UpdateGeometrySRID skipped: {e}")

                break  # one geometry column is enough

    # ── Build iPortal request body ─────────────────────────────────────────────
    # Strategy: register the table in the real iServer workspace data-Space_Analytic,
    # then publish to iPortal as ISERVER type pointing to that real iServer URL.
    # This routes statistics through real iServer (not broken jdbc-data-server).
    iserver_url   = os.getenv("ISERVER_URL", "http://172.29.160.1:8090")
    iserver_svc   = os.getenv("ISERVER_SVC", "data-Space_Analytic1")
    iserver_ds    = os.getenv("ISERVER_DS",  "localhost_5432_Analytic_Space_2")
    iserver_svc_url = f"{iserver_url}/iserver/services/{iserver_svc}/rest"

    if detected_srid and detected_srid != 0:
        print(f"[publish] sending epsgCode {detected_srid} to iPortal")

    try:
        async with httpx.AsyncClient(timeout=30) as client:

            # ── Step 0: Register table in the real iServer workspace ────────────────
            # data-Space_Analytic1 has a direct PostGIS connection — its
            # StatisticResource computes real MIN/MAX unlike broken jdbc-data-server.
            try:
                chk_ds = await client.get(
                    f"{iserver_svc_url}/data/datasources/name/{iserver_ds}/datasets/name/{name}.json"
                )
                print(f"[publish] iServer check {name}: HTTP {chk_ds.status_code}", flush=True)
                if chk_ds.status_code != 200:
                    add_ds = await client.post(
                        f"{iserver_svc_url}/data/datasources/name/{iserver_ds}/datasets.json",
                        json={"datasetInfo": {"name": name, "tableName": name, "type": "REGION"}},
                    )
                    print(f"[publish] iServer open dataset: HTTP {add_ds.status_code} — {add_ds.text[:400]}", flush=True)
                else:
                    print(f"[publish] {name} already open in {iserver_ds} ✓", flush=True)

                # Probe statistics on the REAL iServer (not jdbc-data-server)
                stat_chk = await client.get(
                    f"{iserver_svc_url}/data/datasources/name/{iserver_ds}/datasets/name/{name}/fields/smid/MIN.json",
                    timeout=10,
                )
                print(f"[publish] iServer MIN probe: HTTP {stat_chk.status_code} — {stat_chk.text[:200]}", flush=True)
            except Exception as isvr_e:
                print(f"[publish] iServer step warning: {isvr_e}", flush=True)

            # ── Login to iPortal ────────────────────────────────────────────────────
            login_resp = await client.post(
                f"{iportal_base}/web/login.json",
                json={"username": iportal_user, "password": iportal_pass},
            )
            login_data = login_resp.json()
            if not login_data.get("succeed"):
                raise HTTPException(status_code=401, detail="iPortal login failed")

            # ── Auto-register iPortal service via registers.json ─────────────────
            # iPortal validates linkPage internally — try localhost first (iServer and
            # iPortal are on the same machine), then the configured external IP.
            _localhost_svc_url = f"http://localhost:8090/iserver/services/{iserver_svc}/rest"
            registered_svc_url = ""
            try:
                reg_endpoint = f"{iportal_base}/web/services/registers.json"
                _reg_candidates = [
                    _localhost_svc_url,
                    iserver_svc_url,
                    f"{_localhost_svc_url}/data/datasources/{iserver_ds}/datasets/{name}",
                    f"{iserver_svc_url}/data/datasources/{iserver_ds}/datasets/{name}",
                ]
                for reg_link in _reg_candidates:
                    reg_payload = {
                        "type": "SUPERMAP_REST",
                        "resTitle": name,
                        "credentialId": None,
                        "linkPage": reg_link,
                    }
                    reg_r = await client.post(reg_endpoint, json=reg_payload)
                    print(f"[publish] registers.json linkPage={reg_link!r}: HTTP {reg_r.status_code} — {reg_r.text[:300]}", flush=True)
                    if reg_r.status_code in (200, 201):
                        try:
                            rj = reg_r.json()
                            if rj.get("succeed"):
                                registered_svc_url = reg_link
                                print(f"[publish] ✓ SERVICE REGISTERED: {registered_svc_url}", flush=True)
                                break
                        except Exception:
                            registered_svc_url = reg_link
                            break
            except Exception as svc_reg_e:
                print(f"[publish] service register error: {svc_reg_e}", flush=True)

            # ── Step 1a: Publish POSTGIS data item (so map display works) ────────
            data_body = {
                "fileName": name,
                "type": "POSTGIS",
                "storageId": "storageId",
                "lastPushedNodeId": "jdbc-data-server",
                "tags": [],
                "dataMetaInfo": {
                    "databaseInfo": {
                        "connectionInfo": {
                            "schema": "public",
                            "tableNames": [name],
                            "password": os.getenv("PGPASSWORD", ""),
                            "driver": "",
                            "port": int(os.getenv("PGPORT", "5432")),
                            "dbName": os.getenv("PGDATABASE", ""),
                            "host": pg_host,
                            "options": None,
                            "alias": "",
                            "dbType": "POSTGIS",
                            "username": os.getenv("PGUSER", ""),
                        }
                    },
                    **({"coordSys": {"epsgCode": detected_srid}, "epsgCode": detected_srid} if detected_srid else {}),
                },
                "prjCoordSys": {"epsgCode": detected_srid} if detected_srid else None,
            }

            post_resp = await client.post(
                f"{iportal_base}/web/mycontent/datas.json",
                json=data_body,
            )

            # (Step 1b probes removed — jdbc-data-server is an internal JVM component,
            #  not directly interceptable. Real iServer statistics are exposed via the
            #  isServerUrl / proxiedUrl returned at the end of this endpoint.)

            iportal_id = ""
            proxied_url = ""  # will be captured from final services

            if post_resp.status_code in (200, 201):
                result = post_resp.json()
                iportal_id = str(result.get("childID") or result.get("id") or result.get("dataId") or "")
                print(f"[publish] iPortal create response: {post_resp.text[:600]}")
                print(f"[publish] iportal_id={iportal_id!r}")

            elif post_resp.status_code == 400 and "already exist" in post_resp.text:
                # Data item already registered — find its existing ID
                print(f"[publish] data item already exists, searching for existing ID...")
                search_r = await client.get(
                    f"{iportal_base}/web/mycontent/datas.json",
                    params={"keywords": name, "pageSize": 20},
                )
                if search_r.status_code == 200:
                    search_data = search_r.json()
                    items = search_data.get("content", search_data) if isinstance(search_data, dict) else search_data
                    for item in (items if isinstance(items, list) else []):
                        fname = item.get("fileName", "") or item.get("name", "")
                        if fname == name:
                            iportal_id = str(item.get("id", "") or item.get("dataId", ""))
                            print(f"[publish] found existing data item id={iportal_id}")
                            break
                if not iportal_id:
                    raise HTTPException(status_code=502, detail=f"iPortal create failed HTTP {post_resp.status_code}: {post_resp.text[:300]}")
            else:
                raise HTTPException(status_code=502, detail=f"iPortal create failed HTTP {post_resp.status_code}: {post_resp.text[:300]}")

            our_url = os.getenv("OUR_SERVICE_URL", "http://172.29.160.1:3001")
            our_svc_url = f"{our_url}/iserver/services/data-{name}/rest"

            # GET the created data item to see its status and type
            if iportal_id:
                try:
                    item_r = await client.get(
                        f"{iportal_base}/web/mycontent/datas/{iportal_id}.json"
                    )
                    print(f"[publish] data item GET: HTTP {item_r.status_code} — {item_r.text[:600]}")
                except Exception as e:
                    print(f"[publish] data item GET error: {e}")
            iserver_base = os.getenv("ISERVER_URL", "http://172.29.160.1:8090") + "/iserver"

            # Step 2a: Register the table in iServer so the classification panel works.
            # iPortal names the iServer service "data_{iportal_id}" — we know this ID already.
            try:
                async with httpx.AsyncClient(timeout=20) as iserver_client:
                    iserver_svc = f"data_{iportal_id}"
                    # Get datasources for this specific service
                    ds_r = await iserver_client.get(
                        f"{iserver_base}/services/{iserver_svc}/rest/data/datasources.json"
                    )
                    print(f"[publish] iServer {iserver_svc}/datasources: HTTP {ds_r.status_code} — {ds_r.text[:300]}")
                    ds_names = []
                    if ds_r.status_code == 200 and ds_r.text.strip():
                        ds_data = ds_r.json()
                        ds_names = ds_data.get("datasourceNames", [])

                    for ds_name in ds_names:
                        # Check if table already registered
                        chk = await iserver_client.get(
                            f"{iserver_base}/services/{iserver_svc}/rest/data/datasources/name/{ds_name}/datasets/name/{name}.json"
                        )
                        print(f"[publish] check dataset {ds_name}/{name}: HTTP {chk.status_code} — {chk.text[:150]}")
                        if chk.status_code == 200:
                            print(f"[publish] {name} already in {ds_name} ✓")
                        else:
                            # Try to open the table as a dataset
                            add_r = await iserver_client.post(
                                f"{iserver_base}/services/{iserver_svc}/rest/data/datasources/name/{ds_name}/datasets.json",
                                json={"datasetInfo": {"name": name, "tableName": name, "type": "REGION"}}
                            )
                            print(f"[publish] add {name} to {ds_name}: HTTP {add_r.status_code} — {add_r.text[:200]}")
            except Exception as e:
                print(f"[publish] iServer dataset registration error: {e}")

            # Step 2b: Register our FastAPI as an iServer node and get its node ID
            our_node_id = None
            try:
                existing_r = await client.get(f"{iportal_base}/web/iserverservices.json")
                print(f"[publish] iserverservices list: HTTP {existing_r.status_code} — {existing_r.text[:500]}")
                if existing_r.status_code == 200:
                    svc_data = existing_r.json()
                    svc_list = svc_data if isinstance(svc_data, list) else (
                        svc_data.get("content") or svc_data.get("services") or []
                    )
                    for s in svc_list:
                        addr = (s.get("serviceAddress") or s.get("address") or
                                s.get("url") or s.get("serverRootUrl") or "")
                        if "3001" in str(addr):
                            our_node_id = str(
                                s.get("id") or s.get("serviceId") or s.get("nodeId") or
                                s.get("serverNodeId") or ""
                            )
                            print(f"[publish] found our node: addr={addr} id={our_node_id}")
                            break

                if not our_node_id:
                    reg = await client.post(
                        f"{iportal_base}/web/iserverservices.json",
                        json={"serviceAddress": our_url, "type": "ISERVER", "title": "MD Dashboard Data"},
                    )
                    print(f"[publish] register iServer: HTTP {reg.status_code} — {reg.text[:400]}")
                    if reg.status_code in (200, 201):
                        rd = reg.json()
                        our_node_id = str(
                            rd.get("newResourceID") or rd.get("id") or rd.get("serviceId") or
                            rd.get("nodeId") or rd.get("serverNodeId") or ""
                        )
                        print(f"[publish] registered iServer nodeId={our_node_id}")
                    # Re-read list to find the node ID if registration response doesn't include it
                    if not our_node_id:
                        existing_r2 = await client.get(f"{iportal_base}/web/iserverservices.json")
                        if existing_r2.status_code == 200:
                            svc_list2 = existing_r2.json()
                            if not isinstance(svc_list2, list):
                                svc_list2 = svc_list2.get("content") or svc_list2.get("services") or []
                            for s in svc_list2:
                                addr = (s.get("serviceAddress") or s.get("address") or s.get("url") or "")
                                if "3001" in str(addr):
                                    our_node_id = str(s.get("id") or s.get("serviceId") or s.get("nodeId") or "")
                                    print(f"[publish] found node after re-read: {our_node_id}")
                                    break
            except Exception as e:
                print(f"[publish] iServer registration error: {e}")

            # Step 2b: Register dataset RESTDATA service — try multiple strategies
            if iportal_id:
                # Strategy 0: Add SUPERMAP_REST service linked to data item pointing at real iServer
                # This lets MapStudio use iServer statistics (which work) instead of jdbc-data-server
                svc_body_sm = [{
                    "serviceType": "SUPERMAP_REST",
                    "serviceUrl": iserver_svc_url,  # .../data-Space_Analytic1/rest
                }]
                svc_resp_sm = await client.post(
                    f"{iportal_base}/web/mycontent/datas/{iportal_id}/services.json",
                    json=svc_body_sm,
                )
                print(f"[publish] SUPERMAP_REST linked service: HTTP {svc_resp_sm.status_code} — {svc_resp_sm.text[:300]}")

                # Strategy 1: Specify our FastAPI URL directly as the service URL
                svc_body_v1 = [{
                    "serviceType": "RESTDATA",
                    "serviceUrl": f"{our_url}/iserver/services/data-postgres/rest",
                    "datasetName": f"postgres:{name}"
                }]
                svc_resp = await client.post(
                    f"{iportal_base}/web/mycontent/datas/{iportal_id}/services.json",
                    json=svc_body_v1,
                )
                print(f"[publish] RESTDATA v1 (serviceUrl): HTTP {svc_resp.status_code} — {svc_resp.text[:300]}")

                # Strategy 2: Use our node ID if we got one
                if our_node_id:
                    svc_resp2 = await client.post(
                        f"{iportal_base}/web/mycontent/datas/{iportal_id}/services.json",
                        json=[{"serviceType": "RESTDATA", "serviceNodeId": our_node_id}],
                    )
                    print(f"[publish] RESTDATA v2 (nodeId={our_node_id}): HTTP {svc_resp2.status_code} — {svc_resp2.text[:300]}")

                # Check what services exist for this data item now
                cur = await client.get(
                    f"{iportal_base}/web/mycontent/datas/{iportal_id}/services.json"
                )
                print(f"[publish] current services on item: HTTP {cur.status_code} — {cur.text[:600]}")

                our_tbl_url = f"{our_url}/iserver/services/data-{name}/rest"
                try:
                    cur_json = cur.json() if cur.status_code == 200 and cur.text.strip() else []
                    if not isinstance(cur_json, list):
                        cur_json = []

                    for svc in cur_json:
                        if svc.get("serviceType") != "RESTDATA":
                            continue
                        svc_node = svc.get("serviceNode", "")
                        svc_addr = svc.get("address", "")

                        # Probe the jdbc-data-server proxy to understand what works
                        if "jdbc-data-server" in svc_node or "jdbc-data-server" in svc_addr:
                            try:
                                # 1. List datasources
                                probe = await client.get(f"{svc_addr}/data/datasources.json", timeout=10)
                                print(f"[publish] jdbc-proxy datasources: HTTP {probe.status_code} — {probe.text[:300]}")
                                ds_names_found = []
                                if probe.status_code == 200 and probe.text.strip():
                                    pj = probe.json()
                                    ds_names_found = pj.get("datasourceNames", [])
                                    for dsn in ds_names_found:
                                        ds_probe = await client.get(
                                            f"{svc_addr}/data/datasources/name/{dsn}/datasets.json", timeout=10
                                        )
                                        print(f"[publish] jdbc-proxy datasets({dsn}): HTTP {ds_probe.status_code} — {ds_probe.text[:300]}")

                                # 2. Probe the EXACT URL the classification panel uses
                                # The panel calls: /datasources/{dsDisplay}/datasets/{tblDisplay}/fields/{field}/MIN.json
                                # (no /name/ qualifier, spaces instead of underscores)
                                space_name = name.replace("_", " ")
                                for dsn in (ds_names_found or ["Analytic_Space_2"]):
                                    dsn_space = dsn.replace("_", " ")
                                    # Test A: spaces, no /name/
                                    pa = await client.get(
                                        f"{svc_addr}/data/datasources/{dsn_space}/datasets/{space_name}/fields/smid/MIN.json",
                                        timeout=10
                                    )
                                    print(f"[publish] MIN probe A (space, no-name): HTTP {pa.status_code} — {pa.text[:200]}")
                                    # Test B: underscores, no /name/
                                    pb = await client.get(
                                        f"{svc_addr}/data/datasources/{dsn}/datasets/{name}/fields/smid/MIN.json",
                                        timeout=10
                                    )
                                    print(f"[publish] MIN probe B (underscore, no-name): HTTP {pb.status_code} — {pb.text[:200]}")
                                    # Test C: underscores with /name/
                                    pc = await client.get(
                                        f"{svc_addr}/data/datasources/name/{dsn}/datasets/name/{name}/fields/smid/MIN.json",
                                        timeout=10
                                    )
                                    print(f"[publish] MIN probe C (underscore, with-name): HTTP {pc.status_code} — {pc.text[:200]}")
                            except Exception as pe:
                                print(f"[publish] jdbc-proxy probe error: {pe}")

                        # Try PUT to update service address
                        for id_key in ("serviceID", "id", "dataID"):
                            svc_id = svc.get(id_key)
                            if svc_id:
                                upd = await client.put(
                                    f"{iportal_base}/web/mycontent/datas/{iportal_id}/services/{svc_id}.json",
                                    json={"address": our_tbl_url, "serviceUrl": our_tbl_url}
                                )
                                print(f"[publish] PUT svc {id_key}={svc_id}: HTTP {upd.status_code} — {upd.text[:200]}")


                    # Final check — what does the service look like now?
                    final = await client.get(
                        f"{iportal_base}/web/mycontent/datas/{iportal_id}/services.json"
                    )
                    print(f"[publish] FINAL services: HTTP {final.status_code} — {final.text[:600]}")
                    # Capture the proxied URL for return to frontend
                    try:
                        fj = final.json() if final.status_code == 200 else []
                        if isinstance(fj, list) and fj:
                            proxied_url = fj[0].get("address", "")
                    except Exception:
                        pass

                    # ── Find the real iServer proxy service in iPortal ────────────
                    # Find the iPortal proxy service that points to the real iServer.
                    # Match any service whose proxiedUrl contains iserver/services/data-Space
                    try:
                        svc_search_r = await client.get(f"{iportal_base}/web/services.json")
                        iserver_proxy_base = None
                        if svc_search_r.status_code == 200:
                            raw = svc_search_r.json()
                            entries = raw.get("content", raw) if isinstance(raw, dict) else raw
                            for entry in (entries if isinstance(entries, list) else []):
                                purl = entry.get("proxiedUrl", "") or ""
                                # Match iserver/services/data-Space* (flexible, catches both
                                # data-Space_Analytic and data-Space_Analytic1)
                                if "/iserver/services/data-Space" in purl:
                                    iserver_proxy_base = purl.split("/rest")[0] + "/rest"
                                    print(f"[publish] found iServer proxy id={entry.get('id')}: {iserver_proxy_base}", flush=True)
                                    break
                        if iserver_proxy_base:
                            # Build dataset URL WITHOUT /name/ — matches user-confirmed format:
                            # {proxy}/data/datasources/{ds}/datasets/{table}
                            proxied_url = (
                                f"{iserver_proxy_base}/data/datasources/{iserver_ds}"
                                f"/datasets/{name}"
                            )
                            print(f"[publish] iServer-proxied dataset URL: {proxied_url}", flush=True)
                        else:
                            print(f"[publish] WARNING: no iServer proxy service found", flush=True)
                    except Exception as addr_e:
                        print(f"[publish] iServer proxy search error: {addr_e}", flush=True)

                except Exception as upd_e:
                    print(f"[publish] service update error: {upd_e}")

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"iPortal request failed: {e}")

    # ── Step 3: Populate iServer metadata tables so jdbc-data-server can compute statistics ──
    # iServer stores dataset metadata in smregister (and smfields_* tables) in the same
    # PostgreSQL database. Without a row in smregister, jdbc-data-server says
    # "Calculate field statistics failed in StatisticResource".
    try:
        async with pool.acquire() as conn:
            smreg_exists = await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM information_schema.tables "
                "WHERE table_schema='public' AND LOWER(table_name)='smregister')"
            )
            if not smreg_exists:
                print(f"[publish] smregister table not found — skipping metadata registration", flush=True)
            else:
                # Check if already registered
                already = await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM smregister WHERE LOWER(smdatasetname)=LOWER($1) OR LOWER(smtablename)=LOWER($1))",
                    name
                )
                print(f"[publish] smregister: {name} already registered = {already}", flush=True)

                # Always log the row for our table and a working table for comparison
                our_row = await conn.fetchrow(
                    "SELECT * FROM smregister WHERE LOWER(smdatasetname)=LOWER($1) OR LOWER(smtablename)=LOWER($1) LIMIT 1",
                    name
                )
                print(f"[publish] smregister row for {name}: {dict(our_row) if our_row else None}", flush=True)

                # Find a working dataset row (different from our table) as reference
                ref_row = await conn.fetchrow(
                    "SELECT * FROM smregister WHERE LOWER(smdatasetname)!=LOWER($1) AND LOWER(smtablename)!=LOWER($1) LIMIT 1",
                    name
                )
                print(f"[publish] smregister reference row: {dict(ref_row) if ref_row else None}", flush=True)

                # Check what type smid is in our PostgreSQL table
                smid_type = await conn.fetchval(
                    "SELECT udt_name FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name=$1 AND column_name='smid'", name
                )
                print(f"[publish] smid column type in {name}: {smid_type}", flush=True)

                # Check for smfields tables
                smfields = await conn.fetch(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema='public' AND LOWER(table_name) LIKE 'smfields%'"
                )
                print(f"[publish] smfields tables: {[r['table_name'] for r in smfields]}", flush=True)

                # Probe ALL SuperMap-related tables to understand what iServer uses for stats
                sm_tables = await conn.fetch(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema='public' AND (LOWER(table_name) LIKE 'sm%' OR LOWER(table_name) LIKE '%stat%')"
                    "ORDER BY table_name"
                )
                print(f"[publish] ALL SM/stat tables: {[r['table_name'] for r in sm_tables]}", flush=True)

                # Inspect smfieldinfo — iServer may use it for field statistics
                try:
                    fi_cols = await conn.fetch(
                        "SELECT column_name, data_type FROM information_schema.columns "
                        "WHERE table_schema='public' AND table_name='smfieldinfo' ORDER BY ordinal_position"
                    )
                    print(f"[publish] smfieldinfo columns: {[(r['column_name'], r['data_type']) for r in fi_cols]}", flush=True)

                    fi_rows = await conn.fetch("SELECT * FROM smfieldinfo LIMIT 3")
                    print(f"[publish] smfieldinfo sample rows: {[dict(r) for r in fi_rows]}", flush=True)

                    fi_count = await conn.fetchval("SELECT COUNT(*) FROM smfieldinfo")
                    print(f"[publish] smfieldinfo total rows: {fi_count}", flush=True)
                except Exception as fi_e:
                    print(f"[publish] smfieldinfo inspect error: {fi_e}", flush=True)

                # Test MIN directly on our table to confirm PostgreSQL can compute it
                try:
                    min_val = await conn.fetchval(f'SELECT MIN(smid) FROM "{name}"')
                    max_val = await conn.fetchval(f'SELECT MAX(smid) FROM "{name}"')
                    print(f"[publish] direct MIN/MAX smid: {min_val}/{max_val}", flush=True)
                except Exception as mm_e:
                    print(f"[publish] direct MIN/MAX error: {mm_e}", flush=True)

                # Check GiST spatial index on geometry (smindextype=7 requires it)
                geom_col_check = await conn.fetchval(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name=$1 "
                    "AND udt_name IN ('geometry','geography') LIMIT 1", name
                )
                if geom_col_check:
                    gist_exists = await conn.fetchval(
                        "SELECT EXISTS(SELECT 1 FROM pg_indexes "
                        "WHERE schemaname='public' AND tablename=$1 "
                        "AND indexdef LIKE '%gist%')", name
                    )
                    print(f"[publish] GiST spatial index exists: {gist_exists}", flush=True)
                    if not gist_exists:
                        try:
                            await conn.execute(
                                f'CREATE INDEX IF NOT EXISTS "idx_{name}_smgeometry" '
                                f'ON "{name}" USING GIST ("{geom_col_check}")'
                            )
                            print(f"[publish] created GiST index on {name}.{geom_col_check}", flush=True)
                        except Exception as idx_e:
                            print(f"[publish] GiST index creation error: {idx_e}", flush=True)

                # Grant SELECT to all roles so iServer's DB user can read the table
                try:
                    await conn.execute(f'GRANT SELECT ON "{name}" TO PUBLIC')
                    print(f"[publish] granted SELECT on {name} to PUBLIC", flush=True)
                except Exception as gr_e:
                    print(f"[publish] GRANT error: {gr_e}", flush=True)

                # Update smindextype to 1 (default, no R-tree) — smindextype=7 causes
                # jdbc-data-server to use R-tree statistics code which may be buggy
                try:
                    await conn.execute(
                        "UPDATE smregister SET smindextype=1, smoption=64000 "
                        "WHERE LOWER(smdatasetname)=LOWER($1)", name
                    )
                    print(f"[publish] smregister: set smindextype=1 smoption=64000 for {name}", flush=True)
                except Exception as upd_e:
                    print(f"[publish] smregister update error: {upd_e}", flush=True)

                # ── Populate smfieldinfo so StatisticResource can find field types ───
                # iServer's StatisticResource looks up smfieldinfo before computing MIN/MAX.
                # If the field isn't there, it returns 400.
                try:
                    ds_id = await conn.fetchval(
                        "SELECT smdatasetid FROM smregister WHERE LOWER(smdatasetname)=LOWER($1)", name
                    )
                    if ds_id:
                        existing_fi = await conn.fetch(
                            "SELECT smfieldname FROM smfieldinfo WHERE smdatasetid=$1", ds_id
                        )
                        existing_names = {r["smfieldname"].lower() for r in existing_fi}
                        print(f"[publish] smfieldinfo existing for {name}(id={ds_id}): {existing_names}", flush=True)

                        # SuperMap field type codes (match PostgreSQL udt_name)
                        pg_to_sm = {
                            "int2": 3, "int4": 4, "int8": 5,
                            "float4": 6, "float8": 7,
                            "numeric": 7, "decimal": 7,
                            "varchar": 10, "text": 10, "bpchar": 10,
                            "bool": 1,
                            "date": 8, "timestamp": 8, "timestamptz": 8,
                        }
                        sm_size_map = {1:1, 3:2, 4:4, 5:8, 6:4, 7:8, 8:8, 10:50}

                        def next_smid_fi():
                            return conn.fetchval("SELECT COALESCE(MAX(smid),0)+1 FROM smfieldinfo")

                        # Skip SuperMap system columns (sm-prefixed) except SmUserID which is user-visible
                        SM_SYS_COLS = {"smgeometry", "smid", "smid_0", "smx", "smy", "smleft", "smright",
                                       "smtop", "smbottom", "smperimeter", "smarea", "smlinenumber",
                                       "smuserid", "smgranule"}

                        # Get all user-defined columns
                        user_cols = await conn.fetch(
                            "SELECT column_name, udt_name FROM information_schema.columns "
                            "WHERE table_schema='public' AND table_name=$1 "
                            "ORDER BY ordinal_position", name
                        )

                        inserted = []
                        for col in user_cols:
                            cn = col["column_name"]
                            if cn.lower() in SM_SYS_COLS:
                                continue
                            if cn.lower() in existing_names:
                                continue
                            sm_t = pg_to_sm.get(col["udt_name"].lower(), 10)
                            sm_s = sm_size_map.get(sm_t, 50)
                            nid = await next_smid_fi()
                            await conn.execute(
                                "INSERT INTO smfieldinfo "
                                "(smid,smdatasetid,smfieldname,smfieldcaption,smfieldtype,smfieldformat,smfieldsign,smfielddomain,smfieldupdatable,smfieldsize) "
                                "VALUES ($1,$2,$3,$3,$4,'','',$3,1,$5)",
                                nid, ds_id, cn, sm_t, sm_s
                            )
                            inserted.append(cn)
                        print(f"[publish] smfieldinfo: inserted {inserted} for {name}", flush=True)

                        # Log cerun_10 smfieldinfo for comparison (does it have user fields?)
                        cerun_id = await conn.fetchval(
                            "SELECT smdatasetid FROM smregister WHERE smdatasetname='cerun_10'"
                        )
                        cerun_fi = await conn.fetch(
                            "SELECT smfieldname, smfieldtype FROM smfieldinfo WHERE smdatasetid=$1", cerun_id
                        ) if cerun_id else []
                        print(f"[publish] cerun_10 smfieldinfo({cerun_id}): {[dict(r) for r in cerun_fi]}", flush=True)

                except Exception as fi_e:
                    print(f"[publish] smfieldinfo error: {fi_e}", flush=True)

                # List ALL smregister rows to find cerun_10 and other polygon datasets
                all_rows = await conn.fetch(
                    "SELECT smdatasetname, smdatasettype, smindextype, smoption, smgeostoretype FROM smregister ORDER BY smdatasetid"
                )
                print(f"[publish] ALL smregister rows: {[dict(r) for r in all_rows]}", flush=True)

                if not already:
                    # Get a polygon template row (smdatasettype=5 = REGION) to copy tolerances
                    template = await conn.fetchrow(
                        "SELECT * FROM smregister WHERE smdatasettype=5 LIMIT 1"
                    )
                    if not template:
                        template = await conn.fetchrow("SELECT * FROM smregister LIMIT 1")
                    print(f"[publish] smregister template: {dict(template) if template else None}", flush=True)

                    # Compute bounding box and record count for the new table
                    geom_col = await conn.fetchval(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema='public' AND table_name=$1 "
                        "AND udt_name IN ('geometry','geography') LIMIT 1", name
                    )
                    bbox = {"left": 0, "bottom": 0, "right": 0, "top": 0}
                    if geom_col:
                        ext = await conn.fetchrow(
                            f'SELECT ST_XMin(ext) AS l, ST_YMin(ext) AS b, ST_XMax(ext) AS r, ST_YMax(ext) AS t '
                            f'FROM (SELECT ST_Extent("{geom_col}"::geometry) AS ext FROM "{name}") q'
                        )
                        if ext and ext["l"] is not None:
                            bbox = {"left": float(ext["l"]), "bottom": float(ext["b"]),
                                    "right": float(ext["r"]), "top": float(ext["t"])}
                    rec_count = await conn.fetchval(f'SELECT COUNT(*) FROM "{name}"')

                    # Generate next dataset ID
                    max_id = await conn.fetchval("SELECT COALESCE(MAX(smdatasetid), 0) FROM smregister")
                    new_id = int(max_id) + 1

                    # Defaults from template, or safe fallbacks
                    def tget(key, default=None):
                        return template[key] if template and key in template.keys() else default

                    await conn.execute("""
                        INSERT INTO smregister (
                            smdatasetid, smdatasetname, smtablename, smparentid, smdatasettype,
                            smrecordcount, smindextype, smleft, smright, smtop, smbottom,
                            smminz, smmaxz, smoption, smenctype, smdescription, smextinfo,
                            smgeostoretype, smtolerancefuzzy, smtolerancedangle,
                            smtolerancenodesnap, smtolerancesmallpolygon, smtolerancegrain,
                            smoptimizecount, smoptimizeratio, smlastupdatetime,
                            smcreator, smidcol, smsrid, smgroupid, smgeocol,
                            smschema, smprojectinfo, smrelationship, smsubtypes
                        ) VALUES (
                            $1,$2,$3,$4,$5,
                            $6,$7,$8,$9,$10,$11,
                            $12,$13,$14,$15,$16,$17,
                            $18,$19,$20,
                            $21,$22,$23,
                            $24,$25,$26,
                            $27,$28,$29,$30,$31,
                            $32,$33,$34,$35
                        )
                        ON CONFLICT DO NOTHING
                    """,
                        new_id, name, name,
                        tget("smparentid", 0), tget("smdatasettype", 5),
                        int(rec_count), tget("smindextype", 0),
                        bbox["left"], bbox["right"], bbox["top"], bbox["bottom"],
                        tget("smminz", 0.0), tget("smmaxz", 0.0),
                        tget("smoption", 0), tget("smenctype", 0),
                        "", "", tget("smgeostoretype", 0),
                        tget("smtolerancefuzzy", 1e-7), tget("smtolerancedangle", 1e-7),
                        tget("smtolerancenodesnap", 1e-7), tget("smtolerancesmallpolygon", 0.0),
                        tget("smtolerancegrain", 1e-7),
                        tget("smoptimizecount", 0), tget("smoptimizeratio", 0.0),
                        None,  # smlastupdatetime
                        tget("smcreator", "system"), "smid", 4326,
                        tget("smgroupid", 0), geom_col or "smgeometry",
                        "public", None, None, None
                    )
                    print(f"[publish] smregister: inserted id={new_id} for {name} bbox={bbox} count={rec_count}", flush=True)

                    # Copy smfields table if it exists (e.g. smfields_cerun_10 → smfields_{name})
                    smf_src = await conn.fetchval(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema='public' AND LOWER(table_name) LIKE 'smfields%' LIMIT 1"
                    )
                    if smf_src:
                        print(f"[publish] smfields source table: {smf_src}", flush=True)
                        # Don't copy - just log; field structure varies too much per dataset
                    else:
                        print(f"[publish] no smfields table found", flush=True)

    except Exception as smreg_e:
        print(f"[publish] smregister error: {smreg_e}", flush=True)

    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO _md_publish_status
                (table_name, iportal_id, publish_status, publish_date, error_message, updated_at)
            VALUES ($1, $2, 'published', NOW(), NULL, NOW())
            ON CONFLICT (table_name) DO UPDATE SET
                iportal_id     = EXCLUDED.iportal_id,
                publish_status = 'published',
                publish_date   = NOW(),
                error_message  = NULL,
                updated_at     = NOW()
        """, name, iportal_id)

    # Direct iServer dataset URL (no /name/ prefix — matches user-confirmed format)
    iserver_dataset_url = (
        f"{iserver_svc_url}/data/datasources/{iserver_ds}/datasets/{name}"
    )

    print(f"[publish] RETURN isServerUrl={iserver_dataset_url!r}", flush=True)
    print(f"[publish] RETURN proxiedUrl={proxied_url!r}", flush=True)

    return {
        "success": True,
        "iportalId": iportal_id,
        "isServerUrl": iserver_dataset_url,
        "isServerServiceUrl": f"{iserver_svc_url}/data",
        "proxiedUrl": proxied_url or "",
    }


@app.api_route("/api/tables/{name}/fix-nan", methods=["GET", "POST"])
async def fix_nan_values(name: str):
    """Clean NaN/Inf float values and populate zero smarea/smperimeter."""
    await assert_valid_table(name)
    cleaned = {}
    async with pool.acquire() as conn:
        # 1. Replace NaN/Inf with NULL
        float_cols = await conn.fetch("""
            SELECT column_name FROM information_schema.columns
            WHERE table_schema='public' AND table_name=$1
              AND udt_name IN ('float4','float8','numeric','decimal','real')
        """, name)
        for fc in float_cols:
            col = fc["column_name"]
            try:
                res = await conn.execute(
                    f'UPDATE "{name}" SET "{col}" = NULL '
                    f'WHERE "{col}" = \'NaN\'::float OR "{col}" = \'Infinity\'::float OR "{col}" = \'-Infinity\'::float'
                )
                cleaned[col] = res
            except Exception as e:
                cleaned[col] = f"error: {e}"

        # 2. Populate smarea/smperimeter from geometry if all-zero
        geom_col = await conn.fetchval(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=$1 "
            "AND udt_name IN ('geometry','geography') LIMIT 1", name
        )
        if geom_col:
            for sm_field, expr in [
                ("smarea",      f'ST_Area(ST_Transform("{geom_col}"::geometry, 3857))'),
                ("smperimeter", f'ST_Perimeter(ST_Transform("{geom_col}"::geometry, 3857))'),
            ]:
                has_col = await conn.fetchval(
                    "SELECT COUNT(*) FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name=$1 AND column_name=$2", name, sm_field
                )
                if has_col:
                    all_zero = await conn.fetchval(f'SELECT COUNT(*) FROM "{name}" WHERE "{sm_field}" != 0')
                    if all_zero == 0:
                        try:
                            res = await conn.execute(f'UPDATE "{name}" SET "{sm_field}" = {expr}')
                            cleaned[sm_field] = f"populated from geometry: {res}"
                        except Exception as e:
                            cleaned[sm_field] = f"populate error: {e}"

    return {"success": True, "cleaned": cleaned}


@app.post("/api/tables/{name}/unpublish")
async def unpublish_table(name: str):
    await assert_valid_table(name)

    iportal_base = os.getenv("IPORTAL_URL", "http://172.29.160.1:8190") + "/iportal"
    iportal_user = os.getenv("IPORTAL_USERNAME", "mgt09")
    iportal_pass = os.getenv("IPORTAL_PASSWORD", "Megat@zim09")

    # Get stored iPortal data item ID
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT iportal_id FROM _md_publish_status WHERE table_name = $1", name
        )
    iportal_id = row["iportal_id"] if row else None

    if iportal_id and httpx is not None:
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                # Login
                await client.post(f"{iportal_base}/web/login.json",
                    json={"username": iportal_user, "password": iportal_pass})
                # Delete data item from iPortal
                del_resp = await client.delete(
                    f"{iportal_base}/web/mycontent/datas/{iportal_id}.json"
                )
                print(f"[unpublish] iPortal delete {iportal_id}: HTTP {del_resp.status_code} — {del_resp.text[:150]}")
        except Exception as e:
            print(f"[unpublish] iPortal delete error: {e}")
            # Continue — remove local record regardless

    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM _md_publish_status WHERE table_name = $1", name)

    return {"success": True}


# ── SuperMap iServer-compatible Data Service API ───────────────────────────────
# Exposes PostgreSQL tables as a SuperMap REST Data Service so iPortal
# dashboard can query featureResults directly — no iServer needed.

_SM_DS = "postgres"   # datasource name exposed to iPortal


@app.get("/iserver")
@app.get("/iserver.json")
async def sm_iserver_root():
    return JSONResponse({
        "productName": "SuperMap iServer",
        "productVersion": "10.2.0",
        "childUriList": ["/iserver/services"]
    })


@app.get("/iserver/services")
@app.get("/iserver/services.json")
async def sm_iserver_services():
    """List all published tables as RESTDATA services so iPortal discovers them."""
    services = [{
        "name": "data-postgres",
        "type": "DataImpl",
        "serviceType": "RESTDATA",
        "serviceAddress": "/iserver/services/data-postgres/rest",
        "enabled": True,
        "serviceStatus": "OK",
        "interfaceType": "REST"
    }]
    try:
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT table_name FROM _md_publish_status WHERE publish_status='published'"
            )
            for row in rows:
                tbl = row["table_name"]
                services.append({
                    "name": f"data-{tbl}",
                    "type": "DataImpl",
                    "serviceType": "RESTDATA",
                    "serviceAddress": f"/iserver/services/data-{tbl}/rest",
                    "enabled": True,
                    "serviceStatus": "OK",
                    "interfaceType": "REST"
                })
    except Exception:
        pass
    return JSONResponse({"services": services, "serviceCount": len(services)})


def _geojson_to_sm(g: dict) -> dict | None:
    """Convert a GeoJSON geometry dict to SuperMap geometry format."""
    if not g:
        return None
    t = g.get("type", "")
    c = g.get("coordinates", [])

    def pts(coords):
        return [{"x": p[0], "y": p[1]} for p in coords]

    def center(points):
        if not points:
            return {"x": 0, "y": 0}
        return {"x": sum(p["x"] for p in points) / len(points),
                "y": sum(p["y"] for p in points) / len(points)}

    if t == "Point":
        p = {"x": c[0], "y": c[1]}
        return {"type": "POINT", "id": 0, "parts": [1], "points": [p], "center": p, "style": None}

    if t == "MultiPoint":
        p = pts(c)
        return {"type": "MULTIPOINT", "id": 0, "parts": [len(p)], "points": p, "center": center(p), "style": None}

    if t == "LineString":
        p = pts(c)
        return {"type": "LINE", "id": 0, "parts": [len(p)], "points": p, "style": None}

    if t == "MultiLineString":
        all_pts, parts = [], []
        for line in c:
            lp = pts(line); parts.append(len(lp)); all_pts.extend(lp)
        return {"type": "LINE", "id": 0, "parts": parts, "points": all_pts, "style": None}

    if t == "Polygon":
        all_pts, parts = [], []
        for ring in c:
            rp = pts(ring); parts.append(len(rp)); all_pts.extend(rp)
        return {"type": "REGION", "id": 0, "parts": parts, "points": all_pts, "center": center(all_pts), "style": None}

    if t == "MultiPolygon":
        all_pts, parts = [], []
        for poly in c:
            for ring in poly:
                rp = pts(ring); parts.append(len(rp)); all_pts.extend(rp)
        return {"type": "REGION", "id": 0, "parts": parts, "points": all_pts, "center": center(all_pts), "style": None}

    return None


@app.get("/iserver/services/data-postgres/rest")
@app.get("/iserver/services/data-postgres/rest.json")
async def sm_service_root():
    return JSONResponse({
        "name": "data-postgres",
        "type": "DataImpl",
        "components": ["data"],
        "enabled": True,
        "interfaceType": "REST",
        "serviceStatus": "OK"
    })


@app.get("/iserver/services/data-postgres/rest/data")
@app.get("/iserver/services/data-postgres/rest/data.json")
async def sm_data_root():
    return JSONResponse({
        "supportedMediaTypes": ["application/json"],
        "datasourceNames": [_SM_DS],
        "datasourceCount": 1,
        "childUriList": [f"/iserver/services/data-postgres/rest/data/datasources"]
    })


@app.get("/iserver/services/data-postgres/rest/data/datasources")
@app.get("/iserver/services/data-postgres/rest/data/datasources.json")
async def sm_datasources():
    return JSONResponse({
        "datasourceNames": [_SM_DS],
        "datasourceCount": 1,
        "childUriList": [f"/iserver/services/data-postgres/rest/data/datasources/name/{_SM_DS}"]
    })


@app.get("/iserver/services/data-postgres/rest/data/datasources/name/{ds}")
@app.get("/iserver/services/data-postgres/rest/data/datasources/name/{ds}.json")
async def sm_datasource_info(ds: str):
    return JSONResponse({
        "datasourceName": ds,
        "datasourceType": "POSTGRESQL",
        "childUriList": [f"/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets"]
    })


@app.get("/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets")
@app.get("/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets.json")
async def sm_datasets(ds: str):
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT c.relname FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r'
              AND c.relname NOT LIKE '\\_md%'
              AND c.relname NOT LIKE 'sm%'
              AND c.relname NOT IN ('spatial_ref_sys','worksheet','sheet1')
            ORDER BY c.relname
        """)
    names = [r["relname"] for r in rows]
    return JSONResponse({
        "datasetCount": len(names),
        "datasetNames": names,
        "childUriList": [
            f"/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets/name/{n}"
            for n in names
        ]
    })


@app.get("/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets/name/{tbl}.json")
@app.get("/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets/name/{tbl}")
async def sm_dataset_info(ds: str, tbl: str):
    async with pool.acquire() as conn:
        count = await conn.fetchval(f'SELECT COUNT(*) FROM "{tbl}"')
        geom_col = await conn.fetchrow("""
            SELECT column_name FROM information_schema.columns
            WHERE table_schema='public' AND table_name=$1
              AND udt_name IN ('geometry','geography') LIMIT 1
        """, tbl)
        bounds = None
        if geom_col:
            gcol = geom_col["column_name"]
            b = await conn.fetchrow(
                f'SELECT ST_XMin(e) l, ST_YMin(e) b, ST_XMax(e) r, ST_YMax(e) t '
                f'FROM (SELECT ST_Extent("{gcol}"::geometry) e FROM "{tbl}") s'
            )
            if b and b["l"] is not None:
                bounds = {"left": b["l"], "bottom": b["b"], "right": b["r"], "top": b["t"],
                          "leftBottom": {"x": b["l"], "y": b["b"]},
                          "rightTop": {"x": b["r"], "y": b["t"]}}
    return JSONResponse({
        "datasetInfo": {
            "name": tbl, "type": "REGION", "recordCount": int(count),
            "dataSourceName": _SM_DS, "tableName": tbl,
            "bounds": bounds,
            "prjCoordSys": {"epsgCode": 4326, "name": "GCS_WGS_1984",
                            "type": "PCS_EARTH_LONGITUDE_LATITUDE"}
        }
    })


def _pg_type_to_sm(udt: str) -> str:
    """Map PostgreSQL udt_name to SuperMap field type."""
    udt = udt.lower()
    if udt in ("int2", "int4", "int8", "integer", "bigint", "smallint"):
        return "INT64"
    if udt in ("float4", "float8", "numeric", "decimal", "real", "double precision"):
        return "DOUBLE"
    if udt in ("bool", "boolean"):
        return "BOOLEAN"
    if udt in ("date", "timestamp", "timestamptz", "timestamp without time zone", "timestamp with time zone"):
        return "DATETIME"
    if udt in ("geometry", "geography"):
        return "GEOMETRY"
    return "WTEXT"


@app.get("/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets/name/{tbl}/fields")
@app.get("/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets/name/{tbl}/fields.json")
async def sm_fields(ds: str, tbl: str):
    async with pool.acquire() as conn:
        cols = await conn.fetch("""
            SELECT column_name, udt_name
            FROM information_schema.columns
            WHERE table_schema='public' AND table_name=$1
            ORDER BY ordinal_position
        """, tbl)
    fields = []
    for c in cols:
        sm_type = _pg_type_to_sm(c["udt_name"])
        fields.append({
            "name": c["column_name"],
            "type": sm_type,
            "caption": c["column_name"],
            "maxLength": 255,
            "defaultValue": "",
            "isRequired": False,
            "isSystemField": c["column_name"].lower().startswith("sm")
        })
    return JSONResponse({"fieldCount": len(fields), "fields": fields})


# ── iPortal debug: inspect registered nodes & find our node ID ─────────────────
@app.get("/api/iportal/debug")
async def iportal_debug():
    iportal_base = os.getenv("IPORTAL_URL", "http://172.29.160.1:8190") + "/iportal"
    iportal_user = os.getenv("IPORTAL_USERNAME", "mgt09")
    iportal_pass = os.getenv("IPORTAL_PASSWORD", "Megat@zim09")
    result = {}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            await client.post(f"{iportal_base}/web/login.json",
                json={"username": iportal_user, "password": iportal_pass})
            r = await client.get(f"{iportal_base}/web/iserverservices.json")
            result["iserverservices"] = {"status": r.status_code, "body": r.json() if r.status_code == 200 else r.text[:500]}
            r2 = await client.get(f"{iportal_base}/web/services.json")
            result["services"] = {"status": r2.status_code, "body": r2.text[:500]}
    except Exception as e:
        result["error"] = str(e)
    return JSONResponse(result)


# ── Helper: resolve any table name iPortal might send ─────────────────────────
async def _resolve_tbl(conn, raw: str) -> str | None:
    """Try to find a PostgreSQL table from any iPortal-style name."""
    # Exact match
    if await conn.fetchval("SELECT EXISTS(SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name=$1)", raw):
        return raw
    # Strip ms_ prefix and trailing numeric tokens
    candidate = raw[3:] if raw.startswith("ms_") else raw
    parts = candidate.split("_")
    while parts and parts[-1].isdigit():
        parts.pop()
    candidate = "_".join(parts)
    if candidate and await conn.fetchval("SELECT EXISTS(SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name=$1)", candidate):
        return candidate
    # Lookup via publish status
    pub = await conn.fetchval("SELECT table_name FROM _md_publish_status WHERE $1 LIKE '%' || table_name || '%' LIMIT 1", raw)
    if pub:
        return pub
    # Fuzzy LIKE (need at least 4 chars)
    if len(candidate) >= 4:
        alt = await conn.fetchval(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public' "
            "AND table_name NOT LIKE '\\_md%' AND table_name LIKE $1 LIMIT 1", f"%{candidate}%"
        )
        if alt:
            return alt
    return None


# ── Wildcard iServer routes: accept any service name iPortal assigns ───────────
# These handle proxy calls like /iserver/services/data_1203337151/rest/...

@app.get("/iserver/services/{svc}/rest")
@app.get("/iserver/services/{svc}/rest.json")
async def sm_svc_root(svc: str, request: Request):
    print(f"[iserver] GET /iserver/services/{svc}/rest from {request.client}", flush=True)
    return JSONResponse({
        "name": svc, "type": "DataImpl", "components": ["data"],
        "enabled": True, "interfaceType": "REST", "serviceStatus": "OK",
        "serviceAddress": str(request.base_url) + f"iserver/services/{svc}/rest",
    })

@app.get("/iserver/services/{svc}/rest/data")
@app.get("/iserver/services/{svc}/rest/data.json")
async def sm_svc_data(svc: str):
    return JSONResponse({"resourceType": "DataService",
        "childUriList": [f"/iserver/services/{svc}/rest/data/datasources",
                         f"/iserver/services/{svc}/rest/data/featureResults"]})

@app.get("/iserver/services/{svc}/rest/data/datasources")
@app.get("/iserver/services/{svc}/rest/data/datasources.json")
async def sm_svc_datasources(svc: str):
    return await sm_datasources()

@app.get("/iserver/services/{svc}/rest/data/datasources/name/{ds}")
@app.get("/iserver/services/{svc}/rest/data/datasources/name/{ds}.json")
async def sm_svc_datasource(svc: str, ds: str):
    return await sm_datasource_info(ds)

@app.get("/iserver/services/{svc}/rest/data/datasources/name/{ds}/datasets")
@app.get("/iserver/services/{svc}/rest/data/datasources/name/{ds}/datasets.json")
async def sm_svc_datasets(svc: str, ds: str):
    return await sm_datasets(ds)

@app.get("/iserver/services/{svc}/rest/data/datasources/name/{ds}/datasets/name/{tbl}")
@app.get("/iserver/services/{svc}/rest/data/datasources/name/{ds}/datasets/name/{tbl}.json")
async def sm_svc_dataset(svc: str, ds: str, tbl: str):
    async with pool.acquire() as conn:
        tbl = await _resolve_tbl(conn, tbl) or tbl
    return await sm_dataset_info(ds, tbl)

@app.get("/iserver/services/{svc}/rest/data/datasources/name/{ds}/datasets/name/{tbl}/fields")
@app.get("/iserver/services/{svc}/rest/data/datasources/name/{ds}/datasets/name/{tbl}/fields.json")
async def sm_svc_fields(svc: str, ds: str, tbl: str):
    async with pool.acquire() as conn:
        tbl = await _resolve_tbl(conn, tbl) or tbl
    return await sm_fields(ds, tbl)


# ── Field statistics: MIN / MAX / DISTINCT (used by classification panel) ──────
async def _field_stat(tbl: str, field: str, stat: str):
    import math as _math, decimal as _decimal
    async with pool.acquire() as conn:
        tbl = await _resolve_tbl(conn, tbl) or tbl
        # Verify column exists
        col_exists = await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=$1 AND column_name=$2)", tbl, field
        )
        if not col_exists:
            return JSONResponse({"statResult": None})
        if stat.upper() == "DISTINCT":
            rows = await conn.fetch(f'SELECT DISTINCT "{field}" FROM "{tbl}" WHERE "{field}" IS NOT NULL ORDER BY "{field}" LIMIT 1000')
            vals = []
            for r in rows:
                v = r[0]
                if v is None:
                    continue
                if isinstance(v, float) and (_math.isnan(v) or _math.isinf(v)):
                    continue
                vals.append(str(v))
            return JSONResponse({"statResult": vals, "count": len(vals)})
        else:
            v = await conn.fetchval(f'SELECT {stat.upper()}("{field}") FROM "{tbl}"')
            if v is None:
                return JSONResponse({"statResult": None})
            if isinstance(v, float) and (_math.isnan(v) or _math.isinf(v)):
                return JSONResponse({"statResult": None})
            if isinstance(v, _decimal.Decimal):
                v = float(v)
            return JSONResponse({"statResult": str(v) if not isinstance(v, (int, float)) else v})


for _stat_name in ("MIN", "MAX", "DISTINCT", "SUM", "AVERAGE", "STDDEVIATION", "VARIANCE"):
    for _path_tpl in [
        "/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets/name/{tbl}/fields/{field}/" + _stat_name,
        "/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets/name/{tbl}/fields/{field}/" + _stat_name + ".json",
        "/iserver/services/{svc}/rest/data/datasources/name/{ds}/datasets/name/{tbl}/fields/{field}/" + _stat_name,
        "/iserver/services/{svc}/rest/data/datasources/name/{ds}/datasets/name/{tbl}/fields/{field}/" + _stat_name + ".json",
    ]:
        def _make_stat_handler(stat=_stat_name):
            async def _handler(tbl: str, field: str, ds: str = "postgres", svc: str = "data-postgres"):
                return await _field_stat(tbl, field, stat)
            _handler.__name__ = f"sm_stat_{stat}_{id(_handler)}"
            return _handler
        app.add_api_route(_path_tpl, _make_stat_handler(_stat_name), methods=["GET"])


# ── Wildcard featureResults for any service name ───────────────────────────────
@app.api_route("/iserver/services/{svc}/rest/data/featureResults", methods=["GET", "POST"])
@app.api_route("/iserver/services/{svc}/rest/data/featureResults.json", methods=["GET", "POST"])
async def sm_svc_feature_results(svc: str, request: Request):
    return await sm_feature_results(request)


# ── Dataset-level featureResults (some iPortal versions call this path) ────────
@app.api_route(
    "/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets/name/{tbl}/featureResults",
    methods=["GET", "POST"]
)
@app.api_route(
    "/iserver/services/data-postgres/rest/data/datasources/name/{ds}/datasets/name/{tbl}/featureResults.json",
    methods=["GET", "POST"]
)
async def sm_dataset_feature_results(ds: str, tbl: str, request: Request):
    """Dataset-level featureResults — rewrites body to include datasetNames and delegates."""
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    body.setdefault("datasetNames", [f"{ds}:{tbl}"])
    print(f"[featureResults/dataset] ds={ds} tbl={tbl} body={body}", flush=True)

    # Rebuild request-like context and delegate to main handler
    from starlette.datastructures import MutableHeaders
    from starlette.requests import Request as StarletteRequest
    import io

    body_bytes = json.dumps(body).encode()
    scope = dict(request.scope)
    scope["path"] = "/iserver/services/data-postgres/rest/data/featureResults.json"

    async def receive():
        return {"type": "http.request", "body": body_bytes, "more_body": False}

    new_req = StarletteRequest(scope, receive)
    return await sm_feature_results(new_req)


# ── Catch-all: log any /iserver path we haven't implemented ────────────────────
@app.api_route("/iserver/{path:path}", methods=["GET", "POST", "OPTIONS"])
async def sm_catchall(path: str, request: Request):
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    print(f"[iserver CATCHALL] {request.method} /{path} query={dict(request.query_params)} body={str(body)[:200]}", flush=True)
    _last_feature_debug["catchall"] = {
        "method": request.method,
        "path": f"/{path}",
        "query": dict(request.query_params),
        "body": body
    }
    return JSONResponse({"error": "Not implemented", "path": f"/{path}"}, status_code=404)



# Store last featureResults request for debugging
_last_feature_debug: dict = {}


@app.get("/debug/last-feature-request")
async def debug_last_feature_request():
    return JSONResponse(_last_feature_debug)


# Detect geometry/binary columns by udt_name
_GEOM_UDTS = {"geometry", "geography", "bytea"}


@app.api_route(
    "/iserver/services/data-postgres/rest/data/featureResults",
    methods=["GET", "POST"]
)
@app.api_route(
    "/iserver/services/data-postgres/rest/data/featureResults.json",
    methods=["GET", "POST"]
)
async def sm_feature_results(request: Request):
    global _last_feature_debug
    from_idx    = int(request.query_params.get("fromIndex", 0))
    to_idx_raw  = request.query_params.get("toIndex", "99")
    ret_content = request.query_params.get("returnContent", "true").lower() != "false"

    body = {}
    try:
        body = await request.json()
    except Exception:
        pass

    # Merge body params (body takes priority)
    from_idx   = int(body.get("fromIndex", from_idx))
    to_idx_raw = str(body.get("toIndex", to_idx_raw))
    to_idx     = int(to_idx_raw) if to_idx_raw not in ("-1", "") else 9999

    ds_names    = body.get("datasetNames", [])
    mode        = body.get("getFeatureMode", "SQL")
    qp          = body.get("queryParameter") or {}
    attr_filter = (qp.get("attributeFilter") or "").strip()
    bounds      = body.get("bounds")

    _last_feature_debug = {
        "method": request.method,
        "query_params": dict(request.query_params),
        "body": body,
        "parsed": {"from_idx": from_idx, "to_idx": to_idx, "ds_names": ds_names,
                   "mode": mode, "attr_filter": attr_filter}
    }
    print(f"[featureResults] {request.method} ds={ds_names} from={from_idx} to={to_idx} mode={mode} filter={attr_filter!r}", flush=True)

    if not ds_names:
        return JSONResponse({"featureCount": 0, "totalCount": 0, "features": []})

    # Extract table name from "datasource:tablename" or plain name
    tbl = ds_names[0].split(":", 1)[-1]

    async with pool.acquire() as conn:
        async def _resolve_table(name: str) -> str | None:
            """Resolve iPortal dataset name → actual PostgreSQL table name."""
            # 1. Exact match
            if await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM information_schema.tables "
                "WHERE table_schema='public' AND table_name=$1)", name
            ):
                return name

            # 2. iPortal wraps names as ms_{original}_{timestamp}_{userId}
            #    Strip "ms_" prefix and trailing numeric parts to recover original
            candidate = name
            if candidate.startswith("ms_"):
                candidate = candidate[3:]           # remove ms_ prefix
            # Remove trailing underscore-separated numeric tokens (timestamp, userId)
            parts = candidate.split("_")
            while parts and parts[-1].isdigit():
                parts.pop()
            candidate = "_".join(parts)

            if candidate and candidate != name:
                if await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema='public' AND table_name=$1)", candidate
                ):
                    print(f"[featureResults] resolved '{name}' -> '{candidate}'", flush=True)
                    return candidate

            # 3. Check _md_publish_status for any published table whose name is a substring
            pub = await conn.fetchval(
                "SELECT table_name FROM _md_publish_status "
                "WHERE $1 LIKE '%' || table_name || '%' LIMIT 1", name
            )
            if pub:
                print(f"[featureResults] resolved via publish_status '{name}' -> '{pub}'", flush=True)
                return pub

            # 4. Last resort: LIKE match (avoid single-char prefix matches)
            if len(candidate) >= 4:
                alt = await conn.fetchval(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema='public' AND table_name NOT LIKE '\\_md%' "
                    "AND table_name LIKE $1 LIMIT 1", f"%{candidate}%"
                )
                if alt:
                    print(f"[featureResults] fuzzy matched '{name}' -> '{alt}'", flush=True)
                    return alt

            return None

        tbl = await _resolve_table(tbl)
        if not tbl:
            print(f"[featureResults] table not found: {ds_names[0]}", flush=True)
            return JSONResponse({"featureCount": 0, "totalCount": 0, "features": []})

        cols = await conn.fetch("""
            SELECT column_name, udt_name FROM information_schema.columns
            WHERE table_schema='public' AND table_name=$1 ORDER BY ordinal_position
        """, tbl)

        # Exclude geometry/binary columns
        def _is_geom(udt: str) -> bool:
            u = udt.lower()
            return u in _GEOM_UDTS or "geom" in u

        geom_col  = next((c["column_name"] for c in cols if _is_geom(c["udt_name"])), None)
        data_cols = [c for c in cols if not _is_geom(c["udt_name"])]

        selects = [f'"{c["column_name"]}"' for c in data_cols]
        if geom_col:
            selects.append(
                f'ST_AsGeoJSON(ST_SetSRID("{geom_col}"::geometry, 4326)) AS __geom__'
            )

        where = []
        if attr_filter:
            where.append(f"({attr_filter})")
        if bounds and geom_col:
            lx = bounds.get("leftBottom", {}).get("x", -180)
            ly = bounds.get("leftBottom", {}).get("y", -90)
            rx = bounds.get("rightTop",  {}).get("x",  180)
            ry = bounds.get("rightTop",  {}).get("y",   90)
            where.append(
                f'ST_Intersects("{geom_col}"::geometry, ST_MakeEnvelope({lx},{ly},{rx},{ry},4326))'
            )

        where_sql = f"WHERE {' AND '.join(where)}" if where else ""
        limit     = max(1, to_idx - from_idx + 1)

        total = await conn.fetchval(f'SELECT COUNT(*) FROM "{tbl}" {where_sql}')
        rows  = await conn.fetch(
            f'SELECT {", ".join(selects)} FROM "{tbl}" {where_sql} '
            f'LIMIT {limit} OFFSET {from_idx}'
        )

    import math as _math
    import decimal as _decimal

    field_names = [c["column_name"] for c in data_cols]
    features = []
    for i, row in enumerate(rows):
        vals = []
        for c in data_cols:
            try:
                v = row[c["column_name"]]
                if v is None:
                    vals.append(None)
                elif isinstance(v, float) and (_math.isnan(v) or _math.isinf(v)):
                    vals.append(None)
                elif isinstance(v, _decimal.Decimal):
                    fv = float(v)
                    vals.append(None if (_math.isnan(fv) or _math.isinf(fv)) else str(fv))
                else:
                    vals.append(str(v))
            except Exception as ex:
                print(f"[featureResults] col {c['column_name']} error: {ex}", flush=True)
                vals.append(None)

        geom = None
        if geom_col:
            try:
                raw = row.get("__geom__")
                if raw:
                    geom = _geojson_to_sm(json.loads(raw))
            except Exception as ex:
                print(f"[featureResults] geom error: {ex}", flush=True)

        # Look up actual smid value
        smid_val = from_idx + i + 1
        for j, fn in enumerate(field_names):
            if fn.lower() == "smid":
                try:
                    smid_val = int(vals[j]) if vals[j] else smid_val
                except Exception:
                    pass
                break

        # Build attributes dict for iPortal versions that read by key instead of index
        attrs = {field_names[j]: vals[j] for j in range(len(field_names))}

        features.append({
            "ID": smid_val,
            "fieldNames": field_names,
            "fieldValues": vals,
            "attributes": attrs,
            "geometry": geom
        })

    _last_feature_debug["response_summary"] = {
        "featureCount": int(total),
        "featuresReturned": len(features),
        "fieldNames": field_names,
        "sample_vals": features[0]["fieldValues"][:5] if features else []
    }
    print(f"[featureResults] -> total={total} returned={len(features)} fields={field_names[:5]}", flush=True)

    return JSONResponse({
        "featureCount": int(total),
        "totalCount": int(total),
        "features": features if ret_content else []
    })
