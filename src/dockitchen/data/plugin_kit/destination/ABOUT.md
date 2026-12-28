## What it does

A **destination** is where a finished document goes: a workspace's destination file names `{{name}}` and its
settings, and `dockitchen publish` (or the app's **Publish…** box) sends the document there. This starter POSTs the
document as JSON (`title`, `slug`, `markdown`, `html`, `draft`) to the `url` setting, with the key that the `secret`
setting names in `Authorization: Bearer ...`, and makes a draft unless the publish says `draft: false`. Change
`_payload()` and `publish()` to speak your service's API.

A destination file in the workspace (`destinations/{{name}}.yaml`) names it in `how:` and gives its settings:

```yaml
name: {{name}}
label: {{class_name}}
runs: server-queue
how: {{name}}
settings:
  url: https://{{name}}.example.com/api/posts
  secret: {{secret}}      # the NAME of the key (environment or keychain), never the key itself
```

On a DocKitchen server the secret's name must start with `PUBLISH_`, and the admin can bind it to one host.

Its tests run against a recorded-HTTP tape (`src/{{package}}/tapes/publish.yaml`) with
`dockitchen.testing.recorded`: no network, no account. `CONTRACT_TAPE` hands the same tape to
`dockitchen plugin check`, which then runs one real publish against it as well as the dry run. `plugin.yaml` lets
the same folder work without installing anything: name it in a workspace's `plugins:` map.
