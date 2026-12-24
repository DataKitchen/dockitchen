/* The New document page (Step 2.6, plan B17, Task 48b): /new. Writing first: on the left a white page with the template
   bar, the working title and the notes; on the right the tools panel with three tabs (Template, Think, Examples) and a
   foot that drafts. Each column scrolls on its own; below 900px wide they stack and the page scrolls.

   Data: GET /api/templates (each with category, calls, calls_draft, title_key, notes_key, links_key), POST
   /api/new/think + GET /api/new/think/<job> (one model call each, a background job), GET /api/new/examples?sort=,
   POST /api/templates/<t>/start {title, notes, inputs, draft, reviews, voice}, GET /api/me/voice (the voice picker).

   The parts are functions of one writer object `w` (DK.newdoc.mount(container, opts) makes it), so a document's own
   Notes view (notes.js, /docs/<doc>/notes) reuses the template bar, the tools panel, its tabs and the foot with an
   existing document. Its opts:
     doc, title, notes, template, templateLabel   the document and what GET /api/docs/<doc>/notes said
     tab            the tab it opens on ('think')
     readOnly       someone else claims the document: the fields are read-only, nothing writes the notes, no template
                    can be picked
     lockFields     the fields only are read-only (a document with no template has no notes inputs yet)
     banner(w)      a node above the template bar (or null)
     foot(w)        the panel's foot (DK.newdoc.foot is /new's; with a doc it drafts that document)
     onChange(w, discrete)   an edit: typed (false) or put in by a tool, an angle or a source (true)
     onBlur(w)      the title or the notes lost focus
     onPick(w, name)         a template was picked (the Notes view's Switch)
     beforeDraft()  a promise settled before Draft it posts (the Notes view saves first)
   The template bar then says Switch, and the Template tab switches. For /new the title and notes are kept in this
   browser (DK.store) until the document is made, so a reload or a detour to another page loses nothing. Workspace text
   reaches the page only through DK.el (textContent).

   The first page (0.5.3, /new?first=1; a laptop server with no documents opens it at /): a heading, one prompt box,
   the cost line from the short-post template ("About N model calls, roughly $X", or "on your Claude plan") and Write
   it, which starts short-post with the box as its topic and the box's first sentence as the title, then opens the
   canvas. No confirm: the cost is on the page before the press. */
