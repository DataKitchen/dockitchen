# Write a step

A step plugin is a program that DocKitchen runs on a document. It reads the document's text, does its work, and
returns the new text. It can ask the engine for a model call, report review findings, add files and offer variants.
Nothing about it is Python-only: the protocol is JSON lines on stdin and stdout, and `dockitchen.step_api` is the
small helper that speaks it for a Python step. No stability promise before 1.0: `api_version` is the integer `1`.

**Where this is done.** A step plugin is code in the content repo (or an org pack): write it in a clone, check it
with `dockitchen plugin check`, and commit it. On a team server, a document's template runs it, and the server asks a
person to approve its code (**Run it** in the web app) the first time.

A step plugin has a manifest (`plugin.yaml`) and the program it runs. This example trims trailing spaces from every
line and logs how many lines it changed. It makes no model call. The page's test writes the two files below into a
temporary workspace and runs them through `dockitchen.testing.contract.check_step`, so they are the real ones.

`plugins/trim-space/plugin.yaml`:

```yaml title="plugin.yaml"
name: trim-space
api_version: 1
kind: step
description: Remove trailing spaces from every line of the document.
command: ["{python}", "trim_space.py"]
files: [trim_space.py]
timeout: 60
reproducible: true
```

`plugins/trim-space/trim_space.py`:

```python title="trim_space.py"
from dockitchen import step_api


def trim(doc: str, ctx: step_api.StepContext) -> str:
    lines = doc.split("\n")
    out = [line.rstrip() for line in lines]
    ctx.log(f"trimmed {sum(a != b for a, b in zip(lines, out))} line(s)")
    return "\n".join(out)


if __name__ == "__main__":
    step_api.run(trim)
```

`step_api.run(fn)` reads the job, calls `fn(document_text, ctx)` and sends the result. If `fn` raises, it sends an
`error` and exits 1. To refuse a job on purpose (it lacks a target or a param it needs), raise
`step_api.Refused("needs ...")`: the step fails with your message. Any other exception, or returning anything but the
text, is a crash, and `dockitchen plugin check` fails a step that crashes (0.7). While `fn` runs, `print()` goes to stderr, so a stray print cannot break the protocol; the engine
keeps the last 40 lines of stderr and shows them when the step fails.

## Register it

