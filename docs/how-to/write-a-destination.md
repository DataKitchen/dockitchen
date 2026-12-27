# Write a destination

A destination is where a finished document goes. Four ship with DocKitchen: `file` (a file in the workspace),
`command` (a program that reads the document on stdin), `webhook` (a JSON POST) and `website` (a page in the
workspace's site folder, built by `dockitchen site build`). Write your own when the document must go somewhere else.

**Where this is done.** A destination is a file (and, for your own, code) in the content repo or an org pack: write
it in a clone and commit it. On a team server, people publish to it from the web app's **Publish…** box or from Claude
Code; see [Publishing and CI](../server/publishing.md).

A destination is a class or an object with three methods and a name:

```python
from dockitchen.publishers import PublishResult


class Wiki:
    name = "wiki"
    CONTRACT_SETTINGS = {"folder": "wiki"}

    def validate(self, settings: dict) -> list[str]:
        """Problems with the settings, one sentence each. Run before anything is published. Do not touch anything."""
        return [] if settings.get("folder") else ["wiki needs folder: a folder in the workspace"]

    def preview(self, doc, settings: dict) -> str:
        """What a publish would do, as text."""
        return f"would write {settings['folder']}/page.md"

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        if dry_run:
            return PublishResult(target="(dry run)", record={})
        ...  # write the page
        return PublishResult(target="wiki", record={"path": "wiki/page.md"})


DESTINATION = Wiki
```

- `doc` is the document: `doc.render(markers=False)` is its Markdown, `doc.elements` its parts. The helpers in
  `dockitchen.publishers.base` (`markdown_of`, `html_of`, `title_of`, `slug_of`) cover the common needs.
- `settings` are the destination file's settings and the publish's own (slug, description and the like), plus `doc_root`, the
  document's folder. A value that is a JSON array or object becomes a list or dict
  (`--set 'argv=["./publish.sh", "--live"]'`), `tags` is a comma list (`--set tags=a,b`), and anything else is a
  string. The publish queue passes list and dict settings the same way.
- A publish request (`dockitchen publish-queue request`) may set only `slug`, `title`, `description`, `tags`, `date`,
  `draft`, `author` and `topic`. Where and how a document is sent (`url`, `secret`, `argv`, `path`, `site_dir`, ...)
  stays in the destination file, so a request cannot redirect a publish.
- Drafts (0.6.2): say your destination can hold a draft with `drafts = True` on the class (or `DRAFTS = True` at the
  top of a `publishers:` file), and when `settings["draft"]` is `"true"` keep the post off the live site (a draft
  post, front matter `draft: true`). Agents may publish live (0.6.5), but where `publish: agents_live: false` is set, a
  publish an agent makes (Claude through MCP, a command run with no terminal) reaches your destination only if it can
  hold a draft; without it, agents are refused and only a person publishes to it. See
  [Agents can publish live](../server/publishing.md#agents-can-publish-live).
- A failure is a `ValueError` with the reason. The publish stops, nothing is recorded in `published.json`, and
  DocKitchen shows the reason.
- `dockitchen publish <doc> <step> --dry-run` runs `validate` and prints `preview`; it never calls `publish` and
  never writes anything. `publish(..., dry_run=True)` must write nothing too: the contract check calls it.
- The `record` you return is stored in `published.json`; a republish may use it to replace only what this document
  wrote. Never put a secret in it.
- Unpublish (optional): a method `unpublish(self, doc, settings, record)` (or, for a publisher file, a module-level
  function `unpublish(doc, settings, record)`) takes the page down again. `record` is the document's `published.json`
  entry. A website page should get `draft: true` and keep its file (`dockitchen.publishers.base.set_draft` changes
  only that line). Return a `PublishResult` whose record has `path`, the file it changed. Without it, the destination
  has no Unpublish.
- Secrets: take the name of a key in a setting (the `webhook` destination's `secret`) and read it with
  `dockitchen.keys.get_for(name, url)`, never the key itself, and send with `dockitchen.publishers.net.request(...)`.
  On a server that keeps the secret to the host it is bound to, refuses redirects and refuses private addresses (see
  [the Destination reference](../reference/plugin-api.md#destination)).

## Register it

Put the class in a `.py` file next to a manifest:

```yaml
name: wiki
api_version: 1
kind: destination
description: Write the document into the team wiki folder.
module: wiki.py
contract_settings: {folder: wiki}
```

`module` is the file, relative to the manifest, that defines `DESTINATION` (a class, or an object). Name the manifest
in the workspace file:

```yaml
plugins:
  wiki: plugins/wiki/plugin.yaml
```

A package can ship a destination through the `dockitchen.plugins` entry-point group instead: the entry point's module
defines `KIND = "destination"`, `NAME`, `API_VERSION = 1` and `DESTINATION`. The older `publishers: {name: file.py}`
map still works (a function `name(doc, settings) -> PublishResult`); a name in that map wins over a `plugins:`
manifest of the same name. Don't name a destination after a built-in (`file`, `command`, `webhook`, `website`,
`local-site`): a built-in always wins, and the plugin is refused. On a server, an installed package runs only when the
server config's `plugins: allow:` names it.

## Check it

```text
dockitchen plugin check wiki
```

The check calls `validate({})` and expects a list of strings. If the destination supplies contract settings (a
`CONTRACT_SETTINGS` attribute, or `contract_settings` in the manifest), it also calls `validate` with them and runs
`publish(doc, settings, dry_run=True)` in a temporary workspace with an empty `site/` folder, and fails if anything
under the temporary folder changed. Without contract settings the dry run cannot be exercised (real settings make a
destination refuse before it writes), so the command prints a note and does not fail. The check cannot see writes
outside the temporary folders, so keep a dry run free of side effects.

Then add a destination file that names it, commit it, and publish a document to it from the web app's **Publish…**
box or from Claude Code (`request_publish`). In a clone, `dockitchen publish <doc> <step> --to <destination>
--dry-run` shows what would happen without publishing. On a server, the code runs only after someone approves it;
see [Publishing and CI](../server/publishing.md).
