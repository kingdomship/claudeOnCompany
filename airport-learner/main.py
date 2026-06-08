import json
import random
import subprocess
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

app = FastAPI()

PSQL_BASE = "docker compose -f /home/xuwl/files/postgresAndRedis.yml exec -T postgres psql -U postgres -d appdb"


def q(sql, params=None, fetch="all"):
    """Execute a query via docker exec psql, returning a list of dicts."""
    if params:
        for i, p in enumerate(params):
            escaped = str(p).replace("'", "''")
            sql = sql.replace(f"${i+1}", f"'{escaped}'", 1)

    # Pipe SQL via stdin to avoid shell quoting issues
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


app.mount("/", StaticFiles(directory="static", html=True), name="static")
