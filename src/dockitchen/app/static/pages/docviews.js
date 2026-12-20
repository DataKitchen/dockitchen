/* A document's three views and Redraft (Step 2.6, plan B17, Task 48c).

   Every document page shares one header: the breadcrumb "Documents / <title>" and the view tabs Notes · Canvas · Read
   (#c-views, <nav aria-label="Document views">), the current one aria-current="page" and underlined. Notes is
   /docs/<doc>/notes, Canvas /docs/<doc>, Read the server's reading page /docs/<doc>/read (it carries a slim copy of
   these links, app/api/read.py). When the notes changed after the first draft the Notes tab carries an amber dot,
   labelled "changed since the draft".

     DK.docViews.set(doc, current, {changed})   current: 'notes' | 'canvas' | 'read'
     DK.docViews.clear()

   The tabs leave the bar on any page that is not a document's (the route event).

   The canvas host action `redraft` (the canvas's Notes card bar): POST /api/docs/<doc>/redraft without `yes` gives
   the seed replay's plan {steps, calls}; the app's confirm shows it, and only then `yes: true` starts the replay job.
   Old versions stay on the canvas: a replay adds runs and deletes nothing. */
(function () {
  'use strict';
  var DK = window.DK, el = DK.el;
  var VIEWS = [['notes', 'Notes', '/notes'], ['canvas', 'Canvas', ''], ['read', 'Read', '/read']];

  function enc(s) { return encodeURIComponent(s); }

  function crumb() {      // "Documents /" before the title (once)
    var box = document.querySelector('#docbar .dcrumb');
    if (!box || document.getElementById('c-crumb')) return;
    var a = el('a', null, 'Documents'); a.href = '/documents'; a.id = 'c-crumb';
    var sep = el('span', 'sep', '/'); sep.setAttribute('aria-hidden', 'true'); sep.id = 'c-crumb-sep';
    box.prepend(a, sep);
  }

  function set(doc, current, opts) {
    opts = opts || {};
    var bar = document.getElementById('docbar');
    if (!bar || !doc) return;
    crumb();
    var nav = document.getElementById('c-views');
    if (!nav) {
      nav = el('nav', 'dviews'); nav.id = 'c-views'; nav.setAttribute('aria-label', 'Document views');
      var c = bar.querySelector('.dcrumb');
      c.parentNode.insertBefore(nav, c.nextSibling);
    }
    nav.dataset.doc = doc;
    nav.replaceChildren.apply(nav, VIEWS.map(function (v) {
      var a = el('a', 'dview', v[1]);
      a.href = '/docs/' + enc(doc) + v[2];
      a.dataset.view = v[0];
      if (v[0] === current) a.setAttribute('aria-current', 'page');
      if (v[0] === 'notes' && opts.changed) {
        var dot = el('span', 'dvdot'); dot.setAttribute('role', 'img'); dot.setAttribute('aria-label', 'changed since the draft');
        dot.title = 'Changed since the draft';
        a.append(dot);
      }
      return a;
    }));
  }

  function clear() {
    ['c-views', 'c-crumb', 'c-crumb-sep'].forEach(function (id) { var n = document.getElementById(id); if (n) n.remove(); });
  }

  DK.docViews = { set: set, clear: clear };
  DK.on('route', function (r) { if (!r || !/^\/docs\//.test(r.path || '')) clear(); });

  // ---- Redraft: the seed replay's plan in the confirm, then the job ----
  DK.hostAction('redraft', function (p, ctx) {
    var url = '/api/docs/' + enc(ctx.doc) + '/redraft';
    var fail = function (e) { throw { error: (e && e.error) || 'It did not run. Try again.' }; };
    return DK.api(url, { method: 'POST', body: { yes: false } }).then(function (plan) {
      if (!plan.steps) throw { error: 'Nothing to redraft: no step reads the notes yet.' };
      return DK.docConfirm({ title: 'Redraft from these notes?',
        items: [DK.plural(plan.steps, 'step') + ' run again from the edited notes, the first draft first.',
          'The old versions stay on the canvas; nothing is deleted.'],
        cost: 'About ' + DK.plural(plan.calls, 'model call') + '.', note: 'Progress is in Jobs.', go: 'Redraft' });
    }, fail).then(function (ok) {
      if (!ok) return { cancelled: true };
      return DK.api(url, { method: 'POST', body: { yes: true } }).then(function (r) {
        DK.docJobStarted(ctx.doc, r);
        return { message: 'Redrafting' + (typeof r.estimate_calls === 'number' ? ', about ' + DK.plural(r.estimate_calls, 'model call') : '') + '. Progress is in Jobs.' };
      }, function (e) {
        if (e && e.status === 409 && e.job) throw { error: 'Another job is still running on this document. Wait for it to finish; progress is in Jobs.' };
        fail(e);
      });
    });
  });
})();
