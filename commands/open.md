---
description: Print a DocKitchen document's canvas link
argument-hint: "<doc>"
---

Use the dockitchen skill. Print the canvas link of the document below. This command only prints a link; it publishes
nothing and commits nothing on its own.

1. Run `dockitchen workspace --json` and follow what it says.
2. Read the document's link from `flow_canvases.json` in the workspace's `state` folder (a map of document name to
   an entry: its `url`, or the entry itself when it is a string) and print it. `dockitchen canvases` only rebuilds canvases; it does not list links.
3. If the document has no link yet, say so, and ask the user whether to publish its canvas. Only after they say go,
   build it with `dockitchen canvases rebuild --doc <doc>`, publish it as the skill's "Flow canvas" section says,
   record the link as the workspace's rules say, and print it.

Document: $ARGUMENTS
