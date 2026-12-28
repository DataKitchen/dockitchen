/* Documents page (Design call 3, Task 3): the table of every document in the workspace, the mockup's #v-documents.
   Text from the workspace reaches the DOM only through DK.el (textContent). The page re-draws on the `docs`, `doc`
   and `jobs` events (it subscribes itself, so the shell leaves it alone). The document menu items `Open`,
   `Unpublish…` (0.5.2: only for a document published to a destination that can unpublish, the row's `unpublish`) and
   `Delete…` are registered here for every page that opens DK.docMenu. On a laptop server, once anything is published,
   the Next card (DK.nextCard, 0.5.3) sits above the toolbar here and above the canvas. */
(function () {
  'use strict';
  var el = DK.el;

  // ---------- state kept across redraws ----------
  var data = null;                 // the last /api/documents answer, null before the first
  var loadError = null;
  var byName = {};
  var q = '', ftpl = '', fpub = '';
  // Paging (0.5.4): the server sends one page of rows that match the filters; Rows (10, 25 or 50) is kept per browser
  var PER = [10, 25, 50], PER_KEY = 'dk-docs-per';
  var per = PER.indexOf(Number(DK.store.get(PER_KEY))) >= 0 ? Number(DK.store.get(PER_KEY)) : 10, pageNo = 1;
  var searchTimer = null;
  var confirming = null;           // the document whose delete confirm row is open
  var handlers = [];
  var seq = 0;
  var ui = {};                     // the page's own nodes

  // ---------- helpers ----------
  function plural(n, w) { return n + ' ' + w + (n === 1 ? '' : 's'); }
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function when(iso) {             // "Today, 14:32", "Yesterday, 09:05", "12 Dec, 16:40", "3 Mar 2026, 10:00"
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    var now = new Date(), t = pad(d.getHours()) + ':' + pad(d.getMinutes());
    var day = function (x) { return new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime(); };
    var diff = Math.round((day(now) - day(d)) / 86400000);
    if (diff === 0) return 'Today, ' + t;
    if (diff === 1) return 'Yesterday, ' + t;
    var m = d.toLocaleString('en-GB', { month: 'short' });
    return d.getDate() + ' ' + m + (d.getFullYear() === now.getFullYear() ? '' : ' ' + d.getFullYear()) + ', ' + t;
  }
  function liveHref(d, site) {     // where the published page can be opened from the app, or null
    var u = d.published && d.published.url;
    if (typeof u !== 'string' || !u) return null;
    if (/^https?:\/\//i.test(u)) return u;
    if (u.charAt(0) === '/' && site) return site.replace(/\/$/, '') + u;
    return null;
  }
  function liveLink(d, site) {
    var href = liveHref(d, site);
    if (!href) return null;
    var l = el('a', 'url purl', d.published.url);
    l.href = href; l.target = '_blank'; l.rel = 'noopener';
    l.title = href + ' (opens in a new tab)';
    return l;
  }
  // URL display (0.5.2): each live destination's page, shortened to host + path, the full address in its title. A page
  // address is https, or (0.5.3, the server sends one only in laptop mode) http://127.0.0.1:<port>/ or
  // http://localhost:<port>/; never a Google Doc (unpublish.is_page_url and live_links, the same rule)
  function isPageUrl(u) {
    return typeof u === 'string' && (/^https:\/\/\S+$/.test(u) || /^http:\/\/(127\.0\.0\.1|localhost):\d{1,5}\/\S*$/.test(u))
      && !/^https?:\/\/([^\/?#@]*@)?docs\.google\.com([:\/?#]|$)/i.test(u);
  }
  function shortUrl(u) {
    var m = /^https?:\/\/([^\/?#]+)([^?#]*)/.exec(u);
    return m ? m[1] + (m[2] === '/' ? '' : m[2].replace(/\/$/, '')) : u;
  }
  function liveLinks(d) {
    var out = [];
    ((d.published && d.published.links) || []).forEach(function (r) {
      if (!isPageUrl(r.url)) return;
      var a = el('a', 'url purl live', shortUrl(r.url));
      a.href = r.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
      a.title = r.url + ' (' + (r.label || r.target) + ', opens in a new tab)';
      out.push(a);
    });
    return out;
  }
  // The table's wrapper scrolls sideways, which would clip a menu opened on the last row: float it over the page,
  // under the button (or above it when there is no room), and keep it with the button while the page scrolls
  // (opening a menu moves focus, which can scroll a phone's page; that must not close it).
  function floatMenu(btn) {
    var m = btn.parentNode.querySelector('.menu');
    if (!m) return;
    m.style.position = 'fixed';
    m.style.left = 'auto';
    var place = function () {
      if (!m.isConnected) { window.removeEventListener('scroll', place, true); window.removeEventListener('resize', place); return; }
      var r = btn.getBoundingClientRect();
      m.style.right = Math.max(8, window.innerWidth - r.right) + 'px';
      var top = r.bottom + 4;
      if (top + m.offsetHeight > window.innerHeight - 8 && r.top - 4 - m.offsetHeight >= 8) top = r.top - 4 - m.offsetHeight;
      m.style.top = Math.max(8, top) + 'px';
    };
    place();
    window.addEventListener('scroll', place, true);
    window.addEventListener('resize', place);
  }
  function menuOpen() { return !!document.querySelector('.ac .menu'); }

  // ---------- the document menu (shared with the document page) ----------
  DK.docMenu.add({ label: 'Open', order: 10, run: function (doc) { DK.go('/docs/' + encodeURIComponent(doc)); } });
  DK.docMenu.add({
    label: 'Unpublish…', order: 80, danger: true, sub: 'Takes the page off the site; the file is kept',
    shown: function (doc) { var d = byName[doc]; return !!(d && d.unpublish && d.unpublish.length); },
    run: function (doc) { if (byName[doc]) confirmUnpublish(byName[doc]); }
  });
  DK.docMenu.add({
    label: 'Delete…', order: 90, danger: true, sub: 'Removes the document and its drafts',
    enabled: function (doc) {
      var d = byName[doc];
      return d && d.delete_block ? d.delete_block : true;
    },
    run: function (doc) {
      if (byName[doc] && ui.body) confirmDelete(byName[doc]); else DK.go('/documents');
    }
  });

  // ---------- table ----------
  function query() {               // the page and its filters, for /api/documents
    var p = ['per=' + per, 'page=' + pageNo];
    if (q.trim()) p.push('q=' + encodeURIComponent(q.trim()));
    if (ftpl) p.push('template=' + encodeURIComponent(ftpl));
    if (fpub) p.push('published=' + (fpub === 'pub' ? 'yes' : 'no'));
    return '/api/documents?' + p.join('&');
  }
  function refilter() { pageNo = 1; load(); }

  function row(d) {
    var site = data.site_url, tr = el('tr', 'row'), link = liveLink(d, site);
    tr.dataset.doc = d.doc;
    var t = el('td', 'tcol'), a = el('a', 't1', d.title);
    a.href = '/docs/' + encodeURIComponent(d.doc);
    a.title = d.title;
    t.append(a, el('div', 'guide', d.problem ? "Can't read this document: " + d.problem : d.guide));
    if (link) { var m = el('div', 'only-sm sub'); m.append(liveLink(d, site)); t.append(m); }
    var st = el('td'); st.append(el('span', 'st ' + d.tone, d.word));
    var last = el('td', 'hide-sm sub');
    if (d.last_step) {
      var l = el('a', null, d.last_step.label);
      l.href = '/docs/' + encodeURIComponent(d.doc) + '/steps/' + encodeURIComponent(d.last_step.id);
      l.title = 'Open the document at this step';
      last.append(l);
    } else last.append(d.problem ? '—' : 'Brief saved');
    var pub = el('td', 'hide-sm');
    if (d.published) {
      pub.append(el('div', null, d.published.label));
      var lv = liveLinks(d);
      if (lv.length) lv.forEach(function (a) { var w = el('div'); w.append(a); pub.append(w); });
      else { var pl = liveLink(d, site); if (pl) pub.append(pl); }
    } else pub.append(el('span', 'sub', 'Not published'));
    var ch = el('td', 'hide-sm sub nw');
    ch.append(el('div', null, d.changed_by || ''), el('div', null, when(d.changed_at)));
    var act = el('td'); act.style.textAlign = 'right';
    var w = el('div', 'menuwrap'), mb = el('button', 'btn sm', '⋯');
    mb.type = 'button';
    mb.setAttribute('aria-haspopup', 'menu');
    mb.setAttribute('aria-expanded', 'false');
    mb.setAttribute('aria-label', 'Actions for ' + d.title);
    mb.onclick = function (e) {
      e.stopPropagation();
      if (mb.getAttribute('aria-expanded') === 'true') { DK.closeMenus(); return; }
      DK.docMenu.open(mb, d.doc);
      floatMenu(mb);
    };
    w.append(mb); act.append(w);
    tr.append(t, el('td', 'hide-sm nw', d.template_label || '—'), st, last,
              el('td', 'num hide-sm', d.words ? d.words.toLocaleString('en-US') : '—'), pub, ch, act);
    tr.onclick = function (e) { if (!e.target.closest('a,button,.menu')) DK.go('/docs/' + encodeURIComponent(d.doc)); };
    return tr;
  }

  function emptyRow(title, text, button) {
    var tr = el('tr'), td = el('td'), e = el('div', 'empty');
    td.colSpan = 8;
    e.append(el('b', null, title), el('span', null, text));
    if (button) { e.append(el('br')); var b = el('a', 'btn pri', 'Choose a template'); b.href = '/templates'; e.append(b); }
    td.append(e); tr.append(td);
    return tr;
  }

  function fillTemplates() {
    var sel = ui.tpl, names = ((data && data.templates) || []).map(function (t) { return t.name; });
    if (ftpl && names.indexOf(ftpl) < 0) ftpl = '';
    var opts = [new Option('All templates', '')];
    ((data && data.templates) || []).forEach(function (t) { opts.push(new Option(t.label, t.name)); });
    sel.replaceChildren.apply(sel, opts);
    sel.value = ftpl;
  }

  function draw() {
    if (!ui.body) return;
    var body = ui.body, count = ui.count;
    body.replaceChildren();
    if (loadError) {
      body.append(emptyRow('Documents could not be loaded', loadError));
      count.textContent = '';
      return;
    }
    if (!data) { count.textContent = ''; return; }
    byName = {};
    data.documents.forEach(function (d) { byName[d.doc] = d; });
    fillTemplates();
    var list = data.documents, all = data.all, total = data.total;
    list.forEach(function (d) { body.append(row(d)); });
    if (!list.length) {
      if (all) body.append(emptyRow('No documents match', 'Clear the search or the filters.'));
      else body.append(emptyRow('No documents yet', 'Start one from a template.', true));
    }
    var first = (data.page - 1) * data.per + 1, lastNo = first + list.length - 1;
    if (data.pages > 1) {
      count.textContent = first + '\u2013' + lastNo + ' of ' + (total === all ? plural(all, 'document')
        : total + ' matching (' + plural(all, 'document') + ')');
    } else count.textContent = total === all ? plural(all, 'document') : total + ' of ' + all + ' documents';
    drawPager();
    if (confirming && byName[confirming]) showConfirm(byName[confirming], false);
    else confirming = null;
  }

  // ---------- the pager (0.5.4) ----------
  function drawPager() {
    var pg = ui.pager;
    if (!pg) return;
    pg.replaceChildren();
    if (!data || !data.all) { pg.hidden = true; return; }
    pg.hidden = false;
    var rl = el('label', 'ctl fit'), rs = el('select');
    PER.forEach(function (n) { rs.append(new Option(String(n), String(n))); });
    rs.value = String(per);
    rs.setAttribute('aria-label', 'Rows per page');
    rs.onchange = function () { per = Number(rs.value); DK.store.set(PER_KEY, String(per)); refilter(); };
    rl.append(el('span', null, 'Rows'), rs);
    var nav = el('div', 'pgnav'), prev = el('button', 'btn sm', 'Previous'), next = el('button', 'btn sm', 'Next');
    prev.type = next.type = 'button';
    prev.disabled = data.page <= 1;
    next.disabled = data.page >= data.pages;
    prev.onclick = function () { pageNo = data.page - 1; load(); };
    next.onclick = function () { pageNo = data.page + 1; load(); };
    var at = el('span', 'sub pgat', 'Page ' + data.page + ' of ' + data.pages);
    at.setAttribute('aria-live', 'polite');
    nav.setAttribute('aria-label', 'Pages');
    nav.append(prev, at, next);
    pg.append(rl, nav);
  }

  // ---------- delete ----------
  function showConfirm(d, focus) {
    var tr = ui.body.querySelector('tr[data-doc="' + CSS.escape(d.doc) + '"]');
    if (!tr) return;
    var old = ui.body.querySelector('.cfrow');
    if (old) old.remove();
    confirming = d.doc;
    var cf = el('tr', 'cfrow'), td = el('td'), p = el('div', 'in');
    td.colSpan = 8;
    p.append(el('span', null, 'Delete "' + d.title + '" and all its drafts? It was never published. You can get it back from git.'));
    var bt = el('span', 'bt'), no = el('button', 'btn sm', 'Cancel'), yes = el('button', 'btn sm danger', 'Delete document');
    no.type = yes.type = 'button';
    var err = el('p', 'err sub'); err.setAttribute('role', 'alert'); err.hidden = true;
    no.onclick = function () { confirming = null; cf.remove(); };
    yes.onclick = function () {
      yes.disabled = no.disabled = true;
      err.hidden = true;
      DK.api('/api/docs/' + encodeURIComponent(d.doc) + '/delete', { method: 'POST', body: {} }).then(function (r) {
        confirming = null;
        showNote(r && r.warnings && r.warnings.length ? 'Deleted "' + d.title + '". ' + r.warnings.join(' ') : '');
        load();
      }, function (e) {
        yes.disabled = no.disabled = false;
        err.textContent = (e && e.error) || 'The document could not be deleted.';
        err.hidden = false;
      });
    };
    bt.append(no, yes); p.append(bt, err); td.append(p); cf.append(td); tr.after(cf);
    if (focus !== false) no.focus();
  }
  function showNote(text) {
    if (!ui.note) return;
    ui.note.textContent = text;
    ui.note.hidden = !text;
  }
  function confirmDelete(d) { showConfirm(d, true); }

  // ---------- unpublish (0.5.2): the app's confirm box; "Keep it live" has the focus, nothing is sent until Unpublish ----------
  function confirmUnpublish(d) {
    var choices = d.unpublish || [];
    if (!choices.length) return;
    var opener = document.activeElement;
    var scrim = el('div', 'ac-dlg dkunpub'), box = el('div', 'cfbox'), h = el('h2', null, 'Unpublish ' + d.title + '?');
    h.id = 'unpub-t';
    scrim.setAttribute('role', 'dialog'); scrim.setAttribute('aria-modal', 'true'); scrim.setAttribute('aria-labelledby', 'unpub-t');
    var body = el('p', 'unpub-body'), sel = null;
    function current() { return sel ? choices[Number(sel.value)] : choices[0]; }
    function say() {
      var c = current();
      body.textContent = (c.url ? 'The page at ' + c.url : 'The page') + ' leaves the site (' + c.label + '). ' +
        'Its file is kept, so publishing again brings it back.';
    }
    box.append(h);
    if (choices.length > 1) {
      var lab = el('label', 'field'); sel = el('select');
      choices.forEach(function (c, i) { sel.append(new Option(c.label + (c.head ? ' (' + c.head + ')' : ''), String(i))); });
      sel.onchange = say;
      lab.append(el('span', null, 'From'), sel);
      box.append(lab);
    }
    say();
    var err = el('p', 'err'); err.hidden = true; err.setAttribute('role', 'alert');
    var row = el('div', 'row'), no = el('button', 'btn', 'Keep it live'), yes = el('button', 'btn danger', 'Unpublish');
    no.type = yes.type = 'button';
    row.append(no, yes);
    box.append(body, err, row);
    scrim.append(box);
    function close() {
      document.removeEventListener('keydown', key, true);
      scrim.remove();
      if (opener && opener.focus && document.contains(opener)) opener.focus();
    }
    function key(e) {
      if (e.key === 'Escape') { e.stopPropagation(); close(); return; }
      if (e.key === 'Tab') {
        var f = [].slice.call(box.querySelectorAll('select,button:not(:disabled)'));
        var i = f.indexOf(document.activeElement);
        if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
      }
    }
    no.onclick = close;
    scrim.addEventListener('mousedown', function (e) { if (e.target === scrim) close(); });
    yes.onclick = function () {
      var c = current();
      yes.disabled = no.disabled = true;
      err.hidden = true;
      var ask = { target: c.target };
      if (c.head) ask.head = c.head;
      DK.api('/api/docs/' + encodeURIComponent(d.doc) + '/unpublish', { method: 'POST', body: ask }).then(function () {
        close();
        showNote('Unpublishing "' + d.title + '" from ' + c.label + '. Progress is in Jobs.');
        load();
      }, function (e) {
        yes.disabled = no.disabled = false;
        err.textContent = (e && e.error) || 'It could not be unpublished. Try again.';
        err.hidden = false;
      });
    };
    document.addEventListener('keydown', key, true);
    document.body.append(scrim);
    no.focus();
  }

  // ---------- loading ----------
  function load() {
    var mine = ++seq;
    return DK.api(query()).then(function (r) {
      if (mine !== seq) return;
      data = r; loadError = null; pageNo = r.page || 1;
      redraw();
    }, function (e) {
      if (mine !== seq) return;
      if (!data) { loadError = (e && e.error) || 'The documents could not be read.'; redraw(); }
    });
  }
  function redraw() {              // never pull a menu out from under a hand
    if (menuOpen()) { setTimeout(function () { if (ui.body) redraw(); }, 800); return; }
    draw();
  }

  // ---------- the Next card (0.5.3): on a laptop server, once any document has a live publish ----------
  // Three docs links at the release the server runs (a `.dev` build: main). Its x hides it for good in this browser.
  // DK.nextCard.place(parent, before) puts it in `parent` (the Documents page; the canvas's view, doc.js) or takes it out.
  var NEXT_KEY = 'dk-next-dismissed', REPO = 'https://github.com/DataKitchen/dockitchen';
  var NEXT = [['Invite a reviewer', 'docs/how-to/set-it-up-for-a-team.md'],
              ['Connect a GitHub or GitLab repo', 'docs/how-to/connect-a-repo.md'],
              ['Publish to your real site', 'docs/how-to/write-a-destination.md']];
  function nextCard(w) {
    var card = el('section', 'dk-next'), head = el('div', 'dk-next-head'), h = el('h2', null, 'Next steps');
    h.id = 'dk-next-h' + (++nextSeq);
    card.setAttribute('aria-labelledby', h.id);
    var x = el('button', 'dk-next-x', '\u00d7');
    x.type = 'button';
    x.setAttribute('aria-label', 'Dismiss next steps');
    x.onclick = function () { DK.store.set(NEXT_KEY, '1'); card.remove(); };
    head.append(h, x);
    var ref = w.version && !/\.dev/.test(w.version) ? 'v' + w.version : 'main', ul = el('ul');
    NEXT.forEach(function (n) {
      var a = el('a', null, n[0]), li = el('li');
      a.href = REPO + '/blob/' + ref + '/' + n[1];
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      li.append(a);
      ul.append(li);
    });
    card.append(head, ul);
    return card;
  }
  var nextSeq = 0;
  // place() draws from the workspace answer on hand (no request); refresh() asks again (laptop only, at most once per
  // half second) and then places: called on `doc`/`docs` events, which a publish sends, never on `jobs`.
  var nextTimer = null;
  function nextDraw(parent, before, w) {
    if (!parent.isConnected) return;
    var old = parent.querySelector(':scope > .dk-next');
    var show = w && w.laptop && w.published_any && !DK.store.get(NEXT_KEY);
    if (!show) { if (old) old.remove(); return; }
    if (old) return;
    parent.insertBefore(nextCard(w), before && before.parentNode === parent ? before : parent.firstChild);
  }
  DK.nextCard = {
    place: function (parent, before) {
      DK.workspace().then(function (w) { nextDraw(parent, before, w); }, function () { /* no answer: no card */ });
    },
    refresh: function (parent, before) {
      if (DK.store.get(NEXT_KEY)) { nextDraw(parent, before, null); return; }
      DK.workspace().then(function (w) {
        if (!w || !w.laptop) return;          // off laptop nothing more is asked
        clearTimeout(nextTimer);
        nextTimer = setTimeout(function () {
          DK.workspace(true).then(function (f) { nextDraw(parent, before, f); }, function () {});
        }, 500);
      }, function () {});
    }
  };

  // ---------- page ----------
  function render(main) {
    // the heading's row: "Documents" on the left, New document at the right (0.6.2); on a narrow window the button
    // wraps under the heading
    var ph = el('div', 'ph'), head = el('div', 'phmain'), row = el('div', 'phrow'), acts = el('div', 'acts'), nu = el('a', 'btn pri', 'New document');
    nu.href = '/new';
    acts.append(nu);
    row.append(el('h1', null, 'Documents'), acts);
    head.append(row, el('p', null, 'Every document in this workspace. Open one to see its flow and its latest text.'));
    ph.append(head);

    var tb = el('div', 'toolbar');
    var c1 = el('label', 'ctl'), search = el('input');
    search.type = 'search'; search.placeholder = 'Title or template'; search.value = q;
    search.setAttribute('autocomplete', 'off');
    c1.append(el('span', null, 'Search'), search);
    var c2 = el('label', 'ctl fit'), sel = el('select');
    c2.append(el('span', null, 'Template'), sel);
    var c3 = el('div', 'ctl fit'), lab = el('span', null, 'Published'), seg = el('div', 'seg');
    lab.id = 'pubseg-l';
    seg.setAttribute('role', 'group'); seg.setAttribute('aria-labelledby', 'pubseg-l');
    [['', 'All'], ['pub', 'Yes'], ['unpub', 'No']].forEach(function (o) {
      var b = el('button', null, o[1]);
      b.type = 'button'; b.dataset.p = o[0];
      b.setAttribute('aria-pressed', String(fpub === o[0]));
      b.onclick = function () {
        fpub = o[0];
        Array.prototype.forEach.call(seg.children, function (x) { x.setAttribute('aria-pressed', String(x === b)); });
        refilter();
      };
      seg.append(b);
    });
    c3.append(lab, seg);
    var count = el('span', 'count'); count.setAttribute('aria-live', 'polite');
    tb.append(c1, c2, c3, count);

    var wrap = el('div', 'panel tablewrap'), table = el('table'), thead = el('thead'), hr = el('tr'), body = el('tbody');
    [['Title', ''], ['Template', 'hide-sm'], ['Status', ''], ['Last step', 'hide-sm'], ['Words', 'num hide-sm'],
     ['Published', 'hide-sm'], ['Changed', 'hide-sm']].forEach(function (c) { hr.append(el('th', c[1] || null, c[0])); });
    var last = el('th'), sr = el('span', 'sr', 'Actions');
    last.append(sr); hr.append(last);
    thead.append(hr); table.append(thead, body); wrap.append(table);
    var note = el('p', 'sub note'); note.setAttribute('role', 'status'); note.hidden = true;
    var pager = el('nav', 'pager'); pager.setAttribute('aria-label', 'Document pages'); pager.hidden = true;
    main.append(ph, tb, note, wrap, pager);
    DK.nextCard.place(main, tb);
    if (DK.humanReview) DK.humanReview.waiting(main, tb);      // "Waiting for you": reviews asked of me (0.7)

    ui = { note: note, body: body, count: count, tpl: sel, search: search, pager: pager };
    search.oninput = function () {     // ask once typing pauses
      q = search.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(refilter, 250);
    };
    sel.onchange = function () { ftpl = sel.value; refilter(); };

    ['docs', 'doc', 'jobs'].forEach(function (type) {
      var fn = function () {
        load();
        if (type !== 'jobs') DK.nextCard.refresh(main, tb);
        if (type !== 'jobs' && DK.humanReview) DK.humanReview.waiting(main, tb);
      };
      DK.on(type, fn);
      handlers.push([type, fn]);
    });
    if (data) draw();
    load();
  }
  function leave() {
    clearTimeout(searchTimer);
    handlers.forEach(function (h) { DK.off(h[0], h[1]); });
    handlers = [];
    ui = {};
    seq++;
    confirming = null;
  }

  DK.page('documents', {
    match: /^\/(?:documents)?\/?$/, tab: 'documents', render: render, leave: leave,
    title: function () { return 'Documents'; }
  });
})();
