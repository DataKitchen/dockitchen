/* The canvas's host in the app (Step 2.5, Task 4). The server serves flow_canvas.html with <html data-host="app"> and
   this file at its </head>; it runs (deferred) after the canvas's own script has defined window.DKCanvas and before the
   canvas starts (DOMContentLoaded). It sets window.__DK_HOST__ to the bridge the app's document page made for this
   frame (parent.DK.canvasHost(window)), and keeps the frame's theme the app's. Opened outside the app, it leaves the
   host unset and the canvas shows the document read only. */
(function () {
  'use strict';
  var P = null;
  try { if (window.parent !== window && window.parent.DK && window.parent.DK.canvasHost) P = window.parent.DK; } catch (e) { P = null; }
  if (!P) return;
  var host = P.canvasHost(window);
  if (!host) return;
  function theme(t) {
    if (t === 'light' || t === 'dark') document.documentElement.dataset.theme = t;
    else delete document.documentElement.dataset.theme;
  }
  theme(host.theme);
  if (host.onTheme) host.onTheme(theme);
  window.__DK_HOST__ = host;
})();
