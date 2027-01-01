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

    def test_keepsake_grants_and_temporary_cleanup_are_scoped(self):
        from unittest.mock import Mock
        from urllib.parse import urlsplit

        form = worker.grant(s3(), 'keepsake')['form']
        self.assertEqual(urlsplit(form['read']).path, '/' + form['upload']['fields']['key'])
        self.assertNotIn('read', worker.grant(s3(), 'normal')['form'])
        slot = uuid4().hex
        remote = dict(cleanup_slots=[slot], needed={}, baseline='baseline-test', jobs=[])
        exchange = Mock(return_value=remote)
        storage = Mock()
        worker.cycle(self.state, self.db, storage, exchange)
        storage.client.delete_object.assert_called_once_with(Bucket=worker.BUCKET, Key=worker.INBOX + slot)
        exchange.assert_called_with({'cleared_slots': [slot]})
        exchange.reset_mock()
        storage.client.delete_object.side_effect = OSError()
        with self.assertLogs('photos-intake', level='ERROR'):
            worker.cycle(self.state, self.db, storage, exchange)
        exchange.assert_called_once_with({})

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


class KeepsakeTests(unittest.TestCase):
    """Real intake handlers, isolated storage, no HTTP listeners or remote uploads."""

    def setUp(self):
        from types import SimpleNamespace

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.server = SimpleNamespace(db_path=Path(temp.name) / 'intake.sqlite3')

    def call(self, path, body=None, *, origin=service.ORIGIN, length=None, head=False, mime='application/octet-stream'):
        from email.message import Message

        h = object.__new__(service.Handler)
        h.server, h.path = self.server, path
        h.command = 'HEAD' if head else 'POST' if body is not None else 'GET'
        h.headers = Message()
        h.headers['Origin'] = origin
        h.headers['Content-Type'] = mime
        h.headers['Content-Length'] = str(len(body or b'') if length is None else length)
        h.rfile, h.wfile = BytesIO(body or b''), BytesIO()
        meta = {}
        h.send_response = lambda code: meta.update(status=code)
        h.send_header = meta.__setitem__
        h.end_headers = lambda: None
        getattr(h, 'do_' + h.command)()
        return meta, h.wfile.getvalue()

    def upload(self, data, *, ident='1' * 32, filename='Family.zip', kind='file',
               title='December', notes=None, **kwargs):
        meta = dict(id=ident, filename=filename, title=title, kind=kind)
        if notes is not None:
            meta['notes'] = notes
        return self.call('/add-photos/api', json.dumps(meta).encode() + b'\n' + data, **kwargs)

    def test_direct_keepsake_verified_before_save_and_cleanup(self):
        from unittest.mock import patch

        intake = self.server.db_path
        grant = worker.grant(s3(), 'keepsake')
        service.publisher_exchange(intake, {'grants': [grant]})
        content = b'%PDF-1.4\n' + b' ' * 75985 + b'%%EOF\n'
        meta = dict(id=uuid4().hex, title='Letter', filename='Family letter copy.pdf', notes='First draft\n♥',
                    kind='file', size=len(content), sha=hashlib.sha256(content).hexdigest())

        def post(op, status=200, **extra):
            data = dict(meta, op='keepsake-' + op, **extra)
            headers, body = self.call('/add-photos/api', json.dumps(data).encode(), mime='application/json')
            self.assertEqual(headers['status'], status)
            self.assertNotIn(b'X-Amz-Signature', body)
            return json.loads(body)

        # The private read grant must never be returned to either upload form.
        with self.assertRaises(ValueError):
            with service.database(intake) as db:
                service.request(db, reservation(b'photo'))
        post('start', 400, size=service.MAX_BYTES + 1)
        start = post('start')
        self.assertEqual(start, post('start'))
        self.assertEqual(start['form'], grant['form']['upload'])
        slot = start['slot']
        with patch('uploader.service.urllib.request.build_opener') as build:
            read = build.return_value.open
            post('finish', 400, id=uuid4().hex, slot=slot)
            read.assert_not_called()
            def stream(data):
                body = BytesIO(data)
                body.headers = {'Content-Length': str(len(data))}
                return body
            read.side_effect = [OSError(), stream(content[1:]), stream(b'x' * len(content)), stream(content)]
            for status in (503, 400, 400):
                post('finish', status, slot=slot)
                self.assertEqual(service.publisher_exchange(intake, {})['cleanup_slots'], [])
                self.assertEqual(json.loads(self.call('/keepsakes/items')[1])['items'], [])
            receipt = post('finish', slot=slot)
            self.assertEqual(read.call_args.args[0], grant['form']['read'])
            self.assertEqual(receipt, dict(id=meta['id'], state='saved'))
            self.assertEqual(post('start'), receipt)
            self.assertEqual(post('finish', slot=slot), receipt)
            post('start', 400, title='Changed')
            post('start', 400, notes='Changed')
            post('finish', 400, slot=slot, notes='')
            listing = json.loads(self.call('/keepsakes/items')[1])['items']
            self.assertEqual([item['notes'] for item in listing], [meta['notes']])
            self.assertEqual(read.call_count, 4)
        self.assertEqual(self.call('/keepsakes/download/' + meta['id'])[1], content)
        self.assertEqual(service.publisher_exchange(intake, {})['cleanup_slots'], [slot])
        service.publisher_exchange(intake, {'cleared_slots': [slot]})
        self.assertFalse(service.publisher_exchange(intake, {})['cleanup_slots'])

    def test_any_file_roundtrip_retries_and_photo_isolation(self):
        data = b'PK\0' + bytes(range(256)) * 1600
        for _ in range(2):
            response, body = self.upload(data, filename='Holidays ♥.zip')
            self.assertEqual(response['status'], 200)
            self.assertEqual(json.loads(body)['state'], 'saved')
        self.assertEqual(self.upload(b'changed')[0]['status'], 400)
        self.assertFalse(self.server.db_path.exists())
        _, records = self.call('/keepsakes/items')
        items = json.loads(records)['items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['filename'], 'Holidays ♥.zip')
        self.assertNotIn('data', items[0])
        url = '/keepsakes/download/' + items[0]['id']
        meta, body = self.call(url)
        self.assertEqual(body, data)
        self.assertEqual(meta['Content-Type'], 'application/octet-stream')
        self.assertEqual(meta['Content-Disposition'], "attachment; filename*=UTF-8''Holidays%20%E2%99%A5.zip")
        self.assertIn('no-store', meta['Cache-Control'])
        self.assertEqual(self.call(url, head=True)[1], b'')
        self.assertFalse(service.valid_album('keepsakes'))

    def test_notes_are_optional_bounded_and_part_of_the_receipt(self):
        for invalid in (123, ['text'], 'bad\0note', 'a' * 501):
            self.assertEqual(self.upload(b'', notes=invalid)[0]['status'], 400)
        self.assertEqual(self.upload(b'', notes='  \n')[0]['status'], 200)
        self.assertEqual(self.upload(b'')[0]['status'], 200)
        self.assertEqual(self.upload(b'', notes='changed')[0]['status'], 400)
        self.assertEqual(self.upload(b'', ident='2' * 32, notes='a' * 500)[0]['status'], 200)
        items = json.loads(self.call('/keepsakes/items')[1])['items']
        self.assertEqual([i['notes'] for i in items], ['a' * 500, ''])

    def test_edit_notes_preserves_archive_retry_and_original_after_publication(self):
        intake = self.server.db_path
        buckets = StaticBuckets()
        ident = '1' * 32
        original = 'Original letter ♥'.encode()

        def exchange(data):
            return service.publisher_exchange(intake, data)

        def fetch(transfer):
            body = BytesIO()
            service.export_keepsake(intake, transfer, body)
            return body.getvalue()

        def edit(notes, version):
            data = dict(op='keepsake-notes', id=ident, version=version, notes=notes)
            headers, raw = self.call('/add-photos/api', json.dumps(data).encode(), mime='application/json')
            self.assertEqual(headers['status'], 200)
            return json.loads(raw)

        def listed():
            return json.loads(self.call('/keepsakes/items')[1])['items'][0]

        def upload():
            self.assertEqual(self.upload(original, kind='letter', filename='Letter.txt',
                                         notes='Original note')[0]['status'], 200)

        upload()
        pending = exchange({})['keepsakes']
        self.assertEqual(listed()['version'], 0)
        changed = 'Edited ♥\nSecond line'
        receipt = edit('  ' + changed, 0)
        self.assertEqual(receipt, dict(state='saved', id=ident, version=1, notes=changed))
        self.assertEqual(edit(changed, 0), receipt)
        self.assertEqual(edit('Stale', 0), dict(receipt, state='changed'))
        self.assertEqual(listed()['notes'], changed)
        self.assertEqual(self.call('/keepsakes/read/' + ident)[1], original)
        upload()
        self.assertEqual(exchange({})['keepsakes'][0], pending[0])
        self.assertEqual(worker.send_keepsakes(intake.parent, buckets, pending, exchange, fetch), 0)
        url = listed()['url']
        self.assertEqual(url, '/static/keepsakes/' + ident + '.txt')
        previous = exchange({})['keepsakes']
        self.assertEqual(len(previous), 1)
        self.assertEqual(edit('   ', 1)['version'], 2)
        self.assertEqual(worker.send_keepsakes(intake.parent, buckets, previous, exchange, fetch), 0)
        self.assertEqual([j['version'] for j in exchange({})['keepsakes']], [2])
        self.assertEqual(listed()['notes'], '')
        self.assertEqual(worker.hourly_keepsakes(intake.parent, buckets, exchange, fetch), 0)
        self.assertFalse(exchange({})['keepsakes'])
        upload()
        self.assertEqual(listed()['notes'], '')
        self.assertEqual(listed()['url'], url)
        self.assertEqual(buckets.objects[gallery.LIVE, url[1:]]['Body'], original)
        index = 'keepsakes-index/' + ident
        self.assertEqual(json.loads(buckets.objects[gallery.ORIGINALS, index+'.json']['Body'])['notes'], 'Original note')
        for version, notes in enumerate((changed, ''), 1):
            key = f'{index}/notes-{version:016d}.txt'
            self.assertEqual(buckets.objects[gallery.ORIGINALS, key]['Body'], notes.encode())
            self.assertNotIn((gallery.LIVE, key), buckets.objects)

    def test_add_notes_on_old_file_and_reject_invalid_edits(self):
        self.upload(b'PDF')
        data = dict(op='keepsake-notes', id='1'*32, version=0, notes='New note')

        def post(body, origin=service.ORIGIN):
            return self.call('/add-photos/api', json.dumps(body).encode(), origin=origin,
                             mime='application/json')[0]['status']

        self.assertEqual(post(data, 'https://other.invalid'), 403)
        for bad in (dict(notes=None), dict(notes='a'*501), dict(notes='bad\0text'),
                    dict(id='2'*32), dict(id=''), dict(version=False), dict(version=-1)):
            self.assertEqual(post({**data, **bad}), 400)
        self.assertEqual(post({k:v for k,v in data.items() if k != 'notes'}), 400)
        self.assertEqual(post(data), 200)
        item, = json.loads(self.call('/keepsakes/items')[1])['items']
        self.assertEqual((item['notes'], item['version']), ('New note', 1))
        self.assertEqual(self.call('/keepsakes/download/' + item['id'])[1], b'PDF')

    def test_letters_and_files_have_separate_rendering(self):
        message = 'Dear family,\n\n<3\nA letter!'.encode()
        self.assertEqual(self.upload(message, kind='letter', filename='Note.txt')[0]['status'], 200)
        headers, text = self.call('/keepsakes/read/' + '1' * 32)
        self.assertEqual(text, message)
        self.assertIn('text/plain', headers['Content-Type'])
        self.assertEqual(self.call('/keepsakes/preview/' + '1' * 32)[0]['status'], 404)
        photo = service.photo_icon(192)
        self.upload(photo, filename='Lake.png', ident='2' * 32)
        mime, raw = self.call('/keepsakes/preview/' + '2' * 32)
        self.assertEqual((mime['Content-Type'], raw), ('image/png', photo))
        self.assertEqual(self.call('/keepsakes/read/' + '2' * 32)[0]['status'], 404)
        self.upload(b'<html>plain document</html>', filename='Document.html', ident='3' * 32)
        self.assertEqual(self.call('/keepsakes/preview/' + '3' * 32)[0]['status'], 404)
        self.assertIn('attachment', self.call('/keepsakes/download/' + '3' * 32)[0]['Content-Disposition'])

    def test_no_partial_saves_for_invalid_submissions(self):
        self.assertEqual(self.upload(b'X', origin='https://other.invalid')[0]['status'], 403)
        for options in [dict(length=9999), dict(filename=''), dict(title='   '),
                        dict(length=service.MAX_BYTES + 4097), dict(ident=''),
                        dict(kind='letter', filename='Letter.txt')]:
            self.assertEqual(self.upload(b' ', **options)[0]['status'], 400)
        self.assertEqual(json.loads(self.call('/keepsakes/items')[1])['items'], [])

    def test_app_shell_and_root_worker(self):
        for path in ('/keepsakes/', '/keepsakes/keepsakes.js', '/keepsakes/keepsakes.css'):
            meta, body = self.call(path)
            self.assertEqual(meta['status'], 200)
            self.assertIn('no-store', meta['Cache-Control'])
            self.assertTrue(body)
        self.assertEqual(self.call('/family-sw.js')[1], service.SHARE_WORKER)
        self.assertEqual(self.call('/add-photos/sw.js')[1], service.SHARE_WORKER)


    def test_transfer_keeps_links_valid_and_releases_only_confirmed_bytes(self):
        from contextlib import closing

        intake = self.server.db_path
        note, picture = "A letter.\n\n♥".encode(), service.photo_icon(192)
        context = 'Written in summer.\nFor the family ♥'
        self.upload(note, kind='letter', filename='Letter.txt', notes='  ' + context + '  ')
        self.upload(picture, ident='2' * 32, filename='Winter.png')
        self.upload(b'', ident='3' * 32)
        buckets = StaticBuckets()

        def exchange(data):
            return service.publisher_exchange(intake, data)

        def fetch(ident):
            buf = BytesIO()
            service.export_keepsake(intake, ident, buf)
            return buf.getvalue()

        jobs = exchange({})['keepsakes']
        self.assertEqual(len(jobs), 3)
        self.assertEqual([fetch(job['id']) for job in jobs], [note, picture, b''])
        with self.assertRaises(ValueError):
            exchange({'published_keepsake': ['1' * 32, 'bad receipt']})
        self.assertEqual(fetch('1' * 32), note)
        self.assertEqual(worker.hourly_keepsakes(intake.parent, buckets, exchange, fetch), 0)
        self.assertFalse(exchange({})['keepsakes'])
        with closing(service.keepsake_db(intake)) as db:
            self.assertEqual(db.execute("SELECT SUM(length(data)) FROM items").fetchone()[0], 0)
        with self.assertRaises(ValueError):
            fetch('1' * 32)
        for action, ident, extension, body in (
            ('read', '1' * 32, '.txt', note),
            ('preview', '2' * 32, '.bin', picture),
            ('download', '3' * 32, '.bin', b''),
        ):
            headers, raw = self.call('/keepsakes/' + action + '/' + ident)
            self.assertEqual((headers['status'], raw), (302, b''))
            key = 'static/keepsakes/' + ident + extension
            self.assertEqual(headers['Location'], '/' + key)
            self.assertEqual(buckets.objects[gallery.LIVE, key]['Body'], body)
            self.assertEqual(buckets.objects[gallery.ORIGINALS, key]['Body'], body)
        self.assertEqual(self.call('/keepsakes/read/' + '2' * 32)[0]['status'], 404)
        self.assertEqual(self.upload(note, kind='letter', filename='Letter.txt', notes=context)[0]['status'], 200)
        record = buckets.objects[gallery.ORIGINALS, 'keepsakes-index/' + '1' * 32 + '.json']
        self.assertEqual(json.loads(record['Body'])['notes'], context)
        self.assertFalse(exchange({})['keepsakes'])
        listing = json.loads(self.call('/keepsakes/items')[1])['items']
        self.assertEqual(len(listing), 3)
        self.assertEqual([item['notes'] for item in listing], ['', '', context])
        self.assertTrue(all(item['url'].startswith('/static/keepsakes/') for item in listing))
        self.assertTrue(all('digest' not in item for item in listing))

    def test_upgrade_preserves_pending_items_and_immediate_intake(self):
        import sqlite3
        from contextlib import closing
        from functools import partial
        from unittest.mock import patch
        from types import SimpleNamespace

        intake = self.server.db_path
        body = b'old'
        with closing(sqlite3.connect(intake.with_name("keepsakes.sqlite3"))) as db, db:
            db.execute("""CREATE TABLE items(
                id TEXT UNIQUE NOT NULL, title TEXT, filename TEXT, kind TEXT, size INTEGER,
                created INTEGER, preview TEXT, digest TEXT, data BLOB NOT NULL)""")
            db.execute("INSERT INTO items VALUES(?,?,?,?,?,?,?,?,?)",
                       ('a'*32, 'Title', 'a.bin', 'file', 3, 23, '', hashlib.sha256(body).hexdigest(), body))
        buckets = StaticBuckets()

        def exchange(data):
            result = service.publisher_exchange(intake, data)
            result['needed'] = {}
            result['baseline'] = None
            return result

        def fetch(ident):
            output = BytesIO()
            service.export_keepsake(intake, ident, output)
            return output.getvalue()

        with closing(gallery.connect(intake.parent)) as db, patch.object(
            worker, 'send_keepsakes', partial(worker.send_keepsakes, fetch=fetch)
        ), patch.object(gallery, 'run', side_effect=AssertionError('unexpected gallery build')):
            worker.cycle(intake.parent, db, SimpleNamespace(client=buckets), exchange)
        self.assertEqual(buckets.objects[gallery.LIVE, 'static/keepsakes/'+'a'*32+'.bin']['Body'], body)
        record = buckets.objects[gallery.ORIGINALS, 'keepsakes-index/' + 'a' * 32 + '.json']
        self.assertNotIn('notes', json.loads(record['Body']))
        self.assertEqual(json.loads(self.call('/keepsakes/items')[1])['items'][0]['notes'], '')
        self.assertFalse(exchange({})['keepsakes'])


class StaticBuckets:
    """S3 fixture with create-only PUT and list-only access to site objects."""
    def __init__(self):
        self.objects = {}
        self.fail_site = False
        self.reads = []

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch, ContentMD5, **headers):
        assert IfNoneMatch == '*'
        assert ContentMD5 == base64.b64encode(hashlib.md5(Body).digest()).decode()
        if Bucket == gallery.LIVE and self.fail_site:
            raise OSError('paused')
        if (Bucket, Key) in self.objects:
            raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'PutObject')
        self.objects[Bucket, Key] = dict(Body=Body, **headers)
        return {'ETag': self.etag(Body)}

    @staticmethod
    def etag(data):
        return '"' + hashlib.md5(data).hexdigest() + '"'

    def get_paginator(self, method):
        assert method == 'list_objects_v2'
        return self

    def paginate(self, **args):
        yield {}
        for row in self.list_objects_v2(**args)['Contents']:
            yield {'Contents': [row]}

    def list_objects_v2(self, *, Bucket, Prefix, MaxKeys=None):
        rows = [dict(Key=key, ETag=self.etag(obj['Body']), Size=len(obj['Body']))
                for (bucket, key), obj in sorted(self.objects.items())
                if bucket == Bucket and key.startswith(Prefix)]
        return {'Contents': rows[:MaxKeys]}

    def get_object(self, *, Bucket, Key, IfMatch=None):
        assert Bucket == gallery.ORIGINALS
        data = self.objects[Bucket, Key]['Body']
        assert IfMatch is None or IfMatch == self.etag(data)
        self.reads.append(Key)
        return {'Body': BytesIO(data)}


class StaticTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.s3 = StaticBuckets()
        self.body = b'PK\x00' + bytes(range(256)) * 1200
        self.job = dict(id='b' * 32, kind='file', size=len(self.body), title='Test',
                        created=100, preview='', filename='Family ♥.zip',
                        digest=hashlib.sha256(self.body).hexdigest())
        self.key = 'static/keepsakes/' + self.job['id'] + '.bin'
        self.receipts = []

    def send(self):
        return worker.send_keepsakes(self.path, self.s3, [self.job],
                                     self.receipts.append, lambda _: self.body)

    def test_publish_identical_bytes_and_retry_after_lost_receipt(self):
        for _ in range(2):
            self.assertEqual(self.send(), 0)
        self.assertEqual(len(self.s3.objects), 3)
        for bucket in (gallery.ORIGINALS, gallery.LIVE):
            self.assertEqual(self.s3.objects[bucket, self.key]['Body'], self.body)
        site = self.s3.objects[gallery.LIVE, self.key]
        self.assertEqual(site['ContentType'], 'application/octet-stream')
        self.assertIn('attachment', site['ContentDisposition'])
        self.assertIn('Family%20%E2%99%A5.zip', site['ContentDisposition'])
        self.assertIn('no-store', site['CacheControl'])
        record = self.s3.objects[gallery.ORIGINALS, 'keepsakes-index/' + self.job['id'] + '.json']
        self.assertEqual(json.loads(record['Body']), self.job)
        self.assertEqual(self.receipts, [{'published_keepsake': [self.job['id'], self.job['digest']]}]*2)
        self.assertEqual(worker.keepsakes.reconcile(self.s3), 0)
        self.assertEqual(self.s3.reads, [])

    def test_note_revisions_are_private_and_cannot_replace_an_upload_or_each_other(self):
        self.assertEqual(self.send(), 0)
        original = self.s3.objects.copy()
        for version, body in enumerate(('Edited ♥'.encode(), b''), 1):
            job = dict(id=uuid4().hex, item_id=self.job['id'], kind='notes', version=version,
                       size=len(body), digest=hashlib.sha256(body).hexdigest())
            for _ in range(2):
                worker.keepsakes.accept(self.s3, job, body)
            key = f"keepsakes-index/{self.job['id']}/notes-{version:016d}.txt"
            self.assertEqual(self.s3.objects[gallery.ORIGINALS, key]['Body'], body)
            self.assertNotIn((gallery.LIVE, key), self.s3.objects)
        self.assertEqual(len(self.s3.objects), len(original) + 2)
        for key, obj in original.items():
            self.assertEqual(self.s3.objects[key], obj)
        for bad in (dict(item_id='invalid'), dict(version=0), dict(version='2')):
            with self.assertRaises(ValueError):
                worker.keepsakes.accept(self.s3, {**job, **bad}, body)

    def test_hourly_repair_after_site_failure_without_queue_or_build(self):
        self.s3.fail_site = True
        with self.assertLogs('photos-intake', level='ERROR'):
            self.assertEqual(self.send(), 1)
        self.assertFalse(self.receipts)
        self.s3.fail_site = False
        def offline(_):
            raise OSError('offline')
        with self.assertLogs('photos-intake', level='ERROR'):
            self.assertEqual(worker.hourly_keepsakes(self.path, self.s3, offline), 1)
        self.assertEqual(self.s3.objects[gallery.LIVE, self.key]['Body'], self.body)
        self.assertEqual(self.send(), 0)
        self.assertEqual(len(self.receipts), 1)

    def test_hourly_copies_only_new_static_keepsakes_and_never_replaces(self):
        s3 = self.s3
        key = 'static/keepsakes/archive/document.html'
        s3.objects[gallery.ORIGINALS, key] = dict(Body=b'<p>Hello</p>')
        s3.objects[gallery.ORIGINALS, 'static/existing.html'] = dict(Body=b'old')
        s3.objects[gallery.LIVE, 'static/keepsakes/unlisted'] = dict(Body=b'original')
        self.assertEqual(worker.keepsakes.reconcile(s3), 0)
        self.assertEqual(s3.objects[gallery.LIVE, key]['ContentType'], 'application/octet-stream')
        self.assertNotIn((gallery.LIVE, 'static/existing.html'), s3.objects)
        self.assertEqual(s3.objects[gallery.LIVE, 'static/keepsakes/unlisted']['Body'], b'original')
        s3.objects[gallery.ORIGINALS, key]['Body'] = b'changed'
        with self.assertLogs('keepsakes', level='ERROR'):
            self.assertEqual(worker.keepsakes.reconcile(s3), 1)
        self.assertEqual(s3.objects[gallery.LIVE, key]['Body'], b'<p>Hello</p>')

    def test_corrupt_or_conflicting_upload_never_acknowledged(self):
        with self.assertRaises(ValueError):
            worker.keepsakes.accept(self.s3, self.job, b'wrong')
        self.assertFalse(self.s3.objects)
        self.s3.objects[gallery.ORIGINALS, self.key] = dict(Body=b'original')
        with self.assertLogs('photos-intake', level='ERROR'):
            self.assertEqual(self.send(), 1)
        self.assertFalse(self.receipts)
        self.assertNotIn((gallery.LIVE, self.key), self.s3.objects)
        self.assertEqual(self.s3.objects[gallery.ORIGINALS, self.key]['Body'], b'original')
