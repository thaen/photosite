# Family Photos and Keepsakes

Install from the gallery in Chrome using **Add to Home screen → Install**.
The launcher opens the gallery. Keep the original manifest URL and app ID
for existing installs. The site-wide worker handles only Android shares
to the photo uploader. It saves no private pages or offline files. Older
installations can continue to use the existing scoped worker.

**Add photos** publishes to albums through the [photo intake](../uploader/README.md).
**Add keepsake** opens the family library. Each file keeps its original
bytes and download name, with an editable title before saving. The limit
is 50 MiB per file. Letters are UTF-8 text. A retry with the same receipt
and content resolves to the same item. All activated family members can
read the collection. Recent titles appear alongside the original links.

## Storage and recovery

The upload service on Lightsail makes new files and letters immediately
available to the family. It keeps an index and temporary transfer data in
`/var/lib/photos-upload/keepsakes.sqlite3`. Keep that database across releases.
The private SSH exchange lets the [Mac publisher](../GALLERY_INGEST.md) pick
up pending items every 25 seconds while logged in and awake. The hourly job
also drains the queue and repairs missing static copies from Originals.
If the Mac is offline, uploads wait on Lightsail and remain readable there.

The Mac checks the length and SHA-256 before writing each item unchanged to
`static/keepsakes/<id>.bin` in Originals. Letters use `.txt` and UTF-8.
The matching key in the private site bucket is the permanent download URL.
The original filename comes from the attachment header. Titles, timestamps,
filenames, sizes, SHA-256 and types are preserved in a separate private JSON
record in Originals at `keepsakes-index/<id>.json`. Never publish that index.
The service drops the temporary bytes only after both object receipts match.
Older links redirect to the static URL after publication. Existing hand-built
keepsake pages and the photo processing pipeline are independent.

For recovery, preserve the staging database with SQLite's backup API. An
item with `published=0` may still have its sole copy there. For a missing
published index row, verify the Originals record's ID, size and digest against
the file, confirm the site copy, then restore the record as published with an
empty blob. Never overwrite pending records. Replaying a receipt is safe.

Release through Factory. The gallery route checks Tally first. Only the
existing same-origin upload endpoint accepts writes. A binary request has
one short JSON line followed by the file bytes. The service also enforces
the size limits. Downloads are attachments. Only recognized raster images
have a separate preview and the reader renders letters as plain text.
