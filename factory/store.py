"""Jobs and the money ledger (SQLite)."""
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

from . import config

_lock = threading.RLock()


@contextmanager
def _db():
    config.DATA.mkdir(parents=True, exist_ok=True)
    with _lock:
        con = sqlite3.connect(config.DATA / "factory.db", timeout=30)
        con.row_factory = sqlite3.Row
        try:
            con.executescript(
                "CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, created REAL, data TEXT);"
                "CREATE TABLE IF NOT EXISTS spend(ts REAL, job TEXT, what TEXT, inr REAL);"
            )
            with con:
                yield con
        finally:
            con.close()


def create_job(topic: str) -> dict:
    job = {"id": uuid.uuid4().hex[:10], "created": time.time(), "topic": topic, "status": "queued",
           "message": "Waiting", "progress": 0}
    with _db() as con:
        con.execute("INSERT INTO jobs VALUES(?,?,?)", (job["id"], job["created"], json.dumps(job)))
    return job


def get_job(job_id: str):
    with _db() as con:
        row = con.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
    return json.loads(row["data"]) if row else None


def update_job(job_id: str, **changes) -> dict:
    with _lock:
        job = get_job(job_id)
        job.update(changes)
        with _db() as con:
            con.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(job, ensure_ascii=False), job_id))
    return job


def delete_job(job_id: str) -> None:
    with _db() as con:  # the spend ledger is kept: money already spent still counts
        con.execute("DELETE FROM jobs WHERE id=?", (job_id,))


def list_jobs(limit: int = 50) -> list:
    with _db() as con:
        rows = con.execute("SELECT data FROM jobs ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
    return [json.loads(r["data"]) for r in rows]


# ------------------------------------------------------------ budget
def spent_inr() -> float:
    since = 0.0
    if config.settings()["budget_period"] == "month":
        now = time.localtime()
        since = time.mktime((now.tm_year, now.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    with _db() as con:
        return float(con.execute("SELECT COALESCE(SUM(inr),0) FROM spend WHERE ts>=?", (since,)).fetchone()[0])


def refund(job_id: str, what: str, usd: float) -> None:
    with _db() as con:
        con.execute("INSERT INTO spend VALUES(?,?,?,?)", (time.time(), job_id, what, -usd * config.settings()["usd_inr"]))


def charge(job_id: str, what: str, usd: float) -> bool:
    """Reserve money BEFORE a paid call. Returns False if it would cross the cap."""
    s = config.settings()
    inr = usd * s["usd_inr"]
    with _lock:
        if spent_inr() + inr > s["budget_inr"]:
            return False
        with _db() as con:
            con.execute("INSERT INTO spend VALUES(?,?,?,?)", (time.time(), job_id, what, inr))
    return True
