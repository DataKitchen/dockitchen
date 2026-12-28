/* Settings (Step 2.5, Task 6): the mockup's renderSettings. Reviewers, voices and image styles come from the workspace
   and its org pack; each has an Edit button that opens its text in place (saved and committed by `template
   apply-edit`). The writer and judge models are saved to dockitchen.workspace.yaml; Pull and Push run sync. Everything from the workspace reaches the page through DK.el (textContent), never as HTML. */
(function () {
  'use strict';
  var el = DK.el;

  function clock() {
    var d = new Date(), p = function (n) { return (n < 10 ? '0' : '') + n; };
    return p(d.getHours()) + ':' + p(d.getMinutes());
  }
  function clockOf(iso) {
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    var p = function (n) { return (n < 10 ? '0' : '') + n; };
    return p(d.getHours()) + ':' + p(d.getMinutes());
  }
  function modelLabel(id) {            // claude-sonnet-5-5 -> Claude Sonnet 5.5; anything else as it is
    var m = /^claude-([a-z]+)-(\d+)-(\d+)$/.exec(id);
    return m ? 'Claude ' + m[1].charAt(0).toUpperCase() + m[1].slice(1) + ' ' + m[2] + '.' + m[3] : id;
  }
  function words(n) { return n.toLocaleString('en-US') + ' words'; }

  var gitLine = null;                 // the git status line, so a save can refresh it
  var Q = { n: 0 };                   // the draw counter: a late answer to an old draw is dropped

  function render(main) {
    var ticket = ++Q.n;
    main.append(header());
    var holder = el('div', 'sgrid');
    holder.append(el('p', 'sub', 'Loading settings…'));
    main.append(holder);
    DK.api('/api/settings').then(function (s) {
      if (ticket !== Q.n) return;
      holder.replaceChildren();
      draw(holder, s);
      DK.api('/api/me/voice').then(function (v) {       // a signed-in account: its favorite voice (0.6.2)
        if (ticket === Q.n && v.account && v.voices.length) holder.prepend(yourVoice(v));
      }, function () { /* no account here: no favorite */ });
      DK.api('/api/me/slack').then(function (sl) {      // a signed-in account: its Slack member ID (0.7)
        if (ticket === Q.n && sl.account && sl.team) holder.append(yourSlack(sl));
      }, function () { /* no account here */ });
      DK.api('/api/account').then(function (a) {        // a server account that signs in with a password
        if (ticket === Q.n && a.can_enrol) section(holder, 'Authenticator app', [authenticatorRow(a)]);
      }, function () { /* no server account here: no section */ });
    }, function (e) {
      if (ticket !== Q.n) return;
      holder.replaceChildren(DK.emptyState('Settings could not be read', e.error || 'Reload the page to try again.'));
    });
  }

  function header() {
    var ph = el('div', 'ph'), h = el('div');
    h.append(el('h1', null, 'Settings'),
      el('p', null, 'Models are saved to dockitchen.workspace.yaml. Reviewers, voices and image styles come from the org pack: Edit saves and commits the file.'));
    var tk = el('a', null, 'personal access token'); tk.href = '/settings/tokens';     // a server account's own page
    var more = el('p', null, 'A tool that cannot sign in with a browser can call DocKitchen with a ');
    more.append(tk, '.');
    var pb = el('a', null, 'Browse packs'); pb.href = '/settings/packs/browse';    // 0.7 (P12): find packs and plugins
    var find = el('p', null, 'Find reviewers, voices and templates others shared: ');
    find.append(pb, '.');
    var pk = el('a', null, 'Packs'); pk.href = '/settings/packs';       // 0.7: reviewers, voices and templates others share
    var packs = el('p', null, 'Add, update or remove shared reviewers, voices and templates on the ');
    packs.append(pk, ' page.');
    h.append(more, packs, find);
    ph.append(h);
    return ph;
  }

  function section(grid, title, rows, foot) {
    var p = el('section', 'panel');
    p.append(el('h2', null, title));
    rows.forEach(function (r) { p.append(r); });
    if (foot) p.append(foot);
    grid.append(p);
    return p;
  }
  function srow(label, help, vals) {
    var r = el('div', 'srow'), l = el('div', 'lab', label);
    if (help) l.append(el('small', null, help));
    var v = el('div', 'val');
    vals.forEach(function (x) { v.append(typeof x === 'string' ? el('span', null, x) : x); });
    r.append(l, v);
    return r;
  }
  function empty(title, text) {
    var e = el('div', 'empty');
    e.append(el('b', null, title), el('span', null, text));
    return e;
  }

  function draw(grid, s) {
    if (s.models && 'ai_model' in s.models) aiModel(grid, s.models.ai_model);     // a laptop-mode server only
    // Reviewers
    if (s.reviewers.length) {
      var t = el('table'), hr = el('tr');
      hr.append(el('th', null, 'Reviewer'), el('th', null, 'Reads as'), el('th', 'hide-sm', 'Used by'), el('th', null, ''));
      var th = el('thead'); th.append(hr); t.append(th);
      var tb = el('tbody');
      s.reviewers.forEach(function (r) {
        var tr = el('tr');
        var ed = el('td', 'edcell'), er = el('tr', 'edrow'), ec = el('td'); ec.colSpan = 4; er.append(ec); er.hidden = true;
        ed.append(editButton('reviewer', r.name, r.label, ec, function () { er.hidden = false; }, function () { er.hidden = true; }));
        if (DK.packMake) ed.append(DK.packMake.button('reviewers/' + r.name, r.label));       // Save as pack… (0.7 P11)
        tr.append(el('td', null, r.label), el('td', 'sub', r.who), el('td', 'hide-sm sub', r.used_by || 'No template yet'), ed);
        tb.append(tr, er);
      });
      t.append(tb);
      var w = el('div', 'tablewrap'); w.append(t);
      section(grid, 'Reviewers', [w]);
    } else {
      section(grid, 'Reviewers', [empty('No reviewers yet', 'Add one to the org pack to review documents with it.')]);
    }
    // Voices
    section(grid, 'Voices', s.voices.length ? s.voices.map(function (v, i) {
      var note = v.note ? v.note + (/[.!?]$/.test(v.note) ? ' ' : '. ') : '';     // its own sentence before the size
      var vw = editable(srow(v.label, i === 0 ? 'The default voice' : null, [note + words(v.size) + ' of house rules.']), 'voice', v.name, v.label);
      if (DK.packMake) vw.querySelector('.val').append(DK.packMake.button('voices/' + v.name.split('/').pop(), v.label));   // Save as pack… (0.7 P11)
      return vw;
    }) : [empty('No voices yet', 'Add one to the org pack to write documents in it.')]);
    if (DK.packMake) DK.packMake.panel(grid);       // Packs you made (when there are any), each with Share pack… (0.7 P11)
    // Image styles
    section(grid, 'Image styles', s.image_styles.length ? s.image_styles.map(function (st) {
      return editable(srow(st.label, st.used_by ? 'Used by ' + st.used_by : null, [st.note || '']), 'image_style', st.name, st.label);
    }) : [empty('No image styles yet', 'Add one to the org pack to use images in documents.')]);
    // Connections
    var gitRow = gitBlock(s.git);
    var models = modelsBlock(s.models);
    var access = el('div', 'val-lines');
    (s.access.length ? s.access : ['No model backend is installed.']).forEach(function (ln) { access.append(el('span', 'mono', ln)); });
    section(grid, 'Connections', [
      srow('Git', 'Where documents are saved', gitRow.nodes),
      srow('Models', 'Used by every template unless it names its own', models.nodes),
      srow('Model access', null, [access])
    ], models.foot);
  }

  // ---- Your voice (0.6.2): the signed-in person's favorite voice. A document they start without picking a voice is
  // written in it, unless its template locks its voice. Saved on change; "The template's voice" clears it. ----
  function yourVoice(v) {
    var p = el('section', 'panel yv');
    p.append(el('h2', null, 'Your voice'));
    var sel = el('select', 'yv-pick'), none = el('option', null, "The template's voice");
    sel.id = 'yv-pick'; none.value = ''; sel.append(none);
    v.voices.forEach(function (x) {
      var o = el('option', null, x.label); o.value = x.name;
      if (x.name === v.voice) o.selected = true;
      sel.append(o);
    });
    var lab = el('label', null, 'Your favorite voice'); lab.htmlFor = sel.id;
    var msg = el('span', 'sub yv-msg', ''); msg.setAttribute('role', 'status');
    sel.onchange = function () {
      msg.textContent = 'Saving…';
      DK.api('/api/me/voice', { method: 'POST', body: { voice: sel.value || null } }).then(function () {
        msg.textContent = 'Saved at ' + clock() + '.';
      }, function (e) { msg.textContent = (e && e.error) || 'Not saved. Try again.'; });
    };
    var r = srow('', null, [sel, msg]);
    r.firstChild.replaceChildren(lab, el('small', null, 'New documents you start are written in it, unless you pick another voice for one or its template locks its voice.'));
    p.append(r);
    return p;
  }

  // Your Slack member ID (0.7): a review request you are asked for tags you in Slack. Empty clears it.
  function yourSlack(sl) {
    var p = el('section', 'panel ys');
    p.append(el('h2', null, 'Slack'));
    var f = el('input', 'mono ys-id'); f.type = 'text'; f.id = 'ys-id'; f.value = sl.slack_id || ''; f.placeholder = 'U012AB3CD';
    var lab = el('label', null, 'Your Slack member ID'); lab.htmlFor = f.id;
    var save = el('button', 'btn sm', 'Save'); save.type = 'button'; save.id = 'ys-save';
    var msg = el('span', 'sub ys-msg', ''); msg.setAttribute('role', 'status');
    save.onclick = function () {
      msg.textContent = 'Saving…';
      DK.api('/api/me/slack', { method: 'POST', body: { slack_id: f.value.trim() || null } }).then(function (out) {
        f.value = out.slack_id || ''; msg.textContent = 'Saved at ' + clock() + '.';
      }, function (e) { msg.textContent = (e && e.error) || 'Not saved. Try again.'; });
    };
    var r = srow('', null, [f, save, msg]);
    r.firstChild.replaceChildren(lab, el('small', null, 'When someone asks you for a review, the Slack message tags you. In Slack: your profile, the three dots, Copy member ID.'));
    p.append(r);
    return p;
  }

  // ---- AI model (0.5.3 Task 9, a laptop-mode server only): the provider the server writes with, and Change, which
  // opens the key screen's cards (DK.keyForm, pages/setup.js) posting to /api/settings/key. The key never comes back. ----
  var savedLine = '';                 // said once, by the draw after a change
  function aiModel(grid, cur) {
    var p = el('section', 'panel sk-model'), top = el('header');
    var b = el('button', 'btn sm sk-changebtn', 'Change');
    b.type = 'button'; b.setAttribute('aria-expanded', 'false');
    var msg = el('span', 'sk-msg', savedLine);
    msg.setAttribute('role', 'status');
    savedLine = '';
    top.append(el('h2', 'sk-now', 'AI model: ' + (cur ? cur.label : 'none yet')), msg, b);
    var box = el('div', 'sk-change'); box.hidden = true;
    b.setAttribute('aria-controls', box.id = 'sk-change');
    b.onclick = function () {
      if (!box.hidden) { box.hidden = true; box.replaceChildren(); b.setAttribute('aria-expanded', 'false'); return; }
      box.hidden = false; b.setAttribute('aria-expanded', 'true'); msg.textContent = '';
      box.replaceChildren(el('p', 'sub', 'Loading…'));
      DK.api('/api/setup').then(function (s) {
        box.replaceChildren(el('p', 'sub', 'Pick a provider and paste its key. DocKitchen checks it before it saves anything.'));
        DK.keyForm(box, s.providers, { endpoint: '/api/settings/key', saved: function (pr) {
          savedLine = 'Saved at ' + clock() + '. DocKitchen now writes with ' + pr.label + '.';
          DK.rerender();
        } });
        var first = box.querySelector('input, .sk-save'); if (first) first.focus();
      }, function (e) { box.replaceChildren(el('p', 'err', e.error || 'The providers could not be read.')); });
    };
    p.append(top, box);
    grid.append(p);
  }

  // ---- Authenticator app (Task 29): codes that confirm a password sign-in. Admins on a team server must have one;
  // anyone who signs in with a password may, and is then asked for a code at every password sign-in. Setting one up
  // asks the password again; replacing one asks for a code from the current app and signs out other browsers. ----
  function authenticatorRow(a) {
    var status = el('span', null, a.totp ? 'On. Each password sign-in asks for a code from your app.'
      : a.totp_required ? 'Off. Your next password sign-in will set it up.' : 'Off.');
    var b = el('button', 'btn sm', a.totp ? 'Replace' : 'Set up'); b.type = 'button';
    var box = el('div', 'val-lines'); box.hidden = true;
    var row = srow('Authenticator app', 'A time-based code from an app on your phone', [status, b]);
    var wrap = el('div', 'edwrap'); wrap.append(row, box);
    b.onclick = function () {
      b.disabled = true; box.hidden = false; box.replaceChildren();
      if (a.totp) askCurrent(); else if (a.needs_password) askPassword(); else start({});
    };
    function codeInput(label) {
      var l = el('label', null, label), i = el('input');
      i.inputMode = 'numeric'; i.autocomplete = 'one-time-code'; i.maxLength = 7; l.append(i);
      return { label: l, input: i };
    }
    function fail(e, fallback) { box.append(el('p', 'err', (e && e.error) || fallback)); b.disabled = false; }
    function askCurrent() {
      var c = codeInput('Code from your current app'), go = el('button', 'btn pri', 'Continue');
      box.append(c.label, go);
      c.input.focus();
      go.onclick = function () { go.disabled = true; start({ code: c.input.value }); };
    }
    function askPassword() {
      var l = el('label', null, 'Your password'), i = el('input'), go = el('button', 'btn pri', 'Continue');
      i.type = 'password'; i.autocomplete = 'current-password'; l.append(i);
      box.append(l, go);
      i.focus();
      go.onclick = function () { go.disabled = true; start({ password: i.value }); };
    }
    function start(body) {
      DK.api('/api/account/totp.start', { method: 'POST', body: body }).then(function (r) {
        box.replaceChildren();
        var link = el('a', null, 'Open in an authenticator app on this device'); link.href = r.uri;
        var c = codeInput('Code from the app'), save = el('button', 'btn pri', 'Save');
        box.append(el('span', null, 'Add this key to your authenticator app, then enter the code it shows.'),
          el('span', 'mono', r.secret.replace(/(.{4})/g, '$1 ').trim()), link, c.label, save);
        c.input.focus();
        save.onclick = function () {
          save.disabled = true;
          DK.api('/api/account/totp.confirm', { method: 'POST', body: { ticket: r.ticket, code: c.input.value } }).then(function () {
            box.replaceChildren(el('span', null, a.totp ? 'Saved. Other browsers were signed out; sign-ins now ask for a code from this app.'
              : 'Saved. Sign-ins now ask for a code from this app.'));
            a.needs_password = false;
            a.totp = true; status.textContent = 'On. Each password sign-in asks for a code from your app.';
            b.textContent = 'Replace'; b.disabled = false;
          }, function (e) { save.disabled = false; box.append(el('p', 'err', e.error || 'The code was refused.')); });
        };
      }, function (e) { fail(e, 'The authenticator app could not be set up.'); });
    }
    return wrap;
  }

  // ---- Edit: a reviewer, voice or image style's text, in place ----
  var KIND_WORD = { reviewer: 'reviewer', voice: 'voice', image_style: 'image style' };
  function editable(row, kind, name, label) {          // a .srow with an Edit button and its editor below it
    var wrap = el('div', 'edwrap'), box = el('div', 'edbox'); box.hidden = true;
    row.querySelector('.val').append(editButton(kind, name, label, box, function () { box.hidden = false; }, function () { box.hidden = true; }));
    wrap.append(row, box);
    return wrap;
  }
  function editButton(kind, name, label, holder, show, hide) {
    var b = el('button', 'btn sm edbtn', 'Edit'); b.type = 'button';
    b.setAttribute('aria-label', 'Edit ' + KIND_WORD[kind] + ' ' + label);
    b.onclick = function () {
      if (b.getAttribute('aria-expanded') === 'true') return;
      b.setAttribute('aria-expanded', 'true'); b.disabled = true;
      holder.replaceChildren(el('p', 'sub', 'Loading…')); show();
      DK.api('/api/settings/item', { method: 'POST', body: { kind: kind, name: name } }).then(function (it) {
        holder.replaceChildren(editor(kind, label, it, close));
        var ta = holder.querySelector('textarea');
        if (ta) { ta.focus({ preventScroll: true }); ta.setSelectionRange(0, 0); ta.scrollTop = 0; }   // open at the top
      }, function (e) {
        holder.replaceChildren(el('p', 'err', e.error || 'The text could not be read.'));
        b.disabled = false; b.setAttribute('aria-expanded', 'false');
      });
    };
    function close() { holder.replaceChildren(); hide(); b.disabled = false; b.setAttribute('aria-expanded', 'false'); b.focus(); }
    return b;
  }
  function editor(kind, label, it, close) {
    var f = el('div', 'editor'), ta = el('textarea', 'edtext' + (kind === 'image_style' ? ' code' : ''));
    var where = el('p', 'sub edwhere');
    where.append(el('span', 'mono', it.path || ''), document.createTextNode(
      kind === 'image_style' ? ' · YAML settings. Saving checks and commits it; images drawn from now on use it.'
                             : ' · Saving commits it; every template that uses this ' + KIND_WORD[kind] + ' uses the new text from its next step.'));
    ta.value = it.text; ta.spellcheck = kind !== 'image_style';
    ta.setAttribute('aria-label', 'Text of ' + KIND_WORD[kind] + ' ' + label);
    ta.rows = Math.min(28, Math.max(8, it.text.split('\n').length + 1));
    var bar = el('div', 'savebar'), msg = el('span', 'sub', 'No changes');
    msg.setAttribute('role', 'status');
    var cancel = el('button', 'btn', 'Close'), save = el('button', 'btn pri', 'Save');
    cancel.type = save.type = 'button'; save.disabled = true;
    var err = el('p', 'err'); err.hidden = true; err.setAttribute('role', 'alert');
    var base = it.sha, savedText = it.text;
    ta.oninput = function () {
      var ch = ta.value !== savedText; save.disabled = !ch; err.hidden = true;
      msg.textContent = ch ? 'Unsaved changes' : 'No changes';
      cancel.textContent = ch ? 'Discard changes' : 'Close';            // say what Close does to typed text
    };
    cancel.onclick = close;                  // drops unsaved changes; the file is untouched
    save.onclick = function () {
      save.disabled = cancel.disabled = true; err.hidden = true; msg.textContent = 'Saving…';
      DK.api('/api/settings/item/save', { method: 'POST', body: { kind: kind, name: it.name, text: ta.value, base_sha: base } }).then(function (r) {
        base = r.sha; savedText = r.text; ta.value = r.text; cancel.disabled = false; cancel.textContent = 'Close';
        msg.textContent = (r.commit ? 'Saved and committed (' + r.commit + (r.pushed ? ', pushed' : '') + ')' : 'Saved') + ' at ' + clock();
        if (r.note) { err.textContent = r.note; err.hidden = false; err.className = 'sub'; }
        if (gitLine) refreshLine(gitLine);
      }, function (e) {
        err.className = 'err'; err.textContent = e.error || 'The text could not be saved.'; err.hidden = false;
        msg.textContent = 'Unsaved changes'; save.disabled = false; cancel.disabled = false;
      });
    };
    bar.append(msg, cancel, save);
    f.append(where, ta, bar, err);
    return f;
  }

  // ---- Git: the status line, Pull and Push ----
  function gitBlock(git) {
    var where;
    if (git.state === 'not a git repo') where = 'Not a git repo';
    else if (!git.remote) where = 'No remote · ' + git.branch + ' · ' + git.state;
    else where = git.remote + ' · ' + git.branch + ' · ' + git.state;
    var line = el('span', 'mono', where); line.id = 'git-where'; gitLine = line;
    var btns = el('div', 'inline');
    var pull = el('button', 'btn sm', 'Pull'), push = el('button', 'btn sm', 'Push');
    pull.type = push.type = 'button'; pull.id = 'git-pull'; push.id = 'git-push';
    var msg = el('span', 'sub'); msg.id = 'git-msg';
    msg.setAttribute('role', 'status');
    var err = el('p', 'err'); err.hidden = true; err.setAttribute('role', 'alert');
    var none = !git.remote;
    if (none) {
      pull.disabled = push.disabled = true;
      msg.textContent = git.state === 'not a git repo' ? 'This workspace is not in a git repo.' : 'This workspace has no git remote. Connect one with dockitchen connect git.';
    } else {
      msg.textContent = git.last_pull ? 'Last pulled at ' + clockOf(git.last_pull) : 'Not pulled yet';
    }
    var target = git.remote ? git.remote + '/' + git.branch : '';
    function run(which, button) {
      err.hidden = true;
      pull.disabled = push.disabled = true;
      msg.textContent = which === 'pull' ? 'Pulling…' : 'Pushing…';
      DK.api('/api/settings/git/' + which, { method: 'POST', body: {} }).then(function (r) {
        var n = which === 'pull' ? r.pulled : r.pushed;
        if (which === 'pull') msg.textContent = n ? 'Pulled ' + DK.plural(n, 'commit') + ' at ' + clock() : 'Up to date with ' + target + ' at ' + clock();
        else msg.textContent = n ? 'Pushed ' + DK.plural(n, 'commit') + ' at ' + clock() : 'Nothing to push. Commits are made when a step finishes.';
        pull.disabled = push.disabled = false;
        refreshLine(line);
      }, function (e) {
        msg.textContent = which === 'pull' ? 'Pull failed' : 'Push failed';
        err.textContent = e.error || 'The command failed.';
        err.hidden = false;
        pull.disabled = push.disabled = false;
        button.focus();
      });
    }
    pull.onclick = function () { run('pull', pull); };
    push.onclick = function () { run('push', push); };
    btns.append(pull, push, msg);
    return { nodes: [line, btns, err] };
  }
  function refreshLine(line) {
    DK.api('/api/settings').then(function (s) {
      var g = s.git;
      line.textContent = g.state === 'not a git repo' ? 'Not a git repo' : (g.remote || 'No remote') + ' · ' + g.branch + ' · ' + g.state;
    }, function () { /* the line stays as it was */ });
  }

  // ---- Models: two selects and the save bar ----
  function modelsBlock(m) {
    var saved = { writer: m.writer, judge: m.judge };
    function select(id, value) {
      var sel = el('select'); sel.id = id;
      m.choices.forEach(function (c) {
        var o = el('option', null, modelLabel(c)); o.value = c; if (c === value) o.selected = true; sel.append(o);
      });
      return sel;
    }
    var wl = el('label', 'field'), jl = el('label', 'field');
    var ws = select('set-writer', m.writer), js = select('set-judge', m.judge);
    wl.append(el('span', null, 'Writer model'), ws);
    jl.append(el('span', null, 'Judge model'), el('small', null, 'The meta-reviewer and the AI score'), js);
    var locked = m.server && !m.editable;       // on a server only an admin changes the models
    if (locked) { ws.disabled = true; js.disabled = true; }
    var foot = el('div', 'savebar'), msg = el('span', 'sub', locked ? 'Only an admin can change the models' : 'No changes'), save = el('button', 'btn pri', 'Save changes');
    save.type = 'button'; save.disabled = true; save.id = 'set-save'; msg.id = 'set-msg';
    msg.setAttribute('role', 'status');
    var err = el('p', 'err'); err.hidden = true; err.setAttribute('role', 'alert');
    function dirty() {
      var ch = ws.value !== saved.writer || js.value !== saved.judge;
      save.disabled = !ch;
      msg.textContent = ch ? 'Unsaved changes' : 'No changes';
      err.hidden = true;
    }
    ws.onchange = dirty; js.onchange = dirty;
    save.onclick = function () {
      var body = {};
      if (ws.value !== saved.writer) body.writer = ws.value;
      if (js.value !== saved.judge) body.judge = js.value;
      save.disabled = true; err.hidden = true; msg.textContent = 'Saving…';
      DK.api('/api/settings/models', { method: 'POST', body: body }).then(function (r) {
        saved = { writer: r.models.writer, judge: r.models.judge };
        ws.value = saved.writer; js.value = saved.judge;
        msg.textContent = (m.server ? 'Saved for every job on this server at ' : 'Saved to dockitchen.workspace.yaml at ') + clock();
        if (gitLine) refreshLine(gitLine);
      }, function (e) {
        err.textContent = e.error || 'The models could not be saved.'; err.hidden = false;
        msg.textContent = 'Unsaved changes'; save.disabled = false;
      });
    };
    foot.append(msg, save);
    var fnode = el('div'); fnode.append(foot, err);
    return { nodes: [wl, jl], foot: locked ? msg : fnode };
  }

  DK.page('settings', {
    match: /^\/settings\/?$/, tab: 'settings', live: false,
    title: function () { return 'Settings'; },
    render: render
  });
})();
