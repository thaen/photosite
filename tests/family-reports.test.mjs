import test from 'node:test';
import assert from 'node:assert/strict';

const reference = 'guest-' + 'a'.repeat(24);
const uuid = n => '00000000-0000-4000-8000-' + String(n).padStart(12, '0');
const response = (status, body) => ({status, json:async () => body});
const accepted = () => response(202, {id:reference});
const tick = () => new Promise(resolve => setImmediate(resolve));
let fixtureId = 0;

// Only the DOM surface used by the two production modules. No gallery files,
// browser, server, or network access.
class Element {
  children = [];
  listeners = {};
  attributes = {};
  selectors = {};
  textContent = '';
  classList = {add:name => { this.className += ' ' + name; }};
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  get childElementCount() { return this.children.length; }
  setAttribute(key, value) { this.attributes[key] = value; }
  querySelector(selector) { return this.selectors[selector] ?? null; }
  addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
  showModal() { this.open = true; }
  focus() { this.focused = true; }
  close() {
    this.open = false;
    for (const fn of this.listeners.close) fn();
  }
  remove() {}
}

const rect = {left:-12, top:30, right:288, bottom:230, width:300, height:200};
function photo(src, bounds = rect) {
  return {
    currentSrc:src, complete:true, naturalWidth:900, naturalHeight:600, loading:'lazy',
    getBoundingClientRect:() => bounds,
    closest:selector => {
      if (selector === 'a') return {getAttribute:() => './sub/../swipe.html?key=PRIVATE#stuff'};
      if (selector === '.swipeable') return {id:'lphoto_1'};
      return null;
    }
  };
}

async function fixture(t, {path = '/trips/swipe.html', mount = false, stored = [], view = '.slides'} = {}) {
  const dialog = new Element(), controls = new Element(), button = new Element();
  const form = new Element(), note = new Element(), submit = new Element(), status = new Element();
  const list = new Element(), history = new Element(), close = new Element();
  form.elements = {note};
  form.selectors = {'[role=status]':status, '[type=submit]':submit, '[data-close]':close};
  dialog.selectors = {form, '[data-history-status]':history, '[data-reports]':list};
  controls.selectors = {button};
  const body = new Element(), nav = new Element(), document = new Element();
  const location = new URL('https://photos.example' + path + '?token=PRIVATE#lphoto_1');
  const images = [photo('/trips/large/1.jpg?key=PRIVATE#token')];
  const text = [{data:'Summer trip'}];
  document.selectors[view] = new Element();
  if (view === '.gal-imgbox') {
    for (const selector of ['.gal-prev a', '.gal-next a', '.gal-home a'])
      document.selectors[selector] = new Element();
  }
  if (mount) document.selectors['[data-family-report-nav]'] = nav;
  document.body = body;
  document.createElement = tag => ({dialog, 'family-menu':controls})[tag] ?? new Element();
  const fields = [];
  document.querySelectorAll = selector => selector === 'img' ? images :
    fields.filter(field => selector.split(', ').includes(field.selector));
  document.createTreeWalker = () => {
    assert.ok(!dialog.open, 'capture precedes showModal');
    const nodes = text.map(({data, hidden, offscreen}) => ({
      data, offscreen, parentElement:{closest:selector => hidden && selector.includes('[hidden]')}
    }));
    return {nextNode:() => nodes.shift()};
  };
  document.createRange = () => ({
    selectNodeContents(node) { this.node = node; },
    getBoundingClientRect() { return this.node.offscreen ? {...rect, top:900} : rect; }
  });

  const calls = [], replies = [], writes = [];
  const storage = {
    getItem:() => JSON.stringify(stored),
    setItem(key, value) {
      stored = JSON.parse(value);
      writes.push({key, stored});
    }
  };
  const globals = {
    getComputedStyle:() => ({visibility:'visible', opacity:'1'}), Node:{TEXT_NODE:3},
    location, document, NodeFilter:{SHOW_TEXT:4}, innerWidth:360, innerHeight:640, scrollX:0, scrollY:48,
    localStorage:storage, navigator:{userAgent:'Fixture', language:'en', onLine:true},
    fetch:async (url, options) => {
      const body = JSON.parse(options.body);
      calls.push({url, options, body});
      return replies.shift() ?? (body.receipts ? response(200, {reports:[]}) : accepted());
    }
  };
  for (const [key, value] of Object.entries(globals)) {
    const original = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, {configurable:true, value});
    t.after(() => original ? Object.defineProperty(globalThis, key, original) : delete globalThis[key]);
  }
  await import('../content/static/family-reports/photosite-report.js?fixture=' + ++fixtureId);
  assert.ok((mount ? nav : body).children.includes(controls));
  assert.match(controls.innerHTML, /href="https:\/\/tabby\.troubles-roll-by\.net\/"/);
  assert.equal(controls.attributes.app, 'photos');
  assert.equal('keep-page' in controls.attributes, /^\/(add-photos|keepsakes)\//.test(path));
  assert.match(controls.innerHTML, /Report bug/);
  t.after(() => { if (dialog.open) dialog.close(); });
  return {
    open:button.onclick, close:close.onclick, send:() => form.onsubmit({preventDefault(){}}),
    dialog, note, submit, status, list, history, calls, replies, writes, storage, text, images, fields
  };
}

