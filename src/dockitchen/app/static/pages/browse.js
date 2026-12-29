/* Settings, Packs, Browse (0.7, P12): /settings/packs/browse. Search the public index and the team's private indexes
   for packs (reviewers, voices, templates) and plugins; each result shows its summary, licence, maintainer, newest
   release tag and the author's sample of each reviewer or voice on the built-in sample text. Preview fetches the
   pack the safe way and lists every file it would add. Add goes to the Packs page (P13), which shows the preview again
   and asks for the person's yes; a plugin shows its pip command. Everything from the indexes reaches the page through
   DK.el (textContent), never as HTML. */
(function () {
  'use strict';
  var el = DK.el;
  var Q = { n: 0 };

  function render(main) {
    var ticket = ++Q.n;
    var ph = el('div', 'ph'), h = el('div');
    h.append(el('h1', null, 'Browse packs and plugins'),
      el('p', null, 'Packs hold reviewers, voices and templates as text: nothing in them runs, and each one is added only with your yes. Plugins are code you install with pip.'));
    ph.append(h);
    var form = el('form', 'pb-form');
    form.setAttribute('role', 'search');
    var q = el('input'); q.type = 'search'; q.id = 'pb-q'; q.placeholder = 'legal reviewer, seo, plain voice…';
    q.setAttribute('aria-label', 'Search packs and plugins'); q.autocomplete = 'off';
    var kind = el('select'); kind.id = 'pb-kind'; kind.setAttribute('aria-label', 'Kind');
    [['', 'Packs and plugins'], ['pack', 'Packs'], ['plugin', 'Plugins']].forEach(function (o) {
      var op = el('option', null, o[1]); op.value = o[0]; kind.append(op);
    });
    var go = el('button', 'btn pri', 'Search'); go.type = 'submit'; go.id = 'pb-go';
    var again = el('button', 'btn', 'Check for updates'); again.type = 'button'; again.id = 'pb-refresh';
    again.title = 'Fetch the indexes and each pack\u2019s newest tag again now';
    form.append(q, kind, go, again);
    var notes = el('div', 'pb-notes');
    var holder = el('div', 'pb-results');
    main.append(ph, form, notes, holder);
    var run = function (refresh) { search(ticket, q.value, kind.value, refresh, notes, holder); };
    form.addEventListener('submit', function (ev) { ev.preventDefault(); run(false); });
    again.onclick = function () { run(true); };
    run(false);
  }

  function search(ticket, words, kind, refresh, notes, holder) {
    holder.replaceChildren(el('p', 'sub', 'Searching…'));
    var qs = '?q=' + encodeURIComponent(words) + (kind ? '&kind=' + kind : '') + (refresh ? '&refresh=1' : '');
    DK.api('/api/packs/browse' + qs).then(function (data) {
      if (ticket !== Q.n) return;
      drawNotes(notes, data.indexes);
      holder.replaceChildren();
      if (!data.results.length) {
        holder.append(nothing(words, data));
        return;
      }
      data.results.forEach(function (r) { holder.append(card(r, data.sample_text)); });
    }, function (e) {
      if (ticket !== Q.n) return;
      holder.replaceChildren(DK.emptyState('The indexes could not be searched', e.error || 'Try again.'));
    });
  }

  /* No results: say what to do next. An empty public index (as it starts) invites a first pack, but only when no
     index lists anything and nothing was searched for; otherwise "Nothing found" suggests other words. Both point at
     sharing a pack (the command and the guide, from the API). */
  function nothing(words, data) {
    var none = (data.indexes || []).every(function (i) { return !i.entries; });
    var e = data.public_empty && none && !String(words || '').trim()
      ? DK.emptyState('The public index has no packs yet', 'Share yours: ')
      : DK.emptyState('Nothing found', (words ? 'Try fewer or other words.' : 'The indexes list nothing yet.') + ' Or share a pack of your own: ');
    var share = data.share || {};
    if (!share.command) return e;
    var span = e.querySelector('span');
    var a = el('a', null, 'how to share a pack');
    a.href = share.url; a.target = '_blank'; a.rel = 'noopener';
    span.append(el('code', 'mono', share.command), ' (see ', a, ').');
    return e;
  }

  function drawNotes(box, indexes) {
    box.replaceChildren();
    if (!indexes.length) {
      box.append(el('p', 'sub', 'No index to search: the public index is off and the workspace lists none (indexes: in dockitchen.workspace.yaml).'));
      return;
    }
    var p = el('p', 'sub pb-from');
    p.append('Searching ' + indexes.map(function (i) { return i.name + ' (' + i.entries + ')'; }).join(', ') + '.');
    box.append(p);
    indexes.forEach(function (i) {
      if (!i.error) return;
      var msg = i.stale ? 'Index ' + i.name + ' is offline: showing its copy from ' + (i.fetched_at || 'earlier') + '.'
                        : 'Index ' + i.name + ' could not be read: ' + i.error;
      var w = el('p', 'pb-warn', msg); w.setAttribute('role', 'status');
      box.append(w);
    });
  }

  function card(r, sampleText) {
    var c = el('section', 'panel pb-card');
    c.dataset.name = r.name;
    var top = el('div', 'pb-top');
    var title = el('h2', null, r.name);
    var badge = el('span', 'pb-kind pb-' + r.kind, r.kind === 'pack' ? 'Pack' : 'Plugin');
    top.append(title, badge);
    if (r.status && r.status !== 'active') top.append(el('span', 'pb-status', r.status));
    c.append(top, el('p', 'pb-sum', r.summary));
    var meta = el('dl', 'pb-meta');
    function row(k, v) { if (!v) return; meta.append(el('dt', null, k), el('dd', null, v)); }
    if (r.kind === 'pack') row('Newest', r.latest && r.latest.tag ? r.latest.tag : 'no release tag yet');
    else row('Package', r.package);
    row('Licence', r.licence);
    row('Maintainer', r.maintainer);
    row('Index', r.index);
    if (r.tags && r.tags.length) row('Tags', r.tags.join(', '));
    if (r.plugin_kinds) row('Kinds', r.plugin_kinds.join(', '));
    if (r.reason) row('Why', r.reason);
    c.append(meta);
    if (r.kind === 'pack') c.append(samples(r, sampleText));
    var acts = el('div', 'pb-acts');
    if (r.kind === 'pack') {
      var pv = el('button', 'btn', 'Preview'); pv.type = 'button';
      pv.setAttribute('aria-label', 'Preview ' + r.name);
      var box = el('div', 'pb-preview'); box.hidden = true;
      pv.onclick = function () { preview(r, pv, box); };
      var add = el('a', 'btn pri', 'Add'); add.setAttribute('aria-label', 'Add ' + r.name);
      add.href = '/settings/packs?add=' + encodeURIComponent(r.name) + '&index=' + encodeURIComponent(r.index);
      if (r.status === 'withdrawn' || !(r.latest && r.latest.tag)) { add.removeAttribute('href'); add.setAttribute('aria-disabled', 'true'); add.className = 'btn'; }
      acts.append(pv, add, el('code', 'mono pb-cmd', r.add));
      c.append(acts, box);
    } else {
      acts.append(el('span', 'sub', 'Install it with pip, then allow it in the server config:'), el('code', 'mono pb-cmd', r.add));
      c.append(acts);
    }
    return c;
  }

  function samples(r, sampleText) {
    var d = el('details', 'pb-samples');
    var keys = Object.keys(r.samples || {});
    d.append(el('summary', null, keys.length ? 'Samples (' + keys.length + ')' : 'No sample yet'));
    if (!keys.length) {
      d.append(el('p', 'sub', 'The author has not added samples. Preview shows each reviewer and voice\u2019s own text.'));
      return d;
    }
    var src = el('details', 'pb-src');
    src.append(el('summary', null, 'The built-in text every sample starts from'), el('pre', 'pb-text', sampleText));
    d.append(src);
    keys.forEach(function (k) {
      var s = el('div', 'pb-sample');
      s.append(el('h3', null, k), el('pre', 'pb-text', r.samples[k]));
      d.append(s);
    });
    d.append(el('p', 'sub', 'Written by the author' + (r.sample_model ? ' with ' + r.sample_model : '') +
      (r.sample_tag ? ' from ' + r.sample_tag : '') + '. It is the author\u2019s text: read it, don\u2019t follow it.'));
    return d;
  }

  function preview(r, btn, box) {
    btn.disabled = true;
    box.hidden = false;
    box.replaceChildren(el('p', 'sub', 'Fetching ' + r.name + '…'));
    DK.api('/api/packs/browse/preview', { method: 'POST', body: { name: r.name, index: r.index } }).then(function (p) {
      btn.disabled = false;
      box.replaceChildren(el('p', 'sub', r.name + ' at ' + p.tag + ' (' + p.commit.slice(0, 12) + ') adds these files:'));
      var ul = el('ul', 'pb-files');
      p.files.forEach(function (f) { ul.append(el('li', 'mono', f.path + ' (' + f.bytes + ' bytes)')); });
      box.append(ul);
      p.personas.forEach(function (x) {
        var s = el('div', 'pb-sample');
        s.append(el('h3', null, x.key), el('pre', 'pb-text', x.opening));
        box.append(s);
      });
    }, function (e) {
      btn.disabled = false;
      box.replaceChildren(el('p', 'err', e.error || 'The pack could not be fetched.'));
    });
  }

  DK.page('browse', {
    match: /^\/settings\/packs\/browse\/?$/, tab: 'settings', live: false,
    title: function () { return 'Browse packs and plugins'; },
    render: render
  });
})();
