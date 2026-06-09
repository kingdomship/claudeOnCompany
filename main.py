import json
import random
import subprocess
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

PSQL_BASE = "docker compose -f /home/xuwl/files/postgresAndRedis.yml exec -T postgres psql -U postgres -d appdb"


def _escape_params(sql, params):
    if not params:
        return sql
    for i, p in enumerate(params):
        escaped = str(p).replace("'", "''")
        sql = sql.replace(f"${i+1}", f"'{escaped}'", 1)
    return sql


def q(sql, params=None, fetch="all"):
    """Execute a SELECT query, returning a list of dicts."""
    sql = _escape_params(sql, params)
    cmd = f"{PSQL_BASE} -A -t"
    json_sql = f"SELECT json_agg(t) FROM ({sql}) t"
    result = subprocess.run(
        ["sg", "docker", "-c", cmd],
        input=json_sql, capture_output=True, text=True, timeout=10
    )

    if result.returncode != 0:
        return [] if fetch == "all" else None

    output = result.stdout.strip()
    if not output:
        return [] if fetch == "all" else None

    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return [] if fetch == "all" else None

    if data is None:
        return [] if fetch == "all" else None

    if fetch == "one":
        return data[0] if isinstance(data, list) and data else data
    return data if isinstance(data, list) else [data]


def execute(sql, params=None):
    """Execute DDL/DML, returning True on success."""
    sql = _escape_params(sql, params)
    cmd = f"{PSQL_BASE} -A -t"
    result = subprocess.run(
        ["sg", "docker", "-c", cmd],
        input=sql, capture_output=True, text=True, timeout=10
    )
    return result.returncode == 0


@asynccontextmanager
async def lifespan(app: FastAPI):
    execute("""
        CREATE TABLE IF NOT EXISTS wrong_answers (
            id SERIAL PRIMARY KEY,
            airport_id INTEGER NOT NULL REFERENCES airports(id) ON DELETE CASCADE,
            wrong_count INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT NOW(),
            updated_at TIMESTAMP DEFAULT NOW(),
            UNIQUE(airport_id)
        )
    """)
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/api/regions")
def get_regions():
    rows = q("SELECT region, COUNT(*) as cnt FROM airports GROUP BY region ORDER BY cnt DESC")
    return [{"region": r["region"], "count": r["cnt"]} for r in rows]


@app.get("/api/countries")
def get_countries(region: str = ""):
    if region:
        rows = q("SELECT country FROM airports WHERE region = $1 GROUP BY country ORDER BY country", [region])
    else:
        rows = q("SELECT country FROM airports GROUP BY country ORDER BY country")
    return [r["country"] for r in rows]


@app.get("/api/question")
def get_question(region: str = "", country: str = ""):
    conditions = []
    params = []

    if region:
        params.append(region)
        conditions.append(f"region = ${len(params)}")
    if country:
        params.append(country)
        conditions.append(f"country = ${len(params)}")

    where = " AND ".join(conditions) if conditions else "1=1"
    sql = f"SELECT id, country, airport_name_cn, iata_code, region FROM airports WHERE {where}"
    rows = q(sql, params)

    if not rows:
        return {"error": "no data"}

    row = random.choice(rows)
    return {
        "id": row["id"],
        "country": row["country"],
        "name": row["airport_name_cn"],
        "code": row["iata_code"],
        "region": row["region"],
    }


class VerifyReq(BaseModel):
    id: int
    answer: str


@app.post("/api/verify")
def verify(req: VerifyReq):
    row = q("SELECT iata_code FROM airports WHERE id = $1", [req.id], fetch="one")

    if not row:
        return {"correct": False, "expected": "", "error": "not found"}

    codes = [c.strip().upper() for c in row["iata_code"].split("/")]
    answer = req.answer.strip().upper()
    is_correct = answer in codes

    return {
        "correct": is_correct,
        "expected": row["iata_code"],
        "your_answer": answer,
    }


@app.get("/api/count")
def get_count(region: str = "", country: str = ""):
    conditions = []
    params = []
    if region:
        params.append(region)
        conditions.append(f"region = ${len(params)}")
    if country:
        params.append(country)
        conditions.append(f"country = ${len(params)}")
    where = " AND ".join(conditions) if conditions else "1=1"
    row = q(f"SELECT COUNT(*) as cnt FROM airports WHERE {where}", params, fetch="one")
    return {"count": row["cnt"]}


# ── Wrong Answers APIs ────────────────────────────────────────────

class BatchWrongReq(BaseModel):
    airport_ids: list[int]

@app.post("/api/wrong-answers/batch")
def record_wrong_answers(req: BatchWrongReq):
    if not req.airport_ids:
        return {"ok": True, "upserted": 0}
    # Build a multi-row VALUES clause
    values = ", ".join(f"({aid}, 1, NOW())" for aid in req.airport_ids)
    sql = f"""
        INSERT INTO wrong_answers (airport_id, wrong_count, updated_at)
        VALUES {values}
        ON CONFLICT (airport_id) DO UPDATE SET
            wrong_count = wrong_answers.wrong_count + 1,
            updated_at = NOW()
    """
    ok = execute(sql)
    return {"ok": ok, "upserted": len(req.airport_ids)}


@app.get("/api/wrong-answers")
def list_wrong_answers():
    rows = q("""
        SELECT wa.id, wa.airport_id, wa.wrong_count,
               a.airport_name_cn, a.iata_code, a.country, a.region
        FROM wrong_answers wa JOIN airports a ON wa.airport_id = a.id
        ORDER BY wa.wrong_count DESC
    """)
    return [{
        "id": r["id"],
        "airport_id": r["airport_id"],
        "wrong_count": r["wrong_count"],
        "name": r["airport_name_cn"],
        "code": r["iata_code"],
        "country": r["country"],
        "region": r["region"],
    } for r in rows]


class DeleteWrongReq(BaseModel):
    ids: list[int]

@app.delete("/api/wrong-answers")
def delete_wrong_answers(req: DeleteWrongReq):
    if not req.ids:
        return {"ok": True, "deleted": 0}
    id_list = ",".join(str(i) for i in req.ids)
    sql = f"DELETE FROM wrong_answers WHERE id IN ({id_list})"
    ok = execute(sql)
    return {"ok": ok, "deleted": len(req.ids)}


@app.get("/api/wrong-question")
def get_wrong_question():
    row = q("""
        SELECT a.id, a.country, a.airport_name_cn, a.iata_code, a.region
        FROM airports a JOIN wrong_answers wa ON a.id = wa.airport_id
        ORDER BY RANDOM() LIMIT 1
    """, fetch="one")
    if not row:
        return {"error": "no data"}
    return {
        "id": row["id"],
        "country": row["country"],
        "name": row["airport_name_cn"],
        "code": row["iata_code"],
        "region": row["region"],
    }


@app.get("/api/wrong-count")
def get_wrong_count():
    row = q("SELECT COUNT(*) as cnt FROM wrong_answers", fetch="one")
    return {"count": row["cnt"]}


app.mount("/", StaticFiles(directory="static", html=True), name="static")
