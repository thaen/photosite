# Family Photos and Keepsakes

Install from the gallery in Chrome using **Add to Home screen → Install**.
The launcher opens the gallery. Keep the original manifest URL and app ID
for existing installs. The site-wide worker handles only Android shares
to the photo uploader. It saves no private pages or offline files. Older
installations can continue to use the existing scoped worker.

**Add photos** publishes to albums through the [photo intake](../uploader/README.md).
**Add keepsake** opens the family library. Each file keeps its original
bytes and download name, with an editable title before saving. The limit
is 50 MiB per file. Letters are UTF-8 text. Each file or letter can have
up to 500 characters of optional plain-text notes. The family collection
shows notes below the title even when the item is closed. Downloads and
letter contents stay unchanged. A retry with the same receipt
and content resolves to the same item. All activated family members can
read the collection. Recent titles appear alongside the original links.

Open a saved file or letter and choose **Add notes** or **Edit notes**.
Choose **Save notes** to share the change, or clear the field and save to
remove the note from the listing. Anyone with Photos access can edit notes.
If someone saves first, review their change above your draft before replacing
it. Cancel keeps the version they saved.

## Storage and recovery

The browser reserves a private upload through the same Photos API as Add
photos. CloudFront rejects ordinary file-sized requests to the API, so only
metadata and receipts travel that route. The browser sends nonempty files and
letters directly to an exact temporary S3 key. An empty file uses the original
header-only save. The Mac supplies a separate pool of 128 paired forms and
read URLs valid for up to a day. Only Lightsail gets the signed read URL.
The upload service checks length and SHA-256 while reading the staged object
and makes the verified file or letter immediately available to the family. It keeps an index and temporary transfer data in
`/var/lib/photos-upload/keepsakes.sqlite3`. Keep that database across releases.
The private SSH exchange lets the [Mac publisher](../GALLERY_INGEST.md) pick
up pending items every 25 seconds while logged in and awake. The hourly job
also drains the queue and repairs missing static copies from Originals.
While the Mac is offline, saved uploads remain readable on Lightsail. New
uploads require an unexpired form. After a save, the Mac clears the temporary
S3 key on its next intake cycle. Abandoned reservations are cleaned up an hour
after expiry. A successful storage POST alone is not a save confirmation.

The Mac checks the length and SHA-256 before writing each item unchanged to
`static/keepsakes/<id>.bin` in Originals. Letters use `.txt` and UTF-8.
The matching key in the private site bucket is the permanent download URL.
The original filename comes from the attachment header. Titles, optional notes, timestamps,
filenames, sizes, SHA-256 and types are preserved in a separate private JSON
record in Originals at `keepsakes-index/<id>.json`. Never publish that index.
The service drops the temporary bytes only after both object receipts match.
Older links redirect to the static URL after publication. Existing hand-built
keepsake pages and the photo processing pipeline are independent.

The original receipt always contains the upload-time metadata. Later notes
are saved immediately in the separate `note_edits` table and use the same
private transfer queue. Originals holds each UTF-8 revision under
`keepsakes-index/<id>/notes-<16-digit-version>.txt`. A zero-byte revision
clears the listing. The highest version wins. On recovery, restore edits
with their original version, SHA-256, a new transfer ID and published flag.
Keep any newer pending edits. Never copy these records to the site bucket.

For recovery, preserve the staging database with SQLite's backup API. An
item with `published=0` may still have its sole copy there. For a missing
published index row, verify the Originals record's ID, size and digest against
the file, confirm the site copy, then restore the record as published with an
empty blob. Never overwrite pending records. Replaying a receipt is safe.

Release through Factory. The gallery route checks Tally first. Only the
existing same-origin API can issue or confirm a reservation. Legacy
binary requests have a short JSON line followed by the bytes. Both save paths
enforce the same size limits. Downloads are attachments. Only recognized raster images
have a separate preview and the reader renders letters as plain text.
