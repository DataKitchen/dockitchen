/* What the document view does (Step 2.5, Task 10): every canvas host action but publish and rule, each a POST to
   /api/docs/<doc>/<action> (src/dockitchen/app/api/actions.py), which runs the CLI.

   - draft, rebuild and pick ask first in the canvas's confirm (#c-confirm, the mockup's): "Write the first draft?",
     "Rebuild with these changes?" with the list and "About N model calls.", "Pick the <Label> version?".
   - rebuild owns the top bar's label: "Rebuild (N changes)", or on a review waiting for picks "Rebuild (N picks,
     M changes)", from the canvas's unsent changes (the `label` hook doc.js asks the action for).
   - review runs after the canvas's own confirm; prune after its own preview and confirm (yes: true); loop and branch
     after their canvas dialogs and then this confirm, which shows the CLI's plan ceiling (the plan runs first).
   - picks on a review whose points are already applied: the server refuses (409; no CLI command rewrites an apply
     step's list), and static/canvas/picks.js greys those switches.
   - comment.add / reply / resolve / list, claim, unclaim and claims for the text panel (static/canvas/comments.js).
   A job started here refreshes Jobs at once; when it finishes (the `jobs` event, DK.jobs) the document refreshes in
   place (DK.emit('doc')). A handler resolves {cancelled: true} when the person cancels, and rejects {error}. */
