# Family Photos intake

Open **Add photos** on the Photos home page or a gallery. Photostream is the
default. The album link selects its own album. The user can pick a batch,
drag files, remove choices and retry individual transfers. Browser storage
contains only random receipts for the last 500 entries. Status belongs to that
browser. Links to the published album appear when the publisher accepts the batch.

## How it works

* The Photos gateway checks Tally for every page, asset and API request.
  Only POST to the exact same-origin `/add-photos/api` path accepts JSON.
  The loopback service stores its queue in `/var/lib/photos-upload/intake.sqlite3`.
  It gets no AWS keys, browser cookies, photo bytes or original filenames.
* A request reserves an exact private `photos-incoming/<random>` key in
  `efj-originals-east-1`. Each S3 POST is limited to 50 MiB. The bucket CORS
  rule allows only POST from the Photos origin with content-type. Normal
  forms expire within an hour. A reserve of up to 512 forms lasts up to a day
  so the Mac can sleep. Once those expire or run out, retry on wake. Treat
  forms as secrets. They cannot read objects or write gallery or archive keys.
* The Mac checks the queue over SSH every 25 seconds while logged in and awake.
  It also recovers a successful file POST if the browser closes before acknowledging.
  It validates SHA-256, size, album, format and pixel count (65 MP), stores the exact
  original under `photos-archive/<sha256>` and writes an oriented JPEG to
  `galleries/<album>/photo-<sha256>.jpg`. Both writes are create-only. The original
  retains all metadata. The derivative keeps capture time and color profile and
  omits GPS. Missing camera dates fall back to the file modification time.
  Identical files in one album are skipped. Another album may use the same photo.
* The fast job and hourly [publisher](../GALLERY_INGEST.md) share one build lock,
  the accepted snapshot and retry ledger. Processing finishes only after image
  and HTML publication. The homepage shows 100 recent captures. Older additions
  can be found in their album. Only transient intake copies are deleted automatically.

## Operator release

Use the Photos checkout and a Factory release ticket for changes to this service.
Keep the private SQLite data and grants out of Git. Use Python 3.12 and
`uv pip install -r gallery-requirements.txt`. From the clean reviewed revision:

```sh
.venv/bin/python -m unittest scripts.test_photo_upload scripts.test_gallery_ingest scripts.test_release_static_manifest
NODE_PATH="$HOME/family-games/node_modules" node tests/upload_browser.cjs
.venv/bin/python -m uploader.deploy lightsail
.venv/bin/python -m uploader.deploy mac
```

The Lightsail install verifies all served files before enabling the service.
The Mac install pins both jobs to the same release. For initial routing insert
`gallery.caddy` after the authorization check in Factory's gallery handler,
rehearse on disposable sessions, deploy with the Factory gateway installer
and enable only the API path in CloudFront. Verify signed-out denial and
activated access before publishing the links. The initial `uploader.deploy preview`
and `links` operations take a verified pre-release HTML directory as the final
argument. They check every ETag first and patch only the upload links, homepage
last. Do not use a historical snapshot after a subsequent publication.

Run `factory check photos` on main. Check the two launch agents
`com.ethanjohn.photosite-intake` and `com.ethanjohn.photosite-gallery`,
their respective `intake.log` and `gallery.log` in the Photosite Gallery
support directory, and the `photos-upload` systemd unit on Lightsail.
To roll back a service, run its install from the previous reviewed revision.
Keep the intake database and the publisher's accepted snapshot in place.
