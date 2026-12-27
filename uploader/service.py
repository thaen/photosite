"""Private upload reservations. Only the local SSH-side exchange handles publisher operations."""

import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ORIGIN = "https://photos.troubles-roll-by.net"
WEB = Path(__file__).with_name("web")
ROOT = "/add-photos/"
STATE = Path("/var/lib/photos-upload/intake.sqlite3")
MAX_BYTES = 50 * 1024 * 1024
CAPACITY = {"normal": 128, "reserve": 512}
RESERVED = {
    "family-app",
    "static",
    "photostream_glom",
    "add-photos",
    "games",
    "api",
    "_family",
    "photos-incoming",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS albums(name TEXT PRIMARY KEY COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS known(album TEXT COLLATE NOCASE, sha TEXT, PRIMARY KEY(album,sha));
CREATE TABLE IF NOT EXISTS grants(slot TEXT PRIMARY KEY, kind TEXT, expires INTEGER, form TEXT);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, album TEXT COLLATE NOCASE, sha TEXT, size INTEGER,
 taken TEXT, slot TEXT UNIQUE, expires INTEGER, state TEXT, created INTEGER, updated INTEGER);
CREATE INDEX IF NOT EXISTS matches ON jobs(album,sha);
CREATE INDEX IF NOT EXISTS pending ON jobs(state,created);
CREATE TABLE IF NOT EXISTS info(key TEXT PRIMARY KEY, value TEXT);
"""


def database(path=STATE):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def valid_album(album):
    return bool(
        isinstance(album, str)
        and re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,63}", album)
        and album.lower() not in RESERVED
    )


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch("[a-f0-9]{32}", value))


def request(db, data):
    now = int(time.time())
    op = data.get("op")
    if op == "albums":
        last = db.execute("select value from info where key='last'").fetchone()
        return {
            "albums": [
                r[0] for r in db.execute("SELECT name FROM albums ORDER BY name")
            ],
            "awake": bool(last and int(last[0]) > now - 125),
            "limit": MAX_BYTES,
        }
    if op == "status":
        ids = data.get("ids")
        if not isinstance(ids, list) or len(ids) > 500 or not all(map(valid_id, ids)):
            raise ValueError("Bad receipt list.")
        return {
            "jobs": [
                dict(r)
                for r in db.execute(
                    "SELECT id,state,album,created FROM jobs WHERE id IN ("
                    + ",".join("?" * len(ids))
                    + ")",
                    ids,
                )
            ]
        }
    ident = data.get("id")
    if not valid_id(ident):
        raise ValueError("Missing receipt.")
    db.execute("BEGIN IMMEDIATE")
    row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
    if op == "complete":
        if not row:
            raise ValueError("Unknown upload.")
        if row["state"] == "sending":
            db.execute(
                "UPDATE jobs SET state='uploaded',updated=? WHERE id=?", (now, ident)
            )
        return {"state": "uploaded" if row["state"] == "sending" else row["state"]}
    if op != "start":
        raise ValueError("Unknown action.")
    album, sha, size, taken = (data.get(k) for k in ("album", "sha", "size", "taken"))
    if not valid_album(album):
        raise ValueError(
            "Use letters, numbers, spaces, underscores or dashes for the album."
        )
    if type(size) != int or not 0 < size <= MAX_BYTES:
        raise ValueError("Choose a photo up to 50 MB.")
    if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha):
        raise ValueError("Invalid checksum.")
    if not isinstance(taken, str) or not re.fullmatch(
        r"\d{4}:\d\d:\d\d \d\d:\d\d:\d\d", taken
    ):
        raise ValueError("Invalid photo date.")
    if row:
        if (row["album"].lower(), row["sha"], row["size"]) != (
            album.lower(),
            sha,
            size,
        ):
            raise ValueError("Receipt already in use.")
        if row["state"] == "sending" and row["expires"] > now + 120:
            form = db.execute(
                "SELECT form FROM grants WHERE slot=?", (row["slot"],)
            ).fetchone()
            if form:
                return {
                    "id": ident,
                    "album": row["album"],
                    "state": "sending",
                    "form": json.loads(form[0]),
                }
        if row["state"] not in ("sending", "failed", "invalid"):
            return {"id": ident, "state": row["state"]}
    found = db.execute(
        "SELECT name FROM albums WHERE name=? UNION ALL SELECT album FROM jobs WHERE album=? LIMIT 1",
        (album, album),
    ).fetchone()
    if found:
        album = found[0]
    if db.execute(
        "SELECT 1 FROM known WHERE album=? AND sha=?", (album, sha)
    ).fetchone():
        return {"state": "duplicate", "album": album}
    # Concurrent retries of a file in the same album converge on one publication.
    prior = db.execute(
        """SELECT id,state FROM jobs WHERE album=? AND sha=? AND id<>?
        AND state IN ('uploaded','processing','published','duplicate') ORDER BY created DESC LIMIT 1""",
        (album, sha, ident),
    ).fetchone()
    if prior:
        return {
            "state": "duplicate"
            if prior["state"] in ("duplicate", "published")
            else "pending",
            "album": album,
        }
    grant = db.execute(
        """SELECT * FROM grants WHERE expires>? AND slot NOT IN (SELECT slot FROM jobs)
             ORDER BY kind,expires LIMIT 1""",
        (now + 300,),
    ).fetchone()
    if not grant:
        raise ValueError(
            "Waiting for the home Mac to refresh upload slots. Please retry later."
        )
    if row:
        db.execute("DELETE FROM grants WHERE slot=?", (row["slot"],))
    db.execute(
        "INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?,?,?,'sending',?,?)",
        (ident, album, sha, size, taken, grant["slot"], grant["expires"], now, now),
    )
    return {
        "id": ident,
        "album": album,
        "state": "sending",
        "form": json.loads(grant["form"]),
    }


def exchange(db, data):
    """Only called over the publisher's SSH connection, never from HTTP."""
    now = int(time.time())
    db.execute("BEGIN IMMEDIATE")
    db.execute("INSERT OR REPLACE INTO info VALUES('last',?)", (now,))
    if "index" in data:
        db.execute("DELETE FROM known")
        db.executemany("INSERT OR IGNORE INTO known VALUES(?,?)", data["index"])
        db.execute(
            "INSERT OR REPLACE INTO info VALUES('baseline',?)", (data["baseline"],)
        )
    db.executemany(
        "INSERT OR IGNORE INTO albums VALUES(?)",
        [(a,) for a in data.get("albums", []) if valid_album(a)],
    )
    db.execute("DELETE FROM grants WHERE expires<=?", (now,))
    for grant in data.get("grants", []):
        db.execute(
            "INSERT INTO grants VALUES(?,?,?,?)",
            (grant["slot"], grant["kind"], grant["expires"], json.dumps(grant["form"])),
        )
    for slot, state in data.get("updates", []):
        if state not in ("processing", "published", "invalid", "failed", "duplicate"):
            raise ValueError("Bad update")
        db.execute(
            """UPDATE jobs SET state=?,updated=? WHERE slot=? AND state IN ('uploaded','sending','processing')""",
            (state, now, slot),
        )
        db.execute("DELETE FROM grants WHERE slot=?", (slot,))
    needed = {}
    for kind, count in CAPACITY.items():
        n = db.execute(
            "SELECT count(*) FROM grants WHERE kind=? AND expires>? AND slot NOT IN (SELECT slot FROM jobs)",
            (kind, now + 600),
        ).fetchone()[0]
        if n < count * 0.75:
            needed[kind] = count - n
    pending = list(
        db.execute(
            """SELECT slot,album,sha,size,taken,state,expires,created FROM jobs
          WHERE state IN ('uploaded','processing') OR (state='sending' AND created<=?)
          ORDER BY state='sending',updated LIMIT 24""",
            (now - 35,),
        )
    )
    if data == {}:
        db.executemany(
            "UPDATE jobs SET updated=? WHERE slot=?",
            [(now, r["slot"]) for r in pending],
        )
    baseline = db.execute("SELECT value FROM info WHERE key='baseline'").fetchone()
    return {
        "needed": needed,
        "jobs": [dict(r) for r in pending],
        "baseline": baseline[0] if baseline else "",
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body, mime="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Content-Type", mime)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; connect-src 'self' https://efj-originals-east-1.s3.us-east-1.amazonaws.com; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        assets = {
            ROOT: ("index.html", "text/html; charset=utf-8"),
            ROOT + "upload.css": ("upload.css", "text/css"),
            ROOT + "upload.js": ("upload.js", "text/javascript"),
        }
        if self.path not in assets:
            return self.reply(404, {})
        name, kind = assets[self.path]
        self.reply(200, (WEB / name).read_bytes(), kind)

    do_HEAD = do_GET

    def do_POST(self):
        if (
            self.path != ROOT + "api"
            or self.headers.get("Origin") != ORIGIN
            or self.headers.get_content_type() != "application/json"
        ):
            return self.reply(403, {})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 32768:
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                return self.reply(400, {"error": "Invalid request."})
        except (ValueError, RecursionError):
            return self.reply(400, {"error": "Invalid request."})
        try:
            with closing(database(self.server.db_path)) as db, db:
                result = request(db, data)
            self.reply(200, result)
        except ValueError as e:
            self.reply(400, {"error": str(e)})
        except sqlite3.Error:
            self.reply(503, {"error": "Please try again shortly."})


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["exchange"]:
        with closing(database()) as db, db:
            result = exchange(db, json.load(sys.stdin))
        print(json.dumps(result))
    elif sys.argv[1:] == ["serve"]:
        server = ThreadingHTTPServer(("127.0.0.1", 8814), Handler)
        server.db_path = STATE
        server.serve_forever()
    else:
        raise SystemExit("Expected serve or exchange")
