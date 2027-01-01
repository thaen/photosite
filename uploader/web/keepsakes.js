const $ = id => document.getElementById(id);
const id = () => crypto.randomUUID().replaceAll('-', '');
const node = (tag, text, className) => {
  const el = document.createElement(tag);
  if (text) el.textContent = text;
  if (className) el.className = className;
  return el;
};
const sizeText = bytes => bytes < 1024 ? bytes + ' B' :
  bytes < 1024 ** 2 ? Math.ceil(bytes / 1024) + ' KB' : (bytes / 1024 ** 2).toFixed(1) + ' MB';
let busy = false, letterId = id(), refreshNumber = 0;
const pending = [];

function notice(message, error = false) {
  $('status').classList.toggle('error', error);
  $('status').textContent = message;
}
function saving(value) {
  busy = value;
  for (const control of $('add').querySelectorAll('input, textarea, button')) control.disabled = value;
}
for (const choice of ['files', 'letters']) {
  $(choice).onclick = () => {
    const writing = choice === 'letters';
    $('files').setAttribute('aria-pressed', String(!writing));
    $('letters').setAttribute('aria-pressed', String(writing));
    $('file-form').hidden = writing;
    $('letter-form').hidden = !writing;
    if (writing) $('title').focus();
    notice('');
  };
}

async function request(url, options = {}) {
  const res = await fetch(url, {
    credentials: 'same-origin', mode: 'same-origin', cache: 'no-store',
    redirect: 'error', referrerPolicy: 'no-referrer', ...options,
    signal: AbortSignal.timeout(options.body ? 300000 : 30000),
  });
  if (res.status === 401) throw Error('Reopen Photos in another tab to confirm your sign-in, then retry.');
  if (res.status === 403) throw Error('Photos blocked the request (403). Please report this if it continues.');
  if (res.status === 413) throw Error('The upload is too large for the server.');
  if (!res.ok) {
    const detail = res.headers.get('Content-Type')?.startsWith('application/json')
      ? await res.json().catch(() => null) : null;
    throw Error(detail?.error || 'Photos returned an error (' + res.status + '). Please retry.');
  }
  return res;
}
async function reservation(op, meta) {
  const res = await request('/add-photos/api', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({...meta, op}),
  });
  const receipt = await res.json();
  if (receipt.id !== meta.id) throw Error('Could not verify the receipt. Please retry.');
  return receipt;
}

async function save(meta, body) {
  const file = body instanceof Blob ? body : new Blob([body]);
  // S3 forms require at least one byte. An empty file has only its short header.
  if (!file.size) {
    const data = new Blob([JSON.stringify(meta) + '\n'], {type:'application/octet-stream'});
    const res = await request('/add-photos/api', {method:'POST', body:data});
    const receipt = await res.json();
    if (receipt.id !== meta.id || receipt.state !== 'saved') throw Error('Please retry.');
    return;
  }
  const hash = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
  const sha = Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2, '0')).join('');
  const info = {...meta, size: file.size, sha};
  const start = await reservation('keepsake-start', info);
  if (start.state === 'saved') return;
  const {slot, form} = start;
  if (start.state !== 'sending' || !/^[0-9a-f]{32}$/.test(slot) ||
      form?.url !== 'https://efj-originals-east-1.s3.us-east-1.amazonaws.com/' ||
      form.fields?.key !== 'photos-incoming/' + slot) {
    throw Error('Could not verify the upload location. Please retry.');
  }
  const data = new FormData();
  for (const [key, value] of Object.entries(form.fields)) data.append(key, value);
  data.append('file', file, 'original');
  const uploaded = await fetch(form.url, {
    method:'POST', body:data, credentials:'omit', redirect:'error',
    referrerPolicy:'no-referrer', signal:AbortSignal.timeout(600000),
  });
  if (!uploaded.ok) throw Error('Storage rejected the upload (' + uploaded.status + '). Please retry.');
  const receipt = await reservation('keepsake-finish', {...info, slot});
  if (receipt.state !== 'saved') throw Error('Could not verify the save. Please retry.');
}