(function () {
  'use strict';
  var DK = window.DK, el = DK.el;
  var STORE = 'dk-new-notes';
  var HELPERS = [['angles', 'Find angles'], ['questions', 'Ask me questions'], ['reader', 'Read it as the reader'],
                 ['outline', 'Rough outline']];
  var SORTS = [['longest', 'Longest'], ['newest', 'Newest'], ['published', 'Most published']];
  var TABS = [['template', 'Template'], ['think', 'Think'], ['examples', 'Examples']];
  var POLL_MS = 1000;
  var current = null;          // the writer on screen

  function plural(n, w) { return DK.plural(n, w); }
  function num(n) { return Number(n || 0).toLocaleString('en-US'); }
  function callsText(n) { return n === 1 ? '1 model call' : 'about ' + n + ' model calls'; }
  function button(cls, text, onclick) {
    var b = el('button', cls, text);
    b.type = 'button';
    if (onclick) b.onclick = onclick;
    return b;
  }
  function eyebrow(text, tag) { return el(tag || 'span', 'nd-eyebrow', text); }
  function load() {
    try { return JSON.parse(DK.store.get(STORE) || '{}') || {}; } catch (e) { return {}; }
  }

  // ---------- the writer: state and its parts ----------
  function writer(opts) {
    var saved = opts.doc ? {} : load();
    var w = {
      doc: opts.doc || null,
      title: opts.title != null ? opts.title : (saved.title || ''),
      notes: opts.notes != null ? opts.notes : (saved.notes || ''),
      template: opts.template !== undefined ? opts.template : (saved.template || null),
      links: Array.isArray(saved.links) ? saved.links.filter(function (x) { return typeof x === 'string'; }) : [],
      templates: [], loaded: false, loadError: '',
      tab: opts.tab || 'template', query: '', cat: 'All', reviews: true, readOnly: !!opts.readOnly,
      locked: !!(opts.readOnly || opts.lockFields),
      suggested: null, helper: 'angles', results: {}, busy: {}, errs: {}, angle: null,
      sort: 'longest', examples: {}, exIdx: 0, exErr: '',
      source: null, footErr: '', starting: false, made: null, voice: '', voices: undefined, favorite: null,
      alive: true, ui: {}, opts: opts
    };
    w.tpl = function () { return w.templates.filter(function (t) { return t.name === w.template; })[0] || null; };
    w.save = function (discrete) {
      if (w.doc) { if (opts.onChange) opts.onChange(w, !!discrete); return; }      // the document's own page saves it
      if (w.made) return;     // made: the notes went into a document, keep no second copy
      DK.store.set(STORE, JSON.stringify({ title: w.title, notes: w.notes, template: w.template, links: w.links }));
    };
    w.setNotes = function (text) {
      if (w.locked) return;
      w.notes = text;
      if (w.ui.notes) { w.ui.notes.value = text; grow(w.ui.notes); }
      w.save(true);
    };
    w.pick = function (name) {
      if (w.doc) { if (opts.onPick && !w.readOnly) opts.onPick(w, name); return; }
      w.template = name;
      w.footErr = '';
      w.save();
      w.redraw();
    };
    w.redraw = function () {
      if (!w.alive) return;
      if (w.ui.bar) w.ui.bar.replaceWith(w.ui.bar = templateBar(w));
      if (w.ui.panel) {
        var keep = document.activeElement && document.activeElement.id;
        var scroll = w.ui.body ? w.ui.body.scrollTop : 0;
        w.ui.panel.replaceWith(w.ui.panel = toolsPanel(w));
        if (w.ui.body) w.ui.body.scrollTop = scroll;
        var f = keep && document.getElementById(keep);
        if (f && w.ui.panel.contains(f)) f.focus();
      }
    };
    return w;
  }

  // the notes grow with their text (field-sizing: content where the browser has it, else this), so the page column
  // scrolls, never the textarea
  var FIELD_SIZING = !!(window.CSS && CSS.supports && CSS.supports('field-sizing', 'content'));
  function grow(t) {
    if (FIELD_SIZING || !t) return;
    t.style.height = 'auto';
    t.style.height = t.scrollHeight + 'px';
  }

  // ---------- the writing page (left) ----------
  function templateDetail(t) {
    var bits = [t.reviewers && t.reviewers.length ? plural(t.reviewers.length, 'reviewer') : 'No reviewers'];
    bits.push(t.destinations && t.destinations.length ? 'publishes to ' + t.destinations.join(', ') : 'no destination');
    return bits.join(' · ');
  }

  function templateBar(w) {
    var t = w.tpl(), picked = !!(t || (w.doc && w.opts.templateLabel)), bar = el('div', 'nd-tbar' + (picked ? ' picked' : ''));
    bar.append(el('span', 'nd-tlabel', 'Template'));
    var note = el('span', 'nd-tnote');
    if (t) note.textContent = t.label + ' · ' + templateDetail(t);
    else if (picked) note.textContent = w.opts.templateLabel;
    else note.textContent = 'Required before you can draft.';
    bar.append(note);
    if (w.readOnly) return bar;
    var b = button('btn' + (picked ? '' : ' nd-choose'), w.doc ? (picked ? 'Switch' : 'Attach a template') : t ? 'Change' : 'Choose a template', function () {
      w.tab = 'template';
      w.redraw();
      var s = document.getElementById('nd-tsearch');
      if (s) s.focus();
    });
    bar.append(b);
    return bar;
  }

  function writingPage(w) {
    var col = el('div', 'nd-main'), pageEl = el('div', 'nd-page');
    w.ui.bar = templateBar(w);
    var tl = el('label', 'sr', 'Working title'), ti = el('input', 'nd-title');
    tl.htmlFor = ti.id = 'nd-title';
    ti.type = 'text';
    ti.placeholder = 'Working title';
    ti.value = w.title;
    ti.setAttribute('autocomplete', 'off');
    ti.oninput = function () { w.title = ti.value; w.save(); };
    ti.readOnly = w.locked;
    var nl = el('label', 'sr', 'Your notes'), na = el('textarea', 'nd-notes');
    nl.htmlFor = na.id = 'nd-notes';
    na.placeholder = 'Start writing. What happened? Who is it for? What do most people get wrong about it?';
    na.value = w.notes;
    na.oninput = function () { w.notes = na.value; grow(na); w.save(); };
    na.readOnly = w.locked;
    ti.onblur = na.onblur = function () { if (w.opts.onBlur) w.opts.onBlur(w); };
    w.ui.title = ti;
    w.ui.notes = na;
    var top = w.opts.banner ? w.opts.banner(w) : null;
    if (top) pageEl.append(top);
    pageEl.append(w.ui.bar, tl, ti, nl, na);
    col.append(pageEl);
    return col;
  }

  // ---------- the tools panel (right) ----------
  function tabsRow(w) {
    var row = el('div', 'nd-tabs');
    row.setAttribute('role', 'tablist');
    row.setAttribute('aria-label', 'Tools');
    TABS.forEach(function (d, i) {
      var on = w.tab === d[0], b = button(null, null);
      b.id = 'nd-tab-' + d[0];
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', String(on));
      b.setAttribute('aria-controls', 'nd-tabbody');
      b.tabIndex = on ? 0 : -1;
      var sub = d[0] === 'template' ? (w.tpl() ? 'Picked' : 'Required') : 'Optional';
      var s = el('span', 'nd-tsub' + (d[0] === 'template' ? (w.tpl() ? ' ok' : ' req') : ''), sub);
      b.append(el('span', null, d[1]), s);
      b.onclick = function () { w.tab = d[0]; w.redraw(); var n = document.getElementById(b.id); if (n) n.focus(); };
      b.onkeydown = function (e) {
        var k = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
        if (!k) return;
        e.preventDefault();
        w.tab = TABS[(i + k + TABS.length) % TABS.length][0];
        w.redraw();
        var n = document.getElementById('nd-tab-' + w.tab);
        if (n) n.focus();
      };
      row.append(b);
    });
    var wrap = el('div', 'nd-tabwrap');
    wrap.append(row);
    return wrap;
  }

  function toolsPanel(w) {
    var aside = el('aside', 'nd-panel');
    aside.setAttribute('aria-label', 'Writing tools');
    var body = el('div', 'nd-body');
    body.id = 'nd-tabbody';
    body.setAttribute('role', 'tabpanel');
    body.setAttribute('aria-labelledby', 'nd-tab-' + w.tab);
    if (!w.loaded) body.append(el('p', 'nd-muted', 'Reading the templates…'));
    else if (w.loadError) body.append(DK.emptyState('The templates could not be read', w.loadError));
    else if (w.tab === 'think') body.append(thinkTab(w));
    else if (w.tab === 'examples') body.append(examplesTab(w));
    else body.append(templateTab(w));
    w.ui.body = body;
    aside.append(tabsRow(w), body, (w.opts.foot || foot)(w));
    return aside;
  }

  // ---------- Template tab ----------
  function catOf(t) { return t.category || 'Other'; }

  function templateTab(w) {
    var box = el('div', 'nd-stack');
    var head = el('div');
    if (w.doc && !w.template) head.append(el('h2', 'nd-h2', 'Attach a template'),
      el('p', 'nd-lead', 'This document has none yet. Pick one; it shows what goes out of date first, if anything. Nothing reruns.'));
    else if (w.doc) head.append(el('h2', 'nd-h2', 'Switch the template'),
      el('p', 'nd-lead', 'Pick another to see which steps go out of date and what a redraft costs. Nothing changes until you confirm.'));
    else head.append(el('h2', 'nd-h2', 'Pick a template'),
      el('p', 'nd-lead', 'Required. It sets the reviewers, the voice, the shape and where it publishes.'));
    box.append(head, eyebrow('Suggested from your notes'));
    box.append(suggestions(w));

    var all = w.templates;
    var lab = el('label', 'nd-eyebrow nd-alllabel', 'All ' + plural(all.length, 'template'));
    var search = el('input', 'nd-search');
    lab.htmlFor = search.id = 'nd-tsearch';
    search.type = 'search';
    search.placeholder = 'Search templates';
    search.value = w.query;
    search.setAttribute('autocomplete', 'off');
    var cats = el('div', 'nd-chips nd-cats');
    cats.setAttribute('role', 'group');
    cats.setAttribute('aria-label', 'Categories');
    var names = ['All'];
    all.forEach(function (t) { if (names.indexOf(catOf(t)) < 0) names.push(catOf(t)); });
    if (names.indexOf(w.cat) < 0) w.cat = 'All';
    var list = el('div', 'nd-tlist');
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', 'Templates');
    function drawChips() {
      cats.replaceChildren();
      names.forEach(function (c) {
        var n = c === 'All' ? all.length : all.filter(function (t) { return catOf(t) === c; }).length;
        var b = button('nd-chip', c + ' ', function () { w.cat = c; drawChips(); drawList(); });
        b.append(el('span', 'nd-count', String(n)));
        b.setAttribute('aria-pressed', String(w.cat === c));
        cats.append(b);
      });
    }
    function drawList() {
      var q = w.query.trim().toLowerCase();
      var shown = all.filter(function (t) {
        return (w.cat === 'All' || catOf(t) === w.cat) &&
          (!q || (t.label + ' ' + (t.description || '') + ' ' + catOf(t) + ' ' + t.name).toLowerCase().indexOf(q) >= 0);
      });
      list.replaceChildren();
      var groups = [];
      shown.forEach(function (t) { if (groups.indexOf(catOf(t)) < 0) groups.push(catOf(t)); });
      groups.sort(function (a, b) { return (a === 'Other') - (b === 'Other') || a.localeCompare(b); });
      groups.forEach(function (g) {
        var grp = el('div', 'nd-group');
        grp.setAttribute('role', 'group');
        var gid = 'nd-grp-' + g.replace(/[^A-Za-z0-9]+/g, '-');
        var gh = el('span', 'nd-gname', g);
        gh.id = gid;
        grp.setAttribute('aria-labelledby', gid);
        grp.append(gh);
        shown.filter(function (t) { return catOf(t) === g; }).forEach(function (t) {
          var on = t.name === w.template, o = button('nd-opt');
          o.id = 'nd-opt-' + t.name;
          o.setAttribute('role', 'option');
          o.setAttribute('aria-selected', String(on));
          o.append(el('span', 'nd-oname', t.label));
          var desc = t.error ? "Can't read this template: " + t.error : (t.description || '');
          if (desc) o.append(el('span', 'nd-odesc', desc));
          if (t.error || w.readOnly) o.disabled = true;
          else o.onclick = function () { w.pick(t.name); };
          grp.append(o);
        });
        list.append(grp);
      });
      if (!shown.length) list.append(el('p', 'nd-muted', all.length ? 'No template matches.' : 'No templates in this workspace.'));
    }
    search.oninput = function () { w.query = search.value; drawList(); };
    drawChips();
    drawList();
    box.append(lab, search, cats, list);
    return box;
  }

  function suggestions(w) {
    var box = el('div', 'nd-stack nd-sugg');
    var busy = w.busy['suggest-template'], err = w.errs['suggest-template'], got = w.suggested;
    if (got && got.length) {
      got.forEach(function (s) {
        var t = w.templates.filter(function (x) { return x.name === s.template; })[0];
        if (!t) return;
        var on = t.name === w.template, c = button('nd-card', null, function () { w.pick(t.name); });
        if (w.readOnly) c.disabled = true;
        c.id = 'nd-sug-' + t.name;
        c.setAttribute('aria-pressed', String(on));
        var top = el('span', 'nd-cardtop');
        top.append(el('span', 'nd-oname', t.label), el('span', 'nd-cat', catOf(t)));
        c.append(top, el('span', 'nd-odesc', s.reason || ''));
        box.append(c);
      });
    } else if (!busy) {
      box.append(el('p', 'nd-muted', 'Write a few lines, then ask for two suggestions. One model call.'));
    }
    if (busy) box.append(el('p', 'nd-muted', 'Suggesting… one model call. Progress is in Jobs.'));
    if (busy && w.waits && w.waits['suggest-template']) box.append(el('p', 'nd-muted nd-wait', w.waits['suggest-template']));
    if (err) box.append(errLine(err));
    var b = button('btn nd-sm', got && got.length ? 'Suggest again' : 'Suggest from my notes', function () {
      runHelper(w, 'suggest-template');
    });
    if (busy) b.disabled = true;
    box.append(b);
    return box;
  }

  function errLine(text) {
    var p = el('p', 'nd-err', text);
    p.setAttribute('role', 'alert');
    return p;
  }

  // ---------- Think tab ----------
  function thinkTab(w) {
    var box = el('div', 'nd-stack');
    var head = el('div');
    head.append(el('h2', 'nd-h2', 'Help me think'),
      el('p', 'nd-lead', 'Optional. Works on your notes. Each helper is one model call.'));
    box.append(head, sourceRow(w));

    var hs = el('div', 'nd-chips nd-helpers');
    hs.setAttribute('role', 'group');
    hs.setAttribute('aria-label', 'Thinking helpers');
    HELPERS.forEach(function (h) {
      var b = button('nd-pill', h[1], function () {
        w.helper = h[0];
        if (!w.results[h[0]] && !w.busy[h[0]]) runHelper(w, h[0]); else w.redraw();
      });
      b.id = 'nd-helper-' + h[0];
      b.setAttribute('aria-pressed', String(w.helper === h[0]));
      hs.append(b);
    });
    box.append(hs, helperResult(w, w.helper));
    return box;
  }

  function sourceRow(w) {
    var wrap = el('div', 'nd-sources');
    var row = el('div', 'nd-chips');
    row.append(el('span', 'nd-muted', 'Add a source'));
    [['link', 'Link'], ['file', 'File'], ['meeting', 'Meeting notes']].forEach(function (s) {
      var b = button('btn nd-sm', s[1], function () { w.source = w.source === s[0] ? null : s[0]; w.redraw(); });
      b.setAttribute('aria-expanded', String(w.source === s[0]));
      row.append(b);
    });
    wrap.append(row);
    if (w.source) wrap.append(sourceForm(w, w.source));
    var t = w.tpl();
    if (w.links.length && t && t.links_key && !w.doc) {
      var ul = el('ul', 'nd-links');
      w.links.forEach(function (u, i) {
        var li = el('li');
        li.append(el('span', 'nd-url', u), button('nd-x', null, function () { w.links.splice(i, 1); w.save(); w.redraw(); }));
        li.lastChild.setAttribute('aria-label', 'Remove ' + u);
        li.lastChild.textContent = '×';
        ul.append(li);
      });
      wrap.append(eyebrow('Links for the brief'), ul);
    }
    return wrap;
  }

  function addToNotes(w, heading, text) {
    var body = String(text || '').replace(/\s+$/, '');
    if (!body) return;
    var cur = w.notes.replace(/\s+$/, '');
    w.setNotes((cur ? cur + '\n\n' : '') + '## ' + heading + '\n\n' + body + '\n');
  }

  function sourceForm(w, kind) {
    var f = el('form', 'nd-srcform');
    f.noValidate = true;
    var err = errLine('');
    err.hidden = true;
    var field, label, go = button('btn pri nd-sm', 'Add');
    go.type = 'submit';
    if (kind === 'link') {
      label = el('label', 'nd-eyebrow', 'Link');
      field = el('input');
      field.type = 'url';
      field.placeholder = 'https://example.com/page';
      var t = w.tpl();
      f.append(label, field, el('small', 'nd-muted', t && t.links_key && !w.doc ? 'It goes to the template\'s links.' : 'It is added to your notes.'));
    } else {
      label = el('label', 'nd-eyebrow', kind === 'file' ? 'Paste the file, or choose one' : 'Paste the meeting notes');
      if (kind === 'file') {
        var pick = el('input');
        pick.type = 'file';
        pick.accept = '.txt,.md,.markdown,.csv,text/plain,text/markdown';
        pick.setAttribute('aria-label', 'Choose a text file');
        pick.onchange = function () {
          var file = pick.files && pick.files[0];
          if (!file) return;
          file.text().then(function (txt) { field.value = txt; f.dataset.name = file.name; },
            function () { err.textContent = 'That file could not be read as text.'; err.hidden = false; });
        };
        f.append(pick);
      }
      field = el('textarea');
      field.rows = 5;
      f.append(label, field);
    }
    label.htmlFor = field.id = 'nd-src-field';
    f.append(err, go);
    f.onsubmit = function (e) {
      e.preventDefault();
      var v = field.value.trim();
      if (!v) { err.textContent = kind === 'link' ? 'Paste a link first.' : 'Paste some text first.'; err.hidden = false; field.focus(); return; }
      if (kind === 'link') {
        if (!/^https?:\/\/\S+$/i.test(v) && !/^\/\S*$/.test(v)) { err.textContent = 'A link starts with https://, http:// or /.'; err.hidden = false; return; }
        var t = w.tpl();
        if (t && t.links_key && !w.doc) { if (w.links.indexOf(v) < 0) w.links.push(v); w.save(); }
        else addToNotes(w, 'Link', v);
      } else {
        addToNotes(w, kind === 'file' ? 'Source: ' + (f.dataset.name || 'a file') : 'Meeting notes', v);
      }
      w.source = null;
      w.redraw();
    };
    setTimeout(function () { if (field.isConnected) field.focus(); }, 0);
    return f;
  }

  function helperResult(w, kind) {
    var box = el('div', 'nd-stack nd-result');
    box.setAttribute('aria-live', 'polite');
    var items = w.results[kind];
    if (w.busy[kind]) box.append(el('p', 'nd-muted', 'Working… one model call. Progress is in Jobs.'));
    if (w.busy[kind] && w.waits && w.waits[kind]) box.append(el('p', 'nd-muted nd-wait', w.waits[kind]));
    if (w.errs[kind]) box.append(errLine(w.errs[kind]));
    if (items && items.length) {
      if (kind === 'angles') {
        items.forEach(function (a, i) {
          var b = button('nd-card', null, function () { pickAngle(w, i); });
          b.id = 'nd-angle-' + i;
          b.setAttribute('aria-pressed', String(w.angle === i));
          b.append(el('span', 'nd-serif', a.title), el('span', 'nd-odesc', a.why || ''));
          box.append(b);
        });
        box.append(el('p', 'nd-small', 'The angle you pick goes into the brief.'));
      } else if (kind === 'reader') {
        var r = el('div', 'nd-well');
        var t = w.tpl();
        r.append(eyebrow(t ? 'How the reader of a ' + t.label.toLowerCase() + ' reads it' : 'How the reader reads it'),
          el('p', 'nd-serif', items[0]));
        box.append(r);
      } else if (kind === 'outline') {
        var ol = el('ol', 'nd-outline');
        items.forEach(function (h) { ol.append(el('li', null, h)); });
        box.append(ol);
      } else {
        items.forEach(function (q) { box.append(el('div', 'nd-well nd-serif', q)); });
      }
    }
    if (items && !w.busy[kind]) box.append(button('btn nd-sm', 'Run it again', function () { runHelper(w, kind); }));
    return box;
  }

  function pickAngle(w, i) {
    var a = (w.results.angles || [])[i];
    if (!a) return;
    w.angle = i;
    var line = 'Angle: ' + a.title;
    var lines = w.notes.split('\n');
    var at = lines.findIndex(function (l) { return /^Angle: /.test(l); });
    if (at >= 0) lines[at] = line; else lines = [line, ''].concat(w.notes ? lines : []);
    w.setNotes(lines.join('\n').replace(/\n+$/, '') + '\n');
    w.redraw();
  }

  // one model call as a job: start it, then ask for its result every second until it ends
  function runHelper(w, kind) {
    if (w.busy[kind]) return;
    if (!w.title.trim() && !w.notes.trim()) {
      w.errs[kind] = 'Write a title or some notes first.';
      w.redraw();
      return;
    }
    w.busy[kind] = true;
    w.errs[kind] = '';
    w.redraw();
    var body = { kind: kind, title: w.title, notes: w.notes };
    if (w.template) body.template = w.template;
    w.waits = w.waits || {};
    w.waits[kind] = '';
    function done(err, items) {
      w.busy[kind] = false;
      w.waits[kind] = '';
      if (err) w.errs[kind] = err;
      else if (kind === 'suggest-template') w.suggested = items;
      else { w.results[kind] = items; if (kind === 'angles') w.angle = null; }
      w.redraw();
    }
    DK.api('/api/new/think', { method: 'POST', body: body }).then(function (r) {
      if (DK.jobs && DK.jobs.refresh) DK.jobs.refresh().catch(function () {});
      (function poll() {
        if (!w.alive) return;
        DK.api('/api/new/think/' + encodeURIComponent(r.job)).then(function (s) {
          if (!w.alive) return;
          if (s.status === 'queued' || s.status === 'running') {
            var wait = (s.status === 'queued' && s.note) || '';     // a queued job while the server drains for an upgrade
            if ((w.waits[kind] || '') !== wait) { w.waits[kind] = wait; w.redraw(); }
            setTimeout(poll, POLL_MS); return;
          }
          if (s.status === 'done' && Array.isArray(s.items)) done(null, s.items);
          else done(s.error || 'The helper did not finish. Try again.');
        }, function (e) { if (w.alive) done((e && e.error) || 'The helper could not be read.'); });
      })();
    }, function (e) { done((e && e.error) || 'The helper did not start. Try again.'); });
  }

  // ---------- Examples tab ----------
  function loadExamples(w) {
    var sort = w.sort;
    if (w.examples[sort] || w.examples[sort + ':busy']) return;
    w.examples[sort + ':busy'] = true;
    DK.api('/api/new/examples?sort=' + encodeURIComponent(sort)).then(function (r) {
      w.examples[sort] = r.examples || [];
      w.examples[sort + ':busy'] = false;
      w.redraw();
    }, function (e) {
      w.examples[sort + ':busy'] = false;
      w.exErr = (e && e.error) || 'The examples could not be read.';
      w.redraw();
    });
  }

  function exMeta(e, sort) {
    if (sort === 'newest') {
      var d = new Date(e.created);
      return isNaN(d.getTime()) ? '' : d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
    }
    if (sort === 'published') return e.published === 1 ? 'published once' : 'published ' + e.published + ' times';
    return num(e.words) + ' words';
  }

  function resultText(e) { return num(e.words) + ' words · ' + plural(e.steps, 'step'); }

  function examplesTab(w) {
    var box = el('div', 'nd-stack');
    box.append(el('p', 'nd-lead', 'Optional. The prompt someone typed, the outline it became, and what happened.'));
    var sorts = el('div', 'nd-chips');
    sorts.setAttribute('role', 'group');
    sorts.setAttribute('aria-label', 'Sort');
    sorts.append(el('span', 'nd-small', 'Sort'));
    SORTS.forEach(function (s) {
      var b = button('nd-chip', s[1], function () { w.sort = s[0]; w.exIdx = 0; w.redraw(); });
      b.id = 'nd-sort-' + s[0];
      b.setAttribute('aria-pressed', String(w.sort === s[0]));
      sorts.append(b);
    });
    box.append(sorts);
    var rows = w.examples[w.sort];
    if (!rows) {
      loadExamples(w);
      box.append(w.exErr ? errLine(w.exErr) : el('p', 'nd-muted', 'Reading how other documents started…'));
      return box;
    }
    if (!rows.length) {
      box.append(el('p', 'nd-muted', 'No document in this workspace has a starting brief yet. Once some do, they show here.'));
      return box;
    }
    if (w.exIdx >= rows.length) w.exIdx = 0;
    var list = el('div', 'nd-stack nd-ex-list');
    rows.forEach(function (e, i) {
      var b = button('nd-card nd-exrow', null, function () { w.exIdx = i; w.redraw(); });
      b.id = 'nd-ex-' + i;
      b.setAttribute('aria-pressed', String(i === w.exIdx));
      b.append(el('span', 'nd-oname', e.title), el('span', 'nd-small', e.template + ' · ' + exMeta(e, w.sort)));
      list.append(b);
    });
    box.append(list, exampleDetail(w, rows[w.exIdx]));
    return box;
  }

  function startLikeButton(w, e, cls) {
    var b = button(cls, 'Start my notes like this', function () { startLike(w, e); });
    if (w.locked) { b.disabled = true; return b; }
    if (w.notes.trim()) {
      b.setAttribute('aria-disabled', 'true');
      b.title = 'Your notes are not empty. Clear them first.';
      b.onclick = function () { w.footErr = 'Your notes are not empty, so they were left as they are.'; w.redraw(); };
    }
    return b;
  }

  function exampleDetail(w, e) {
    var box = el('div', 'nd-stack nd-ex-cur');
    var top = el('div', 'nd-rowsb');
    top.append(eyebrow('The prompt · ' + e.template), button('btn nd-sm', 'Full view', function () { openFull(w, e); }));
    box.append(top);
    if (e.question) {
      var q = el('p', 'nd-small');
      q.append('Question: ', el('span', 'nd-fg', e.question));
      box.append(q);
    }
    box.append(el('blockquote', 'nd-quote', e.brief), startLikeButton(w, e, 'btn nd-like'));
    if (e.headings.length) {
      var ol = el('ol', 'nd-outline');
      e.headings.forEach(function (h) { ol.append(el('li', null, h)); });
      box.append(eyebrow('The outline it became'), ol);
    }
    if (e.history.length) box.append(eyebrow('What happened'), historyList(e.history));
    var res = el('p', 'nd-small');
    res.append(el('span', 'nd-serif nd-extitle', e.title), el('br'), resultText(e));
    box.append(res);
    return box;
  }

  function historyList(items) {
    var ul = el('ul', 'nd-history');
    items.forEach(function (h) {
      var li = el('li'), dot = el('span', 'nd-dot');
      dot.setAttribute('aria-hidden', 'true');
      li.append(dot, el('span', null, h));
      ul.append(li);
    });
    return ul;
  }

  // the example's shape, not its words: its numbering, bullets and labels ("Thesis:"); a brief with none gives an
  // empty box whose placeholder is its first line
  function shapeOf(brief) {
    var out = [], n = 0, marks = 0;
    String(brief || '').split('\n').forEach(function (line) {
      var m;
      if (!line.trim()) { if (out.length && out[out.length - 1] !== '') out.push(''); return; }
      if ((m = /^\s*\d+[.)]\s+/.exec(line))) { n += 1; marks += 1; out.push(n + '. '); return; }
      if ((m = /^\s*[-*•]\s+/.exec(line))) { marks += 1; out.push('- '); return; }
      if ((m = /^\s*([A-Za-z][A-Za-z ]{0,24}):(\s|$)/.exec(line)) && m[1].split(' ').length <= 3) {
        marks += 1; n = 0; out.push(m[1] + ': '); return;
      }
    });
    while (out.length && out[out.length - 1] === '') out.pop();
    return marks ? out.join('\n') : '';
  }

  function startLike(w, e) {
    if (w.notes.trim() || w.locked) return;
    var shape = shapeOf(e.brief);
    if (shape) w.setNotes(shape);
    else if (w.ui.notes) w.ui.notes.placeholder = String(e.brief).split('\n')[0].slice(0, 200);
    closeFull(w);
    if (w.ui.notes) {
      var end = w.notes.indexOf('\n') < 0 ? w.notes.length : w.notes.indexOf('\n');
      w.ui.notes.focus();
      w.ui.notes.setSelectionRange(end, end);
    }
    w.redraw();
  }

  // ---------- the full view: three columns in larger type, focus kept inside, Escape closes ----------
  function copyButton(cls, label, text) {
    var b = button(cls, label, function () {
      var ok = function () { b.textContent = 'Copied'; b.classList.add('copied'); };
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(ok, ok);
        else ok();
      } catch (err) { ok(); }
    });
    return b;
  }

  function closeFull(w) {
    if (w.ui.modal) { w.ui.modal.close(); }
  }

  function openFull(w, e) {
    closeFull(w);
    var opener = document.activeElement;
    var scrim = el('div', 'nd-scrim'), dlg = el('div', 'nd-modal');
    dlg.setAttribute('role', 'dialog');
    dlg.setAttribute('aria-modal', 'true');
    dlg.setAttribute('aria-labelledby', 'nd-modal-t');
    var head = el('div', 'nd-mhead'), ht = el('div');
    var h = el('h2', 'nd-serif', e.title);
    h.id = 'nd-modal-t';
    ht.append(eyebrow(e.template + ' · ' + resultText(e)), h);
    var x = button('nd-close', '×');
    x.setAttribute('aria-label', 'Close');
    head.append(ht, x);

    var cols = el('div', 'nd-mcols');
    var c1 = el('div', 'nd-stack'), c1h = el('div', 'nd-rowsb');
    var prompt = (e.question ? 'Question: ' + e.question + '\n\n' : '') + e.brief;
    c1h.append(eyebrow('1. The prompt'), copyButton('btn nd-copy', 'Copy prompt', prompt));
    c1.append(c1h);
    if (e.question) { var q = el('p', 'nd-small'); q.append('Question: ', el('span', 'nd-fg', e.question)); c1.append(q); }
    c1.append(el('blockquote', 'nd-quote nd-big', e.brief));
    var c2 = el('div', 'nd-stack'), c2h = el('div', 'nd-rowsb');
    c2h.append(eyebrow('2. The outline it became'),
      copyButton('btn', 'Copy outline', e.headings.map(function (x, i) { return (i + 1) + '. ' + x; }).join('\n')));
    var ol = el('ol', 'nd-outline nd-big');
    e.headings.forEach(function (x) { ol.append(el('li', null, x)); });
    c2.append(c2h, e.headings.length ? ol : el('p', 'nd-muted', 'It has no sections yet.'));
    var c3 = el('div', 'nd-stack');
    c3.append(eyebrow('3. What happened'), e.history.length ? historyList(e.history) : el('p', 'nd-muted', 'Nothing after the brief yet.'));
    cols.append(c1, c2, c3);

    var footRow = el('div', 'nd-mfoot');
    var close = button('btn', 'Close');
    footRow.append(close, startLikeButton(w, e, 'btn nd-dark'));
    dlg.append(head, cols, footRow);
    scrim.append(dlg);
    document.body.append(scrim);
    function key(ev) {
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); done(); return; }
      if (ev.key === 'Tab') {
        var f = [].slice.call(dlg.querySelectorAll('button:not([disabled]), [href], input, textarea')).filter(function (n) { return n.offsetParent; });
        if (!f.length) return;
        var i = f.indexOf(document.activeElement);
        if (ev.shiftKey && i <= 0) { ev.preventDefault(); f[f.length - 1].focus(); }
        else if (!ev.shiftKey && (i === f.length - 1 || i < 0)) { ev.preventDefault(); f[0].focus(); }
      }
    }
    function done() {
      document.removeEventListener('keydown', key, true);
      scrim.remove();
      w.ui.modal = null;
      if (opener && opener.isConnected && opener.focus) opener.focus();
    }
    x.onclick = close.onclick = done;
    scrim.addEventListener('mousedown', function (ev) { if (ev.target === scrim) done(); });
    document.addEventListener('keydown', key, true);
    w.ui.modal = { close: done };
    x.focus();
  }

  // ---------- the foot: draft it ----------
  function foot(w) {
    var f = el('div', 'nd-foot'), t = w.tpl();
    if (w.made) {       // the document was made but its first draft did not start: open it, never make a second one
      var msg = el('p', 'nd-err', w.made.error + ' ');
      msg.setAttribute('role', 'alert');
      var open = el('a', 'btn pri nd-draft nd-open', 'Open ' + w.made.doc);
      open.href = '/docs/' + encodeURIComponent(w.made.doc);
      f.append(msg, open, el('p', 'nd-small', 'Your title and notes are in it. Run the draft from its canvas.'));
      return f;
    }
    if (!t) {
      var no = button('nd-nodraft', 'Pick a template to draft');
      no.disabled = true;
      no.setAttribute('aria-disabled', 'true');
      f.append(no);
    } else if (!t.notes_key) {
      var no2 = button('nd-nodraft', 'This template cannot start from notes');
      no2.disabled = true;
      f.append(no2, el('p', 'nd-small', t.label + ' has no input for notes. Pick another template, or start it from the Templates page.'));
    } else {
      var lab = el('label', 'nd-check'), cb = el('input');
      cb.type = 'checkbox';
      cb.id = 'nd-reviews';
      cb.checked = w.reviews;
      cb.onchange = function () { w.reviews = cb.checked; w.redraw(); };
      if (!w.doc) f.append(voicePick(w, t));
      var txt = el('span', null, 'Include reviewers when I draft it ');
      txt.append(el('span', 'nd-muted', '· ' + callsText(w.reviews ? t.calls : t.calls_draft)));
      lab.append(cb, txt);
      var go = button('btn pri nd-draft', w.starting ? 'Starting…' : 'Draft it', function () { draftIt(w, true); });
      if (w.starting) go.disabled = true;
      f.append(lab, go);
    }
    var p = el('p', 'nd-small');
    if (w.doc) {        // the document exists: its canvas, not a second document
      var open = el('a', null, 'Open canvas');
      open.href = '/docs/' + encodeURIComponent(w.doc);
      p.append('You confirm before anything runs. ', open);
    } else {
      var later = button('nd-link', 'Save notes, draft later', function () { draftIt(w, false); });
      if (w.starting) later.disabled = true;
      p.append('You confirm before anything runs. ', later);
    }
    f.append(p);
    if (w.footErr) f.append(errLine(w.footErr));
    return f;
  }

  // the voice this document is written in (0.6.2): the default is the person's favorite (Settings), else the
  // template's; a template that locks its voice shows it and says why. GET /api/me/voice, once per page.
  function voicePick(w, t) {
    var box = el('div', 'nd-voice');
    if (w.voices === undefined) {
      w.voices = null;
      DK.api('/api/me/voice').then(function (v) {
        w.voices = v.voices || []; w.favorite = v.voice || null;
        w.redraw();
      }, function () { w.voices = []; w.redraw(); });
    }
    var label = function (name) {
      var x = (w.voices || []).filter(function (v) { return v.name === name; })[0];
      return x ? x.label : (name || '').replace(/^writers\//, '');
    };
    var lab = el('label', 'nd-vlabel', 'Voice'), sel = el('select', 'nd-vpick');
    lab.htmlFor = sel.id = 'nd-voice';
    if (t.voice_locked) {
      var only = el('option', null, label(t.voice)); only.value = t.voice;
      sel.append(only); sel.disabled = true;
      box.append(lab, sel, el('p', 'nd-small nd-vlock', t.label + ' locks its voice: its documents are house content, written in one voice.'));
      return box;
    }
    var dflt = w.favorite ? label(w.favorite) + ' (your favorite)' : t.voice ? label(t.voice) + " (the template's)" : "The workspace's voice";
    var first = el('option', null, dflt); first.value = ''; sel.append(first);
    (w.voices || []).forEach(function (v) {
      var o = el('option', null, v.label); o.value = v.name;
      if (v.name === w.voice) o.selected = true;
      sel.append(o);
    });
    sel.onchange = function () { w.voice = sel.value; };
    box.append(lab, sel);
    return box;
  }

  // the app's confirm (reuse.css's .ac-dlg box): o = {title, items: [text], cost, note, go}; resolves true or false.
  // Focus starts on the go button and stays in the box; Escape and a click outside cancel.
  function confirmBox(o) {
    return new Promise(function (resolve) {
      var opener = document.activeElement;
      var scrim = el('div', 'ac-dlg'), box = el('div', 'cfbox'), h = el('h2', null, o.title);
      h.id = 'nd-cf-t';
      scrim.setAttribute('role', 'dialog');
      scrim.setAttribute('aria-modal', 'true');
      scrim.setAttribute('aria-labelledby', 'nd-cf-t');
      var ul = el('ul', 'nd-cflist');
      (o.items || []).forEach(function (it) { ul.append(el('li', null, it)); });
      var row = el('div', 'row'), no = button('btn', 'Cancel'), go = button('btn pri', o.go);
      row.append(no, go);
      box.append(h, ul, el('p', 'nd-cfcost', o.cost || ''));
      if (o.note) box.append(el('p', null, o.note));
      box.append(row);
      scrim.append(box);
      document.body.append(scrim);
      function key(e) {
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); done(false); }
        if (e.key === 'Tab') { e.preventDefault(); (document.activeElement === go ? no : go).focus(); }
      }
      function done(v) {
        document.removeEventListener('keydown', key, true);
        scrim.remove();
        if (opener && opener.isConnected && opener.focus) opener.focus();
        resolve(v);
      }
      no.onclick = function () { done(false); };
      go.onclick = function () { done(true); };
      scrim.addEventListener('mousedown', function (e) { if (e.target === scrim) done(false); });
      document.addEventListener('keydown', key, true);
      go.focus();
    });
  }

  function confirmDraft(t, reviews) {
    var calls = reviews ? t.calls : t.calls_draft, items = ['A ' + t.label.toLowerCase() + ' is drafted from your title and notes.'];
    if (reviews && t.reviewers.length) items.push('Then ' + t.reviewers.join(', ') + ' review it. ' + (t.meta_line || '') + '.');
    else items.push('No review round. You can run the reviewers later.');
    return confirmBox({ title: 'Write the first draft?', items: items, go: 'Write it now',
      cost: 'About ' + (calls === 1 ? '1 model call' : calls + ' model calls') + '.',
      note: 'The draft shows on the document\'s canvas when it is done. Progress is in Jobs.' });
  }

  // the Notes view's Draft it: the document exists, so the existing draft route drafts it (its notes saved first)
  function draftDoc(w, t, reviews) {
    confirmDraft(t, reviews).then(function (ok) {
      if (!ok || !w.alive) return;
      w.starting = true;
      w.redraw();
      var url = '/api/docs/' + encodeURIComponent(w.doc) + '/draft';
      Promise.resolve(w.opts.beforeDraft ? w.opts.beforeDraft() : null)
        .then(function () { return DK.api(url, { method: 'POST', body: { reviews: reviews } }); })
        .then(function () {
          if (DK.jobs && DK.jobs.refresh) DK.jobs.refresh().catch(function () {});
          if (w.alive) DK.go('/docs/' + encodeURIComponent(w.doc));
        }, function (e) {
          w.starting = false;
          w.footErr = (e && e.error) || 'The draft did not start.';
          w.redraw();
        });
    });
  }

  function draftIt(w, draft) {
    var t = w.tpl();
    if (w.made || w.starting) return;      // one document per page: a retry would make <slug>-2
    w.footErr = '';
    if (!t) { w.footErr = 'Pick a template first.'; w.tab = 'template'; w.redraw(); return; }
    if (!t.notes_key) { w.footErr = t.label + ' has no input for notes.'; w.redraw(); return; }
    if (!w.title.trim()) { w.footErr = 'Give it a working title first.'; w.redraw(); if (w.ui.title) w.ui.title.focus(); return; }
    var reviews = w.reviews;
    if (w.doc) { if (draft && !w.readOnly) draftDoc(w, t, reviews); return; }
    (draft ? confirmDraft(t, reviews) : Promise.resolve(true)).then(function (ok) {
      if (!ok || !w.alive) return;
      var inputs = {};
      if (t.links_key && w.links.length) inputs[t.links_key] = w.links.join('\n');
      w.starting = true;
      w.redraw();
      DK.api('/api/templates/' + encodeURIComponent(t.name) + '/start', { method: 'POST',
        body: { title: w.title, notes: w.notes, inputs: inputs, draft: draft, reviews: reviews,
                voice: (!t.voice_locked && w.voice) || null } })
        .then(function (r) {
          DK.store.set(STORE, '{}');
          if (DK.jobs && DK.jobs.refresh) DK.jobs.refresh().catch(function () {});
          DK.go('/docs/' + encodeURIComponent(r.doc));
        }, function (e) {
          w.starting = false;
          if (e && e.doc) {   // made, but the draft did not start (a budget, a busy document): as templates.js's fail()
            w.made = { doc: e.doc, error: e.error || (e.doc + ' was made, but its first draft did not start.') };
            DK.store.set(STORE, '{}');
            if (DK.jobs && DK.jobs.refresh) DK.jobs.refresh().catch(function () {});
          } else {
            w.footErr = (e && e.error) || 'The document could not be started.';
          }
          w.redraw();
        });
    });
  }

  // ---------- mount ----------
  function mount(container, opts) {
    var w = writer(opts || {});
    var grid = el('div', 'nd');
    var left = writingPage(w);
    w.ui.panel = toolsPanel(w);
    grid.append(left, w.ui.panel);
    container.replaceChildren(grid);
    grow(w.ui.notes);
    w.reload = function () {
      return DK.api('/api/templates').then(function (r) {
        w.templates = (r.templates || []).slice().sort(function (a, b) { return String(a.label).localeCompare(String(b.label)); });
        w.loaded = true;
        w.loadError = '';
        if (w.template && !w.tpl() && !w.doc) w.template = null;      // a document keeps its own, listed or not
        w.redraw();
      }, function (e) {
        w.loaded = true;
        w.loadError = (e && e.error) || '';
        w.redraw();
      });
    };
    w.destroy = function () { w.alive = false; closeFull(w); };
    return w;
  }

  DK.newdoc = { mount: mount, templateBar: templateBar, toolsPanel: toolsPanel, tabs: tabsRow, foot: foot,
                confirm: confirmBox, shapeOf: shapeOf };

  // ---------- the first page (0.5.3): /new?first=1, one prompt box for the starter kit's short post ----------
  var FIRST_TEMPLATE = 'short-post';
  // the box's first sentence, cut at a word to at most 60 characters (a closing full stop dropped): the title
  function firstTitle(text) {
    var s = String(text || '').replace(/\s+/g, ' ').trim();
    var m = /^(.+?[.!?])(?=\s|$)/.exec(s);
    if (m) s = m[1];
    s = s.replace(/\.+$/, '');
    if (s.length > 60) {
      var cut = s.slice(0, 61), i = cut.lastIndexOf(' ');
      s = (i > 0 ? cut.slice(0, i) : s.slice(0, 60)).replace(/[\s,;:]+$/, '');
    }
    return s;
  }
  // claude-cli bills the Claude plan; codex-cli bills its own subscription, which the line names without a brand
  function firstCost(t, plan) {
    var n = Number(t.calls || 0), head = 'About ' + (n === 1 ? '1 model call' : n + ' model calls');
    if (plan === 'claude-cli') return head + ', on your Claude plan';
    if (plan) return head + ', on your subscription';
    if (typeof t.estimate_usd === 'number') return head + ', roughly $' + t.estimate_usd.toFixed(2);
    return head;
  }
  function renderFirst(main) {
    var f = { alive: true, tpl: null, starting: false };
    var wrap = el('div', 'nd-first'), h = el('h1', 'nd-first-h', 'What do you want to write about?');
    h.id = 'nd-first-h';
    var box = el('textarea', 'nd-first-box');
    box.id = 'nd-first-box';
    box.rows = 6;
    box.setAttribute('aria-labelledby', 'nd-first-h');
    box.setAttribute('aria-describedby', 'nd-first-cost');
    box.placeholder = 'A sentence or two is enough. For example: why small teams should write things down.';
    var cost = el('p', 'nd-first-cost');
    cost.id = 'nd-first-cost';
    var go = button('btn pri nd-first-go', 'Write it');
    var err = el('p', 'nd-err nd-first-err');
    err.setAttribute('role', 'alert');
    var said = el('p', 'sr');       // "Starting…" for a screen reader: the pressed button goes disabled and silent
    said.id = 'nd-first-status';
    said.setAttribute('role', 'status');
    said.setAttribute('aria-live', 'polite');
    var row = el('div', 'nd-first-row');
    row.append(cost, go);
    wrap.append(h, box, row, said, err);
    main.replaceChildren(wrap);
    function sync() {
      go.disabled = f.starting || !f.tpl || !box.value.trim();
      go.textContent = f.starting ? 'Starting…' : 'Write it';
      if (f.starting) go.setAttribute('aria-busy', 'true'); else go.removeAttribute('aria-busy');
      said.textContent = f.starting ? 'Starting your first draft…' : '';
    }
    function fail(text, doc) {
      f.starting = false;
      err.replaceChildren(text);
      if (doc) {
        var a = el('a', null, 'Open ' + doc);
        a.href = '/docs/' + encodeURIComponent(doc);
        err.append(' ', a);
      }
      sync();
    }
    function write() {
      var topic = box.value.trim();
      if (!topic || !f.tpl || f.starting) return;
      f.starting = true;
      err.replaceChildren();
      sync();
      DK.api('/api/templates/' + FIRST_TEMPLATE + '/start', { method: 'POST',
        body: { title: firstTitle(topic), notes: '', inputs: { topic: topic, notes: '' }, draft: true, reviews: true } })
        .then(function (r) {
          if (DK.jobs && DK.jobs.refresh) DK.jobs.refresh().catch(function () {});
          if (f.alive) DK.go('/docs/' + encodeURIComponent(r.doc));
        }, function (e) {
          if (!f.alive) return;
          if (e && e.doc) fail(e.error || (e.doc + ' was made, but its first draft did not start.'), e.doc);
          else fail((e && e.error) || 'The document could not be started.');
        });
    }
    box.oninput = sync;
    box.onkeydown = function (e) { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); write(); } };
    go.onclick = write;
    sync();
    DK.api('/api/templates').then(function (r) {
      if (!f.alive) return;
      var t = (r.templates || []).filter(function (x) { return x.name === FIRST_TEMPLATE && !x.error; })[0];
      if (!t) { DK.go('/new', { replace: true }); return; }     // no starter template here: the full New page
      f.tpl = t;
      cost.textContent = firstCost(t, r.subscription ? r.subscription_backend || 'subscription' : null);
      sync();
      main.dataset.newDrawn = '1';
    }, function (e) {
      if (f.alive) fail((e && e.error) || 'The templates could not be read.');
    });
    box.focus();
    return f;
  }
  DK.newdoc.firstTitle = firstTitle;
  DK.newdoc.firstCost = firstCost;

  var onTemplates = null, first = null;
  DK.page('new', {
    match: /^\/new\/?$/,
    tab: 'documents',
    live: false,
    title: function () { return 'New document'; },
    render: function (main) {
      delete main.dataset.newDrawn;
      if (new URLSearchParams(location.search).get('first') === '1') { first = renderFirst(main); return; }
      document.body.classList.add('ndmode');
      current = mount(main, {});
      var w = current;
      w.reload().then(function () { if (w.alive) main.dataset.newDrawn = '1'; });
      onTemplates = function () { if (w.alive) w.reload(); };
      DK.on('templates', onTemplates);
    },
    leave: function () {
      if (first) { first.alive = false; first = null; }
      document.body.classList.remove('ndmode');
      if (onTemplates) { DK.off('templates', onTemplates); onTemplates = null; }
      if (current) { current.destroy(); current = null; }
    }
  });
})();
