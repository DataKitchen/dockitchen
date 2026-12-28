/* Human review before publishing (0.7, app/api/review.py). Team servers only: on a laptop server the API says
   team: false and nothing here shows.

   DK.humanReview.section(p) -> node: the "Human review" part at the top of the Publish box (publish.js), from
   p.hr (GET /api/docs/<doc>/human-review, loaded with the box):
     - no request open: the last answer or "needs a review" line, and "Ask for a review…" (who, which destination,
       due date, a note; the Publish box's notes go with it, so the yes covers them);
     - the person asked: "Waiting for <name>", with Cancel the request and Ask someone else;
     - anyone else signed in: the request, and Accept, Accept and publish, Ask for changes (a note, sent back as a
       comment). The reviewer reads the current version. Fix a typo (0.7.1) edits one paragraph here: POST
       .../human-review/<id>.fix, the normal per-paragraph edit (a hand edit with their name, no model call, run as a
       job); once it has run the box moves the version it holds to the fix, but only for a fix that went straight on
       that version (`fixes[].after`, made by this person), so anyone else's edit still says "changed since you opened
       it". After an Accept the box closes and the canvas opens on the accepted version's draft card (DK.docShowStep,
       doc.js).
   DK.humanReview.startAsk(p): the Ask form, open (the top bar's "Ask for a review…", 0.7.1, opens the box with it).
   DK.humanReview.waiting(main, before): the Documents page's "Waiting for you" panel on a team server: a table (the
   post, who asked, when, where it goes, due) with its count, or an empty state; from GET /api/reviews/waiting.
   Review… opens the document with its Publish box open (?review=1).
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

  // the reviewer's own fix moves the version they hold: a fix of theirs made straight on it (0.7.1). Never while one
  // is saving (its step exists before it has run), never for anyone else's step, never onto a fix whose run stopped
  // (the server lists only fixes that ran; `ran` false is skipped too).
  function follow(f, hr) {
    if (f.fixing) return;
    for (var n = 0; n < 50; n++) {
      var next = (hr.fixes || []).find(function (x) { return x.after === f.version && x.by && x.by === hr.me && x.ran !== false; });
      if (!next) return;
      f.version = next.step; f.fixed = next.step;
    }
  }

  function waitJob(job, done) {         // a fix is a short job: ask Jobs until it is no longer live
    var tries = 0;
    var ask = function () {
      DK.api('/api/jobs').then(function (j) {
        var st = ((j && j.jobs) || []).find(function (x) { return x.job === job; });
        if (st && st.live && ++tries < 150) { setTimeout(ask, 400); return; }
        done(!!st && st.status === 'done' && (st.code === 0 || st.code == null), st && (st.detail || st.line));
      }, function () { if (++tries < 150) setTimeout(ask, 800); else done(false); });
    };
    setTimeout(ask, 300);
  }

  function saveFix(p, r, f) {
    var para = f.fixPara, text = f.fixText || '';
    if (!para) { p.hrError = 'Pick the paragraph to fix.'; p.redraw(); return; }
    if (!text.trim()) { p.hrError = 'The paragraph is empty. To take it out, ask for changes.'; p.redraw(); return; }
    p.hrBusy = true; p.hrError = null; f.fixing = { para: para }; p.redraw();
    DK.api(base(p.doc) + '/' + enc(r.id) + '.fix', { method: 'POST', body: { version: f.version, paragraph: para, text: text } }).then(function (out) {
      p.hrBusy = false; f.fixOpen = false; f.fixText = ''; f.fixing = { para: para, job: out.job }; p.redraw();
      if (DK.jobs) DK.jobs.refresh();
      waitJob(out.job, function (ok, why) {
        if (F !== f) return;
        f.fixing = null;
        if (!ok) p.hrError = 'Your fix was not saved' + (why ? ': ' + why : '. Jobs shows why.');
        p.reload();
      });
    }, function (e) {
      p.hrBusy = false; f.fixing = null;
      p.hrError = (e && e.error) || 'Your fix was not saved. Try again.';
      p.redraw();
    });
  }

  function fixForm(p, r, f, hr) {
    var box = el('div', 'hr-fix'), paras = hr.paragraphs || [];
    if (!f.fixPara || !paras.some(function (x) { return x.id === f.fixPara; })) { f.fixPara = paras[0].id; f.fixText = null; }
    var cur = paras.find(function (x) { return x.id === f.fixPara; });
    if (f.fixText == null) f.fixText = cur.text;
    var pick = el('select'); pick.dataset.f = 'hr-fix-para'; pick.id = 'hr-fix-para';
    paras.forEach(function (x) {
      var words = x.text.length > 70 ? x.text.slice(0, 70).replace(/\s+\S*$/, '') + '…' : x.text;
      var o = el('option', null, x.id + ': ' + words); o.value = x.id; if (x.id === f.fixPara) o.selected = true; pick.append(o);
    });
    pick.onchange = function () { f.fixPara = pick.value; f.fixText = null; p.redraw(); var t = p.node.querySelector('[data-f="hr-fix-text"]'); if (t) t.focus(); };
    var ta = el('textarea'); ta.dataset.f = 'hr-fix-text'; ta.id = 'hr-fix-text'; ta.value = f.fixText; ta.rows = 5;
    ta.oninput = function () { f.fixText = ta.value; };
    box.append(field('Paragraph', pick), field('Its text', ta),
      el('p', 'swhelp', 'Saved as a hand edit with your name: no model call, and it shows in the history. This box stays on the fixed version, so you can accept it.'));
    var row = el('div', 'row'), save = el('button', 'btn pri', 'Save the fix'), no = el('button', 'btn', 'Cancel');
    save.type = no.type = 'button'; save.dataset.f = 'hr-fix-save'; no.dataset.f = 'hr-fix-cancel';
    save.disabled = !!p.hrBusy;
    save.onclick = function () { saveFix(p, r, f); };
    no.onclick = function () { f.fixOpen = false; f.fixText = null; p.hrError = null; p.redraw(); };
    row.append(save, no); box.append(row);
    return box;
  }

  function answer(p, hr) {
    var r = hr.request, f = form(p.doc), box = el('div', 'hr-answer');
    // the version the reviewer read is the one from when the panel opened: a reload after the author's edit never
    // moves it, so an Accept never covers text they did not read (the server refuses the old version: 409). Only the
    // reviewer's own typo fix moves it (follow).
    if (!f.version || f.req !== r.id) { f.version = hr.version; f.req = r.id; }
    follow(f, hr);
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
    var same = hr.version === f.version, paras = hr.paragraphs || [];
    if (f.fixing) {
      var w = el('p', 'hr-state hr-fixing', 'Saving your fix to ' + f.fixing.para + '…'); w.setAttribute('role', 'status'); w.dataset.f = 'hr-fixing';
      box.append(w);
    } else if (f.fixed && same && f.version === f.fixed) {
      var ok1 = el('p', 'hr-state hr-fixed', 'Your fix is saved as a hand edit. Accept covers the fixed version.'); ok1.setAttribute('role', 'status'); ok1.dataset.f = 'hr-fixed';
      box.append(ok1);
    }
    if (f.fixOpen && same && paras.length && !f.fixing) box.append(fixForm(p, r, f, hr));
    else {
      box.append(el('p', 'swhelp', 'You are reading the current version. Spot a typo? Fix it here first: a hand edit with your name, no model call. Then accept the fixed version.'));
      if (same && paras.length && !f.fixing) {
        var fb = el('button', 'btn sm', 'Fix a typo…'); fb.type = 'button'; fb.dataset.f = 'hr-fix-open'; fb.disabled = !!p.hrBusy;
        fb.onclick = function () { f.fixOpen = true; f.changes = false; p.hrError = null; p.redraw(); var t = p.node.querySelector('[data-f="hr-fix-text"]'); if (t) t.focus(); };
        box.append(fb);
      }
    }
    var row = el('div', 'row hr-choices');
    var ok = el('button', 'btn', 'Accept'), okpub = el('button', 'btn pri', 'Accept and publish'), ch = el('button', 'btn', 'Ask for changes…');
    ok.type = okpub.type = ch.type = 'button';
    ok.dataset.f = 'hr-accept'; okpub.dataset.f = 'hr-accept-publish'; ch.dataset.f = 'hr-changes';
    ok.disabled = okpub.disabled = ch.disabled = !!p.hrBusy || !!f.fixing || !!f.fixOpen;
    // after a yes the box closes and the canvas opens on the version accepted: its draft card (0.7.1). The top bar's
    // status says "Accepted by <name>"; an Accept and publish's progress is in Jobs.
    var shown = function (v) { return function () { if (p.close) p.close(); if (DK.docShowStep) DK.docShowStep(p.doc, v); }; };
    ok.onclick = function () { var v = f.version; post(p, '/' + enc(r.id) + '.accept', { version: v }, shown(v)); };
    okpub.onclick = function () { var v = f.version; post(p, '/' + enc(r.id) + '.accept', { version: v, publish: true }, shown(v)); };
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
        b.onclick = function () { startAsk(p); };
        box.append(b);
      }
    }
    if (p.hrError) { var e = el('p', 'err', p.hrError); e.setAttribute('role', 'alert'); box.append(e); }
    if (hr.request && (hr.mine) && !p.hrPeople) DK.api('/api/reviewers').then(function (x) { p.hrPeople = x.people || []; }, function () {});
    return box;
  }

  // the Ask form, open: the Publish box's "Ask for a review…" and the top bar's (0.7.1)
  function startAsk(p) {
    var f = form(p.doc);
    f.ask = true; p.redraw();
    DK.api('/api/reviewers').then(function (x) { p.hrPeople = x.people || []; }, function () {}).then(function () {
      p.redraw();
      var who = p.node.querySelector('[data-f="hr-reviewer"]'); if (who) who.focus();
    });
  }

  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function when(iso) {             // as the Documents table says it: "Today, 14:32", "Yesterday, 09:05", "12 Dec, 16:40"
    var d = new Date(iso);
    if (!iso || isNaN(d.getTime())) return '';
    var now = new Date(), t = pad(d.getHours()) + ':' + pad(d.getMinutes());
    var day = function (x) { return new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime(); };
    var diff = Math.round((day(now) - day(d)) / 86400000);
    if (diff === 0) return 'Today, ' + t;
    if (diff === 1) return 'Yesterday, ' + t;
    return d.getDate() + ' ' + d.toLocaleString('en-GB', { month: 'short' }) + (d.getFullYear() === now.getFullYear() ? '' : ' ' + d.getFullYear()) + ', ' + t;
  }
  function dueText(due) {          // "31 Dec", "Today", "Overdue: 2 Dec" (a date, YYYY-MM-DD)
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(due || '');
    if (!m) return { text: '—', late: false };
    var d = new Date(+m[1], +m[2] - 1, +m[3]), now = new Date(), today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var text = d.getDate() + ' ' + d.toLocaleString('en-GB', { month: 'short' }) + (d.getFullYear() === now.getFullYear() ? '' : ' ' + d.getFullYear());
    if (d.getTime() === today.getTime()) return { text: 'Today', late: false };
    return d < today ? { text: 'Overdue: ' + text, late: true } : { text: text, late: false };
  }

  function waitRow(r) {
    var href = '/docs/' + enc(r.doc) + '?review=1', tr = el('tr', 'row');
    var t = el('td', 'tcol'), a = el('a', 't1', r.title || r.doc);
    a.href = href; a.title = r.title || r.doc;
    t.append(a);
    if (r.note) t.append(el('div', 'guide hr-wnote', r.note));
    var due = dueText(r.due), dd = el('td', 'nw' + (due.late ? ' hr-late' : ' sub'), due.text);
    var act = el('td', 'hr-go'), b = el('a', 'btn sm', 'Review\u2026');
    b.href = href; b.setAttribute('aria-label', 'Review ' + (r.title || r.doc));
    act.append(b);
    tr.append(t, el('td', 'nw', r.asked_by || '—'), el('td', 'nw sub hide-sm', when(r.created_at)),
      el('td', 'hide-sm', r.to_label || r.to || '—'), dd, act);
    tr.onclick = function (e) { if (!e.target.closest('a,button')) DK.go(href); };
    return tr;
  }

  function waiting(main, before) {
    DK.api('/api/reviews/waiting').then(function (w) {
      var old = main.querySelector('.hr-waitlist');
      if (old) old.remove();
      if (!w || !w.team) return;        // a laptop or a single-user server: nobody asks, no list
      var p = el('section', 'panel hr-waitlist'), head = el('header'), h = el('span', null, 'Waiting for you');
      h.id = 'hr-wait-h'; p.setAttribute('aria-labelledby', 'hr-wait-h');
      head.append(h);
      if (w.count) {
        var n = el('span', 'hr-count', String(w.count));
        n.setAttribute('aria-label', w.count + ' review' + (w.count === 1 ? '' : 's') + ' waiting');
        head.append(n);
      }
      head.append(el('span', 'r', 'Posts people asked you to review before they are published'));
      p.append(head);
      if (!w.count) {
        var e = el('div', 'empty hr-empty');
        e.append(el('b', null, 'Nothing is waiting for you'),
          el('span', null, 'When someone asks you to review a post, it shows here, soonest due first.'));
        p.append(e);
      } else {
        var table = el('table'), thead = el('thead'), tr = el('tr'), body = el('tbody');
        [['Post', ''], ['Asked by', ''], ['Asked', 'hide-sm'], ['Publishes to', 'hide-sm'], ['Due', ''], ['', '']].forEach(function (c) {
          var th = el('th', c[1] || null, c[0]); th.scope = 'col'; tr.append(th);
        });
        thead.append(tr);
        w.for_you.forEach(function (r) { body.append(waitRow(r)); });
        table.append(thead, body);
        var wrap = el('div', 'hr-wtable'); wrap.append(table); p.append(wrap);
      }
      main.insertBefore(p, before && before.parentNode === main ? before : main.firstChild);
    }, function () { /* no account or a laptop: no list */ });
  }

  DK.humanReview = { load: load, section: section, waiting: waiting, startAsk: startAsk };
})();
