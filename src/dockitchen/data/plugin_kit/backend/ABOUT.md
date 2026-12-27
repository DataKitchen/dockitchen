## What it does

A **backend** is where DocKitchen's model calls go: a template's or reviewer's `model: {{name}}:<model id>` sends its
calls to this plugin's `complete()`. This starter answers every call itself, with a short line that says how many
words it was sent, so it works with no account. Replace the body of `complete()` with a call to your model service,
read its key with `dockitchen.keys.get("<KEY NAME>")` (environment first, then the keychain), and raise
`dockitchen.backends.BackendError` with a reason when the call fails. `check()` must make no network call: say
`skipped` when the key is not set.