function updateCount() {
  $('upload').hidden = !pending.length;
  $('upload').textContent = pending.length === 1 ? 'Upload file' : 'Upload ' + pending.length + ' files';
}
function remove(item) {
  item.li.remove();
  pending.splice(pending.indexOf(item), 1);
  updateCount();
}
function choose(files) {
  if (busy) return;
  let oversized = 0;
  for (const file of files) {
    if (file.size > 50 * 1024 * 1024) { oversized++; continue; }
    const item = {file, li:node('li'), id:id(), input:node('input')};
    const row = node('div', '', 'file-row');
    const cancel = node('button', 'Remove');
    cancel.type = 'button';
    cancel.onclick = () => remove(item);
    row.append(node('span', file.name + ' · ' + sizeText(file.size)), cancel);
    const label = node('label', 'Title');
    label.htmlFor = item.input.id = 'title-' + item.id;
    item.input.maxLength = 160;
    item.input.required = true;
    item.input.value = [...file.name].slice(0, 160).join('');
    const notesLabel = node('label', 'Notes (optional)');
    item.notes = node('textarea');
    notesLabel.htmlFor = item.notes.id = 'notes-' + item.id;
    item.notes.rows = 2;
    item.notes.maxLength = 500;
    item.notes.placeholder = 'Shown in the family collection';
    item.input.oninput = item.notes.oninput = () => { item.id = id(); };
    item.li.append(row, label, item.input, notesLabel, item.notes);
    $('pending').append(item.li);
    pending.push(item);
  }
  updateCount();
  notice(oversized ? 'Files over 50 MB were left out. Choose smaller files.' : '', !!oversized);
}
$('pick').onchange = () => { choose($('pick').files); $('pick').value = ''; };
$('drop').ondragover = event => { event.preventDefault(); $('drop').classList.add('over'); };
$('drop').ondragleave = () => $('drop').classList.remove('over');
$('drop').ondrop = event => {
  event.preventDefault();
  $('drop').classList.remove('over');
  choose(event.dataTransfer.files);
};
$('file-form').onsubmit = async event => {
  event.preventDefault();
  if (busy || !pending.length) return;
  const blank = pending.find(item => !item.input.value.trim());
  if (blank) { blank.input.focus(); notice('Give each keepsake a title.', true); return; }
  saving(true);
  const count = pending.length;
  let saved;
  try {
    while (pending.length) {
      const item = pending[0];
      notice('Uploading ' + (count - pending.length + 1) + ' of ' + count + '…');
      await save({
        id:item.id, title:item.input.value.trim(), notes:item.notes.value.trim(),
        filename:item.file.name, kind:'file',
      }, item.file);
      saved = item.id;
      remove(item);
    }
    notice(count === 1 ? 'Saved to Keepsakes.' : count + ' files saved to Keepsakes.');
  } catch (err) {
    notice('Upload stopped. Unsaved files are still selected. ' + err.message, true);
  } finally {
    saving(false);
    if (saved) refresh(saved);
  }
};
$('letter-form').oninput = () => { letterId = id(); };
$('letter-form').onsubmit = async event => {
  event.preventDefault();
  if (busy) return;
  const title = $('title').value.trim(), text = $('letter').value;
  if (!title || !text.trim()) { notice('Give the letter a title and a message.', true); return; }
  saving(true);
  notice('Saving letter…');
  try {
    const filename = title.replace(/[\\/]/g, '-') + '.txt';
    await save({id:letterId, kind:'letter', title, filename, notes:$('letter-notes').value.trim()}, text);
    $('letter-form').reset();
    notice('Letter saved to Keepsakes.');
    refresh(letterId);
    letterId = id();
  } catch (err) {
    notice('Your letter is still here. ' + err.message, true);
  } finally { saving(false); }
};
window.addEventListener('beforeunload', event => {
  if (editors.size || pending.length || $('title').value || $('letter').value || $('letter-notes').value) {
    event.preventDefault();
    event.returnValue = true;
  }
});

const editors = new Map();

