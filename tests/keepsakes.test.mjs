import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {webcrypto} from 'node:crypto';

const source = readFileSync(new URL('../uploader/web/keepsakes.js', import.meta.url), 'utf8');

function screen(post, items = []) {
  const elements = new Map();
  function element(tagName) {
    return {
      tagName,
      value: '', children: [], classList: {toggle() {}},
      append(...children) { this.children.push(...children); },
      remove() { this.removed = true; },
      focus() {}, setAttribute() {},
      replaceChildren(...children) { this.children = children; },
      querySelectorAll() { return []; },
    };
  }
  function get(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  }
  const fetch = async (url, options) => {
    if (url === '/keepsakes/items') return Response.json({items});
    return post(url, options);
  };
  vm.runInNewContext(source, {
    crypto: webcrypto, window: {addEventListener() {}}, location: {hash: ''},
    document: {getElementById: get, createElement: element},
    fetch, Blob, FormData, AbortSignal, TextEncoder, URL, Uint8Array,
  });
  const pdf = new Blob(['%PDF-1.4\n', new Uint8Array(75985), '%%EOF\n'], {type:'application/pdf'});
  pdf.name = 'Family letter copy.pdf';
  get('pick').files = [pdf];
  get('pick').onchange();
  return {get, pdf, upload: () => get('file-form').onsubmit({preventDefault() {}})};
}

test('a gateway rejection explains the error and keeps the file and edited title', async () => {
  const {get, upload} = screen(() => new Response('<html>Request blocked</html>', {
    status: 403, headers: {'Content-Type': 'text/html'},
  }));
  const row = get('pending').children[0];
  const title = row.children.find(el => el.tagName === 'input');
  title.value = 'Family letter';
  title.oninput();
  await upload();
  assert.match(get('status').textContent, /Unsaved files are still selected.*403/);
  assert.equal(get('upload').hidden, false);
  assert.ok(!row.removed);
  assert.equal(title.value, 'Family letter');
});

test('76 KB PDF uses private storage, survives lost confirmation and keeps the same receipt', async () => {
  const slot = 'b'.repeat(32);
  const bucket = 'https://efj-originals-east-1.s3.us-east-1.amazonaws.com/';
  const form = {url: bucket, fields: {key: 'photos-incoming/' + slot}};
  const posts = [];
  let stored, confirmed;
  const {get, pdf, upload} = screen(async (url, options) => {
    if (url === bucket) {
      assert.equal(options.credentials, 'omit');
      assert.equal(options.body.get('key'), form.fields.key);
      assert.ok(!stored);
      stored = options.body.get('file');
      return new Response(null, {status:204});
    }
    assert.equal(url, '/add-photos/api');
    assert.equal(options.headers['Content-Type'], 'application/json');
    assert.ok(options.body.length < 4096);
    const meta = JSON.parse(options.body);
    posts.push(meta);
    if (meta.op === 'keepsake-start') {
      return Response.json(confirmed ? {id:meta.id, state:'saved'} : {id:meta.id, state:'sending', slot, form});
    }
    assert.equal(meta.op, 'keepsake-finish');
    assert.equal(meta.slot, slot);
    confirmed = true;
    throw Error('Lost response');
  });
  const notes = get('pending').children[0].children.find(el => el.tagName === 'textarea');
  notes.value = '  Two pages\nfrom summer  ';
  notes.oninput();
  await upload();
  assert.match(get('status').textContent, /still selected/);
  assert.equal(notes.value, '  Two pages\nfrom summer  ');
  await upload();
  assert.equal(get('status').textContent, 'Saved to Keepsakes.');
  assert.equal(get('upload').hidden, true);
  assert.equal(posts.length, 3);
  assert.ok(posts.every(p => p.notes === 'Two pages\nfrom summer'));
  assert.equal(new Set(posts.map(p => p.id)).size, 1);
  assert.equal(posts[0].filename, pdf.name);
  assert.equal(posts[0].size, 76000);
  assert.equal(stored.name, 'original');
  assert.deepEqual(await stored.arrayBuffer(), await pdf.arrayBuffer());
  assert.equal(posts[0].sha, Buffer.from(await webcrypto.subtle.digest('SHA-256', await pdf.arrayBuffer())).toString('hex'));
});

test('notes are visible as plain text in closed summaries and absent when blank', async () => {
  const notes = '<b>From camp</b>\nSummer ♥';
  const {get} = screen(null, [
    {id:'1', title:'Letter', kind:'letter', notes, created:1, size:5},
    {id:'2', title:'File', kind:'file', notes:'', created:2, size:6},
    {id:'3', title:'Legacy', kind:'file', created:3, size:7},
  ]);
  await get('refresh').onclick();
  const [letter, blank, legacy] = get('library').children;
  assert.equal(letter.open, false);
  const summary = letter.children[0];
  assert.equal(summary.tagName, 'summary');
  assert.equal(summary.children[1].textContent, notes);
  assert.equal(summary.children[1].className, 'notes');
  assert.equal(blank.children[0].children.length, 1);
  assert.equal(legacy.children[0].children.length, 1);
});

test('existing notes keep the draft on failure or conflict and can be replaced or cleared', async () => {
  const item = {id:'1', title:'File', kind:'file', notes:'', version:0, created:1, size:8};
  const sent = [];
  const {get} = screen((url, options) => {
    assert.equal(url, '/add-photos/api');
    const data = JSON.parse(options.body);
    sent.push(data);
    if (sent.length === 1) return Response.json({}, {status:503});
    if (sent.length === 2) return Response.json({id:'1', state:'changed', version:1, notes:'Other edit'});
    return Response.json({id:'1', state:'saved', version:data.version + 1, notes:data.notes});
  }, [item]);
  await get('refresh').onclick();
  const [summary, panel] = get('library').children[0].children;
  const edit = panel.children[0];
  assert.equal(edit.textContent, 'Add notes');
  edit.onclick();
  const form = panel.children.at(-1);
  const [, input, message, save] = form.children;
  input.value = 'Draft';
  await get('refresh').onclick();
  assert.equal(get('library').children[0].children[1], panel);
  const submit = () => form.onsubmit({preventDefault() {}});
  await submit();
  assert.match(message.textContent, /draft/);
  assert.equal(input.value, 'Draft');
  assert.equal(input.disabled, false);
  await submit();
  assert.equal(input.value, 'Draft');
  assert.equal(save.textContent, 'Replace notes');
  assert.equal(summary.children.at(-1).textContent, 'Other edit');
  await submit();
  assert.deepEqual(sent[2], {op:'keepsake-notes', id:'1', version:1, notes:'Draft'});
  assert.equal(edit.textContent, 'Edit notes');
  assert.equal(summary.children.at(-1).textContent, 'Draft');
  edit.onclick();
  const again = panel.children.at(-1);
  assert.equal(again.children[1].value, 'Draft');
  again.children[1].value = '  ';
  await again.onsubmit({preventDefault() {}});
  assert.equal(summary.children.at(-1).removed, true);
  assert.equal(edit.textContent, 'Add notes');
  edit.onclick();
  panel.children.at(-1).children.at(-1).onclick();
  assert.equal(sent.length, 4);
  assert.equal(edit.hidden, false);
});
