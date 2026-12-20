# Share settings across your organization

An organization pack holds what your workspaces share: settings, voices, reviewers, shared template parts and
destinations. Each workspace names the pack in its `org:` key. This page shows both ways to keep a pack, and ends
with one pack two workspaces share.

**Where this is done.** An org pack is a git repo (or a folder) that you edit in a clone and commit. On a team server,
the voices, reviewers and image styles it holds can also be edited in the web app's **Settings**.

The examples use a company called Acme. The commands on this page are shown as `text`, so they are not run by the
package's tests; the pack's rules are in [the pack file](../reference/org-pack-file.md).

## Choose where the pack lives

- **One repo for one company: keep the pack in the workspace.** The pack is a folder such as `org/acme`. The
  workspace's own commit pins it, so there is nothing to fetch and nothing to keep in step.
- **Several workspaces or companies: keep the pack in its own git repo.** Each workspace pins one commit of it, with
  `repo:` and `rev:`.

If you are not sure, start with the folder. You can move it out into a repo later.

## Keep the pack in the workspace

Make the folder and its pack file:

```text
org/acme/
  dockitchen.org.yaml
  personas/reviewers/legal.md
  templates/_shared/house.md
```

`dockitchen.org.yaml` holds the settings Acme shares:

```yaml
name: acme
library_title: Acme Writing Library
defaults:
  voice: writers/acme
reviewer_labels:
  legal: Legal
```

Name the folder in `dockitchen.workspace.yaml`:

```yaml
org:
  name: acme
  path: org/acme
```

Run `dockitchen doctor`. It prints `org acme in workspace ok` when the pack loads. Pack files are ordinary workspace
files: edit them, and commit them with the workspace.

## Keep the pack in its own repo

Make the repo with the same layout and commit it. Then pin one commit in each workspace:

```yaml
org:
  name: acme
  repo: git@example.com:acme/dockitchen-acme.git
  rev: "3f2a9c1"
```

Write `rev:` in quotes. A sha made only of digits would otherwise read as a number.

DocKitchen checks the commit out once into its cache. Later commands read the cache and run no git. To have it ready
before you go offline, run:

```text
dockitchen org fetch
```

If the commit can't be checked out, every command stops and names `dockitchen org fetch`. It never runs on the
product's defaults.

## Change a shared rule

In a pack inside the workspace, edit the file and commit it.

In a pack from a repo, the files DocKitchen reads are a read-only cache. A page or command that would change one of
them stops and tells you to edit the pack repo and run `dockitchen org update`. So:

1. Edit and commit the file in the pack repo, and push it.
2. In each workspace, run `dockitchen org update`. It pins the pack repo's `main` (or `--rev <sha>`) and commits the
   changed `rev:`.

To edit a pack from inside DocKitchen, clone the pack repo and point your user config at the clone:

```yaml
orgs:
  acme: {path: /Users/me/acme-pack}
```

Pages then write into the clone. Commit and push it there, then run `dockitchen org update` in the workspaces.
`dockitchen org status` warns while the clone is at another commit than the pin.

## Base templates

A workspace template may extend a base template that lives in the pack. Put the base in the pack's `templates/`
folder, with the files it names beside it:

```text
org/acme/templates/answer-base/
  template.yaml
  brief.md
```

The workspace template names it in `extends:` and holds only what it changes:

```yaml
name: faq-page
label: FAQ page
version: 1
extends: answer-base
```

The base is hidden from the template list: people pick whole templates from the workspace only. A base of the same
name in the workspace wins over the pack's. A base cannot extend another template (one level only). `dockitchen new`
copies the base's files into the new document's snapshot, so a replay never reads the pack.

## One pack, two workspaces

Acme has a legal workspace and a marketing workspace. Both pin the same pack commit:

```yaml
# legal/dockitchen.workspace.yaml and marketing/dockitchen.workspace.yaml
org:
  name: acme
  repo: git@example.com:acme/dockitchen-acme.git
  rev: "3f2a9c1"
```

Each workspace keeps its own documents, state and templates. Both see the same voices, reviewers, labels and
`library_title`. The marketing workspace sets its own `defaults.voice`:

```yaml
defaults:
  voice: writers/acme-marketing
```

Its other `defaults` entries still come from the pack, because maps merge entry by entry. When the pack changes, run
`dockitchen org update` in each workspace. They move together or one at a time.

To see which pack files a workspace has replaced with its own, run `dockitchen org status`. See
[how packs and workspaces combine](../explanation/organization-packs.md) for the rules.
