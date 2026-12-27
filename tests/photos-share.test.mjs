import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import test from 'node:test';
import vm from 'node:vm';

// Exercise the real HTTP handlers in memory. No listener, database or network.
const assets = JSON.parse(execFileSync('python3', ['-B', '-c', `
import base64, io, json
from uploader.service import Handler, ROOT

def serve(path, method="GET"):
    handler = object.__new__(Handler)
    handler.path, handler.command = ROOT + path, method
    handler.wfile = io.BytesIO()
    meta = {}
    handler.send_response = lambda code: meta.update(status=code)
    handler.send_header = meta.__setitem__
    handler.end_headers = lambda: None
    getattr(handler, "do_" + method)()
    return dict(meta, body=base64.b64encode(handler.wfile.getvalue()).decode())

assets = {name: serve(name) for name in ("", "upload.js", "manifest.webmanifest",
          "icon-192.png", "icon-512.png", "sw.js")}
assert serve("share", "POST")["status"] == 403
assert serve("sw.js", "HEAD")["body"] == ""
print(json.dumps(assets))
`], {cwd:new URL('../', import.meta.url)}));
const bytes = path => Buffer.from(assets[path].body, 'base64');
const root = '/add-photos/';
const home = 'https://fixture.invalid' + root;
const manifest = JSON.parse(bytes('manifest.webmanifest'));
const target = manifest.share_target;
const jpeg = Uint8Array.of(255, 216, 255, 217);
const tick = () => new Promise(resolve => setImmediate(resolve));

