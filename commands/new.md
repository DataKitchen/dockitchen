---
description: Start a new DocKitchen document from a template
argument-hint: "<template> <what the document is about>"
---

Use the dockitchen skill. Start a new document from a template, following the skill's "Before anything" and "Start a
document" sections:

1. Run `dockitchen workspace --json` and follow what it says (install hint, workspace rules).
2. Run `dockitchen template list` and pick the template from the request below; ask only if it is unclear.
3. Choose a short kebab-case document name, map the request to the template's inputs, and ask only for missing
   required ones.
4. Run `dockitchen new <doc> --template <template> --input ...`, quote the `a first draft costs N model calls` line it
   prints, and wait for the user's go.
5. Then draft it: `dockitchen add <doc> draft --scope document --body "<instruction>"` and `dockitchen run <doc> <step>`.
   End on the canvas, as the skill says.

Request: $ARGUMENTS
