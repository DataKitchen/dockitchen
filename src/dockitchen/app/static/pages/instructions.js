/* Instructions (Step 2.5, Task 6): the mockup's text, then the workspace's own `instructions` (when set) under
   "In this workspace" (Design call 16i). The workspace text arrives as plain blocks and is shown with textContent. */
(function () {
  'use strict';
  var el = DK.el;

  function link(href, text) { var a = el('a', null, text); a.href = href; return a; }
  function p() {
    var e = el('p');
    Array.prototype.forEach.call(arguments, function (x) { e.append(typeof x === 'string' ? document.createTextNode(x) : x); });
    return e;
  }
  function ul(items) { var u = el('ul'); items.forEach(function (t) { u.append(el('li', null, t)); }); return u; }

  function render(main) {
    var ph = el('div', 'ph'), h = el('div');
    h.append(el('h1', null, 'Instructions'), el('p', null, 'How to start, review and publish a document in this app.'));
    ph.append(h);
    var prose = el('div', 'prose');
    prose.append(
      el('h2', null, 'Getting started'),
      p('Every document starts from a template. Open ', link('/templates', 'Templates'), ', pick one, and fill in its inputs form. Save the brief only, or write the first draft right away.'),
      p(link('/documents', 'Documents'), ' lists every document in this workspace with its template, status, last step, word count and published page. The line under each title says what to do next. Click a title to open the document.'),
      el('h2', null, 'The document flow'),
      p('A document opens on the text of its current version. Close the text panel to see the flow: how the document was made, read left to right.'),
      ul(['Grey boxes are inputs: the brief, the writer persona, each step\'s instruction.',
          'Blue boxes are model calls. Open one to see the exact prompt that was sent.',
          'Green boxes are the document after a step. Dashed boxes have not run yet.']),
      p('Click a box to read it. Scroll or pinch to zoom, drag to pan, and press Fit to see everything. A link to a step opens the document at that step.'),
      el('h2', null, 'Editing and comments'),
      p('On the latest draft, click into the text to edit it, or press Comment beside a paragraph. Hand edits need no model call. When you have changes, the top bar shows Rebuild with the number of changes. Rebuild makes a new version and reruns the steps after it.'),
      el('h2', null, 'Reviews and picks'),
      p('A review sends the draft to several reviewers. Each one lists numbered points with a severity. A meta-reviewer then reads all the reviews and picks the points worth applying.'),
      p('Open the review box to see the points. Its picks start switched on. Switch any point on or off, then press Rebuild: the apply step uses exactly your list.'),
      p('To compare two directions, make a second version, for example a shorter cut. Each version has its own lane on the flow. Press Pick this version on the one you want; the other stays for reference.'),
      el('h2', null, 'Publishing'),
      p('Press Publish in the top bar, or open the Publish box at the end of the flow. Choose where to publish, then confirm. The published page and its address show on Documents. After you change a published document, its status reads "Changed since publish" until you publish again.'),
      el('h2', null, 'Jobs'),
      p('Model calls and publishing run as jobs in the background. The Jobs button in the top bar shows each job\'s progress, time left and a Cancel button. You can keep working while a job runs; the new step shows on the flow when it is done.')
    );
    main.append(ph, prose);
    var ticket = render.n = (render.n || 0) + 1;
    DK.api('/api/instructions').then(function (r) {
      if (ticket !== render.n || !r.workspace || !r.workspace.length) return;
      prose.append(el('h2', 'ws-instr', 'In this workspace'));
      var list = null;
      r.workspace.forEach(function (b) {
        if (b.kind === 'li') {
          if (!list) { list = el('ul'); prose.append(list); }
          list.append(el('li', null, b.text));
          return;
        }
        list = null;
        prose.append(b.kind === 'h' ? el('h3', null, b.text) : el('p', null, b.text));
      });
    }, function () { /* the generic text alone */ });
  }

  DK.page('instructions', {
    match: /^\/instructions\/?$/, tab: 'instructions',
    title: function () { return 'Instructions'; },
    render: render
  });
})();
