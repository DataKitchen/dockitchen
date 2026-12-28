/* Human review before publishing (0.7, app/api/review.py). Team servers only: on a laptop server the API says
   team: false and nothing here shows.

   DK.humanReview.section(p) -> node: the "Human review" part at the top of the Publish box (publish.js), from
   p.hr (GET /api/docs/<doc>/human-review, loaded with the box):
     - no request open: the last answer or "needs a review" line, and "Ask for a review…" (who, which destination,
       due date, a note; the Publish box's notes go with it, so the yes covers them);
     - the person asked: "Waiting for <name>", with Cancel the request and Ask someone else;
     - anyone else signed in: the request, and Accept, Accept and publish, Ask for changes (a note, sent back as a
       comment). The reviewer reads the current version; a typo is fixed on the canvas (click the paragraph, change
       it, Rebuild: a hand edit, no model call), and the box then offers the new version to accept.
   DK.humanReview.waiting(main, before): the Documents page's "Waiting for you" list with its count, from GET
   /api/reviews/waiting; Review… opens the document with its Publish box open (?review=1).
   Every text from the server goes in through DK.el (textContent). */
(function () {
  'use strict';
  var DK = window.DK, el = DK.el;
  var F = {};        // the open form per document, kept across the box's redraws: {doc, ask, to, reviewer, due, note, changes}

  function enc(s) { return encodeURIComponent(s); }
  function base(doc) { return '/api/docs/' + enc(doc) + '/human-review'; }
  function form(doc) { if (F.doc !== doc) F = { doc: doc }; return F; }

  function load(doc) {
    return DK.api(base(doc)).then(function (hr) { return hr; }, function () { return null; });
  }

  function field(label, input) {
    var l = el('label', 'hr-f'); l.append(el('b', null, label), input); return l;
  }

  function lineFor(st) {
    if (!st) return null;
    var p = el('p', 'hr-state hr-' + st.kind, st.word + (st.at ? ' on ' + st.at : '') + (st.kind === 'changes' && st.note ? ': ' + st.note : '.'));
    p.setAttribute('role', 'status');
    return p;
  }

  function post(p, path, body, done) {
    p.hrBusy = true; p.hrError = null; p.redraw();
    return DK.api(base(p.doc) + path, { method: 'POST', body: body || {} }).then(function (out) {
      p.hrBusy = false; F = { doc: p.doc };
      if (done) done(out);
      p.reload();
    }, function (e) {
      p.hrBusy = false; p.hrError = (e && e.error) || 'That did not work. Try again.'; p.redraw();
    });
  }

  function askForm(p, hr) {
    var f = form(p.doc), box = el('div', 'hr-ask');
    var who = el('select'); who.dataset.f = 'hr-reviewer'; who.id = 'hr-reviewer';
    var none = el('option', null, 'Pick a person'); none.value = ''; who.append(none);
    (p.hrPeople || []).forEach(function (x) {
      var o = el('option', null, x.name); o.value = x.id; if (x.id === f.reviewer) o.selected = true; who.append(o);
    });
    who.onchange = function () { f.reviewer = who.value; };
    var to = el('select'); to.dataset.f = 'hr-to'; to.id = 'hr-to';
    var cur = f.to || hr.default_to || (p.info && p.choice) || (hr.destinations[0] && hr.destinations[0].name);
    hr.destinations.forEach(function (d) {
      var o = el('option', null, d.label + (d.requires_acceptance ? ' (needs a yes)' : '')); o.value = d.name;
      if (d.name === cur) o.selected = true; to.append(o);
    });
    f.to = to.value; to.onchange = function () { f.to = to.value; };
    var due = el('input'); due.type = 'date'; due.dataset.f = 'hr-due'; due.value = f.due || '';
    due.oninput = function () { f.due = due.value; };
    var note = el('textarea'); note.dataset.f = 'hr-note'; note.placeholder = 'What to look at (optional)'; note.value = f.note || '';
    note.oninput = function () { f.note = note.value; };
    box.append(field('Who reviews it', who), field('Where it will be published', to), field('Due (optional)', due), field('Note', note),
      el('p', 'swhelp', 'The post is not published live until they accept it or you cancel. What you type in Notes at the bottom of this box (slug, tags…) goes with the request: the yes covers it.'));
    var row = el('div', 'row'), send = el('button', 'btn pri', 'Ask for the review'), no = el('button', 'btn', 'Cancel');
    send.type = no.type = 'button'; send.dataset.f = 'hr-send'; send.disabled = !!p.hrBusy;
    send.onclick = function () {
      if (!f.reviewer) { p.hrError = 'Pick who reviews it.'; p.redraw(); return; }
      post(p, '', { reviewer: f.reviewer, to: f.to, due: f.due || undefined, note: f.note || undefined, notes: p.notes || undefined });
    };
    no.onclick = function () { F = { doc: p.doc }; p.redraw(); };
    row.append(send, no); box.append(row);
    return box;
  }

  function mine(p, hr) {
    var r = hr.request, f = form(p.doc), box = el('div', 'hr-mine');
    box.append(el('p', 'hr-state hr-waiting', 'Waiting for ' + r.reviewer + '\u2019s review' + (r.due ? ', due ' + r.due : '') + ', for ' + r.to_label + '.'));
    var row = el('div', 'row'), cancel = el('button', 'btn', 'Cancel the request'), other = el('button', 'btn', 'Ask someone else…');
    cancel.type = other.type = 'button'; cancel.dataset.f = 'hr-cancel'; cancel.disabled = other.disabled = !!p.hrBusy;
    cancel.onclick = function () { post(p, '/' + enc(r.id) + '.cancel'); };
    other.onclick = function () { f.move = true; p.redraw(); };
    row.append(cancel, other); box.append(row);
    if (f.move) {
      var who = el('select'); who.dataset.f = 'hr-move-to';
      (p.hrPeople || []).filter(function (x) { return x.id !== r.reviewer_id; }).forEach(function (x) {
        var o = el('option', null, x.name); o.value = x.id; who.append(o);
      });
      var go = el('button', 'btn pri', 'Ask them'); go.type = 'button'; go.dataset.f = 'hr-move';
      go.onclick = function () { if (who.value) post(p, '/' + enc(r.id) + '.move', { reviewer: who.value }); };
      box.append(field('Who reviews it instead', who), go);
    }
    return box;
  }

  function answer(p, hr) {
    var r = hr.request, f = form(p.doc), box = el('div', 'hr-answer');
    // the version the reviewer read is the one from when the panel opened: a reload after the author's edit never
    // moves it, so an Accept never covers text they did not read (the server refuses the old version: 409)
    if (!f.version || f.req !== r.id) { f.version = hr.version; f.req = r.id; }
    var you = hr.me && r.reviewer_id === hr.me;
    box.append(el('p', 'hr-state hr-waiting', r.asked_by + ' asked ' + (you ? 'you' : r.reviewer) + ' to review this before it is published to ' + r.to_label + (r.due ? ', due ' + r.due : '') + '.'));
    if (hr.version !== f.version) {
      var moved = el('p', 'err hr-moved', 'The post changed since you opened it. Read it again.');
      moved.setAttribute('role', 'alert'); moved.dataset.f = 'hr-moved';
      var again = el('button', 'btn sm', 'I read the new version'); again.type = 'button'; again.dataset.f = 'hr-reread';
      again.onclick = function () { f.version = hr.version; p.hrError = null; p.redraw(); };
      moved.append(' ', again); box.append(moved);
    }
    if (r.note) box.append(el('blockquote', 'hr-note', r.note));
    var keys = Object.keys(r.settings || {});
    if (keys.length) box.append(el('p', 'swhelp', 'Publish settings: ' + keys.map(function (k) { return k + ': ' + r.settings[k]; }).join(', ')));
    box.append(el('p', 'swhelp', 'You are reading the current version. To fix a typo first, click the paragraph on the canvas, change it and Rebuild (a hand edit, no model call); then accept here.'));
    var row = el('div', 'row hr-choices');
    var ok = el('button', 'btn', 'Accept'), okpub = el('button', 'btn pri', 'Accept and publish'), ch = el('button', 'btn', 'Ask for changes…');
    ok.type = okpub.type = ch.type = 'button';
    ok.dataset.f = 'hr-accept'; okpub.dataset.f = 'hr-accept-publish'; ch.dataset.f = 'hr-changes';
    ok.disabled = okpub.disabled = ch.disabled = !!p.hrBusy;
    ok.onclick = function () { post(p, '/' + enc(r.id) + '.accept', { version: f.version }); };
    okpub.onclick = function () { post(p, '/' + enc(r.id) + '.accept', { version: f.version, publish: true }); };
    ch.onclick = function () { f.changes = true; p.redraw(); var t = p.node.querySelector('[data-f="hr-change-note"]'); if (t) t.focus(); };
    row.append(ok, okpub, ch); box.append(row);
    if (f.changes) {
      var note = el('textarea'); note.dataset.f = 'hr-change-note'; note.value = f.note || ''; note.placeholder = 'What to change';
      note.oninput = function () { f.note = note.value; };
      var send = el('button', 'btn pri', 'Send it back'); send.type = 'button'; send.dataset.f = 'hr-change-send';
      send.onclick = function () {
        if (!(f.note || '').trim()) { p.hrError = 'Say what to change.'; p.redraw(); return; }
        post(p, '/' + enc(r.id) + '.changes', { version: f.version, note: f.note });
      };
      box.append(field('Your note (it becomes a comment on the draft)', note), send);
    }
    return box;
  }

  function section(p) {
    var hr = p.hr;
    if (!hr || !hr.team) return null;
    var box = el('section', 'hr'), f = form(p.doc);
    box.append(el('h3', null, 'Human review'));
    if (hr.request && hr.mine) box.append(mine(p, hr));
    else if (hr.request && hr.can_answer) box.append(answer(p, hr));
    else if (hr.request) box.append(el('p', 'hr-state hr-waiting', 'Waiting for ' + hr.request.reviewer + '\u2019s review.'));
    else {
      var st = lineFor(hr.state);
      if (st) box.append(st);
      if (f.ask) box.append(askForm(p, hr));
      else {
        var b = el('button', 'btn', 'Ask for a review…'); b.type = 'button'; b.dataset.f = 'hr-open';
        b.onclick = function () {
          f.ask = true;
          DK.api('/api/reviewers').then(function (x) { p.hrPeople = x.people || []; p.redraw(); }, function () { p.redraw(); });
        };
        box.append(b);
      }
    }
    if (p.hrError) { var e = el('p', 'err', p.hrError); e.setAttribute('role', 'alert'); box.append(e); }
    if (hr.request && (hr.mine) && !p.hrPeople) DK.api('/api/reviewers').then(function (x) { p.hrPeople = x.people || []; }, function () {});
    return box;
  }

  function waiting(main, before) {
    DK.api('/api/reviews/waiting').then(function (w) {
      var old = main.querySelector('.hr-waitlist');
      if (old) old.remove();
      if (!w || !w.count) return;
      var p = el('section', 'panel hr-waitlist');
      var h = el('h2', null, 'Waiting for you '), n = el('span', 'badge hr-count', String(w.count));
      n.setAttribute('aria-label', w.count + ' review' + (w.count === 1 ? '' : 's') + ' waiting');
      h.append(n); p.append(h);
      w.for_you.forEach(function (r) {
        var row = el('div', 'hr-row'), what = el('div', 'what');
        what.append(el('b', null, r.title || r.doc), el('span', null, ' \u00b7 ' + r.asked_by + ' asked you to review it for ' + r.to_label));
        row.append(what, el('div', 'meta', r.due ? 'due ' + r.due : 'no due date'));
        var b = el('a', 'btn', 'Review\u2026'); b.href = '/docs/' + enc(r.doc) + '?review=1';
        row.append(b); p.append(row);
      });
      main.insertBefore(p, before && before.parentNode === main ? before : main.firstChild);
    }, function () { /* no account or a laptop: no list */ });
  }

  DK.humanReview = { load: load, section: section, waiting: waiting };
})();
