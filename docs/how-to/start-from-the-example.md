# Start from the example workspace

The example workspace has three finished documents with recorded runs, so you can look at a whole document before you
make one.

1. Clone it: `dockitchen clone example-site` (into `~/example-site`; it is named `example-site`). It is private until
   DocKitchen goes public; if git refuses, ask for access, or start your own with `dockitchen init <folder>`.
2. `cd ~/example-site && dockitchen doctor` checks git, the version the workspace needs and the settings.
3. `dockitchen status <doc>` on each document shows its steps and what is current.
4. `dockitchen check-replay` replays the recorded runs with no model and tells you whether they still match.
5. `dockitchen library` builds the Library page; open it to see all three documents.
6. `dockitchen app` prints a link and opens the app: look at the three documents there, with their flow, text and
   status. See [Start, review and publish from the app](use-the-app.md).
7. Connect a model (see the workspaces how-to) before you run anything that is not recorded.
8. In the document with a mid-review, pick the review points to apply (`dockitchen meta-review`).
9. Draft the brief-only document: it has a brief and no steps yet.
10. `dockitchen publish-queue` publishes to the example destination.
11. `git log` shows every step as a commit: that is the history of the work.

## Open the app

Run `dockitchen app` in the workspace. It prints `DocKitchen app: <link>` and opens your browser on it. The link
works for this run only. To start a document, review it, rebuild and publish from buttons, see
[Start, review and publish from the app](use-the-app.md). The code a workspace runs is approved on your computer
first (`dockitchen audit` lists it; see [SECURITY.md](../../SECURITY.md)).
