# Start from the example workspace

The example workspace has three finished documents with recorded runs, so you can look at a whole document before you
make one.

1. Clone it: `dockitchen clone example-site` (into `~/example-site`; it is named `example-site`). It is private until
   DocKitchen goes public; if git refuses, ask for access, or start your own with `dockitchen init <folder>`.
2. `cd ~/example-site && dockitchen doctor` checks git, the version the workspace needs and the settings.
3. `dockitchen status <doc>` on each document shows its steps and what is current.
4. `dockitchen check-replay` replays the recorded runs with no model and tells you whether they still match.
5. `dockitchen library` builds the Library page; open it to see all three documents.
6. Connect a model (see the workspaces how-to) before you run anything that is not recorded.
7. In the document with a mid-review, pick the review points to apply (`dockitchen meta-review`).
8. Draft the brief-only document: it has a brief and no steps yet.
9. `dockitchen publish-queue` publishes to the example destination.
10. `git log` shows every step as a commit: that is the history of the work.
