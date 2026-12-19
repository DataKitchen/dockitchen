# Start, review and publish from the app

The app is a web page that runs on your own computer. You start documents, read them, comment, pick review points,
rebuild and publish with buttons instead of commands. It runs the same `dockitchen` commands you would type, so the
history in git is the same.

## Open the app

The app is served by `dockitchen serve`. For one person on their own computer, write a config file for your workspace
(any name; `~/.config/dockitchen/serve/default.yaml` is the one the first run writes for the example):

```yaml
instance: default
workspace: ~/my-workspace
single_user: true
port: 8765
```

and start the server with it:

```text
$ dockitchen serve --config ~/.config/dockitchen/serve/default.yaml --single-user
Owner email: you@example.com
...
ready default 8765
```

The first start asks for the owner account: your email, your name and a password, typed twice. Then open
`http://127.0.0.1:8765` and sign in with that email and password.

- The app listens on this computer only (127.0.0.1). Nobody else can open it.
- Every page needs you signed in. The session lasts across restarts of the server, so a step command's `open:` link
  works in a browser that is signed in, and goes to the sign-in page in one that is not.
- When the workspace has a `site/` folder, the server builds it and serves a preview of the built site at
  `/preview/`, on the same port and behind the same sign-in; the Documents page links to it. Opening it takes you to
  a private link under `/preview/c/` that works for an hour (open `/preview/` again for a fresh one). The site's own
  scripts run sandboxed there, so they cannot act as you in the app. A publish or an edit under `site/` builds it again. A
  `site/` folder you add after the server starts is served from the next start.
- Press Ctrl-C to stop the app. A job that is running is not stopped: it runs in its own process and goes on. Its result shows in Jobs the next time you start the app.
- To keep it running in the background, and start it again after a restart of the computer, run
  `dockitchen serve service install --config <file>` once. It prints the commands that start the service.

While the app runs on a workspace, the commands that make a step print one more line, `open: <link>`, and their
`--json` output has a `url`. The link opens the app on that step. It prints nothing extra when the app is not running.

`dockitchen app`, which earlier versions used, is retired: it says that `dockitchen serve --single-user` replaced it, and
does nothing else.

## Run two instances