test('captures visible swipe context before opening and posts only the normalized snapshot', async t => {
  const f = await fixture(t);
  f.images.push(photo('data:image/png;base64,PRIVATE'), photo('blob:https://photos.example/PRIVATE'),
    photo('https://other.example/PRIVATE'), photo('/activate/PRIVATE'), photo('/%61ctivate/PRIVATE'),
    photo('/trips/PRIVATE.jpg', {...rect, top:900, bottom:1100}));
  f.images[0].complete = false;
  f.text.push({data:'PRIVATE', hidden:true}, {data:'PRIVATE', offscreen:true},
    {data:'Token: PRIVATE'}, {data:'https://photos.example/activate/PRIVATE'},
    {data:'image.jpg?key=PRIVATE'}, {data:'Cookie: PRIVATE'});
  f.open();
  assert.ok(f.dialog.open && f.note.focused);
  assert.equal(f.dialog.attributes['aria-labelledby'], 'bug-report-title');
  assert.match(f.dialog.innerHTML, /automatic repair/);
  assert.match(f.dialog.innerHTML, /snapshot of your screen/);
  f.text[0].data = 'Changed';
  f.images[0].complete = true;
  f.note.value = '  Stuck on first photo  ';
  await f.send();
  await tick();
  assert.equal(f.calls.length, 2);
  for (const {url, options} of f.calls) {
    assert.equal(url, '/games/api/bug-reports');
    assert.equal(options.method, 'POST');
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.redirect, 'error');
    assert.equal(options.referrerPolicy, 'no-referrer');
    assert.deepEqual(options.headers, {'Content-Type':'application/json'});
    assert.doesNotMatch(options.body, /PRIVATE|Changed|\?|data:image|blob:/);
  }
  const {id, note, context} = f.calls[0].body;
  assert.match(id, /^[\da-f-]{36}$/);
  assert.equal(note, 'Stuck on first photo');
  assert.equal(context.game, 'photos');
  assert.equal(context.title, 'Photos');
  assert.equal(context.path, '/trips/swipe.html');
  assert.equal(context.screenText, 'Summer trip');
  assert.deepEqual(context.browser.viewport, {width:360, height:640});
  assert.equal(context.browser.userAgent, 'Fixture');
  assert.equal(context.details.gallery, 'trips');
  assert.equal(context.details.screen, 'swipe');
  assert.equal(context.details.anchor, 'lphoto_1');
  assert.equal(context.details.scroll.y, 48);
  assert.equal(context.details.visiblePhotos.length, 6);
  assert.deepEqual(context.details.visiblePhotos[0], {
    path:'/trips/large/1.jpg', link:'/trips/swipe.html', id:'lphoto_1',
    loading:'lazy', complete:false, loaded:false,
    naturalSize:{width:900, height:600}, displaySize:{width:300, height:200}, position:{x:-12, y:30}
  });
  assert.deepEqual(f.writes.map(write => write.stored), [[id]]);
  assert.deepEqual(f.calls[1].body, {receipts:[id]});
  assert.ok(f.status.textContent.includes(reference));
  assert.ok(!f.status.textContent.includes(id));
});

