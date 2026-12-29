/* The Welcome screen (Step 2.6, Task 48d): what DocKitchen is for, how it works and how to start the first document,
   as a modal over whatever page a person lands on. Every page script loads on every page, so this decides for itself:
   it opens when `GET /api/workspace` says `welcome` (the signed-in account has not turned it off). The sign-in, consent
   and password pages are not the app shell and never load it.

   "Don't show this again" is stored for the account (POST /api/me/welcome), so every browser agrees. Closing (Close,
   the x, Escape, or "Start my first document", which then goes to /new) saves the box only when it changed: closed
   unticked, the welcome comes back on the next page load. Instructions reopens it with `DK.welcome.open()`, the box
   ticked when it is off, so reopening alone changes nothing.

   When the load's check is done, <html data-dk-welcome> is "shown" or "off". A native <dialog> (showModal: the page
   behind is inert); Tab is also kept inside it by hand, and the focus goes back where it was when it closes. */
(function () {
  'use strict';
  var DK = window.DK;
  if (!DK) return;
  var el = DK.el;
  var dlg = null, box = null, before = null, stored = false;     // stored: the account's "don't show" as last known

  var STEPS = [
    ['Pick a template.', ' It sets the voice, the shape, the reviewers and where the piece gets published. For more templates and reviewers, open Settings, then Browse packs.'],
    ['Write your notes.', ' A working title and whatever you know: the point, the reader, links, a rough outline. Think and Examples help if you\'re stuck.'],
    ['Draft it.', ' With reviewers on, DocKitchen drafts it, has the reviewers read it and applies the points worth taking, so you get a reviewed first version. You see how many model calls it will make before anything runs.'],
    ['Steer it', ' on the canvas: comment on a paragraph, switch which review points are applied, edit by hand, or try another version.'],
    ['See what changed', ' in each step, and take back any change you don\'t want.'],
    ['Ask and publish.', ' On a team server, ask a teammate to review it first. Then publish to the template\'s destination: a page, WordPress, or Ghost with its plugin.']
  ];

  function lead(b, rest) {
    var p = el('li');
    p.append(el('b', null, b), document.createTextNode(rest));
    return p;
  }

  function button(id, cls, text) {
    var b = el('button', cls, text);
    b.type = 'button';
    b.id = id;
    return b;
  }

  function build() {
    dlg = el('dialog', 'ac welcomedlg');
    dlg.id = 'dk-welcome';
    dlg.setAttribute('role', 'dialog');
    dlg.setAttribute('aria-modal', 'true');
    dlg.setAttribute('aria-labelledby', 'dk-welcome-h');
    var x = button('dk-welcome-x', 'btn icon wx', '');
    x.setAttribute('aria-label', 'Close');
    x.append(el('span', null, '\u00d7'));
    x.firstChild.setAttribute('aria-hidden', 'true');
    var h = el('h2', null, 'Welcome to DocKitchen');
    h.id = 'dk-welcome-h';
    var tag = el('p', 'wtag', 'Repeatable content, made by your team with AI.');      // pyproject.toml's description
    var intro = el('p', 'wlead', 'DocKitchen helps you write documents that get better with every pass. You bring the idea. It drafts from a template, has a panel of reviewers read it, and makes a new version from the points worth taking. Every step is saved, so you can go back, change your notes and redraft without losing anything.');
    var how = el('h3', null, 'How it works');
    var ol = el('ol', 'wsteps');
    STEPS.forEach(function (s) { ol.append(lead(s[0], s[1])); });
    var ways = el('p', 'wways');
    var see = el('a', null, 'Instructions');
    see.href = '/instructions#claude-code';
    see.addEventListener('click', function () { finish(); });     // the shell's link handler then goes there
    ways.append(el('b', null, 'Two ways in.'),
      document.createTextNode(' Here in the web app, or from Claude Code once you add the DocKitchen MCP server (see '),
      see, document.createTextNode(').'));
    var foot = el('div', 'wfoot');
    var label = el('label', 'woff');
    box = el('input');
    box.type = 'checkbox';
    box.id = 'dk-welcome-off';
    label.append(box, document.createTextNode(' Don\'t show this again'));
    var close = button('dk-welcome-close', 'btn', 'Close');
    var start = button('dk-welcome-start', 'btn pri', 'Start my first document');
    var acts = el('div', 'wacts');
    acts.append(close, start);
    foot.append(label, acts);
    dlg.append(x, h, tag, intro, how, ol, ways, foot);

    x.onclick = function () { finish(); };
    close.onclick = function () { finish(); };
    start.onclick = function () { finish(); DK.go('/new'); };
    dlg.addEventListener('cancel', function (e) { e.preventDefault(); finish(); });     // Escape
    // closed some other way. The close event is queued, not fired at once: after a close and a quick reopen (Show the
    // welcome again) the first close's event arrives with the dialog open again, and must not shut it
    dlg.addEventListener('close', function () { if (box && !dlg.open) finish(); });
    dlg.addEventListener('keydown', trap);
    document.body.append(dlg);
  }

  function focusables() {
    return Array.prototype.filter.call(dlg.querySelectorAll('a[href], button, input'), function (n) {
      return !n.disabled && n.offsetParent !== null;
    });
  }

  function trap(e) {
    if (e.key !== 'Tab') return;
    var f = focusables();
    if (!f.length) return;
    var first = f[0], last = f[f.length - 1], at = document.activeElement;
    if (e.shiftKey && (at === first || !dlg.contains(at))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && (at === last || !dlg.contains(at))) { e.preventDefault(); first.focus(); }
  }

  function open() {
    if (!dlg) build();
    if (dlg.open) return;
    before = document.activeElement;
    box.checked = stored;
    dlg.showModal();
    dlg.querySelector('#dk-welcome-start').focus();
  }

  var closing = false;
  function finish() {
    if (closing || !dlg) return;
    closing = true;
    var off = box.checked;
    if (off !== stored) {
      stored = off;
      DK.api('/api/me/welcome', { method: 'POST', body: { dismissed: off } }).then(null, function () {
        stored = !off;          // not saved: the next page load decides again
      });
    }
    if (dlg.open) dlg.close();
    var back = before;
    before = null;
    if (back && back.focus && document.contains(back) && back !== document.body) back.focus();
    closing = false;
  }

  function check() {
    DK.workspace().then(function (w) {        // the page load's one answer (core.js), not a second fetch
      stored = !(w && w.welcome);
      document.documentElement.dataset.dkWelcome = stored ? 'off' : 'shown';
      if (!stored) open();
    }, function () { document.documentElement.dataset.dkWelcome = 'off'; });
  }

  DK.welcome = { open: open, isOpen: function () { return !!(dlg && dlg.open); } };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', check); else check();
})();
