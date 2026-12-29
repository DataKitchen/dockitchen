/* The canvas's way back to the notes (Step 2.6, plan B17, Task 48c).

   The flow's first box, the brief (`<step>-brief`, or `seed-brief` before any draft), takes the face of a Notes card:
   "NOTES" (and "changed" in amber when the notes changed after the first draft), the working title, the notes' first
   ~140 characters, "Template: <label>" and the picked angle, and Edit notes, a link to /docs/<doc>/notes. The box is
   still the brief: pressing it opens the text panel on its Seed and Prompt sent tabs, as before.

   When the notes changed after the draft (data.json `notes.changed`, the test that dashes the steps "made with the
   earlier brief"), a bar at the bottom of the canvas (#dk-notesbar) says so: "Your notes changed after this draft.
   N steps are out of date." with Review the notes (the Notes view) and Redraft (the host's `redraft` action: the
   plan and its model calls in the app's confirm first, then the replay as a job). The canvas redraws its cards
   whenever it lays out again (a refresh, folding the history), so the face is put back on each new brief card. */
(function () {
  'use strict';
  var cv = window.DKCanvas;
  if (!cv || document.documentElement.dataset.host !== 'app') return;
  var D = null;
  var world = document.getElementById('world'), vp = document.getElementById('vp');
  if (!world || !vp) return;

  function host() { return window.__DK_HOST__ || null; }
  function mk(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
  function notesPath() { return '/docs/' + encodeURIComponent(D.doc) + '/notes'; }
  function plural(n, w) { return n + ' ' + w + (n === 1 ? ' is' : 's are'); }

  // a link that opens a page of the app in the app (its own router), not inside this frame
  function appLink(text, cls) {
    var a = mk('a', cls, text);
    a.href = notesPath(); a.target = '_top';
    a.addEventListener('click', function (e) {
      e.stopPropagation();
      var P = null;
      try { P = window.parent !== window ? window.parent.DK : null; } catch (err) { P = null; }
      if (P && P.go && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)) { e.preventDefault(); P.go(a.getAttribute('href')); }
    });
    a.addEventListener('keydown', function (e) { e.stopPropagation(); });     // Enter follows the link, not the box
    a.addEventListener('pointerdown', function (e) { e.stopPropagation(); });  // no pan starts on it
    return a;
  }

  function face(card) {
    var n = D.notes;
    card.classList.add('dk-notes');
    card.dataset.dkNotes = n.changed ? 'changed' : 'same';
    var hd = mk('div', 'dkn-hd'), label = mk('span', 'dkn-label', 'Notes');
    hd.append(label);
    if (n.changed) hd.append(mk('span', 'dkn-changed', 'changed'));
    var title = mk('p', 'dkn-title', n.title || D.title || D.doc);
    var body = mk('p', 'dkn-text', n.excerpt || 'No notes yet.');
    var meta = [];
    if (n.template_label) meta.push('Template: ' + n.template_label);
    if (n.angle) meta.push('angle: ' + n.angle);
    var parts = [hd, title, body];
    if (meta.length) parts.push(mk('p', 'dkn-meta', meta.join(' · ')));
    parts.push(appLink('Edit notes', 'dkn-edit'));
    card.replaceChildren.apply(card, parts);
    card.setAttribute('aria-label', 'Notes' + (n.changed ? ', changed since the draft' : '') + ', ' + (n.title || D.doc) +
      '. Open to read the brief they make.');
  }

  function cards() {
    if (!D || !D.notes) return;
    var c = world.querySelector('.card[data-id$="-brief"]:not(.dk-notes)');
    if (c) face(c);
  }

  var heldBy = { doc: null, who: '' }, barSeq = 0;      // the newest claims answer (bar)
  function bar() {
    var old = document.getElementById('dk-notesbar');
    if (!D || !D.notes || !D.notes.changed) { if (old) old.remove(); return; }
    var b = old || mk('div', 'dk-notesbar');
    b.id = 'dk-notesbar'; b.setAttribute('role', 'region'); b.setAttribute('aria-label', 'Notes changed');
    var n = D.notes.stale_steps || 0;
    var line = mk('span', 'dknb-line', 'Your notes changed after this draft.' + (n ? ' ' + plural(n, 'step') + ' out of date.' : ''));
    var parts = [line, appLink('Review the notes', 'dknb-review')];
    var h = host();
    if (h && h.can && h.can('redraft')) {
      var go = mk('button', 'dknb-redraft', 'Redraft'); go.type = 'button';
      var said = mk('span', 'dknb-said'); said.setAttribute('role', 'status');
      // who else is working on the document (their claim), '' when no one. 0.7.2: a redraw (every live refresh) starts
      // from the last answer, so Redraft never shows on, and the claim line never blinks off, until the claims answer
      var held = heldBy.doc === D.doc ? heldBy.who : '', seq = ++barSeq;
      if (held) { go.disabled = true; go.dataset.claimed = held; said.textContent = held + ' is working on this document.'; }
      go.addEventListener('click', function () {
        go.disabled = true; said.textContent = '';
        h.act('redraft', {}).then(function (r) { said.textContent = (r && r.message) || ''; },
          function (e) { said.textContent = (e && e.error) || 'It did not run. Try again.'; })
          .then(function () { go.disabled = !!held; });
      });
      if (h.can('claims')) {      // someone else's claim: Redraft is off, and says whose (the server refuses it too)
        h.act('claims', {}).then(function (r) {
          var c = ((r && r.claims) || []).filter(function (x) { return x && x.doc === D.doc && !x.expired; })[0];
          var who = c && c.who && c.who !== h.user ? c.who : '';
          if (seq === barSeq) heldBy = { doc: D.doc, who: who };      // an older bar's late answer is not the newest
          if (who) {
            held = who; go.disabled = true; go.dataset.claimed = held;
            said.textContent = held + ' is working on this document.';
          } else if (held) {     // the claim this bar started from has ended
            held = ''; go.disabled = false; delete go.dataset.claimed; said.textContent = '';
          }
        }, function () { /* no claim line: the server decides */ });
      }
      parts.push(go, said);
    }
    b.replaceChildren.apply(b, parts);
    if (old) return;
    ['pointerdown', 'wheel', 'dblclick'].forEach(function (t) { b.addEventListener(t, function (e) { e.stopPropagation(); }); });
    vp.append(b);
  }

  cv.on('data', function (d) { D = d; cards(); bar(); });
  new MutationObserver(cards).observe(world, { childList: true });
})();
