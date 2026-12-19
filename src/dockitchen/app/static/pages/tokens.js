/* Personal access tokens (Step 2.6 M1, Task 20): /settings/tokens. A person makes a named token (30 days by default, at
   most 90), copies its text from the box that appears (it is shown once: the server keeps only a hash, so reloading
   or leaving the page loses it) and pastes it into a client that cannot do the OAuth sign-in. Every write is a fetch
   with the session's CSRF header (DK.api); everything from the server reaches the page through DK.el (textContent). */
(function () {
  'use strict';
  var el = DK.el;
  var Q = { n: 0 };

  function when(sec) {
    var d = new Date(sec * 1000);
    return isNaN(d.getTime()) ? '' : d.toISOString().slice(0, 10);
  }

  function render(main) {
    var ticket = ++Q.n;
    var ph = el('div', 'ph'), h = el('div');
    h.append(el('h1', null, 'Personal access tokens'),
      el('p', null, 'A token lets a tool that cannot sign in with a browser call DocKitchen as you. It has your access and no more. Revoke it when you are done.'));
    ph.append(h);
    var shown = el('div', 'tk-shown');
    var holder = el('div', 'tk-body');
    holder.append(el('p', 'sub', 'Loading tokens…'));
    main.append(ph, shown, holder);
    load(ticket, shown, holder);
  }

  function load(ticket, shown, holder) {
    DK.api('/api/tokens').then(function (data) {
      if (ticket !== Q.n) return;
      holder.replaceChildren();
      holder.append(form(ticket, shown, holder, data), list(ticket, shown, holder, data));
    }, function (e) {
      if (ticket !== Q.n) return;
      holder.replaceChildren(DK.emptyState('Tokens could not be read', e.error || 'Reload the page to try again.'));
    });
  }

  function form(ticket, shown, holder, data) {
    var p = el('section', 'panel tk-new');
    p.append(el('h2', null, 'New token'));
    var f = el('form', 'tk-form');
    var nl = el('label', null, 'Name'), name = el('input'); name.type = 'text'; name.id = 'tk-name';
    name.maxLength = 80; name.required = true; name.autocomplete = 'off'; name.placeholder = 'Claude Code on my laptop';
    nl.setAttribute('for', 'tk-name');
    var dl = el('label', null, 'Days'), days = el('input'); days.type = 'number'; days.id = 'tk-days';
    days.min = '1'; days.max = String(data.max_days); days.value = String(data.default_days);
    dl.setAttribute('for', 'tk-days');
    var go = el('button', 'btn pri', 'Create token'); go.type = 'submit'; go.id = 'tk-create';
    var err = el('p', 'err'); err.setAttribute('role', 'alert'); err.hidden = true;
    f.append(nl, name, dl, days, go);
    p.append(f, err);
    f.addEventListener('submit', function (ev) {
      ev.preventDefault();
      err.hidden = true;
      go.disabled = true;
      DK.api('/api/tokens.create', { method: 'POST', body: { name: name.value, days: parseInt(days.value, 10) } }).then(function (out) {
        go.disabled = false;
        name.value = '';
        reveal(shown, out.token);
        load(ticket, shown, holder);
      }, function (e) {
        go.disabled = false;
        err.textContent = e.error || 'The token could not be made.';
        err.hidden = false;
      });
    });
    return p;
  }

  function reveal(shown, token) {
    var box = el('section', 'panel tk-reveal');
    box.setAttribute('role', 'status');
    box.append(el('h2', null, 'Copy your token now'),
      el('p', 'sub', 'This is the only time it is shown. DocKitchen keeps a hash, not the token.'));
    var code = el('input', 'mono tk-token'); code.type = 'text'; code.readOnly = true; code.value = token; code.id = 'tk-token';
    code.setAttribute('aria-label', 'The new token');
    var copy = el('button', 'btn', 'Copy'); copy.type = 'button';
    var done = el('button', 'btn', 'I have copied it'); done.type = 'button';
    copy.onclick = function () {
      code.select();
      if (navigator.clipboard) navigator.clipboard.writeText(token).then(function () { copy.textContent = 'Copied'; }, function () {});
    };
    done.onclick = function () { code.value = ''; shown.replaceChildren(); };
    var row = el('div', 'row'); row.append(copy, done);
    box.append(code, row);
    shown.replaceChildren(box);
    code.focus(); code.select();
  }

  function list(ticket, shown, holder, data) {
    var p = el('section', 'panel tk-list');
    p.append(el('h2', null, 'Your tokens'));
    if (!data.tokens.length) { p.append(el('p', 'sub', 'You have no tokens.')); return p; }
    var t = el('table', 'tk-table'), head = el('tr');
    ['Name', 'Created', 'Expires', 'Last used', 'Status', ''].forEach(function (c) { head.append(el('th', null, c)); });
    var thead = el('thead'); thead.append(head); t.append(thead);
    var body = el('tbody');
    data.tokens.forEach(function (tk) {
      var tr = el('tr');
      tr.append(el('td', null, tk.name), el('td', null, when(tk.created)), el('td', null, when(tk.expires)),
        el('td', null, tk.last_used ? when(tk.last_used) : 'never'),
        el('td', null, tk.status + (tk.status === 'revoked' && tk.revoked_by ? ' by ' + tk.revoked_by : '')));
      var cell = el('td');
      if (tk.status === 'active') {
        var b = el('button', 'btn', 'Revoke'); b.type = 'button';
        b.setAttribute('aria-label', 'Revoke ' + tk.name);
        b.onclick = function () {
          b.disabled = true;
          DK.api('/api/tokens/' + encodeURIComponent(tk.id) + '.revoke', { method: 'POST', body: {} }).then(function () {
            load(ticket, shown, holder);
          }, function (e) { b.disabled = false; b.title = e.error || ''; load(ticket, shown, holder); });
        };
        cell.append(b);
      }
      tr.append(cell);
      body.append(tr);
    });
    t.append(body);
    p.append(t);
    return p;
  }

  DK.page('tokens', {
    match: /^\/settings\/tokens\/?$/, tab: 'settings', live: false,
    title: function () { return 'Personal access tokens'; },
    render: render
  });
})();
