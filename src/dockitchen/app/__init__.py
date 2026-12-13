"""`dockitchen app`: the local web app (Step 2.5).

A standard-library HTTP server on 127.0.0.1 only (`server.App`), started by `dockitchen app` (`command.main`).

- `security`: the gate every request passes (Host, Origin, Sec-Fetch-Site, the per-launch token cookie, the CSRF
  header, the body limit) and the headers every response carries (CSP with a per-response nonce).
- `routes`: the route registry (`@route`), the page paths that serve the shell, `Request`, `Raw`, `Stream`,
  `ApiError`, and the static asset tags injected at `<!--DK:PAGES-->` (the shell) and `</head>` (the canvas).
- `api/`: one module per area; every module in it is imported at start and registers its routes. A later task adds a
  module here; it never edits another's.
- `bridge`: reads in-process under one lock (`reads()`); every write is a CLI command in a child process
  (`run_cli`, `start_job`), with free text in files or on stdin, never in argv.
- `docstate`: a document's state (word, tone, guide, action, the panel it opens on) from one function.
- `events` and `watch`: server-sent events and the folder watcher that publishes them.
- `site`: the workspace's `site/`, built outside the workspace and served on a second 127.0.0.1 port.

The app never writes the workspace by itself: its own files are `.dockitchen/app/` and the job folders.
"""
