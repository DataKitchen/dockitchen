/* "Make this a rule" on each comment in the canvas's text panel (Step 2.5, Task 13). The button is the canvas's own
   comment-action hook; the dialog lives in the app page (DK.reuse.ruleDialog, static/pages/reuse.js). */
(function () {
  'use strict';
  var P = null;
  try { if (window.parent !== window && window.parent.DK && window.parent.DK.reuse) P = window.parent.DK; } catch (e) { P = null; }
  if (!P || !window.DKCanvas || !window.DKCanvas.commentActions) return;
  window.DKCanvas.commentActions.add({
    label: 'Make this a rule',
    run: function (comment) { P.reuse.ruleDialog(comment); }
  });
})();
