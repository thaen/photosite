import './family-menu.js';
import {registerBugReporter} from './bug-report.js';

// Keep gallery paths, never URL credentials, query parameters or arbitrary fragments.
const sensitive = /activat(?:e|ion)|sign[-_]?in|login|auth(?:orization)?\b|bearer|cookie|token|secret|password|session|receipt|api[-_]?key|signature|[a-z0-9_-]{32,}|\beyJ[\w-]+\./i;

function safeText(text) {
  return !sensitive.test(text) && !/(?:https?:|\/\/|data:|blob:|[=%]|\?\S)/i.test(text);
}

function localPath(value) {
  if (!value) return null;
  try {
    const url = new URL(value, location.href);
    if (!/^https?:$/.test(url.protocol) || url.origin !== location.origin ||
        url.username || url.password || url.pathname.length > 512) return null;
    const decoded = decodeURIComponent(url.pathname);
    if (sensitive.test(decoded) || /[?#%=&;\\\x00-\x1f]/.test(decoded)) return null;
    return url.pathname;
  } catch {
    return null;
  }
}

function inView(rect) {
  return rect.right > 0 && rect.bottom > 0 && rect.left < innerWidth && rect.top < innerHeight;
}

const excluded = '[data-private], script, style, noscript, template, dialog, form, [contenteditable], [hidden], [aria-hidden="true"], .family-report-controls';

function visible(element, exclusions = excluded + ', input, textarea, select') {
  if (element.closest(exclusions)) return false;
  if (element.checkVisibility) return element.checkVisibility({opacityProperty:true, visibilityProperty:true});
  const style = getComputedStyle(element);
  return style.visibility === 'visible' && style.opacity !== '0';
}

// Only the uploader's displayed labels and states. Never walk previews, links,
// file pickers or the list of unselected albums.
const uploadExcluded = excluded + ', [data-share-name], input:not(#title), textarea, select:not(#album)';
const uploadPrivate = /[#?\\]|\w+:\/|transfer|csrf|credential|base64|basic |key:|auth[-_ ]|[a-f0-9]{24,}/i;

function uploadText() {
  const fields = document.querySelectorAll([
    'main h1', '.album-row label', 'select#album', '#create input#title',
    '#new', '#notice', '#choose', '#drop small', '#drop .desktop', '#status',
    '#count', '#clear', '#send', '#recent h2', '#dismiss',
    '#items .detail strong', '#history .detail strong',
    '#items .detail span', '#history .detail span', '#items .detail progress',
    '#items li > button', '#items li > a', '#history li > a'
  ].join(', '));
  const lines = [];
  let size = 0;
  for (const field of fields) {
    if (size >= 4000) break;
    if (!visible(field, uploadExcluded)) continue;
    const rect = field.getBoundingClientRect();
    if (!rect.width || !rect.height || !inView(rect)) continue;
    let text;
    if (field.matches('select#album')) {
      text = field.selectedOptions[0]?.label;
    } else if (field.matches('#create input#title')) {
      if (field.type !== 'text') continue;
      text = field.value;
    } else if (field.matches('progress')) {
      if (field.position < 0) continue;
      text = Math.round(field.position * 100) + '%';
      if (lines.at(-1) === 'Uploading · ' + text) continue;
    } else {
      // These labels are direct text, sometimes alongside an icon.
      text = Array.from(field.childNodes).filter(node => node.nodeType === Node.TEXT_NODE)
        .map(node => node.data).join('');
    }
    const line = text?.trim().replace(/\s+/g, ' ');
    if (!line || uploadPrivate.test(line)) continue;
    // Preserve the uploader's percentage while retaining the encoded-URL filter.
    if (!safeText(line) && !/^(?:Uploading · )?(?:100|\d{1,2})%$/.test(line)) continue;
    lines.push(line);
    size += line.length + 1;
  }
  return lines.join('\n').slice(0, 4000);
}

function screenText() {
  // Read rendered text nodes only. innerText can include field contents and
  // off-screen galleries. Omit sensitive lines rather than guessing token lengths.
  const nodes = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  const lines = [];
  let size = 0;
  for (let node = nodes.nextNode(); node && size < 4000; node = nodes.nextNode()) {
    const line = node.data.trim().replace(/\s+/g, ' ');
    if (!line || !safeText(line) || !visible(node.parentElement)) continue;
    const link = node.parentElement.closest('a')?.getAttribute('href');
    if (link && !localPath(link)) continue;
    range.selectNodeContents(node);
    const rect = range.getBoundingClientRect();
    if (!rect.width || !rect.height || !inView(rect)) continue;
    lines.push(line);
    size += line.length + 1;
  }
  return lines.join('\n').slice(0, 4000);
}

function currentScreen() {
  if (location.pathname.startsWith('/keepsakes/')) return 'keepsakes';
  if (location.pathname.startsWith('/add-photos/')) return 'add photos';
  if (document.querySelector('.slides')) return 'swipe';
  if (document.querySelector('.gal-imgbox')) return 'photo';
  if (document.querySelector('.photostream')) return 'home';
  if (document.querySelector('.music')) return 'music';
  if (document.querySelector('.gallery')) return 'gallery';
  return 'photos';
}

function imageDetails(image, rect) {
  const id = image.closest('.swipeable')?.id;
  return {
    path:localPath(image.currentSrc || image.getAttribute('src')),
    link:localPath(image.closest('a')?.getAttribute('href')),
    id:id && /^l[\w.-]{1,100}$/.test(id) && !sensitive.test(id) ? id : undefined,
    loading:image.loading || 'auto',
    complete:image.complete,
    loaded:image.complete && image.naturalWidth > 0,
    naturalSize:{width:image.naturalWidth, height:image.naturalHeight},
    displaySize:{width:Math.round(rect.width), height:Math.round(rect.height)},
    position:{x:Math.round(rect.left), y:Math.round(rect.top)}
  };
}

function snapshot() {
  const screen = currentScreen();
  const path = localPath(location.pathname);
  const context = {
    game:'photos', title:'Photos', path:path || '/',
    capturedAt:new Date().toISOString(),
    browser:{
      userAgent:safeText(navigator.userAgent) ? navigator.userAgent.slice(0, 512) : undefined,
      language:navigator.language, online:navigator.onLine,
      viewport:{width:innerWidth, height:innerHeight}
    },
    details:{screen, scroll:{x:scrollX, y:scrollY}}
  };
  if (!path) return context;
  if (screen === 'keepsakes') {
    // Include operational state, never letter text, file names or file contents.
    context.details.composer = document.querySelector('#letter-form')?.hidden ? 'files' : 'letter';
    context.details.pending = document.querySelectorAll('#pending li').length;
    context.screenText = document.querySelector('#status')?.textContent || 'Keepsakes';
    return context;
  }
  if (screen === 'add photos') {
    context.screenText = uploadText();
    return context;
  }

  const images = document.querySelectorAll('img');
  const slides = document.querySelector('.slides');
  if (slides) context.details.slideScroll = {x:slides.scrollLeft, y:slides.scrollTop};
  const visibleImages = [];
  for (const image of images) {
    const rect = image.getBoundingClientRect();
    if (!inView(rect) || !visible(image)) continue;
    const width = Math.min(innerWidth, rect.right) - Math.max(0, rect.left);
    const height = Math.min(innerHeight, rect.bottom) - Math.max(0, rect.top);
    visibleImages.push({image, rect, area:width * height});
  }
  const visiblePhotos = visibleImages.sort((a,b) => b.area - a.area).slice(0,16)
    .map(({image, rect}) => imageDetails(image, rect));
  context.screenText = screenText();
  Object.assign(context.details, {
    gallery:screen === 'home' ? 'home' : path.split('/')[1] || 'home',
    imageCount:images.length, visiblePhotos,
    anchor:visiblePhotos.find(photo => photo.id && '#' + photo.id === location.hash)?.id
  });
  return context;
}

// Published single-photo pages use <, > and H as the link text.
document.querySelector('.gal-prev a')?.setAttribute('aria-label', 'Previous photo');
document.querySelector('.gal-next a')?.setAttribute('aria-label', 'Next photo');
document.querySelector('.gal-home a')?.setAttribute('aria-label', 'Back to gallery');
registerBugReporter(snapshot);

// Older generated pages already load this module. Give each one the same
// app identity without regenerating the family's individual photo pages.
if (document.head) {
  if (!document.querySelector('link[rel=manifest]')) {
    const link = document.createElement('link');
    link.rel = 'manifest';
    link.crossOrigin = 'use-credentials';
    link.href = '/add-photos/manifest.webmanifest';
    document.head.append(link);
  }
  if ('serviceWorker' in navigator && !location.pathname.startsWith('/add-photos/')) {
    navigator.serviceWorker.register('/family-sw.js', {scope:'/'}).catch(() => {});
  }
  const recent = document.querySelector('#recent-keepsakes');
  if (recent) {
    fetch('/keepsakes/items', {mode:'same-origin', cache:'no-store', redirect:'error'})
      .then(response => response.ok ? response.json() : {items:[]})
      .then(({items}) => {
        for (const item of items.slice(0, 4)) {
          const link = document.createElement('a');
          link.href = '/keepsakes/#item-' + item.id;
          link.textContent = item.title;
          recent.append(link);
        }
      }).catch(() => {}); // The static link to the full library remains available.
  }
}
