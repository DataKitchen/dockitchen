/* The document view (Step 2.5, Task 4; Design calls 7-9): /docs/<doc> and /docs/<doc>/steps/<step>.

   The canvas (flow_canvas.html) runs in a same-origin frame at /docs/<doc>/canvas/; its static/canvas/host.js asks
   DK.canvasHost(window) for the bridge below. The top bar shows the title, the status chip, the action due now and
   "Publish…", all from GET /api/docs/<doc> (docstate), so the Documents status, the chip, the action and the panel
   the canvas opens on agree. A `doc` event for this document refreshes the bar and the canvas's data in place.

   The canvas host (window.__DK_HOST__ inside the frame):
     mode 'app', readOnly, readOnlyText, openOn {step, panel}, theme, wait ("Wait: <word>" while a job runs), user,
     imageMaker ({name, max_calls} or null), data() -> Promise<data.json>, onData(cb), onTheme(cb), can(name),
     act(name, payload) -> Promise<object>, attach(DKCanvas).
   act(name, payload) runs DK.hostActions[name](payload, {doc, state, canvas}); a name with no registered action makes
   can() false and the canvas hides its control. A handler resolves {cancelled: true} when the person cancels its own
   confirm (the canvas then keeps its unsent changes). Comment and claim names also need the document's
   comments_enabled / claims_enabled; a read-only document can only list.

   Two people (Step 2.6 Task 34): while a server job holds the document, the state's `busy` names it, and the bar shows
   "Bea (via Claude Code) is running a review" (#c-busy) with Rebuild shown but disabled and Publish disabled; the
   canvas's own buttons (Review) wait on host.wait. The person's unsent changes stay. A `job` event for this document
   refreshes it; a `job_finished` one also shows its line ("Owner's Rebuild finished: the document has a new draft",
   #c-done) until the page is left or another job starts.

   On a team server the bar also has "Ask for a review…" (0.7.1) beside Publish…, for a person who can ask (signed in,
   no request open: GET /api/docs/<doc>/human-review's can_ask, loaded with the state): it opens the Publish box with
   its Ask form open (review.js). DK.docShowStep(doc, step) opens the canvas on that step's draft card once the
   canvas has the newest data (after an Accept: the version accepted).

   The bar also carries the document's view tabs, Notes · Canvas · Read, with Canvas current (DK.docViews,
   static/pages/docviews.js; Task 48c); the Notes tab's dot comes from the canvas data's `notes.changed`. */
