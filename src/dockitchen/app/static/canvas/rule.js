/* "Make this a rule" on each comment in the canvas's text panel (Step 2.5, Task 13). The button is the canvas's own
   comment-action hook (it runs commentActions for open comments only); the dialog lives in the app page
   (DK.reuse.ruleDialog, static/pages/reuse.js). A resolved comment that still reaches `run` is refused with a line. */
(function () {
  'use strict';
  var P = null;
  try { if (window.parent !== window && window.parent.DK && window.parent.DK.reuse) P = window.parent.DK; } catch (e) { P = null; }
  var cv = window.DKCanvas;
  if (!P || !cv || !cv.commentActions) return;
  function resolved(c) { return c && (c.status === 'done' || c.status === 'resolved' || (c.host && c.host.status === 'resolved')); }
  cv.commentActions.add({
    label: 'Make this a rule',
    run: function (comment) {
      if (resolved(comment)) P.reuse.note("Can't make a rule", 'This comment is resolved.');
      else P.reuse.ruleDialog(comment);
    }
  });
})();
