/* The Publish box (Step 2.5, Task 12): DK.hostAction('publish') opens a panel over the right of the document view (the
   top bar's "Publish…" and the canvas's Publish box call it, with {step, head} for a version).

   Data: GET /api/docs/<doc>/publish[?head=<version>] (each destination with its checklist, the LinkedIn preview of a
   destination that asks for one, the history), again on a `doc` event for this document and when jobs change. The
   person picks a destination, may type notes ("key: value" lines), and presses Publish; the confirm line asks once;
   POST /api/docs/<doc>/publish sends either a request to the publish server (a destination the server queue runs) or
   a job (any other). Every text that comes from the workspace goes in through DK.el (textContent), never as HTML.

   A destination whose `how` is `local-site` (0.5.3, the demo site on this computer) opens a blank tab in the click
   that sends the publish (a tab opened later would be blocked as a popup); when the publish is done the tab goes to
   the page's address, when it fails the tab closes. The box then says so, with an "Open your page" link.

   A destination refused for an open slot (0.6) shows "Remove the slot (no model call)" per paragraph, with the
   sentences it would take out: POST /api/docs/<doc>/slot.remove records it as a hand edit and the box checks again.

   On a team server the box starts with the human review (0.7, review.js: DK.humanReview.section): ask for a review,
   or, for anyone but the one who asked, Accept, Accept and publish, Ask for changes. The top bar's "Ask for a
   review…" (0.7.1) opens the box with {ask: true}: its Ask form opens as soon as the review state has loaded. */
