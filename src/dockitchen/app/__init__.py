"""The web app (Step 2.5), served by `dockitchen serve` (Step 2.6: `server/web.py` mounts it on FastAPI behind the
server's gate; the standalone `dockitchen app` was retired in Task 25).

- `routes`: the route registry (`@route`), the page paths that serve the shell, `Request`, `Raw`, `Stream`,
  `ApiError`, and the static asset tags injected at `<!--DK:PAGES-->` (the shell) and `</head>` (the canvas).
- `api/`: one module per area; every module in it is imported at start and registers its routes. A later task adds a
  module here; it never edits another's.
- `bridge`: reads in-process under one lock (`reads()`); every write is a CLI command in a child process
  (`run_cli`, `start_job`), with free text in files or on stdin, never in argv.
- `docstate`: a document's state (word, tone, guide, action, the panel it opens on) from one function.
- `events` and `watch`: server-sent events and the folder watcher that publishes them.
- `site`: the workspace's `site/`, built outside the workspace and served on a second 127.0.0.1 port (single-user).
- `applink`: `.dockitchen/app/app.json`, naming the single-user server that runs on the workspace (`open:` links).

The app never writes the workspace by itself: its own files are `.dockitchen/app/` and the job folders.
"""
