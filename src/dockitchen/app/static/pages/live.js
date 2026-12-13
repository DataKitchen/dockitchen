/* Live updates (Step 2.5, Task 11; Design call 6): the server's watcher sends `doc`, `docs`, `templates`, `settings`
   and `site` when the workspace folder changes (a CLI command, a pull, a job's worker). A page that subscribed to its
   events while it rendered (DK.on) or set `live: false` handles them itself; any other page on screen is drawn again
   (DK.rerender: no navigation) when one of its events arrives. Nothing else is shown: no toast, no banner.

   A page's events: `spec.events` when it names them, else EVENTS[name], else every workspace event. Events that
   arrive close together draw the page once. */
(function () {
  'use strict';
  var TYPES = ['doc', 'docs', 'templates', 'settings', 'site'];
  var EVENTS = { documents: ['docs', 'doc'], templates: ['templates'], settings: ['settings'], instructions: ['settings'] };
  var WAIT = 150;         // ms: a burst of events draws once
  var timer = null;

  function eventsOf(spec) {
    return spec.events || EVENTS[spec.name] || ['doc', 'docs', 'templates', 'settings'];
  }
  function handles(cur, type) {
    return !!cur && cur.spec.live !== false && !cur.subscribed && eventsOf(cur.spec).indexOf(type) >= 0;
  }
  function onEvent(type) {
    if (!handles(DK.current(), type) || timer) return;
    timer = setTimeout(function () {
      timer = null;
      var cur = DK.current();
      if (cur && cur.spec.live !== false && !cur.subscribed) DK.rerender();
    }, WAIT);
  }

  TYPES.forEach(function (type) { DK.on(type, function () { onEvent(type); }); });
})();
