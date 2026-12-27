# Family Photos bug reports

Open **Family menu** in the upper right for **Report bug** and the other family apps on the homepage, gallery, swipe, individual photo and music views. Family home links to
<https://tabby.troubles-roll-by.net/>. The shared script uses the existing
navigation slot on Add photos. Reporting works on the activated Photos site
without a separate network connection to the home Mac.

## What gets sent

Opening the dialog takes a local snapshot before the dialog covers the page.
Sending the report shares the note and snapshot with the automatic repair
service. The snapshot includes the screen and gallery, scroll and viewport,
browser information, up to 4,000 characters of visible text and up to 16
visible images, largest visible area first. Image details include loading
state, natural and displayed sizes, position, local paths and a matching
swipe identifier when available.

The snapshot contains no screenshot or photo bytes. It skips hidden and
editable fields, rejects sensitive paths and filters visible text for URLs
and credential patterns. Links and image paths stay on the Photos origin
and omit queries and fragments.

On Add photos, the snapshot includes up to 4,000 characters from visible
controls, the selected album or draft album title, notices, progress, and
selected and recent upload rows including displayed filenames and errors.
It skips previews, file inputs, transfer details and private upload records.
Opening the dialog looks up prior repair statuses with saved bug receipt IDs only.
It sends no upload context or new description until submission.
The reporter never reads cookies. Keep secrets out of the note.

Closing the dialog keeps an unfinished draft in this page's memory. After an
unconfirmed send, **Retry** repeats the same UUID, note and snapshot so a
lost response cannot cause a second submission with a new ID. Reloading
the page clears the draft.

## Delivery and repair history

Both requests use same-origin JSON POST to `/games/api/bug-reports` with
same-origin credentials, no referrer and redirects disabled.

- Filing sends `{id, note, context}`. The ID is a private UUID from
  `crypto.randomUUID()`. Context identifies `photos`, title `Photos`, the page
  pathname and diagnostic details. Only HTTP 202 with a public ID of
  `guest-` followed by 24 hexadecimal digits confirms receipt. The dialog
  shows that reference.
- Only confirmed UUIDs are saved in localStorage under
  `photos.bugReportReceipts`, newest first, up to 20. Clearing site data
  removes this browser's history. Blocked storage does not prevent filing.
- Opening the dialog on any page or sending successfully checks saved receipts
  automatically with `{receipts: [...]}`. HTTP 200 returns `{reports: [...]}`
  with public ID, status and ISO update time. The dialog shows the local time
  and a readable label for queued, running, fixed, needs_attention or failed.
  Pending repairs refresh every ten seconds while the dialog is open.
  History failures leave the form usable.

## Source and release

Existing pages already include the module and stylesheet from
`content/static/family-reports/`. Factory publishes the changed static
assets and verifies their bytes in production. This change requires no
template rebuild, photo regeneration or changes to uploads or ingestion.

Run the focused synthetic checks with Node 22.15 or newer using
`node --test tests/family-reports.test.mjs`. They use a simulated DOM,
storage and intake responses, with no archive or external services.
