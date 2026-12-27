const receiptKey = 'photos.bugReportReceipts';
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const reference = /^guest-[0-9a-f]{24}$/;
const labels = {
  queued:'Queued', running:'Repair in progress', fixed:'Fixed',
  needs_attention:'Needs attention', failed:'Repair failed'
};

async function post(body, expectedStatus) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 20000);
  try {
    const response = await fetch('/games/api/bug-reports', {
      method:'POST', mode:'same-origin', credentials:'same-origin', redirect:'error',
      referrerPolicy:'no-referrer', cache:'no-store', signal:controller.signal,
      headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
    });
    if (response.status !== expectedStatus) throw new Error('Unexpected report response');
    return await response.json();
  } finally {
    clearTimeout(timeout);
  }
}

function receipts() {
  const raw = localStorage.getItem(receiptKey);
  let stored;
  try {
    stored = JSON.parse(raw);
  } catch {
    return [];
  }
  if (!Array.isArray(stored)) return [];
  return [...new Set(stored.filter(id => typeof id === 'string' && uuid.test(id)))].slice(0, 20);
}

function remember(id) {
  try {
    const recent = [id, ...receipts().filter(other => other !== id)];
    localStorage.setItem(receiptKey, JSON.stringify(recent.slice(0, 20)));
    return true;
  } catch {
    return false;
  }
}

function validReport(report) {
  return typeof report?.id === 'string' && reference.test(report.id) &&
    typeof report.status === 'string' && Object.hasOwn(labels, report.status) &&
    typeof report.updated === 'string' && /^\d{4}-\d\d-\d\dT/.test(report.updated) &&
    Number.isFinite(Date.parse(report.updated));
}

// Keep history independent of the form, including when an older request
// finishes after a new report or after the dialog has closed.
function historyFor(dialog) {
  const message = dialog.querySelector('[data-history-status]');
  const list = dialog.querySelector('[data-reports]');
  let generation = 0;
  let timer;
  function stop() {
    clearTimeout(timer);
    generation++;
  }
  dialog.addEventListener('close', () => {
    stop();
    list.replaceChildren();
  });

  return async function refresh() {
    stop();
    const request = generation;
    try {
      const ids = receipts();
      if (!ids.length) {
        message.textContent = 'No reports saved in this browser.';
        list.replaceChildren();
        return;
      }
      if (!list.childElementCount) message.textContent = 'Checking repairs…';
      const data = await post({receipts:ids}, 200);
      if (request !== generation || !dialog.open) return;
      if (!Array.isArray(data?.reports) || data.reports.length > ids.length ||
          !data.reports.every(validReport)) throw new Error('Invalid history');
      message.textContent = data.reports.length ? '' : 'No recent reports found.';
      list.replaceChildren(...data.reports.map(report => {
        const row = document.createElement('li');
        const status = document.createElement('strong');
        status.textContent = labels[report.status];
        const updated = new Date(report.updated).toLocaleString();
        row.append(status, ' · ' + updated, document.createElement('br'), report.id);
        return row;
      }));
      if (data.reports.some(row => ['queued','running'].includes(row.status))) {
        timer = setTimeout(refresh, 10000);
      }
    } catch {
      if (request === generation) message.textContent = 'Repair history is unavailable. Reopen to try again.';
    }
  };
}

