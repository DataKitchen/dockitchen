# dockitchen-ghost

A DocKitchen publish destination: ghost. A plugin for [DocKitchen](https://github.com/DataKitchen/dockitchen), made with
`dockitchen plugin new destination ghost`.

## What it does

A **destination** is where a finished document goes: a workspace's destination file names `ghost` and its
settings, and `dockitchen publish` (or the app's **Publish…** box) sends the document there. This starter POSTs the
document as JSON (`title`, `slug`, `markdown`, `html`, `draft`) to the `url` setting, with the key that the `secret`
setting names in `Authorization: Bearer ...`, and makes a draft unless the publish says `draft: false`. Change
`_payload()` and `publish()` to speak your service's API.

Settings, in the workspace's destination file:

```yaml
destination: ghost
url: https://ghost.example.com/api/posts
secret: PUBLISH_GHOST_KEY      # the NAME of the key (environment or keychain), never the key itself
```

On a DocKitchen server the secret's name must start with `PUBLISH_`, and the admin can bind it to one host.

Its tests run against a recorded-HTTP tape (`src/dockitchen_ghost/tapes/publish.yaml`) with
`dockitchen.testing.recorded`: no network, no account. `CONTRACT_TAPE` hands the same tape to
`dockitchen plugin check`, which then runs one real publish against it as well as the dry run. `plugin.yaml` lets
the same folder work without installing anything: name it in a workspace's `plugins:` map.

## Try it

```sh
python -m pip install -e ".[test]"
python -m pytest
dockitchen plugin check ghost --kind destination
dockitchen plugins          # lists: destination ghost entry-point:dockitchen-ghost
```

`dockitchen plugin check` runs DocKitchen's contract checks for a destination: the same checks
`tests/test_plugin.py` runs with `dockitchen.testing.contract`. Neither makes a model or network call.

## What is here

| File | What it is |
| --- | --- |
| `pyproject.toml` | the package, and the `dockitchen.plugins` entry point that names `dockitchen_ghost.plugin` |
| `src/dockitchen_ghost/plugin.py` | the plugin: `KIND`, `NAME`, `API` (the plugin API versions it supports) and the plugin itself |
| `tests/test_plugin.py` | the contract check and a test of what the plugin does |
| `.github/workflows/ci.yml` | tests every push; publishes a `v*` tag to PyPI with trusted publishing |

## Share it

1. Add a licence (a `LICENSE` file and `license` in `pyproject.toml`) and fill in the description.
2. Push it to a git repo you own. Anyone can install it from there: `pip install git+https://...`.
3. To publish on PyPI: add the repo as a trusted publisher of `dockitchen-ghost` on PyPI (workflow `ci.yml`, environment
   `pypi`), then push a tag such as `v0.1.0`. No token is stored.
4. On a DocKitchen server, the admin installs it with pip and allows it in the server config; a laptop runs it as
   soon as it is installed.

Plugins run with your full privileges, like any package you install. Read secrets only through `dockitchen.keys`,
never from files, and never put one in a message, a log or a record.

See DocKitchen's [Write and share a plugin](https://github.com/DataKitchen/dockitchen/blob/main/docs/how-to/write-and-share-a-plugin.md)
and the [plugin API](https://github.com/DataKitchen/dockitchen/blob/main/docs/reference/plugin-api.md).
