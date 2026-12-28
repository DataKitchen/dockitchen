/* The admin pages (Step 2.6 M2, Task 30): /admin. A filterable account list with each account's operations
   (approve or decline a request to join, disable, enable, change the role, reset a password or a lost authenticator,
   revoke tokens, delete), a form that adds a password account, and the audit log, each delete or disable behind a
   confirmation that names the account.

   The header links this page only when <meta name="dk-role"> says admin; the server, not this file, decides: every
   /api/admin route refuses anyone else, so a user who opens /admin sees the refusal and no account data. Every write
   is a fetch with the session's CSRF header (DK.api); everything from the server reaches the page through DK.el
   (textContent). A temporary password is shown once, in the box that appears, and is never kept by the page. */
(function () {
  'use strict';
  var el = DK.el;
  var Q = { n: 0, state: '', filter: '', before: null };
  var role = document.querySelector('meta[name="dk-role"]');

  if (role && role.getAttribute('content') === 'admin') {
    var nav = document.getElementById('navtabs');
    if (nav && !nav.querySelector('a[href="/admin"]')) {
      var a = el('a', null, 'Admin'); a.href = '/admin'; a.dataset.tab = 'admin';
      nav.append(a);
    }
  }

  function when(iso) { return iso ? iso.slice(0, 16).replace('T', ' ') : ''; }
  function who(acct) { return (acct.name ? acct.name + ' ' : '') + '(' + acct.email + ')'; }

  function render(main) {
    var ticket = ++Q.n;
    var ph = el('div', 'ph'), h = el('div');
    h.append(el('h1', null, 'Admin'),
      el('p', null, 'Approve requests to join, manage accounts and read the audit log. Every change is recorded with your name.'));
    ph.append(h);
    var shown = el('div', 'adm-shown');
    var confirmBox = el('div', 'adm-confirm-box');
    var body = el('div', 'adm-body');
    body.append(el('p', 'sub', 'Loading accounts…'));
    main.append(ph, shown, confirmBox, body);
    var ctx = { ticket: ticket, shown: shown, confirmBox: confirmBox, body: body };
    load(ctx);
  }

  function load(ctx) {
    var q = Q.state ? '?state=' + encodeURIComponent(Q.state) : '';
    DK.api('/api/admin/accounts' + q).then(function (data) {
      if (ctx.ticket !== Q.n) return;
      ctx.body.replaceChildren(createForm(ctx), accountList(ctx, data.accounts), auditPanel(ctx));
    }, function (e) {
      if (ctx.ticket !== Q.n) return;
      var box = DK.emptyState(e.status === 403 ? 'This page is for admins' : 'Accounts could not be read',
        e.status === 403 ? 'Ask an admin if you need something changed.' : (e.error || 'Reload the page to try again.'));
      box.classList.add('adm-denied');
      ctx.body.replaceChildren(box);
    });
  }

  function field(label, input) {
    var l = el('label', 'adm-field'); l.append(el('span', null, label), input); return l;
  }

  function createForm(ctx) {
    var p = el('details', 'panel adm-new');
    p.append(el('summary', null, 'Add a password account'));
    var f = el('form', 'adm-form');
    var email = el('input'); email.type = 'email'; email.required = true; email.id = 'adm-email'; email.autocomplete = 'off';
    var name = el('input'); name.type = 'text'; name.id = 'adm-name'; name.maxLength = 200;
    var pw = el('input'); pw.type = 'password'; pw.required = true; pw.minLength = 8; pw.id = 'adm-password'; pw.autocomplete = 'new-password';
    var uid = el('input'); uid.type = 'text'; uid.id = 'adm-userid'; uid.placeholder = 'from the email'; uid.autocomplete = 'off';
    var go = el('button', 'btn pri', 'Add account'); go.type = 'submit'; go.id = 'adm-create';
    var err = el('p', 'err'); err.setAttribute('role', 'alert'); err.hidden = true;
    f.append(field('Email', email), field('Name', name), field('Password', pw), field('User id', uid), go);
    p.append(el('p', 'sub', 'People in the company\u2019s Google domain sign in with Google and need no account here.'), f, err);
    f.addEventListener('submit', function (ev) {
      ev.preventDefault();
      err.hidden = true; go.disabled = true;
      DK.api('/api/admin/accounts.create', { method: 'POST', body: { email: email.value, name: name.value, password: pw.value, user_id: uid.value } }).then(function () {
        pw.value = '';
        load(ctx);
      }, function (e) {
        go.disabled = false; pw.value = '';
        err.textContent = e.error || 'The account could not be added.'; err.hidden = false;
      });
    });
    return p;
  }

  function act(ctx, acct, op, body, done) {
    return DK.api('/api/admin/accounts/' + encodeURIComponent(acct.id) + '.' + op, { method: 'POST', body: body || {} }).then(function (out) {
      if (done) done(out);
      load(ctx);
    }, function (e) {
      ctx.shown.replaceChildren(notice('err', e.error || 'That did not work.'));
    });
  }

  function notice(cls, text) { var n = el('p', 'adm-notice ' + cls, text); n.setAttribute('role', 'alert'); return n; }

  // A confirmation that names the account: nothing happens until its button.
  function confirm(ctx, acct, verb, detail, op) {
    var box = el('section', 'panel adm-confirm');
    box.setAttribute('role', 'alertdialog');
    box.setAttribute('aria-label', verb + ' ' + acct.email);
    box.append(el('h2', null, verb + ' ' + who(acct) + '?'), el('p', 'sub', detail));
    var yes = el('button', 'btn danger', verb + ' ' + acct.email); yes.type = 'button'; yes.className += ' adm-yes';
    var no = el('button', 'btn', 'Cancel'); no.type = 'button';
    yes.onclick = function () { yes.disabled = true; ctx.confirmBox.replaceChildren(); act(ctx, acct, op); };
    no.onclick = function () { ctx.confirmBox.replaceChildren(); };
    var row = el('div', 'row'); row.append(yes, no); box.append(row);
    ctx.confirmBox.replaceChildren(box);
    no.focus();
  }

  // A person's Slack member ID (0.7): a review request they are asked for tags them in Slack. Empty clears it.
  function slackBox(ctx, acct) {
    var box = el('section', 'panel adm-slack');
    box.setAttribute('role', 'dialog'); box.setAttribute('aria-label', 'Slack member ID for ' + acct.email);
    box.append(el('h2', null, 'Slack member ID for ' + who(acct)),
      el('p', 'sub', 'A review request then tags them in Slack. In Slack: their profile, the three dots, Copy member ID. Leave it empty to clear it.'));
    var f = el('input', 'mono'); f.type = 'text'; f.id = 'adm-slack-id'; f.value = acct.slack_id || ''; f.placeholder = 'U012AB3CD';
    f.setAttribute('aria-label', 'Slack member ID');
    var save = el('button', 'btn pri', 'Save'); save.type = 'button';
    var no = el('button', 'btn', 'Cancel'); no.type = 'button';
    save.onclick = function () { save.disabled = true; ctx.confirmBox.replaceChildren(); act(ctx, acct, 'slack', { slack_id: f.value.trim() || null }); };
    no.onclick = function () { ctx.confirmBox.replaceChildren(); };
    var row = el('div', 'row'); row.append(save, no); box.append(f, row);
    ctx.confirmBox.replaceChildren(box);
    f.focus();
  }

  function revealPassword(ctx, acct, temp) {
    var box = el('section', 'panel adm-reveal');
    box.setAttribute('role', 'status');
    box.append(el('h2', null, 'Temporary password for ' + acct.email),
      el('p', 'sub', 'Give it to them yourself. It is shown only now, and signs in only to choose a new password.'));
    var code = el('input', 'mono adm-temp'); code.type = 'text'; code.readOnly = true; code.value = temp; code.id = 'adm-temp';
    code.setAttribute('aria-label', 'The temporary password');
    var done = el('button', 'btn', 'Done'); done.type = 'button';
    done.onclick = function () { code.value = ''; ctx.shown.replaceChildren(); };
    box.append(code, done);
    ctx.shown.replaceChildren(box);
    code.focus(); code.select();
  }

  function button(label, acct, run, cls, asks) {
    var b = el('button', 'btn' + (cls ? ' ' + cls : ''), label); b.type = 'button';
    b.setAttribute('aria-label', label + ' ' + acct.email);
    b.onclick = function () { if (!asks) b.disabled = true; run(); };     // a confirmation keeps its button usable
    return b;
  }

  function actions(ctx, acct) {
    var cell = el('td'), box = el('div', 'adm-acts');
    cell.append(box);
    var add = function (b) { box.append(b); };
    if (acct.state === 'pending') {
      add(button('Approve', acct, function () { act(ctx, acct, 'approve'); }, 'pri'));
      add(button('Decline', acct, function () { confirm(ctx, acct, 'Decline', 'The request is deleted. They can ask again.', 'decline'); }, null, true));
      return cell;
    }
    if (acct.state === 'active') {
      if (acct.role === 'admin') add(button('Make user', acct, function () { act(ctx, acct, 'role', { role: 'user' }); }));
      else add(button('Make admin', acct, function () { act(ctx, acct, 'role', { role: 'admin' }); }));
      if (acct.method !== 'google') add(button('Reset password', acct, function () { act(ctx, acct, 'reset-password', {}, function (out) { revealPassword(ctx, acct, out.password); }); }));
      if (acct.totp) add(button('Reset authenticator', acct, function () { act(ctx, acct, 'reset-totp'); }));
      if (acct.live_tokens) add(button('Revoke tokens', acct, function () { act(ctx, acct, 'revoke-tokens'); }));
      add(button(acct.slack_id ? 'Slack ID ' + acct.slack_id : 'Set Slack ID', acct, function () { slackBox(ctx, acct); }, null, true));
      add(button('Disable', acct, function () { confirm(ctx, acct, 'Disable', 'They are signed out everywhere and their tokens stop working. You can enable the account again.', 'disable'); }, null, true));
    } else {
      add(button('Enable', acct, function () { act(ctx, acct, 'enable'); }));
    }
    add(button('Delete', acct, function () { confirm(ctx, acct, 'Delete', 'The account is removed. Its commits, comments and audit records keep its name.', 'delete'); }, 'danger', true));
    return cell;
  }

  function accountList(ctx, rows) {
    var p = el('section', 'panel adm-list');
    var head = el('div', 'adm-head');
    head.append(el('h2', null, 'Accounts'));
    var state = el('select'); state.id = 'adm-state'; state.setAttribute('aria-label', 'Show accounts');
    [['', 'All'], ['pending', 'Requests to join'], ['active', 'Active'], ['disabled', 'Disabled']].forEach(function (o) {
      var opt = el('option', null, o[1]); opt.value = o[0]; if (o[0] === Q.state) opt.selected = true; state.append(opt);
    });
    var filter = el('input'); filter.type = 'search'; filter.id = 'adm-filter'; filter.placeholder = 'Filter by name, email or user id';
    filter.value = Q.filter; filter.setAttribute('aria-label', 'Filter accounts');
    head.append(state, filter);
    p.append(head);
    var t = el('table', 'adm-table'), hr = el('tr');
    ['Name', 'Email', 'User id', 'Sign-in', 'Role', 'State', 'App', 'Tokens', 'Last sign-in', ''].forEach(function (c) { hr.append(el('th', null, c)); });
    var thead = el('thead'); thead.append(hr); t.append(thead);
    var tbody = el('tbody'); t.append(tbody);
    function draw() {
      var f = Q.filter.trim().toLowerCase();
      tbody.replaceChildren();
      var shown = rows.filter(function (r) {
        return !f || [r.name, r.email, r.user_id, r.username || ''].join(' ').toLowerCase().indexOf(f) >= 0;
      });
      shown.forEach(function (r) {
        var tr = el('tr');
        var nameCell = el('td', null, r.name);
        if (r.state === 'pending' && r.join_reason) nameCell.append(el('div', 'sub adm-reason', r.join_reason));
        tr.append(nameCell, el('td', null, r.email), el('td', 'mono', r.user_id), el('td', null, r.method),
          el('td', null, r.role), el('td', 'adm-st adm-st-' + r.state, r.state === 'pending' ? 'requested ' + when(r.requested_at) : r.state),
          el('td', null, r.totp ? 'yes' : ''), el('td', null, String(r.live_tokens || '')), el('td', null, when(r.last_sign_in)),
          actions(ctx, r));
        tbody.append(tr);
      });
      if (!shown.length) { var tr = el('tr'), td = el('td', 'sub', 'No accounts match.'); td.colSpan = 10; tr.append(td); tbody.append(tr); }
    }
    filter.addEventListener('input', function () { Q.filter = filter.value; draw(); });
    state.addEventListener('change', function () { Q.state = state.value; load(ctx); });
    draw();
    var wrap = el('div', 'adm-scroll'); wrap.append(t);
    p.append(wrap);
    return p;
  }

  function auditPanel(ctx) {
    var p = el('section', 'panel adm-audit');
    var head = el('div', 'adm-head');
    head.append(el('h2', null, 'Audit log'));
    var action = el('input'); action.type = 'search'; action.id = 'adm-audit-action'; action.placeholder = 'Action'; action.setAttribute('aria-label', 'Filter by action');
    var user = el('input'); user.type = 'search'; user.id = 'adm-audit-user'; user.placeholder = 'User id'; user.setAttribute('aria-label', 'Filter by user id');
    var go = el('button', 'btn', 'Show'); go.type = 'button';
    head.append(action, user, go);
    var t = el('table', 'adm-audit-table'), hr = el('tr');
    ['When', 'Action', 'By', 'Details'].forEach(function (c) { hr.append(el('th', null, c)); });
    var thead = el('thead'); thead.append(hr); t.append(thead);
    var tbody = el('tbody'); t.append(tbody);
    var more = el('button', 'btn', 'Older'); more.type = 'button'; more.hidden = true;
    var before = null;
    function fetchRows(reset) {
      if (reset) { before = null; tbody.replaceChildren(); }
      var qs = ['limit=50'];
      if (action.value.trim()) qs.push('action=' + encodeURIComponent(action.value.trim()));
      if (user.value.trim()) qs.push('user=' + encodeURIComponent(user.value.trim()));
      if (before !== null) qs.push('before=' + before);
      DK.api('/api/admin/audit?' + qs.join('&')).then(function (data) {
        if (ctx.ticket !== Q.n) return;
        data.rows.forEach(function (r) {
          var tr = el('tr');
          var details = Object.keys(r.fields || {}).filter(function (k) { return k !== 'target_id'; }).map(function (k) {
            var v = r.fields[k]; return k + '=' + (typeof v === 'object' ? JSON.stringify(v) : String(v));
          }).join(' ');
          tr.append(el('td', null, when(r.at)), el('td', 'mono', r.action), el('td', 'mono', r.user_id || ''), el('td', 'adm-details', details));
          tbody.append(tr);
          before = r.id;
        });
        more.hidden = data.rows.length < 50;
      }, function (e) {
        tbody.replaceChildren();
        var tr = el('tr'), td = el('td', 'err', e.error || 'The audit log could not be read.'); td.colSpan = 4; tr.append(td); tbody.append(tr);
      });
    }
    go.onclick = function () { fetchRows(true); };
    more.onclick = function () { fetchRows(false); };
    var wrap = el('div', 'adm-scroll'); wrap.append(t);
    p.append(head, wrap, more);
    fetchRows(true);
    return p;
  }

  DK.page('admin', {
    match: /^\/admin\/?$/, tab: 'admin', live: false,
    title: function () { return 'Admin'; },
    render: render
  });
})();
