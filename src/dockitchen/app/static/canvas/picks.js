/* Review points the app can no longer change (Step 2.5, Task 10; D1c, 2026-12-22): their switches are greyed.

   A review's switches stay live while it waits for picks (data.json's `picks` box under "Waiting for your picks"),
   and while its apply step is the current version (the meta-reviewer's automatic apply after Write it, or the
   person's own list): Rebuild then reruns that apply from the review with exactly the switched-on points
   (app/api/actions.py `rebuild`). Once steps are built on the applied draft, rerunning the apply would drop them: the
   server answers 409 with the same words, and the switches here are disabled with a line that says why. */
(function () {
  'use strict';
  var cv = window.DKCanvas;
  if (!cv || document.documentElement.dataset.host !== 'app') return;
  var APPLIED = "The draft has changed since this review's points were applied, so its switches no longer rebuild it. Ask Claude to change them.";
  var D = null;
  var body = document.getElementById('ibody');
  if (!body) return;

  function waiting(meta) { return !!(D && D.status === 'Waiting for your picks' && D.picks === meta.id); }
  function current(meta) { return !!(D && meta.apply_step && meta.apply_step === D.current); }
  function grey() {
    var c = cv.current();
    if (!D || !c || !c.step) return;
    var meta = (D.nodes || []).filter(function (n) { return n.id === c.step + '-pick' && n.points; })[0];
    if (!meta || waiting(meta) || current(meta)) return;
    var ins = body.querySelectorAll('.swtoggle input');
    if (!ins.length) return;
    ins.forEach(function (i) { if (!i.disabled) { i.disabled = true; i.title = APPLIED; } });
    if (!body.querySelector('.dkapplied')) {
      var p = document.createElement('p'); p.className = 'dkapplied'; p.textContent = APPLIED;
      body.prepend(p);
    }
  }
  cv.on('data', function (d) { D = d; grey(); });
  cv.on('panel-open', grey);
  new MutationObserver(grey).observe(body, { childList: true, subtree: true });
})();