function notesEditor(item, details, summary) {
  const panel = node('div', '', 'note-editor');
  const edit = node('button', '', 'edit-notes');
  let note;
  function display(notes, version) {
    item.notes = notes;
    item.version = version;
    details.noteVersion = version;
    edit.textContent = notes ? 'Edit notes' : 'Add notes';
    if (note) note.remove();
    if (notes) {
      note = node('span', notes, 'notes');
      summary.append(note);
    }
  }
  display(item.notes || '', item.version || 0);
  panel.append(edit);
  edit.onclick = () => {
    const form = node('form');
    const label = node('label', 'Notes');
    const input = node('textarea');
    label.htmlFor = input.id = 'edit-notes-' + item.id;
    input.rows = 3;
    input.maxLength = 500;
    input.value = item.notes;
    const status = node('p', '', 'error');
    status.setAttribute('role', 'alert');
    const saveButton = node('button', 'Save notes', 'save');
    const cancel = node('button', 'Cancel');
    cancel.type = 'button';
    function close() {
      editors.delete(item.id);
      form.remove();
      edit.hidden = false;
      edit.focus();
    }
    cancel.onclick = close;
    form.onsubmit = async event => {
      event.preventDefault();
      if (saveButton.disabled) return;
      input.disabled = saveButton.disabled = cancel.disabled = true;
      status.textContent = '';
      try {
        const result = await reservation('keepsake-notes', {
          id:item.id, version:item.version, notes:input.value.trim(),
        });
        if (!['saved', 'changed'].includes(result.state) || typeof result.notes !== 'string' ||
            !Number.isInteger(result.version)) throw Error('Could not verify the save. Please retry.');
        display(result.notes, result.version);
        if (result.state === 'changed') {
          status.textContent = 'Someone else changed these notes. The latest version is shown above. Replace it with your draft or cancel to keep their changes.';
          saveButton.textContent = 'Replace notes';
          return;
        }
        close();
      } catch (err) {
        status.textContent = 'Your draft is still here. ' + err.message;
      } finally {
        input.disabled = saveButton.disabled = cancel.disabled = false;
      }
    };
    form.append(label, input, status, saveButton, cancel);
    editors.set(item.id, details);
    edit.hidden = true;
    panel.append(form);
    input.focus();
  };
  return panel;
}

function entry(item) {
  if (editors.has(item.id)) return editors.get(item.id);
  const details = node('details');
  details.id = 'item-' + item.id;
  const summary = node('summary', item.title);
  const date = new Date(item.created * 1000).toLocaleDateString(undefined, {dateStyle:'medium'});
  const type = item.kind === 'letter' ? 'Letter' : item.preview ? 'Image' : 'File';
  summary.append(node('small', type + ' · ' + date + ' · ' + sizeText(item.size)));
  details.append(summary, notesEditor(item, details, summary));
  details.ontoggle = async () => {
    if (!details.open || details.querySelector('.detail')) return;
    const content = node('div', '', 'detail');
    const link = node('a', 'Download ' + item.filename);
    link.href = item.url || '/keepsakes/download/' + item.id;
    link.download = item.filename;
    content.append(link);
    details.append(content);
    if (item.kind === 'letter') {
      const text = node('p', 'Opening letter…', 'letter');
      content.prepend(text);
      try {
        // Publication may finish while the library is open. Follow the
        // same-origin redirect to the immutable letter in that case.
        const res = await request(item.url || '/keepsakes/read/' + item.id, {redirect:'follow'});
        if (!res.headers.get('Content-Type')?.startsWith('text/plain')) throw Error();
        text.textContent = await res.text();
      } catch {
        text.textContent = 'Couldn’t open the letter. Close it and try again.';
        details.addEventListener('toggle', () => content.remove(), {once:true});
      }
    } else if (item.preview) {
      const img = node('img');
      img.alt = item.title;
      img.src = item.url || '/keepsakes/preview/' + item.id;
      img.onerror = () => img.remove();
      content.prepend(img);
    }
  };
  return details;
}
async function refresh(selected) {
  const generation = ++refreshNumber;
  const message = $('loading');
  message.textContent = 'Loading keepsakes…';
  try {
    const response = await request('/keepsakes/items');
    const {items} = await response.json();
    if (generation !== refreshNumber) return;
    // A refresh may have started before a note save finished.
    const shown = new Map([...$('library').querySelectorAll('details')].map(d => [d.id, d]));
    const entries = items.map(item => {
      const current = shown.get('item-' + item.id);
      return current?.noteVersion > item.version ? current : entry(item);
    });
    $('library').replaceChildren(...entries);
    for (const el of entries) el.open = !!shown.get(el.id)?.open || el.id === 'item-' + selected;
    message.textContent = items.length ? '' : 'Files and letters you save will appear here.';
    if (selected && location.hash === '#item-' + selected) $('item-' + selected)?.scrollIntoView();
  } catch {
    if (generation === refreshNumber) message.textContent = 'Unable to load keepsakes. Try Refresh.';
  }
}
$('refresh').onclick = () => refresh();
refresh(/^#item-[0-9a-f]{32}$/.test(location.hash) ? location.hash.slice(6) : null);
