"""Home Mac intake. Only verified, normalized gallery JPEGs enter the existing publisher."""

import fcntl
import hashlib
import json
import logging
import os
import plistlib
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from scripts import gallery_ingest as gallery
from uploader import keepsakes
from uploader.service import MAX_BYTES, valid_album, valid_id

register_heif_opener(thumbnails=False, decode_threads=2)
STATE = Path.home() / "Library/Application Support/Photosite Gallery"
BUCKET = gallery.ORIGINALS
INBOX = "photos-incoming/"
ARCHIVE = "photos-archive/"
STAMP = "%Y:%m:%d %H:%M:%S"
AGENT = "com.ethanjohn.photosite-intake"
log = logging.getLogger("photos-intake")


def ssh_args():
    plist = (
        Path.home()
        / "Library/LaunchAgents/net.troubles-roll-by.family-repair-poller.plist"
    )
    args = plistlib.loads(plist.read_bytes())["ProgramArguments"]
    host = args[args.index("--host") + 1]
    return [
        "/usr/bin/ssh",
        "-T",
        "-F",
        "/dev/null",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "ConnectTimeout=8",
        "-i",
        str(Path.home() / ".ssh/troubles-roll-by-family-lightsail"),
        "--",
        host,
    ]


def sync(data):
    # Pass signatures in the encrypted stream only. No HTTP route to the exchange.
    result = subprocess.run(
        [
            *ssh_args(),
            "sudo -n -u photos-upload /usr/bin/python3 -IB /opt/photos-upload/current/service.py exchange",
        ],
        input=json.dumps(data),
        text=True,
        stdout=subprocess.PIPE,
        check=True,
        timeout=35,
    )
    return json.loads(result.stdout)


def grant(s3, kind):
    slot = uuid4().hex
    lifetime = {"normal": 3600, "reserve": 86400, "keepsake": 86400}[kind]
    form = s3.generate_presigned_post(
        Bucket=BUCKET,
        Key=INBOX + slot,
        Conditions=[["content-length-range", 1, MAX_BYTES]],
        ExpiresIn=lifetime,
    )
    if kind == "keepsake":
        # Only the intake service receives the read grant for this exact object.
        form = {"upload": form, "read": s3.generate_presigned_url(
            "get_object", Params={"Bucket": BUCKET, "Key": INBOX + slot},
            ExpiresIn=lifetime,
        )}
    return {
        "slot": slot,
        "kind": kind,
        "expires": int(time.time()) + lifetime,
        "form": form,
    }


def picture(raw, taken):
    """Respect the camera's original wall time and orientation. Never copy GPS to website derivatives."""
    try:
        with Image.open(BytesIO(raw), formats=["JPEG", "HEIF"]) as original:
            if original.width * original.height > 65_000_000:
                raise ValueError("Too many pixels")
            exif = original.getexif()
            date = None
            for stamp in (
                exif.get_ifd(34665).get(36867),
                exif.get(36867),
                exif.get(306),
                taken,
            ):
                try:
                    date = datetime.strptime(stamp.strip().strip("\0"), STAMP).strftime(
                        STAMP
                    )
                    break
                except (ValueError, AttributeError, TypeError):
                    pass
            if not date:
                raise ValueError("Invalid date")
            oriented = ImageOps.exif_transpose(original).convert("RGB")
            safe = Image.Exif()
            safe[306] = date
            safe[34665] = {36867: date, 36868: date}
            output = BytesIO()
            oriented.save(
                output,
                "JPEG",
                exif=safe,
                quality=95,
                subsampling=0,
                icc_profile=original.info.get("icc_profile"),
            )
            return output.getvalue()
    except (
        Image.DecompressionBombError,
        OSError,
        ValueError,
        TypeError,
        SyntaxError,
        OverflowError,
        KeyError,
        EOFError,
    ) as exc:
        raise ValueError("Unreadable photo") from exc


