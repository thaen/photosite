import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

function run(template, context) {
  const html = readFileSync(new URL('../templates/' + template + '.html.tmpl', import.meta.url), 'utf8');
  runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], context);
}

test('the grid fetches only thumbnails entering the lookahead region', () => {
  const images = Array.from({length: 960}, (_, i) => ({
    dataset: {src: 'thumb-' + i}, removeAttribute() { delete this.dataset.src; }
  }));
  let intersect;
  const observed = new Set();
  class IntersectionObserver {
    constructor(callback, options) {
      intersect = callback;
      assert.match(options.rootMargin, /^[1-4]\d\dpx 0px$/);
    }
    observe(image) { observed.add(image); }
    unobserve(image) { observed.delete(image); }
  }
  run('gallery_content_template', {
    document: {querySelectorAll: () => images}, window: {IntersectionObserver}, IntersectionObserver
  });
  assert.equal(observed.size, 960);
  intersect(images.map((target, i) => ({target, isIntersecting: i >= 700 && i < 712})));
  assert.deepEqual(images.filter(i => i.src), images.slice(700, 712));
  assert.equal(observed.size, 948);
});

test('a deep link and fast swipe request originals only for the selected and settled photos', () => {
  const requests = [];
  class Image {
    dataset = {};
    set src(url) { requests.push(url); }
    removeAttribute() {}
  }
  const handlers = {};
  const slides = Array.from({length: 960}, (_, i) => ({
    id: 'lframe ' + i, dataset: {}, children: [{getAttribute: () => 'large/frame ' + i + '.jpg'}],
    get firstElementChild() { return this.children[0]; },
    replaceChildren(...nodes) { this.children = nodes; },
    append(node) { this.children.push(node); },
    querySelector(selector) {
      return this.children.find(node => node instanceof Image && (selector === 'img' || node.dataset.full));
    }
  }));
  const strip = {children: slides, clientWidth: 390, addEventListener(k, f) { handlers[k] = f; }};
  const location = {hash: '#lframe%20730'};
  const timers = new Set();
  run('swipegallery', {
    Image, location, document: {querySelector: () => strip},
    window: {addEventListener(k, f) { handlers[k] = f; }},
    history: {replaceState(_, __, hash) { location.hash = hash; }},
    setTimeout(f) { timers.add(f); return f; }, clearTimeout(f) { timers.delete(f); }
  });
  assert.equal(strip.scrollLeft, 730 * 390);
  assert.equal(requests.length, 4);
  const originals = () => requests.filter(url => url.startsWith('large/'));
  assert.deepEqual(originals(), ['large/frame 730.jpg']);
  for (const index of [731, 732, 733, 734]) {
    strip.scrollLeft = index * strip.clientWidth;
    handlers.scroll();
  }
  assert.equal(originals().length, 1);
  for (const settle of timers) settle();
  assert.deepEqual(originals(), ['large/frame 730.jpg', 'large/frame 734.jpg']);
  assert.equal(location.hash, '#lframe 734');
  assert.equal(slides.filter(slide => slide.querySelector('img')).length, 3);
  location.hash = '#lframe%20730';
  handlers.hashchange();
  assert.equal(originals().at(-1), 'large/frame 730.jpg');
});