test('private site-wide install assets, platform help and CSP', () => {
  for (const asset of Object.values(assets)) {
    assert.equal(asset.status, 200);
    assert.equal(asset['Cache-Control'], 'private, no-store');
  }
  const html = bytes('').toString();
  assert.match(html, /manifest.webmanifest" crossorigin="use-credentials"/);
  assert.ok(html.indexOf('src="upload.js"') < html.indexOf('photosite-report.js'));
  assert.ok(html.includes('https://troubles-roll-by.net/?photos-setup'));
  assert.match(html, /Android[\s\S]*Install/);
  assert.match(assets['']['Content-Security-Policy'], /connect-src [^;]*https:\/\/troubles-roll-by\.net /);
  assert.equal(assets['manifest.webmanifest']['Content-Type'], 'application/manifest+json');
  assert.equal(assets['sw.js']['Content-Type'], 'text/javascript');
  assert.equal(manifest.id, root);
  assert.equal(manifest.scope, '/');
  assert.deepEqual(manifest.shortcuts.map(s => s.url), [root, '/keepsakes/#add']);
  assert.equal(manifest.start_url, '/');
  assert.equal(manifest.display, 'standalone');
  assert.equal(target.method, 'POST');
  assert.equal(target.enctype, 'multipart/form-data');
  for (const mime of ['image/heic', 'image/jpeg']) assert.ok(target.params.files[0].accept.includes(mime));
  for (const size of [192, 512]) {
    const path = 'icon-' + size + '.png';
    const icon = manifest.icons.find(icon => icon.sizes === size + 'x' + size);
    assert.equal(icon.src, 'data:image/png;base64,' + bytes(path).toString('base64'));
    assert.equal(assets[path]['Content-Type'], 'image/png');
    assert.equal(bytes(path).subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
    for (const offset of [16, 20]) assert.equal(bytes(path).readUInt32BE(offset), size);
  }
});

function profile() {
  const listeners = {};
  let now = 0;
  const self = {
    location:new URL(home), addEventListener(name, callback) { listeners[name] = callback; }
  };
  // Deliberately omit fetch, caches and storage.
  vm.runInNewContext(bytes('sw.js').toString(), {
    self, URL, File, crypto, Response, Date:{now:() => now},
    setTimeout:() => 1, clearTimeout() {}
  });
  const controller = {
    postMessage(data, ports, url = home) {
      listeners.message({data, ports, source:{url, frameType:'top-level'}});
    }
  };
  async function share(body) {
    let response, lifetime;
    listeners.fetch({
      request:new Request(new URL(target.action, home), {method:target.method, body}),
      respondWith(p) { response = p; }, waitUntil(p) { lifetime = p; }
    });
    const redirect = await response;
    assert.equal(redirect.status, 303);
    const url = new URL(redirect.headers.get('Location'));
    assert.equal(url.origin + url.pathname + url.search, home);
    return {fragment:url.hash, lifetime};
  }
  function claim(fragment, url) {
    let files;
    controller.postMessage({type:'take-share', id:fragment.split('=')[1]},
      [{postMessage(list) { files = list; }}], url);
    return files;
  }
  return {controller, share, claim, advance(ms) { now += ms; }, fetch:listeners.fetch};
}

function photos() {
  const form = new FormData();
  const name = target.params.files[0].name;
  form.append(name, new File([jpeg], 'first.jpg', {type:'image/jpeg'}));
  form.append(name, new File(['fixture'], 'second.heic', {type:'image/heic'}));
  return form;
}

test('worker confines simultaneous shares to one profile, page path and claim, with expiry', async () => {
  const a = profile(), b = profile();
  for (const request of [new Request(home), new Request(home + 'api', {method:'POST'})])
    a.fetch({request, respondWith:() => assert.fail('intercepted unrelated request')});
  const first = await a.share(photos()), second = await a.share(photos());
  assert.notEqual(first.fragment, second.fragment);
  assert.equal(a.claim(first.fragment, home + 'other'), undefined);
  assert.equal(b.claim(first.fragment).length, 0);
  assert.equal(a.claim(first.fragment).length, 2);
  await first.lifetime;
  assert.equal(a.claim(first.fragment).length, 0);
  a.advance(61000);
  assert.equal(a.claim(second.fragment).length, 0);
  await second.lifetime;
  assert.equal((await a.share('invalid')).fragment, '#android=failed');
  assert.equal((await a.share(new FormData())).fragment, '#android=failed');
});

class Element {
  children = [];
  hidden = true;
  append(...nodes) {
    for (const node of nodes) node.parent = this;
    this.children.push(...nodes);
  }
  replaceWith(node) {
    node.parent = this.parent;
    node.parent.children[node.parent.children.indexOf(this)] = node;
  }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(name, value) { this[name] = value; }
}

// Only the DOM and transport surface used by the real queue.
async function page(fragment, {controller, active = true, take} = {}) {
  const location = new URL(home + fragment);
  const events = {}, elements = {}, calls = [], writes = [], registrations = [];
  const get = id => elements[id] ??= new Element();
  Object.assign(get('album'), {
    value:'photostream', options:[{value:'photostream'}, {value:'Trip'}]
  });
  const listen = (type, callback) => { events[type] = callback; };
  const window = {history:{replaceState(_state, _title, path) { location.href = new URL(path, location).href; }},
    addEventListener:listen};
  const context = {
    window, location, crypto, File, Response, AbortController, AbortSignal, Uint8Array,
    URL:{createObjectURL:() => 'blob:fixture', revokeObjectURL() {}},
    document:{getElementById:get, createElement:() => new Element(), addEventListener:listen},
    navigator:{serviceWorker:{controller, async register(path, {scope}) { registrations.push([path, scope]); }}},
    localStorage:{getItem:() => null, setItem:(key, value) => writes.push({key, value})},
    setTimeout:() => 1, clearTimeout() {},
    MessageChannel:class {
      port1 = {close() {}};
      port2 = {postMessage:data => this.port1.onmessage({data})};
    },
    async fetch(url, options) {
      calls.push({url, options});
      if (url !== root + 'api') return take();
      const {op} = JSON.parse(options.body);
      if (!active) return new Response('', {status:401});
      if (op === 'albums') return Response.json({albums:['Trip'], awake:true, limit:52428800});
      if (op === 'start' && calls.filter(c => c.options.body.includes('"start"')).length === 1)
        throw Error('fixture interruption');
      return Response.json({state:'duplicate'});
    }
  };
  vm.runInNewContext(bytes('upload.js').toString(), context);
  if (fragment.includes('=')) assert.equal(location.hash, '');
  assert.equal(calls.length, 0);
  events.DOMContentLoaded();
  await tick();
  return {get, calls, writes, registrations};
}

test('cold start waits for activation and reviews both files before explicit upload and retry', async () => {
  const worker = profile();
  const {fragment, lifetime} = await worker.share(photos());
  let done = false;
  lifetime.then(() => { done = true; });
  const inactive = await page(fragment, {controller:worker.controller, active:false});
  assert.equal(inactive.get('items').children.length, 0);
  assert.equal(done, false);
  const {get, calls, registrations} = await page(fragment, worker);
  assert.equal(done, true, get('sharing').textContent + ' ' + get('status').textContent);
  await lifetime;
  assert.deepEqual(registrations, [['/family-sw.js', '/']]);
  assert.equal(calls.length, 1);
  assert.equal(get('send').textContent, 'Upload 2 photos');
  const rows = get('items').children;
  assert.deepEqual(rows.map(row => row.children[1].children[0].textContent), ['first.jpg', 'second.heic']);
  assert.equal(rows[0].children[1].children[0]['data-share-name'], '');
  get('album').value = 'Trip';
  await get('send').onclick();
  const retry = rows.find(row => row.children.at(-1).textContent === 'Retry');
  assert.ok(retry);
  await retry.children.at(-1).onclick();
  const starts = calls.map(call => JSON.parse(call.options.body)).filter(body => body.op === 'start');
  assert.equal(starts.length, 3);
  assert.ok(starts.every(body => body.album === 'Trip'));
  assert.deepEqual(starts[2], starts[0]);
});

test('iPhone takes a single JPEG privately, keeps it for review and preserves album links', async () => {
  const id = 'aB-_'.repeat(8);
  const {get, calls, writes} = await page('#share=' + id, {
    take:() => new Response(jpeg, {headers:{'Content-Type':'image/jpeg'}})
  });
  assert.equal(calls.length, 2);
  const {url, options} = calls[1];
  assert.equal(url, 'https://troubles-roll-by.net/api/photos-share-take');
  assert.equal(options.method, 'POST');
  assert.equal(options.credentials, 'include');
  assert.equal(options.redirect, 'error');
  assert.equal(options.headers['Content-Type'], 'text/plain');
  assert.equal(options.body, id);
  assert.equal(get('send').textContent, 'Upload 1 photo');
  assert.equal(writes.length, 0);
  assert.equal((await page('#Trip')).get('album').value, 'Trip');
});

test('invalid, inactive, expired and non-JPEG shares fail privately without uploading', async () => {
  const fragment = '#share=' + 'z'.repeat(32);
  for (const [hash, options, count] of [
    [fragment + 'x', {}, 1], [fragment.replace('z', '/'), {}, 1], [fragment, {active:false}, 1],
    [fragment, {take:() => new Response('private', {status:410})}, 2],
    [fragment, {take:() => new Response(jpeg)}, 2],
    [fragment, {take:() => new Response('private', {headers:{'Content-Type':'image/jpeg'}})}, 2]
  ]) {
    const {get, calls, writes} = await page(hash, options);
    assert.equal(calls.length, count);
    assert.equal(writes.length, 0);
    assert.equal(get('items').children.length, 0);
    assert.match(get('sharing').textContent, /share again/);
    assert.doesNotMatch(get('sharing').textContent, /private|zzzz/);
  }
});
