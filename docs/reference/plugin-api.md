# Plugin API

DocKitchen has five kinds of plugin, and one registry, one entry-point group and one manifest schema cover them all:

| Kind | What it is | Its object | Built in |
| --- | --- | --- | --- |
| `backend` | where model calls go | a backend class | `claude-cli`, `anthropic`, `litellm`, `codex-cli`, `fake` |
| `step` | a program that works on a document | a step manifest | `word-count`, `remove-element`, `run-sql-examples`, `link-check`, `hero-placeholder` |
| `destination` | where a finished document goes | a destination class or object | `file`, `command`, `webhook`, `website`, `local-site`, `wordpress` |
| `image_maker` | what draws the picture for an `image` step | an image maker class or object | `none` |
| `notifier` | how a notification rule's message is shaped | a notifier class or object | `slack`, `webhook` |

Plugins run with your full privileges, like `pip install`. See
[SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md).

## Versions

This release runs plugin API version **1** (`dockitchen.plugins.registry.API_VERSION`). A plugin says which versions it
supports in one of two ways:

- `api`: a range, such as `">=1,<2"`. Clauses are joined by commas; each is an optional operator (`>=`, `<=`, `==`,
  `!=`, `>`, `<`; none means `==`) and a whole number.
- `api_version`: the older form, one exact version (`1`). It still loads.

A plugin needs at least one; when it gives both, both must hold. The loader refuses a plugin whose versions leave out
the one it runs, with a message that names the plugin and both versions, for example `plugin 'ghost': it supports
plugin API >=2,<3; this dockitchen runs plugin API 1`. No stability promise before DocKitchen 1.0.

## The registry

A plugin comes from one of four places:

1. the code that ships with DocKitchen (`bundled`)
2. the workspace's `plugins:` map (source `workspace:<path>`)
3. the org pack's `plugins:` map (`pack:<path>`)
4. an installed package, through the `dockitchen.plugins` entry-point group (`entry-point:<package>`)

A built-in always wins a name clash: a workspace, pack or installed plugin with the kind and name of a built-in one is
refused, listed under `refused:` with the reason, and never used. Rename it. Among the other three, when two plugins
have the same kind and name, the workspace's wins over the pack's, which wins over an installed one, and the losers
are listed under `shadowed:`.

A `plugins:` map takes only step and destination manifests. A backend, an image maker or a notifier is code the
DocKitchen process imports, so it comes only as an installed package or built in; a `plugins:` manifest of one of
those kinds is refused.

For destinations, a name in the older `publishers:` map wins over the `plugins:` manifests; `dockitchen plugins` lists
it as `destination <name> publishers:<path>` and the plugin it beats as shadowed. A map entry named like a built-in
destination is refused, as a clashing plugin is (0.7): the built-in wins, and the entry is listed under `refused:`
with "rename it".

A plugin that fails to load (a bad manifest, a plugin API outside its range, an import error) never blocks a valid one
of the same name further down: the lower one is used and the broken one is listed under `refused:`. If nothing valid
is left, the error names each refused candidate.

## Which plugins a server runs

