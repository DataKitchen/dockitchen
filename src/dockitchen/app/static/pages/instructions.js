/* Instructions (0.2.1): a guide to DocKitchen in topics, then the workspace's own `instructions` (when set) under
   "In this workspace" (Design call 16i). A topic list on the left (a Topic select on phones) marks the section on
   screen (IntersectionObserver); `/instructions#<topic>` opens that section, also after a reload.

   All the guide's text is static and built with DK.el and text nodes: `rich()` turns **Button** into <b>, `cmd` into
   <code> and [text](href) into a link, never through innerHTML. The workspace text arrives as plain blocks and is
   shown with textContent. */
(function () {
  'use strict';
  var el = DK.el, SVG = 'http://www.w3.org/2000/svg';
  var REPO = 'https://github.com/DataKitchen/dockitchen';

  // ---------- small builders (static text only) ----------
  function rich(parent, text) {
    var re = /\*\*([^*]+)\*\*|`([^`]+)`|\[([^\]]+)\]\(([^)]+)\)/g, i = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > i) parent.append(document.createTextNode(text.slice(i, m.index)));
      if (m[1] != null) parent.append(el('b', null, m[1]));
      else if (m[2] != null) parent.append(el('code', null, m[2]));
      else {
        var a = el('a', null, m[3]);
        a.href = m[4];
        if (/^https:/.test(m[4])) { a.target = '_blank'; a.rel = 'noopener noreferrer'; }
        parent.append(a);
      }
      i = re.lastIndex;
    }
    if (i < text.length) parent.append(document.createTextNode(text.slice(i)));
    return parent;
  }
  function P(text) { return rich(el('p'), text); }
  function H3(text) { return el('h3', null, text); }
  function list(tag, items) { var u = el(tag); items.forEach(function (t) { u.append(rich(el('li'), t)); }); return u; }
  function UL(items) { return list('ul', items); }
  function OL(items) { return list('ol', items); }
  function PRE(lines, label) {
    var pre = el('pre', 'cmd'), code = el('code', null, lines.join('\n'));
    if (label) pre.setAttribute('aria-label', label);
    pre.append(code);
    return pre;
  }
  // a table whose first column heads each row; on phones each cell shows its column's name (data-col)
  function table(cls, caption, head, rows) {
    var t = el('table', cls), th = el('thead'), tr = el('tr'), tb = el('tbody');
    t.append(el('caption', 'sr', caption));
    head.forEach(function (h) { var c = h ? el('th', null, h) : el('th'); if (!h) c.append(el('span', 'sr', 'Topic')); c.scope = 'col'; tr.append(c); });
    th.append(tr);
    rows.forEach(function (r) {
      var row = el('tr');
      r.forEach(function (cell, i) {
        var c = rich(el(i ? 'td' : 'th'), cell);
        if (i) c.dataset.col = head[i]; else c.scope = 'row';
        row.append(c);
      });
      tb.append(row);
    });
    t.append(th, tb);
    var wrap = el('div', 'itable'); wrap.append(t);
    return wrap;
  }

  // ---------- diagrams: HTML boxes on a grid, arrows as inline SVG (theme colours from CSS) ----------
  function arrowSvg(kind) {
    var s = document.createElementNS(SVG, 'svg'), p = document.createElementNS(SVG, 'path');
    var d = { down: ['0 0 16 32', 'M8 2V29M3 24l5 5 5-5'], both: ['0 0 16 32', 'M8 3V29M3 8l5-5 5 5M3 24l5 5 5-5'],
              side: ['0 0 28 16', 'M2 8H26M7 3L2 8l5 5M21 3l5 5-5 5'] }[kind];
    s.setAttribute('viewBox', d[0]);
    s.setAttribute('aria-hidden', 'true');
    s.setAttribute('focusable', 'false');
    p.setAttribute('d', d[1]);
    s.append(p);
    return s;
  }
  function node(title, text, cls, col) {
    var n = el('div', 'node' + (cls ? ' ' + cls : ''));
    n.append(el('b', null, title));
    if (text) n.append(el('span', null, text));
    if (col) n.style.gridColumn = col;
    if (col === '1 / -1') n.classList.add('wide');
    return n;
  }
  function arrow(kind, label, col, cls) {          // cls 'aside': the label sits beside a narrow arrow, over the next columns
    var a = el('div', 'arr ' + kind + (cls ? ' ' + cls : ''));
    a.append(arrowSvg(kind));
    if (label) a.append(el('small', null, label));
    if (col) a.style.gridColumn = col;
    return a;
  }
  function diagram(id, name, cells, words) {
    var fig = el('figure', 'dfig'), g = el('div', 'dgm'), cap = el('p', 'dcap', words);
    g.id = id;
    g.setAttribute('role', 'img');
    g.setAttribute('aria-label', name);
    cap.id = id + '-text';
    g.setAttribute('aria-describedby', cap.id);
    cells.forEach(function (c) { g.append(c); });
    fig.append(g, cap);
    return fig;
  }

  // the Welcome screen again (Task 48d, static/pages/welcome.js); its "Don't show this again" box says whether it is off
  function welcomeAgain() {
    var a = el('a', 'welcome-again', 'Show the welcome again');
    a.href = '/instructions#new';
    a.setAttribute('role', 'button');
    a.addEventListener('click', function (e) { e.preventDefault(); if (DK.welcome) DK.welcome.open(); });
    var p = el('p');
    p.append(a);
    return p;
  }

  // About DocKitchen (Task 48f): the tagline is the Welcome screen's and pyproject's description; LIBS is every package in
  // pyproject's [project.dependencies] and its extras, each once (tests/app/test_instructions_page.py checks both)
  var TAGLINE = 'Repeatable content, made by your team with AI.';
  var LIBS = [
    ['Web server', '`fastapi`, `uvicorn`', 'The web app\'s pages and API, sign-in, and the HTTP server they run on.'],
    ['MCP', '`mcp`', 'The MCP endpoint that Claude Code and other AI tools call.'],
    ['Sign-in and tokens', '`authlib`, `PyJWT`, `bcrypt`, `cryptography`', 'OAuth for AI tools and Google sign-in, signed access tokens, password hashes, and sealing authenticator-app secrets.'],
    ['Database', '`sqlalchemy`, `psycopg2-binary`, `pixeltable-pgserver`', 'The server\'s tables, the PostgreSQL driver, and the embedded PostgreSQL itself.'],
    ['Files', '`pyyaml`', 'Workspace files, templates, personas and the server configuration.'],
    ['Processes', '`psutil`', 'Checks which worker and database processes are still alive.'],
    ['Images', '`pillow`', 'Makes the Library\'s thumbnails of each document\'s hero image.'],
    ['Models (optional)', '`anthropic`, `litellm`', 'The `anthropic` and `litellm` backends, installed as extras. The CLI backends need none.'],
    ['Keychain (optional)', '`keyring`', 'Reads a model key from the OS keychain, installed as an extra.']
  ];

  // ---------- the topics, in order ----------
  var MCP_URL = location.origin + '/mcp';       // this server's own MCP address
  var TOPICS = [
    { id: 'new', nav: 'New to DocKitchen', title: 'New to DocKitchen', build: function (s) {
      s.append(
        P('DocKitchen helps a team write documents with AI, one recorded step at a time. The model writes a draft. Reviewers comment on it. You pick the changes you want, and the model makes them. Every version is kept, so you can compare, go back or try another direction. When the document is ready, you publish it.'),
        H3('Two ways in'),
        P('Both work on this server\'s documents. A document you start in one, you can review in the other, and every step carries the name of whoever made it.'),
        table('cmp', 'The two ways in, compared', ['', 'The web app', 'Claude Code'], [
          ['What it is', 'This app, in your browser.', 'Claude Code, talking to this server through its MCP tools.'],
          ['Set up', 'Nothing. Sign in.', 'Add the server once, then sign in from the browser. See [Use it from Claude Code](#claude-code).'],
          ['What you do', 'Start documents, run reviews, pick changes, rebuild, branch, publish, edit voices and reviewers.', 'The same, in plain words. Claude asks before anything that costs model calls.'],
          ['Updates', 'Live: a new step shows as soon as it is made, by you or anyone else.', 'Claude shows each new step and its diff, and gives you a link to it here.'],
          ['For', 'Everyone.', 'People who like to work in chat.']
        ]),
        H3('How to start'),
        UL(['[Sign in](#sign-in), open [Documents](/documents) and press **New document**.',
            'Your admin looks after the server itself: its accounts, models, upgrades and backups.',
            'Starting from DocKitchen on a laptop? [Set it up for a team](' + REPO + '/blob/main/docs/how-to/set-it-up-for-a-team.md).']),
        welcomeAgain()
      );
    } },
    { id: 'sign-in', nav: 'Sign in', title: 'Sign in', build: function (s) {
      s.append(
        P('Every page and every tool call needs you signed in to this server. The sign-in page offers what your admin set up:'),
        UL(['**With Google**, when the server accepts your team\'s Google Workspace accounts. Your account is made the first time.',
            '**With a password**, when an admin made you an account or approved your request to join. To ask, use the request form on the sign-in page.']),
        P('An admin who signs in with a password also gives a code from an authenticator app. Anyone else can turn codes on in [Settings](/settings).'),
        P('Your session lasts across server restarts. A tool that cannot sign in through a browser uses a personal access token from the **Tokens** page instead.'),
        P('To sign out, press your name at the right of the top bar, then **Sign out**.')
      );
    } },
    { id: 'first-document', nav: 'A first document', title: 'A first document', build: function (s) {
      s.append(
        OL(['Press **New document** at the top right of [Documents](/documents). Write a working title and your notes on the left; the right side has three tabs.',
            '**Template** is required. Every document starts from one: it sets the reviewers, the voice, the shape and where it publishes. Pick it from the list, or press **Suggest from my notes** for two that fit (one model call). To look at a template first, open [Templates](/templates).',
            '**Think** and **Examples** are optional. The Think helpers, such as **Find angles**, make one model call each on your notes; an angle you pick goes into the notes. Examples show how other documents started: the prompt, the outline it became and what happened.',
            'Press **Draft it**. With **Include reviewers when I draft it** on (the default) the review round runs after the draft; the line beside it says how many model calls that is. The app asks once more before anything runs. To keep the notes and write nothing yet, press **Save notes, draft later**.',
            'The document opens, and its first draft runs as a job on the server. **Jobs** in the top bar shows its progress and the time left. You can keep working, or close the page. Open the document again any time from [Documents](/documents).']),
        H3('Notes, Canvas and Read'),
        P('A document has three views in its top bar. **Notes** is the title and notes the draft was written from, **Canvas** the flow and the latest text, and **Read** the document as one page.'),
        P('You can edit the notes after the draft: open **Notes**, or press **Edit notes** on the first box of the flow. They save when you leave a field, and nothing reruns. The draft is then out of date: the Notes tab carries a dot and the canvas says how many steps. **Redraft from these notes** shows the steps and model calls first, then runs them again; the old versions stay on the canvas. **Switch**, on the Notes view\'s template bar, moves the document to another template after showing what goes out of date.'),
        H3('Read a document'),
        P('A document opens on the text of its current version. Close the text panel to see the flow: how the document was made, read left to right.'),
        UL(['Grey boxes are inputs: the brief, the writer persona, each step\'s instruction.',
            'Blue boxes are model calls. Open one to see the exact prompt that was sent.',
            'Green boxes are the document after a step. Dashed boxes have not run yet.']),
        P('Click a box to read it. Scroll or pinch to zoom, drag to pan, and press **Fit** to see everything. The bar at the top shows the status and one button for what comes next, such as **Write the first draft** for a document that has only a brief.'),
        H3('Templates'),
        P('Templates are kept in the workspace\'s content repo, in git, and checked there with `dockitchen test`. This app shows them but does not edit a template\'s files. Two buttons add to templates: **Make this a rule** on a comment adds a must/never line to the document\'s template, and **Save as template…** makes a new one. Voices, reviewers and image styles can be edited in [Settings](/settings).')
      );
    } },
    { id: 'review', nav: 'Review and change', title: 'Review and change', build: function (s) {
      s.append(
        P('**Review this draft** sits at the top of every draft. It sends the draft to every reviewer on the panel. A meta-reviewer then reads all the reviews, picks the points worth applying and makes a new version from them. The bar says what it costs in model calls, and it asks first.'),
        P('Open the review box to see every point and the ones the meta-reviewer picked. After the meta-reviewer applies its picks, you can still switch points on or off and press Rebuild: the apply step reruns from the review with exactly your list. Once the draft has changed after that, ask Claude to change them.'),
        P('When the template\'s `review.meta.auto` is `false` (or the document\'s `auto_meta`), **Review this draft** still runs the meta-reviewer after the reviewers, so its picks start switched on; only applying them waits for **Rebuild**. Switch any point on or off, then press **Rebuild (N picks)** in the top bar. The rebuild applies exactly the points you left on.'),
        H3('Edits and comments'),
        P('On the latest draft, click into the text to edit it, or press **Comment** beside a paragraph. Hand edits need no model call. With changes waiting, the button reads **Rebuild (N changes)**. It asks "Rebuild with these changes?" first, then makes a new version and reruns the steps after it.'),
        P('A comment that should hold for every document made from the template can become a rule: press **Make this a rule** on the comment, then **Add rule**.'),
        P('A point from a reviewer that read the web, such as a fact checker, is never applied on its own. It is marked **Needs a person**: check it, then switch it on to apply it.'),
        H3('Changes in this step'),
        P('A draft made by a step has a tab of that name: what the step changed, paragraph by paragraph, and what caused each change when that is known, such as the comment or the review point. **‹** and **›** step through the changes.'),
        P('On the latest draft, **Revert paragraph** takes one change back and **Revert whole step** takes them all back. A revert is a new step with no model call, and **Undo** takes it back. A review point you revert stays out of the next Rebuild; a comment you revert is marked declined.'),
        H3('Versions'),
        P('To try another direction, hover a box on the flow, press ⋯ and choose **Branch from here…**. Give each version its own instruction, for example a shorter cut. The dialog shows the cost, and **Run the branch** starts it. Each version gets its own lane on the flow.'),
        P('Press **Pick this version** on the one you want. The others stay for reference.')
      );
    } },
    { id: 'publish', nav: 'Publish', title: 'Publish', build: function (s) {
      s.append(
        P('Press **Publish…** in the top bar, or open the Publish box at the end of the flow. Pick where the current version goes, add **Notes (optional)** and any settings, such as the slug. Press **Publish**, then **Yes, publish**. A destination with a preview, such as LinkedIn, shows the text as it will look.'),
        P('The server publishes it at once, as a job, and the result shows when it is done. A publish that stops shows in the box\'s history as "Did not publish", with the reason in plain words.'),
        P('On a team server, **Ask for a review…** in the top bar (or at the top of the Publish box) asks one person to read the post before it goes live. Until they accept it, or you cancel, nobody publishes it live. The reviewer finds it under **Waiting for you** on [Documents](/documents), can fix a typo first (**Fix a typo…**, a hand edit with their name on it), and answers **Accept**, **Accept and publish** or **Ask for changes**.'),
        P('A destination that runs a program, such as a social calendar or a Google Doc, uses `how: command`. It publishes like any other, and the server runs the program with the document. A password or token it needs is an environment variable on the server that starts with `PUBLISH_`; if it is not set, the publish says which one is missing.'),
        P('The published page and its address show on [Documents](/documents). After you change a published document, its status reads "Changed since publish" until you publish again.'),
        P('**Copy as Markdown**, one of the choices in the Publish box, puts the text on your clipboard and records nothing.')
      );
    } },
    { id: 'code-approval', nav: 'Code approval', title: 'Code approval', build: function (s) {
      s.append(
        P('A workspace can hold code: a Python step, a plugin, or a command that a destination runs. The server runs such code only after a person approves it. Installed packages and DocKitchen\'s own code never ask.'),
        P('When a job needs code that nobody approved on this server, the job does not run it. The app then asks in a dialog, "This document runs code from <source>", with each file and its first lines. Read them. **Run it** approves exactly what is shown and starts the job again. **Cancel** keeps it waiting.'),
        P('An approval follows the file\'s content. A copy of the same file does not ask again. A file that changed asks again.'),
        P('**Never approve code you do not recognise.** Approved code runs on the server with the server\'s access.')
      );
    } },
    { id: 'security', nav: 'Security and privacy', title: 'Security and privacy', build: function (s) {
      s.append(
        P('What DocKitchen sends, keeps and runs. Each point is a claim in [SECURITY.md](' + REPO + '/blob/main/SECURITY.md), and a test fails when one stops being true.'),
        H3('Where your content goes'),
        UL(['Only to the hosts the workspace and the server are set up for: your model provider, your git remotes, the org pack\'s repo, your destinations and your `notify:` URLs.',
            'No telemetry: no usage data, no crash reports, no update check.',
            'It writes only to the workspace, its cache, your config folder, a server\'s state folder, the temp folder and the keychain.']),
        H3('Keys'),
        UL(['Model keys are read from the environment, then the OS keychain, on the server.',
            'A key is never written to a workspace, a template or a document, and never shown in the app or a tool\'s answer.',
            'Steps never get a model key.']),
        H3('This server'),
        UL(['It serves over https, itself or behind a reverse proxy its admin names.',
            'Every page needs you signed in to this server, and every MCP call a token it issued.',
            'Another website cannot read the app or make your browser change anything in it.']),
        H3('Code'),
        UL(['Model output never runs: no text a model writes becomes a command or a setting.',
            'Code that comes with a workspace asks before it runs. See [Code approval](#code-approval).',
            'Approved code and plugins run with the server\'s full access, like any package installed on it. There is no sandbox, so approve only code whose author you trust.',
            'For the most caution, the admin can run DocKitchen in a container that sees only the workspace. `SECURITY.md` has the command.']),
        H3('Report a problem'),
        P('Use GitHub\'s private vulnerability reporting: on [DataKitchen/dockitchen](' + REPO + '), open the Security tab and choose "Report a vulnerability". Do not open a public issue. Include the server\'s version (at [/api/version](/api/version)), what you did and what happened.')
      );
    } },
    { id: 'claude-code', nav: 'Use it from Claude Code', title: 'Use it from Claude Code', build: function (s) {
      s.append(
        P('Claude Code works on this server\'s documents through its MCP tools. Add the server once:'),
        UL(['**With the plugin**, which also teaches Claude the DocKitchen rules (it asks before spending model calls, and never picks review points for you). Install it and restart Claude Code. In a Claude Code session, `/plugin install` asks for the server address: give it `' + location.origin + '`. From your shell:']),
        PRE(['claude plugin marketplace add DataKitchen/dockitchen', 'claude plugin install dockitchen@dockitchen --config server_url=' + location.origin], 'Plugin install commands'),
        P('To update the plugin later, then restart Claude Code:'),
        PRE(['claude plugin marketplace update dockitchen', 'claude plugin update dockitchen@dockitchen'], 'Plugin update commands'),
        UL(['**Without the plugin:** `claude mcp add --transport http dockitchen ' + MCP_URL + '`. Add `--scope project` to write it to the project\'s `.mcp.json`.']),
        P('The first time Claude calls a DocKitchen tool, your browser opens this server\'s sign-in page. Sign in and allow Claude Code. In Claude Code, `/mcp` shows whether DocKitchen is connected.'),
        H3('Commands'),
        UL(['`/dockitchen:new <template> <what the document is about>` starts a document from a template.',
            '`/dockitchen:review <doc> [step] [reviewers]` runs a review round on a document, on a step and with reviewers when you name them.',
            '`/dockitchen:open <doc>` prints the link to a document in the app.']),
        H3('Plain words'),
        P('Or just ask. For example:'),
        table('says', 'What you can say and what Claude does', ['You say', 'Claude does'], [
          ['"draft it"', 'Writes the first draft.'],
          ['"p1 is too slow"', 'Takes it as a comment on paragraph 1 and rewrites the paragraph.'],
          ['"apply engineer 2 and buyer 1"', 'Applies those two review points.'],
          ['"try a shorter version"', 'Makes a second version to compare.'],
          ['"go back to s004"', 'Makes step s004 current again (`pick_version`). Nothing is deleted.'],
          ['"publish it"', 'Publishes it live, after Claude says so (ask for a draft if you want one). The Publish box history shows it as by you via agent.'],
          ['"ask Bea to review it for the blog"', 'Asks Bea for a human review before it goes live (`request_review`). Claude cannot accept it: a person other than you does, in the web app.']
        ]),
        P('Claude shows each change as a diff, and asks before anything that costs many model calls or removes work. Each step it makes shows here at once, with your name on it.')
      );
    } },
    { id: 'mcp', nav: 'MCP tools', title: 'MCP tools', build: function (s) {
      var group = function (name, rows) {
        s.append(H3(name), table('tools', name + ' tools', ['Tool', 'What it does', 'Arguments'], rows));
      };
      s.append(
        P('This server serves the MCP at `' + MCP_URL + '` to any AI tool that speaks the Model Context Protocol over streamable HTTP: Claude Code, Claude Desktop, Codex CLI, Cursor, VS Code and Gemini CLI. The same documents show here in the app, and the app updates live.'),
        H3('Set it up'),
        UL(['**Claude Code:** see [Use it from Claude Code](#claude-code).',
            '**Claude Desktop:** it starts servers as commands, so use the `mcp-remote` bridge. Add this to `claude_desktop_config.json`, then restart Claude Desktop:']),
        PRE(['{', '  "mcpServers": {', '    "dockitchen": {', '      "command": "npx",', '      "args": ["-y", "mcp-remote", "' + MCP_URL + '"]', '    }', '  }', '}'], 'Claude Desktop entry'),
        table('mcpcfg', 'Where other tools keep the entry', ['Tool', 'File', 'Entry'], [
          ['Codex CLI', '`~/.codex/config.toml`', '`[mcp_servers.dockitchen]` with `url = "' + MCP_URL + '"`'],
          ['Cursor', '`.cursor/mcp.json`', 'under `mcpServers`: `"dockitchen": {"url": "' + MCP_URL + '"}`'],
          ['VS Code', '`.vscode/mcp.json`', 'under `servers`: `"dockitchen": {"type": "http", "url": "' + MCP_URL + '"}`'],
          ['Gemini CLI', '`~/.gemini/settings.json`', 'under `mcpServers`: `"dockitchen": {"httpUrl": "' + MCP_URL + '"}`']
        ]),
        P('The tool signs in through your browser the first time, or sends a personal access token from the **Tokens** page. A second server is added under its own name, such as `dockitchen-lab`, with its own address.')
      );
      group('Read', [
        ['`workspace`', 'The workspace: its root, documents folder, version and settings.', 'none'],
        ['`list_documents`', 'Every document: its template, main and current step, published targets, claim.', 'none'],
        ['`status`', 'A document\'s steps, which are stale, and which is current.', '`doc`'],
        ['`open_document`', 'A link to the whole document, rendered with its images. Show it to the person.', '`doc`, `step` (optional)'],
        ['`list_templates`', 'The templates a new document can start from.', 'none'],
        ['`show_template`', 'A template\'s inputs, steps and review panel.', '`template`'],
        ['`diff`', 'The change a step made, or the difference between two steps; `paragraphs` lists each change with its cause.', '`doc`, `a`, `b` (optional), `paragraphs` (optional)'],
        ['`review_points`', 'A review\'s numbered points: who made each, its severity and text, whether the meta-reviewer picked it, and whether a revert settled it.', '`doc`, `step`']
      ]);
      group('Write', [
        ['`new_document`', 'Start a document from a template, with its inputs.', '`doc`, `template`, `inputs` (optional)'],
        ['`draft`', 'Draft the whole document from an instruction. Starts a job.', '`doc`, `instruction`, `version`'],
        ['`run_step`', 'Run or re-run one step. Starts a job.', '`doc`, `step`, `no_review` (optional), `version`'],
        ['`review`', 'Have the review panel read the document. Starts a job.', '`doc`, `after` (optional), `reviewers` (optional), `version`'],
        ['`apply_points`', 'Apply the review points you chose, one per line. Starts a job.', '`doc`, `review_step`, `points`, `version`'],
        ['`edit`', 'Change one paragraph, from the version you read it at; a conflict is answered, not written. No model call. Starts a job.', '`doc`, `version`, `paragraph`, `text`, `on_conflict` (optional)'],
        ['`edit_many`', 'Change several paragraphs in one step and one job, each checked like `edit`; any conflict writes nothing and lists them all. No model call. Starts a job.', '`doc`, `version`, `edits`, `on_conflict` (optional)'],
        ['`rebuild`', 'Make the changes the open comments ask for, then resolve them. Starts a job.', '`doc`, `version`, `comments` (optional)']
      ]);
      s.append(P('A write on an existing document names the `version` you read (the `main` step `status` reports); see `docs/reference/mcp-tools.md`, Document versions.'));
      group('Images', [
        ['`image_upload`', 'Get a 10-minute, single-use link and the curl command that sends a picture on your machine to the server, so its bytes never pass through the model. No model call.', '`doc`'],
        ['`add_image`', 'Put in a picture you have: an `upload` id from `image_upload`, an https `url`, or base64 `data` (very small images only). No model call.', '`doc`, `target`, `alt`, `version`, then optional `caption`, `where`, `step`, `filename`; one of `upload`, `url` or `data`'],
        ['`make_image`', 'Have the document\'s image maker draw one, up to its `max_calls` model calls. Starts a job.', '`doc`, `target`, `description`, `version`, then optional `where`, `step`'],
        ['`remove_image`', 'Take a picture or a placeholder out. No model call; its file stays.', '`doc`, `target`, `step` (optional), `version`'],
        ['`revert`', 'Take back changes of the current version\'s step as one new step, no model call; Undo is a revert of the revert.', '`doc`, `step`, `paragraphs` or `all`, `version`']
      ]);
      group('Versions', [
        ['`branch`', 'Try versions from a step, each from its own instruction, then review or loop them and pick one.', '`doc`, `step`, `versions`, `then`, `pick`, `resume` (all optional), `yes`, `version`'],
        ['`loop`', 'Review and revise from a step until a condition holds, such as `ai_score<0.3`.', '`doc`, `step`, `until`, `max_rounds` (optional), `panel` (optional), `yes`, `version`'],
        ['`replay`', 'Re-run a step and everything after it.', '`doc`, `step`, `stale_only` (optional), `yes`, `version`'],
        ['`pick_version`', 'Make a step or a named version the current one.', '`doc`, `version`, `document_version`']
      ]);
      group('Publish', [
        ['`request_publish`', 'Publish a step to a destination, live unless its settings say `draft: true`; recorded as the agent\'s, for you, and a live one in the audit log. With `publish: agents_live: false` it makes a draft only, and is refused for `draft: false`, a destination that cannot hold a draft, or a post that is live. On this server it runs at once, as a job.', '`doc`, `version`, then optional `target`, `step`, `settings`'],
        ['`unpublish`', 'Take the document off a destination that can unpublish, a live post too; its file is kept. With `publish: agents_live: false`, only a draft an agent published. A job.', '`doc`, `target`, then optional `head`'],
        ['`request_review`', 'Ask a person (not you) to review the document before it goes live to a destination. Nobody publishes it live until they accept it in the web app or you cancel. At once.', '`doc`, `reviewer`, `to`, then optional `due`, `note`, `settings`'],
        ['`reviews_waiting`', 'The review requests waiting for you, and the ones you asked. At once.', 'none'],
        ['`review_cancel`', 'Cancel a review request you asked. At once.', '`doc`, `id`'],
        ['`review_move`', 'Ask someone else to do a review you asked for. At once.', '`doc`, `id`, `reviewer`'],
        ['`request_pack`', 'Ask for a pack (reviewers, voices, templates) to be added, updated or removed. Nothing changes until a person approves it on the Packs page (Settings, Packs). At once.', '`action` (add, update or remove), `pack`, then optional `ref`, `name`'],
      ]);
      group('Comments and claims', [
        ['`comment_add`', 'Comment on a document, or ask someone to act.', '`doc`, `body`, then optional `step`, `target`, `quote`, `request`, `assign`, `due`'],
        ['`comment_list`', 'List comments, open ones by default.', '`doc`, `all`, `resolved`, `assigned_to`, `requests` (all optional)'],
        ['`comment_reply`', 'Reply to a comment.', '`doc`, `id`, `body`'],
        ['`comment_resolve`', 'Mark a comment resolved; `outcome: declined` when the old text was kept.', '`doc`, `id`, `note` (optional), `outcome` (optional)'],
        ['`comment_reopen`', 'Try a resolved comment again with a hint; the next `rebuild` uses it.', '`doc`, `id`, `hint`'],
        ['`claim`', 'Tell others you are working on a document.', '`doc`, then optional `note`, `hours`, `force`'],
        ['`unclaim`', 'Remove a claim.', '`doc`, `force` (optional)'],
        ['`claims`', 'Every claim in the workspace.', 'none']
      ]);
      group('Jobs', [
        ['`job_status`', 'A job\'s status (queued, running, done, failed, cancelled or lost) and its last log lines.', '`job`'],
        ['`job_result`', 'A finished job\'s result: its step and path.', '`job`'],
        ['`job_cancel`', 'Stop a queued or running job. Only its requester or an admin may.', '`job`']
      ]);
      s.append(
        H3('Long steps run as jobs'),
        OL(['`draft`, `run_step`, `review`, `apply_points`, `edit`, `edit_many`, `rebuild`, `make_image` and `request_publish` start a job and answer at once with its id. The job also shows in **Jobs** here.',
            'Call `job_status` until it is no longer `queued` or `running`.',
            'Call `job_result` for the step it made.']),
        P('`branch`, `loop` and `replay` answer their plan and its model calls with `yes: false` and change nothing. They start a job only with `yes: true`, so the agent shows you the plan and asks first. One job runs on a document at a time.'),
        H3('Safety'),
        UL(['Arguments are data: a name cannot start with `-`, and free text goes through a file.',
            'The server never prints a model key or a notification URL.',
            'Every call needs a signed-in account.'])
      );
    } },
    { id: 'how-it-fits', nav: 'How it fits together', title: 'How it fits together', build: function (s) {
      var wide = '1 / -1';
      s.append(
        H3('The big picture'),
        diagram('dgm-big', 'Diagram: the big picture', [
          node('The web app', 'in your browser', null, '1'), node('Claude Code', 'through the MCP', null, '3'), node('Other AI tools', 'through the MCP', null, '5'),
          arrow('both', null, '1'), arrow('both', null, '3'), arrow('both', null, '5'),
          node('This server', 'signs you in and runs each step as a job', 'hub', wide),
          arrow('both', 'steps in, results recorded', wide),
          node('The engine', 'runs each step with the AI model, in the workspace kept in git', null, wide),
          arrow('down', 'publish', wide, 'aside'),
          node('Destinations', 'a site, a file or another tool', null, wide)
        ], 'In words: there are three ways in: the web app, Claude Code and other AI tools through the MCP. Each one sends requests to this server, which signs you in and runs each request as a job. The engine runs each step with the AI model and records the result in the workspace, kept in git, and live updates come back the same way. When a document is ready, it is published to its destinations.'),
        H3('Who does what'),
        diagram('dgm-who', 'Diagram: who does what', [
          node('You and your team', 'the web app and Claude Code, signed in to this server', null, wide),
          arrow('both', 'every step is recorded with the name of whoever made it', wide),
          node('This server', 'its own copy of the workspace; runs the jobs', null, wide),
          arrow('both', 'push and pull', '3', 'aside'),
          node('Maintainers', 'change templates in a clone of the content repo', null, '1'), arrow('side', null, '2'),
          node('Git', 'keeps the workspace and its history', 'hub', '3'), arrow('side', null, '4'),
          node('CI', 'optional: checks templates and documents', 'opt', '5')
        ], 'In words: you and your team use the web app and Claude Code, both signed in to this server, and every step is recorded with the name of whoever made it. The server keeps its own copy of the workspace and runs the jobs. It pushes to and pulls from one git remote. Maintainers change templates in their own clone of the content repo and push them there, and an optional CI job checks templates and documents on each push.')
      );
    } },
    { id: 'help', nav: 'Help', title: 'Help', build: function (s) {
      var dl = el('dl', 'faq');
      [['The page asks you to sign in', 'This browser has no session for this server, or it ended. Sign in again. If your account was disabled, ask your admin.'],
       ['A dialog says "This document runs code from …"', 'A job needs code nobody approved on this server, so it did not run it. See [Code approval](#code-approval).'],
       ['A job waits in the queue', 'The server is busy, your daily budget of model calls is reached (the job says when it resets), or the server is being upgraded. It starts on its own when it can.'],
       ['A message says "this workspace requires dockitchen …"', 'The workspace asks for a newer DocKitchen than this server runs. Ask your admin to upgrade the server.'],
       ['A document says "Saved with dockitchen X. Upgrade to edit."', 'A newer version saved it. It opens read only until the server is upgraded.'],
       ['A job failed', 'Open **Jobs**. The failed job says why. Fix the cause, then start it again.']
      ].forEach(function (q) { dl.append(el('dt', null, q[0]), rich(el('dd'), q[1])); });
      s.append(
        dl,
        H3('The full docs'),
        P('The full documentation is in the `docs/` folder of the repo, [github.com/DataKitchen/dockitchen](' + REPO + '):'),
        UL(['`docs/how-to/use-the-app.md`: this app, page by page.',
            '`docs/how-to/use-it-from-ai-tools.md`: Claude Code and other AI tools.',
            '`docs/reference/mcp-tools.md`: every MCP tool and its arguments.',
            '`docs/server/`: for admins: install, sign-in, people, upgrade, backup, models, publishing and notifications.',
            '`SECURITY.md`: what runs code, and how approval works.'])
      );
    } },
    { id: 'about', nav: 'About DocKitchen', title: 'About DocKitchen', build: function (s) {
      var wide = '1 / -1', ver = el('code', 'about-ver', '…'), run = el('p');
      run.append(document.createTextNode('This server runs version '), ver, document.createTextNode('.'));
      // The doc links name the release the server runs (`/blob/v0.5.3/...`); a development build (`.dev`) or no answer keeps `main`.
      function tagLinks(version) {
        if (!version || /\.dev/.test(version)) return;
        s.querySelectorAll('a[href^="' + REPO + '/blob/main/"], a[href^="' + REPO + '/tree/main/"]').forEach(function (a) {
          a.setAttribute('href', a.getAttribute('href').replace('/main/', '/v' + version + '/'));
        });
      }
      DK.api('/api/version').then(function (r) { if (r && r.version) { ver.textContent = r.version; tagLinks(r.version); } }, function () { ver.textContent = 'unknown'; });
      s.append(
        P(TAGLINE),
        run,
        H3('How it is built'),
        P('One server process does the work for everyone. Browsers and AI tools talk to it over HTTPS. It keeps its own records in a database and the documents in a git repo, and it calls one model backend.'),
        diagram('dgm-arch', 'Diagram: how DocKitchen is built', [
          node('The web app', 'in your browser', null, '1'), node('Claude Code', 'MCP over OAuth', null, '3'), node('Other AI tools', 'MCP over OAuth', null, '5'),
          arrow('both', null, '1'), arrow('both', null, '3'), arrow('both', null, '5'),
          node('The DocKitchen server', 'a FastAPI app: the web pages and API, the MCP endpoint at /mcp, sign-in, and the job executor', 'hub', wide),
          arrow('both', 'starts each step as a job worker process', wide),
          node('Job workers', 'run the engine: templates, steps, reviews and images', null, wide),
          arrow('both', null, '1'), arrow('both', null, '3'), arrow('both', null, '5'),
          node('Embedded PostgreSQL', 'accounts, sessions, jobs, audit log', null, '1'),
          node('The content git repo', 'documents, templates, personas', null, '3'),
          node('A model backend', 'Claude or another provider', null, '5'),
          arrow('down', 'publish', wide, 'aside'),
          node('Destinations', 'a website repo, a file, a webhook or a command', 'opt', wide)
        ], 'In words: the web app in your browser, Claude Code and other AI tools all talk to one DocKitchen server. The web app uses its pages and API; the AI tools use its MCP endpoint at /mcp, signed in with OAuth. The server is a FastAPI app that signs people in and queues each request as a job. Its job executor starts each step as a separate worker process. The server keeps accounts, sessions, jobs and the audit log in an embedded PostgreSQL that listens only on a local socket. The workers read and write the documents, templates and personas, kept as Markdown and YAML in the content git repo, and the server commits each step and can push it. The workers call the one model backend the server is set up for. A finished document is published to its destinations.'),
        table('about', 'The parts and where they live', ['Part', 'What it is'], [
          ['Web app', 'Plain JavaScript pages served by the server. No build step and no framework.'],
          ['MCP endpoint', 'The same tools the web app uses, at `/mcp`, over streamable HTTP. Each AI tool signs in with OAuth.'],
          ['Job executor', 'Runs queued jobs up to the server\'s limits, one at a time per document. Workers are separate processes, so a restart leaves them running.'],
          ['Database', 'An embedded PostgreSQL in the state folder, from `pixeltable-pgserver`. An admin can point `database_url` at their own PostgreSQL instead.'],
          ['Content repo', 'A git clone. Every step is a commit, with the name of whoever asked for it. With `git: {sync: auto}` the server pushes each one.'],
          ['Model backends', '`claude-cli` (the default, a Claude subscription), `codex-cli`, `anthropic` (the Anthropic API) or `litellm` (other providers). One per server.']
        ]),
        H3('Install requirements'),
        P('For an admin setting up a server:'),
        UL(['Linux with systemd, or macOS with launchd.',
            'Python 3.11 or newer. `uv` installs the package, and Python with it when the host has none.',
            'git, and read and write access to the content repo from the server\'s account, usually a deploy key.',
            'No database to install: PostgreSQL comes embedded and keeps its data in the instance\'s state folder. Leave disk for that folder, its backups and the workspace clone.',
            'A credential for the model backend, in the server\'s env file. The default, `claude-cli`, also needs Claude Code 2.1.0 or newer on the server account\'s `PATH`.',
            'Optional: a Google OAuth client, for sign-in with Google accounts. Without it, people sign in with a password.',
            'nginx, or another reverse proxy, with a TLS certificate in front. The server listens on one port (8765 unless set) and streams, so the proxy must not buffer.',
            'Optional: the AWS CLI, when backups go to S3.']),
        P('The steps are in [docs/server/install.md](' + REPO + '/blob/main/docs/server/install.md).'),
        H3('Source and docs'),
        UL(['The code: [github.com/DataKitchen/dockitchen](' + REPO + ').',
            'Report a problem: [open an issue](' + REPO + '/issues).',
            'The docs: [the docs folder](' + REPO + '/tree/main/docs), for people, AI tools and admins.',
            'What changed in each release: [CHANGELOG.md](' + REPO + '/blob/main/CHANGELOG.md).',
            'The license: Apache-2.0, in [LICENSE](' + REPO + '/blob/main/LICENSE) and [NOTICE](' + REPO + '/blob/main/NOTICE).',
            'Every package it runs with, and its license: [THIRD_PARTY_NOTICES.md](' + REPO + '/blob/main/THIRD_PARTY_NOTICES.md).']),
        H3('Libraries used'),
        P('The packages DocKitchen depends on directly, and what it uses each one for. Markdown rendering and git need no library: the Markdown converter is its own, and git runs as the `git` command.'),
        table('libs', 'The libraries DocKitchen uses', ['Area', 'Packages', 'What for'], LIBS)
      );
    } }
  ];
  var WS = { id: 'workspace', nav: 'In this workspace', title: 'In this workspace' };

  // ---------- page state: one guide on screen at a time ----------
  var S = null;               // {topics, sections, links, select, io, bottom, pinned, off}
  var shown = null;           // the URL the page last showed
  var pending = null;         // {href, y}: set by leave, read by a re-draw in the same route() call

  function mark(id) {
    if (!S) return;
    S.links.forEach(function (a) {
      if (a.dataset.topic === id) a.setAttribute('aria-current', 'location'); else a.removeAttribute('aria-current');
    });
    if (S.select.value !== id) S.select.value = id;
    S.current = id;
  }
  function atBottom() {
    return window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
  }
  function line() { return S.phone() ? 130 : 90; }
  function recompute() {
    if (!S || !S.sections.length) return;
    if (S.pinned) { mark(S.pinned); return; }
    var pick = S.sections[0];
    if (atBottom() && window.scrollY > 0) pick = S.sections[S.sections.length - 1];
    else S.sections.forEach(function (sec) { if (sec.getBoundingClientRect().top - line() <= 0) pick = sec; });
    mark(pick.id);
  }
  function jump(id, focus) {
    var sec = document.getElementById(id);
    if (!S || !sec || S.sections.indexOf(sec) < 0) return false;
    sec.scrollIntoView({ block: 'start' });
    if (location.hash !== '#' + id) history.replaceState(history.state, '', '#' + id);
    shown = location.href;
    S.pinned = id;            // the section asked for stays marked until the reader scrolls on their own
    mark(id);
    if (focus) { var h = sec.querySelector('h2'); if (h) h.focus({ preventScroll: true }); }
    return true;
  }
  function observe(sec) {
    if (S.io) S.io.observe(sec);
  }
  function addTopic(t) {
    var li = el('li'), a = el('a', null, t.nav);
    a.href = '#' + t.id;
    a.dataset.topic = t.id;
    li.append(a);
    S.toc.append(li);
    S.links.push(a);
    var o = el('option', null, t.nav);
    o.value = t.id;
    S.select.append(o);
  }
  function section(t) {
    var sec = el('section', 'itopic-s'), h = el('h2', null, t.title);
    sec.id = t.id;
    h.tabIndex = -1;
    sec.setAttribute('aria-labelledby', t.id + '-h');
    h.id = t.id + '-h';
    sec.append(h);
    return sec;
  }

  function leave() {
    if (!S) return;
    pending = { href: shown, y: window.scrollY };
    Promise.resolve().then(function () { pending = null; });
    if (S.io) S.io.disconnect();
    if (S.bottom) S.bottom.disconnect();
    S.off();
    S = null;
  }

  function render(main) {
    var redraw = pending && pending.href === location.href ? pending.y : null;
    pending = null;
    var ph = el('div', 'ph'), h = el('div');
    h.append(el('h1', null, 'Instructions'), el('p', null, 'What DocKitchen is, how to sign in, and how to write, review and publish a document.'));
    ph.append(h);

    var layout = el('div', 'ilayout'), nav = el('nav', 'itoc'), toc = el('ol');
    nav.setAttribute('aria-label', 'Topics');
    nav.append(toc);
    var pick = el('label', 'itopic'), select = el('select');
    select.id = 'itopic-select';
    pick.append(el('span', null, 'Topic'), select);
    var guide = el('div', 'iguide');
    layout.append(nav, el('div', 'imain'));
    layout.lastChild.append(pick, guide);
    main.append(ph, layout);

    var ctx = {};
    var phoneQuery = window.matchMedia('(max-width: 760px)');
    S = { toc: toc, links: [], select: select, sections: [], io: null, bottom: null, pinned: null, current: null,
          phone: function () { return phoneQuery.matches; }, off: function () {} };
    TOPICS.forEach(function (t) {
      addTopic(t);
      var sec = section(t);
      t.build(sec, ctx);
      guide.append(sec);
      S.sections.push(sec);
    });
    var end = el('div', 'iend');
    end.setAttribute('aria-hidden', 'true');
    guide.append(end);

    // the section on screen: sections crossing a band under the top bar, and the end of the page
    if (window.IntersectionObserver) {
      S.io = new IntersectionObserver(recompute, { rootMargin: '-' + line() + 'px 0px -60% 0px', threshold: [0, 1] });
      S.sections.forEach(observe);
      S.bottom = new IntersectionObserver(recompute, { threshold: [0, 1] });
      S.bottom.observe(end);
    }
    var unpin = function () { if (S && S.pinned) { S.pinned = null; recompute(); } };
    var onKey = function (e) { if (e.key !== 'Tab' && e.key !== 'Shift') unpin(); };
    window.addEventListener('wheel', unpin, { passive: true });
    window.addEventListener('touchmove', unpin, { passive: true });
    window.addEventListener('keydown', onKey);
    var state = S;
    S.off = function () {
      window.removeEventListener('wheel', unpin);
      window.removeEventListener('touchmove', unpin);
      window.removeEventListener('keydown', onKey);
      state.pinned = null;
    };

    // in-page links (the topic list and links in the text) move within the page; the router never sees them
    layout.addEventListener('click', function (e) {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      var a = e.target.closest && e.target.closest('a[href^="#"]');
      if (!a) return;
      e.preventDefault();
      jump(a.getAttribute('href').slice(1), true);
    });
    select.addEventListener('change', function () { jump(select.value, true); });

    // where to start: the same place on a re-draw, the section the hash names, else the top
    var want = location.hash.slice(1);
    try { want = decodeURIComponent(want); } catch (e) { /* as it is */ }
    shown = location.href;
    mark(S.sections[0].id);
    requestAnimationFrame(function () {
      if (S !== state) return;
      if (redraw !== null) { window.scrollTo(0, redraw); recompute(); }
      else if (want) jump(want, false);
    });

    var ticket = render.n = (render.n || 0) + 1;
    DK.api('/api/instructions').then(function (r) {
      if (ticket !== render.n || S !== state || !r.workspace || !r.workspace.length) return;
      var sec = section(WS), listEl = null;
      sec.querySelector('h2').classList.add('ws-instr');
      r.workspace.forEach(function (b) {
        if (b.kind === 'li') {
          if (!listEl) { listEl = el('ul'); sec.append(listEl); }
          listEl.append(el('li', null, b.text));
          return;
        }
        listEl = null;
        sec.append(b.kind === 'h' ? el('h3', null, b.text) : el('p', null, b.text));
      });
      guide.insertBefore(sec, end);
      S.sections.push(sec);
      addTopic(WS);
      observe(sec);
      if (want === WS.id && redraw === null) requestAnimationFrame(function () { if (S === state) jump(WS.id, false); });
      else if (S.current) mark(S.current);
    }, function () { /* the guide alone */ });
  }

  DK.page('instructions', {
    match: /^\/instructions\/?$/, tab: 'instructions',
    title: function () { return 'Instructions'; },
    render: render,
    leave: leave
  });
})();
