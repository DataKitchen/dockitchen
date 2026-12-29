/* DocKitchen app core: window.DK. The page registry and router (by path, history.pushState), the API client, the
   event stream, the top bar (tabs, Menu fold, document bar, Jobs slot, theme) and small helpers. Pages are separate
   files in pages/ that call DK.page(...); nothing here knows a page's content. Text from the workspace only ever
   reaches the DOM through DK.el (textContent), never as HTML.

   Start-up: the shell starts on DOMContentLoaded, which fires after every deferred script, so pages/*.js have all
   registered before the first route draws and a page's render never runs inside its own DK.page() call. A page that
   registers later (after start) re-routes only when it now owns the current path.

   Pages: DK.page(name, {match, tab, docmode?, live?, render(main, params), leave?(), title(params)}).
   - Stubs (documents, templates, settings, instructions, doc) fill the five routes until a real page of that name
     registers; resolve() tries every real page before any stub, so a stub never beats a real page.
   - DK.current() -> {name, params, spec, subscribed} describes the page on screen (null before the first route).
     `subscribed` is true when the page called DK.on for a data event (doc, docs, templates, settings, site) while it
     rendered; `handles[type]` names those events. Live updates (Task 11) re-draw the current page with DK.rerender()
     on its events unless `spec.live === false` or it handles that event itself (theme, route, jobs do not count).
   - The document bar is cleared on every route; a page sets it again in render. */
