/* A document's Notes view (Step 2.6, plan B17, Task 48c part 2): /docs/<doc>/notes, the notes the draft was written
   from. The New document page's parts (DK.newdoc, new.js) for an existing document, under the shared header
   Notes · Canvas · Read with Notes current (DK.docViews).

   Data: GET /api/docs/<doc>/notes {title, notes, template, template_label, drafted, drafted_at, reviewers, version,
   changed, stale_steps, claimed}; PUT it {title, notes} to save; POST /api/docs/<doc>/redraft and
   POST /api/docs/<doc>/template each answer a plan without `yes` and run with `yes: true` (app/api/notes.py).

   - A drafted document: the green banner ("Drafted <date> · reviewed by <n> · now on version <n>. ..."; "reviewed
     by" is left out before any review), and the foot says whether the notes still match the draft. When they do not:
     "Notes changed since the draft · N steps out of date" and Redraft from these notes, whose plan (steps and model
     calls) the confirm shows before the replay job starts. Never drafted: no banner, and the foot is /new's Draft it
     (with "Include reviewers when I draft it") for this document.
   - Saving (notes.py's rule): when the title or the notes lose focus, before the page is left (another page, a reload,
     the tab hidden), and after 10 s without typing as a backstop; never per keystroke. A save with nothing changed
     sends nothing. The header says "Saving…" / "Saved" (#nv-save, a status line).
     Redraft, Switch and Draft it save first and stop with the reason when that save failed or was skipped (an empty
     title), so nothing ever runs from notes other than the ones on screen.
   - Switch (the template bar): pick another template on the Template tab; the confirm shows what goes out of date and
     what a redraft costs (`template adopt --switch --plan`), and only then does it switch. A document with no template
     (its fields read-only: it has no notes inputs) gets Attach a template instead, opening on the Template tab: the
     same route with a plain adopt, which asks first only when it would put a step out of date. On a team document it
     is the only way to give one a template, since a local `template adopt` is refused.
   - Someone else's claim: the page opens read-only with the claim in words; nothing on it writes.
   Workspace text reaches the page only through DK.el (textContent). */
