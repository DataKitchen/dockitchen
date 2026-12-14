/* "Make this a rule" on each open comment in the canvas's text panel (Step 2.5, Task 13). The button is the canvas's
   own comment-action hook; the dialog lives in the app page (DK.reuse.ruleDialog, static/pages/reuse.js). The hook
   draws the button on every comment, so a resolved comment's button is hidden here, as the canvas's own rule button
   is (a resolved comment is `done` in DKCanvas.comments()). */
(function () {
  'use strict';
  var P = null;
  try { if (window.parent !== window && window.parent.DK && window.parent.DK.reuse) P = window.parent.DK; } catch (e) { P = null; }
  var cv = window.DKCanvas;
  if (!P || !cv || !cv.commentActions) return;
  var LABEL = 'Make this a rule';
  function resolved(c) { return c && (c.status === 'done' || c.status === 'resolved' || (c.host && c.host.status === 'resolved')); }
  function tidy(btn) {
    if (btn.dataset.ruleChecked) return;
    var note = btn.parentNode && btn.parentNode.nextElementSibling;
    if (!note) return;
    var text = note.textContent, same = cv.comments().filter(function (c) { return c.text === text; });
    btn.dataset.ruleChecked = '1';
    if (same.length && same.every(resolved)) btn.hidden = true;
  }
  function sweep(root) {
    [].forEach.call(root.querySelectorAll ? root.querySelectorAll('button') : [], function (b) { if (b.textContent === LABEL) tidy(b); });
  }
  new MutationObserver(function (list) {
    list.forEach(function (m) { [].forEach.call(m.addedNodes, function (n) { if (n.nodeType === 1) { if (n.tagName === 'BUTTON' && n.textContent === LABEL) tidy(n); else sweep(n); } }); });
  }).observe(document.documentElement, { childList: true, subtree: true });
  cv.commentActions.add({
    label: LABEL,
    run: function (comment) { if (!resolved(comment)) P.reuse.ruleDialog(comment); }
  });
})();
