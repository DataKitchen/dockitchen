/* Packs (0.7, P13): /settings/packs. Reviewers, voices and templates others share as Markdown and YAML.
   - Add: a pack's git URL (and a tag, if wanted) -> Preview… shows every file, what it adds to the pickers and any
     warning -> Add. The commit shown is the commit added (a tag that moved since is refused: look again).
   - Update available: each pack's repo is asked for the author's newest tag; Update… shows the diff -> Update.
   - Remove…: lists the documents that used the pack (they keep their copies) -> Remove.
   - An agent's request (request_pack): listed here, and shown on every page as a prompt with its preview, so a person
     says yes with one click (Approve) or leaves it (Not now). packs.lock records the agent and the person.
   On a team server only an admin may change packs (`can_change`). Everything from the server reaches the page
   through DK.el (textContent), never as HTML. */
(function () {
  'use strict';
  var DK = window.DK;
  if (!DK) return;
  var el = DK.el;
  var Q = { n: 0 };
  var dismissed = {};           // request id -> true: the person said Not now (until the page reloads)
  var dlg = null, busy = false, checking = false, again = false;

  function short(c) { return (c || '').slice(0, 12); }
  function day(iso) { return (iso || '').slice(0, 10); }
  function plural(n, one, many) { return n + ' ' + (n === 1 ? one : many); }

  // ---------- one dialog: what is about to change, and one button that says yes ----------
  function build() {
    dlg = el('dialog', 'ac packdlg');
    dlg.setAttribute('aria-labelledby', 'pk-h');
    var h = el('h2', null, ''); h.id = 'pk-h';
    var body = el('div', 'body');
    var err = el('p', 'err'); err.setAttribute('role', 'alert'); err.hidden = true;
    var row = el('div', 'row');
    var no = el('button', 'btn', 'Cancel'); no.type = 'button'; no.id = 'pk-no';
    var yes = el('button', 'btn pri', 'Yes'); yes.type = 'button'; yes.id = 'pk-yes';
    row.append(no, yes);
    dlg.append(h, body, err, row);
    no.onclick = function () { if (!busy) { if (dlg.onNo) dlg.onNo(); close(); } };
    dlg.addEventListener('cancel', function (e) { e.preventDefault(); if (!busy) { if (dlg.onNo) dlg.onNo(); close(); } });
    document.body.append(dlg);
  }
  function close() { if (dlg && dlg.open) dlg.close(); }
  function error(text) {
    var p = dlg.querySelector('.err'); p.textContent = text || ''; p.hidden = !text;
  }
  function ask(title, nodes, yesLabel, noLabel, onYes, onNo) {
    if (!dlg) build();
    dlg.querySelector('#pk-h').textContent = title;
    dlg.querySelector('.body').replaceChildren.apply(dlg.querySelector('.body'), nodes);
    var yes = dlg.querySelector('#pk-yes'), no = dlg.querySelector('#pk-no');
    yes.textContent = yesLabel; no.textContent = noLabel || 'Cancel';
    yes.hidden = !onYes; yes.disabled = false; no.disabled = false;
    dlg.onNo = onNo || null;
    error('');
    yes.onclick = function () {
      if (busy || !onYes) return;
      busy = true; yes.disabled = true; no.disabled = true;
      onYes().then(function () {
        busy = false; close();
      }, function (e) {
        busy = false; yes.disabled = false; no.disabled = false;
        error((e && e.error) || 'That did not work.');
      });
    };
    if (!dlg.open) dlg.showModal();
    no.focus();                 // the safe choice has the focus
  }

  function list(cls, items) {
    var ul = el('ul', cls);
    items.forEach(function (t) { ul.append(el('li', 'mono', t)); });
    return ul;
  }
  function previewNodes(p) {
    var out = [];
    if (p.summary) out.push(el('p', 'sum', p.summary));
    var meta = [p.source + ' at ' + p.ref + ' (' + short(p.commit) + ')'];
    if (p.licence) meta.push('licence ' + p.licence);
    if (p.maintainer) meta.push('maintainer ' + p.maintainer);
    out.push(el('p', 'meta', meta.join(' · ')));
    (p.warnings || []).forEach(function (w) { out.push(el('p', 'warn', w)); });
    if (p.adds && p.adds.length) { out.push(el('h3', null, 'Adds to the pickers')); out.push(list('adds', p.adds)); }
    if (p.action === 'update') {
      out.push(el('p', 'meta', 'From ' + p.from_ref + ' (' + short(p.from_commit) + ') to ' + p.ref + ' (' + short(p.commit) + ')'));
      var ch = [];
      (p.added || []).forEach(function (f) { ch.push('added   ' + f); });
      (p.removed || []).forEach(function (f) { ch.push('removed ' + f); });
      (p.changed || []).forEach(function (f) { ch.push('changed ' + f); });
      if (ch.length) { out.push(el('h3', null, 'Changes')); out.push(list('files', ch)); }
      if (p.diff) {
        var pre = el('pre', 'code', p.diff); pre.setAttribute('tabindex', '0'); pre.setAttribute('aria-label', 'The diff');
        out.push(pre);
      }
    } else {
      out.push(el('h3', null, 'Files'));
      out.push(list('files', (p.files || []).map(function (f) { return f.path + ' (' + f.size + ' bytes)'; })));
    }
    return out;
  }
  function usedNodes(used) {
    if (!used || !used.length) return [el('p', 'meta', 'No document used it.')];
    return [el('p', null, 'These documents used it. They keep their copies, so they read and replay as before:'),
      list('files', used)];
  }

  // ---------- the page ----------
  function render(main) {
    var ticket = ++Q.n;
    var ph = el('div', 'ph'), h = el('div');
    h.append(el('h1', null, 'Packs'),
      el('p', null, 'Reviewers, voices and templates that others share as Markdown and YAML. Nothing in a pack runs. ' +
        'Every add, update and remove needs a person’s yes, and packs.lock records who said it.'));
    ph.append(h);
    var holder = el('div', 'pk-body');
    holder.append(el('p', 'sub', 'Loading packs…'));
    main.append(ph, holder);
    load(ticket, holder);
  }

  function load(ticket, holder) {
    DK.api('/api/packs').then(function (data) {
      if (ticket !== Q.n) return;
      holder.replaceChildren();
      if (data.requests.length) holder.append(requestsPanel(data));
      holder.append(installedPanel(data));
      if (data.can_change) holder.append(addPanel());
      else holder.append(el('p', 'meta', 'Only an admin can add, update or remove packs on this server.'));
      if (data.packs.length) checkUpdates(ticket, holder, data);
    }, function (e) {
      if (ticket !== Q.n) return;
      holder.replaceChildren(DK.emptyState('Packs could not be read', e.error || 'Reload the page to try again.'));
    });
  }
  function reload() { if (DK.current() && DK.current().name === 'packs') DK.rerender(); }

  function requestsPanel(data) {
    var p = el('section', 'panel pk-requests');
    p.append(el('h2', null, 'Waiting for you'));
    data.requests.forEach(function (r) {
      var row = el('div', 'pk-row');
      var what = el('div', 'what');
      what.append(el('b', null, r.requested_by), el('span', null, ' asks to ' + r.action + ' ' + r.name +
        (r.ref ? ' at ' + r.ref : '')));
      row.append(what, el('div', 'meta', 'asked ' + day(r.asked_at) + (r.source ? ' · ' + r.source : '')));
      if (data.can_change) {
        var b = el('button', 'btn', 'Review…'); b.type = 'button';
        b.onclick = function () { review(r); };
        row.append(b);
      }
      p.append(row);
    });
    return p;
  }

  function installedPanel(data) {
    var p = el('section', 'panel pk-installed');
    p.append(el('h2', null, 'In this workspace'));
    if (!data.packs.length) {
      var e = el('div', 'empty');
      e.append(el('b', null, 'No packs yet'), el('span', null, 'Add one by its git URL below.'));
      p.append(e);
      return p;
    }
    data.packs.forEach(function (k) {
      var row = el('div', 'pk-row'); row.dataset.pack = k.name;
      var what = el('div', 'what');
      what.append(el('b', null, k.name), el('span', 'mono', ' ' + k.tag + ' (' + short(k.commit) + ')'),
        el('span', 'badge', ''));
      what.querySelector('.badge').hidden = true;
      var meta = 'approved by ' + k.approved_by + ' on ' + day(k.approved_at) +
        (k.requested_by ? ', asked by ' + k.requested_by : '') + ' · used by ' + plural(k.used_by.length, 'document', 'documents');
      row.append(what, el('div', 'meta mono', k.source), el('div', 'meta', meta));
      if (data.can_change) {
        var acts = el('div', 'acts');
        var up = el('button', 'btn', 'Update…'); up.type = 'button'; up.hidden = true; up.className = 'btn pk-up';
        up.onclick = function () { updateOne(k); };
        var rm = el('button', 'btn', 'Remove…'); rm.type = 'button';
        rm.onclick = function () { removeOne(k); };
        acts.append(up, rm);
        row.append(acts);
      }
      p.append(row);
    });
    return p;
  }

  function checkUpdates(ticket, holder) {
    DK.api('/api/packs/updates').then(function (r) {
      if (ticket !== Q.n) return;
      (r.updates || []).forEach(function (u) {
        var row = holder.querySelector('.pk-installed .pk-row[data-pack="' + u.name + '"]');
        if (!row) return;
        var badge = row.querySelector('.badge');
        if (u.error) { badge.textContent = 'can’t check for updates'; badge.title = u.error; badge.hidden = false; return; }
        if (!u.update) return;
        badge.textContent = 'Update available: ' + u.newest; badge.hidden = false; badge.classList.add('new');
        var up = row.querySelector('.pk-up');
        if (up) up.hidden = false;
      });
    }, function () { /* offline: no badge */ });
  }

  function addPanel() {
    var p = el('section', 'panel pk-add');
    p.append(el('h2', null, 'Add a pack'));
    var f = el('form', 'pk-form');
    var sl = el('label', null, 'Git URL'), src = el('input'); src.type = 'text'; src.id = 'pk-source';
    src.required = true; src.autocomplete = 'off'; src.placeholder = 'https://github.com/someone/dockitchen-seo';
    sl.setAttribute('for', 'pk-source');
    var rl = el('label', null, 'Tag (optional)'), ref = el('input'); ref.type = 'text'; ref.id = 'pk-ref';
    ref.autocomplete = 'off'; ref.placeholder = 'newest';
    rl.setAttribute('for', 'pk-ref');
    var go = el('button', 'btn pri', 'Preview…'); go.type = 'submit'; go.id = 'pk-preview';
    var err = el('p', 'err'); err.setAttribute('role', 'alert'); err.hidden = true;
    f.append(sl, src, rl, ref, go);
    p.append(f, err);
    f.addEventListener('submit', function (ev) {
      ev.preventDefault();
      err.hidden = true; go.disabled = true;
      var body = { source: src.value.trim() };
      if (ref.value.trim()) body.ref = ref.value.trim();
      DK.api('/api/packs/preview', { method: 'POST', body: body }).then(function (r) {
        go.disabled = false;
        var pv = r.preview;
        ask('Add pack ' + pv.name + '?', previewNodes(pv), 'Add', 'Cancel', function () {
          return DK.api('/api/packs/add', { method: 'POST',
            body: { source: pv.source, ref: pv.ref, name: pv.name, commit: pv.commit } }).then(reload);
        });
      }, function (e) {
        go.disabled = false;
        err.textContent = (e && e.error) || 'The pack could not be read.'; err.hidden = false;
      });
    });
    return p;
  }

  function updateOne(k) {
    DK.api('/api/packs/update?name=' + encodeURIComponent(k.name)).then(function (r) {
      if (r.up_to_date) { ask(k.name + ' is up to date', [el('p', null, 'Nothing newer from its author.')], 'OK', 'Close', null); return; }
      var pv = r.preview;
      ask('Update ' + k.name + ' to ' + pv.ref + '?', previewNodes(pv).concat(usedNodes(r.used_by)), 'Update', 'Cancel',
        function () {
          return DK.api('/api/packs/update', { method: 'POST', body: { name: k.name, ref: pv.ref, commit: pv.commit } })
            .then(reload);
        });
    }, function (e) { ask('Could not check ' + k.name, [el('p', null, (e && e.error) || '')], 'OK', 'Close', null); });
  }

  function removeOne(k) {
    ask('Remove pack ' + k.name + '?', usedNodes(k.used_by).concat([el('p', 'meta',
      'Its names (' + k.name + ':…) leave the pickers. A document can still be replayed from its copy.')]), 'Remove', 'Cancel',
      function () { return DK.api('/api/packs/remove', { method: 'POST', body: { name: k.name } }).then(reload); });
  }

  // ---------- an agent's request: one click to say yes ----------
  function review(r, fromPrompt) {
    DK.api('/api/packs/request?id=' + encodeURIComponent(r.id)).then(function (out) {
      var rec = out.request, pv = out.preview;
      var nodes = [el('p', 'who', rec.requested_by + ' asks to ' + rec.action + ' pack ' + rec.name + '.')];
      nodes.push(el('p', 'meta', 'Nothing changes unless you approve it. An agent can only ask.'));
      if (pv) nodes = nodes.concat(previewNodes(pv));
      if (rec.action === 'remove') nodes = nodes.concat(usedNodes(rec.used_by));
      ask((rec.action === 'add' ? 'Add' : rec.action === 'update' ? 'Update' : 'Remove') + ' pack ' + rec.name + '?',
        nodes, 'Approve', 'Not now', function () {
          var body = { id: rec.id };
          if (rec.commit) body.commit = rec.commit;
          return DK.api('/api/packs/approve', { method: 'POST', body: body }).then(reload);
        }, function () {
          dismissed[rec.id] = true;
          if (!fromPrompt) {
            DK.api('/api/packs/decline', { method: 'POST', body: { id: rec.id } }).then(reload, function () {});
          }
        });
      if (!fromPrompt) dlg.querySelector('#pk-no').textContent = 'Decline';
    }, function (e) { ask('This request could not be read', [el('p', null, (e && e.error) || '')], 'OK', 'Close', null); });
  }

  function prompt() {           // one request at a time, on every page but this one; an event during one asks again after
    if (checking) { again = true; return; }
    if (busy || (dlg && dlg.open) || (DK.current() && DK.current().name === 'packs')) return;
    checking = true;
    DK.api('/api/packs').then(function (data) {
      checking = false;
      var next = (data.requests || []).filter(function (r) { return !dismissed[r.id]; })[0];
      if (data.can_change && next) review(next, true);
      if (again) { again = false; prompt(); }
    }, function () { checking = false; });
  }

  DK.page('packs', {
    match: /^\/settings\/packs\/?$/, tab: 'settings', live: false,
    title: function () { return 'Packs'; },
    render: render
  });
  DK.on('packs', function () { if (DK.current() && DK.current().name === 'packs') reload(); else prompt(); });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', prompt); else prompt();
})();