def store(s3, key, body, content_type, original=None):
    try:
        s3.put_object(
            Bucket=BUCKET,
            Key=key,
            Body=body,
            IfNoneMatch="*",
            ContentType=content_type,
            Metadata={
                "sha256": hashlib.sha256(body).hexdigest(),
                "original": original or hashlib.sha256(body).hexdigest(),
            },
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "PreconditionFailed":
            raise
        prior = s3.head_object(Bucket=BUCKET, Key=key)
        if original and prior.get("Metadata", {}).get("original") == original:
            return
        if prior.get("Metadata", {}).get("sha256") != hashlib.sha256(body).hexdigest():
            raise RuntimeError("Archive collision; no file replaced") from None


def destination(job):
    if not (
        valid_id(job["slot"])
        and valid_album(job["album"])
        and valid_id(job["sha"][:32])
        and valid_id(job["sha"][32:])
        and 0 < job["size"] <= MAX_BYTES
    ):
        raise ValueError("Invalid reservation")
    return f"galleries/{job['album']}/photo-{job['sha']}.jpg"


def ingest(s3, job):
    key = destination(job)
    try:
        obj = s3.get_object(
            Bucket=BUCKET, Key=INBOX + job["slot"], Range=f"bytes=0-{MAX_BYTES}"
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "NoSuchKey":
            raise
        # A tab can close before acknowledging a successful POST. Reconcile even after sleep.
        if job["expires"] < time.time():
            return "failed"
        return None
    with closing(obj["Body"]) as src:
        raw = src.read()
    if len(raw) != job["size"] or hashlib.sha256(raw).hexdigest() != job["sha"]:
        return "invalid"
    try:
        jpeg = picture(raw, job["taken"])
    except ValueError:
        return "invalid"
    store(s3, ARCHIVE + job["sha"], raw, "application/octet-stream")
    store(s3, key, jpeg, "image/jpeg", job["sha"])
    return "processing"


def index(state, db):
    accepted = gallery.value(db, "accepted")
    root = state / accepted / "content"
    memo = state / "photo-hashes.json"
    cache = json.loads(memo.read_text()) if memo.exists() else {}
    hashes = {}
    # Do not hold a SQLite read cursor open while hashing gigabytes of photos.
    sources = db.execute("SELECT key,etag FROM source WHERE status='done'").fetchall()
    for key, etag in sources:
        if not gallery.gallery_key(key):
            continue
        sha = cache.get(etag) or gallery.digest(root / key)
        hashes[etag] = sha
        yield (key.split("/")[1], sha)
    tmp = memo.with_suffix(".new")
    tmp.write_text(json.dumps(hashes))
    tmp.replace(memo)


def fetch_keepsake(ident):
    if not valid_id(ident):
        raise ValueError("Invalid transfer ID")
    # Never put filenames, IDs or file bytes in a command line or log.
    return subprocess.run(
        [*ssh_args(),
         "sudo -n -u photos-upload /usr/bin/python3 -IB /opt/photos-upload/current/service.py export"],
        input=ident.encode(), stdout=subprocess.PIPE, check=True, timeout=180,
    ).stdout


def send_keepsakes(state, client, jobs, exchange=sync, fetch=fetch_keepsake):
    if not jobs:
        return 0
    failed = 0
    with (state / "keepsakes.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        for job in jobs:
            try:
                keepsakes.accept(client, job, fetch(job["id"]))
                exchange({"published_keepsake": [job["id"], job["digest"]]})
            except Exception as exc:
                log.error("Keepsake deferred (%s)", type(exc).__name__)
                failed += 1
    return failed


def hourly_keepsakes(state, client, exchange=sync, fetch=fetch_keepsake):
    # Retry even if either the upload poller or its connection is down.
    failed = 0
    try:
        jobs = exchange({"pending_keepsakes": True}).get("keepsakes", [])
        failed = send_keepsakes(state, client, jobs, exchange, fetch)
    except Exception as exc:
        log.error("Keepsake queue unavailable (%s)", type(exc).__name__)
        failed += 1
    return failed + keepsakes.reconcile(client)


def cycle(state, db, storage, exchange=sync):
    remote = exchange({})
    update = {}
    accepted = gallery.value(db, "accepted")
    if remote["baseline"] != accepted:
        # A publisher can retire the accepted directory during an index refresh.
        # Defer the refresh if that job already owns the snapshot.
        with (state / "worker.lock").open("a") as snapshot:
            try:
                fcntl.flock(snapshot, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                accepted = gallery.value(db, "accepted")
                update.update(
                    index=list(index(state, db)),
                    baseline=accepted,
                    albums=[
                        p.name
                        for p in (state / accepted / "content/galleries").iterdir()
                        if p.is_dir()
                    ],
                )
    if remote["needed"]:
        update["grants"] = [
            grant(storage.client, k)
            for k, n in remote["needed"].items()
            for _ in range(min(n, 512))
        ]
    cleared = []
    for slot in remote.get("cleanup_slots", []):
        if not valid_id(slot):
            raise ValueError("Unexpected cleanup slot")
        try:
            storage.client.delete_object(Bucket=BUCKET, Key=INBOX + slot)
            cleared.append(slot)
        except (BotoCoreError, ClientError, OSError) as exc:
            log.error("Keepsake cleanup deferred (%s)", type(exc).__name__)
    if cleared:
        update["cleared_slots"] = cleared
    if update:
        exchange(update)
    send_keepsakes(state, storage.client, remote.get("keepsakes"), exchange)
    if not remote["jobs"]:
        return
    processing = []
    changes = []
    for job in remote["jobs"]:
        try:
            destination(job)
            if job["state"] == "processing":
                processing.append(job)
                continue
            result = ingest(storage.client, job)
            if result:
                changes.append((job["slot"], result))
                if result == "processing":
                    processing.append(job)
        except (BotoCoreError, ClientError, OSError, RuntimeError, ValueError) as err:
            log.error("Deferred input (%s)", type(err).__name__)
    if changes:
        exchange({"updates": changes})
    if not processing:
        return
    with (state / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        gallery.run(db, state, storage)
        updates = []
        for job in processing:
            key = destination(job)
            row = db.execute("SELECT status FROM source WHERE key=?", (key,)).fetchone()
            if row and row[0] == "done":
                updates.append((job["slot"], "published"))
            elif row and row[0] == "blocked":
                updates.append((job["slot"], "invalid"))
    if updates:
        exchange(
            {
                "updates": updates,
                "albums": [
                    j["album"]
                    for j in processing
                    if (j["slot"], "published") in updates
                ],
            }
        )
        log.info("Finished %d uploads", len(updates))
        for slot, status in updates:
            if status == "published":
                storage.client.delete_object(Bucket=BUCKET, Key=INBOX + slot)


def install():
    domain = f"gui/{os.getuid()}"
    path = Path.home() / "Library/LaunchAgents" / (AGENT + ".plist")
    logs = str(STATE / "intake.log")
    spec = {
        "Label": AGENT,
        "WorkingDirectory": str(gallery.ROOT),
        "RunAtLoad": True,
        "StartInterval": 25,
        "ProgramArguments": [sys.executable, "-m", "uploader.worker", "run"],
        "EnvironmentVariables": {
            "PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
        },
        "StandardOutPath": logs,
        "StandardErrorPath": logs,
    }
    target = domain + "/" + AGENT
    if (
        subprocess.run(
            ["launchctl", "print", target], check=False, capture_output=True
        ).returncode
        == 0
    ):
        subprocess.run(["launchctl", "bootout", target], check=True)
    path.write_bytes(plistlib.dumps(spec))
    subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True)


def storage():
    result = gallery.Storage("piathome")
    result.client = boto3.Session(
        profile_name="piathome", region_name="us-east-1"
    ).client(
        "s3",
        endpoint_url="https://s3.us-east-1.amazonaws.com",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "virtual"},
            connect_timeout=5,
            read_timeout=45,
        ),
    )
    return result


if __name__ == "__main__":
    os.umask(0o077)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    logging.getLogger("botocore").setLevel(logging.WARNING)
    if sys.argv[1:] == ["install"]:
        install()
    elif sys.argv[1:] == ["run"]:
        with (
            (STATE / "intake.lock").open("a") as lock,
            closing(gallery.connect(STATE)) as db,
        ):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            cycle(STATE, db, storage())
    else:
        raise SystemExit("Expected install or run")