test('lost or malformed acknowledgments preserve the exact draft across close and retry', async t => {
  const f = await fixture(t);
  f.open();
  f.note.value = 'Broken';
  f.close();
  f.open();
  assert.equal(f.note.value, 'Broken');
  f.replies.push(response(200, {id:reference}), response(202, {id:uuid(1)}),
    response(202, {id:reference + '0'}), {status:202, json:async () => { throw Error('lost'); }});
  for (let i = 0; i < 4; i++) {
    await f.send();
    assert.equal(f.writes.length, 0);
    assert.equal(f.submit.disabled, false);
    assert.equal(f.note.readOnly, true);
    assert.equal(f.note.value, 'Broken');
    f.close();
    f.open();
  }
  await f.send();
  assert.equal(new Set(f.calls.slice(0, 5).map(call => call.options.body)).size, 1);
  assert.equal(f.writes.length, 1);
  f.close();
  f.open();
  assert.equal(f.note.value, '');
  assert.equal(f.note.readOnly, false);
});

test('history is automatic, bounded, validated and independent of sending', async t => {
  const ids = Array.from({length:22}, (_, i) => uuid(i));
  const f = await fixture(t, {stored:[ids[0], ids[0], 'bad', ...ids]});
  let finish;
  f.replies.push(new Promise(resolve => { finish = resolve; }));
  f.open();
  assert.deepEqual(f.calls[0].body, {receipts:ids.slice(0,20)});
  f.note.value = 'New issue';
  const reports = ['queued','running','fixed','needs_attention','failed'].map((status, i) => ({
    status, id:'guest-' + String(i).repeat(24), updated:'2026-03-01T00:00:00Z', note:uuid(i)
  }));
  f.replies.push(accepted(), response(200, {reports}));
  await f.send();
  finish(response(500, {}));
  await tick();
  assert.deepEqual(f.writes[0].stored, [f.calls[1].body.id, ...ids.slice(0,19)]);
  assert.deepEqual(f.calls[2].body, {receipts:f.writes[0].stored});
  assert.equal(f.history.textContent, '');
  assert.deepEqual(f.list.children.map(row => row.children[0].textContent),
    ['Queued', 'Repair in progress', 'Fixed', 'Needs attention', 'Repair failed']);
  assert.ok(!JSON.stringify(f.list).includes(uuid(0)));
  f.close();
  f.replies.push(response(200, {reports:[{...reports[0], id:uuid(0)}]}));
  f.open();
  await tick();
  assert.match(f.history.textContent, /unavailable/);
  assert.ok(!JSON.stringify(f.list).includes(uuid(0)));
});

function field(selector, data, properties = {}) {
  return {
    selector, childNodes:[{nodeType:3, data}],
    matches:query => selector === query || selector.endsWith(' ' + query),
    closest:query => query.includes('[hidden]') && properties.hidden,
    getBoundingClientRect:() => rect,
    ...properties
  };
}

