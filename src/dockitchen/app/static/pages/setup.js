/* The key screen (0.5.3 Task 9): /setup, on a laptop-mode server until a model is chosen (core.js sends every page
   route here while /api/workspace says `setup`). One card per provider from GET /api/setup: its label, the one
   sentence on making a key, a link to the provider's page for a key and one to its help page (new tab, no opener), a
   password box and Save. Under the heading, for someone with no key yet, links to the demo and the docs. Claude Code has its own card when it is installed. Save posts the key once; the server checks
   it with the provider and answers in plain words. On success the box is emptied and the page goes on.

   The key is read from the box only when Save is pressed and lives in nothing but that one request: never in
   localStorage or sessionStorage, the URL, or the page after it is saved.

   DK.keyForm(holder, providers, {endpoint, saved(provider, answer)}) draws the cards; Settings' "AI model" card uses it
   with /api/settings/key. */
(function () {
  'use strict';
  var el = DK.el;
  var CHECKING = 'Checking the key…', CHECKING_CODE = 'Checking Claude Code…';
  var Q = { n: 0 };       // the draw counter: a late answer to an old draw is dropped

  var DOCS = 'https://datakitchen.github.io/dockitchen/';      // the docs home page opens with the demo

  function external(href, text, describedBy) {
    var a = el('a', 'sk-link', text);
    a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer';
    if (describedBy) a.setAttribute('aria-describedby', describedBy);        // "Get a key", described by the provider's name
    return a;
  }

  function card(p, headingText) {
    var c = el('section', 'sk-card'), h = el('h2', null, headingText);
    c.dataset.provider = p.id;
    h.id = 'sk-h-' + p.id;
    c.setAttribute('aria-labelledby', h.id);
    c.append(h);
    return c;
  }

  // one card's status and error lines, and the busy state of its controls
  function lines(c) {
    var status = el('p', 'sk-status'), err = el('p', 'err sk-err');
    status.setAttribute('role', 'status');
    err.setAttribute('role', 'alert'); err.hidden = true;
    c.append(status, err);
    return {
      busy: function (text, controls) {
        err.hidden = true; err.textContent = '';
        status.textContent = text;
        controls.forEach(function (x) { x.disabled = true; });
      },
      done: function (controls) {
        status.textContent = '';
        controls.forEach(function (x) { x.disabled = false; });
      },
      fail: function (text, controls) {
        status.textContent = '';
        err.textContent = text; err.hidden = false;
        controls.forEach(function (x) { x.disabled = false; });
      }
    };
  }

  function keyCard(p, opts) {
    var c = card(p, p.label);
    var how = el('p', 'sk-how', p.how);
    var links = el('p', 'sk-links');
    links.append(external(p.key_page, 'Get a key', 'sk-h-' + p.id), external(p.help_page, 'How to make a key', 'sk-h-' + p.id));
    var form = el('form', 'sk-form');
    form.noValidate = true;
    form.setAttribute('autocomplete', 'off');
    var id = 'sk-key-' + p.id + (opts.idSuffix || '');
    var label = el('label', 'sk-label', 'Your ' + p.label + ' key');
    label.htmlFor = id;
    var row = el('div', 'sk-row'), field = el('div', 'sk-field');
    var input = el('input', 'sk-input');
    input.type = 'password'; input.id = id;
    input.autocomplete = 'off'; input.spellcheck = false;
    input.setAttribute('autocomplete', 'off'); input.setAttribute('spellcheck', 'false');
    input.setAttribute('autocapitalize', 'off'); input.setAttribute('autocorrect', 'off');
    var show = el('button', 'btn sk-show', 'Show');
    show.type = 'button';
    show.setAttribute('aria-pressed', 'false'); show.setAttribute('aria-controls', id);
    show.onclick = function () {
      var on = input.type === 'password';
      input.type = on ? 'text' : 'password';
      show.setAttribute('aria-pressed', String(on));       // a toggle: its name stays "Show", its state says on or off
    };
    field.append(input, show);
    var save = el('button', 'btn pri sk-save', 'Save');
    save.type = 'submit';
    row.append(field, save);
    form.append(label, row);
    c.append(how, links, form);
    var ln = lines(c), controls = [input, show, save];
    form.onsubmit = function (e) {
      e.preventDefault();
      if (!input.value.trim()) { ln.fail('Paste your key first.', controls); input.focus(); return; }
      ln.busy(CHECKING, controls);
      DK.api(opts.endpoint, { method: 'POST', body: { provider: p.id, key: input.value } }).then(function (r) {
        input.value = ''; input.type = 'password';
        show.setAttribute('aria-pressed', 'false');
        ln.done(controls);
        opts.saved(p, r);
      }, function (er) {
        ln.fail(er.error || 'The key could not be saved. Try again.', controls);
        input.focus();
      });
    };
    return c;
  }

  function codeCard(p, opts) {
    var c = card(p, 'Use Claude Code (your Claude subscription)');
    var b = el('button', 'btn pri sk-save', 'Use Claude Code');
    b.type = 'button';
    var acts = el('div', 'sk-row');
    acts.append(b);
    c.append(el('p', 'sk-how', 'This uses your Claude plan, not API credit.'), acts);
    var ln = lines(c);
    b.onclick = function () {
      ln.busy(CHECKING_CODE, [b]);
      DK.api(opts.endpoint, { method: 'POST', body: { provider: p.id } }).then(function (r) {
        ln.done([b]);
        opts.saved(p, r);
      }, function (er) { ln.fail(er.error || 'Claude Code could not be checked. Try again.', [b]); b.focus(); });
    };
    return c;
  }

  function keyForm(holder, list, opts) {
    var grid = el('div', 'sk-grid');
    list.forEach(function (p) { grid.append(p.kind === 'claude-code' ? codeCard(p, opts) : keyCard(p, opts)); });
    holder.append(grid);
    return grid;
  }

  function render(main) {
    var ticket = ++Q.n;
    var wrap = el('div', 'sk-page'), ph = el('div', 'ph'), h = el('div');
    h.append(el('h1', null, 'Connect an AI model'),
      el('p', 'sk-intro', 'DocKitchen writes with an AI model. Pick the one you have a key for.'));
    var more = el('p', 'sk-more', 'No key yet? ');
    more.append(external(DOCS, 'Watch the 90 second demo'), ' or ', external(DOCS + 'how-to/use-the-app/', 'read how it works'), '.');
    h.append(more);
    ph.append(h);
    var holder = el('div', 'sk-body');
    holder.append(el('p', 'sub', 'Loading…'));
    wrap.append(ph, holder);
    main.append(wrap);
    DK.api('/api/setup').then(function (s) {
      if (ticket !== Q.n) return;
      holder.replaceChildren();
      if (!s.needed) {
        var done = el('p', 'sk-done', 'An AI model is set. You can change it in ');
        var a = el('a', 'sk-link', 'Settings'); a.href = '/settings';
        done.append(a, '.');
        holder.append(done);
      } else {
        keyForm(holder, s.providers, { endpoint: '/api/setup/key', saved: function () {
          // the server has the model now: refresh what core.js knows (no more key screen), then the first page
          var next = function () { DK.go('/new?first=1'); };
          DK.workspace(true).then(next, next);
        } });
      }
      holder.setAttribute('data-setup-drawn', '');
    }, function (e) {
      if (ticket !== Q.n) return;
      holder.replaceChildren(DK.emptyState('Nothing to set up here', e.error || 'Reload the page to try again.'));
      holder.setAttribute('data-setup-drawn', '');
    });
  }

  DK.keyForm = keyForm;
  DK.page('setup', {
    match: /^\/setup\/?$/, tab: '', live: false,
    title: function () { return 'Connect an AI model'; },
    render: render
  });
})();
