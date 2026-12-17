"""Web server: takes links, processes them in the background, stores the results."""

import os
import re
import secrets
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from pipeline import PipelineError, process

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")

DB_PATH = os.getenv("DB_PATH") or str(HERE / "spots.db")
SCHEMA = """
CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'pending',   -- pending, done, failed
    title TEXT, summary TEXT, note TEXT, error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,                 -- map id, so one spot is stored once
    name TEXT NOT NULL, address TEXT, city TEXT, country TEXT, category TEXT,
    lat REAL, lng REAL                        -- empty if not found on the map
);
CREATE TABLE IF NOT EXISTS link_places (
    link_id INTEGER NOT NULL REFERENCES links(id) ON DELETE CASCADE,
    place_id INTEGER NOT NULL REFERENCES places(id) ON DELETE CASCADE,
    mentioned_as TEXT, why TEXT, evidence TEXT,
    needs_check INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (link_id, place_id)
);
"""
workers = ThreadPoolExecutor(max_workers=2)


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return closing(con)


def remove_orphans(con):
    con.execute("DELETE FROM places WHERE id NOT IN (SELECT place_id FROM link_places)")


def save_result(con, link_id: int, result: dict):
    con.execute("DELETE FROM link_places WHERE link_id = ?", (link_id,))
    for item in result["places"]:
        m, match = item["mention"], item["match"]
        if match:
            key, name, address, lat, lng = (match[k] for k in ("key", "name", "address", "lat", "lng"))
        else:
            key = "unmatched:" + "|".join((x or "").casefold().strip() for x in (m.name, m.city, m.country))
            name, address, lat, lng = m.name, None, None, None
        place_id = con.execute(
            """INSERT INTO places (key, name, address, city, country, category, lat, lng)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (key) DO UPDATE SET address = excluded.address RETURNING id""",
            (key, name, address, m.city, m.country, m.category, lat, lng),
        ).fetchone()[0]
        needs_check = not match or not match["name_matches"] or m.confidence < 0.7
        con.execute(
            "INSERT OR IGNORE INTO link_places VALUES (?, ?, ?, ?, ?, ?)",
            (link_id, place_id, m.name, m.why, m.evidence, int(needs_check)),
        )
    con.execute(
        "UPDATE links SET status = 'done', title = ?, summary = ?, note = ?, error = NULL WHERE id = ?",
        (result["title"], result["summary"], result["note"], link_id),
    )
    remove_orphans(con)


def run(link_id: int, url: str):
    try:
        result = process(url)
        with db() as con, con:
            # The link may have been deleted while it was being read.
            if con.execute("SELECT 1 FROM links WHERE id = ?", (link_id,)).fetchone():
                save_result(con, link_id, result)
    except Exception as e:
        if not isinstance(e, PipelineError):
            print(f"[error] {url}: {e!r}")
        message = str(e) if isinstance(e, PipelineError) else "Something went wrong. The server log has details."
        with db() as con, con:
            con.execute("UPDATE links SET status = 'failed', error = ? WHERE id = ?", (message, link_id))


@asynccontextmanager
async def lifespan(_):
    with db() as con, con:
        con.executescript(SCHEMA)
        unfinished = con.execute("SELECT id, url FROM links WHERE status = 'pending'").fetchall()
    for row in unfinished:  # pick up anything a restart interrupted
        workers.submit(run, row["id"], row["url"])
    yield
    workers.shutdown(wait=False, cancel_futures=True)


def require_token(authorization: str = Header("")):
    token = os.getenv("APP_TOKEN")
    if token and not secrets.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Wrong or missing access token")


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
auth = [Depends(require_token)]


class NewLink(BaseModel):
    url: str


def clean_url(text: str) -> str:
    """Find the link in pasted text and drop tracking, so repeats are recognised."""
    text = text.strip()
    if re.fullmatch(r"[\w-]+(\.[\w-]+)+([/?]\S*)?", text):
        text = "https://" + text
    found = re.search(r"https?://[^\s<>\"']+", text)
    if not found:
        raise HTTPException(422, "No link found in that text")
    try:
        p = urlsplit(found.group().rstrip(".,"))
        host = (p.hostname or "").lower()
    except ValueError:
        host = ""
    if not host:
        raise HTTPException(422, "That link isn't valid")
    social = any(host == d or host.endswith("." + d) for d in ("tiktok.com", "instagram.com"))
    query = [] if social else [
        (k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid", "si")
    ]
    return urlunsplit((p.scheme, p.netloc.lower(), p.path, urlencode(query), ""))


@app.get("/")
def page():
    return FileResponse(HERE / "index.html")


@app.post("/api/links", dependencies=auth)
def add_link(body: NewLink):
    """Add a link. A link that failed before is tried again."""
    url = clean_url(body.url)
    with db() as con, con:
        row = con.execute("SELECT id, status FROM links WHERE url = ?", (url,)).fetchone()
        if row and row["status"] != "failed":
            return {"id": row["id"], "already_saved": True}
        if row:
            link_id = row["id"]
            con.execute("UPDATE links SET status = 'pending', error = NULL WHERE id = ?", (link_id,))
        else:
            link_id = con.execute("INSERT INTO links (url) VALUES (?)", (url,)).lastrowid
    workers.submit(run, link_id, url)
    return {"id": link_id, "already_saved": False}


@app.get("/api/links", dependencies=auth)
def list_links():
    with db() as con:
        links = [dict(r) | {"places": []} for r in con.execute("SELECT * FROM links ORDER BY id DESC")]
        by_id = {link["id"]: link for link in links}
        for r in con.execute(
            "SELECT * FROM link_places JOIN places ON places.id = link_places.place_id ORDER BY link_places.rowid"
        ):
            if r["link_id"] in by_id:
                by_id[r["link_id"]]["places"].append(dict(r))
    return links


@app.delete("/api/links/{link_id}", dependencies=auth)
def delete_link(link_id: int):
    with db() as con, con:
        con.execute("DELETE FROM links WHERE id = ?", (link_id,))
        remove_orphans(con)
    return {"ok": True}
