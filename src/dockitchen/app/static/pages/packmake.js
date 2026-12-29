/* Save as pack… and Share pack (0.7 P11). `DK.packMake.button(item, label)` is the "Save as pack…" button the
   Settings page puts on a voice or reviewer and the Templates page on a template; `DK.packMake.panel()` is Settings'
   "Packs you made" section (only once there is one), each with a Share pack button. The dialog ticks what goes in, checks it (a dry run of
   `dockitchen pack new`: the files, what was taken out, leak hits and problems), then saves it; Share pack pushes it
   to a git repo the person owns and can list it in the public index. "Share", never "publish": publish is what a
   document does to a site. Everything from the workspace reaches the page through DK.el (textContent). */
(function () {
  'use strict';
  var el = DK.el;

  function slug(s) {
    var x = String(s || '').toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/-+/g, '-').replace(/^[^a-z]+|-+$/g, '');
    return (x.length < 2 ? 'my-pack' : x).slice(0, 40).replace(/-+$/, '');
  }

  // ---- the dialog shell: the app's .ac-dlg box, Escape and a click outside close it, Tab stays inside ----
  function dialog(title) {
    var opener = document.activeElement;
    var scrim = el('div', 'ac-dlg pkdlg'), box = el('div', 'cfbox'), h = el('h2', null, title);
    h.id = 'pk-t' + Math.random().toString(36).slice(2, 8);
    scrim.setAttribute('role', 'dialog'); scrim.setAttribute('aria-modal', 'true'); scrim.setAttribute('aria-labelledby', h.id);
    box.append(h); scrim.append(box);
    function close() {
      document.removeEventListener('keydown', key, true);
      scrim.remove();
      if (opener && opener.focus && document.contains(opener)) opener.focus();
    }
    function key(e) {
      if (e.key === 'Escape') { e.stopPropagation(); close(); return; }
      if (e.key === 'Tab') {
        var f = [].slice.call(box.querySelectorAll('input,select,textarea,button:not(:disabled)'));
        var i = f.indexOf(document.activeElement);
        if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
      }
    }
    document.addEventListener('keydown', key, true);
    scrim.addEventListener('mousedown', function (e) { if (e.target === scrim) close(); });
    document.body.append(scrim);
    return { box: box, close: close };
  }
  function field(label, input, help) {
    var l = el('label', 'field');
    l.append(el('span', null, label), input);
    if (help) l.append(el('small', null, help));
    return l;
  }
  function textInput(value, ph) {
    var i = el('input'); i.type = 'text'; i.value = value || ''; if (ph) i.placeholder = ph;
    return i;
  }
  function list(title, rows, cls) {
    var d = el('div', 'pk-list' + (cls ? ' ' + cls : ''));
    d.append(el('b', null, title));
    var ul = el('ul');
    rows.forEach(function (r) { ul.append(el('li', null, r)); });
    d.append(ul);
    return d;
  }

  // ---- Save as pack… ----
  function saveAsPack(item, label) {
    var d = dialog('Save as pack');
    var intro = el('p', null, 'A pack is a folder of Markdown and YAML that others can add to their DocKitchen. ' +
      'Tick what goes in. Nothing is saved until the check passes and you press Save pack.');
    var name = textInput(slug(String(item).split('/')[1] || label));
    var summary = textInput('', 'What the pack is for, in one line');
    var licence = textInput('CC-BY-4.0');
    var picks = el('fieldset', 'pk-picks'); picks.append(el('legend', null, 'What goes in'));
    picks.append(el('p', 'sub', 'Loading…'));
    var out = el('div', 'pk-out'); out.setAttribute('role', 'status');
    var err = el('p', 'err'); err.hidden = true; err.setAttribute('role', 'alert');
    var row = el('div', 'row'), cancel = el('button', 'btn', 'Close'), checkB = el('button', 'btn', 'Check'),
        save = el('button', 'btn pri', 'Save pack');
    cancel.type = checkB.type = save.type = 'button'; save.disabled = true;
    row.append(cancel, checkB, save);
    d.box.append(intro, field('Pack name', name, 'Its items are named ' + name.value + ':… in the pickers. Lowercase letters, digits and dashes.'),
      picks, field('Summary', summary), field('Licence', licence, 'An SPDX id. CC-BY-4.0 lets anyone use it with credit.'),
      out, err, row);
    name.oninput = function () { name.parentNode.querySelector('small').textContent = 'Its items are named ' + name.value + ':… in the pickers. Lowercase letters, digits and dashes.'; stale(); };
    summary.oninput = licence.oninput = stale;
    cancel.onclick = d.close;
    var madeNames = [];
    DK.api('/api/packs/made').then(function (r) {
      picks.querySelector('p').remove();
      r.items.forEach(function (it) {
        var l = el('label', 'pk-pick'), c = el('input');
        c.type = 'checkbox'; c.value = it.item; c.checked = it.item === item; c.onchange = stale;
        l.append(c, ' ' + it.label);
        picks.append(l);
      });
      madeNames = r.packs.map(function (p) { return p.name; });
    }, function (e) { picks.replaceChildren(el('p', 'err', e.error || 'The workspace items could not be read.')); });
    function chosen() { return [].slice.call(picks.querySelectorAll('input:checked')).map(function (c) { return c.value; }); }
    function stale() { save.disabled = true; out.replaceChildren(); err.hidden = true; }
    function ask(saveIt) {
      return DK.api('/api/packs/new', { method: 'POST', body: { name: name.value.trim(), from: chosen(), summary: summary.value,
        licence: licence.value, save: saveIt, force: saveIt && madeNames.indexOf(name.value.trim()) >= 0 } });
    }
    function show(r) {
      out.replaceChildren();
      out.append(list('Files (' + r.files.length + ')', r.files));
      if (r.took_out.length) out.append(list('Taken out', r.took_out, 'pk-took'));
      if (r.notes.length) out.append(list('To know', r.notes));
      if (r.leaks.length) out.append(list('Leak check: fix these in the workspace first', r.leaks, 'pk-bad'));
      if (r.problems.length) out.append(list('Pack check: fix these first', r.problems, 'pk-bad'));
      if (r.ok && !r.saved) out.append(el('p', 'pk-ok', 'The leak check and the pack check pass. Save pack writes it to packs/' + r.name + '/.'));
      if (r.ok && !r.saved && madeNames.indexOf(r.name) >= 0) out.append(el('p', 'sub', 'You already made a pack called ' + r.name + ': saving replaces its files and keeps its README and LICENSE.'));
    }
    checkB.onclick = function () {
      err.hidden = true; checkB.disabled = true; save.disabled = true;
      ask(false).then(function (r) {
        checkB.disabled = false; show(r); save.disabled = !r.ok;
      }, function (e) { checkB.disabled = false; err.textContent = e.error || 'The check could not run.'; err.hidden = false; });
    };
    save.onclick = function () {
      save.disabled = checkB.disabled = true;
      ask(true).then(function (r) {
        checkB.disabled = false;
        show(r);
        if (!r.saved) return;
        out.append(el('p', 'pk-ok', 'Saved to packs/' + r.name + '/' + (r.commit ? ' (commit ' + r.commit.slice(0, 12) + ')' : '') + '.'));
        var sh = el('button', 'btn pri', 'Share pack…'); sh.type = 'button';
        sh.onclick = function () { d.close(); sharePack(r.name); };
        row.replaceChildren(cancel, sh);
        sh.focus();
      }, function (e) { checkB.disabled = false; save.disabled = false; err.textContent = e.error || 'The pack could not be saved.'; err.hidden = false; });
    };
    name.focus();
  }

  // ---- Share pack ----
  function sharePack(packName, shared) {
    var d = dialog('Share ' + packName);
    var err = el('p', 'err'); err.hidden = true; err.setAttribute('role', 'alert');
    var out = el('div', 'pk-out'); out.setAttribute('role', 'status');
    var body = el('div');
    d.box.append(body, out, err);
    body.append(el('p', 'sub', 'Loading…'));
    DK.api('/api/packs/made').then(function (r) {
      body.replaceChildren();
      var p = r.packs.filter(function (x) { return x.name === packName; })[0] || {};
      shared = shared || p.shared;
      if (!r.can_share) {
        body.append(el('p', null, r.share_note.replace('<name>', packName)));
        var ok = el('button', 'btn', 'Close'); ok.type = 'button'; ok.onclick = d.close;
        var rr = el('div', 'row'); rr.append(ok); body.append(rr);
        ok.focus();
        return;
      }
      body.append(el('p', null, 'DocKitchen pushes the pack to a git repo you own, with the git login this computer ' +
        'already has, and tags the release. People who add it get your later tags as updates.'));
      var repo = textInput(shared ? shared.repo : '', 'git@github.com:you/dockitchen-' + packName + '.git');
      var tag = textInput('', 'The next minor version');
      var lst = el('input'); lst.type = 'checkbox';
      var pr = el('input'); pr.type = 'checkbox'; pr.disabled = true;
      var contact = textInput('', 'you@example.com or https://...');
      var contactField = field('Contact', contact, 'How people reach you: the index needs an email address or an https ' +
        'URL. Leave it empty to use the repo\'s issues page (a repo with an https address only).');
      contactField.style.display = 'none';
      lst.onchange = function () {
        pr.disabled = !lst.checked; if (!lst.checked) pr.checked = false;
        contactField.style.display = lst.checked ? '' : 'none';
      };
      var l1 = el('label', 'pk-pick'), l2 = el('label', 'pk-pick');
      l1.append(lst, ' Prepare its entry for the public index');
      l2.append(pr, ' and open the index pull request (needs gh, signed in)');
      body.append(field('Repo', repo, shared ? 'Last shared as ' + shared.tag + '.' : 'An empty repo is fine. Make it on your git host first.'),
        field('Tag', tag, 'Leave it empty for the next version.'), l1, contactField, l2);
      var row = el('div', 'row'), cancel = el('button', 'btn', 'Close'), go = el('button', 'btn pri', 'Share pack');
      cancel.type = go.type = 'button';
      row.append(cancel, go); body.append(row);
      cancel.onclick = d.close;
      go.onclick = function () {
        err.hidden = true; go.disabled = true; out.replaceChildren(el('p', 'sub', 'Sharing…'));
        DK.api('/api/packs/share', { method: 'POST', body: { name: packName, repo: repo.value.trim(), tag: tag.value.trim(),
          list: lst.checked, contact: lst.checked ? contact.value.trim() : '', pr: pr.checked } }).then(function (s) {
          go.disabled = false; out.replaceChildren();
          if (s.problems && s.problems.length) { out.append(list('Not shared: fix these first', s.problems, 'pk-bad')); return; }
          out.append(el('p', 'pk-ok', 'Shared ' + s.tag + ' to ' + s.repo + '.'));
          if (s.entry) {
            var pre = el('pre', 'pk-entry', s.entry);
            out.append(el('b', null, 'Index entry'), pre);
          }
          if (typeof s.pr === 'string' && /^https:\/\/\S+$/.test(s.pr)) {     // a link only to an https page
            var a = el('a', null, s.pr); a.href = s.pr; a.target = '_blank'; a.rel = 'noopener';
            var pp = el('p', null, 'Index pull request: '); pp.append(a); out.append(pp);
          }
          (s.notes || []).forEach(function (n) { out.append(el('p', 'sub', n)); });
          go.textContent = 'Share again';
        }, function (e) { go.disabled = false; out.replaceChildren(); err.textContent = e.error || 'The pack could not be shared.'; err.hidden = false; });
      };
      repo.focus();
    }, function (e) { body.replaceChildren(el('p', 'err', e.error || 'The packs could not be read.')); });
  }

  // ---- Settings: Packs you made, added to `grid` once there is one ----
  function panel(grid) {
    DK.api('/api/packs/made').then(function (r) {
      if (!r.packs.length || !document.contains(grid)) return;
      var p = el('section', 'panel pk-panel');
      p.append(el('h2', null, 'Packs you made'));
      r.packs.forEach(function (x) {
        var row = el('div', 'srow'), lab = el('div', 'lab', x.name), val = el('div', 'val');
        lab.append(el('small', null, x.shared ? 'Shared ' + x.shared.tag + ' to ' + x.shared.repo : 'Not shared yet'));
        val.append(el('span', null, x.summary));
        var b = el('button', 'btn sm', 'Share pack…'); b.type = 'button';
        b.setAttribute('aria-label', 'Share pack ' + x.name);
        b.onclick = function () { sharePack(x.name, x.shared); };
        val.append(b);
        row.append(lab, val);
        p.append(row);
      });
      grid.append(p);
    }, function () { /* no packs list: no section */ });
  }

  function button(item, label) {
    var b = el('button', 'btn sm pkbtn', 'Save as pack…'); b.type = 'button';
    b.setAttribute('aria-label', 'Save ' + label + ' as a pack');
    b.onclick = function (e) { e.preventDefault(); e.stopPropagation(); saveAsPack(item, label); };
    return b;
  }

  DK.packMake = { button: button, panel: panel, save: saveAsPack, share: sharePack };
})();
