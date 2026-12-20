/* Re-use (Step 2.5, Task 13): the document menu's "Make another like this" and "Save as template…", and the rule
   dialog the canvas's comment button ("Make this a rule", static/canvas/rule.js) opens.

   "Make another like this" opens /templates/<template>?like=<doc>: the Templates page's form, filled from the
   document's inputs, whose Start runs `again <doc> <new>` (POST /api/docs/<doc>/again).
   DK.reuse.ruleDialog(comment) is called from the canvas frame with the CLI comment object.
   No workspace text goes through innerHTML: DK.el and textContent only. */
(function () {
  'use strict';
  var DK = window.DK, el = DK.el;
  function enc(s) { return encodeURIComponent(s); }
  function info(doc) { return DK.api('/api/docs/' + enc(doc) + '/reuse'); }

  // ---- the dialog (the mockup's confirm box) ----
  function dialog(title, intro, content, goLabel, onGo) {
    var opener = document.activeElement;
    var scrim = el('div', 'ac-dlg'), box = el('div', 'cfbox'), h = el('h2', null, title);
    h.id = 'dlg-t';
    scrim.setAttribute('role', 'dialog');
    scrim.setAttribute('aria-modal', 'true');
    scrim.setAttribute('aria-labelledby', 'dlg-t');
    var err = el('p', 'err');
    err.hidden = true;
    err.setAttribute('role', 'alert');
    var row = el('div', 'row'), no = el('button', 'btn', goLabel ? 'Cancel' : 'Close'), go = null;
    no.type = 'button';
    row.append(no);
    box.append(h);
    if (intro) box.append(el('p', null, intro));
    content.forEach(function (c) { box.append(c); });
    box.append(err);
    function close() {
      document.removeEventListener('keydown', key, true);
      scrim.remove();
      if (opener && opener.focus && document.contains(opener)) opener.focus();
    }
    function key(e) {
      if (e.key === 'Escape') { e.stopPropagation(); close(); return; }
      if (e.key === 'Tab') {       // keep the focus inside the box
        var f = [].slice.call(box.querySelectorAll('input,textarea,button:not(:disabled)')).filter(function (x) { return x.offsetParent; });
        if (!f.length) return;
        var i = f.indexOf(document.activeElement);
        if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
      }
    }
    no.onclick = close;
    scrim.addEventListener('mousedown', function (e) { if (e.target === scrim) close(); });
    if (goLabel) {
      go = el('button', 'btn pri', goLabel);
      go.type = 'button';
      go.onclick = function () {
        err.hidden = true;
        go.disabled = true;
        Promise.resolve(onGo()).then(function (r) { if (r !== false) close(); else go.disabled = false; }, function (e) {
          go.disabled = false;
          err.textContent = (e && (e.error || e.message)) || 'It did not work. Try again.';
          err.hidden = false;
        });
      };
      row.append(go);
    }
    box.append(row);
    scrim.append(box);
    document.body.append(scrim);
    document.addEventListener('keydown', key, true);
    var first = box.querySelector('input:not([type=checkbox]),textarea') || go || no;
    first.focus();
    return { close: close, go: go };
  }

  function note(title, text) { dialog(title, text, [], null, null); }

  // ---- Make another like this ----
  DK.docMenu.add({
    label: 'Make another like this', order: 20, sub: 'Same template, new inputs',
    run: function (doc) {
      info(doc).then(function (r) {
        if (!r.template) { note("Can't make another like this", doc + ' has no template. Attach one with Attach a template on its Notes view, then try again.'); return; }
        DK.go('/templates/' + enc(r.template) + '?like=' + enc(doc));
      }, function (e) { note("Can't make another like this", e.error || 'The document could not be read.'); });
    }
  });

  // ---- Save as template… ----
  function saveAsTemplate(doc) {
    info(doc).then(function (r) {
      var name = el('input'), pickable = r.inputs.filter(function (i) { return i.in_seed; }), boxes = [];
      name.type = 'text';
      name.value = doc.replace(/[^a-z0-9-]/g, '-').slice(0, 40);
      name.autocomplete = 'off';
      name.spellcheck = false;
      name.setAttribute('aria-label', 'Template name');
      var nl = el('label', 'field'), ns = el('span', null, 'Template name');
      nl.append(ns, name, el('small', null, 'Lowercase letters, digits and dashes.'));
      var list = el('ul', 'pick'), content = [nl];
      pickable.forEach(function (i) {
        var li = el('li'), lb = el('label'), cb = el('input');
        cb.type = 'checkbox';
        cb.checked = true;
        cb.value = i.key;
        lb.append(cb, el('span', null, i.label), el('span', 'q', i.text));
        li.append(lb);
        list.append(li);
        boxes.push({ box: cb, row: i });
      });
      if (pickable.length) {
        var gl = el('p', null, 'These texts from the inputs change from one document to the next. Each checked one becomes a field in the new template.');
        content.push(gl, list);
      } else content.push(el('p', null, 'None of this document\'s input texts appear in its brief, so the template keeps the brief as written.'));
      var d = dialog('Save as template', 'A new template from this document: its brief, shape, steps and reviewers.', content, 'Save template', function () {
        var tpl = name.value.trim();
        if (!tpl) { name.focus(); throw { error: 'Name the template.' }; }
        var inputs = {};
        boxes.forEach(function (b) { if (b.box.checked) inputs[b.row.key] = b.row.text; });
        return DK.api('/api/docs/' + enc(doc) + '/save-template', { method: 'POST', body: { template: tpl, inputs: inputs } })
          .then(function (out) { DK.emit('templates', {}); DK.go('/templates/' + enc(out.template || tpl)); });
      });
      return d;
    }, function (e) { note("Can't save as a template", e.error || 'The document could not be read.'); });
  }
  DK.docMenu.add({ label: 'Save as template…', order: 30, sub: 'A new template from this document', run: saveAsTemplate });

  // ---- Make this a rule (from the canvas's comment) ----
  function ruleDialog(comment) {
    var m = /^\/docs\/([^/]+)/.exec(location.pathname), doc = m ? decodeURIComponent(m[1]) : null;
    if (!doc) return;
    var body = comment && typeof comment.body === 'string' ? comment.body : (comment && comment.text) || '';
    info(doc).then(function (r) {
      if (!r.template) { note("Can't make a rule", doc + ' has no template, so there is nowhere to put the rule.'); return; }
      var ta = el('textarea'), lb = el('label', 'field');
      ta.value = body;
      ta.name = 'rule';
      ta.setAttribute('aria-label', 'The rule');
      lb.append(el('span', null, 'The rule'), ta, el('small', null, 'Edit it so it reads as an instruction: what to always or never do.'));
      var who = el('p', null);
      who.append('It goes into the rules of the template ', el('strong', null, r.template_label || r.template), '. New documents made from it follow it.');
      dialog('Make this a rule', null, [who, lb], 'Add rule', function () {
        if (!ta.value.trim()) { ta.focus(); throw { error: 'The rule is empty.' }; }
        return DK.api('/api/docs/' + enc(doc) + '/rule', { method: 'POST', body: { text: ta.value } })
          .then(function (out) { DK.emit('templates', {}); note('Rule added', 'Added to ' + (r.template_label || r.template) + (out.version ? ' (now version ' + out.version + ')' : '') + '.'); });
      });
    }, function (e) { note("Can't make a rule", e.error || 'The document could not be read.'); });
  }
  DK.reuse = { note: note, ruleDialog: ruleDialog, saveAsTemplate: saveAsTemplate };
})();
