// This script runs synchronously in the head. Keep the one-time capability
// out of history, album selection, storage and the report module.
function captureShare() {
  const fragment = location.hash;
  if (!/^#(?:share|android)=/i.test(fragment)) return;
  window.history.replaceState(null, "", location.pathname + location.search);
  return fragment;
}
document.addEventListener("DOMContentLoaded", initUploader.bind(null, captureShare()), {
  once: true,
});

const $ = (id) => document.getElementById(id);
const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const key = "photos.uploadReceipts.v1";
const labels = {
  ready: "Ready",
  checking: "Checking for duplicates…",
  sending: "Uploading",
  uploaded: "Uploaded · Waiting for processing",
  processing: "Processing",
  published: "Published",
  duplicate: "Already in this album",
  pending: "Already in the upload queue",
  invalid: "Couldn’t read this photo. Try exporting it as a JPEG.",
  failed: "Upload interrupted. Choose the file again.",
};
const finished = (state) =>
  ["published", "duplicate", "pending", "failed", "invalid"].includes(state);
const albumName = (a) =>
  a === "photostream" ? "Photostream" : a.replaceAll("_", " ");
const queue = [],
  receipts = new Map(),
  active = new Set();
let ids = [],
  busy = false,
  limit = 50 * 1024 * 1024;
try {
  ids = JSON.parse(localStorage.getItem(key) || "[]")
    .filter((id) => /^[a-f0-9]{32}$/.test(id))
    .slice(-500);
} catch {
  ids = [];
}
function persist() {
  ids = [...new Set(ids)].slice(-500);
  try {
    localStorage.setItem(key, JSON.stringify(ids));
  } catch {
    /* The open page still tracks progress. */
  }
}
async function api(op, data = {}) {
  const control = new AbortController(),
    timer = setTimeout(() => control.abort(), 20000);
  try {
    const res = await fetch("/add-photos/api", {
      method: "POST",
      credentials: "same-origin",
      redirect: "error",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ op, ...data }),
      signal: control.signal,
    });
    if (res.status === 401)
      throw Error("Open Photos again to activate this browser.");
    const json = await res.json();
    if (!res.ok) throw Error(json.error || "Try again in a moment.");
    return json;
  } finally {
    clearTimeout(timer);
  }
}
function notice(text = "") {
  $("notice").hidden = !text;
  $("notice").textContent = text;
}
function album() {
  return $("create").hidden
    ? $("album").value
    : $("title").value.trim().replace(/\s+/g, "_");
}
function button(text, action) {
  const b = el("button", text, "subtle");
  b.type = "button";
  b.onclick = action;
  return b;
}
function row(item, recent = false) {
  const signature = [item.state, item.error, item.album, item.retry].join("|");
  if (item.rendered === signature) return item.element;
  item.rendered = signature;
  const li = el("li"),
    detail = el("div", "", "detail");
  if (item.thumb?.tagName === "DIV") li.append(item.thumb);
  else if (item.preview) {
    const img = item.thumb || el("img", "", "preview");
    img.loading = "lazy";
    img.decoding = "async";
    item.thumb = img;
    img.alt = "";
    if (!img.src) img.src = item.preview;
    img.onerror = () => {
      item.thumb = el("div", "HEIC", "preview");
      img.replaceWith(item.thumb);
    };
    li.append(img);
  }
  const title = recent
    ? albumName(item.album) +
      " · " +
      new Date(item.created * 1000).toLocaleString([], {
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
      })
    : item.file.name;
  const name = el("strong", title);
  if (item.shared) name.setAttribute("data-share-name", "");
  detail.append(name);
  const state = el(
    "span",
    item.error || labels[item.state],
    item.error || ["failed", "invalid"].includes(item.state) ? "problem" : "",
  );
  detail.append(state);
  li.append(detail);
  if (item.state === "sending" && !recent) {
    const progress = el("progress");
    progress.max = 100;
    progress.value = item.percent || 0;
    progress.setAttribute("aria-label", title);
    detail.append(progress);
    item.progress = progress;
    item.label = state;
  }
  if (recent && item.state === "sending")
    state.textContent = "Waiting for the file · Select it again if interrupted";
  if (!recent && item.state === "ready")
    li.append(button("Remove", () => remove(item)));
  if (!recent && item.retry) li.append(button("Retry", () => transfer(item)));
  if (["published", "duplicate"].includes(item.state) && item.album) {
    const a = el("a", "View album");
    a.href = "/" + encodeURIComponent(item.album) + "/";
    li.append(a);
  }
  item.element = li;
  return li;
}
function remove(item) {
  if (item.preview) URL.revokeObjectURL(item.preview);
  queue.splice(queue.indexOf(item), 1);
  if (!queue.length) $("sharing").textContent = "";
  draw();
}
function draw() {
  const ready = queue.filter((i) => i.state === "ready").length;
  $("queue").hidden = !queue.length;
  $("count").textContent =
    queue.length + " photo" + (queue.length === 1 ? "" : "s");
  $("clear").hidden = busy || active.size > 0;
  $("clear").textContent = ready ? "Clear selection" : "Clear list";
  const items = $("items");
  queue.forEach((i, n) => {
    const node = row(i);
    if (!items.children[n]) items.append(node);
    else if (items.children[n] !== node) items.children[n].replaceWith(node);
  });
  while (items.children.length > queue.length) items.lastChild.remove();
  $("bar").hidden = !ready || busy;
  $("send").textContent =
    "Upload " + ready + " photo" + (ready === 1 ? "" : "s");
  const recent = [...receipts.values()]
    .filter((h) => !queue.some((i) => i.id === h.id))
    .sort((a, b) => b.created - a.created);
  $("recent").hidden = !recent.length;
  $("history").replaceChildren(...recent.map((i) => row(i, true)));
  $("dismiss").hidden = !recent.some((h) => finished(h.state));
}
function add(files, shared = false) {
  notice();
  for (const file of files) {
    let error = "";
    if (
      !/\.(jpg|jpeg|heic|heif)$/i.test(file.name) &&
      !/^image\/(jpeg|heic|heif)$/.test(file.type)
    )
      error = "Choose a JPEG or HEIC file.";
    if (!file.size || file.size > limit) error = "Choose a photo up to 50 MB.";
    const item = {
      file,
      shared,
      id: crypto.randomUUID().replaceAll("-", ""),
      state: error ? "invalid" : "ready",
      error,
    };
    if (!error) item.preview = URL.createObjectURL(file);
    queue.push(item);
  }
  draw();
}
function post(item, form) {
  return new Promise((resolve, reject) => {
    if (form.url !== "https://efj-originals-east-1.s3.us-east-1.amazonaws.com/")
      return reject(Error("Unexpected upload address."));
    const body = new FormData(),
      xhr = new XMLHttpRequest();
    for (const [k, v] of Object.entries(form.fields)) body.append(k, v);
    body.append("file", item.file, "original");
    xhr.open("POST", form.url);
    xhr.timeout = 10 * 60 * 1000;
    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      item.percent = Math.round((e.loaded * 100) / e.total);
      item.progress.value = item.percent;
      item.label.textContent = "Uploading · " + item.percent + "%";
    };
    const fail = () => reject(Error("Upload interrupted. Please retry."));
    xhr.onerror = xhr.onabort = xhr.ontimeout = fail;
    xhr.onload = () =>
      xhr.status >= 200 && xhr.status < 300 ? resolve() : fail();
    xhr.send(body);
  });
}
function localTime(ms) {
  const d = new Date(ms || Date.now()),
    pad = (n) => String(n).padStart(2, "0");
  return (
    [d.getFullYear(), pad(d.getMonth() + 1), pad(d.getDate())].join(":") +
    " " +
    [d.getHours(), d.getMinutes(), d.getSeconds()].map(pad).join(":")
  );
}
async function transfer(i) {
  if (active.has(i.id)) return;
  active.add(i.id);
  i.retry = false;
  i.error = "";
  i.state = "checking";
  i.percent = 0;
  draw();
  try {
    if (!i.sha) {
      const hash = await crypto.subtle.digest(
        "SHA-256",
        await i.file.arrayBuffer(),
      );
      i.sha = Array.from(new Uint8Array(hash), (n) =>
        n.toString(16).padStart(2, "0"),
      ).join("");
    }
    if (
      queue.some(
        (other) =>
          other !== i &&
          other.sha === i.sha &&
          other.album === i.album &&
          [
            "checking",
            "sending",
            "uploaded",
            "processing",
            "published",
          ].includes(other.state),
      )
    ) {
      i.state = "pending";
      return;
    }
    const res = await api("start", {
      id: i.id,
      sha: i.sha,
      size: i.file.size,
      album: i.album,
      taken: localTime(i.file.lastModified),
    });
    i.state = res.state;
    if (res.album) i.album = res.album;
    if (!res.id) return;
    ids.push(i.id);
    persist();
    if (res.state === "sending") {
      draw();
      await post(i, res.form);
      i.state = "uploaded";
      // The worker also checks unacknowledged slots after a tab closes.
      try {
        i.state = (await api("complete", { id: i.id })).state;
      } catch {}
    }
  } catch (err) {
    i.error = err.message || "Check your connection and retry.";
    i.state = "failed";
    i.retry = true;
  } finally {
    active.delete(i.id);
    draw();
  }
}
let timer,
  refreshing = false,
  initialAlbum = location.hash.slice(1);
