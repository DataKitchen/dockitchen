# Write and share a plugin

A plugin is a Python package that adds one thing to DocKitchen: a model backend, a step, a publish destination, an
image maker or a notifier. Anyone who installs the package with pip gets it; DocKitchen finds it through the
`dockitchen.plugins` entry-point group. This page makes one, tests it with no account, and shares it.

Plugins are code, and code runs with the full privileges of whoever installs it. Reviewers, voices and templates are
not plugins: they are content, shared as packs.

**Where this is done.** On your own computer, in a new folder outside any workspace, with DocKitchen installed.

## Make the package

```text
dockitchen plugin new destination wiki
```

The kind is one of `backend`, `step`, `destination`, `image_maker` or `notifier`. The name is lowercase letters,
digits and hyphens. The command makes `dockitchen-wiki/`:

| File | What it is |
| --- | --- |
| `pyproject.toml` | the package `dockitchen-wiki`, and the entry point `wiki = "dockitchen_wiki.plugin"` in the `dockitchen.plugins` group |
| `src/dockitchen_wiki/plugin.py` | the plugin: `KIND`, `NAME`, `API` (the plugin API versions it supports, `">=1,<2"`) and the plugin itself, a small one that works |
| `src/dockitchen_wiki/plugin.yaml` | the manifest, for a step or a destination: a step's command and files; for a destination, a way to use the folder from a workspace without installing it |
| `src/dockitchen_wiki/tapes/publish.yaml` | a destination only: the recorded HTTP exchange its tests replay |
| `tests/test_plugin.py` | the contract check, and tests of what the plugin does |
| `README.md` | what it does and how to try it, for the people you share it with |
| `.github/workflows/ci.yml` | tests every push on Linux and macOS; publishes a `v*` tag to PyPI with trusted publishing |

What each kind's starter does, so you can see it work before you change it:

| Kind | The starter | Replace it with |
| --- | --- | --- |
| `backend` | answers each call itself with a line counting the words it was sent | a call to your model service in `complete()` |
| `step` | logs the document's word count and returns the text unchanged | your change to the text in `step.py` |
| `destination` | POSTs the document as JSON to the `url` setting, with a Bearer token, as a draft | your service's API in `_payload()` and `publish()` |
| `image_maker` | paints a plain square in a colour picked from the prompt | a call to your image service in `generate()` |
| `notifier` | sends `{"title", "text"}` | the shape your chat or incident tool expects in `body()` |

## Try it

```text
cd dockitchen-wiki
python -m pip install -e ".[test]"
python -m pytest
dockitchen plugin check wiki --kind destination
dockitchen plugins
```

All of it passes as made. `dockitchen plugins` lists `destination wiki entry-point:dockitchen-wiki`. Keep both
checks passing as you change the plugin.

## The contract checks

`dockitchen plugin check <name>` runs DocKitchen's contract checks for the plugin's kind, and `tests/test_plugin.py`
runs the same checks from `dockitchen.testing.contract`. They make no model call, and every kind but a step runs
inside an empty recorded-HTTP replay, so a plugin that tries to reach the network fails. A step runs as its own
subprocess, which is not sandboxed: checking one runs its code like any run does.

- a backend builds, and `check()` returns `(status, reason)`;
- a step runs once through the step host and returns a result, and does not read a key its manifest leaves out;
- a destination's `validate({})` returns a list; with `CONTRACT_SETTINGS`, `validate` accepts them and
  `publish(..., dry_run=True)` writes nothing and sends nothing; with `CONTRACT_TAPE`, one real publish runs against
  that tape;
- an image maker has `generate(prompt, start_image, out_path)`;
- a notifier's `body(event, payload)` returns a JSON object for every event.

The [plugin API](../reference/plugin-api.md#contract-checks) has the details.

## Test a destination with recorded HTTP

A destination talks to a service you may have no test account for. Its tests replay saved exchanges instead, with
`dockitchen.testing.recorded`: the code under test sends its requests as usual, the tape answers them, and nothing
reaches the network.

```python
from dockitchen.testing import recorded

def test_publish_sends_a_draft(monkeypatch):
    monkeypatch.setenv("PUBLISH_WIKI_KEY", "test-key")
    with recorded.replay(TAPES / "publish.yaml") as tape:
        result = DESTINATION().publish(DOC, SETTINGS)
    assert tape.requests[0].header("Authorization") == "Bearer test-key"
    assert tape.requests[0].json["draft"] is True
```

The tape lists the requests the code should send, in order, and the answer to each:

```yaml
- request:
    method: POST
    url: https://wiki.example.com/api/posts
    headers: {Content-Type: application/json}
  response:
    status: 201
    json: {id: post-1}
```

A request that does not match, one more than the tape holds, or an entry never asked for fails the test with a
message that says what was sent and what was expected. Write tapes by hand from the service's API documentation,
with made-up keys: never a real one. To test an error, give an entry `status: 401`, and check that `publish` raises a
`ValueError` with a reason a person can act on. The [reference](../reference/plugin-api.md#recorded-http) lists every
key.

## Secrets

Never put a key in a file. A setting names the key (`secret: PUBLISH_WIKI_KEY`), and the plugin reads it with
`dockitchen.keys`: the environment first, then the keychain. In DocKitchen 0.7 a destination reads it with
`keys.get_for(name, url)`, which refuses a key the server has bound to another host, and sends with
`dockitchen.publishers.net.request`, which never follows a redirect and, on a server, refuses private addresses. The
generated destination uses both. On a server a destination's key must be an environment variable whose name starts with `PUBLISH_`. Keep keys
out of errors, logs and the publish record.

## Share it

1. Fill in the description in `pyproject.toml` and the README, and add a licence: a `LICENSE` file and `license` in
   `pyproject.toml`.
2. Push the folder to a git repo you own. Anyone can install it from there:
   `pip install git+https://github.com/<you>/dockitchen-wiki`.
3. To publish it on PyPI, add the repo as a trusted publisher of `dockitchen-wiki` on PyPI (workflow `ci.yml`,
   environment `pypi`), then push a tag such as `v0.1.0`. The workflow tests it and publishes it. No PyPI token is
   stored anywhere, and each release carries a PyPI attestation that ties it to your repo and the CI run, which
   people can check as in [Verify a release](verify-a-release.md).

Who runs it:

- **On a laptop**, an installed plugin runs, like any package you install.
- **On a team server**, the admin installs the package with pip, allows it in the server's config, and restarts.
- **A team** pins the version where it pins DocKitchen: its install command or requirements file.

Pick a name no built-in uses: two plugins of the same kind and name shadow each other, and `dockitchen plugins` shows
which one won. When DocKitchen moves to a new plugin API version, widen `API` once
your plugin works with it.