(function () {
  'use strict';
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };

  // ---------- small helpers ----------
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  // A path on this server (one leading "/", not "//" or "/\\", printable ASCII), else null: never a redirect
  // off-site (signin.safe_next is the server's twin).
  function sameOrigin(path) {
    return typeof path === 'string' && /^\/(?![\/\\])[\x21-\x7e]*$/.test(path) ? path : null;
  }
  function plural(n, word) { return n + ' ' + word + (n === 1 ? '' : 's'); }
  function leftText(seconds) {      // Design call 13: "about N min left" from 90 s, else "about N s left"
    var s = Math.max(1, Math.round(seconds));
    return s >= 90 ? 'about ' + Math.round(s / 60) + ' min left' : 'about ' + s + ' s left';
  }
  var store = {
    get: function (k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } },
    set: function (k, v) { try { window.localStorage.setItem(k, v); } catch (e) { /* private mode */ } }
  };

  // ---------- events: local (DK.emit) and the server's stream (/api/events) share one registry ----------
  var listeners = {}, source = null, sourceTypes = {};
  // the workspace's data events (live updates, Task 11): a page that subscribes to one handles it itself
  var DATA_EVENTS = { doc: true, docs: true, templates: true, settings: true, site: true };
  function on(type, fn) {
    (listeners[type] = listeners[type] || []).push(fn);
    if (rendering && DATA_EVENTS[type]) { rendering.subscribed = true; rendering.handles[type] = true; }
    if (type !== 'theme' && type !== 'route') connect(type);
  }
  function off(type, fn) {
    var l = listeners[type] || [], i = l.indexOf(fn);
    if (i >= 0) l.splice(i, 1);
  }
  function emit(type, data) {
    (listeners[type] || []).slice().forEach(function (fn) {
      try { fn(data); } catch (e) { if (window.console) console.error(e); }
    });
  }
  function connect(type) {
    if (!window.EventSource) return;
    sourceTypes[type] = true;
    if (!source) { open(); return; }
    if (!source.__types[type]) listen(source, type);
  }
  function listen(src, type) {
    src.__types[type] = true;
    src.addEventListener(type, function (ev) {
      var data = null;
      try { data = ev.data ? JSON.parse(ev.data) : null; } catch (e) { data = null; }
      emit(type, data);
    });
  }
  function open() {
    var src = new EventSource('/api/events');
    src.__types = {};
    source = src;
    Object.keys(sourceTypes).forEach(function (t) { listen(src, t); });
    // An event published before the stream opened (the page is drawn first) or while it was down reached no one:
    // fetch the jobs again once it is open, or a job that started meanwhile never shows.
    src.onopen = function () { if (sourceTypes.jobs) emit('jobs', null); };
    src.onerror = function () {          // reconnect after 1 s, always
      src.close();
      if (source === src) { source = null; setTimeout(function () { if (!source) open(); }, 1000); }
    };
  }

  // ---------- API ----------
  // `dockitchen serve` puts the session's CSRF token in <meta name="dk-csrf">; the retired `dockitchen app` put its
  // launch token in <meta name="dk-token">. Each has its own header.
  function token() {
    var m = $('meta[name="dk-csrf"]');
    if (m) return { name: 'X-DocKitchen-CSRF', value: m.getAttribute('content') || '' };
    m = $('meta[name="dk-token"]');
    return { name: 'X-DocKitchen-Token', value: m ? m.getAttribute('content') || '' : '' };
  }
  function api(path, opts) {
    opts = opts || {};
    var tok = token(), init = { method: opts.method || 'GET', headers: {}, credentials: 'same-origin' };
    init.headers[tok.name] = tok.value;
    if (opts.body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(opts.body); }
    if (opts.keepalive) init.keepalive = true;      // a save sent as the page goes away (the Notes view)
    return fetch(path, init).then(function (r) {
      return r.text().then(function (t) {
        var data = null;
        try { data = t ? JSON.parse(t) : {}; } catch (e) { data = null; }
        if (r.ok && data && typeof data === 'object') return data;
        if (r.status === 401 && $('meta[name="dk-csrf"]')) {      // the session ended: sign in again, then come back here
          window.location.assign('/signin?next=' + encodeURIComponent(window.location.pathname + window.location.search));
        }
        var err = data && typeof data.error === 'string' ? data.error : (r.ok ? 'The server sent something unexpected.' : (r.statusText || 'Request failed'));
        var out = { status: r.status, error: err };
        if (data && typeof data === 'object') Object.keys(data).forEach(function (k) { if (!(k in out)) out[k] = data[k]; });
        throw out;
      });
    }, function () { throw { status: 0, error: 'Cannot reach the app. Is dockitchen serve still running?' }; });
  }

  // ---------- menus ----------
  function closeMenus() {
    $$('.menu').forEach(function (m) { m.remove(); });
    $$('[aria-haspopup][aria-expanded="true"]').forEach(function (b) { b.setAttribute('aria-expanded', 'false'); });
  }

  // ---------- document menu registry (Design call 3) ----------
  var menuItems = [];
  var docMenu = {
    add: function (item) { menuItems.push(item); },
    // the items for one document, in order: {label, sub, danger, disabled, run}; an item whose `shown(doc)` is false is left out
    items: function (doc) {
      return menuItems.filter(function (it) { return !it.shown || it.shown(doc); }).sort(function (a, b) { return (a.order || 0) - (b.order || 0); }).map(function (it) {
        var en = it.enabled ? it.enabled(doc) : true;
        return { label: it.label, sub: typeof en === 'string' ? en : (it.sub || ''), danger: !!it.danger, disabled: en === false || typeof en === 'string', run: it.run };
      });
    },
    // open the menu under `btn` (inside a .menuwrap); items run with `doc`
    open: function (btn, doc) {
      closeMenus();
      btn.setAttribute('aria-expanded', 'true');
      var m = el('div', 'menu');
      m.setAttribute('role', 'menu');
      var sepDone = false;
      docMenu.items(doc).forEach(function (it) {
        if (it.danger && !sepDone) { m.append(el('hr')); sepDone = true; }
        var b = el('button', it.danger ? 'del' : null, it.label);
        b.type = 'button';
        b.setAttribute('role', 'menuitem');
        if (it.sub) b.append(el('small', null, it.sub));
        if (it.disabled) b.setAttribute('aria-disabled', 'true');
        else b.onclick = function (e) { e.stopPropagation(); closeMenus(); it.run(doc); };
        m.append(b);
      });
      btn.parentNode.append(m);
      var first = m.querySelector('button'); if (first) first.focus();
      m.addEventListener('keydown', function (e) {
        var items = $$('button:not([aria-disabled])', m), i = items.indexOf(document.activeElement);
        if (!items.length) return;
        if (e.key === 'ArrowDown') { e.preventDefault(); items[(i + 1) % items.length].focus(); }
        if (e.key === 'ArrowUp') { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
        if (e.key === 'Escape') { e.stopPropagation(); closeMenus(); btn.focus(); }
      });
    }
  };

  // ---------- canvas bridge targets (Task 4) ----------
  var hostActions = Object.create(null);    // no inherited names: hostActions.constructor is no action
  function hostAction(name, fn) { hostActions[name] = fn; }

  // ---------- theme ----------
  var THEME_KEY = 'dk-app-theme', MODES = ['auto', 'light', 'dark'];
  function themeGet() { return document.documentElement.dataset.theme || 'auto'; }
  function themeIcon() {
    var t = themeGet(), b = $('#c-theme');
    b.replaceChildren(window.DKIcons.node(t));
    b.setAttribute('aria-label', 'Theme: ' + t);
    b.title = 'Theme: ' + t + ' (click to change)';
  }
  function themeSet(m) {
    if (MODES.indexOf(m) < 0) m = 'auto';
    if (m === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = m;
    store.set(THEME_KEY, m);
    themeIcon();
    emit('theme', m);
  }
  var theme = { get: themeGet, set: themeSet, key: THEME_KEY };

  // ---------- top bar: tabs, Menu fold ----------
  var TOP, MB;
  function setMenu(open, focusFirst) {
    TOP.classList.toggle('menuopen', open);
    MB.setAttribute('aria-expanded', String(open));
    if (open && focusFirst) { var a = $('#navtabs a[aria-current="page"]') || $('#navtabs a'); a.focus(); }
  }
  function fold() {
    var f = window.innerWidth <= 960;      // a document's bar has its own row (Task 48e): the same fold everywhere
    TOP.classList.toggle('folded', f);
    if (!f) setMenu(false);
  }
  function wireTopBar() {
    TOP = $('.top'); MB = $('#menubtn');
    MB.onclick = function (e) { e.stopPropagation(); setMenu(!TOP.classList.contains('menuopen'), e.detail === 0); };
    $('#navwrap').addEventListener('keydown', function (e) {
      if (!TOP.classList.contains('menuopen')) {
        if (e.key === 'ArrowDown' && e.target === MB) { e.preventDefault(); setMenu(true, true); }
        return;
      }
      var links = $$('#navtabs a'), i = links.indexOf(document.activeElement);
      if (e.key === 'Escape') { e.stopPropagation(); setMenu(false); MB.focus(); }
      else if (e.key === 'ArrowDown') { e.preventDefault(); links[(i + 1) % links.length].focus(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); links[(i - 1 + links.length) % links.length].focus(); }
    });
    $('#navwrap').addEventListener('focusout', function (e) {
      if (TOP.classList.contains('folded') && e.relatedTarget && !$('#navwrap').contains(e.relatedTarget)) setMenu(false);
    });
    document.addEventListener('click', function (e) {
      if (TOP.classList.contains('menuopen') && !e.target.closest('#navwrap')) setMenu(false);
      if (!$('#jobs').hidden && !e.target.closest('#jobs, #jobsbtn')) jobsSlot.toggle(false);
      if (!e.target.closest('.menuwrap')) closeMenus();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape') return;
      if (!$('#jobs').hidden) { jobsSlot.toggle(false); $('#jobsbtn').focus(); }
      closeMenus();
    });
    window.addEventListener('resize', function () { fold(); if (!$('#jobs').hidden) jobsSlot.place(); });
    // --hdr-h: the header's height without its bottom hairline (52px; more on a document's pages, where the
    // document bar is a second row), for whatever sits or sticks under the header
    var hdr = function () { document.documentElement.style.setProperty('--hdr-h', TOP.clientHeight + 'px'); };
    hdr();
    if (window.ResizeObserver) new ResizeObserver(hdr).observe(TOP); else window.addEventListener('resize', hdr);
    $('#c-theme').onclick = function () { themeSet(MODES[(MODES.indexOf(themeGet()) + 1) % MODES.length]); };
    $('#jobsbtn').onclick = function (e) { e.stopPropagation(); jobsSlot.toggle(); };
    $('#acctbtn').onclick = function (e) { e.stopPropagation(); account.toggle(); };
  }

  // ---------- the signed-in person and Sign out (0.6.2) ----------
  // The shell's dk-user meta names the person: a server with sign-in sets it, a laptop (no sign-in there) never does.
  // Sign out posts /signout, which ends this session (audited "signout"), then goes to the sign-in page.
  var account = {
    show: function () {
      var m = $('meta[name="dk-user"]'), box = $('#acct'), b = $('#acctbtn'), name = m ? m.getAttribute('content') || '' : '';
      box.hidden = LAPTOP || !$('meta[name="dk-csrf"]') || !name;
      b.textContent = name; b.title = 'Signed in as ' + name;
      b.setAttribute('aria-label', 'Signed in as ' + name + ': account menu');
      account.name = name;
    },
    toggle: function () {
      var b = $('#acctbtn');
      if ($('#acct .menu')) { closeMenus(); return; }
      closeMenus();
      b.setAttribute('aria-expanded', 'true');
      var m = el('div', 'menu'), out = el('button', null, 'Sign out');
      m.setAttribute('role', 'menu');
      out.type = 'button'; out.setAttribute('role', 'menuitem');
      out.onclick = function (e) { e.stopPropagation(); account.signOut(out); };
      m.append(el('div', 'who', 'Signed in as ' + account.name), out);
      $('#acct').append(m);
      out.focus();
      m.addEventListener('keydown', function (e) {
        if (e.key === 'Escape') { e.stopPropagation(); closeMenus(); b.focus(); }
      });
    },
    signOut: function (btn) {
      btn.setAttribute('aria-disabled', 'true');
      api('/signout', { method: 'POST', body: {} }).then(function (r) {
        window.location.assign(sameOrigin(r && r.next) || '/signin');
      }, function () { window.location.assign('/signin'); });
    }
  };

  // ---------- Jobs slot (Task 7 fills it) ----------
  var jobsSlot = {
    get list() { return $('#joblist'); },
    setCount: function (running) {
      $('#jobcount').textContent = running ? '· ' + running + ' running' : '· none running';
      $('#jobcount-s').textContent = running ? String(running) : '';
      $('#jobsbtn').setAttribute('aria-label', 'Jobs, ' + (running ? running + ' running' : 'none running'));
    },
    place: function () {       // under the Jobs button, right edges lined up, kept on screen
      var p = $('#jobs'), r = $('#jobsbtn').getBoundingClientRect(), w = Math.min(440, window.innerWidth - 32);
      var right = Math.max(16, Math.min(window.innerWidth - r.right, window.innerWidth - w - 16));
      p.style.top = Math.round(r.bottom + 6) + 'px';
      p.style.right = Math.round(right) + 'px';
      p.style.maxHeight = 'calc(100vh - ' + Math.round(r.bottom + 22) + 'px)';
    },
    toggle: function (force) {
      var p = $('#jobs'), open = force != null ? force : p.hidden;
      if (open) jobsSlot.place();
      p.hidden = !open;
      $('#jobsbtn').setAttribute('aria-expanded', String(open));
      emit('jobspanel', open);
    }
  };

  // ---------- document bar (top bar, document part) ----------
  var bar = { action: null, publish: null, ask: null, progress: null };
  var docbar = {
    // set({title, status: {word, tone}, action, publish, progress}): only the keys given change
    //   action:   {label, primary?, disabled?: boolean|string (the string is the tooltip), run()} | null
    //   publish:  {visible, primary?, label?, disabled?: boolean|string, run?()} | null
    //   ask:      {visible, disabled?: boolean|string, run?()} | null   (0.7.1: "Ask for a review…", a team server's)
    //   progress: {text, title?, label? (Cancel's accessible name), cancel()} | null
    set: function (o) {
      if ('title' in o) { var t = $('#c-title'); t.textContent = o.title || ''; t.title = o.title || ''; }
      if ('status' in o) {
        var s = $('#c-status'), st = o.status || { word: '', tone: 'idle' };
        s.textContent = st.word || '';
        s.className = 'st ' + (st.tone || 'idle');
        s.title = st.word || '';
        s.hidden = !st.word;
      }
      if ('action' in o) {
        bar.action = o.action || null;
        var rb = $('#c-rb'), a = bar.action;
        rb.hidden = !a;
        if (a) {
          rb.textContent = a.label;
          rb.className = 'btn' + (a.primary ? ' pri' : '');
          var off = !!a.disabled;
          if (off) rb.setAttribute('aria-disabled', 'true'); else rb.removeAttribute('aria-disabled');
          rb.title = typeof a.disabled === 'string' ? a.disabled : (a.title || '');
        }
      }
      if ('publish' in o) {
        bar.publish = o.publish || null;
        var pb = $('#c-pub'), p = bar.publish;
        pb.hidden = !(p && p.visible);
        if (p) {
          pb.textContent = p.label || 'Publish…';
          pb.className = 'btn' + (p.primary ? ' pri' : '');
          if (p.disabled) pb.setAttribute('aria-disabled', 'true'); else pb.removeAttribute('aria-disabled');
          pb.title = typeof p.disabled === 'string' ? p.disabled : '';
        }
      }
      if ('ask' in o) {
        bar.ask = o.ask || null;
        var ab = $('#c-ask'), k = bar.ask;
        ab.hidden = !(k && k.visible);
        if (k) {
          if (k.disabled) ab.setAttribute('aria-disabled', 'true'); else ab.removeAttribute('aria-disabled');
          ab.title = typeof k.disabled === 'string' ? k.disabled : 'Ask someone to read it and say yes before it is published live';
        }
      }
      if ('progress' in o) {
        bar.progress = o.progress || null;
        var jp = $('#c-jprog'), jc = $('#c-jcancel'), g = bar.progress;
        jp.hidden = !g;
        jc.hidden = !(g && g.cancel);
        if (g) {
          jp.textContent = g.text || '';
          jp.title = g.title || '';
          if (g.label) jc.setAttribute('aria-label', g.label);
        }
      }
    },
    clear: function () {
      docbar.set({ title: '', status: null, action: null, publish: null, ask: null, progress: null });
    }
  };
  function wireDocbar() {
    $('#c-rb').onclick = function () { var a = bar.action; if (a && !a.disabled && a.run) a.run(); };
    $('#c-pub').onclick = function () { var p = bar.publish; if (p && !p.disabled && p.run) p.run(); };
    $('#c-ask').onclick = function () { var k = bar.ask; if (k && !k.disabled && k.run) k.run(); };
    $('#c-jcancel').onclick = function () { var g = bar.progress; if (g && g.cancel) g.cancel(); };
  }

  // ---------- pages and the router ----------
  var pages = [], current = null, started = false, rendering = null;
  function page(name, spec) {
    spec.name = name;
    var i = pages.findIndex(function (p) { return p.name === name; });
    if (i >= 0) pages[i] = spec; else pages.push(spec);
    // a page that arrives after start-up draws only if it now owns the current path
    // (in a microtask: the registering script has finished, so its own helpers are defined when render runs)
    if (started && (!current || current.spec !== spec)) {
      Promise.resolve().then(function () {
        var hit = resolve(location.pathname);
        if (hit && hit.spec === spec && (!current || current.spec !== spec)) route();
      });
    }
  }
  function resolve(path) {          // real pages first, then stubs
    for (var pass = 0; pass < 2; pass++) {
      for (var i = 0; i < pages.length; i++) {
        if (!!pages[i].stub !== (pass === 1)) continue;
        var m = pages[i].match.exec(path);
        if (m) return { spec: pages[i], params: m.slice(1).map(function (p) { return p == null ? p : safeDecode(p); }) };
      }
    }
    return null;
  }
  function safeDecode(s) { try { return decodeURIComponent(s); } catch (e) { return s; } }

  function route() {
    if (setupDue && location.pathname !== '/setup') history.replaceState({}, '', '/setup');    // no model yet: the key screen
    var hit = resolve(location.pathname);
    if (current && current.spec.leave) { try { current.spec.leave(); } catch (e) { if (window.console) console.error(e); } }
    closeMenus(); setMenu(false);
    var main = $('#main'), view = $('#v-doc');
    main.replaceChildren();
    if (!hit) hit = { spec: notFound, params: [] };
    var spec = hit.spec;
    hit.name = spec.name; hit.subscribed = false; hit.handles = {};
    current = hit;
    document.body.classList.toggle('docmode', !!spec.docmode);
    view.hidden = !spec.docmode;
    $$('.top .tabs a').forEach(function (a) {
      if (a.dataset.tab === spec.tab) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    });
    var t = '';
    try { t = spec.title ? spec.title(hit.params) : ''; } catch (e) { t = ''; }
    document.title = t ? t + ' · DocKitchen' : 'DocKitchen';
    docbar.clear();
    rendering = hit;
    try { spec.render(main, hit.params); }
    catch (e) {
      if (window.console) console.error(e);
      main.replaceChildren(emptyState('This page could not be shown', 'Reload it, or open another section.'));
    } finally { rendering = null; }
    fold();
    emit('route', { name: spec.name, params: hit.params, path: location.pathname });
    document.documentElement.dataset.dkReady = spec.name;
  }
  function go(path, opts) {
    if (path !== location.pathname + location.search) history[opts && opts.replace ? 'replaceState' : 'pushState']({}, '', path);
    route();
    window.scrollTo(0, 0);
  }
  function emptyState(title, text) {
    var e = el('div', 'empty'); e.append(el('b', null, title), el('span', null, text)); return e;
  }

  // Stubs: each real page replaces the one of its name (same DK.page name). Until then the shell still routes.
  var notFound = { name: 'not-found', tab: '', match: /^$/, title: function () { return 'Not found'; },
    render: function (main) { main.append(emptyState('Page not found', 'Pick a section above.')); } };
  function stub(name, tab, match, docmode, label) {
    page(name, { match: match, tab: tab, docmode: docmode, stub: true, title: function () { return label; },
      render: function (main) {
        if (docmode) { $('#v-doc').replaceChildren(emptyState('This page is not installed', 'This build of the app has no page for it.')); return; }
        var h = el('div', 'ph'), d = el('div'); d.append(el('h1', null, label)); h.append(d);
        main.append(h, emptyState('This page is not installed', 'This build of the app has no page for it.'));
      } });
  }
  stub('documents', 'documents', /^\/(?:documents)?\/?$/, false, 'Documents');
  stub('templates', 'templates', /^\/templates(?:\/([^/]+))?\/?$/, false, 'Templates');
  stub('settings', 'settings', /^\/settings\/?$/, false, 'Settings');
  stub('instructions', 'instructions', /^\/instructions\/?$/, false, 'Instructions');
  stub('doc', 'documents', /^\/docs\/([^/]+)(?:\/steps\/([^/]+))?\/?$/, true, 'Document');

  function linkClicks() {
    document.addEventListener('click', function (e) {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      var a = e.target.closest && e.target.closest('a[href]');
      if (!a || a.target || a.hasAttribute('download') || a.origin !== location.origin) return;
      if (!resolve(a.pathname)) return;
      e.preventDefault();
      go(a.pathname + a.search);
    });
    window.addEventListener('popstate', function () { route(); });
  }

  // ---------- the workspace answer (GET /api/workspace), kept for pages that need it ----------
  // On a laptop-mode server (the shell's <meta name="dk-laptop">) every answer also says whether the key screen is
  // still due (`setup`): until a model is chosen, every page route goes to /setup (0.5.3 Task 9).
  var LAPTOP = !!$('meta[name="dk-laptop"]'), setupDue = false, lastWs = null;
  function workspace(fresh) {       // a promise of the answer; `fresh` asks again, else the last (or pending) one
    if (lastWs && !fresh) return lastWs;
    var p = api('/api/workspace');
    lastWs = p;
    p.then(function (w) { if (LAPTOP && w) setupDue = !!w.setup; }, function () { if (lastWs === p) lastWs = null; });
    return p;
  }

  // ---------- workspace label (Design call 16c): name over "branch · state" ----------
  function workspaceLabel(fresh) {     // the first load shares the one answer (welcome.js asks too); an event asks again
    workspace(fresh === true).then(function (w) {
      $('#ws-name').textContent = w.name || '';
      var v = $('#app-ver'); if (v && w.version) { v.textContent = 'v' + w.version; v.parentNode.title = 'DocKitchen ' + w.version; }
      var g = w.git || {};
      var inst = $('meta[name="dk-instance"]'), iname = inst ? inst.getAttribute('content') || '' : '';
      var state = g.branch ? g.branch + ' · ' + g.state : (g.state || '');
      // a named server instance says so in the header, with the workspace's state ("default" is not worth a word)
      $('#ws-state').textContent = [iname && iname !== 'default' ? 'instance ' + iname : '', state].filter(Boolean).join(' · ');
    }, function () { /* the label stays empty */ });
  }

  window.DK = {
    el: el, api: api, page: page, go: go, on: on, off: off, emit: emit, docMenu: docMenu, closeMenus: closeMenus,
    hostAction: hostAction, hostActions: hostActions, docbar: docbar, jobsSlot: jobsSlot, theme: theme,
    plural: plural, leftText: leftText, store: store, emptyState: emptyState, rerender: route, workspace: workspace,
    current: function () { return current; },
    get main() { return $('#main'); }, get docView() { return $('#v-doc'); }
  };

  function start() {
    wireTopBar(); wireDocbar(); linkClicks(); account.show();
    themeIcon(); jobsSlot.setCount(0);
    workspaceLabel();
    function again() { workspaceLabel(true); }
    on('docs', again); on('site', again);
    started = true;
    firstRoute();
  }

  // ---------- where the first route goes (0.5.3) ----------
  // An ordered list, read top to bottom against the /api/workspace answer; the first rule that returns a path wins and
  // replaces the URL before the first page draws. Keep the order: the key screen (Task 9) is FIRST, above the
  // first-page rule (Task 12), so a laptop with no model and no documents gets the key screen first.
  // A rule only asks for the answer when `needs(path)` says so; no rule needing it means no wait. Both need a laptop
  // (the shell's dk-laptop meta), so every other server draws at once, as in 0.5.2.
  var START_RULES = [
    { name: 'setup', needs: function () { return LAPTOP; },        // a laptop with no model yet: /setup, on every path
      to: function (w, path) { return w.setup && path !== '/setup' ? '/setup' : null; } },
    { name: 'first-page', needs: function (path) { return LAPTOP && path === '/'; },     // a laptop with no documents yet
      to: function (w, path) { return path === '/' && w.laptop && w.documents === 0 ? '/new?first=1' : null; } }
  ];
  function firstRoute() {
    var path = location.pathname, rules = START_RULES.filter(function (r) { return r.needs(path); });
    if (!rules.length) { route(); return; }
    workspace().then(function (w) {
      for (var i = 0; w && i < rules.length; i++) {
        var to = rules[i].to(w, location.pathname);
        if (to) { history.replaceState({}, '', to); break; }
      }
    }, function () { /* no answer: the page asked for, as before */ }).then(route);
  }
  // always on DOMContentLoaded (after the deferred page scripts); only a script loaded after it starts at once
  if (document.readyState === 'complete') start(); else document.addEventListener('DOMContentLoaded', start);
})();