On a laptop every installed plugin runs, as any pip package does. On a server, installing a package is not enough: the
server runs only the installed plugins its config names in `plugins: allow:` (see
[the server configuration](../server/install.md#which-plugins-the-server-runs)). An installed plugin it does not name
is blocked: its entry point is never imported, and `dockitchen plugins` lists it under `blocked:` with the reason. The
name checked is the entry point's name, and once the module is imported, the `NAME` it declares; a package therefore
names its entry point after its plugin. An entry can carry a range on the package's version (`ghost>=0.2,<1`).

Built-ins always run. A workspace's or org pack's own `plugins:` code is not on the allowlist: it follows the server's
`code_approval` setting, like other workspace code (see [SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md)).

`dockitchen plugins` prints one line per winning plugin of every kind, with why it may run
(`<kind> <name> <source>  (allowed: <why>)`: `built in`, `named in plugins.allow`, installed with no allowlist, or
workspace code and what `code_approval` does with it), then `shadowed:` (what lost, and to whom), `blocked:` (what the
server's allowlist stops, and why) and `refused:` (what failed or clashed with a built-in, and why).
`dockitchen plugins --config <server config>` judges installed plugins by that config's allowlist. `--json` prints
`{plugins, shadowed, blocked, refused}`; each plugin row has `kind`, `name`, `source`, `api_version` (the version it
runs under), `api` (what it declared: its range, else its `api_version`; empty for built-in code), `allowed` and
`why`. A blocked row has `name`, `kind` (`null`: the module was never imported), `source` and `reason`.

Python: `dockitchen.plugins.registry` has `API_VERSION`, `KINDS`, `find(kind, name)` (raises `PluginError`, or its
subclass `PluginBlocked` for a plugin the allowlist stops),
`all_plugins(kind=None)`, `shadowed()`, `refused()`, `register_bundled(kind, name, obj)`, `api_problem(text)` and
`api_accepts(text)`. `Plugin` has `name`, `kind`, `api_version`, `source`, `obj` and `api`.

## Entry points

A package exposes a plugin in the group `dockitchen.plugins`. The entry point loads a module that defines:

| Name | Value |
| --- | --- |
| `KIND` | `"backend"`, `"step"`, `"destination"`, `"image_maker"` or `"notifier"` |
| `NAME` | the plugin's name |
| `API` | the range of plugin API versions it supports, such as `">=1,<2"` |
| `API_VERSION` | the older form: `1`. Give `API`, `API_VERSION` or both |
| `BACKEND`, `STEP`, `DESTINATION`, `IMAGE_MAKER` or `NOTIFIER` | a backend class, a step manifest dict, or a destination, image maker or notifier class or object |

```toml
[project.entry-points."dockitchen.plugins"]
wiki = "my_package.wiki_destination"
```

## Manifest

A step or destination plugin in a workspace or pack is a `plugin.yaml` file named in `plugins:`. The fields are
published as [manifest.schema.json](schemas/manifest.schema.json), one schema for every kind (its `kind` takes all
five, for a package that describes its plugin in a manifest; a `plugins:` map loads only a step or a destination).

| Field | Kind | Meaning |
| --- | --- | --- |
| `api` | all | the plugin API versions it supports, as a range such as `">=1,<2"` (see [Versions](#versions)) |
| `api_version` | all | the older form: the integer `1`. Give `api`, `api_version` or both |
| `kind` | all | required; `backend`, `step`, `destination`, `image_maker` or `notifier` |
| `name` | all | the plugin's name (the `plugins:` key is the name that counts) |
| `description` | all | one line |
| `owner` | all | who maintains it |
| `command` | step | required; the argv, a non-empty list. `"{python}"` is the interpreter running DocKitchen; an entry naming a file in the manifest's folder becomes its path |
| `files` | step | files, relative to the manifest's folder, hashed with the manifest into the step's `code` input, so a change reruns the step |
| `secrets` | step | the environment variable names of the only keys the step sees |
| `timeout` | step | seconds, at least 1; default 600. The step's process group is killed after it, model calls included |
| `reproducible` | step | `false`: a rerun reuses the prior run unless its inputs changed |
| `venv` | step | a name in the workspace's `venvs:` map; `{python}` in `command` becomes that interpreter (trust-checked like other code). `PYTHONPATH` carries a per-run folder holding only `dockitchen/__init__.py` and `step_api.py` (so only `dockitchen.step_api` is importable; never the engine's site-packages) plus the workspace's `plugin_pythonpath`. An unknown name stops the step |
| `max_calls` | step | integer, at least 1: the most model calls one run may make. When set, a call past it gets a `model_error` and the step goes on; the app shows it as "Up to N model calls" (unset: no ceiling, and the app shows 1) |
| `module` | destination | required; a `.py` file, relative to the manifest, that defines `DESTINATION` |
| `contract_settings` | destination | settings the contract check uses for a dry run |

A plugin step goes stale when its manifest or a listed file changes, and when a file in the document's `sources/`
folder changes.

Image assets: after a step, an image element whose path is one of the step's saved assets (`.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`) is copied to `images/out/<doc>-<first 10 hex of the file's sha256>.<ext>` in the document's folder and repointed there, so the picture survives `build/` and is committed. Other assets stay in the run folder.

### The Make image setting

The `image_maker:` setting is older than the `image_maker` plugin kind and works as it did: it names a **step**
plugin. The app's **Make image** runs the document's image maker: the step plugin named by the template's top-level
`image_maker:`, else by `defaults.image_maker` (workspace file or org pack), either as the plugin's name or as
`{plugin: <name>, params: {...}}`. It adds a plugin step and runs it; the maker reads every param in `ctx.params`:

| Step field | Value |
| --- | --- |
| `plugin` | the maker's name |
| `scope`, `target` | `paragraph` and `p<n>`, or `image` and `img:<name>` (a named image or placeholder) |
| `params.where` | `after` (the image goes after the target) or `replace` (it takes the target's place) |
| other `params` | the setting's params, when it is `image_maker: {plugin: <name>, params: {...}}` (a text, number or true/false each; never `where`) |
| body (`note`) | the description the writer typed |

The maker returns the whole document with the image placed, its image line pointing at a PNG, JPEG, WebP or GIF it
saved in `run_dir` and recorded with `asset`; the engine copies that file to `images/out/<doc>-<sha10>.<ext>` as
above. A maker whose rendering is not byte-stable should say `reproducible: false`, so a replay reuses its image; a
`--fresh` rerun writes a new file and leaves the old one in `images/out/`. The CLI equivalent is `dockitchen add <doc>
plugin --plugin <maker> --scope paragraph|image --target <id> [--set key=value ...] --set where=after|replace
--body-file <file>` (one `--set` per param of the setting), then
`dockitchen run <doc> <step>`.

## The wire protocol

A step is a subprocess. The messages are one JSON object per line. They are published as
[step-message.schema.json](schemas/step-message.schema.json); the engine's side is `dockitchen.engine.step_host`.

Engine to step, on stdin:

| `type` | Fields | When |
| --- | --- | --- |
| `job` | `api_version`, `document`, `target`, `note`, `params`, `sources`, `secrets`, `run_dir`, `doc_root` | the first line. `document` is the Markdown with its id markers; `note` is the step file's body; `sources` maps a name to the absolute path of each file under the document's `sources/`; `secrets` lists the declared names, set in the environment; `run_dir` is the working directory |
| `model_result` | `id`, `text` | the answer to a `model` line |
| `model_error` | `id`, `error` | a `model` line the engine could not serve; the step goes on |

Step to engine, on stdout:

| `type` | Fields | Meaning |
| --- | --- | --- |
| `log` | `message` | a line for the run's log |
| `model` | `id`, `role`, `system`, `user`, optional `model` | a model call; the step then reads its answer from stdin |
| `asset` | `path` | a file the step wrote, relative to `run_dir` (never absolute, never `..`) |
| `review` | `findings` | findings in the [findings contract](schemas/findings.schema.json) |
| `variant` | `name`, `document` | another version, kept as `variants/<name>.md`; `name` is lowercase letters, digits, `_` and `-` |
| `result` | `document` | the new document text; exactly one `result` or `error` ends the step |
| `error` | `message`, optional `crash` | the step refuses or fails; the step stops with the message. `crash: true` says it crashed (an uncaught exception, or no text returned) rather than refused on purpose |

Anything else on stdout, a message that does not fit its schema, no `result` or `error`, a non-zero exit, a hang past
the timeout, or any output after the last line stops the step. The engine names the plugin and shows the last 40
lines of the step's stderr, and commits nothing from the run.

The findings contract is `{reviewer, verdict, findings: [{target, severity, quote, issue, suggestion}]}`.

## `step_api`

`dockitchen.step_api` is the Python helper for the protocol. It uses only the standard library, so a plugin may copy
the file.

- `run(fn)` reads the job, calls `fn(document_text, ctx)` and sends the result. `print()` inside `fn` goes to stderr.
- To refuse a job on purpose (it needs a target, a param or a source the job lacks), raise `step_api.Refused(message)`
  (a `ValueError`): the step stops with that message as its `error`. Any other exception, or returning anything but a
  string, is a crash: the `error` line says `crash: true` and the step exits 1. `dockitchen plugin check` passes a
  refusal and fails a crash.
- `StepContext` attributes: `params` (dict), `sources` (name to path), `target`, `note`, `run_dir`, `doc_root`.
- `ctx.log(message)`
- `ctx.secret(name)`: a declared secret's value; `KeyError` for one the manifest does not declare, or one that is not set
- `ctx.model(system, user, role="writer", model=None)`: a model call through the engine, returns the text. Raises
  `step_api.ModelCallError` when the engine cannot serve it
- `ctx.add_asset(path)`, `ctx.review(findings)`, `ctx.variant(name, text)`
- `API_VERSION` is `1`

## Destination

A destination is a class (built with no arguments) or an object. It is not a subclass of anything; it has these
members (`dockitchen.publishers.Destination`):

| Member | Meaning |
| --- | --- |
| `name` | its name |
| `validate(settings) -> list[str]` | problems with the settings, one sentence each; `[]` when fine. Runs before anything is published |
| `preview(doc, settings) -> str` | what a publish would do |
| `publish(doc, settings, dry_run=False) -> PublishResult` | does it. `PublishResult(target, record)`; `record` is stored in `published.json`. A failure raises `ValueError` with the reason: nothing is recorded |
| `CONTRACT_SETTINGS` | optional dict of settings for the contract check |
| `CONTRACT_TAPE` | optional [recorded-HTTP](#recorded-http) tape (a path or a list): the contract check also runs one real publish against it |
| `CONTRACT_KEY` | optional `(canary) -> str`: for a service whose keys have a shape (Ghost's `<id>:<secret>`), the key the `CONTRACT_TAPE` publish uses, built around the check's canary |

A destination that sends over the network uses `dockitchen.publishers.net` and `dockitchen.keys.get_for`, so the
server's rules hold it (see [where a destination may send](../server/publishing.md#where-a-destination-may-send)):

| Helper | Meaning |
| --- | --- |
| `keys.get_for(name, url)` | the secret `name`, to be sent to `url` (or a bare host). Raises `net.Refused` (a `ValueError`) when the server config binds `name` to another host. On a server: the environment only, never the keychain, and only a `PUBLISH_*` name |
| `net.request(method, url, data=None, headers=None, timeout=30)` | one HTTP request; returns `net.Response(status, reason, headers, body)` (`headers` lowercased, `body` at most 1 MiB). Raises `net.Refused` for a URL that is not http or https, a redirect answer, and on a server an address that is not public. A failed connection raises `OSError`: show it with `net.safe_reason(err, url)` |
| `net.shown(url)` | the URL as a message may show it: no user part, query or fragment |
| `net.check_secret_host(name, url)` | the binding check alone, for `validate` (so the Publish box shows it before any job) |

Pass `get_for` and `request` the same URL. Never put a secret in a message: a `net.Refused` names the secret and the
hosts, never the value.

`settings` are the publish step's settings plus `doc_root`. The helpers `markdown_of`, `html_of`, `title_of`,
`slug_of` and `doc_name` in `dockitchen.publishers.base` are for destinations to use. The bundled destinations are
`file`, `command`, `webhook`, `website`, `local-site` (the demo site on your computer: the website destination
with `section: posts`, which also rebuilds the site that `dockitchen start` serves at `/site/`) and `wordpress` (a
WordPress site's REST API, built on the destination base below; see
[Publish to WordPress](../how-to/publish-to-wordpress.md)). See [write a destination](../how-to/write-a-destination.md).

### The destination base

`dockitchen.publishers.service.ServiceDestination` (0.7) is the base for a destination that publishes to a web
service. A publisher subclasses it and writes the service's calls; the base provides `validate`, `preview`, `publish`,
`update`, `unpublish` and `can_unpublish`. The destination file names the publisher with `how:` and holds `url`,
`secret` (a key's name) and the rest. See [write a destination](../how-to/write-a-destination.md#a-destination-for-a-web-service-build-on-the-base).

| Member a publisher sets or writes | Meaning |
| --- | --- |
| `name`, `service` | the publisher's name (`how:`), and the service's name for messages and the record |
| `secret_required`, `secret_help` | `secret` must be set; what `validate` says when it is not |
| `create(client, post, settings) -> Remote` | required: make the post, a draft when `post.draft` |
| `change(client, record, post, settings) -> Remote` | optional: change the post `record["id"]` names. Without it a republish makes a new post |
| `take_down(client, record, settings) -> Remote` | optional: take the post off the live site. Without it there is no Unpublish |
| `upload_image(client, path, data, content_type, settings) -> str` | optional: upload one image, return its URL. Without it a local image fails the publish (`local_images = "keep"` sends paths as they are) |
| `auth_headers(secret, settings) -> dict` | the headers that carry the secret; default `Authorization: Bearer <secret>` |
| `check(settings) -> list[str]` | more problems for `validate` |
| `describe(post, settings) -> str` | the preview's line |

| The base gives | Meaning |
| --- | --- |
| `Post` | `title`, `slug`, `html`, `body_html` (no title), `markdown`, `draft`, `excerpt`, `tags`, `date`, `author`, `images` ({path: URL}) |
| `Remote(id, url, draft_url, status, extra)` | what a call returns. No `id`: nothing to keep (a webhook) |
| `Client.json(method, path, body=None)` | a JSON request to the destination's `url` + `path`; the answer's JSON |
| `Client.request(method, path, data=None, json=None, headers=None, auth=True)` | the raw `net.Response` of a 2xx answer. The secret goes only to the destination's host |
| `Client.upload(path, filename, data, content_type, field_name="file", fields=None)` | a multipart file upload; the answer's JSON |
| `ServiceError`, `NotFound` | a failed answer (`status`, `detail`: the service's own message, redacted); `NotFound` for a 404 |

What the base does on every publish: reads the secret with `keys.get_for(secret, url)`; sends through `net.request`;
uploads each local image under the document's folder once (files outside it are refused; at most 20 MiB each);
makes a draft unless the settings say `draft: false`; retries a `429` (or a `503` with `Retry-After`) after the wait
asked for, up to 3 times and 30 seconds a wait; replaces the secret, the auth header values and the URL's user part
and query with `***` in every message and record; turns any other exception from a hook into a `ValueError`.

The record a publish returns, and published.json keeps under the usual key (`<publisher>[:<site>][@<version>]`) with
`kind: service`, the destination (`target`) and the publish `step`: `service`, `id`, `slug`, `status`, `draft`, `url`
(live), `draft_url`, `uploads` ({path: {sha256, url}}) and `note`. A later publish of the document to that destination
calls `update(doc, settings, record)` with it (also after an unpublish: the post may still be there as a draft), and
Unpublish calls `unpublish(doc, settings, record)`. A destination outside the base may have `update` too: the engine
calls it whenever published.json holds a record with `service` and `id` under the publish's key.

## Image maker

An image maker draws the picture for an `image` step: the step's `backend: images/<name>` names it (`images/none`
when unset). It is a class (built with no arguments) or an object (`dockitchen.backends.images`):

| Member | Meaning |
| --- | --- |
| `name` | its name |
| `generate(prompt, start_image, out_path) -> ImageResult` | writes the picture to `out_path` (a PNG path in the step's run folder) and returns `ImageResult(path, record)`; `record` is a dict kept in the run's log. `start_image` is the current picture to work from, or `None` |

When it cannot make a picture it raises `NoImageBackend` with the reason; the step stops and the image stays a
placeholder. `dockitchen check-replay` runs only `none`. The built-in `none` never makes one. Not to be confused with
[the Make image setting](#the-make-image-setting), which names a step plugin.

## Notifier

A notifier shapes the message a [`notify:` rule](workspace-file.md#notify) sends: the rule's `kind` names it. It is
a class (built with no arguments) or an object with:

| Member | Meaning |
| --- | --- |
| `name` | its name |
| `body(event, payload) -> dict` | the JSON object to send. `payload` is `{event, doc, step, by, text}` plus `comment` or `publish` |

DocKitchen does the rest, whoever wrote the notifier: it reads the URL from the rule's `secret`, POSTs the body there
without following redirects, and keeps every part of the URL out of messages. The notifier never sees the URL. A
notifier that raises, or returns anything but a JSON object, makes that rule's send fail with a warning, like any
failed send. The built-in `slack` sends `{"text": ...}` with Slack's `<...>` markup escaped; `webhook` sends the
payload. A rule's `kind` may name a built-in or an installed notifier. Kinds are checked by name only, and nothing
is imported to check them. A workspace file loads with any well-formed name. A rule whose notifier is unknown or
blocked sends nothing: each send warns, and `dockitchen doctor` and `dockitchen plugins` name the rule. In a server's
own config, the kind must be a built-in or an installed plugin that the config's `plugins: allow:` names, or the
config does not load.

## Backend

A backend is registered as a zero-argument callable that returns a backend: a class with a no-argument constructor
(what an entry point's `BACKEND` is) or a factory function. A backend has:

| Member | Meaning |
| --- | --- |
| `name` | its registered name; the provider in `provider:model` |
| `complete(system, user, model, read_dirs=None) -> Completion` | one call. `model` is the id with the provider prefix removed; `read_dirs` are folders of images the model may look at (a backend that cannot raises `BackendError`) |
| `check() -> (status, reason)` | optional; `status` is `ok`, `skipped` or `failed`. Makes no network call. Used by `doctor` and `connect model` |
| `web = True` | optional; `complete` also takes `web=True`, for a reviewer with a `web: true` line: the model may search and read the public web. Without it such a reviewer stops with a `BackendError` |
| `price(model) -> (input, output, cache_read) or None` | optional; USD per million tokens |

`dockitchen.backends.Completion` has `text`, `model`, `input_tokens`, `output_tokens`, `duration_s`, `command` and
`cost_usd` (`None` when unknown). A failure raises `dockitchen.backends.BackendError(message, stderr="")`; the step
stops with the message. Keys: `dockitchen.keys.get(name)` (environment, then keychain). See
[connect a model](../how-to/connect-a-model.md).

## Contract checks

`dockitchen plugin new <kind> <name>` makes a package that passes these checks as made; see
[write and share a plugin](../how-to/write-and-share-a-plugin.md).

`dockitchen plugin check <name> [--kind backend|step|destination|image_maker|notifier]` and
`dockitchen.testing.contract` run a plugin against its contract. The checks make no model call; every kind but a step runs inside an empty
[recorded-HTTP](#recorded-http) replay, building the plugin included, so a network attempt fails. A step's command runs
as a subprocess, which is not sandboxed: it can reach the network or the disk like any program you run. Each check
returns a list of problems (empty: it passes), so a third party can use them in its own tests:

```python
from dockitchen.testing import contract

assert contract.check_step("my-step") == []
assert contract.check_destination("wiki") == []
assert contract.check_backend("my-backend") == []
assert contract.check_image_maker("my-painter") == []
assert contract.check_notifier("teams") == []
```

- **backend**: it loads and builds; `check()` returns `(status, reason)`; a bundled backend's `complete()` is also run
  with canned answers. A `skipped` or `failed` status is the machine's state, not a defect. The whole check runs
  inside an empty [recorded-HTTP](#recorded-http) replay, so a `check()` that reaches the network fails.
- **step**: it runs once (a subprocess, not sandboxed) through the step host with a one-paragraph document, no params and a canned model answer. It
  passes with a `result`, or with an `error` line the step wrote itself (for example "needs params.x", which
  `step_api.Refused` writes). A crash (an `error` line with `crash: true`, which `step_api` writes for any other
  exception or a return value that is not the text), junk on stdout, no result, a non-zero exit without a result, or
  a timeout fail, and so does a step that reads a canary `ANTHROPIC_API_KEY` its manifest does not declare.
- **destination**: `validate({})` returns a list of strings. With contract settings (a `CONTRACT_SETTINGS` attribute, or
  `contract_settings` in the manifest), `validate` must accept them and `publish(doc, settings, dry_run=True)` must leave
  a temporary workspace and working folder unchanged, and send nothing (they run inside an empty
  [recorded-HTTP](#recorded-http) replay). Without them the dry run is not exercised, and `contract.notes(name)` says
  so; that is not a failure. With `CONTRACT_TAPE` too, one real `publish(doc, settings)` runs against that tape with
  the key the `secret` setting names set to a canary: every request must match, the tape must be used up, and the
  record must be JSON without the canary (or the key `CONTRACT_KEY` built from it) in it. The search also covers the
  credential-like header values the tape's requests carried, and base64 of any of them, such as Basic auth's
  `user:canary`. Loading the destination and `validate({})` run inside an empty replay too: no part of the check
  reaches the network.
- **image_maker**: it builds and has a `generate` that takes `(prompt, start_image, out_path)`. A built-in maker is also
  run once into a temporary folder: it must return an `ImageResult` whose file exists, or raise `NoImageBackend`. An
  installed maker may call a paid service, so its `generate` is not run, and `contract.notes(name)` says so.
- **notifier**: it builds and `body(event, payload)` returns a JSON object for a sample payload of every event. The
  check sends nothing; building it and every `body()` run inside an empty replay, so a notifier that tries to reach
  the network fails. The image_maker check runs inside one too.

## Recorded HTTP

`dockitchen.testing.recorded` tests a destination against saved HTTP exchanges, with no network and no account.
A package made with `dockitchen plugin new destination <name>` tests its publish with it.

```python
from dockitchen.testing import recorded

with recorded.replay("tests/tapes/publish.yaml") as tape:      # a path, or the same list in Python
    result = MyDestination().publish(doc, settings)
assert tape.requests[0].json["title"] == "Hello"
assert tape.requests[0].header("Authorization") == "Bearer test-key"
```

A tape is a YAML or JSON list, one entry per request the code is expected to send, in order:

```yaml
- request:
    method: POST                                   # required
    url: https://blog.example.com/api/posts?a=1    # required; query parameters may come in any order
    headers: {Authorization: Bearer test-key}      # optional: these must be sent (names in any case); others may be
    json: {title: Hello}                           # optional: the body read as JSON must equal this
    body: exact text                               # optional: or the body must be exactly this
    body_contains: Hello                           # optional: or the body must contain this
  response:
    status: 201                                    # default 200
    headers: {Location: /posts/1}                  # optional
    json: {id: p1}                                 # a JSON body (Content-Type set for you), or
    body: plain text                               # a text body
```

- Inside `replay(tape, check_unused=True)`, every request made through Python's `http.client` (so `urllib.request`,
  and `dockitchen.publishers.net.request` where DocKitchen has it) is answered from the tape. Connecting or sending
  (`connect`, `connect_ex`, `sendto`) on an internet socket made with `socket.socket`, and looking up a host name, fail
  too, so a client that goes around `http.client` (such as `requests`) fails instead of reaching the network. Each
  such attempt is recorded: one the code caught and hid still fails the replay when the block ends.
- One limit: CPython does not let the C socket type `_socket.socket` be patched, so code that builds a
  `_socket.socket` itself, below the `socket` module, and connects it by address is not stopped. Ordinary clients go
  through `socket.socket` and are stopped.
- Messages show a URL without its query (`?***`), and never show the value of a credential-like header (one whose
  name has auth, cookie, token, key, secret, signature, password or session in it).
- `recorded.UnexpectedRequest` (an `AssertionError`) is raised for a request that does not match the next entry (it
  says what was sent and what the entry expected), a request after the last entry, and, when the block ends, an entry
  never requested (unless `check_unused=False`). A mismatch the code caught and hid is still raised when the block
  ends.
- `tape.requests` lists what was sent: `Sent` objects with `method`, `url`, `headers`, `body` (bytes), `text`,
  `json` and `header(name)`.
- One replay at a time per process: the patch is process-wide, and replays do not nest (so call
  the contract checks, which use them, outside your own).
- There is no recording mode: write a tape by hand from the service's API documentation, and never put a real key in
  one.

## Schemas

Copies of the published JSON Schemas are in [`schemas/`](https://github.com/DataKitchen/dockitchen/tree/main/docs/reference/schemas): `manifest.schema.json`,
`step-message.schema.json`, `findings.schema.json` and `template.schema.json` (the template file). A test keeps them
equal to the files in the package, `dockitchen/plugins/schemas/` and `dockitchen/engine/template_schema.json`.