async function refresh(share) {
  if (refreshing) return;
  refreshing = true;
  clearTimeout(timer);
  try {
    const info = await api("albums");
    limit = info.limit;
    for (const name of info.albums)
      if (![...$("album").options].some((o) => o.value === name))
        $("album").add(new Option(albumName(name), name));
    if (initialAlbum && info.albums.includes(initialAlbum)) {
      $("album").value = initialAlbum;
      initialAlbum = "";
    }
    // Only an activated page with access to the upload API can claim a share.
    if (share) {
      receiveShare(share);
      share = undefined;
    }
    if (ids.length) {
      const { jobs } = await api("status", { ids });
      for (const job of jobs) {
        receipts.set(job.id, job);
        const i = queue.find((q) => q.id === job.id);
        if (i && !active.has(i.id) && job.state !== "sending") {
          Object.assign(i, job, { error: "", retry: job.state === "failed" });
        }
      }
    }
    const waiting =
      queue.some((i) => ["uploaded", "processing"].includes(i.state)) ||
      [...receipts.values()].some((i) => !finished(i.state));
    $("status").textContent = !info.awake
      ? "The home Mac is offline. Uploaded photos will publish when it reconnects."
      : waiting
        ? "You can leave once your files finish uploading. Check back here for publication."
        : "";
    draw();
  } catch {
    if (share) $("sharing").textContent = shareFailure;
    $("status").textContent = "Couldn’t refresh upload status. Reconnecting…";
  } finally {
    refreshing = false;
    timer = setTimeout(
      refresh,
      [...receipts.values()].some((i) => !finished(i.state)) ? 6000 : 30000,
    );
  }
}

