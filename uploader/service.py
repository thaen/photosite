"""Private upload reservations. Only the local SSH-side exchange handles publisher operations."""

import base64
import hashlib
import http.client
import json
import os
import re
import sqlite3
import struct
import sys
import tempfile
import time
import urllib.request
import zlib
from contextlib import closing
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

ORIGIN = "https://photos.troubles-roll-by.net"
WEB = Path(__file__).with_name("web")
ROOT = "/add-photos/"
STATE = Path("/var/lib/photos-upload/intake.sqlite3")
MAX_BYTES = 50 * 1024 * 1024
MANIFEST = {
    "name": "Family Photos",
    "short_name": "Photos",
    "id": ROOT,
    # Preserve the original installation ID on devices with the uploader.
    "start_url": "/",
    "scope": "/",
    "shortcuts": [
        {"name": "Add photos", "url": ROOT},
        {"name": "Add a keepsake", "url": "/keepsakes/#add"},
    ],
    "display": "standalone",
    "theme_color": "#073e50",
    "background_color": "#fffdf6",
    "share_target": {
        "action": ROOT + "share",
        "method": "POST",
        "enctype": "multipart/form-data",
        "params": {
            "files": [{
                "name": "photos",
                "accept": ["image/jpeg", "image/heic", "image/heif", ".jpg", ".jpeg", ".heic", ".heif"],
            }]
        },
    },
}

# The intake release ships this module and the three existing web assets.
# Keep shares in this browser profile's worker only. waitUntil bridges a cold
# navigation without saving originals to disk or sending them to an open tab.
SHARE_WORKER = rb"""
const home = new URL('/add-photos/', self.location.origin);
const pending = new Map();
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

async function receive(request) {
  if (!/^multipart\/form-data\s*;/i.test(request.headers.get('Content-Type'))) throw new Error();
  const form = await request.formData();
  const files = form.getAll('photos').filter(file => file instanceof File);
  if (!files.length) throw new Error();
  const id = crypto.randomUUID().replaceAll('-', '');
  const ttl = 60000;
  const done = new Promise(resolve => {
    const finish = () => {
      pending.delete(id);
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(finish, ttl);
    pending.set(id, { files, finish, expires: Date.now() + ttl });
  });
  return { fragment: '#android=' + id, done };
}

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'POST' || request.url !== home.href + 'share') return;
  // Always answer locally, including malformed or empty shares.
  const handoff = receive(request).catch(() => ({ fragment: '#android=failed' }));
  event.respondWith(handoff.then(({ fragment }) => Response.redirect(home.href + fragment, 303)));
  event.waitUntil(handoff.then(({ done }) => done));
});

self.addEventListener('message', event => {
  const port = event.ports[0];
  if (!port || event.data?.type !== 'take-share' || !event.source?.url) return;
  const url = new URL(event.source.url);
  if (url.origin !== home.origin || url.pathname !== home.pathname ||
      event.source.frameType !== 'top-level') return;
  const share = pending.get(event.data.id);
  share?.finish();
  port.postMessage(share && Date.now() < share.expires ? share.files : []);
});
"""


@lru_cache(maxsize=2)
def photo_icon(size):
    """RGB PNG of a sun and two peaks, without an imaging dependency."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    def pixel(x, y):
        if (x - 66) ** 2 + (y - 34) ** 2 <= 10 ** 2:
            return b"\xf4\xc3\x60"
        if min(39 + abs(x - 38), 54 + abs(x - 66)) <= y <= 74:
            return b"\xff\xfd\xf6"
        return b"\x07\x3e\x50"

    coords = [100 * (i + 0.5) / size for i in range(size)]
    rows = b"".join(b"\0" + b"".join(pixel(x, y) for x in coords) for y in coords)
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


# Android's WebAPK icon fetch can omit cookies. Keep launcher artwork
# inside the authenticated manifest instead of opening any gallery routes.
MANIFEST["icons"] = [
    {"src": "data:image/png;base64," + base64.b64encode(photo_icon(size)).decode(),
     "sizes": f"{size}x{size}", "type": "image/png"}
    for size in (192, 512)
]


CAPACITY = {"normal": 128, "reserve": 512, "keepsake": 128}
RESERVED = {
    "family-app",
    "static",
    "photostream_glom",
    "add-photos",
    "keepsakes",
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
        """SELECT * FROM grants WHERE kind IN ('normal','reserve') AND expires>? AND slot NOT IN (SELECT slot FROM jobs)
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
    db.executemany("DELETE FROM grants WHERE slot=? AND kind='cleanup'",
                   [(slot,) for slot in data.get("cleared_slots", [])])
    # A failed or abandoned POST may have left a temporary object.
    db.execute("UPDATE grants SET kind='cleanup',form='{}' WHERE kind='reserved' AND expires<=?", (now - 3600,))
    db.execute("DELETE FROM grants WHERE expires<=? AND kind NOT IN ('cleanup','reserved')", (now,))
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
        "cleanup_slots": [row[0] for row in db.execute(
            "SELECT slot FROM grants WHERE kind='cleanup' LIMIT 64")],
        "needed": needed,
        "jobs": [dict(r) for r in pending],
        "baseline": baseline[0] if baseline else "",
    }


