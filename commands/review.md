---
description: Run a DocKitchen review round on a document
argument-hint: "<doc> [step] [reviewers]"
---

Use the dockitchen skill. Run a review round on the document (and step, and reviewers, if named) below with the
DocKitchen MCP tools, following the skill's "Reviews" section:

1. Call `workspace` and follow what the skill says about its answer.
2. Call `status` for the document to find its current step and version (or use the step named below).
3. Say the cost (one call per reviewer, plus the meta-review and its apply) and wait for the user's go.
4. Call `review` (the document's panel unless reviewers are named; `after` for a named step) and follow the job with
   `job_status` and `job_result`.
5. Call `review_points` and show every point, numbered per reviewer, then the meta-review's picks and the new
   version's `diff`. Give the user the `open_document` link.

Document: $ARGUMENTS