const shareFailure =
  "Couldn’t open this share. Open Photos in this browser and share again, or choose photos here.";

async function takePhoto(id) {
  const response = await fetch("https://troubles-roll-by.net/api/photos-share-take", {
    method: "POST",
    credentials: "include",
    redirect: "error",
    cache: "no-store",
    referrerPolicy: "no-referrer",
    headers: { "Content-Type": "text/plain" },
    body: id,
    signal: AbortSignal.timeout(30000),
  });
  const type = response.headers.get("Content-Type")?.split(";")[0].trim();
  if (!response.ok || type?.toLowerCase() !== "image/jpeg") throw new Error();
  const blob = await response.blob();
  if (!blob.size || blob.size > limit) throw new Error();
  const bytes = new Uint8Array(await blob.slice(0, 3).arrayBuffer());
  if (bytes[0] !== 255 || bytes[1] !== 216 || bytes[2] !== 255) throw new Error();
  return [new File([blob], "Shared photo.jpg", { type: "image/jpeg" })];
}

function takeFiles(id) {
  const worker = navigator.serviceWorker?.controller;
  if (!worker) throw new Error();
  const { port1, port2 } = new MessageChannel();
  let timeout;
  return new Promise((resolve, reject) => {
    timeout = setTimeout(reject, 10000);
    port1.onmessage = ({ data }) => resolve(data);
    port1.onmessageerror = reject;
    worker.postMessage({ type: "take-share", id }, [port2]);
  }).finally(() => {
    clearTimeout(timeout);
    port1.close();
  });
}

