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
  history = new Map(),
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
$("new").onclick = () => {
  const create = $("create").hidden;
  $("create").hidden = !create;
  $("album").parentElement.hidden = create;
  $("new").textContent = create ? "Cancel" : "+ New album";
  (create ? $("title") : $("album")).focus();
  notice();
};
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
  detail.append(el("strong", title));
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
  const recent = [...history.values()]
    .filter((h) => !queue.some((i) => i.id === h.id))
    .sort((a, b) => b.created - a.created);
  $("recent").hidden = !recent.length;
  $("history").replaceChildren(...recent.map((i) => row(i, true)));
  $("dismiss").hidden = !recent.some((h) => finished(h.state));
}
$("clear").onclick = () => {
  for (const i of queue) if (i.preview) URL.revokeObjectURL(i.preview);
  queue.length = 0;
  draw();
  refresh();
};
$("dismiss").onclick = () => {
  ids = ids.filter((id) => !finished(history.get(id)?.state));
  for (const id of history.keys()) if (!ids.includes(id)) history.delete(id);
  persist();
  draw();
};
function add(files) {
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
      id: crypto.randomUUID().replaceAll("-", ""),
      state: error ? "invalid" : "ready",
      error,
    };
    if (!error) item.preview = URL.createObjectURL(file);
    queue.push(item);
  }
  draw();
}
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
let timer,
  refreshing = false,
  initialAlbum = location.hash.slice(1);
async function refresh() {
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
    if (ids.length) {
      const { jobs } = await api("status", { ids });
      for (const job of jobs) {
        history.set(job.id, job);
        const i = queue.find((q) => q.id === job.id);
        if (i && !active.has(i.id) && job.state !== "sending") {
          Object.assign(i, job, { error: "", retry: job.state === "failed" });
        }
      }
    }
    const waiting =
      queue.some((i) => ["uploaded", "processing"].includes(i.state)) ||
      [...history.values()].some((i) => !finished(i.state));
    $("status").textContent = !info.awake
      ? "The home Mac is offline. Uploaded photos will publish when it reconnects."
      : waiting
        ? "You can leave once your files finish uploading. Check back here for publication."
        : "";
    draw();
  } catch {
    $("status").textContent = "Couldn’t refresh upload status. Reconnecting…";
  } finally {
    refreshing = false;
    timer = setTimeout(
      refresh,
      [...history.values()].some((i) => !finished(i.state)) ? 6000 : 30000,
    );
  }
}
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh();
});
refresh();
