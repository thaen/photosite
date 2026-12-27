"""Private upload tests, including a real disposable gallery build with no AWS access."""

import base64
import hashlib
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from PIL import Image

from scripts import gallery_ingest as gallery
from scripts.test_gallery_ingest import StagingStorage, jpeg
from uploader import service, worker


def s3():
    return boto3.client(
        "s3",
        aws_access_key_id="fixture",
        aws_secret_access_key="fixture",
        region_name="us-east-1",
        endpoint_url="https://s3.us-east-1.amazonaws.com",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


def reservation(data, album="photostream"):
    return {
        "op": "start",
        "id": uuid4().hex,
        "album": album,
        "sha": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "taken": "2022:04:30 09:17:33",
    }


class Bucket(StagingStorage):
    def __init__(self, path):
        super().__init__(path)
        self.client = self
        self.contents = {}
        self.metadata = {}

    def get_object(self, Bucket, Key, Range):
        if Key not in self.contents:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": BytesIO(self.contents[Key])}

    def put_object(self, Bucket, Key, Body, ContentType, IfNoneMatch, Metadata):
        assert Bucket == gallery.ORIGINALS and IfNoneMatch == "*"
        if Key in self.contents:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.contents[Key] = Body
        self.metadata[Key] = Metadata
        if Key.startswith("galleries/"):
            self.add(Key, Body)

    def head_object(self, Bucket, Key):
        return {"Metadata": self.metadata[Key]}

    def delete_object(self, Bucket, Key):
        assert Key.startswith(worker.INBOX)
        self.contents.pop(Key, None)


class UploaderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.server = service.database(self.state / "intake.db")
        self.addCleanup(self.server.close)
        self.db = gallery.connect(self.state)
        self.addCleanup(self.db.close)
        for name in ["content/galleries", "site", "orderfiles"]:
            (self.state / "baseline-test" / name).mkdir(parents=True)
        with self.db:
            gallery.set_value(self.db, "accepted", "baseline-test")
        self.storage = Bucket(self.state / "staging")
        client = s3()
        self.exchange(
            {
                "grants": [worker.grant(client, "normal") for _ in range(6)],
                "albums": ["photostream"],
            }
        )

    def exchange(self, data):
        with self.server:
            result = service.exchange(self.server, data)
        result["needed"] = {}
        return result

    def api(self, **req):
        with self.server:
            return service.request(self.server, req)

    def status(self, req):
        return self.api(op="status", ids=[req["id"]])["jobs"][0]["state"]

    def cycle(self):
        worker.cycle(self.state, self.db, self.storage, self.exchange)

    def test_scoped_and_idempotent(self):
        req = reservation(b"body")
        for bad in (
            "../evil",
            "static",
            "add-photos",
            "api",
            "FAMILY-app",
            "a/b",
            "photostream_glom",
            ".",
            None,
        ):
            with self.assertRaises(ValueError):
                self.api(**dict(req, album=bad))
        with self.assertRaises(ValueError):
            self.api(**dict(req, size=service.MAX_BYTES + 1))
        first = self.api(**dict(req, album="Photostream"))
        form = first["form"]
        self.assertEqual(self.api(**req)["form"], form)
        self.assertEqual(
            form["url"], "https://efj-originals-east-1.s3.us-east-1.amazonaws.com/"
        )
        fields = form["fields"]
        self.assertRegex(fields["key"], r"^photos-incoming/[0-9a-f]{32}$")
        conditions = json.loads(base64.b64decode(fields["policy"]))["conditions"]
        self.assertIn({"key": fields["key"]}, conditions)
        self.assertIn(["content-length-range", 1, service.MAX_BYTES], conditions)
        self.assertEqual(self.api(op="status", ids=[uuid4().hex])["jobs"], [])
        with self.assertRaises(ValueError):
            self.api(op="exchange")
        self.api(op="complete", id=req["id"])
        self.assertEqual(self.api(**dict(req, id=uuid4().hex))["state"], "pending")
        self.assertEqual(
            self.api(**dict(req, id=uuid4().hex, album="Elsewhere"))["state"], "sending"
        )

    def test_invalid_and_mismatched_never_reach_gallery(self):
        for data in (b"invalid", jpeg("blue")):
            req = reservation(b"invalid")
            key = self.api(**req)["form"]["fields"]["key"]
            self.storage.contents[key] = data
            self.api(op="complete", id=req["id"])
            self.cycle()
            self.assertEqual(self.status(req), "invalid")
        self.assertFalse(self.storage.originals)
        self.assertFalse(self.storage.uploads)

    def test_expired_unfinished_slot_can_be_retried(self):
        req = reservation(b"cerulean")
        key = self.api(**req)["form"]["fields"]["key"]
        with self.server:
            self.server.execute("UPDATE jobs SET expires=0,created=0")
        self.cycle()
        self.assertEqual(self.status(req), "failed")
        self.assertNotEqual(self.api(**req)["form"]["fields"]["key"], key)

    def test_index_releases_sqlite_cursor_before_hashing(self):
        from contextlib import closing
        from unittest.mock import patch

        root = self.state / "baseline-test/content/galleries/photostream"
        root.mkdir()
        for i in range(3):
            key = f"galleries/photostream/{i}.jpg"
            (root / f"{i}.jpg").write_bytes(jpeg("red"))
            with self.db:
                self.db.execute(
                    "INSERT INTO source VALUES(?,?,10,'','done',0,NULL)", (key, str(i))
                )
        original = gallery.digest
        with closing(gallery.connect(self.state)) as other:
            other.execute("PRAGMA busy_timeout=10")

            def concurrent_scan(path):
                with other:
                    gallery.set_value(other, "last_scan", 999)
                return original(path)

            with patch.object(gallery, "digest", concurrent_scan):
                self.assertEqual(len(list(worker.index(self.state, self.db))), 3)

    def test_jpeg_orientation_camera_date_and_fallback(self):
        im = Image.new("RGB", (48, 24), "red")
        ex = Image.Exif()
        ex[274] = 6
        ex[34665] = {36867: "2024:02:29 09:12:30"}
        out = BytesIO()
        im.save(out, "JPEG", exif=ex)
        converted = Image.open(
            BytesIO(worker.picture(out.getvalue(), "2026:12:26 13:15:00"))
        )
        self.assertEqual(converted.size, (24, 48))
        self.assertEqual(
            converted.getexif().get_ifd(34665)[36867], "2024:02:29 09:12:30"
        )
        self.assertNotIn(274, converted.getexif())
        converted = Image.open(
            BytesIO(worker.picture(jpeg("blue"), "2025:01:02 00:00:00"))
        )
        self.assertEqual(
            converted.getexif().get_ifd(34665)[36867], "2025:01:02 00:00:00"
        )

    def test_heic_closed_tab_offline_resume_and_publish(self):
        image = Image.new("RGB", (40, 30), "teal")
        output = BytesIO()
        image.save(output, "HEIF")
        raw = output.getvalue()
        req = reservation(raw, "Lake_day")
        key = self.api(**req)["form"]["fields"]["key"]
        self.storage.contents[key] = raw
        with self.server:
            self.server.execute("UPDATE jobs SET created=0,expires=0")
        self.storage.fail = "index.html"
        with self.assertRaises(OSError):
            self.cycle()
        self.assertEqual(self.status(req), "processing")
        self.assertEqual(self.storage.contents[worker.ARCHIVE + req["sha"]], raw)
        self.assertIn(key, self.storage.contents)
        self.storage.fail = None
        with self.db:
            gallery.set_value(self.db, "retry_after", 0)
        self.cycle()
        self.assertEqual(self.status(req), "published")
        self.assertIn("Lake_day", self.api(op="albums")["albums"])
        self.assertNotIn(key, self.storage.contents)
        self.assertEqual(self.storage.uploads[-1], "index.html")
        self.assertIn("Lake_day/", (self.storage.staging / "index.html").read_text())
        self.assertIn(
            "April 2022", (self.storage.staging / "Lake_day/index.html").read_text()
        )
        self.assertEqual(self.api(**dict(req, id=uuid4().hex))["state"], "duplicate")
        self.cycle()
        derivative = next(iter(self.storage.originals.values()))[1]
        self.assertEqual(
            self.api(**reservation(derivative, "Lake_day"))["state"], "duplicate"
        )
        self.assertEqual(self.storage.uploads.count("index.html"), 1)