function createDialog(snapshot) {
  const uploading = location.pathname.startsWith('/add-photos/');
  const included = location.pathname.startsWith('/keepsakes/')
    ? 'the open form, number of pending files, status message, layout and browser details'
    : uploading
    ? 'visible album or draft title, filenames, controls, progress, errors, recent uploads, layout and browser details'
    : 'visible text, photo paths, layout and browser details';
  const dialog = document.createElement('dialog');
  dialog.className = 'bug-report-dialog';
  dialog.setAttribute('aria-labelledby', 'bug-report-title');
  dialog.setAttribute('aria-describedby', 'bug-report-info');
  dialog.innerHTML = `
    <form>
      <h2 id="bug-report-title">Report bug</h2>
      <p id="bug-report-info">Sending starts an automatic repair. We include a snapshot of your screen’s ${included} from when you opened this form. No photo files are sent.</p>
      <label for="bug-report-note">What went wrong?</label>
      <textarea id="bug-report-note" name="note" rows="4" maxlength="2000" required autofocus></textarea>
      <p class="bug-report-status" role="status"></p>
      <div class="bug-report-actions">
        <button type="button" data-close>Close</button>
        <button type="submit">Send report</button>
      </div>
    </form>
    <section class="bug-report-history">
      <h3>Repair history on this browser</h3>
      <p role="status" data-history-status></p>
      <ul data-reports></ul>
    </section>`;
  const form = dialog.querySelector('form');
  const note = form.elements.note;
  const status = form.querySelector('[role=status]');
  const submit = form.querySelector('[type=submit]');
  const close = form.querySelector('[data-close]');
  const refresh = historyFor(dialog);
  let draft = null;
  let sending = false;

  close.onclick = () => dialog.close();
  dialog.addEventListener('close', () => {
    if (!sending && (submit.hidden || !note.value.trim())) draft = null;
    dialog.remove();
  });

  form.onsubmit = async event => {
    event.preventDefault();
    if (sending || submit.hidden) return;
    if (!note.value.trim()) {
      status.textContent = 'Please describe the problem.';
      note.focus();
      return;
    }
    // A missing response can mean the report was accepted. Freeze the entire
    // request across retries, even if the dialog is closed and reopened.
    draft.payload ??= {id:crypto.randomUUID(), note:note.value.trim(), context:draft.context};
    sending = submit.disabled = note.readOnly = true;
    status.textContent = 'Sending report…';
    try {
      const result = await post(draft.payload, 202);
      if (typeof result?.id !== 'string' || !reference.test(result.id)) throw new Error('Invalid reference');
      const saved = remember(draft.payload.id);
      status.textContent = 'Report received. Reference ' + result.id +
        (saved ? '' : '. This browser couldn’t save it to history.');
      submit.hidden = true;
      close.textContent = 'Done';
      if (dialog.open) {
        close.focus();
        if (saved) refresh();
      }
    } catch {
      status.textContent = 'We couldn’t confirm delivery. Your note is saved here. Retry to send the same report.';
      submit.textContent = 'Retry';
    } finally {
      sending = submit.disabled = false;
    }
  };

  return () => {
    if (dialog.open) return;
    if (!draft) {
      try {
        draft = {context:snapshot()};
      } catch {
        draft = {context:{game:'photos', title:'Photos', path:'/', details:{snapshotError:true}}};
      }
      note.value = status.textContent = '';
      note.readOnly = submit.hidden = false;
      submit.textContent = 'Send report';
      close.textContent = 'Close';
    }
    document.body.append(dialog);
    dialog.showModal();
    dialog.scrollTop = 0;
    if (submit.hidden) close.focus();
    else note.focus();
    // Only successful receipt IDs leave the browser on open. The captured
    // screen and draft are sent exclusively by the form submit handler.
    refresh();
  };
}

export function registerBugReporter(snapshot) {
  const controls = document.createElement('family-menu');
  controls.setAttribute('app', 'photos');
  if (location.pathname.startsWith('/add-photos/') || location.pathname.startsWith('/keepsakes/')) controls.setAttribute('keep-page', '');
  controls.className = 'family-report-controls';
  controls.innerHTML = `
    <a href="https://tabby.troubles-roll-by.net/" referrerpolicy="no-referrer" aria-label="Family home" title="Family home">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 11 12 3l10 8M5 9v12h5v-7h4v7h5V9"/></svg>
      <span>Family home</span>
    </a>
    <button type="button" class="bug-report-button" data-bug-report>Report bug</button>`;
  controls.querySelector('button').onclick = createDialog(snapshot);
  const mount = document.querySelector('[data-family-report-nav]');
  if (mount) mount.append(controls);
  else {
    controls.classList.add('bug-report-floating');
    document.body.append(controls);
  }
}
