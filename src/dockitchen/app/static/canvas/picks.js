/* Review points already applied (Step 2.5, Task 10): their switches are greyed in the app.

   No CLI command rewrites an apply step's list of points, so the app cannot rerun an applied review's apply step with
   a person's own picks, and it never adds a second apply-review on top (the server answers 409 with the same words).
   The switches of a review's points stay live only while that review waits for picks (data.json's `picks` box under
   "Waiting for your picks"); on any other review they are disabled with a line that says why. */
(function () {
  'use strict';
  var cv = window.DKCanvas;
  if (!cv || document.documentElement.dataset.host !== 'app') return;
  var APPLIED = "This review's picks are already applied; ask Claude to change them.";
  var D = null;
  var body = document.getElementById('ibody');
  if (!body) return;

  function waiting(meta) { return !!(D && D.status === 'Waiting for your picks' && D.picks === meta.id); }
  function grey() {
    var c = cv.current();
    if (!D || !c || !c.step) return;
    var meta = (D.nodes || []).filter(function (n) { return n.id === c.step + '-pick' && n.points; })[0];
    if (!meta || waiting(meta)) return;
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