def keepsake_db(intake):
    """Library index and temporary spool until both S3 receipts are verified."""
    db = sqlite3.connect(Path(intake).with_name("keepsakes.sqlite3"), timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS items(
        id TEXT UNIQUE NOT NULL, title TEXT, filename TEXT, kind TEXT, size INTEGER,
        created INTEGER, preview TEXT, digest TEXT, data BLOB NOT NULL)""")

    def columns():
        return {r["name"] for r in db.execute("PRAGMA table_info(items)")}

    if not {"published", "notes"} <= columns():
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = columns()
            if "published" not in current:
                db.execute("ALTER TABLE items ADD COLUMN published INTEGER NOT NULL DEFAULT 0")
            if "notes" not in current:
                db.execute("ALTER TABLE items ADD COLUMN notes TEXT NOT NULL DEFAULT ''")
    # The original upload metadata must stay stable for retries and archive receipts.
    db.execute("""CREATE TABLE IF NOT EXISTS note_edits(
        id TEXT PRIMARY KEY NOT NULL, item_id TEXT NOT NULL, version INTEGER NOT NULL,
        notes TEXT NOT NULL, digest TEXT NOT NULL, published INTEGER NOT NULL DEFAULT 0,
        UNIQUE(item_id,version))""")
    return db


LIBRARY = """SELECT i.id, i.title, i.filename, i.kind, i.size, i.created, i.preview, i.published,
                    COALESCE(e.notes,i.notes) AS notes, COALESCE(e.version,0) AS version
             FROM items i LEFT JOIN note_edits e ON e.item_id=i.id AND e.version=(
                 SELECT MAX(version) FROM note_edits WHERE item_id=i.id)"""


def edit_notes(intake, data):
    ident, version = data.get("id"), data.get("version")
    if not valid_id(ident) or type(version) is not int or version < 0:
        raise ValueError("Invalid keepsake or note version.")
    notes = validate_notes(data.get("notes"))
    with closing(keepsake_db(intake)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute(LIBRARY + " WHERE i.id=?", (ident,)).fetchone()
        if not current:
            raise ValueError("This keepsake could not be found.")
        if current["notes"] == notes:
            # A retry after a lost response must not create another revision.
            version = current["version"]
        elif current["version"] != version:
            return {"id": ident, "state": "changed", "notes": current["notes"], "version": current["version"]}
        else:
            version += 1
            db.execute("""INSERT INTO note_edits(id,item_id,version,notes,digest)
                          VALUES (lower(hex(randomblob(16))),?,?,?,?)""",
                       (ident, version, notes, hashlib.sha256(notes.encode()).hexdigest()))
    return {"id": ident, "state": "saved", "notes": notes, "version": version}


def publisher_exchange(intake, data):
    """Private worker exchange only. The web API cannot confirm publication."""
    if "published_keepsake" in data:
        ident, digest = data["published_keepsake"]
        with closing(keepsake_db(intake)) as db, db:
            # Release the temporary bytes atomically. A repeated receipt is harmless.
            updated = db.execute(
                "UPDATE items SET published=1, data=zeroblob(0) WHERE id=? AND digest=?",
                (ident, digest),
            )
            if not updated.rowcount:
                updated = db.execute("UPDATE note_edits SET published=1 WHERE id=? AND digest=?",
                                     (ident, digest))
            if updated.rowcount != 1:
                raise ValueError("Publication receipt does not match")
        return {"ok": True}
    result = {}
    if "pending_keepsakes" not in data:
        with closing(database(intake)) as db, db:
            result = exchange(db, data)
    if not data or "pending_keepsakes" in data:
        with closing(keepsake_db(intake)) as db:
            rows = db.execute("""SELECT id, title, filename, kind, size, created, preview, digest, notes
                                 FROM items WHERE published=0 ORDER BY rowid""")
            # Keep pre-notes receipts byte-identical on retries of pending publications.
            result["keepsakes"] = [dict(row) for row in rows]
            for job in result["keepsakes"]:
                if not job["notes"]:
                    del job["notes"]
            edits = db.execute("""SELECT id, item_id, version, 'notes' AS kind, digest,
                                         length(CAST(notes AS BLOB)) AS size
                                  FROM note_edits WHERE published=0 ORDER BY rowid""")
            result["keepsakes"].extend(dict(row) for row in edits)
    return result


def export_keepsake(intake, ident, output):
    if not valid_id(ident):
        raise ValueError("Invalid transfer ID")
    with closing(keepsake_db(intake)) as db:
        db.execute("BEGIN")
        item = db.execute("SELECT rowid, size FROM items WHERE id=? AND published=0",
                          (ident,)).fetchone()
        if not item:
            edit = db.execute("SELECT notes FROM note_edits WHERE id=? AND published=0", (ident,)).fetchone()
            if not edit:
                raise ValueError("No pending item")
            output.write(edit["notes"].encode())
            return
        if item["size"]:
            with db.blobopen("items", "data", item["rowid"], readonly=True) as body:
                while chunk := body.read(256 * 1024):
                    output.write(chunk)


def static_url(item):
    return "/static/keepsakes/" + item["id"] + (".txt" if item["kind"] == "letter" else ".bin")


def preview_type(header):
    # Only raster images can be embedded. Never trust a filename or browser MIME type.
    for signature, mime in [(b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"),
                            (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif")]:
        if header.startswith(signature):
            return mime
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "image/webp"
    return ""


def save_keepsake(intake, source, length):
    # One short UTF-8 JSON line followed by the unmodified file or letter.
    # Spool before acquiring the SQLite lock so a slow phone cannot block other saves.
    if not 0 < length <= MAX_BYTES + 4096:
        raise ValueError()
    line = source.readline(min(length, 4096))
    if not line.endswith(b"\n"):
        raise ValueError()
    meta = json.loads(line.decode("utf-8"))
    if not isinstance(meta, dict):
        raise ValueError()
    return store_keepsake(intake, meta, source, length - len(line))


def validate_keepsake(meta, size):
    ident, title, filename, kind = (meta.get(k) for k in ("id", "title", "filename", "kind"))
    if not valid_id(ident) or kind not in ("file", "letter"):
        raise ValueError()
    for value, limit in [(title, 160), (filename, 255)]:
        if (not isinstance(value, str) or not value.strip() or len(value) > limit
                or re.search(r"[\x00-\x1f\x7f]", value)):
            raise ValueError()
        value.encode("utf-8")
    if "/" in filename or "\\" in filename or filename in (".", ".."):
        raise ValueError()
    if not 0 <= size <= MAX_BYTES or kind == "letter" and not 0 < size <= 1024 * 1024:
        raise ValueError()
    return ident, title.strip(), filename, kind, validate_notes(meta.get("notes", ""))


def validate_notes(notes):
    if not isinstance(notes, str) or len(notes) > 500 or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", notes):
        raise ValueError("Use up to 500 characters of plain text for notes.")
    notes.encode("utf-8")
    return notes.strip()


def store_keepsake(intake, meta, source, size, expected=None):
    ident, title, filename, kind, notes = validate_keepsake(meta, size)
    with tempfile.TemporaryFile() as temp:
        remaining = size
        digest = hashlib.sha256()
        while remaining:
            chunk = source.read(min(remaining, 256 * 1024))
            if not chunk:
                raise ValueError()
            temp.write(chunk)
            digest.update(chunk)
            remaining -= len(chunk)
        if expected is not None and digest.hexdigest() != expected:
            raise ValueError("File verification failed. Please upload it again.")
        temp.seek(0)
        if kind == "letter":
            if not temp.read().decode("utf-8").strip() or not filename.endswith(".txt"):
                raise ValueError()
            preview = ""
        else:
            preview = preview_type(temp.read(16))
        key = (title, filename, kind, notes, size, digest.hexdigest())
        with closing(keepsake_db(intake)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT title,filename,kind,notes,size,digest FROM items WHERE id=?", (ident,)).fetchone()
            if old:
                if tuple(old) != key:
                    raise ValueError()
            else:
                row = db.execute("""INSERT INTO items
                    (id,title,filename,kind,notes,size,digest,created,preview,data)
                    VALUES (?,?,?,?,?,?,?,?,?,zeroblob(?))""",
                    (ident, *key, int(time.time()), preview, size))
                temp.seek(0)
                if size:
                    with db.blobopen("items", "data", row.lastrowid) as blob:
                        while chunk := temp.read(256 * 1024):
                            blob.write(chunk)
    return {"id": ident, "state": "saved"}


def direct_keepsake(intake, data):
    """Give the browser only an exact-key POST. Read back and verify before saving."""
    size, digest = data.get("size"), data.get("sha")
    if type(size) is not int or size <= 0 or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid file size or checksum.")
    ident, title, filename, kind, notes = validate_keepsake(data, size)
    with closing(keepsake_db(intake)) as db:
        old = db.execute("SELECT title,filename,kind,notes,size,digest FROM items WHERE id=?", (ident,)).fetchone()
        if old:
            if tuple(old) != (title, filename, kind, notes, size, digest):
                raise ValueError("This receipt already belongs to another item.")
            return {"id": ident, "state": "saved"}

    with closing(database(intake)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if data["op"] == "keepsake-start":
            retry = db.execute("""SELECT slot,form FROM grants WHERE kind='reserved'
                                  AND json_extract(form,'$.id')=? AND expires>?""",
                               (ident, int(time.time()) + 600)).fetchone()
            if retry:
                return {"id": ident, "state": "sending", "slot": retry["slot"],
                        "form": json.loads(retry["form"])["upload"]}
            row = db.execute("""SELECT slot,form FROM grants WHERE kind='keepsake'
                                AND expires>? ORDER BY expires LIMIT 1""", (int(time.time()) + 600,)).fetchone()
            if not row:
                raise ValueError("Waiting for the home Mac to refresh upload slots. Please retry later.")
            form = json.loads(row["form"])
            form["id"] = ident
            db.execute("UPDATE grants SET kind='reserved',form=? WHERE slot=?",
                       (json.dumps(form), row["slot"]))
            return {"id": ident, "state": "sending", "slot": row["slot"], "form": form["upload"]}

        slot = data.get("slot")
        if not valid_id(slot):
            raise ValueError("Invalid upload slot.")
        row = db.execute("SELECT form FROM grants WHERE slot=? AND kind='reserved'", (slot,)).fetchone()
        if not row or (form := json.loads(row["form"]))["id"] != ident:
            raise ValueError("Upload reservation expired. Please try again.")

    # Never accept a read address from the browser or follow a storage redirect.
    url = form["read"]
    if not url.startswith("https://efj-originals-east-1.s3.us-east-1.amazonaws.com/photos-incoming/" + slot + "?"):
        raise ValueError("Unexpected upload location.")
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(url, timeout=60) as response:
        if int(response.headers.get("Content-Length", -1)) != size:
            raise ValueError("Incomplete upload. Please try again.")
        result = store_keepsake(intake, data, response, size, digest)
    with closing(database(intake)) as db, db:
        db.execute("UPDATE grants SET kind='cleanup',form='{}' WHERE slot=?", (slot,))
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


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
            "default-src 'self'; connect-src 'self' https://troubles-roll-by.net "
            "https://efj-originals-east-1.s3.us-east-1.amazonaws.com; img-src 'self' blob: data:; "
            "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        if self.path == ROOT + "manifest.webmanifest":
            return self.reply(200, MANIFEST, "application/manifest+json")
        if self.path in ("/family-sw.js", ROOT + "sw.js"):
            return self.reply(200, SHARE_WORKER, "text/javascript")
        for size in (192, 512):
            if self.path == ROOT + f"icon-{size}.png":
                return self.reply(200, photo_icon(size), "image/png")
        if self.path == "/keepsakes/items":
            with closing(keepsake_db(self.server.db_path)) as db:
                rows = db.execute(LIBRARY + " ORDER BY i.created DESC, i.rowid DESC")
                items = [{**row, "url": static_url(row) if row["published"] else None} for row in rows]
                return self.reply(200, {"items": items})
        resource = re.fullmatch(r"/keepsakes/(download|read|preview)/([a-f0-9]{32})", self.path)
        if resource:
            return self.serve_keepsake(*resource.groups())
        assets = {
            "/keepsakes/": ("keepsakes.html", "text/html; charset=utf-8"),
            "/keepsakes/keepsakes.js": ("keepsakes.js", "text/javascript"),
            "/keepsakes/keepsakes.css": ("keepsakes.css", "text/css"),
            ROOT: ("index.html", "text/html; charset=utf-8"),
            ROOT + "upload.css": ("upload.css", "text/css"),
            ROOT + "upload.js": ("upload.js", "text/javascript"),
        }
        if self.path not in assets:
            return self.reply(404, {})
        name, kind = assets[self.path]
        self.reply(200, (WEB / name).read_bytes(), kind)

    do_HEAD = do_GET

    def serve_keepsake(self, action, ident):
        with closing(keepsake_db(self.server.db_path)) as db:
            # Hold a consistent view if the publisher finishes during a download.
            db.execute("BEGIN")
            item = db.execute(
                "SELECT rowid,id,kind,filename,size,preview,published FROM items WHERE id=?", (ident,)
            ).fetchone()
            if (not item or (action == "read" and item["kind"] != "letter")
                    or (action == "preview" and not item["preview"])):
                return self.reply(404, {})
            if item["published"]:
                # Keep earlier links and already open tabs working after transfer.
                self.send_response(302)
                self.send_header("Location", static_url(item))
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            mime = {"read": "text/plain; charset=utf-8", "preview": item["preview"],
                    "download": "application/octet-stream"}[action]
            self.send_response(200)
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(item["size"]))
            if action == "download":
                name = quote(item["filename"], safe="")
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + name)
            self.end_headers()
            if self.command != "HEAD":
                with db.blobopen("items", "data", item["rowid"], readonly=True) as body:
                    while chunk := body.read(256 * 1024):
                        self.wfile.write(chunk)

    def do_POST(self):
        if (self.path == ROOT + "api" and self.headers.get("Origin") == ORIGIN
                and self.headers.get_content_type() == "application/octet-stream"):
            try:
                item = save_keepsake(self.server.db_path, self.rfile,
                                     int(self.headers.get("Content-Length", "0")))
            except (ValueError, RecursionError, OverflowError):
                return self.reply(400, {"error": "Check the title and file size, then try again."})
            except (sqlite3.Error, OSError):
                return self.reply(503, {"error": "Could not save this keepsake. Please retry."})
            return self.reply(200, item)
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
            if data.get("op") == "keepsake-notes":
                result = edit_notes(self.server.db_path, data)
            elif data.get("op") in ("keepsake-start", "keepsake-finish"):
                result = direct_keepsake(self.server.db_path, data)
            else:
                with closing(database(self.server.db_path)) as db, db:
                    result = request(db, data)
            self.reply(200, result)
        except ValueError as e:
            self.reply(400, {"error": str(e) or "Check the title, filename and size."})
        except (sqlite3.Error, OSError, http.client.HTTPException):
            self.reply(503, {"error": "Please try again shortly."})


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["exchange"]:
        print(json.dumps(publisher_exchange(STATE, json.load(sys.stdin))))
    elif sys.argv[1:] == ["export"]:
        export_keepsake(STATE, sys.stdin.read(33), sys.stdout.buffer)
    elif sys.argv[1:] == ["serve"]:
        keepsake_db(STATE).close()
        server = ThreadingHTTPServer(("127.0.0.1", 8814), Handler)
        server.db_path = STATE
        server.serve_forever()
    else:
        raise SystemExit("Expected serve, exchange or export")
