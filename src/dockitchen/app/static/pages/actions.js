/* What the document view does (Step 2.5, Task 10): every canvas host action but publish and rule, each a POST to
   /api/docs/<doc>/<action> (src/dockitchen/app/api/actions.py), which runs the CLI.

   - draft, rebuild and pick ask first in the canvas's confirm (#c-confirm, the mockup's): "Write the first draft?",
     "Rebuild with these changes?" with the list and "About N model calls.", "Pick the <Label> version?".
   - rebuild owns the top bar's label: "Rebuild (N changes)", or with review points switched (on a review waiting for
     picks, or one whose apply step is the current version) "Rebuild (N picks, M changes)", from the canvas's unsent
     changes (the `label` hook doc.js asks the action for).
   - review runs after the canvas's own confirm; prune after its own preview and confirm (yes: true); loop and branch
     after their canvas dialogs and then this confirm, which shows the CLI's plan ceiling (the plan runs first).
   - picks on a review whose apply step is the current version (the meta-reviewer's automatic one after Write it, or
     the person's own): the server reruns that apply from the review with exactly the switched-on points (D1c). Once
     steps are built on the applied draft the server refuses (409), and static/canvas/picks.js greys those switches.
   - comment.add / reply / resolve / list, claim, unclaim and claims for the text panel (static/canvas/comments.js).
   - rebuild with a hand edit on a paragraph someone else changed meanwhile: the server holds it (409 with
     `conflicts`) and nothing runs; the conflict box (#c-conflict) shows theirs and yours and offers three choices for
     each, Keep mine (#c-conflict-keep), Take theirs (#c-conflict-take) and Make mine a comment (#c-conflict-comment),
     then sends the rebuild again with the choices. A gone paragraph has no Keep mine. Cancel keeps the unsent changes.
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
      if (row && !row.live) { var doc = waiting[id]; delete waiting[id]; refreshDoc(doc); }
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

  var pending = null;                    // the open confirm's cancel, while it waits for an answer

  // o: {title, items: [text | [bold, text]], cost, note, go}; resolves true (go) or false (cancel)
  function confirmBox(o) {
    if (pending) pending();              // a second confirm replaces the first, which answers Cancel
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
    var cv = null;
    try { cv = (d.defaultView && d.defaultView.DKCanvas) || null; } catch (e) { cv = null; }
    return new Promise(function (resolve) {
      var ended = false;
      function done(v, away) {           // away: a panel took over, and keeps the focus
        if (ended) return;
        ended = true;
        if (pending === cancel) pending = null;
        if (cv) cv.off('panel-open', cancel);
        box.remove();
        var back = v || away ? null : (opener && opener !== document.body && opener.tagName !== 'IFRAME' ? opener : inner);
        if (back && back.isConnected && back.focus) back.focus();
        resolve(v);
      }
      // a panel opened while this confirm waits for an answer (the top bar's Publish…, a box on the canvas) cancels it:
      // the confirm would otherwise stay up behind the panel, and still be there when the panel closes
      // (a box the canvas opens by itself, quiet, on a refresh, leaves it be)
      function cancel(e) { if (!(e && e.quiet)) done(false, true); }
      pending = cancel;
      if (cv) cv.on('panel-open', cancel);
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

  DK.docConfirm = confirmBox;          // the same confirm and job follow-up for docviews.js's Redraft (Task 48c)
  DK.docConfirmCancel = function () { if (pending) pending(); };   // publish.js: opening the Publish box cancels it
  DK.docJobStarted = started;

  // paid attribution (0.6.2): with it on, each apply or revise may make one more call after the job, to match its
  // changes to their points and comments; said as a maximum, like the loop and branch plans
  function matching(ctx, steps) {
    var m = ctx.state && ctx.state.matching_calls ? ctx.state.matching_calls * steps : 0;
    return m ? ', and at most ' + DK.plural(m, 'more call') + ' to match the changes to their points' : '';
  }

  // ---- draft: the top bar's "Write the first draft" ----
  DK.hostAction('draft', function (p, ctx) {
    return data(ctx.doc).then(function (d) {
      var call = nodes(d).filter(function (n) { return n.id === 'first-call'; })[0];
      var model = call && /\swrites$/.test(call.title || '') ? call.title.replace(/\swrites$/, '') : 'The writer model';
      return confirmBox({ title: 'Write the first draft?', items: [model + ' writes a draft from the brief.'], cost: 'About 1 model call' + matching(ctx, 1) + '.',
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
      items.push(['Review points', DK.plural(picks, 'point') + ' switched on (' + DK.plural(flips, 'change') + '). The apply step reruns from the review with exactly this list.']);
    }
    return items;
  }

  function rebuild(p, ctx) {
    p = { edits: Array.isArray(p.edits) ? p.edits : [], comments: Array.isArray(p.comments) ? p.comments : [], picks: p.picks && Array.isArray(p.picks.points) ? p.picks : null };
    var calls = (p.comments.length ? 1 : 0) + (p.picks ? 1 : 0);
    if (!p.edits.length && !calls) return Promise.reject({ error: 'Edit the text, comment or switch a point first.' });
    return data(ctx.doc).then(function (d) {
      return confirmBox({ title: 'Rebuild with these changes?', items: rebuildItems(p, ctx, d),
        cost: calls ? 'About ' + DK.plural(calls, 'model call') + matching(ctx, calls) + '.' : 'No model calls: your hand edits become edit steps.',
        note: NOTE, go: 'Rebuild now' });
    }).then(function (ok) {
      if (!ok) return { cancelled: true };
      var body = { edits: p.edits, comments: p.comments };
      if (p.picks) body.picks = { review: p.picks.review, points: p.picks.points };
      return send(ctx.doc, body);
    });
  }
  // post the rebuild; on held edits (409 with conflicts) ask for each, then post again with the choices
  function send(doc, body) {
    return post(doc, 'rebuild', body).then(function (r) { started(doc, r); return {}; }, function (e) {
      if (!(e && e.status === 409 && Array.isArray(e.conflicts) && e.conflicts.length)) return failed(doc)(e);
      return chooseAll(e.conflicts).then(function (choices) {
        if (!choices) return { cancelled: true };
        var edits = body.edits.map(function (x) {
          var c = choices[x.step + ' ' + x.target];
          return c ? Object.assign({}, x, { on_conflict: c }) : x;
        });
        return send(doc, Object.assign({}, body, { edits: edits }));
      });
    });
  }
  function chooseAll(conflicts) {      // resolves {"<step> <target>": choice} or null (cancelled)
    var out = {}, i = 0;
    function next() {
      if (i >= conflicts.length) return Promise.resolve(out);
      var c = conflicts[i++];
      return conflictBox(c).then(function (v) { if (!v) return null; out[c.step + ' ' + c.target] = v; return next(); });
    }
    return next();
  }
  // the box for one held edit: theirs and yours side by side, and the three ways out
  function conflictBox(c) {
    var d = frameDoc() || document;
    var where = d.getElementById('vp') || (d === document ? DK.docView : d.body);
    function mk(tag, cls, text) { var n = d.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
    var old = d.getElementById('c-conflict'); if (old) old.remove();
    var gone = c.current_text === null || c.current_text === undefined;
    var box = mk('div', 'confirm dkconfirm'); box.id = 'c-conflict';
    box.setAttribute('role', 'dialog'); box.setAttribute('aria-modal', 'true'); box.setAttribute('aria-labelledby', 'c-conflict-t');
    var cf = mk('div', 'cfbox'), h = mk('h2', null, gone ? 'Someone removed ' + c.target + ' while you edited it' : 'Someone changed ' + c.target + ' while you edited it');
    h.id = 'c-conflict-t';
    var ul = mk('ul');
    var li1 = mk('li'); li1.append(mk('b', null, 'Now'), d.createTextNode(': ' + (gone ? 'the paragraph is gone' + (c.offer && c.offer.comment_on ? ' (a comment goes on ' + c.offer.comment_on + ')' : '') : c.current_text)));
    var li2 = mk('li'); li2.append(mk('b', null, 'When you started'), d.createTextNode(': ' + (c.base_text || '')));
    ul.append(li1, li2);
    var row = mk('div', 'row'), no = mk('button', 'btn', 'Cancel');
    no.type = 'button'; no.id = 'c-conflict-no';
    var picks = [['take', 'Take theirs'], ['comment', 'Make mine a comment']];
    if (!gone) picks.unshift(['keep', 'Keep mine']);
    row.append(no);
    var btns = picks.map(function (pk) { var b = mk('button', 'btn' + (pk[0] === 'comment' ? ' pri' : ''), pk[1]); b.type = 'button'; b.id = 'c-conflict-' + pk[0]; b.dataset.choice = pk[0]; row.append(b); return b; });
    cf.append(h, ul, mk('p', null, 'Nothing has run. Choose what happens to your edit; your other changes go ahead.'), row);
    box.append(cf);
    where.append(box);
    btns[btns.length - 1].focus();
    return new Promise(function (resolve) {
      function done(v) { box.remove(); resolve(v); }
      no.onclick = function () { done(null); };
      btns.forEach(function (b) { b.onclick = function () { done(b.dataset.choice); }; });
      box.addEventListener('keydown', function (e) { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); done(null); } });
      box.addEventListener('wheel', function (e) { e.stopPropagation(); });
      box.addEventListener('pointerdown', function (e) { e.stopPropagation(); });
    });
  }
  // the top bar's label from the canvas's unsent changes; null keeps the state's own ("Rebuild", disabled)
  rebuild.label = function (s, c) {
    if (!c) return null;
    var mine = (c.edits || 0) + (c.comments || 0);
    if ((s && s.key === 'picks') || c.flips) {      // waiting for picks, or points switched on an applied review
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

  // revert (0.6.1): {step, paragraphs | all, version}; a revert step with no model call, so the draft refreshes now.
  // The canvas says what it did (with Undo); the answer carries the new step.
  DK.hostAction('revert', function (p, ctx) {
    var body = { step: p.step, version: p.version || null };
    if (p.all) body.all = true; else body.paragraphs = p.paragraphs || [];
    return post(ctx.doc, 'revert', body).then(function (r) {
      refreshDoc(ctx.doc);
      return { step: r.step, reverts: r.reverts, reverted: r.reverted, settled: r.settled, declined: r.declined };
    }, failed(ctx.doc));
  });

  // attribute (0.6.2): {step}; Retry of the paid matching after a writing step: a job on no document (it never makes
  // the document busy), one model call; the Changes tab refreshes when its result is in.
  DK.hostAction('attribute', function (p, ctx) {
    return post(ctx.doc, 'attribution', { step: p.step }).then(function (r) {
      started(ctx.doc, r);
      return { message: 'Matching the changes to their points' + upTo(r.estimate_calls) + '.' };
    }, failed(ctx.doc));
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
  // comment.reopen (0.6.2): "Try again…" on a resolved comment, {id, hint}
  DK.hostAction('comment.reopen', function (p, ctx) {
    return post(ctx.doc, 'comment.reopen', { id: p.id, hint: p.hint }).catch(failed(ctx.doc));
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