Name the manifest in the workspace file (or the org pack's), relative to the file that names it:

```yaml
plugins:
  trim-space: plugins/trim-space/plugin.yaml
```

Check it, with no model or network call:

```text
dockitchen plugin check trim-space
```

The check runs the step on a one-paragraph document and passes when it returns a result. A step that answers with a
protocol `error` of its own (for example "needs params.x" when the check gives it no params) also passes: that is
correct use of the protocol. Junk on stdout, no result, a non-zero exit without a result, a timeout, or reading a
secret the manifest does not declare fail. See [the plugin API](../reference/plugin-api.md#contract-checks).

## Use it in a document

Add a step file to the document's `recipe/steps/`, for example `s001-trim.md` after the step it should follow:

```yaml
---
id: s001
after: seed
action: plugin
plugin: trim-space
params: {mode: strict}
---
Optional note for the step. The program receives it as `ctx.note`.
```

`params:` reaches the program as `ctx.params`. `target:` (as for other steps) reaches it as `ctx.target`. The files
under the document's `sources/` folder reach it as `ctx.sources`, a map from name to absolute path.

Run it like any step: from Claude Code ("run that step", the `run_step` tool), or with `dockitchen run <doc> <step>` in a
clone (see [Running without a server](run-without-a-server.md)). The run folder records the plugin's name and where it came from
(`plugin trim-space workspace:<path>`), a hash of the manifest and its `files:` (`code`), the log lines, and any
findings, variants and files.

## Ask for a model call

A model call goes through the engine, which picks the backend, records the call in `call.md` and owns the keys. The
step never sees a backend key.

```python
def polish(doc: str, ctx: step_api.StepContext) -> str:
    return ctx.model("Fix typos. Return the whole document.", doc, role="writer")
```

`role` is one of `writer`, `reviewer`, `meta-review`, `design` or `template`; the engine resolves it like any other
call of that role (see [connect a model](connect-a-model.md)). A plugin's call does not read the document's recorded
default model, so it follows the role's configured model. `ctx.model(..., model="anthropic:claude-haiku-5-5")` names
one. A call the engine cannot serve raises `step_api.ModelCallError`.

Other helpers: `ctx.add_asset("out/chart.png")` records a file the step wrote (a path inside the run folder),
`ctx.review(findings)` reports [findings](write-a-reviewer.md#findings-from-a-step), and `ctx.variant("short", text)`
keeps another version as `variants/short.md`.

## Secrets

A step sees only the secrets its manifest declares. The manifest is the only place that declares them:

```yaml
secrets: [PUBLISH_TOKEN]
```

The engine looks each name up (environment first, then the OS keychain) and sets it in the step's environment;
`ctx.secret("PUBLISH_TOKEN")` reads it. A step file may add `secrets: [...]` to its front matter, but only to narrow
the list: a name the manifest does not declare stops the step. A backend key (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
`GEMINI_API_KEY`, `OPENROUTER_API_KEY`) is never in the step's environment, and a manifest that declares one is
refused; a step that needs a model calls `ctx.model`.

## What the step runs in

The step runs in its run folder, in its own process group, with a minimal environment (`PATH`, `HOME`, `LANG`,
`TMPDIR`) plus its declared secrets. After `timeout` seconds (default 600, model calls included) the whole group is
killed. A step that writes junk to stdout, exits non-zero or hangs stops with a message that names the plugin and
shows the tail of its stderr; nothing from the run is committed. This is not a sandbox: see
[SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md).

A plugin step goes stale when its manifest or a file in its `files:` list changes, and when a file in the document's
`sources/` folder changes. `reproducible: false` makes a rerun reuse the prior run unless its inputs changed.

A step that needs packages the engine's Python lacks (a browser driver, say) names a workspace interpreter with
`venv: alt` in its manifest; the workspace's `venvs:` map says where `alt` lives, and `{python}` in `command` becomes
it. The engine checks that interpreter like any other code it runs (`dockitchen trust`). `PYTHONPATH` then holds a
per-run folder with only `dockitchen/__init__.py` and `step_api.py` in it, plus the workspace's `plugin_pythonpath`:
`import dockitchen.step_api` works there, and nothing else of dockitchen is importable (the venv's own packages are
never shadowed by the engine's). The folder is removed after the run.

`max_calls: 2` says a run makes at most two model calls (default 1). It is a ceiling: when the manifest sets it, a
call past it gets a `model_error` (`step_api.ModelCallError` in Python) and the step goes on without it. The app shows
it as "Up to N model calls" before a run. A manifest without the key has no ceiling.

When a step saves a PNG, JPEG, WebP or GIF (`ctx.add_asset`) and returns an image element that points at it, the
engine copies the file to `images/out/<doc>-<sha10>.<ext>` (the first 10 hex digits of the file's sha256) and points
the element there, so the image is part of the document and gets committed. Other files stay in the run folder.

## Make an image maker

The app's **Make image** runs the document's image maker: a step plugin named by the template's top-level
`image_maker:`, else by `defaults.image_maker` in the workspace file or the org pack (the template's wins, whole). With
neither, the app's Image dialog has no Make one choice. The setting is the plugin's name, or
`{plugin: acme-figure, params: {image_style: sketch}}` to tell the maker which style to draw in. Make image adds and
runs a step like this one:

```yaml
---
id: s261214120000-acme
after: s261214110000-acme
action: plugin
plugin: acme-figure
scope: paragraph        # image when the target is img:<name>
target: p4              # p<n>, or img:<name> (a named image or placeholder)
params: {where: after}  # after: the image goes after the target; replace: it takes the target's place
---
A bar chart of March sales by region
```

The maker gets `ctx.target` (`p<n>` or `img:<name>`), `ctx.note` (the description the writer typed) and
`ctx.params["where"]` (`after` or `replace`; the app's default is `replace` on an image, `after` on a paragraph). The
setting's params arrive in `ctx.params` beside `where` (with `params: {image_style: sketch}` the step's params are
`{image_style: sketch, where: after}`), so a replay runs the maker with the same ones. It
returns the whole document with the image placed: the target's block, then the image line after it, or the image line
in the target's place. It saves the picture in its run folder and records it with `ctx.add_asset("figure.png")`, and
the image line points at that file (`![A bar chart of March sales by region](figure.png)`); the engine copies it to
`images/out/`, as above. Keep the target's id marker on the block you keep, so the next steps still find it.

A maker that asks the model to write a figure (HTML, say) and renders it names its interpreter with `venv:` and its
ceiling with `max_calls:`. If its rendering is not byte-for-byte the same each time (a browser's PNG usually is not),
set `reproducible: false` in the manifest: a replay then reuses the image it made instead of making a new one and
counting the document as changed. A rerun with `--fresh` makes a new picture with a new file name; the old file in
`images/out/` stays until you delete it.

## Not Python

Any program works. Read one JSON line from stdin (the `job`), write JSON lines to stdout, end with exactly one
`result` or `error`. The messages are in [the plugin API](../reference/plugin-api.md#the-wire-protocol) and the
[published schema](../reference/schemas/step-message.schema.json). Set `command` to the program's argv.