(function () {
  'use strict';
  var DK = window.DK, el = DK.el;
  var IDLE_MS = 10000;
  var S = null;           // the open Notes view

  function enc(s) { return encodeURIComponent(s); }
  function url(st, tail) { return '/api/docs/' + enc(st.doc) + '/' + tail; }
  function jobsRefresh() { if (DK.jobs && DK.jobs.refresh) DK.jobs.refresh().catch(function () {}); }
  function day(iso) {
    var d = new Date(iso);
    return isNaN(d.getTime()) ? '' : d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  }

  // ---- the header's quiet save state ----
  function status(st, text) {
    if (S !== st) return;
    var n = document.getElementById('nv-save');
    if (!text) { if (n) n.remove(); return; }
    if (!n) {
      n = el('span', 'jprog roline nvsave'); n.id = 'nv-save';
      n.setAttribute('role', 'status');
      var chip = document.getElementById('c-status');
      if (!chip) return;
      chip.parentNode.insertBefore(n, chip.nextSibling);
    }
    n.textContent = text; n.title = text;
  }

  // ---- saving ----
  function dirty(st) {
    var w = st.w;
    return !!w && !w.locked && (w.title.trim() !== st.saved.title || w.notes.trim() !== st.saved.notes);
  }

  // resolves true when what is on screen is saved (or nothing needed saving), false when it is not: a failed PUT, or
  // a title left empty. A save asked for while one is in flight runs after it (keepalive if either asked for it).
  function save(st, leaving) {
    clearTimeout(st.timer);
    if (st.saving) { st.again = true; st.againLeaving = st.againLeaving || !!leaving; return st.saving; }
    if (!dirty(st)) return Promise.resolve(true);
    var w = st.w;
    if (!w.title.trim()) {
      st.lastErr = 'give it a working title';
      status(st, 'Not saved: give it a working title');
      return Promise.resolve(false);
    }
    status(st, 'Saving…');
    st.saving = DK.api(url(st, 'notes'), { method: 'PUT', body: { title: w.title, notes: w.notes }, keepalive: !!leaving })
      .then(function (d) {
        st.saved = { title: d.title, notes: d.notes };
        if (S !== st) return true;
        var moved = d.changed !== st.data.changed || d.stale_steps !== st.data.stale_steps;
        st.data = d;
        status(st, 'Saved');
        DK.docbar.set({ title: d.title || st.doc });
        views(st);
        if (moved) w.redraw();         // only when the foot says something else: a redraw under a click would eat it
        return true;
      }, function (e) {
        st.lastErr = (e && e.error) || 'try again';
        status(st, 'Not saved: ' + st.lastErr);
        return false;
      })
      .then(function (ok) {
        st.saving = null;
        if (st.again) {
          var l = st.againLeaving;
          st.again = st.againLeaving = false;
          return save(st, l);
        }
        return ok;
      });
    return st.saving;
  }

  // before Redraft, Switch and Draft it: the notes on screen are saved, or the action stops with why (a replay must
  // never run from notes other than the ones on screen)
  function saved(st) {
    return save(st).then(function (ok) {
      if (!ok) throw { error: 'The notes were not saved (' + (st.lastErr || 'try again') + '), so nothing ran. ' +
        'Fix that and try again.' };
    });
  }

  function edited(st, discrete) {
    if (S !== st || !st.w || st.w.locked) return;
    clearTimeout(st.timer);
    if (discrete) { save(st); return; }          // an angle or a source put in: one edit, saved now
    status(st, '');
    st.timer = setTimeout(function () { if (S === st) save(st); }, IDLE_MS);
  }

  function views(st) {
    if (S === st && DK.docViews) DK.docViews.set(st.doc, 'notes', { changed: !!st.data.changed });
  }

  // ---- the banner above the template bar ----
  function banner(st) {
    var d = st.data, box = el('div', 'nv-top');
    if (d.claimed) {
      var c = el('p', 'nv-claim', d.claimed + '. These notes are read-only until the claim ends.');
      c.setAttribute('role', 'status');
      box.append(c);
    }
    if (!d.template && !d.claimed) {
      var n = el('p', 'nv-claim', 'This document has no template yet, so its notes cannot be edited here. ');
      n.append(el('b', null, 'Attach a template'), ' gives it one; nothing reruns.');
      n.setAttribute('role', 'status');
      box.append(n);
    }
    if (d.drafted) {
      var b = el('div', 'nv-banner');
      b.append('Drafted ' + day(d.drafted_at) + (d.reviewers ? ' · reviewed by ' + d.reviewers : '') + ' · now on version ' +
        d.version + '. These are the notes the draft was written from. Edit them and nothing reruns until you choose ',
        el('b', null, 'Redraft'), '.');
      box.append(b);
    }
    return box.childNodes.length ? box : null;
  }

  // ---- the foot ----
  function openCanvas(st, cls) {
    var a = el('a', cls || null, 'Open canvas');
    a.href = '/docs/' + enc(st.doc);
    return a;
  }

  function errLine(text) {
    var p = el('p', 'nd-err', text);
    p.setAttribute('role', 'alert');
    return p;
  }

  function foot(st, w) {
    var d = st.data;
    if (!d.drafted && !d.claimed) return DK.newdoc.foot(w);     // Draft it, as on /new, for this document
    var f = el('div', 'nd-foot');
    if (d.claimed) {
      f.append(el('p', 'nd-small', 'Read-only while someone else claims it.'), openCanvas(st, 'btn nv-open'));
      return f;
    }
    if (d.changed) {
      f.append(el('p', 'nv-changed', 'Notes changed since the draft · ' + DK.plural(d.stale_steps, 'step') + ' out of date'));
      var go = el('button', 'btn pri nd-draft', st.busy ? 'Redrafting…' : 'Redraft from these notes');
      go.type = 'button';
      go.disabled = !!st.busy;
      go.onclick = function () { redraft(st); };
      var p = el('p', 'nd-small');
      p.append('Shows the plan and its model calls first; old versions stay on the canvas. ', openCanvas(st));
      f.append(go, p);
    } else {
      f.append(el('p', 'nv-match', 'Notes match the draft'), openCanvas(st, 'btn nv-open'));
    }
    if (w.footErr) f.append(errLine(w.footErr));
    return f;
  }

  function failed(st, e, fallback) {
    st.busy = false;
    if (S !== st) return;
    st.w.footErr = (e && e.status === 409 && e.job) ? 'Another job is still running on this document. Wait for it to finish; progress is in Jobs.'
      : ((e && e.error) || fallback);
    st.w.redraw();
  }

  // ---- Redraft: the notes saved, the seed replay's plan in the confirm, then the job ----
  function redraft(st) {
    if (st.busy) return;
    var w = st.w;
    w.footErr = '';
    st.busy = true;
    w.redraw();
    saved(st).then(function () {
      return DK.api(url(st, 'redraft'), { method: 'POST', body: { yes: false } });
    }).then(function (plan) {
      if (!plan.steps) throw { error: 'Nothing to redraft: no step reads the notes yet.' };
      return DK.newdoc.confirm({ title: 'Redraft from these notes?',
        items: [DK.plural(plan.steps, 'step') + ' run again from the edited notes, the first draft first.',
          'The old versions stay on the canvas; nothing is deleted.'],
        cost: 'About ' + DK.plural(plan.calls, 'model call') + '.', note: 'Progress is in Jobs.', go: 'Redraft' });
    }).then(function (ok) {
      if (!ok) { st.busy = false; if (S === st) w.redraw(); return; }
      return DK.api(url(st, 'redraft'), { method: 'POST', body: { yes: true } }).then(function () {
        jobsRefresh();
        st.busy = false;
        if (S === st) DK.go('/docs/' + enc(st.doc));
      });
    }).catch(function (e) { failed(st, e, 'The redraft did not start. Try again.'); });
  }

  // ---- Switch (or Attach a template, for a document with none): the plan in the confirm, then the switch. An attach
  // that puts nothing out of date runs without asking: it costs nothing and reruns nothing. ----
  function switchTo(st, w, name) {
    if (st.busy || name === w.template) return;
    var attach = !w.template;
    w.footErr = '';
    st.busy = true;
    saved(st).then(function () {
      return DK.api(url(st, 'template'), { method: 'POST', body: { template: name } });
    }).then(function (plan) {
      if (attach && !plan.steps) return true;
      var items = [attach ? 'Put this document on ' + plan.template_label + '.'
        : 'From ' + plan.from_label + ' to ' + plan.template_label + '. Your title and notes stay as they are.'];
      items.push(plan.steps ? DK.plural(plan.steps, 'step') + (plan.steps === 1 ? ' goes' : ' go') + ' out of date: ' + plan.stale.join(', ') +
        '. Nothing reruns until you choose Redraft.' : 'No step goes out of date.');
      return DK.newdoc.confirm({ title: (attach ? 'Attach the ' : 'Switch to the ') + plan.template_label + ' template?',
        items: items, go: attach ? 'Attach' : 'Switch',
        cost: plan.steps ? 'A redraft afterwards: about ' + DK.plural(plan.calls, 'model call') + '.' : 'No model calls.' });
    }).then(function (ok) {
      if (!ok) { st.busy = false; return; }
      return DK.api(url(st, 'template'), { method: 'POST', body: { template: name, yes: true } }).then(function (d) {
        st.busy = false;
        if (S !== st) return;
        if (attach) { DK.rerender(); return; }        // the notes' inputs exist now: draw the page again from them
        st.data = d;
        st.saved = { title: d.title, notes: d.notes };
        w.template = d.template;
        w.opts.templateLabel = d.template_label;
        if (d.title !== w.title.trim() || d.notes !== w.notes.trim()) {   // another template may map other inputs
          w.title = d.title; w.notes = d.notes;
          if (w.ui.title) w.ui.title.value = d.title;
          if (w.ui.notes) w.ui.notes.value = d.notes;
        }
        status(st, 'Saved');
        views(st);
        w.redraw();
      });
    }).catch(function (e) { failed(st, e, attach ? 'The template was not attached. Try again.' : 'The template was not switched. Try again.'); });
  }

  // ---- the page ----
  function draw(st, view, d) {
    st.data = d;
    st.saved = { title: d.title, notes: d.notes };
    DK.docbar.set({ title: d.title || st.doc });
    document.title = 'Notes · ' + (d.title || st.doc) + ' · DocKitchen';
    views(st);
    var wrap = el('div', 'ac nv');
    view.replaceChildren(wrap);
    st.w = DK.newdoc.mount(wrap, {
      doc: st.doc, title: d.title, notes: d.notes, template: d.template, templateLabel: d.template_label,
      tab: d.template ? 'think' : 'template', readOnly: !!d.claimed, lockFields: !d.template,
      banner: function () { return banner(st); },
      foot: function (w) { return foot(st, w); },
      onChange: function (w, discrete) { edited(st, discrete); },
      onBlur: function () { if (S === st) save(st); },
      onPick: function (w, name) { switchTo(st, w, name); },
      beforeDraft: function () { return saved(st); }
    });
    return st.w.reload().then(function () { if (S === st) view.dataset.notesDrawn = '1'; });
  }

  DK.page('notes', {
    match: /^\/docs\/([^/]+)\/notes\/?$/,
    tab: 'documents',
    docmode: true,
    live: false,
    title: function (p) { return 'Notes · ' + p[0]; },
    render: function (main, params) {
      var view = DK.docView;
      if (S) leave();
      var st = { doc: params[0], data: { claimed: null }, saved: { title: '', notes: '' }, w: null, timer: null,
                 saving: null, again: false, againLeaving: false, lastErr: '', busy: false };
      S = st;
      delete view.dataset.notesDrawn;
      view.replaceChildren();
      DK.docbar.set({ title: st.doc });
      if (DK.docViews) DK.docViews.set(st.doc, 'notes', {});
      // the page is going away (a reload, a closed tab, the tab hidden): what was typed is sent on the way out
      st.onHide = function () { if (S === st && dirty(st)) save(st, true); };
      st.onVis = function () { if (document.visibilityState === 'hidden') st.onHide(); };
      window.addEventListener('pagehide', st.onHide);
      document.addEventListener('visibilitychange', st.onVis);
      DK.api(url(st, 'notes')).then(function (d) { if (S === st) return draw(st, view, d); }, function (e) {
        if (S !== st) return;
        var missing = e && e.status === 404, box = el('div', 'ac docmiss');
        box.append(DK.emptyState(missing ? 'No such document' : 'The notes could not be read',
          missing ? 'It is not in this workspace. Open Documents to pick one.' : ((e && e.error) || 'Reload the page.')));
        view.replaceChildren(box);
      });
    },
    leave: leave
  });

  function leave() {
    var st = S;
    if (!st) return;
    clearTimeout(st.timer);
    if (dirty(st)) save(st, true);       // leaving for another page: saved on the way out (S is cleared below)
    status(st, '');
    S = null;
    window.removeEventListener('pagehide', st.onHide);
    document.removeEventListener('visibilitychange', st.onVis);
    if (st.w) st.w.destroy();
    delete DK.docView.dataset.notesDrawn;
    DK.docView.replaceChildren();
  }
})();