One server serves one workspace, so two workspaces (or a team's server and your own) are two instances. Give each a
config file with its own `instance` name and `port`:

```yaml
# ~/.config/dockitchen/serve/team.yaml
instance: team
workspace: ~/team-workspace
single_user: true
port: 8765
```

```yaml
# ~/.config/dockitchen/serve/mine.yaml
instance: mine
workspace: ~/my-workspace
single_user: true
port: 8766
```

Start each with its own file, in its own terminal or as its own service
(`dockitchen serve service install --config <file>`, once per file). Each has its own state folder
(`~/.dockitchen/<instance>`), owner account, sessions and jobs: signing in to one does not sign you in to the other.
A second instance on a port another one holds is refused, naming the instance that holds it, and so is a second copy
of the same instance. For AI tools, add each instance's MCP under its own name; see
[Using it from AI tools](use-it-from-ai-tools.md#two-instances).

## Documents

**Documents** lists every document in the workspace: title, template, status, last step, words and when it changed.
The status tells you the next thing to do. Use the search box for a title or a template, and **Open** to see a document.
The **New document** button leads to the templates.

A row shows "Can't read this document: <reason>" when its files are broken. The other documents still show.

The **⋯** menu at the end of each row has **Open**, **Make another like this**, **Save as template…** and
**Delete…**. Delete asks again before it removes anything.

## Templates

**Templates** lists the templates in the workspace. Open one to see how it works: its steps, reviewers, rules and the
documents made from it. Under **Start a document** fill in the inputs and press **Start document**, or
**Save brief only** to keep the brief and write nothing yet. The page shows the cost in model calls first.

A template that does not load shows why, and cannot start a document.

## Read, comment, rebuild

Open a document to see its flow. Click a step to read its text. The bar at the top shows the status and one button
for what comes next:

- **Write the first draft** for a document that has only a brief. It asks first and says how many model calls it takes.
- **Rebuild (N picks)** after a review: apply the review points you picked. **Rebuild (N changes)** applies your
  edits, comments and switched points. It asks "Rebuild with these changes?" first. When the template's
  `review.meta.auto` is `false` (or the document's `auto_meta`), **Review this draft** still runs the meta-reviewer
  after the reviewers, so its picks start switched on; only applying them waits for Rebuild.
- Nothing, while a job runs. The bar shows progress and **Cancel**.

The text panel takes 60% of the window (all of it on a phone). The flow opens with its history collapsed: the
inputs and the latest steps show, and **Show full history** unfolds the rest. In the text panel you can edit a paragraph, comment on it, switch review points on or off, ask for a review (**Review this draft**), and **Pick this
version** when a document has more than one. Hand edits make no model call.

A document saved with a newer dockitchen opens read only. The bar says "Saved with dockitchen X. Upgrade to edit."

Picks on a review that is already applied are not changed in the app. Ask Claude to change them.

## Images

On the latest draft, when it can change (not read only, not made from an earlier brief), an **Image** button sits
beside **Comment** on the paragraph or picture you point at. It opens one dialog; pick what to do in it:

- **Use my own picture**: drop a file, paste one, or give its address (http or https; it must be a public address).
  PNG, JPEG, WebP or GIF, up to 10 MB. Alt text is required; the caption is optional. **Where**: after the paragraph,
  or on a picture after it or in its place (the default). No model call: it is a hand edit step, and the file is saved
  in the document's `images/out/` folder.
- **Make one**: say what the picture should show. The choice says "up to N model calls" for the document's image
  maker, and it never makes more. It runs as a job; the image shows when the job is done. The first time a maker's
  code runs, the app asks you to trust it (**Run it**). The choice is there only when the document has an image maker
  (its template's `image_maker`, or `defaults.image_maker` in the workspace file or org pack). Make one on a picture
  the maker made draws it again from the new description.
- **Remove this image** (on a picture or a placeholder, never on text): press **Remove image**, then **Yes, remove
  it** in the same dialog. A hand edit step takes the picture out of the draft. No model call. The step is in the
  history like any edit, so an earlier version still has the picture. The image's file stays in the document's
  `images/` folder, because other steps may refer to it.

If the draft changed after the page showed it (someone else's step, say), the dialog answers "the draft changed" and
changes nothing; reload and try again.

A picture the writer could not make shows as a dashed **Missing image** box with its description and one button,
**Add image…**, which opens the same dialog. Your own picture or a made one replaces the box by default; Remove
takes it out.

## Jobs

**Jobs** (top right) lists the drafts, reviews, rebuilds and publishes you started, running first. Each shows its
progress and the time left. **Cancel** stops a running job and removes the steps it added that did not finish, so
nothing half-made is saved. Only one job runs on a document at a time. The button says "Wait: <status>" until the job
is done.

## Publish

**Publish…** opens the Publish box. Pick where the current version goes, add **Notes (optional)** and settings such
as the slug, and press **Publish**, then **Yes, publish**. A destination with a preview, such as LinkedIn, shows the
text as it will look.

Where a document goes depends on the destination's `runs` setting:

- `runs: local`: the app publishes it from the Publish box, on this computer.
- `runs: server-queue`: the box requests it, and the publish server publishes it. The result shows when it is done.

A destination that runs a program (`how: command`), such as a social calendar or a Google Doc, publishes like any other: the server runs the program with the document. A password or token it needs is an environment variable on the server that starts with `PUBLISH_`; if it is not set, the publish says which one is missing. Such a destination must also list `files:`, the code it runs (workspace paths); approving it covers exactly those files, so list everything the command runs, including what its scripts import.

**Copy as Markdown**, one of the choices in the Publish box, puts the text on your clipboard and records nothing.

## Code that asks first

A document can run code: a python step, a plugin, or a command. Before it does, the app shows "This document runs code
from <source>" with the first lines of the code. Read it. **Run it** approves it and starts the job again.

An approval follows the file's content. A copy of the same file does not ask again. A file that has changed asks again.
A Python venv is approved as a whole install. Approving a file never approves a command or a venv.

To see all the code and every host a workspace uses, without running any of it, run `dockitchen audit`.

CI cannot answer. A job that runs workspace code there sets `DOCKITCHEN_TRUST=all`, and that includes
`dockitchen check-replay`. The GitHub Action already sets it by default; see
[Run DocKitchen in CI](run-dockitchen-in-ci.md). A step that is refused during a replay exits 1.

## Settings and Instructions

**Settings** shows the **Writer model** and **Judge model** (change them, then **Save changes**), the voices,
reviewers and image styles from the org pack, and the git state with **Pull** and **Push**. Press **Edit** on a voice,
reviewer or image style to change its text in place, then **Save**: the file is checked and committed (and pushed under
auto-sync), and templates use the new text from their next step. If someone saved the same file since you opened it,
the save is refused: close it, open it again and redo your change.
**Instructions** is a short guide to the app, and then the workspace's own instructions, if it has any.

## Leave it running or stop it

The app watches the workspace. When a teammate's pull or a CLI command changes a document, its status and text update
without a reload. Press Ctrl-C in the terminal to stop it. See the [commands reference](../reference/commands.md) for
`serve`, `trust` and `audit`.
