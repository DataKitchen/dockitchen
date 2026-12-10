---
description: Run a DocKitchen review round on a document
argument-hint: "<doc> [step] [reviewers]"
---

Use the dockitchen skill. Run a review round on the document (and step, and reviewers, if named) below, following the
skill's "Reviews" section and its "Review this draft" row:

1. Run `dockitchen workspace --json` and follow what it says.
2. Run `dockitchen status <doc>` to find the current step (or use the step named below).
3. Say the cost (reviewers + 2 calls) and wait for the user's go.
4. Run `dockitchen add <doc> review --scope document --after <step> --reviewers <panel>` (the document's panel unless
   reviewers are named), then `dockitchen run <doc> <new step>`.
5. Show every review point, numbered per reviewer, then the meta-review's picks and the new version's diff. End on the
   canvas, as the skill says.

Document: $ARGUMENTS
