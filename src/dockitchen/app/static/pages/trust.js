/* The trust prompt (Step 2.5, Task 8; Design call 10). Code from the workspace, a template or the org pack that nobody
   approved on this computer is refused by the command that wanted to run it, which records it as pending. When a
   `trust` event arrives (the pending folder changed), a job ends, or the app opens with code pending, this shows a
   dialog: "This document runs code from <source>", each item's kind and path and its first lines in a <pre> (text
   only), and "Cancel" / "Run it". Run it approves exactly what is shown (POST /api/trust/approve with the shown
   sha256s; a file that changed since gets 409 and the dialog reloads it) and starts the job that was refused again.
   Cancel keeps it pending and does not ask again for the same items until the page reloads. */
(function () {
  'use strict';
  var DK = window.DK;
  if (!DK) return;
  var el = DK.el;
  var dismissed = {};       // sha256 -> true: the person said Cancel
  var dlg = null, shown = [], busy = false, checking = false, again = false;

  function sources(items) {
    var seen = [], i;
    for (i = 0; i < items.length; i++) if (seen.indexOf(items[i].source) < 0) seen.push(items[i].source);
    return seen.join(', ');
  }

  function build() {
    dlg = el('dialog', 'ac trustdlg');
    dlg.setAttribute('aria-labelledby', 'trust-h');
    var h = el('h2', null, ''); h.id = 'trust-h';
    var why = el('p', 'why', 'Nobody has approved this code on this computer. Read it before you run it.');
    var list = el('ul', 'items');
    var err = el('p', 'err'); err.setAttribute('role', 'alert'); err.hidden = true;
    var row = el('div', 'row');
    var no = el('button', 'btn', 'Cancel'); no.type = 'button'; no.id = 'trust-no';
    var go = el('button', 'btn pri', 'Run it'); go.type = 'button'; go.id = 'trust-go';
    row.append(no, go);
    dlg.append(h, why, list, err, row);
    no.onclick = cancel;
    go.onclick = run;
    dlg.addEventListener('cancel', function (e) { e.preventDefault(); cancel(); });
    document.body.append(dlg);
  }

  function render(items) {
    shown = items;
    dlg.querySelector('#trust-h').textContent = items.length ? 'This document runs code from ' + sources(items)
      : 'Nothing waits for approval';
    var list = dlg.querySelector('.items');
    list.replaceChildren();
    items.forEach(function (it) {
      var li = el('li');
      var head = el('div', 'what');
      head.append(el('span', 'kind', it.kind), el('span', 'path mono', it.path));
      var meta = el('div', 'meta', it.source + ' · ' + it.sha256.slice(0, 12));
      var pre = el('pre', 'code', it.preview || '');
      pre.setAttribute('tabindex', '0');
      pre.setAttribute('aria-label', 'First lines of ' + it.path);
      li.append(head, meta, pre);
      list.append(li);
    });
    error('');
  }

  function error(text) {
    var p = dlg.querySelector('.err');
    p.textContent = text;
    p.hidden = !text;
  }

  function setBusy(on) {
    busy = on;
    dlg.querySelector('#trust-go').disabled = on;
    dlg.querySelector('#trust-no').disabled = on;
  }

  function close() {
    if (dlg && dlg.open) dlg.close();
    shown = [];
  }

  function cancel() {
    if (busy) return;
    shown.forEach(function (it) { dismissed[it.sha256] = true; });
    close();
  }

  function run() {
    if (busy || !shown.length) return;
    var job = null;
    shown.forEach(function (it) { if (!job && it.job) job = it.job; });
    var body = { sha256: shown.map(function (it) { return it.sha256; }) };
    if (job) body.job = job;
    setBusy(true);
    DK.api('/api/trust/approve', { method: 'POST', body: body }).then(function (r) {
      setBusy(false);
      close();
      DK.emit('trust-approved', r);
    }, function (e) {
      setBusy(false);
      if (e && e.status === 409 && e.sha256) {         // the file changed: show what is still pending as it is now
        load(true).then(function (n) {
          error(n ? 'The file changed; look again.' : 'The file changed. Run the document again to see the new code.');
        });
        return;
      }
      error((e && e.error) || 'Could not approve it.');
    });
  }

  function load(keepOpen) {
    return DK.api('/api/trust/pending').then(function (r) {
      var items = (r && r.pending ? r.pending : []).filter(function (it) { return !dismissed[it.sha256]; });
      if (!items.length) {
        if (keepOpen && dlg && dlg.open) { render([]); dlg.querySelector('#trust-go').disabled = true; }
        else if (!busy) close();
        return 0;
      }
      if (busy) return items.length;
      if (!dlg) build();
      render(items);
      dlg.querySelector('#trust-go').disabled = false;
      if (!dlg.open) dlg.showModal();
      if (!keepOpen) dlg.querySelector('#trust-no').focus();     // the safe choice has the focus
      return items.length;
    }, function () { /* the app is gone: nothing to ask */ });
  }

  function check() {        // one request at a time; an event during one asks once more after it
    if (checking) { again = true; return; }
    checking = true;
    load(false).then(function () {
      checking = false;
      if (again) { again = false; check(); }
    });
  }

  DK.trust = { check: check, open: function () { return !!(dlg && dlg.open); } };
  DK.on('trust', check);
  DK.on('jobs', check);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', check); else check();
})();
