/* Jobs (Step 2.5, Task 7): the Jobs panel (#joblist), the Jobs button's counts, and on a document page the bar's
   progress ("<pct>% · about N min left") and Cancel for that document's running job.

   Data: GET /api/jobs (running first, then the newest finished), again on every `jobs` event, every 5 s while a job
   runs, and after a cancel. Between fetches the time left counts down here. Text from the workspace (titles, errors)
   only reaches the page through DK.el (textContent). The mockup's renderJobs, row for row.

   For other pages (Wave 2): DK.jobs.list() -> the last rows, DK.jobs.running(doc) -> that document's running job or
   null, DK.jobs.refresh() -> Promise (after starting a job), DK.jobs.cancel(id) -> Promise. A local `jobs:changed`
   event (DK.on) fires after each fetch with the rows. */
(function () {
  'use strict';
  var DK = window.DK;
  var rows = [], fetchedAt = 0, cancelling = {}, errors = {}, pending = null, again = false;
  var POLL = 5000;

  function left(j) {          // seconds left now: the server's figure less the time since it was fetched
    if (j.left_s == null) return null;
    return Math.max(1, j.left_s - (Date.now() - fetchedAt) / 1000);
  }
  function leftText(j) { var s = left(j); return s == null ? 'Running' : DK.leftText(s); }
  function pct(j) { return j.percent == null ? 0 : Math.round(j.percent); }
  function hhmm(iso) {
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  }
  function rightText(j) {
    if (j.status === 'running') return leftText(j);
    if (j.status === 'done') return 'Done at ' + hhmm(j.finished_at);
    if (j.status === 'cancelled') return 'Cancelled';
    if (j.status === 'failed') return 'Failed';
    return 'Stopped';
  }
  function docTitle(j) { return j.title || j.doc || ''; }
  function docHref(j) { return '/docs/' + encodeURIComponent(j.doc); }

  function render() {
    var box = DK.jobsSlot.list;
    if (!box) return;
    var running = rows.filter(function (j) { return j.status === 'running'; });
    DK.jobsSlot.setCount(running.length);
    box.replaceChildren();
    if (!rows.length) { box.append(DK.emptyState('No jobs', 'Drafts, reviews and publishes you start show here with their progress.')); return; }
    rows.forEach(function (j) {
      var row = DK.el('div', 'job');
      row.dataset.job = j.job;
      row.dataset.status = j.status;
      var l1 = DK.el('div', 'l1');
      l1.append(DK.el('b', null, j.label), DK.el('span', 'jt', docTitle(j)), DK.el('span', 'r', rightText(j)));
      row.append(l1);
      if (j.status === 'running') {
        var bar = DK.el('div', 'pbar');
        bar.setAttribute('role', 'progressbar');
        bar.setAttribute('aria-valuemin', '0');
        bar.setAttribute('aria-valuemax', '100');
        bar.setAttribute('aria-valuenow', String(pct(j)));
        bar.setAttribute('aria-valuetext', pct(j) + '%, ' + leftText(j));
        bar.setAttribute('aria-label', j.label + ': ' + docTitle(j));
        var fill = DK.el('i');
        fill.style.width = pct(j) + '%';
        bar.append(fill);
        row.append(bar);
      }
      var l3 = DK.el('div', 'l3');
      l3.append(DK.el('span', null, errors[j.job] || j.detail || ''));
      if (j.status === 'running') {
        var c = DK.el('button', 'btn sm', cancelling[j.job] ? 'Cancelling…' : 'Cancel');
        c.type = 'button';
        c.setAttribute('aria-label', 'Cancel ' + String(j.label).toLowerCase() + ': ' + docTitle(j));
        if (cancelling[j.job]) c.setAttribute('aria-disabled', 'true');
        c.onclick = function (e) { e.stopPropagation(); cancel(j.job); };
        l3.append(c);
      } else if (j.doc) {
        var a = DK.el('a', 'btn sm', 'Open');
        a.href = docHref(j);
        a.onclick = function () { DK.jobsSlot.toggle(false); };
        l3.append(a);
      }
      row.append(l3);
      box.append(row);
    });
  }

  // the document bar on a document page: this document's running job
  var barSet = false;
  function docOnScreen() {
    var cur = DK.current();
    return cur && cur.spec && cur.spec.docmode && cur.params ? cur.params[0] : null;
  }
  function running(doc) {
    for (var i = 0; i < rows.length; i++) if (rows[i].doc === doc && rows[i].status === 'running') return rows[i];
    return null;
  }
  function docbar() {
    var doc = docOnScreen(), j = doc ? running(doc) : null;
    if (!j) {
      if (barSet) { DK.docbar.set({ progress: null }); barSet = false; }
      return;
    }
    DK.docbar.set({ progress: {
      text: pct(j) + '% · ' + leftText(j),
      title: (j.detail || '') + ' · ' + leftText(j),
      label: 'Cancel ' + String(j.label).toLowerCase(),
      cancel: function () { if (!cancelling[j.job]) cancel(j.job); }
    } });
    barSet = true;
  }

  function refresh() {
    if (pending) { again = true; return pending; }
    pending = DK.api('/api/jobs').then(function (data) {
      rows = Array.isArray(data.jobs) ? data.jobs : [];
      fetchedAt = Date.now();
      Object.keys(cancelling).forEach(function (id) { if (!running1(id)) delete cancelling[id]; });
    }, function () { /* keep the last rows; the next event or poll tries again */ }).then(function () {
      pending = null;
      render(); docbar();
      DK.emit('jobs:changed', rows);
      if (again) { again = false; refresh(); }
    });
    return pending;
  }
  function running1(id) { return rows.some(function (j) { return j.job === id && j.status === 'running'; }); }

  function cancel(id) {
    cancelling[id] = true;
    delete errors[id];
    render();
    return DK.api('/api/jobs/' + encodeURIComponent(id) + '/cancel', { method: 'POST', body: {} }).then(function (r) {
      return refresh().then(function () { return r; });
    }, function (e) {
      delete cancelling[id];
      errors[id] = 'Could not cancel: ' + (e && e.error ? e.error : 'the request failed');
      return refresh();
    });
  }

  DK.jobs = {
    list: function () { return rows.slice(); },
    running: running,
    refresh: refresh,
    cancel: cancel
  };

  DK.on('jobs', refresh);
  DK.on('route', docbar);
  function tick() {             // the countdown in place: the rows (and a focused Cancel) stay as they are
    var box = DK.jobsSlot.list;
    rows.forEach(function (j) {
      if (j.status !== 'running' || !box) return;
      var row = box.querySelector('.job[data-job="' + j.job + '"]');
      if (!row) return;
      row.querySelector('.l1 .r').textContent = leftText(j);
      var bar = row.querySelector('.pbar');
      if (bar) bar.setAttribute('aria-valuetext', pct(j) + '%, ' + leftText(j));
    });
    docbar();
  }
  setInterval(function () {      // a fetch every POLL while something runs; the countdown in between
    if (!rows.some(function (j) { return j.status === 'running'; })) return;
    if (Date.now() - fetchedAt >= POLL) refresh(); else tick();
  }, 1000);
  // after core.js's start (it registered its DOMContentLoaded listener first), so its zero count never wins
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function () { refresh(); });
  else refresh();
})();