async function receiveShare(fragment) {
  const status = $("sharing");
  status.textContent = "Opening shared photos…";
  try {
    const ios = /^#share=([A-Za-z0-9_-]{32})$/.exec(fragment);
    const android = /^#android=([a-f0-9]{32})$/.exec(fragment);
    if (!ios && !android) throw new Error();
    const files = ios ? await takePhoto(ios[1]) : await takeFiles(android[1]);
    if (!files.length || !files.every(file => file instanceof File)) throw new Error();
    add(files, true);
    status.textContent = "Review the selection below, choose an album and tap Upload.";
  } catch {
    status.textContent = shareFailure;
  }
}

function initUploader(incoming) {
  $("new").onclick = () => {
    const create = $("create").hidden;
    $("create").hidden = !create;
    $("album").parentElement.hidden = create;
    $("new").textContent = create ? "Cancel" : "+ New album";
    (create ? $("title") : $("album")).focus();
    notice();
  };
  $("clear").onclick = () => {
    for (const i of queue) if (i.preview) URL.revokeObjectURL(i.preview);
    queue.length = 0;
    $("sharing").textContent = "";
    draw();
    refresh();
  };
  $("dismiss").onclick = () => {
    ids = ids.filter((id) => !finished(receipts.get(id)?.state));
    for (const id of receipts.keys()) if (!ids.includes(id)) receipts.delete(id);
    persist();
    draw();
  };
  $("choose").onclick = () => $("files").click();
  $("files").onchange = () => {
    add($("files").files);
    $("files").value = "";
  };
  $("drop").ondragover = (e) => {
    e.preventDefault();
    $("drop").classList.add("over");
  };
  $("drop").ondragleave = () => $("drop").classList.remove("over");
  $("drop").ondrop = (e) => {
    e.preventDefault();
    $("drop").classList.remove("over");
    add(e.dataTransfer.files);
  };
  $("send").onclick = async () => {
    if (busy) return;
    const target = album();
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(target)) {
      notice(
        "Use a name up to 64 characters with letters, numbers, spaces or dashes.",
      );
      $("title").focus();
      return;
    }
    const todo = queue.filter((i) => i.state === "ready");
    for (const i of todo) i.album = target;
    $("sharing").textContent = "";
    busy = true;
    notice();
    draw();
    try {
      const run = async () => {
        while (todo.length) {
          const i = todo.shift();
          if (queue.includes(i)) await transfer(i);
        }
      };
      await Promise.all([run(), run(), run()]);
    } finally {
      busy = false;
      draw();
      refresh();
    }
  };
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });
  window.addEventListener("hashchange", async () => {
    const share = captureShare();
    if (!share) return;
    try {
      await api("albums");
      receiveShare(share);
    } catch {
      $("sharing").textContent = shareFailure;
    }
  });
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/add-photos/sw.js", { scope: "/add-photos/" })
      .catch(() => {
        $("install-status").textContent =
          "Installation is unavailable right now. You can still choose photos here.";
      });
  }
  refresh(incoming);
}
