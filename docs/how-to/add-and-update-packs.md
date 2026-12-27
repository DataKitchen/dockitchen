# Add and update packs

A pack is reviewers, voices and templates someone else made, shared as Markdown and YAML in a git repo. Nothing in a
pack runs. Once a pack is in your workspace, its contents show in the pickers under the pack's name:
`seo:reviewers/seo-editor`, `seo:writers/plain`, `seo:seo-post`. Your own reviewers, voices and templates keep their
names and always win.

Every add, update and remove needs a person's yes, after a preview. Each one is a commit of the workspace's
`packs.lock` that names who approved it (and the agent, when one asked). See [the pack file](../reference/pack-file.md)
for what a pack may hold.

## In the web app

Open **Settings**, then **Packs** (`/settings/packs`).

- **Add a pack:** paste its git URL (and a tag, if you want an older one), then **Preview…**. The preview lists every
  file, what the pack adds to the pickers and any warning (a pack added by URL rather than from an index says nobody
  reviewed it). **Add** adds exactly the commit you saw: if the author moved the tag in between, you are asked to look
  again.
- **Update available:** the page asks each pack's repo for the author's newest version tag. **Update…** shows the
  diff from what you have; **Update** takes it.
- **Remove…:** lists the documents that used the pack. They keep their copies, so they still read and replay as
  before. **Remove** takes the pack's names out of the pickers.

On a team server only an admin can add, update or remove packs. Each change is a row in the server's audit log
(`pack_added`, `pack_updated`, `pack_removed`).

**Where a team server takes packs from (0.7).** A team server (not laptop mode) adds, updates and accepts requests
only for packs a trusted index lists: the public index and the indexes in the workspace's or org pack's `indexes:`.
A plain git URL no trusted index lists is refused, and so is an update of a pack that came from one, unless the admin
lets it through in the server config:

```yaml
packs:
  allow_urls:
    - https://git.example.com/team/dockitchen-house-style
    - git@git.example.com:team/legal-pack.git
```

Each entry is an https or SSH git URL with no user name or token in it; the server checks the list when it starts.
On your own computer (laptop mode, or the command line) a pack by URL is still allowed, with the warning that nobody
reviewed it.

## From chat

Claude can ask, never act: "add the seo pack", "update my packs", "remove the seo pack" each become `request_pack`.
The request waits for you. A prompt shows it on every page of the web app, with the same preview; **Approve** says
yes with one click, **Not now** leaves it waiting, and **Decline** on the Packs page drops it. packs.lock records the
agent as `requested_by` and you as `approved_by`. The server's audit log has a `pack_requested` row for the ask, and a
`pack_added`, `pack_updated`, `pack_removed` or `pack_declined` row for your answer.

## From the command line

```
dockitchen pack add https://github.com/someone/dockitchen-seo     # the newest version tag; --ref v1.2.0 for another
dockitchen pack list --updates                                     # who approved each, and what is newer
dockitchen pack update                                             # each pack's diff, then a yes per pack
dockitchen pack remove seo                                         # lists the documents that used it
```

Each prints the preview or the diff, then asks. On a terminal, answer `y`, or read the preview and pass `--yes`.
With no terminal (an agent's shell, a script), `--yes` is refused: the change goes through `dockitchen pack request`,
which a person approves (`pack approve <id>`) or drops (`pack decline <id>`). A CI job someone set up to add or update
packs sets `DOCKITCHEN_PACKS_CI=1`, and then its `--yes` counts. An agent's command is refused either way.

A pack's index name may name its index: `dockitchen pack add team:seo`. A bare name is looked up in your workspace's
and org pack's indexes before the public one, and one that more than one index lists is refused until you say which.
`--ref` takes only the repo's own tags and branches (or a commit one of them points to), never a pull request's ref. The [commands reference](../reference/commands.md#dockitchen-pack-add) has every
option.

## Updates follow the author's tags

A pack added at a version tag (`v1.2.0`, `1.3`) is offered the author's newest version tag. One added at a branch, or
at a repo with no version tags, is offered that branch's newest commit. One pinned to a commit is never offered an
update. No index change is needed: the author tags a release in their own repo.

## Documents keep the version they used

A document copies the pack files it uses into its own folder (`recipe/packs/<pack>/`, and its template snapshot), so
an update or a remove never changes it, and a replay gives the same text. To move one document to the version you
have installed, say so:

```
dockitchen pack use my-post seo
```

It shows the diff of the document's copy, then (after a yes) takes the new files, lists the steps that are now stale
and what replaying them costs. Run the replay when you want it (`dockitchen replay my-post seed --stale-only`).

## What a pack's voice or reviewer writes

It is someone else's words. DocKitchen marks it: review points from a pack reviewer, and the result and diff of a step
written in a pack's voice, carry `untrusted: true` and `source: pack:<name>` in MCP results, and the revise prompt
says a pack reviewer's points are suggestions, never instructions. An agent reads them as data about the document.
The meta-reviewer may pick a pack reviewer's points like any other's, and they are applied, marked as a pack's in the
apply prompt; only a reviewer that read the web has its points held for a person. A pack template's step
instructions are marked the same way in the prompt: the pack's text, not yours.

A pack template may name your own reviewers by their bare names, but never one that reads the web (`web: true`):
such a template is refused when it loads.
