/* The text panel's claim line and comment threads (Step 2.5, Task 10), inside the canvas frame in the app.

   panel-top:      "<who> is working on this until HH:MM" with Unclaim (your own claim), or Claim when no one is.
   panel-comments: the threads on the open box's step. The canvas's own inline note is the comment (its author, time
                   and body, and its DKCanvas.commentActions buttons); a thread here shows only what it is on
                   ("On p3 · author"), the replies, then Reply and Resolve; a resolved comment has "Try again…"
                   (0.6.2): a hint, what to do differently, opens it again for the next Rebuild. A comment the canvas draws nowhere in
                   this box (on the whole brief, on another box of the step) shows its body and its comment actions
                   in its thread instead.
   Everything goes through the host (window.__DK_HOST__.act: claims, claim, unclaim, comment.reply, comment.resolve,
   comment.reopen);
   the comments are the list the canvas last asked the host for (the app's `comments` event). Workspace text only ever
   goes in through textContent. This file runs before host.js, so the host is read when it is needed. */
(function () {
  'use strict';
  var cv = window.DKCanvas;
  if (!cv || document.documentElement.dataset.host !== 'app') return;
  var P = null;
  try { if (window.parent !== window && window.parent.DK) P = window.parent.DK; } catch (e) { P = null; }
  if (!P) return;

  var open = null;           // the open box: {node, step}
  var list = null;           // the document's comments (CLI objects), the last list
  var claimRow;              // this document's claim, null when none; undefined until the first answer
  var replying = null;       // the comment id whose reply form is open
  var retrying = null;       // the comment id whose "Try again…" form is open

  function host() { return window.__DK_HOST__ || null; }
  function can(name) { var h = host(); return !!(h && h.can && h.can(name)); }
  function act(name, payload) { var h = host(); return h ? h.act(name, payload || {}) : Promise.reject({ error: 'no host' }); }
  function me() { var h = host(); return (h && h.user) || ''; }
  function docName() { var c = cv.current(); return c && c.doc; }
  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
  function btn(text, cls, run) { var b = el('button', 'btn sm' + (cls ? ' ' + cls : ''), text); b.type = 'button'; b.onclick = run; return b; }

  // DKCanvas.commentActions buttons ("Make this a rule" and the like) show once per comment: on the canvas's inline
  // note when it draws one (ruling, 2026-12-13), else on the thread here (Task 16). The canvas keeps its list to itself,
  // so this file records each action as it is added (it runs before the other canvas scripts).
  var ACTS = [];
  var addAction = cv.commentActions && cv.commentActions.add;
  if (addAction) {
    cv.commentActions.add = function (a) {
      if (a && a.label && typeof a.run === 'function') ACTS.push(a);
      addAction.call(cv.commentActions, a);
      if (open && list) draw();
    };
  }
  // the canvas's inline note for comment `id` in the open box (flow_canvas.html marks each with data-cid)
  function drawnInline(id) {
    var body = document.getElementById('ibody');
    if (!body) return false;
    return [].some.call(body.querySelectorAll('.cm[data-cid]'), function (n) { return n.dataset.cid === id; });
  }

  function clock(d) { return d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }); }
  function day(d) { return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }); }
  function when(iso) { var d = new Date(iso); return isNaN(d) ? '' : day(d) + ', ' + clock(d); }
  function until(iso) {
    var d = new Date(iso);
    if (isNaN(d)) return '';
    return d.toDateString() === new Date().toDateString() ? clock(d) : day(d) + ', ' + clock(d);
  }
  function who(name) { return name && name === me() ? 'You' : (name || 'Someone'); }

  // ---- the claim line ----
  function drawClaim() {
    var slot = cv.slot('panel-top');
    var c = claimRow && !claimRow.expired ? claimRow : null;
    if (claimRow === undefined || (!c && !can('claim'))) { slot.replaceChildren(); return; }
    var line = el('div', 'dkclaim');
    line.setAttribute('role', 'status');
    if (c) {
      line.append(el('span', 'dkclaimtext', (c.who || 'Someone') + ' is working on this until ' + until(c.expires)));
      if (c.who === me() && can('unclaim')) line.append(btn('Unclaim', '', function () { change('unclaim', this); }));
    } else {
      line.append(el('span', 'dkclaimtext', 'No one is working on this.'));
      line.append(btn('Claim', '', function () { change('claim', this); }));
    }
    slot.replaceChildren(line);
  }
  function change(name, b) {
    b.disabled = true;
    act(name, {}).then(loadClaim, function (e) {
      b.disabled = false;
      var err = el('span', 'dkerr', (e && e.error) || 'It did not work. Try again.');
      if (b.parentNode) b.parentNode.append(err);
    });
  }
  function loadClaim() {
    if (!can('claims')) { claimRow = undefined; drawClaim(); return Promise.resolve(); }
    var doc = docName();
    return act('claims', {}).then(function (r) {
      if (doc !== docName()) return;
      claimRow = ((r && r.claims) || []).filter(function (c) { return c && c.doc === doc; })[0] || null;
      drawClaim();
    }, function () { /* no line */ });
  }

  // ---- the threads ----
  function draw() {
    var slot = cv.slot('panel-comments');
    if (!open || !list) { slot.replaceChildren(); return; }
    var tops = list.filter(function (c) { return c.step === open.step && !c.thread_parent; });
    if (!tops.length) { slot.replaceChildren(); return; }
    tops.sort(function (a, b) {
      var ra = a.status === 'resolved', rb = b.status === 'resolved';
      return ra !== rb ? (ra ? 1 : -1) : String(a.created_at || '').localeCompare(String(b.created_at || ''));
    });
    var sec = el('section', 'dkthreads');
    sec.setAttribute('aria-label', 'Comments on this step');
    var n = tops.filter(function (c) { return c.status !== 'resolved'; }).length;
    sec.append(el('h3', null, 'Comments on this step' + (n ? ' (' + n + ' open)' : '')));
    tops.forEach(function (c) { sec.append(thread(c, drawnInline(c.id))); });
    var focus = document.activeElement && slot.contains(document.activeElement) ? document.activeElement.dataset.k : null;
    slot.replaceChildren(sec);
    if (focus) { var f = slot.querySelector('[data-k="' + focus + '"]'); if (f) f.focus(); }
  }

  function thread(c, inline) {
    var done = c.status === 'resolved';
    var d = el('div', 'cm dkthread' + (done ? ' done' : ''));
    d.dataset.id = c.id;
    d.dataset.inline = inline ? '1' : '';
    // the comment itself is the canvas's inline note: here only what it is on, then the replies and the buttons; when
    // the canvas draws it nowhere in this box, its body and its comment actions too
    d.setAttribute('aria-label', 'Comment by ' + who(c.author) + ', ' + when(c.created_at));
    d.append(el('div', 'who', 'On ' + (c.target || 'the whole text') + ' · ' + who(c.author) + (inline ? '' : ' · ' + when(c.created_at)) + (done ? ' · resolved' : '')));
    if (!inline) d.append(el('p', 'dkbody', String(c.body || '')));
    if (c.hint) d.append(el('p', 'dkhint', 'Try again: ' + String(c.hint)));
    list.filter(function (r) { return r.thread_parent === c.id; })
      .sort(function (a, b) { return String(a.created_at || '').localeCompare(String(b.created_at || '')); })
      .forEach(function (r) {
        var rr = el('div', 'dkreply');
        rr.append(el('div', 'who', who(r.author) + ' · ' + when(r.created_at)), el('p', null, String(r.body || '')));
        d.append(rr);
      });
    var acts = el('div', 'dkacts');
    if (!done && can('comment.reply')) { var rb = btn('Reply', '', function () { replying = c.id; draw(); }); rb.dataset.k = 'reply-' + c.id; acts.append(rb); }
    if (!done && can('comment.resolve')) {
      var sb = btn('Resolve', '', function () {
        sb.disabled = true;
        act('comment.resolve', { id: c.id }).then(function () { return cv.refresh(); }, function (e) { sb.disabled = false; fail(acts, e); });
      });
      sb.dataset.k = 'resolve-' + c.id; acts.append(sb);
    }
    if (done && can('comment.reopen')) {
      var tb = btn('Try again…', '', function () { retrying = c.id; replying = null; draw(); });
      tb.dataset.k = 'retry-' + c.id; acts.append(tb);
    }
    if (!done && !inline) ACTS.forEach(function (a) {
      acts.append(btn(a.label, '', function () { try { a.run(c); } catch (e) { if (window.console) console.error(e); } }));
    });
    if (acts.childNodes.length) d.append(acts);
    if (replying === c.id && !done) d.append(replyForm(c));
    if (retrying === c.id && done) d.append(retryForm(c));
    return d;
  }

  function fail(where, e) {
    var old = where.querySelector('.dkerr'); if (old) old.remove();
    where.append(el('span', 'dkerr', 'Not saved: ' + ((e && e.error) || 'try again.')));
  }

  function replyForm(c) {
    var f = el('form', 'cform dkrform'), ta = el('textarea');
    ta.rows = 3; ta.setAttribute('aria-label', 'Reply to ' + who(c.author)); ta.placeholder = 'Your reply';
    var row = el('div', 'row'), msg = el('span', null, '');
    var no = btn('Cancel', '', function () { replying = null; draw(); });
    var go = el('button', 'btn sm pri', 'Save reply'); go.type = 'submit';
    row.append(msg, no, go); f.append(ta, row);
    f.addEventListener('submit', function (e) {
      e.preventDefault();
      var text = ta.value.trim(); if (!text) return;
      go.disabled = true; go.textContent = 'Saving…';
      act('comment.reply', { id: c.id, body: text }).then(function () { replying = null; return cv.refresh(); }, function (err) {
        go.disabled = false; go.textContent = 'Save reply'; msg.textContent = 'Not saved: ' + ((err && err.error) || 'try again.');
      });
    });
    setTimeout(function () { if (ta.isConnected) ta.focus(); }, 0);
    return f;
  }

  // "Try again…" (0.6.2): the hint goes with the comment, which is open again; the next Rebuild applies both
  function retryForm(c) {
    var f = el('form', 'cform dkrform'), ta = el('textarea');
    ta.rows = 3; ta.setAttribute('aria-label', 'What to do differently this time'); ta.placeholder = 'What to do differently this time';
    var row = el('div', 'row'), msg = el('span', null, '');
    var no = btn('Cancel', '', function () { retrying = null; draw(); });
    var go = el('button', 'btn sm pri', 'Try again'); go.type = 'submit';
    row.append(msg, no, go); f.append(ta, row);
    f.addEventListener('submit', function (e) {
      e.preventDefault();
      var text = ta.value.trim(); if (!text) return;
      go.disabled = true; go.textContent = 'Saving…';
      act('comment.reopen', { id: c.id, hint: text }).then(function () { retrying = null; return cv.refresh(); }, function (err) {
        go.disabled = false; go.textContent = 'Try again'; msg.textContent = 'Not saved: ' + ((err && err.error) || 'try again.');
      });
    });
    setTimeout(function () { if (ta.isConnected) ta.focus(); }, 0);
    return f;
  }

  // the canvas redraws the open box after a new comment list: each thread follows whether its comment is drawn inline
  function follow() {
    var slot = cv.slot('panel-comments');
    if (!slot || !list || replying || retrying) return;
    var stale = [].some.call(slot.querySelectorAll('.dkthread'), function (t) { return (t.dataset.inline === '1') !== drawnInline(t.dataset.id); });
    if (stale) draw();
  }
  var ib = document.getElementById('ibody');
  if (ib && window.MutationObserver) new MutationObserver(follow).observe(ib, { childList: true });

  // ---- wiring ----
  cv.on('panel-open', function (e) {
    var moved = !open || open.step !== e.step;
    open = { node: e.node, step: e.step };
    if (moved) { replying = null; retrying = null; }
    draw();
    if (claimRow === undefined) loadClaim(); else drawClaim();
  });
  cv.on('panel-close', function () { open = null; replying = null; retrying = null; });
  cv.on('data', function () { loadClaim(); });
  function onComments(d) {
    if (!d || d.doc !== docName()) return;
    list = (d.comments || []).filter(function (c) { return c && typeof c === 'object'; });
    if (!replying && !retrying) draw();
  }
  P.on('comments', onComments);
  window.addEventListener('pagehide', function () { P.off('comments', onComments); });
})();
