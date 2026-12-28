/* The Templates page (Step 2.5, Task 5): /templates and /templates/<name>. Two columns as the mockup has them: the
   templates of this workspace and, for the one picked, how it works, the documents made from it, their open comments
   and a sample; on the right the "Start a document" form. Every piece of text from the workspace reaches the page
   through DK.el (textContent), never as HTML. */
(function () {
  'use strict';
  var el = DK.el;
  var seq = 0, onTemplates = null;

  function usedText(u) {
    if (!u || !u.count) return 'Not used yet';
    return 'Used ' + DK.plural(u.count, 'time') + (u.last_by ? ', last by ' + u.last_by : '');
  }

  function header(t, name) {
    var ph = el('div', 'ph'), hd = el('div');
    if (t) {
      var cr = el('div', 'crumb'), a = el('a', null, 'Templates');
      a.href = '/templates';
      cr.append(a, ' /');
      hd.append(cr, el('h1', null, t.label || name));
      if (t.description) hd.append(el('p', null, t.description));
    } else {
      hd.append(el('h1', null, 'Templates'),
        el('p', null, 'A template sets the brief, the steps, the reviewers and where a document can publish. Pick one to start a document.'));
    }
    ph.append(hd);
    if (t && !t.error && DK.packMake && name.indexOf(':') < 0) ph.append(DK.packMake.button('templates/' + name, t.label || name));   // Save as pack… (0.7 P11); never on a pack's own template
    return ph;
  }

  function listPanel(templates, current) {
    var p = el('section', 'panel');
    p.append(el('h2', null, 'In this workspace'));
    if (!templates.length) {
      var e = el('div', 'empty');
      e.append(el('b', null, 'No templates in this workspace'),
        el('span', null, 'Add a template to the templates folder of this workspace to start documents from it.'));
      p.append(e);
      return p;
    }
    var list = el('div', 'tlist');
    templates.forEach(function (x) {
      var a = el('a', 'titem');
      a.href = '/templates/' + encodeURIComponent(x.name);
      if (current === x.name) a.setAttribute('aria-current', 'true');
      a.append(el('span', 'tn', x.label), el('span', 'tv', x.version == null ? x.name : x.name + ' v' + x.version));
      if (x.error) {
        a.append(el('span', 'td', "Can't read this template: " + x.error));
      } else {
        if (x.description) a.append(el('span', 'td', x.description));
        if (x.sample) {
          var s = el('span', 'ts');
          s.append(el('b', null, 'Sample output: '), x.sample);
          a.append(s);
        }
        var m = el('span', 'tm');
        m.append(el('span', null, usedText(x.used)),
          el('span', null, x.destinations.length ? 'Publishes to ' + x.destinations.join(', ') : 'No destination'));
        a.append(m);
      }
      list.append(a);
    });
    p.append(list);
    return p;
  }

  function versionText(t) {
    var by = {}, docs = t.documents || [];
    docs.forEach(function (d) { by[d.version] = (by[d.version] || 0) + 1; });
    var others = Object.keys(by).filter(function (v) { return Number(v) !== t.version; });
    if (!docs.length) return 'v' + t.version;
    if (!others.length) return 'v' + t.version + ' · every document below is on v' + t.version;
    var vs = Object.keys(by).map(Number).sort(function (a, b) { return b - a; });
    return 'v' + t.version + ' · ' + vs.map(function (v) { return DK.plural(by[v], 'document') + ' on v' + v; }).join(', ');
  }

  function detailPanels(t) {
    var out = [];
    var det = el('section', 'panel');
    det.append(el('h2', null, 'How it works'));
    var b = el('div', 'pbody'), dl = el('dl', 'kv');
    function row(k, val) {
      dl.append(el('dt', null, k));
      var dd = el('dd');
      if (typeof val === 'string') dd.textContent = val; else dd.append(val);
      dl.append(dd);
    }
    var ol = el('ol', 'steps');
    t.steps.forEach(function (s) { ol.append(el('li', null, s)); });
    row('Steps', ol);
    if (t.plugins.length) row('Plugins', t.plugins.join(', '));
    row('Reviewers', t.reviewers.length ? t.reviewers.join(', ') : 'None');
    if (t.shape) row('Shape', t.shape);
    if (t.rules.length) {
      var ul = el('ul', 'plain');
      t.rules.forEach(function (r) { ul.append(el('li', null, r)); });
      row('Rules', ul);
    }
    row('Destination', t.destinations.length ? t.destinations.join(', ') : 'None. Copy the text out by hand.');
    if (t.extends) row('Extends', t.extends);
    row('Version', versionText(t));
    b.append(dl);
    det.append(b);
    out.push(det);

    var made = el('section', 'panel');
    made.append(el('h2', null, 'Documents made from it'));
    if (!t.documents.length) {
      made.append(el('div', 'empty', 'None yet.'));
    } else {
      var tb = el('table'), th = el('thead'), hr = el('tr');
      hr.append(el('th', null, 'Document'), el('th', null, 'Status'), el('th', 'hide-sm', 'Version'));
      th.append(hr);
      tb.append(th);
      var bd = el('tbody');
      t.documents.forEach(function (d) {
        var tr = el('tr'), c1 = el('td'), a = el('a', 't1', d.title || d.doc), c2 = el('td');
        a.href = '/docs/' + encodeURIComponent(d.doc);
        a.title = d.title || d.doc;
        c1.append(a);
        c2.append(el('span', 'st ' + (d.tone || 'idle'), d.status || ''));
        tr.append(c1, c2, el('td', 'hide-sm sub', 'v' + d.version));
        bd.append(tr);
      });
      tb.append(bd);
      var w = el('div', 'tablewrap');
      w.append(tb);
      made.append(w);
    }
    out.push(made);

    var cm = el('section', 'panel');
    cm.append(el('h2', null, 'Comments across them'));
    if (!t.comments.length) {
      cm.append(el('div', 'empty', 'No open comments.'));
    } else {
      var titles = {}, groups = [], seen = {};
      t.documents.forEach(function (d) { titles[d.doc] = d.title || d.doc; });
      t.comments.forEach(function (c) {
        if (!seen[c.doc]) { seen[c.doc] = []; groups.push(c.doc); }
        seen[c.doc].push(c);
      });
      var body = el('div', 'pbody tcomments');
      groups.forEach(function (doc) {
        var g = el('div', 'tcgroup'), a = el('a', 't1', titles[doc] || doc);
        a.href = '/docs/' + encodeURIComponent(doc);
        g.append(a);
        var ul2 = el('ul', 'plain');
        seen[doc].forEach(function (c) {
          var li = el('li');
          li.append(el('b', null, c.author + ': '), c.body);
          if (c.step) li.append(el('span', 'sub', ' (' + c.step + ')'));
          ul2.append(li);
        });
        g.append(ul2);
        body.append(g);
      });
      cm.append(body);
    }
    out.push(cm);

    var smp = el('section', 'panel');
    smp.append(el('h2', null, 'Sample output'));
    var sb = el('div', 'pbody');
    if (t.sample) sb.append(el('span', 'sub', 'From a document made with this template:'), el('blockquote', null, t.sample));
    else sb.append(el('span', 'sub', 'No document made with this template has any text yet.'));
    smp.append(sb);
    out.push(smp);
    return out;
  }

  function estimate(t) {
    var s = 'Starts with the first draft';
    if (t.reviewers.length) s += ', then a review by ' + t.reviewers.join(', ');
    s += '. ';
    if (t.reviewers.length && t.meta_line) s += t.meta_line + '. ';
    return s + 'Cost: ' + t.calls_text + '. Progress shows in Jobs.';
  }

  function formPanel(t, prefill, like) {
    var fp = el('section', 'panel'), h = el('h2', null, 'Start a document');
    h.id = 'tf-h';
    fp.setAttribute('aria-labelledby', 'tf-h');
    fp.append(h);
    if (!t) {
      fp.append(el('div', 'pbody sub', 'Pick a template on the left to see its inputs form here.'));
      return fp;
    }
    if (t.error) {
      fp.append(el('div', 'pbody sub', 'This template does not load, so it cannot start a document.'));
      return fp;
    }
    var form = el('form', 'form');
    form.noValidate = true;
    t.inputs.forEach(function (i) {
      var lb = el('label', 'field'), nm = el('span', null, i.label);
      if (i.required) {
        var r = el('span', 'req', ' *');
        r.setAttribute('aria-hidden', 'true');
        nm.append(r);
      }
      lb.append(nm);
      if (i.hint) lb.append(el('small', null, i.hint));
      var f;
      if (i.type === 'line' || i.type === 'file') { f = el('input'); f.type = 'text'; }
      else { f = el('textarea'); if (i.type === 'list' || i.type === 'files') f.style.minHeight = '64px'; }
      f.name = i.key;
      if (i.required) f.required = true;
      if (prefill && typeof prefill[i.key] === 'string') f.value = prefill[i.key];
      lb.append(f);
      form.append(lb);
    });
    form.append(el('div', 'estimate', estimate(t)));
    var err = el('p', 'err');
    err.hidden = true;
    err.setAttribute('role', 'alert');
    form.append(err);
    var row = el('div', 'frow'), brief = el('button', 'btn', 'Save brief only'), go = el('button', 'btn pri', 'Start document');
    brief.type = 'button';
    go.type = 'submit';
    row.append(brief, go);
    form.append(row);

    var busy = false;
    function fail(msg, field, doc) {
      err.textContent = msg;
      if (doc) {         // the document was made but its first draft did not start: link to it
        var a = el('a', null, 'Open ' + doc);
        a.href = '/docs/' + encodeURIComponent(doc);
        err.append(' ', a);
      }
      err.hidden = false;
      if (field) field.focus();
    }
    function submit(draft) {
      if (busy) return;
      err.hidden = true;
      var inputs = {};
      for (var k = 0; k < t.inputs.length; k++) {
        var i = t.inputs[k], f = form.elements[i.key], v = f.value.trim();
        if (i.required && !v) { fail(i.label + ' is required.', f); return; }
        inputs[i.key] = f.value;
      }
      busy = true;
      brief.disabled = go.disabled = true;
      // "Make another like this" (?like=<doc>): the same form starts `again <doc> <new>`, so what the form does not
      // name is copied from <doc>
      var url = like ? '/api/docs/' + encodeURIComponent(like) + '/again' : '/api/templates/' + encodeURIComponent(t.name) + '/start';
      DK.api(url, { method: 'POST', body: { inputs: inputs, draft: draft } })
        .then(function (r) { DK.go('/docs/' + encodeURIComponent(r.doc)); },
          function (e) {
            busy = false;
            brief.disabled = go.disabled = false;
            fail(e.error || 'The document could not be started.', null, e.doc);
          });
    }
    form.onsubmit = function (e) { e.preventDefault(); submit(true); };
    brief.onclick = function () { submit(false); };
    fp.append(form);
    return fp;
  }

  function formValues(main) {
    var out = {};
    main.querySelectorAll('form.form [name]').forEach(function (f) { out[f.name] = f.value; });
    return out;
  }

  function draw(main, name, like, keep) {
    var mine = ++seq;
    var wants = [DK.api('/api/templates')];
    if (name) wants.push(DK.api('/api/templates/' + encodeURIComponent(name)));
    var likeUrl = name && like ? DK.api('/api/templates/' + encodeURIComponent(name) + '/like/' + encodeURIComponent(like)).then(function (r) { return { r: r }; }, function (e) { return { e: e }; }) : Promise.resolve(null);
    Promise.all([Promise.all(wants.map(function (p) { return p.then(function (v) { return { v: v }; }, function (e) { return { e: e }; }); })), likeUrl]).then(function (res) {
      if (mine !== seq) return;
      var got = res[0], lk = res[1], prefill = keep || (lk && lk.r ? lk.r.inputs : null);
      if (name && like && lk) {     // ?like=<doc> only fits the template the document was made with
        if (lk.e) { main.replaceChildren(header(null, name), DK.emptyState("Can't make another like " + like, lk.e.error || 'Its inputs could not be read.')); return; }
        if (lk.r.template && lk.r.template !== name) { DK.go('/templates/' + encodeURIComponent(lk.r.template) + '?like=' + encodeURIComponent(like), { replace: true }); return; }
      }
      if (got[0].e) { main.replaceChildren(DK.emptyState('The templates could not be read', got[0].e.error || '')); return; }
      var templates = got[0].v.templates, t = null;
      if (name) {
        if (got[1].e) {
          main.replaceChildren(header(null, name), DK.emptyState('No template called ' + name, 'Pick one from the list on the Templates page.'));
          return;
        }
        t = got[1].v;
      }
      var grid = el('div', 'tgrid'), left = el('div', 'stack');
      left.append(listPanel(templates, name));
      if (t && !t.error) detailPanels(t).forEach(function (p) { left.append(p); });
      else if (t && t.error) left.append(DK.emptyState("Can't read this template", t.error));
      grid.append(left, formPanel(t, prefill, name && like ? like : null));
      main.replaceChildren(header(t, name), grid);
      main.dataset.templatesDrawn = name || '';
    });
  }

  DK.page('templates', {
    match: /^\/templates(?:\/([^/]+))?\/?$/,
    tab: 'templates',
    title: function (params) { return params[0] ? params[0] : 'Templates'; },
    render: function (main, params) {
      var name = params[0] || null, like = new URLSearchParams(location.search).get('like');
      delete main.dataset.templatesDrawn;
      draw(main, name, like, null);
      onTemplates = function () { draw(main, name, like, formValues(main)); };
      DK.on('templates', onTemplates);
    },
    leave: function () {
      seq++;
      if (onTemplates) { DK.off('templates', onTemplates); onTemplates = null; }
    }
  });
})();
