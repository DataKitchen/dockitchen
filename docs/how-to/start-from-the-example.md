# Start from the example workspace

The example workspace has three finished documents with recorded runs, so you can look at a whole document before you
make one.

1. Clone it: `dockitchen clone example-site` (into `~/example-site`; it is named `example-site`). It is private until
   DocKitchen goes public; if git refuses, ask for access, or start your own with `dockitchen init <folder>`.
2. `cd ~/example-site && dockitchen doctor` checks git, the version the workspace needs and the settings.
3. `dockitchen status <doc>` on each document shows its steps and what is current.
4. `dockitchen check-replay` replays the recorded runs with no model and tells you whether they still match.
5. `dockitchen library` builds the Library page; open it to see all three documents.
6. Start the app (below) and look at the three documents there, with their flow, text and status. See
   [Start, review and publish from the app](use-the-app.md).
7. Connect a model (see the workspaces how-to) before you run anything that is not recorded.
8. In the document with a mid-review, pick the review points to apply (`dockitchen meta-review`).
9. Draft the brief-only document: it has a brief and no steps yet.
10. `dockitchen publish-queue` publishes to the example destination.
11. `git log` shows every step as a commit: that is the history of the work.

## Open the app

When you said yes to the example on the first run (`dockitchen` with no workspace yet), the first run already wrote a
single-user server config for it, `serve/default.yaml` in your user config folder, and started the app. To start it
again later (or after you cloned the example yourself and wrote that file, as
[Open the app](use-the-app.md#open-the-app) shows):

```sh
dockitchen serve --config ~/.config/dockitchen/serve/default.yaml --single-user
```

It asks for your owner account the first time, then prints `ready default 8765`. Open `http://127.0.0.1:8765` and
sign in. To start a document, review it, rebuild and publish from buttons, see
[Start, review and publish from the app](use-the-app.md). The code a workspace runs is approved on your computer
first (`dockitchen audit` lists it; see [SECURITY.md](../../SECURITY.md)).
