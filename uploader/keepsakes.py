"""The Mac publishes private Keepsakes without invoking the photo build."""

import base64
import hashlib
import json
import logging
import re
from contextlib import closing
from urllib.parse import quote

from botocore.exceptions import ClientError

from scripts.gallery_ingest import LIVE, ORIGINALS
from uploader.service import MAX_BYTES, preview_type, valid_id

PREFIX = "static/keepsakes/"
INDEX = "keepsakes-index/"
log = logging.getLogger("keepsakes")


def checksum(body):
    # The two buckets return MD5 ETags for single-part uploads.
    return '"' + hashlib.md5(body, usedforsecurity=False).hexdigest() + '"'


def exact(s3, bucket, key):
    rows = s3.list_objects_v2(Bucket=bucket, Prefix=key, MaxKeys=1)
    return next((x["ETag"] for x in rows.get("Contents", ()) if x["Key"] == key), None)


def create(s3, bucket, key, body, mime, **options):
    """Only accept an existing key on an exact replay. Never replace a family file."""
    expected = checksum(body)
    try:
        receipt = s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ContentType=mime,
            ContentMD5=base64.b64encode(bytes.fromhex(expected.strip('"'))).decode(),
            IfNoneMatch="*",
            **options,
        )
        if receipt["ETag"] != expected:
            raise ValueError("Unexpected upload receipt")
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("PreconditionFailed", "412"):
            raise
    if exact(s3, bucket, key) != expected:
        raise ValueError("Missing or conflicting object")


def publish(s3, key, body, filename, letter=False):
    # Only recognized raster images and plain letters are rendered in the app.
    # Arbitrary uploads, including HTML and SVG, must never become site code.
    mime = (
        "text/plain; charset=utf-8"
        if letter
        else (preview_type(body[:16]) or "application/octet-stream")
    )
    create(
        s3,
        LIVE,
        key,
        body,
        mime,
        CacheControl="private, no-store",
        ContentDisposition="attachment; filename*=UTF-8''" + quote(filename, safe=""),
    )


def accept(s3, job, body):
    ident = job["id"]
    if (
        not valid_id(ident)
        or job["kind"] not in ("letter", "file", "notes")
        or not 0 <= job["size"] == len(body) <= MAX_BYTES
        or hashlib.sha256(body).hexdigest() != job["digest"]
    ):
        raise ValueError("Invalid transfer")
    if job["kind"] == "notes":
        # An edit has its own transfer ID and never replaces an upload receipt.
        item, version = job["item_id"], job["version"]
        if not valid_id(item) or type(version) is not int or version < 1 or len(body.decode("utf-8")) > 500:
            raise ValueError("Invalid note revision")
        key = f"{INDEX}{item}/notes-{version:016d}.txt"
        create(s3, ORIGINALS, key, body, "text/plain; charset=utf-8")
        return
    letter = job["kind"] == "letter"
    key = PREFIX + ident + (".txt" if letter else ".bin")
    # Keep the title, original download name, timestamp and checksum recoverable
    # from Originals alone. The private index is never copied to the site.
    record = json.dumps(job, sort_keys=True, ensure_ascii=False).encode()
    create(s3, ORIGINALS, INDEX + ident + ".json", record, "application/json")
    create(
        s3,
        ORIGINALS,
        key,
        body,
        "text/plain; charset=utf-8" if letter else "application/octet-stream",
    )
    publish(s3, key, body, job["filename"], letter)


def inventory(s3, bucket):
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=PREFIX)
    return {
        obj["Key"]: obj
        for page in pages
        for obj in page.get("Contents", ())
        if not obj["Key"].endswith("/")
    }


def read_original(s3, key, limit, **options):
    result = s3.get_object(Bucket=ORIGINALS, Key=key, **options)
    with closing(result["Body"]) as stream:
        body = stream.read(limit + 1)
    if len(body) > limit:
        raise ValueError("Oversized original")
    return body


def repair(s3, source):
    key = source["Key"]
    name = key.removeprefix(PREFIX)
    if (
        not key.startswith(PREFIX)
        or any(part in ("", ".", "..") for part in name.split("/"))
        or "\\" in name
        or source["Size"] > MAX_BYTES
    ):
        raise ValueError("Unexpected static input")
    body = read_original(s3, key, MAX_BYTES, IfMatch=source["ETag"])
    if len(body) != source["Size"]:
        raise ValueError("Truncated original")
    # Other hand-placed files under the prefix keep their relative names.
    match = re.fullmatch(r"([0-9a-f]{32})\.(bin|txt)", name)
    if match:
        job = json.loads(read_original(s3, INDEX + match[1] + ".json", 16384))
        if (
            job["id"] != match[1]
            or job["digest"] != hashlib.sha256(body).hexdigest()
            or (job["kind"] == "letter") != (match[2] == "txt")
        ):
            raise ValueError("Original differs from its receipt")
        publish(s3, key, body, job["filename"], job["kind"] == "letter")
    else:
        publish(s3, key, body, name.split("/")[-1])


def reconcile(s3):
    """Hourly fallback, independent of the intake queue and gallery state."""
    originals, live = inventory(s3, ORIGINALS), inventory(s3, LIVE)
    failed = 0
    for key, source in originals.items():
        try:
            if key in live:
                etag = source["ETag"]
                # A manually uploaded multipart object has a different ETag.
                if "-" in etag:
                    etag = checksum(read_original(s3, key, MAX_BYTES, IfMatch=etag))
                if live[key]["ETag"] != etag:
                    raise ValueError("Conflicting live file")
            else:
                repair(s3, source)
        except Exception as exc:
            log.error("Static publication deferred (%s)", type(exc).__name__)
            failed += 1
    return failed