test('Add photos freezes visible upload labels, errors and progress without reading private state', async t => {
  const f = await fixture(t, {mount:true, path:'/add-photos/', view:'main', stored:[uuid(1)]});
  const album = field('select#album', 'PRIVATE', {selectedOptions:[{label:'Lake trip', value:'PRIVATE'}]});
  const progress = field('#items .detail progress', '', {position:0.42});
  const name = field('#items .detail strong', 'Sunset.jpg');
  f.fields.push(album, field('#new', '+ New album'), field('#notice', 'Choose a smaller file'),
    field('#choose', 'Choose photos'), field('#status', 'Reconnecting…'), field('#count', '2 photos'),
    name, field('#items .detail span', 'Uploading · 42%'), progress,
    field('#items .detail strong', 'Tree.heic'), field('#items .detail span', 'Upload interrupted'),
    field('#items .detail progress', '', {position:0.25}),
    field('#items li > button', 'Retry'), field('#send', 'Upload 1 photo'),
    field('#history .detail strong', 'Winter · Jan 3, 9:00 AM'), field('#history .detail span', 'Published'),
    field('#create input#title', '', {hidden:true, get value() { return 'PRIVATE'; }}),
    field('#clear', 'PRIVATE', {getBoundingClientRect:() => ({...rect, top:800})}),
    field('#files', 'PRIVATE'), field('#items .preview', 'PRIVATE'),
    field('#items .detail strong', 'PRIVATE.jpg', {
      closest:query => query.includes('[data-share-name]')
    }),
    ...['blob:PRIVATE', 'data:image/png;base64,PRIVATE', 'photo.jpg#PRIVATE', '/a?key=PRIVATE',
      'Bearer PRIVATE', 'transfer PRIVATE', 'receipt PRIVATE', 'token: PRIVATE', 'a'.repeat(32)]
      .map(value => field('#items .detail strong', value)));
  let reads = 0;
  f.storage.getItem = key => { assert.equal(key, 'photos.bugReportReceipts'); reads++; return '[]'; };
  f.open();
  assert.match(f.dialog.innerHTML, /draft title, filenames/);
  assert.equal(reads, 1);
  assert.equal(f.calls.length, 0);
  album.selectedOptions[0].label = 'Changed';
  name.childNodes[0].data = 'Changed';
  progress.position = 1;
  f.note.value = 'Stuck';
  await f.send();
  const {context} = f.calls[0].body;
  assert.equal(context.details.screen, 'add photos');
  assert.equal(context.path, '/add-photos/');
  assert.equal(context.screenText, [
    'Lake trip', '+ New album', 'Choose a smaller file', 'Choose photos', 'Reconnecting…',
    '2 photos', 'Sunset.jpg', 'Uploading · 42%', 'Tree.heic', 'Upload interrupted', '25%',
    'Retry', 'Upload 1 photo', 'Winter · Jan 3, 9:00 AM', 'Published'
  ].join('\n'));
  assert.doesNotMatch(f.calls[0].options.body, /PRIVATE|Changed|visiblePhotos/);
});

test('reopening Add photos refreshes only receipt IDs before submitting a new report', async t => {
  const f = await fixture(t, {mount:true, path:'/add-photos/', view:'main', stored:[uuid(1)]});
  f.fields.push(field('#create input#title', '', {type:'text', value:'Unsubmitted album'}));
  f.open();
  f.note.value = 'Unsubmitted draft';
  f.close();
  f.open();
  assert.deepEqual(f.calls.map(request => request.body), [{receipts:[uuid(1)]}, {receipts:[uuid(1)]}]);
  assert.equal(f.writes.length, 0);
  assert.equal(f.note.value, 'Unsubmitted draft');
});

test('blocked storage still allows a visible draft album and excludes unrelated fields', async t => {
  const f = await fixture(t, {mount:true, path:'/add-photos/', view:'main'});
  f.storage.getItem = () => { throw Error('blocked'); };
  f.text.push({data:'private upload title'});
  f.fields.push(field('select#album', '', {hidden:true}),
    field('#create input#title', '', {type:'text', value:'Winter break'}),
    field('#notice', 'Use a shorter name'), field('#status', 'x '.repeat(2500)));
  f.open();
  f.note.value = 'No progress';
  await f.send();
  assert.equal(f.calls.length, 1);
  const {screenText} = f.calls[0].body.context;
  assert.ok(screenText.startsWith('Winter break\nUse a shorter name\n'));
  assert.equal(screenText.length, 4000);
  assert.doesNotMatch(f.calls[0].options.body, /private upload title|visiblePhotos/);
  assert.ok(f.status.textContent.includes(reference));
  assert.equal(f.writes.length, 0);
});