(function () {
  'use strict';
  var DK = window.DK, el = DK.el;
  var P = null;      // the open panel: {doc, head, node, body, info, choice, notes, step, sent, error, opener, busy}

  function enc(s) { return encodeURIComponent(s); }
  function when(iso) {
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) + ', ' + d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  }
  function day(iso) {
    var d = new Date(iso);
    return isNaN(d.getTime()) ? '' : d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  }
  function url(p) { return '/api/docs/' + enc(p.doc) + '/publish' + (p.head ? '?head=' + enc(p.head) : ''); }

  function versionLine(info) {
    if (!info.step) return 'There is no draft to publish yet.';
    var base = info.head
      ? 'Publishes the ' + (info.label || info.head) + ' version (' + info.step + ').'
      : 'Publishes the latest draft (' + info.step + (info.words != null ? ', ' + info.words.toLocaleString('en-US') + ' words · ' + DK.plural(info.sections || 0, 'section') : '') + ').';
    return base + (info.head && !info.picked ? ' This version is not the picked one.' : '');
  }

  function newest(info) {                // the newest finished publish's time: a change means a publish landed
    var h = info.history.find(function (r) { return !r.pending; });
    return h ? String(h.at) : '';
  }
  function ready(d) { return d.checks.every(function (c) { return c.ok; }); }
  // "Copy as Markdown" (the mockup's second option) is the page's own: it copies the draft and records nothing
  function copyOption(info) {
    return { name: 'copy', label: 'Copy as Markdown', help: 'Puts the text on your clipboard. Nothing is recorded.', copy: true, checks: [{ ok: true, text: 'Ready' }] };
  }
  function options(p) { return p.info.destinations.concat(p.info.step ? [copyOption(p.info)] : []); }
  function pick(p) {                     // the destination chosen now: the person's, else the first one that is ready
    var ds = options(p);
    if (!ds.length) return null;
    var cur = ds.find(function (d) { return d.name === p.choice; });
    if (cur) return cur;
    return p.info.destinations.find(ready) || ds[0];
  }

  function checks(d) {
    var ul = el('ul', 'pubchecks');
    d.checks.forEach(function (c) {
      var li = el('li', c.ok ? 'ok' : 'bad'), m = el('span', 'm', c.ok ? '✓' : '✗');
      m.setAttribute('aria-hidden', 'true');
      li.append(m, el('span', null, c.text));
      ul.append(li);
    });
    return ul;
  }

  function linkedin(pv) {
    var box = el('div', 'lipv'), n = el('div', 'count' + (pv.over ? ' over' : ''));
    n.textContent = pv.chars.toLocaleString('en-US') + ' / ' + pv.limit.toLocaleString('en-US') + ' characters' + (pv.over ? ' (over the limit)' : '');
    var feed = el('pre', 'feed');
    if (pv.see_more) {
      var shown = pv.visible.slice(0, pv.visible.length - '…see more'.length);
      feed.append(shown, el('span', 'cut', '…see more'), pv.text.slice(shown.length));
    } else feed.textContent = pv.text;
    box.append(n, feed, el('div', 'seen', pv.see_more ? 'The feed shows the first ' + pv.cut_at + ' characters, then "…see more".' : 'The whole post shows in the feed.'));
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', 'LinkedIn preview');
    return box;
  }

  function option(p, d) {
    var sel = (pick(p) || {}).name === d.name, o = el('label', 'pubopt' + (sel ? ' sel' : '')), r = el('input');
    r.type = 'radio'; r.name = 'pub-dest'; r.value = d.name; r.checked = sel;
    var txt = el('span', 'pubtxt'), b = el('b', null, d.label);
    if (d.template_choice) b.append(el('span', 'tag', "Template's choice"));
    txt.append(b, el('span', null, d.help + (d.published_at ? ' Published before (' + day(d.published_at) + '): this replaces it.' : '')), checks(d));
    if (d.would) txt.append(el('span', null, d.would));
    if (d.fix && !p.info.running && !p.info.read_only) {       // 0.5.4: one revise that adds what the destination needs
      var fx = el('button', 'btn sm pubfix', 'Revise to add it (1 model call)');
      fx.type = 'button'; fx.dataset.f = 'fix';
      fx.disabled = !!p.fixing;
      fx.onclick = function (ev) { ev.preventDefault(); fix(p, d); };
      txt.append(fx);
    }
    if (d.slots && !p.info.running && !p.info.read_only) {   // 0.6: take an open slot out, no model call
      d.slots.forEach(function (s) {
        var sb = el('div', 'pubslot'), many = d.slots.length > 1;
        var rm = el('button', 'btn sm pubrmslot', (s.kind === 'image' ? 'Remove the placeholder' : 'Remove the slot')
          + (many ? ' in ' + s.id : '') + ' (no model call)');
        rm.type = 'button'; rm.dataset.f = 'rmslot-' + s.id;
        rm.disabled = !!p.removing;
        rm.onclick = function (ev) { ev.preventDefault(); removeSlot(p, s); };
        sb.append(rm);
        if (s.removes && s.removes.length) sb.append(el('span', 'takes', 'Takes out: ' + s.removes.join(' ')));
        txt.append(sb);
      });
    }
    if (d.copy) txt.removeChild(txt.querySelector('.pubchecks'));
    if (d.preview) txt.append(linkedin(d.preview));
    r.onchange = function () { p.choice = d.name; p.sent = null; p.note = null; p.error = null; p.confirming = false; draw(p); };
    o.append(r, txt);
    return o;
  }

  // a server that pushes the website clone records the commit: say so, and for a fresh one that the site is on its way
  function pushed(h) {
    if (!h.commit) return '';
    var fresh = Date.now() - Date.parse(h.at) < 15 * 60 * 1000;
    return ' · pushed as ' + String(h.commit).slice(0, 8) + (fresh ? '; the site deploys in a few minutes' : '');
  }

  // the address to link: the server's `link` (https, or a loopback page on a laptop server), else an https url
  function link(h) { return h.link || (typeof h.url === 'string' && /^https:\/\/\S+$/.test(h.url) ? h.url : null); }

  // 0.6.5: a publish an agent made says so, "by <person> via agent"
  function who(h) { return h.who ? ' ' + h.who : ''; }

  function history(p) {
    var box = el('div', 'publist'), rows = p.info.history.filter(function (h) { return p.head ? h.head === p.head : true; });
    if (!rows.length) { box.append(el('p', 'swhelp', 'Not published yet.')); return box; }
    rows.forEach(function (h) {
      var r = el('div', 'pubrow ' + (h.pending ? 'wait' : h.failed ? 'fail' : 'done'));
      if (h.failed) {          // a publish job that stopped: when, where, and why in plain words
        r.append(el('b', null, 'Did not publish'), ' ' + when(h.at) + ' to ' + h.label + ': ' + h.error);
      } else if (h.pending) {
        r.textContent = 'Requested ' + when(h.at) + ' for ' + h.label + ' · waiting for the publish server';
      } else if (h.unpublished) {     // 0.5.2: the page left the site, the file is kept
        r.textContent = 'Unpublished ' + when(h.at) + ' from ' + h.label + (h.who ? ' ' + h.who : h.by ? ' by ' + h.by : '') + ' · the page left the site; the file is kept';
      } else if (link(h)) {    // the page it went to, as a link
        var a = el('a', 'publink', link(h));
        a.href = link(h); a.target = '_blank'; a.rel = 'noopener noreferrer';
        r.append('Published ' + when(h.at) + ' to ' + h.label + who(h) + ' · ', a, pushed(h));
      } else {
        r.textContent = 'Published ' + when(h.at) + ' to ' + h.label + who(h) + (h.url || h.path ? ' · ' + (h.url || h.path) : '') + pushed(h);
      }
      box.append(r);
    });
    return box;
  }

  function draw(p) {
    if (P !== p || !p.node.isConnected) return;
    var info = p.info, box = el('div'), cur = pick(p), running = info.running, quiet = false;
    var focused = document.activeElement && p.node.contains(document.activeElement) ? document.activeElement : null;
    var focusName = focused && (focused.dataset.f || (focused.name === 'pub-dest' ? 'dest' : ''));
    p.node.querySelector('.meta').textContent = info.head ? (info.label || info.head) + ' version' : 'Latest draft';
    var hrs = DK.humanReview ? DK.humanReview.section(p) : null;     // a human review before publishing (0.7)
    if (hrs) box.append(hrs);
    if (p.hr && p.hr.request && p.hr.can_answer) {      // the reviewer: one line, not every destination crossed out
      box.append(el('p', 'swhelp hr-only', 'Nothing is published live until you answer: Accept, or Accept and publish, above.'), history(p));
      p.body.replaceChildren(box);
      if (focusName) { var hf = p.node.querySelector('[data-f="' + focusName + '"]'); if (hf && !hf.disabled) hf.focus(); }
      return;
    }
    box.append(el('p', 'what', 'Pick where the current version goes.'), el('p', 'swhelp', versionLine(info)));
    if (info.read_only) box.append(el('p', 'swhelp', 'This document was saved with a newer dockitchen. Upgrade to publish.'));
    var fs = el('fieldset', 'pubopts');
    fs.append(el('legend', 'sr', 'Where to publish'));
    if (!options(p).length) fs.append(DK.emptyState('No destination', 'Add one to the workspace\'s destinations folder, or to the org pack.'));
    options(p).forEach(function (d) { fs.append(option(p, d)); });
    box.append(fs);

    var nl = el('label', 'pubnote'), ta = el('textarea');
    nl.append(el('b', null, 'Notes (optional)'), ta);
    ta.placeholder = 'Slug, tags, date…'; ta.value = p.notes; ta.dataset.f = 'notes';
    ta.oninput = function () { p.notes = ta.value; };
    box.append(nl);

    var go = el('button', 'btn pri pubgo', running ? 'Wait: ' + running : 'Publish');
    go.type = 'button'; go.dataset.f = 'go';
    var why = !cur ? 'Pick a destination.' : !info.step ? 'There is no draft to publish yet.' : info.read_only ? 'This document is read only.'
      : !ready(cur) ? 'Fix the problems listed under ' + cur.label + ' first.' : '';
    go.disabled = !!running || !!why || !!p.sent || p.busy;
    box.append(go);
    if (why && !running) { var w = el('p', 'whynot', why); w.id = 'pub-why'; go.setAttribute('aria-describedby', 'pub-why'); box.append(w); }

    var cf = el('div', 'pubconfirm'); cf.hidden = !(p.confirming || p.sent || p.error || p.note);
    cf.setAttribute('role', 'status');
    if (p.note && !p.confirming) {
      cf.append(el('p', null, p.note));
      if (p.openUrl) {
        var op = el('a', 'btn pri pubopen', 'Open your page');
        op.href = p.openUrl; op.target = '_blank'; op.rel = 'noopener noreferrer';
        cf.append(op);
      }
    }
    else if (p.sent) cf.append(el('p', null, p.sent));
    else if (p.error && !p.confirming) { var fe = el('p', 'err', p.error); fe.setAttribute('role', 'alert'); cf.append(fe); }
    else if (p.confirming && cur) {
      cf.append(el('p', null, 'Publish ' + (info.head ? 'the ' + (info.label || info.head) + ' version' : 'the latest draft') + ' as ' + cur.label + '?'
        + (cur.published_at ? ' This overwrites what was published before.' : '')));
      if (p.error) { var er = el('p', 'err', p.error); er.setAttribute('role', 'alert'); cf.append(er); }
      var row = el('div', 'row'), no = el('button', 'btn', 'Cancel'), yes = el('button', 'btn pri', 'Yes, publish');
      no.type = yes.type = 'button'; no.dataset.f = 'cancel'; yes.dataset.f = 'yes';
      yes.disabled = p.busy;
      no.onclick = function () { p.confirming = false; p.error = null; draw(p); go.focus(); };
      yes.onclick = function () {
        if (cur.copy) { copy(p); return; }
        if (cur.how === 'local-site') {      // opened in the click itself, or the browser blocks it as a popup
          closeTab(p);
          try { p.tab = window.open('about:blank', '_blank'); } catch (e) { p.tab = null; }
          if (p.tab) { try { p.tab.opener = null; } catch (e) { /* already cut */ } }
        }
        send(p, cur);
      };
      row.append(no, yes); cf.append(row);
      quiet = true;
    }
    go.onclick = function () { p.confirming = true; p.note = null; p.error = null; draw(p); var y = p.node.querySelector('[data-f="yes"]'); if (y) y.focus(); };
    box.append(cf, history(p));
    p.body.replaceChildren(box);
    if (focusName && !quiet) { var t = p.node.querySelector('[data-f="' + focusName + '"]'); if (t && !t.disabled) t.focus(); }
    else if (focusName === 'dest') { var r = p.node.querySelector('input[name="pub-dest"]:checked'); if (r) r.focus(); }
  }

  function copy(p) {
    var done = function () { p.confirming = false; p.note = 'Copied to the clipboard.'; draw(p); };
    var fail = function () { p.error = 'Could not copy. Select the text in the document and copy it there.'; draw(p); };
    try { navigator.clipboard.writeText(p.info.markdown).then(done, fail); } catch (e) { fail(); }
  }

  function closeTab(p) {
    if (p.tab) { try { p.tab.close(); } catch (e) { /* gone already */ } }
    p.tab = null;
  }

  // a local-site publish ended: send its tab to the page (done) or close it (failed), and say so
  function landed(p, info, done) {
    var tab = p.tab, local = p.sentLocal;   // its published.json key is the publisher's: local-site
    p.tab = null; p.sentLocal = false;
    if (!local) return;
    var row = done ? info.history.find(function (h) { return !h.pending && !h.unpublished && String(h.target).split(':')[0] === 'local-site' && link(h); }) : null;
    if (row) {
      p.openUrl = link(row);
      p.note = 'Published to your site.';
      if (tab) { try { tab.location.href = p.openUrl; } catch (e) { /* the tab was closed */ } }
    } else {                // it failed: close the blank tab and say so in the box
      p.openUrl = null;
      p.error = 'It did not publish to your site. Jobs shows why.';
      if (tab) { try { tab.close(); } catch (e) { /* gone already */ } }
    }
  }

  // whether the local-site job worked: its exit code (published.json's minute-precision time cannot tell a republish
  // within the same minute from no publish), else whether a new publish landed
  function finishLocal(p, info, job) {
    var landedNew = newest(info) !== p.top;
    var end = function (ok) { if (P !== p) { closeTab(p); return; } landed(p, info, ok); draw(p); };
    if (!job) { end(landedNew); return; }
    var ask = function (again) {        // a job still live just after the document stopped running: ask once more
      DK.api('/api/jobs').then(function (j) {
        var st = ((j && j.jobs) || []).find(function (x) { return x.job === job; });
        if (st && st.live && again) { setTimeout(function () { ask(false); }, 1000); return; }
        end(st ? !st.live && st.status === 'done' && (st.code === 0 || st.code == null) : landedNew);
      }, function () { if (again) setTimeout(function () { ask(false); }, 1000); else end(landedNew); });
    };
    ask(true);
  }

  function send(p, d) {
    p.busy = true; p.note = null; p.openUrl = null; p.sentLocal = d.how === 'local-site'; draw(p);
    DK.api(url({ doc: p.doc }), { method: 'POST', body: { target: d.name, head: p.head || undefined, notes: p.notes || undefined, version: p.info.version } }).then(function (r) {
      p.busy = false; p.error = null; p.confirming = false;
      p.sent = r.queued ? 'Requested. The publish server publishes it; the result shows below when it is done.'
        : 'Publishing. Progress is in Jobs; the result shows below when it is done.';
      p.sentJob = !r.queued; p.saw = false; p.top = newest(p.info); p.job = r.job || null;
      draw(p);
      if (DK.jobs) DK.jobs.refresh();
      reload(p);
    }, function (e) {
      p.busy = false; p.error = (e && e.error) || 'It did not publish. Try again.';
      p.sentLocal = false; closeTab(p);
      draw(p);
    });
  }

  function fix(p, d) {
    p.fixing = true; p.note = null; p.error = null; p.confirming = false; draw(p);
    DK.api('/api/docs/' + enc(p.doc) + '/fix-for-publish', { method: 'POST', body: { target: d.name } }).then(function () {
      p.fixing = false;
      p.note = 'Revising the draft to add what ' + d.label + ' needs. Progress is in Jobs; publish again when it is done.';
      draw(p);
      if (DK.jobs) DK.jobs.refresh();
      reload(p);
    }, function (e) {
      p.fixing = false; p.error = (e && e.error) || 'The revise did not start. Try again.';
      draw(p);
    });
  }

  // 0.6: a hand edit (an edit step, no model call) that takes the slot's sentence out; the box then checks again
  function removeSlot(p, s) {
    p.removing = true; p.note = null; p.error = null; p.confirming = false; draw(p);
    DK.api('/api/docs/' + enc(p.doc) + '/slot.remove', { method: 'POST', body: { target: s.id, step: p.info.step } }).then(function () {
      p.removing = false;
      p.note = 'Took the ' + (s.kind === 'image' ? 'placeholder' : 'slot') + ' out of ' + s.id + ' as a hand edit. It shows in the history.';
      DK.emit('doc', { doc: p.doc });      // the bar and the canvas follow; the box reloads on it
      reload(p);
    }, function (e) {
      p.removing = false; p.error = (e && e.error) || 'The slot was not removed. Try again.';
      draw(p);
    });
  }

  function reload(p) {
    var hr = DK.humanReview && !p.head ? DK.humanReview.load(p.doc) : Promise.resolve(null);    // 0.7, review.js
    return Promise.all([DK.api(url(p)), hr]).then(function (both) {
      var info = both[0];
      if (P !== p) return;
      p.info = info; p.hr = both[1];
      if (p.askOnOpen) {          // the top bar's Ask for a review… (0.7.1): the same form as the box's own button
        p.askOnOpen = false;
        if (p.hr && p.hr.team && !p.hr.request && DK.humanReview) { draw(p); DK.humanReview.startAsk(p); return; }
      }
      if (p.sent) {                      // done when the job has run and finished (or the request is no longer pending)
        var live = p.sentJob ? !!info.running : info.history.some(function (h) { return h.pending; });
        if (live) p.saw = true;
        else if (p.saw || newest(info) !== p.top) {
          if (p.sentLocal) finishLocal(p, info, p.job);
          p.sent = null; DK.emit('doc', { doc: p.doc });       // the bar and the canvas follow
        }
      }
      draw(p);
    }, function (e) {
      if (P !== p) return;
      p.body.replaceChildren(DK.emptyState('The Publish box could not be shown', (e && e.error) || 'Reload the page.'));
    });
  }

  function close() {
    var p = P;
    if (!p) return;
    P = null;
    closeTab(p);            // a blank tab waiting for a publish the box no longer follows
    DK.off('doc', p.onDoc); DK.off('jobs:changed', p.onJobs); DK.off('route', p.onRoute);
    document.removeEventListener('keydown', p.onKey, true);
    window.removeEventListener('resize', p.onSize);
    var open = p.opener && p.opener.isConnected ? p.opener : null;
    p.node.remove();
    if (open) open.focus();
  }

  // the panel stops above the canvas's bottom bar (colour key, zoom), whatever height it has
  function fit(node) {
    var f = node.parentNode && node.parentNode.querySelector('iframe.cv'), h = 0;
    try { var z = f && f.contentDocument && f.contentDocument.querySelector('.zfoot'); h = z ? z.offsetHeight : 0; } catch (e) { h = 0; }
    node.style.bottom = h + 'px';
  }

  function open(doc, payload) {
    if (P) close();
    if (DK.docConfirmCancel) DK.docConfirmCancel();    // a confirm still waiting (Rebuild with these changes?) is cancelled
    var view = DK.docView, node = el('aside', 'ac pubpanel'), head = el('div', 'ih'), row = el('div', 'row');
    var h2 = el('h2', null, 'Publish'), x = el('button', 'btn sm', 'Close');
    h2.tabIndex = -1; h2.id = 'pub-title';
    x.type = 'button'; x.onclick = close;
    var fsb = el('button', 'btn sm', 'Full screen');
    fsb.type = 'button'; fsb.setAttribute('aria-pressed', 'false');
    fsb.onclick = function () {
      var on = node.classList.toggle('full');
      fsb.textContent = on ? 'Exit full screen' : 'Full screen'; fsb.setAttribute('aria-pressed', String(on));
    };
    row.append(h2, fsb, x);
    head.append(row, el('div', 'meta', ''));
    var body = el('div', 'pbody');
    body.append(el('p', 'swhelp', 'Checking the destinations…'));
    node.setAttribute('role', 'region'); node.setAttribute('aria-labelledby', 'pub-title');
    node.append(head, body);
    view.append(node);
    fit(node);
    var p = { doc: doc, head: payload && payload.head || null, node: node, body: body, info: null, choice: null, notes: '', sent: null, error: null,
      confirming: false, busy: false, opener: document.activeElement, askOnOpen: !!(payload && payload.ask) };
    p.redraw = function () { draw(p); }; p.reload = function () { return reload(p); };
    p.close = function () { if (P === p) close(); };
    P = p;
    p.onDoc = function (d) { if (P === p && d && d.doc === p.doc) reload(p); };
    p.onJobs = function () { if (P === p) reload(p); };
    p.onRoute = function () { close(); };
    p.onSize = function () { fit(node); };
    window.addEventListener('resize', p.onSize);
    p.onKey = function (e) { if (e.key === 'Escape' && P === p) { e.stopPropagation(); close(); } };
    DK.on('doc', p.onDoc); DK.on('jobs:changed', p.onJobs); DK.on('route', p.onRoute);
    document.addEventListener('keydown', p.onKey, true);
    h2.focus();
    return reload(p);
  }

  DK.hostAction('publish', function (payload, ctx) {
    open(ctx.doc, payload);
    return {};
  });
})();
