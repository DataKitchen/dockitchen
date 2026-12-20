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

  // ---------- the topics, in order ----------
  var TOPICS = [
    { id: 'new', nav: 'New to DocKitchen', title: 'New to DocKitchen', build: function (s) {
      s.append(
        P('DocKitchen helps a team write documents with AI, one recorded step at a time. The model writes a draft. Reviewers comment on it. You pick the changes you want, and the model makes them. Every version is kept, so you can compare, go back or try another direction. When the document is ready, you publish it.'),
        H3('Three ways in'),
        P('All three work on the same workspace: a folder of documents kept in git. A document you start in one way, you can review in another.'),
        table('cmp', 'The three ways in, compared', ['', 'The installed app', 'Claude Code', 'The web version'], [
          ['What it is', 'This app. `dockitchen serve --single-user` runs it on your computer; you open it in your browser.', 'The DocKitchen plugin for Claude Code, at the command line.', 'The shared canvases and the Library on claude.ai.'],
          ['Set up', 'Install once.', 'Install the command and the plugin.', 'Nothing. Open a shared link.'],
          ['What you do', 'Everything: start from templates, run reviews, pick changes, rebuild, branch, publish, change settings.', 'Everything the app does. Ask in plain words or use the commands.', 'Read, comment and ask Claude for changes.'],
          ['Updates', 'Live: a new step shows as soon as it is made.', 'Claude shows each new step and its diff.', 'When the page is republished.'],
          ['For', 'People who make and publish documents.', 'People who like to work in chat or a terminal.', 'Reviewers and people following along.']
        ]),
        P('The installed app and the web version are different things. The app runs on your computer, works on your own copy of the workspace and can do everything. The web version is a set of pages on claude.ai that someone published from a workspace. There you read and comment, and Claude makes the changes.'),
        H3('How to start'),
        UL(['**To review:** open the Library link a writer shared with you. You need nothing else.',
            '**To write and publish:** [install DocKitchen](#install), then [start the app](#start).'])
      );
    } },
    { id: 'install', nav: 'Install', title: 'Install', build: function (s, ctx) {
      var pre = PRE([installLine(null)], 'Install command');
      ctx.installCode = pre.firstChild;
      s.append(
        P('You need `uv` and `git`. This installs the `dockitchen` command, or brings it to this version:'),
        pre,
        P('While the repo is private, run `gh auth setup-git` first, so git can fetch it. Check the install with `dockitchen --version`.'),
        H3('The Claude Code plugin'),
        P('To use DocKitchen from Claude Code, add the plugin:'),
        PRE(['claude plugin marketplace add DataKitchen/dockitchen', 'claude plugin install dockitchen@dockitchen'], 'Plugin install commands'),
        P('To update it later:'),
        PRE(['claude plugin marketplace update dockitchen', 'claude plugin update dockitchen@dockitchen'], 'Plugin update commands'),
        P('Restart Claude Code after either one.'),
        H3('Check it'),
        P('Run `dockitchen doctor` in your workspace. It prints one line per check: the installed version, the workspace, its `requires`, the org pack and the model backends. It exits 1 when a check fails.')
      );
    } },
    { id: 'start', nav: 'Start the app', title: 'Start the app', build: function (s) {
      s.append(
        P('The app is served by `dockitchen serve`. Write a config file for your workspace, for example `~/.config/dockitchen/serve/default.yaml`:'),
        PRE(['instance: default', 'workspace: ~/my-workspace', 'single_user: true', 'port: 8765'], 'Config file'),
        P('Then run:'),
        PRE(['dockitchen serve --config ~/.config/dockitchen/serve/default.yaml --single-user'], 'Start command'),
        P('The first start asks for your owner account: email, name and a password. When it prints `ready default 8765`, open `http://127.0.0.1:8765` and sign in.'),
        UL(['The app listens on this computer only (127.0.0.1). Nobody else can open it.',
            'Your session lasts across restarts. A browser that is not signed in goes to the sign-in page.',
            'When the workspace has a `site/` folder, the server serves a preview of the built site. A `site/` folder you add while the app runs is served from the next start.',
            'Press Ctrl-C in the terminal to stop the app. A running job keeps going in its own process. Its result shows in **Jobs** the next time you start the app.',
            'To keep it running, run `dockitchen serve service install --config <file>` once.',
            'Two workspaces are two instances: give each config its own `instance` name and `port`.'])
      );
    } },
    { id: 'first-document', nav: 'A first document', title: 'A first document', build: function (s) {
      s.append(
        OL(['Open [Templates](/templates) and pick a template. Its page shows its steps, reviewers and rules.',
            'Fill in the form under **Start a document**. The page shows what the first draft costs in model calls.',
            'Press **Start document**. To keep the brief and write nothing yet, press **Save brief only**.',
            'The document opens, and its first draft runs as a job. **Jobs** in the top bar shows its progress and the time left. You can keep working.',
            'When the job is done, the draft shows. Open the document again any time from [Documents](/documents).']),
        H3('Read a document'),
        P('A document opens on the text of its current version. Close the text panel to see the flow: how the document was made, read left to right.'),
        UL(['Grey boxes are inputs: the brief, the writer persona, each step\'s instruction.',
            'Blue boxes are model calls. Open one to see the exact prompt that was sent.',
            'Green boxes are the document after a step. Dashed boxes have not run yet.']),
        P('Click a box to read it. Scroll or pinch to zoom, drag to pan, and press **Fit** to see everything. The bar at the top shows the status and one button for what comes next, such as **Write the first draft** for a document that has only a brief.')
      );
    } },
    { id: 'review', nav: 'Review and change', title: 'Review and change', build: function (s) {
      s.append(
        P('**Review this draft** sits at the top of every draft. It sends the draft to every reviewer on the panel. A meta-reviewer then reads all the reviews, picks the points worth applying and makes a new version from them. The bar says what it costs in model calls, and it asks first.'),
        P('Open the review box to see every point and the ones the meta-reviewer picked. Picks on a review that is already applied do not change in the app. Ask Claude to change them.'),
        P('When the template\'s `review.meta.auto` is `false` (or the document\'s `auto_meta`), **Review this draft** still runs the meta-reviewer after the reviewers, so its picks start switched on; only applying them waits for **Rebuild**. Switch any point on or off, then press **Rebuild (N picks)** in the top bar. The rebuild applies exactly the points you left on.'),
        H3('Edits and comments'),
        P('On the latest draft, click into the text to edit it, or press **Comment** beside a paragraph. Hand edits need no model call. With changes waiting, the button reads **Rebuild (N changes)**. It asks "Rebuild with these changes?" first, then makes a new version and reruns the steps after it.'),
        P('A comment that should hold for every document made from the template can become a rule: press **Make this a rule** on the comment, then **Add rule**.'),
        H3('Versions'),
        P('To try another direction, hover a box on the flow, press ⋯ and choose **Branch from here…**. Give each version its own instruction, for example a shorter cut. The dialog shows the cost, and **Run the branch** starts it. Each version gets its own lane on the flow.'),
        P('Press **Pick this version** on the one you want. The others stay for reference.')
      );
    } },
    { id: 'publish', nav: 'Publish', title: 'Publish', build: function (s) {
      s.append(
        P('Press **Publish…** in the top bar, or open the Publish box at the end of the flow. Pick where the current version goes, add **Notes (optional)** and any settings, such as the slug. Press **Publish**, then **Yes, publish**. A destination with a preview, such as LinkedIn, shows the text as it will look.'),
        P('Where the publish happens depends on the destination\'s `runs` setting:'),
        UL(['`runs: local`: the app publishes it from this computer.',
            '`runs: server-queue`: the app sends a request to the queue, and the publish server publishes it. The result shows when it is done.']),
        P('A destination that runs a program, such as a social calendar or a Google Doc, uses `how: command`. It publishes like any other, and the server runs the program with the document. A password or token it needs is an environment variable on the server that starts with `PUBLISH_`; if it is not set, the publish says which one is missing.'),
        P('The published page and its address show on [Documents](/documents). After you change a published document, its status reads "Changed since publish" until you publish again.'),
        P('**Copy as Markdown**, one of the choices in the Publish box, puts the text on your clipboard and records nothing.')
      );
    } },
    { id: 'code-approval', nav: 'Code approval', title: 'Code approval', build: function (s) {
      s.append(
        P('A workspace can hold code: a Python step, a plugin, or a command that a destination runs. DocKitchen runs such code only after you approve it on your computer. Installed packages and DocKitchen\'s own code never ask.'),
        P('When a job needs code that nobody approved on this computer, the command refuses to run it. The app then asks in a dialog, "This document runs code from <source>", with each file and its first lines. Read them. **Run it** approves exactly what is shown and starts the job again. **Cancel** keeps it waiting.'),
        P('An approval follows the file\'s content. A copy of the same file does not ask again. A file that changed asks again.'),
        H3('From the terminal'),
        UL(['`dockitchen audit` lists all the code in the workspace and every host DocKitchen talks to. It runs none of it.',
            '`dockitchen trust list --pending` lists what this workspace refused and nobody approved since.',
            '`dockitchen trust approve <path>` approves one file. `dockitchen trust approve --pending` approves everything on that list. Both show each item first and ask.']),
        P('**Never approve code you do not recognise.** Approved code runs with your full access to this computer.')
      );
    } },
    { id: 'security', nav: 'Security and privacy', title: 'Security and privacy', build: function (s) {
      s.append(
        P('What DocKitchen sends, keeps and runs. Each point is a claim in [SECURITY.md](' + REPO + '/blob/main/SECURITY.md), and a test fails when one stops being true.'),
        H3('Where your content goes'),
        UL(['Only to the hosts you set up: your model provider, your git remotes, the org pack\'s repo, your destinations and your `notify:` URLs. `dockitchen audit` lists each one.',
            'No telemetry: no usage data, no crash reports, no update check.',
            'It writes only to the workspace, its cache, your config folder, a server\'s state folder, the temp folder and the keychain.']),
        H3('Keys'),
        UL(['Model keys are read from the environment, then the OS keychain (`dockitchen connect model` stores one there).',
            'A key is never written to a workspace, a template or a document, and never shown in the app, its output or `dockitchen audit`.',
            'Steps never get a model key.']),
        H3('This app'),
        UL(['It listens on this computer only (127.0.0.1). Nobody else can open it.',
            'Every page needs you signed in to this server.',
            'Another website cannot read the app or make your browser change anything in it.']),
        H3('Code'),
        UL(['Model output never runs: no text a model writes becomes a command or a setting.',
            'Code that comes with a workspace asks before it runs. See [Code approval](#code-approval).',
            'Approved code and plugins run with your full access to this computer, like any package you install. There is no sandbox, so approve only code whose author you trust.',
            'For the most caution, run DocKitchen in a container that sees only the workspace. `SECURITY.md` has the command.']),
        H3('Report a problem'),
        P('Use GitHub\'s private vulnerability reporting: on [DataKitchen/dockitchen](' + REPO + '), open the Security tab and choose "Report a vulnerability". Do not open a public issue. Include `dockitchen --version`, what you did and what happened.')
      );
    } },
    { id: 'claude-code', nav: 'Use it from Claude Code', title: 'Use it from Claude Code', build: function (s) {
      s.append(
        P('With the plugin [installed](#install), Claude Code knows how to drive DocKitchen. Start it in your workspace folder.'),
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
          ['"publish it"', 'Publishes the document.']
        ]),
        P('Claude shows each change as a diff, and asks before anything that costs many model calls or removes work.'),
        P('Behind the scenes the plugin uses the [MCP tools](#mcp), the same ones other AI tools can use.'),
        P('While the app runs on the same workspace, each step Claude makes prints an `open:` link that opens the app on that step, and the app updates live. Switch between Claude and the app at any time: both work on the same files.')
      );
    } },
    { id: 'mcp', nav: 'MCP tools', title: 'MCP tools', build: function (s) {
      var group = function (name, rows) {
        s.append(H3(name), table('tools', name + ' tools', ['Tool', 'What it does', 'Arguments'], rows));
      };
      s.append(
        P('`dockitchen serve` also serves the MCP, on the same port at `/mcp` (`http://127.0.0.1:8765/mcp` here), to any AI tool that speaks the Model Context Protocol: Claude Code, Claude Desktop, Codex CLI, Cursor, VS Code and Gemini CLI. Each tool runs a `dockitchen` command with `--json` and answers its JSON. The same documents show here in the app, and the app updates live.'),
        H3('Set it up'),
        UL(['**Claude Code with the plugin:** nothing to do. The plugin connects to `${DOCKITCHEN_URL:-http://127.0.0.1:8765}/mcp`; set `DOCKITCHEN_URL` for another server.',
            '**Claude Code without the plugin:** `claude mcp add --transport http dockitchen http://127.0.0.1:8765/mcp`. Add `--scope project` to write it to the project\'s `.mcp.json`.',
            '**Claude Desktop:** it starts servers as commands, so use the `mcp-remote` bridge. Add this to `claude_desktop_config.json`, then restart Claude Desktop:']),
        PRE(['{', '  "mcpServers": {', '    "dockitchen": {', '      "command": "npx",', '      "args": ["-y", "mcp-remote", "http://127.0.0.1:8765/mcp"]', '    }', '  }', '}'], 'Claude Desktop entry'),
        table('mcpcfg', 'Where other tools keep the entry', ['Tool', 'File', 'Entry'], [
          ['Codex CLI', '`~/.codex/config.toml`', '`[mcp_servers.dockitchen]` with `url = "http://127.0.0.1:8765/mcp"`'],
          ['Cursor', '`.cursor/mcp.json`', 'under `mcpServers`: `"dockitchen": {"url": "http://127.0.0.1:8765/mcp"}`'],
          ['VS Code', '`.vscode/mcp.json`', 'under `servers`: `"dockitchen": {"type": "http", "url": "http://127.0.0.1:8765/mcp"}`'],
          ['Gemini CLI', '`~/.gemini/settings.json`', 'under `mcpServers`: `"dockitchen": {"httpUrl": "http://127.0.0.1:8765/mcp"}`']
        ]),
        P('The tool signs in through your browser the first time, or sends a personal access token from the **Tokens** page. With two instances, add the second under its own name, such as `dockitchen-mine`, with its own port.')
      );
      group('Read', [
        ['`workspace`', 'The workspace: its root, documents folder, version and settings.', 'none'],
        ['`list_documents`', 'Every document: its template, main and current step, published targets, claim.', 'none'],
        ['`status`', 'A document\'s steps, which are stale, and which is current.', '`doc`'],
        ['`open_document`', 'A link to the whole document, rendered with its images. Show it to the person.', '`doc`, `step` (optional)'],
        ['`list_templates`', 'The templates a new document can start from.', 'none'],
        ['`show_template`', 'A template\'s inputs, steps and review panel.', '`template`'],
        ['`diff`', 'The change a step made, or the difference between two steps.', '`doc`, `a`, `b` (optional)'],
        ['`review_points`', 'A review\'s numbered points: who made each, its severity and text, and whether the meta-reviewer picked it.', '`doc`, `step`']
      ]);
      group('Write', [
        ['`new_document`', 'Start a document from a template, with its inputs.', '`doc`, `template`, `inputs` (optional)'],
        ['`draft`', 'Draft the whole document from an instruction. Starts a job.', '`doc`, `instruction`'],
        ['`run_step`', 'Run or re-run one step. Starts a job.', '`doc`, `step`, `no_review` (optional)'],
        ['`review`', 'Have the review panel read the document. Starts a job.', '`doc`, `after` (optional), `reviewers` (optional)'],
        ['`apply_points`', 'Apply the review points you chose, one per line. Starts a job.', '`doc`, `review_step`, `points`'],
        ['`edit`', 'Change one paragraph, from the version you read it at; a conflict is answered, not written. No model call. Starts a job.', '`doc`, `version`, `paragraph`, `text`'],
        ['`rebuild`', 'Make the changes the open comments ask for, then resolve them. Starts a job.', '`doc`, `version`, `comments` (optional)']
      ]);
      group('Images', [
        ['`add_image`', 'Put in a picture you have, as base64 `data` or an https `url`. No model call.', '`doc`, `target`, `alt`, then optional `caption`, `where`, `step`, `filename`; one of `url` or `data`'],
        ['`make_image`', 'Have the document\'s image maker draw one, up to its `max_calls` model calls. Starts a job.', '`doc`, `target`, `description`, then optional `where`, `step`'],
        ['`remove_image`', 'Take a picture or a placeholder out. No model call; its file stays.', '`doc`, `target`, `step` (optional)']
      ]);
      group('Versions', [
        ['`branch`', 'Try versions from a step, each from its own instruction, then review or loop them and pick one.', '`doc`, `step`, `versions`, `then`, `pick`, `resume` (all optional), `yes`'],
        ['`loop`', 'Review and revise from a step until a condition holds, such as `ai_score<0.3`.', '`doc`, `step`, `until`, `max_rounds` (optional), `panel` (optional), `yes`'],
        ['`replay`', 'Re-run a step and everything after it.', '`doc`, `step`, `stale_only` (optional), `yes`'],
        ['`pick_version`', 'Make a step or a named version the current one.', '`doc`, `version`']
      ]);
      group('Publish', [
        ['`request_publish`', 'Ask for a publish, pinned to a step. The publish server processes it.', '`doc`, `target`, `step`, `settings` (all optional)']
      ]);
      group('Comments and claims', [
        ['`comment_add`', 'Comment on a document, or ask someone to act.', '`doc`, `body`, then optional `step`, `target`, `quote`, `request`, `assign`, `due`'],
        ['`comment_list`', 'List comments, open ones by default.', '`doc`, `all`, `resolved`, `assigned_to`, `requests` (all optional)'],
        ['`comment_reply`', 'Reply to a comment.', '`doc`, `id`, `body`'],
        ['`comment_resolve`', 'Mark a comment resolved.', '`doc`, `id`, `note` (optional)'],
        ['`claim`', 'Tell others you are working on a document.', '`doc`, then optional `note`, `hours`, `force`'],
        ['`unclaim`', 'Remove a claim.', '`doc`, `force` (optional)'],
        ['`claims`', 'Every claim in the workspace.', 'none']
      ]);
      group('Jobs', [
        ['`job_status`', 'A job\'s status (running, done, failed or lost) and its last log lines.', '`job`'],
        ['`job_result`', 'A finished job\'s result: its step and path.', '`job`'],
        ['`job_cancel`', 'Stop a queued or running job. Only its requester or an admin may.', '`job`']
      ]);
      s.append(
        H3('Long steps run as jobs'),
        OL(['`draft`, `run_step`, `review`, `apply_points` and `make_image` start a job and answer at once with its id. The job also shows in **Jobs** here.',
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
          node('The app', 'on your computer', null, '1'), node('Claude Code', 'the plugin', null, '3'), node('Web canvases and Library', 'on claude.ai, through Claude', null, '5'),
          arrow('both', null, '1'), arrow('both', null, '3'), arrow('both', null, '5'),
          node('One workspace folder', 'documents, templates and every step, kept in git', 'hub', wide),
          arrow('both', 'steps in, results recorded', wide),
          node('The engine', 'runs each step with the AI model', null, wide),
          arrow('down', 'publish', wide),
          node('Destinations', 'a site, a file or another tool', null, wide)
        ], 'In words: there are three ways in: the app, Claude Code, and the web canvases and Library. Each one turns a request into steps in one workspace folder kept in git, and results and live updates come back the same way. The engine runs each step with the AI model and records the result in the workspace. When a document is ready, it is published to its destinations.'),
        H3('Who does what'),
        diagram('dgm-who', 'Diagram: who does what', [
          node('claude.ai', 'shared canvases and the Library', null, wide),
          arrow('both', 'Claude publishes the pages; comments and requests come back to Claude', wide),
          node('Your laptop', 'the app and Claude Code, on your copy of the workspace', null, wide),
          arrow('both', 'push and pull', '3', 'aside'),
          node('Teammates', 'their laptops', null, '1'), arrow('side', null, '2'),
          node('Git', 'keeps everyone in sync', 'hub', '3'), arrow('side', null, '4'),
          node('A server', 'optional: publishes from the queue on a schedule', 'opt', '5')
        ], 'In words: your laptop runs the app and Claude Code on your copy of the workspace. Claude publishes the shared canvases and the Library to claude.ai, and comments and requests come back to Claude from there. Your copy, your teammates\' copies and an optional server all push to and pull from one git remote, so everyone stays in sync. The server publishes waiting requests from the queue on a schedule.')
      );
    } },
    { id: 'help', nav: 'Help', title: 'Help', build: function (s) {
      var dl = el('dl', 'faq');
      [['The page asks you to sign in', 'This browser has no session for this server. Sign in with the owner account (or yours). If the page does not load at all, start the server again with `dockitchen serve --config <file> --single-user`.'],
       ['A dialog says "This document runs code from …"', 'A job needs code nobody approved on this computer, so the command refused to run it. See [Code approval](#code-approval).'],
       ['A message says "this workspace requires dockitchen …"', 'The workspace\'s `requires` asks for another version. Install it with the line under [Install](#install), then start the app again.'],
       ['A document says "Saved with dockitchen X. Upgrade to edit."', 'A newer version saved it. It opens read only until you upgrade.'],
       ['A job failed', 'Open **Jobs**. The failed job says why. Fix the cause, then start it again.']
      ].forEach(function (q) { dl.append(el('dt', null, q[0]), rich(el('dd'), q[1])); });
      s.append(
        dl,
        H3('The full docs'),
        P('The full documentation is in the `docs/` folder of the repo, [github.com/DataKitchen/dockitchen](' + REPO + '):'),
        UL(['`docs/how-to/use-the-app.md`: this app, page by page.',
            '`docs/how-to/use-it-from-ai-tools.md`: Claude Code and other AI tools.',
            '`docs/reference/commands.md`: every command.',
            '`docs/reference/mcp-tools.md`: every MCP tool and its arguments.',
            '`SECURITY.md`: what runs code, and how approval works.'])
      );
    } }
  ];
  var WS = { id: 'workspace', nav: 'In this workspace', title: 'In this workspace' };

  function installLine(version) {
    return 'uv tool install --force git+' + REPO + '@v' + (version || '<version>');
  }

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
    h.append(el('h1', null, 'Instructions'), el('p', null, 'What DocKitchen is, how to install it, and how to write, review and publish a document.'));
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
    DK.api('/api/workspace').then(function (w) {
      if (ticket === render.n && ctx.installCode && w && w.version) ctx.installCode.textContent = installLine(w.version);
    }, function () { /* the line keeps <version> */ });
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