(function () {
  'use strict';
  var DK = window.DK;
  var NOTE = 'The model makes the changes and reruns the steps after them. The new step shows here when it is done. Progress is in Jobs.';
  var waiting = Object.create(null);     // job id -> document: refresh the document when the job ends

  function enc(s) { return encodeURIComponent(s); }
  function post(doc, name, body) { return DK.api('/api/docs/' + enc(doc) + '/' + name, { method: 'POST', body: body || {} }); }
  function refreshDoc(doc) { DK.emit('doc', { doc: doc }); }
  function jobsRefresh() { if (DK.jobs && DK.jobs.refresh) DK.jobs.refresh().catch(function () {}); }

  function started(doc, r) {
    if (r && r.job) waiting[r.job] = doc;
    jobsRefresh();
    refreshDoc(doc);
    return r;
  }
  DK.on('jobs:changed', function (rows) {
    Object.keys(waiting).forEach(function (id) {
      var row = (rows || []).filter(function (r) { return r && r.job === id; })[0];
      if (row && row.status !== 'running') { var doc = waiting[id]; delete waiting[id]; refreshDoc(doc); }
    });
  });

  // a failed request, as the canvas shows it: {error}; a second job on the document says so and refreshes the bar
  function failed(doc) {
    return function (e) {
      if (e && e.status === 409 && e.job) {
        jobsRefresh(); refreshDoc(doc);
        throw { error: 'Another job is still running on this document. Wait for it to finish; progress is in Jobs.' };
      }
      throw { error: (e && e.error) || 'It did not run. Try again.' };
    };
  }

  function data(doc) {
    return DK.api('/docs/' + enc(doc) + '/canvas/data.json').catch(function () { return { nodes: [] }; });
  }
  function nodes(d) { return (d && Array.isArray(d.nodes)) ? d.nodes : []; }

  // ---- the confirm: #c-confirm inside the canvas's viewport, the mockup's box ----
  function frameDoc() {
    var f = DK.docView && DK.docView.querySelector('iframe.cv');
    try { return (f && f.contentDocument) || null; } catch (e) { return null; }
  }

  // o: {title, items: [text | [bold, text]], cost, note, go}; resolves true (go) or false (cancel)
  function confirmBox(o) {
    var d = frameDoc() || document;
    var where = d.getElementById('vp') || (d === document ? DK.docView : d.body);
    var opener = document.activeElement, inner = d.activeElement;
    function mk(tag, cls, text) { var n = d.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
    var old = d.getElementById('c-confirm'); if (old) old.remove();
    var box = mk('div', 'confirm dkconfirm'); box.id = 'c-confirm';
    box.setAttribute('role', 'dialog'); box.setAttribute('aria-modal', 'true'); box.setAttribute('aria-labelledby', 'c-cft');
    var cf = mk('div', 'cfbox'), h = mk('h2', null, o.title); h.id = 'c-cft';
    var ul = mk('ul'); ul.id = 'c-cflist';
    (o.items || []).forEach(function (it) {
      var li = mk('li');
      if (Array.isArray(it)) li.append(mk('b', null, it[0]), d.createTextNode(': ' + it[1])); else li.textContent = it;
      ul.append(li);
    });
    var cost = mk('p', null, o.cost || ''); cost.id = 'c-cfcost';
    var row = mk('div', 'row'), no = mk('button', 'btn', 'Cancel'), go = mk('button', 'btn pri', o.go);
    no.type = go.type = 'button'; no.id = 'c-cfno'; go.id = 'c-cfgo';
    row.append(no, go);
    cf.append(h, ul, cost);
    if (o.note) cf.append(mk('p', null, o.note));
    cf.append(row);
    box.append(cf);
    where.append(box);
    go.focus();
    return new Promise(function (resolve) {
      function done(v) {
        box.remove();
        var back = v ? null : (opener && opener !== document.body && opener.tagName !== 'IFRAME' ? opener : inner);
        if (back && back.isConnected && back.focus) back.focus();
        resolve(v);
      }
      no.onclick = function () { done(false); };
      go.onclick = function () { done(true); };
      box.addEventListener('keydown', function (e) {
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); done(false); }
        if (e.key === 'Tab') { e.preventDefault(); (d.activeElement === go ? no : go).focus(); }
      });
      box.addEventListener('wheel', function (e) { e.stopPropagation(); });
      box.addEventListener('pointerdown', function (e) { e.stopPropagation(); });
    });
  }

  // ---- draft: the top bar's "Write the first draft" ----
  DK.hostAction('draft', function (p, ctx) {
    return data(ctx.doc).then(function (d) {
      var call = nodes(d).filter(function (n) { return n.id === 'first-call'; })[0];
      var model = call && /\swrites$/.test(call.title || '') ? call.title.replace(/\swrites$/, '') : 'The writer model';
      return confirmBox({ title: 'Write the first draft?', items: [model + ' writes a draft from the brief.'], cost: 'About 1 model call.',
        note: 'The draft shows here when it is done. Progress is in Jobs.', go: 'Write it now' });
    }).then(function (ok) {
      if (!ok) return { cancelled: true };
      return post(ctx.doc, 'draft').then(function (r) { started(ctx.doc, r); return {}; }, failed(ctx.doc));
    });
  });

  // ---- rebuild: the unsent changes ----
  function rebuildItems(p, ctx, d) {
    var all = nodes(d), items = [];
    var cur = all.filter(function (n) { return n.kind === 'doc' && n.latest && !n.pending; }).pop();
    var titleOf = function (step) {
      var n = all.filter(function (x) { return x.id === step + '-out'; })[0];
      return (n && n.title) || (cur && cur.title) || 'Latest draft';
    };
    var cur_t = (cur && cur.title) || 'Latest draft';
    var counts = (ctx.canvas && ctx.canvas.changes && ctx.canvas.changes().counts) || {};
    var flips = counts.flips || 0, picks = p.picks ? p.picks.points.length : 0;
    if (p.comments.length) items.push([cur_t, DK.plural(p.comments.length, 'comment')]);
    if (p.edits.length) items.push([titleOf(p.edits[0].step), DK.plural(p.edits.length, 'hand edit') + ' (no model call)']);
    if (p.picks && ctx.state && ctx.state.key === 'picks') {
      items.push(['Review points', DK.plural(picks, 'point') + ' switched on' + (flips ? ' (' + flips + ' changed from the meta-reviewer\'s picks)' : ', as the meta-reviewer picked') + '. The apply step uses exactly this list.']);
    } else if (p.picks) {
      items.push(['Meta-reviewer picks', flips + ' switched from its picks. The apply step runs with your list.']);
    }
    return items;
  }

  function rebuild(p, ctx) {
    p = { edits: Array.isArray(p.edits) ? p.edits : [], comments: Array.isArray(p.comments) ? p.comments : [], picks: p.picks && Array.isArray(p.picks.points) ? p.picks : null };
    var calls = (p.comments.length ? 1 : 0) + (p.picks ? 1 : 0);
    if (!p.edits.length && !calls) return Promise.reject({ error: 'Edit the text, comment or switch a point first.' });
    return data(ctx.doc).then(function (d) {
      return confirmBox({ title: 'Rebuild with these changes?', items: rebuildItems(p, ctx, d),
        cost: calls ? 'About ' + DK.plural(calls, 'model call') + '.' : 'No model calls: your hand edits become edit steps.',
        note: NOTE, go: 'Rebuild now' });
    }).then(function (ok) {
      if (!ok) return { cancelled: true };
      var body = { edits: p.edits, comments: p.comments };
      if (p.picks) body.picks = { review: p.picks.review, points: p.picks.points };
      return post(ctx.doc, 'rebuild', body).then(function (r) { started(ctx.doc, r); return {}; }, failed(ctx.doc));
    });
  }
  // the top bar's label from the canvas's unsent changes; null keeps the state's own ("Rebuild", disabled)
  rebuild.label = function (s, c) {
    if (!c) return null;
    var mine = (c.edits || 0) + (c.comments || 0);
    if (s && s.key === 'picks') {
      if (!c.picks && !mine) return { label: 'Rebuild (0 picks)', primary: true, disabled: 'Switch on at least one point first' };
      return { label: 'Rebuild (' + DK.plural(c.picks || 0, 'pick') + (mine ? ', ' + DK.plural(mine, 'change') : '') + ')', primary: true, disabled: false };
    }
    var n = mine + (c.flips || 0);
    return n ? { label: 'Rebuild (' + DK.plural(n, 'change') + ')', primary: true, disabled: false } : null;
  };
  DK.hostAction('rebuild', rebuild);

  // ---- pick a version ----
  DK.hostAction('pick', function (p, ctx) {
    var vs = (ctx.state && ctx.state.versions) || [], v = vs.filter(function (x) { return x.name === p.version; })[0];
    var label = (v && v.label) || p.version, others = vs.length - 1;
    return confirmBox({ title: 'Pick the ' + label + ' version?',
      items: ['Publish and the Documents list follow the ' + label + ' version.',
        others > 1 ? 'The other versions stay on the canvas. Nothing is deleted.' : 'The other version stays on the canvas. Nothing is deleted.'],
      cost: 'No model calls.', go: 'Pick ' + label }).then(function (ok) {
      if (!ok) return { cancelled: true };
      return post(ctx.doc, 'pick', { version: p.version }).then(function () { refreshDoc(ctx.doc); return {}; }, failed(ctx.doc));
    });
  });

  // ---- after the canvas's own dialogs ----
  DK.hostAction('review', function (p, ctx) {
    return post(ctx.doc, 'review', { step: p.step }).then(function (r) { started(ctx.doc, r); return {}; }, failed(ctx.doc));
  });

  // loop and branch: the CLI's plan first (without --yes), its ceiling in the confirm, then the job
  function planned(name) {
    return function (p, ctx) {
      var body = name === 'loop'
        ? { step: p.step, until: p.until, max_rounds: p.max_rounds, panel: p.panel }
        : { step: p.step, then: p.then || null, pick: p.pick || null,
            versions: (p.versions || []).map(function (v) { return { name: v.name, label: v.label || null, instruction: v.instruction, voice: v.voice || null, destination: v.destination || null }; }) };
      var fail = failed(ctx.doc);
      return post(ctx.doc, name, Object.assign({}, body, { yes: false })).then(function (plan) {
        if (plan.stopped || typeof plan.ceiling !== 'number') throw { error: (plan.lines || []).slice(-1)[0] || 'The plan did not work out.' };
        var items = name === 'loop'
          ? ['From ' + p.step + ', until ' + p.until + (p.max_rounds ? ', at most ' + DK.plural(p.max_rounds, 'round') : '') + '.']
          : body.versions.map(function (v) { var t = String(v.instruction || ''); return [v.label || v.name, t.length > 120 ? t.slice(0, 120) + '…' : t]; });
        return confirmBox({ title: name === 'loop' ? 'Run the loop?' : 'Write these versions?', items: items,
          cost: 'Up to ' + DK.plural(plan.ceiling, 'model call') + '.', note: 'Nothing runs past it. Progress is in Jobs.',
          go: name === 'loop' ? 'Run the loop' : 'Run the branch' });
      }, fail).then(function (ok) {
        if (!ok) return { cancelled: true };
        return post(ctx.doc, name, Object.assign({}, body, { yes: true })).then(function (r) {
          if (!r.job) throw { error: (r.lines || []).slice(-1)[0] || 'It did not start.' };
          started(ctx.doc, r);
          return { message: (name === 'loop' ? 'The loop is running' : 'The versions are being written') + upTo(r.ceiling) + '. Progress is in Jobs.' };
        }, fail);
      });
    };
  }
  function upTo(n) { return typeof n === 'number' ? ', up to ' + DK.plural(n, 'model call') : ''; }
  DK.hostAction('loop', planned('loop'));
  DK.hostAction('branch', planned('branch'));

  DK.hostAction('prune', function (p, ctx) {
    return post(ctx.doc, 'prune', { step: p.step, yes: true }).then(function () { refreshDoc(ctx.doc); return {}; }, failed(ctx.doc));
  });

  // ---- images (2026-12-14): after the canvas's own Add image / Make image dialogs, which show any error in place ----
  // image.add: {target, alt, caption, where, file: {name, data_base64} | url}; no model call, so the draft refreshes now
  DK.hostAction('image.add', function (p, ctx) {
    var body = { target: p.target, alt: p.alt, where: p.where || null, step: p.step || null };   // step: the draft shown
    if (p.caption) body.caption = p.caption;
    if (p.file) body.file = { name: p.file.name, data_base64: p.file.data_base64 }; else body.url = p.url;
    return post(ctx.doc, 'image.add', body).then(function () { refreshDoc(ctx.doc); return { message: 'Image added.' }; }, failed(ctx.doc));
  });
  // image.remove (0.2.10): {target, step}; an edit step with no model call, so the draft refreshes now
  DK.hostAction('image.remove', function (p, ctx) {
    return post(ctx.doc, 'image.remove', { target: p.target, step: p.step || null }).then(function () { refreshDoc(ctx.doc); return { message: 'Image removed.' }; }, failed(ctx.doc));
  });
  // image.make: {target, description, where}; a job of the document's image maker, the draft refreshes when it ends
  DK.hostAction('image.make', function (p, ctx) {
    return post(ctx.doc, 'image.make', { target: p.target, description: p.description, where: p.where || null, step: p.step || null }).then(function (r) {
      started(ctx.doc, r);
      return { message: 'The image is being made' + upTo(r.estimate_calls) + '. It shows here when it is done. Progress is in Jobs.' };
    }, failed(ctx.doc));
  });

  // ---- comments and claims (the text panel) ----
  DK.hostAction('comment.add', function (p, ctx) {
    var body = { body: p.body, step: p.step || null, target: p.target || null, quote: p.quote || null };
    return post(ctx.doc, 'comment.add', body).catch(failed(ctx.doc));
  });
  DK.hostAction('comment.reply', function (p, ctx) {
    return post(ctx.doc, 'comment.reply', { id: p.id, body: p.body }).catch(failed(ctx.doc));
  });
  DK.hostAction('comment.resolve', function (p, ctx) {
    return post(ctx.doc, 'comment.resolve', { id: p.id }).catch(failed(ctx.doc));
  });
  // only the newest list reaches the threads: an older answer that lands after it is dropped (requests overlap: a
  // refresh asks while a reply or a resolve asks again). DK.commentLists() is how many are in flight (the tests wait on 0).
  var listSeq = 0, listing = 0;
  DK.commentLists = function () { return listing; };
  DK.hostAction('comment.list', function (p, ctx) {
    var n = ++listSeq;
    listing++;
    return post(ctx.doc, 'comment.list').then(function (r) {
      listing--;
      if (n === listSeq) DK.emit('comments', { doc: ctx.doc, comments: r.comments || [] });
      return r;
    }, function (e) { listing--; return failed(ctx.doc)(e); });
  });
  DK.hostAction('claim', function (p, ctx) { return post(ctx.doc, 'claim', p && p.hours ? { hours: p.hours } : {}).catch(failed(ctx.doc)); });
  DK.hostAction('unclaim', function (p, ctx) { return post(ctx.doc, 'unclaim').catch(failed(ctx.doc)); });
  DK.hostAction('claims', function (p, ctx) { return post(ctx.doc, 'claims').catch(failed(ctx.doc)); });
})();