(function () {
  'use strict';
  var DK = window.DK, el = DK.el;
  var S = null;           // the open document: {doc, step, state, frame, canvas, changes, host, ...}
  function isRead(name) { return name === 'comment.list' || name === 'claims'; }   // allowed on a read-only document

  function enc(s) { return encodeURIComponent(s); }
  // a registered action: an own property that is a function (never one inherited, like `constructor`)
  function handler(name) {
    var A = DK.hostActions;
    return typeof name === 'string' && Object.prototype.hasOwnProperty.call(A, name) && typeof A[name] === 'function' ? A[name] : null;
  }
  function canvasOf(st) { return st && st.canvas; }

  function can(st, name) {
    if (!st || !st.state || st.state.key === 'broken' || !handler(name)) return false;
    if (/^comment\./.test(name) && !st.state.comments_enabled && !isRead(name)) return false;
    if (/^(claim|unclaim|claims)$/.test(name) && !st.state.claims_enabled && !isRead(name)) return false;
    if (name === 'image.make' && !st.state.image_maker) return false;     // Make image needs the document's maker (2026-12-14)
    return !st.state.read_only || !!isRead(name);
  }

  function makeHost(st) {
    var dataCbs = [], themeCbs = [];
    var host = {
      mode: 'app', readOnly: false, readOnlyText: '', imageMaker: null, openOn: { step: st.step, panel: st.step ? 'text' : 'diagram' },
      theme: DK.theme.get(), wait: '', user: '',
      data: function () { return st.ready.then(function () { return DK.api(canvasBase(st) + 'data.json'); }); },
      onData: function (cb) { dataCbs.push(cb); },
      onTheme: function (cb) { themeCbs.push(cb); },
      can: function (name) { return can(st, name); },
      act: function (name, payload) {
        if (!can(st, name)) return Promise.reject({ error: 'This build of the app cannot do that.' });
        // D1a: while a job runs on the document, no action that makes steps starts from here (comments, claims and
        // the Publish box's own Wait stay; text edits wait as unsent changes for the next Rebuild)
        if (host.wait && !/^(comment\.\w+|claims?|unclaim|publish)$/.test(name)) {
          return Promise.reject({ error: 'Another job is still running on this document. Wait for it to finish; progress is in Jobs.' });
        }
        var fn = handler(name);
        return Promise.resolve().then(function () {
          return fn(Object.assign({}, payload || {}), { doc: st.doc, state: st.state, canvas: st.canvas });
        }).then(function (r) { return r && typeof r === 'object' ? r : {}; });
      },
      attach: function (cv) {
        st.canvas = cv;
        // a canvas whose frame has left the page (or was replaced) no longer speaks for the bar: its late answers
        // (the comment list it asked for on load lands after) would put this document's bar back over another's
        var mine = function () { return S === st && st.canvas === cv && !!st.frame && st.frame.isConnected; };
        cv.on('data', function (d) {
          if (!mine()) return;
          st.hasPublish = !!(d && (d.nodes || []).some(function (n) { return n.kind === 'publish'; }));
          st.notesChanged = !!(d && d.notes && d.notes.changed);      // the Notes tab's dot (Task 48c)
          bar(st);
        });
        cv.on('changes', function (c) { if (!mine()) return; st.changes = c; bar(st); });
        meta(st);
      }
    };
    host._data = dataCbs; host._theme = themeCbs;
    return host;
  }

  function canvasBase(st) { return '/docs/' + enc(st.doc) + '/canvas/'; }

  // ---- the state: top bar, the host's view of it, the canvas's bottom-bar meta ----
  function loadState(st) {
    var q = st.step ? '?step=' + enc(st.step) : '', n = st.stateSeq = (st.stateSeq || 0) + 1;
    // 0.7.1: can_ask, for the top bar's Ask for a review…; off a team server once is enough (it never becomes one)
    var hr = DK.humanReview && !(st.hr && !st.hr.team) ? DK.humanReview.load(st.doc) : Promise.resolve(st.hr || null);
    return Promise.all([DK.api('/api/docs/' + enc(st.doc) + q), hr]).then(function (both) {
      var s = both[0];
      if (S !== st) return s;
      if (n >= (st.stateShown || 0)) st.hr = both[1];
      // loads overlap (a comment's refresh, then a job's end): an answer older than one already shown is dropped, so
      // an ended job never comes back as running
      if (n < (st.stateShown || 0)) return st.state;
      st.stateShown = n;
      st.state = s;
      var h = st.host;
      h.readOnly = !!s.read_only; h.readOnlyText = s.read_only ? s.guide : '';
      h.imageMaker = s.image_maker || null;      // {name, max_calls}: Make image's "Up to N model calls" (2026-12-14)
      h.openOn = s.open_on || { step: null, panel: 'diagram' };
      h.wait = s.key === 'running' ? 'Wait: ' + s.word : '';
      if (st.canvas && st.canvas.waitChanged) st.canvas.waitChanged();     // D1a: the canvas locks or unlocks
      document.title = (s.title || st.doc) + ' · DocKitchen';
      bar(st); meta(st);
      return s;
    });
  }

  function actionFor(st) {
    var s = st.state, a = s && s.action;
    if (s && s.busy && !s.read_only && handler('rebuild')) {     // a job holds it: Rebuild shows, and waits
      var rf = handler('rebuild'), lab = typeof rf.label === 'function' ? rf.label(s, (st.changes && st.changes.counts) || null) : null;
      return { label: (lab && lab.label) || 'Rebuild', primary: false, disabled: s.busy.activity || true, run: function () {} };
    }
    if (!a || s.read_only || !handler(a.key)) return null;
    var run = function () { var cv = canvasOf(st); if (cv) cv.send(a.key); else st.host.act(a.key, {}).catch(function () {}); };
    // the action's own label hook (Task 10's rebuild: "Rebuild (N changes)" from the canvas's unsent changes)
    var fn = handler(a.key), own = typeof fn.label === 'function' ? fn.label(s, (st.changes && st.changes.counts) || null) : null;
    if (own) return { label: own.label, primary: !!own.primary, disabled: own.disabled || false, run: run };
    return { label: a.label, primary: a.primary, disabled: a.enabled ? false : (a.title || true), run: run };
  }

  function bar(st) {
    if (S !== st || !st.state) return;
    var s = st.state, pub = st.hasPublish && can(st, 'publish') && s.key !== 'brief';
    var ask = !!(pub && st.hr && st.hr.team && st.hr.can_ask);        // a team server, someone who can ask (0.7.1)
    if (DK.docViews) DK.docViews.set(st.doc, 'canvas', { changed: st.notesChanged });     // Notes · Canvas · Read
    DK.docbar.set({
      title: s.title || st.doc,
      status: { word: s.word, tone: s.tone },
      action: actionFor(st),
      publish: { visible: !!pub, label: 'Publish…', primary: s.key === 'changed', disabled: s.busy ? (s.busy.activity || true) : s.key === 'running' ? 'Wait: ' + s.word : false,
        run: function () { st.host.act('publish', {}).catch(function (e) { if (window.console) console.warn(e); }); } },
      ask: { visible: ask, disabled: s.busy ? (s.busy.activity || true) : false,
        run: function () { st.host.act('publish', { ask: true }).catch(function (e) { if (window.console) console.warn(e); }); } }
    });
    var ro = document.getElementById('c-ro');
    if (s.read_only) {
      if (!ro) { ro = el('span', 'jprog roline'); ro.id = 'c-ro'; var chip = document.getElementById('c-status'); chip.parentNode.insertBefore(ro, chip.nextSibling); }
      ro.textContent = s.guide; ro.title = s.guide;
    } else if (ro) ro.remove();
    line('c-busy', s.busy ? s.busy.activity : '');
    if (s.busy) line('c-done', '');       // a job runs again: the last one's notice is old news
  }

  // a line beside the status chip (#c-busy: who is running what; #c-done: a job on this document finished)
  function line(id, text) {
    var n = document.getElementById(id);
    if (!text) { if (n) n.remove(); return; }
    if (!n) {
      n = el('span', 'jprog roline ' + (id === 'c-done' ? 'doneline' : 'busyline')); n.id = id;
      n.setAttribute('role', 'status');
      var chip = document.getElementById('c-status'), after = document.getElementById(id === 'c-done' ? 'c-busy' : 'c-ro') || chip;
      chip.parentNode.insertBefore(n, after.nextSibling);
    }
    n.textContent = text; n.title = text;
  }

  function when(iso) {
    var d = new Date(iso);
    if (isNaN(d)) return '';
    return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) + ', ' + d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  }

  function meta(st) {   // "<template> · <last step> · <n> words · Changed by <who>, <when>" in the canvas's bottom bar
    var cv = canvasOf(st), s = st.state;
    if (!cv || !s) return;
    var box = cv.slot('footer-meta'), doc = box.ownerDocument, parts = [];
    if (s.template) parts.push(s.template);
    if (s.last_step && s.last_step.label) parts.push(s.last_step.label);
    if (typeof s.words === 'number') parts.push(s.words.toLocaleString('en-US') + ' words');
    var w = s.changed_at ? when(s.changed_at) : '';
    if (s.changed_by || w) parts.push('Changed' + (s.changed_by ? ' by ' + s.changed_by : '') + (w ? (s.changed_by ? ', ' : ' ') + w : ''));
    box.replaceChildren.apply(box, parts.map(function (t) { var sp = doc.createElement('span'); sp.textContent = t; return sp; }));
    box.title = parts.join(' · ');
  }

  // ---- live: a doc event for this document refreshes the bar and the canvas's data, without a reload ----
  // Refreshes overlap (a job's end, a publish, a comment): only the newest one's data reaches the canvas, so an older
  // answer that lands late never puts stale data back. DK.docRefreshes() is how many are in flight (the tests wait on 0).
  var refreshSeq = 0, refreshing = 0;
  DK.docRefreshes = function () { return refreshing; };
  function refresh(st) {
    var n = ++refreshSeq;
    refreshing++;
    return loadState(st).then(function () {
      if (S !== st || !st.host._data.length || n !== refreshSeq) return;
      return DK.api(canvasBase(st) + 'data.json').then(function (d) {
        if (S !== st || n !== refreshSeq) return;
        st.host._data.slice().forEach(function (cb) { try { cb(d); } catch (e) { if (window.console) console.error(e); } });
      });
    }).catch(function (e) { if (window.console) console.warn(e); }).then(function () { refreshing--; });
  }

  // open the canvas on `step`'s draft card once it has the newest data (0.7.1: after an Accept, the version accepted).
  // A later refresh keeps the card open: the canvas keeps its open box while the state's open_on stays the same.
  // Refreshes overlap: when a newer one (a live event for the same change) started while ours ran, only its data
  // reaches the canvas, and it may move the canvas to the newest card. So wait for the newest refresh, then open.
  DK.docShowStep = function (doc, step) {
    var st = S;
    if (!st || st.doc !== doc || !step) return;
    st.showStep = step;
    refresh(st).then(function wait() {
      if (S !== st || st.showStep !== step) return;
      if (refreshing) return new Promise(function (r) { setTimeout(r, 50); }).then(wait);   // a newer one runs
      st.showStep = null;
      if (st.canvas && st.canvas.open) st.canvas.open(step);
    });
  };

  // the frame asks for its host; any other window (a stale frame) gets none
  DK.canvasHost = function (win) {
    return S && S.frame && S.frame.contentWindow === win ? S.host : null;
  };

  function failed(view, st, e) {
    if (S !== st) return;
    var missing = e && e.status === 404;
    var box = el('div', 'ac docmiss');
    box.append(DK.emptyState(missing ? 'No such document' : 'This document could not be opened',
      missing ? 'It is not in this workspace. Open Documents to pick one.' : ((e && e.error) || 'Reload the page.')));
    view.replaceChildren(box);
    DK.docbar.set({ title: st.doc, status: null, action: null, publish: null, ask: null });
  }

  DK.page('doc', {
    match: /^\/docs\/([^/]+)(?:\/steps\/([^/]+))?\/?$/,
    tab: 'documents',
    docmode: true,
    live: false,
    title: function (p) { return p[0]; },
    render: function (main, params) {
      var view = DK.docView, st = { doc: params[0], step: params[1] || null, state: null, canvas: null, changes: null, hasPublish: false };
      if (S) leave();
      S = st;
      st.host = makeHost(st);
      DK.workspace().then(function (w) { st.host.user = (w && w.user) || ''; }, function () {});
      refreshing++;                        // the first load counts as a refresh in flight too (DK.docRefreshes)
      st.ready = loadState(st);
      st.ready.then(function () { refreshing--; }, function () { refreshing--; });
      if (/[?&]review=1\b/.test(location.search)) {      // from "Waiting for you" (0.7): open the Publish box's review
        st.ready.then(function () { if (S === st && handler('publish')) st.host.act('publish', {}).catch(function () {}); });
      }
      st.ready.catch(function (e) { failed(view, st, e); });
      var frame = el('iframe', 'cv');
      frame.title = 'Document flow';
      frame.src = canvasBase(st);
      st.frame = frame;
      view.replaceChildren(frame);
      if (DK.nextCard) DK.nextCard.place(view, frame);      // laptop, once anything is published (documents.js)
      if (DK.docViews) DK.docViews.set(st.doc, 'canvas', {});
      st.onDoc = function (d) {
        if (S !== st || !d || d.doc !== st.doc) return;
        refresh(st);
        if (DK.nextCard && st.frame.parentNode === view) DK.nextCard.refresh(view, st.frame);
      };
      st.onJob = function (d) { if (S === st && d && d.doc === st.doc) refresh(st); };
      st.onFinished = function (d) {
        if (S !== st || !d || d.doc !== st.doc) return;
        refresh(st).then(function () {
          if (S !== st) return;
          if (typeof d.line === 'string') line('c-done', d.line);
          if (st.canvas && st.canvas.jobEnded) st.canvas.jobEnded(d);       // D1a: the canvas says why it failed
        });
      };
      st.onTheme = function (t) { st.host.theme = t; st.host._theme.slice().forEach(function (cb) { try { cb(t); } catch (e) { /* a closed frame */ } }); };
      DK.on('doc', st.onDoc);
      DK.on('job', st.onJob);
      DK.on('job_finished', st.onFinished);
      DK.on('theme', st.onTheme);
    },
    leave: leave
  });

  function leave() {
    var st = S;
    if (!st) return;
    S = null;
    DK.off('doc', st.onDoc);
    DK.off('job', st.onJob);
    DK.off('job_finished', st.onFinished);
    DK.off('theme', st.onTheme);
    ['c-ro', 'c-busy', 'c-done'].forEach(function (id) { var n = document.getElementById(id); if (n) n.remove(); });
    if (st.frame) st.frame.remove();
  }
})();
