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

The Photos service stores Keepsakes in the persistent Lightsail file
`/var/lib/photos-upload/keepsakes.sqlite3` outside all release directories.
It is independent of the photo originals bucket and gallery cleanup.
Keep the database when replacing the application and use SQLite's backup
API for any live copy. No off-host backup is configured by this release.
Never serve the database or log file contents, letters, or upload metadata.

Release through Factory. The gallery route checks Tally first. Only the
existing same-origin upload endpoint accepts writes. A binary request has
one short JSON line followed by the file bytes. The service also enforces
the size limits. Downloads are attachments. Only recognized raster images
have a separate preview and the reader renders letters as plain text.