test('a send can finish while closed and still show its reference on return', async t => {
  const f = await fixture(t);
  let finish;
  f.replies.push(new Promise(resolve => { finish = resolve; }));
  f.open();
  f.note.value = 'Missing thumbnail';
  const sending = f.send();
  await f.send();
  f.close();
  assert.equal(f.calls.length, 1);
  assert.equal(f.writes.length, 0);
  finish(accepted());
  await sending;
  f.open();
  assert.ok(f.status.textContent.includes(reference));
  assert.equal(f.submit.hidden, true);
  assert.equal(f.writes.length, 1);
});

for (const [view, path, screen] of [
  ['.photostream', '/', 'home'],
  ['.gal-imgbox', '/trips/first.html', 'photo'],
  ['.gallery', '/trips/', 'gallery'],
  ['.music', '/music.html', 'music']
]) {
  test('report controls and screen context on ' + screen, async t => {
    const f = await fixture(t, {view, path});
    if (screen === 'photo') {
      const labels = ['.gal-prev a', '.gal-next a', '.gal-home a']
        .map(selector => document.querySelector(selector).attributes['aria-label']);
      assert.deepEqual(labels, ['Previous photo', 'Next photo', 'Back to gallery']);
    }
    f.open();
    f.note.value = 'Layout issue';
    await f.send();
    const {context} = f.calls[0].body;
    assert.equal(context.path, path);
    assert.equal(context.details.screen, screen);
  });
}

test('activation paths suppress page details and bad stored data is replaced on success', async t => {
  const f = await fixture(t, {path:'/activate/PRIVATE'});
  f.storage.getItem = () => 'invalid JSON';
  f.open();
  f.note.value = 'Cannot continue';
  await f.send();
  assert.doesNotMatch(f.calls[0].options.body, /activate|PRIVATE|Summer trip|visiblePhotos/);
  assert.deepEqual(f.writes[0].stored, [f.calls[0].body.id]);
});

test('unexpected history responses stay out of the dialog and do not block filing', async t => {
  const f = await fixture(t, {stored:[uuid(7)]});
  const report = {id:reference, status:'fixed', updated:'2026-10-02T12:00:00Z'};
  for (const reply of [
    response(202, {reports:[report]}),
    response(200, {reports:[{...report, status:uuid(7)}]}),
    response(200, {reports:[{...report, updated:'yesterday'}]})
  ]) {
    f.replies.push(reply);
    f.open();
    await tick();
    assert.match(f.history.textContent, /unavailable/);
    assert.equal(f.list.childElementCount, 0);
    assert.ok(!f.submit.disabled);
    f.close();
  }
  f.storage.setItem = () => { throw Error('quota exceeded'); };
  f.open();
  f.note.value = 'Photo missing';
  await f.send();
  assert.ok(f.status.textContent.includes(reference));
  assert.match(f.status.textContent, /couldn’t save/);
});

test('Keepsakes reports omit letters, file names and previews', async t => {
  const f = await fixture(t, {mount:true, path:'/keepsakes/', view:'#letter-form'});
  f.text.push({data:'PRIVATE letter text'}, {data:'PRIVATE.doc'});
  f.images.push(photo('/keepsakes/preview/PRIVATE'));
  f.open();
  f.note.value = 'Saving a letter stalled';
  await f.send();
  await tick();
  assert.equal(f.calls[0].body.context.details.screen, 'keepsakes');
  assert.equal(f.calls[0].body.context.details.composer, 'letter');
  assert.doesNotMatch(f.calls[0].options.body, /PRIVATE|visiblePhotos/);
});
