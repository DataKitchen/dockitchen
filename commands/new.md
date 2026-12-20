---
description: Start a new DocKitchen document from a template
argument-hint: "<template> <what the document is about>"
---

Use the dockitchen skill. Start a new document from a template with the DocKitchen MCP tools, following the skill's
"Before anything" and "Start a document" sections:

1. Call `workspace` and follow what the skill says about its answer.
2. Call `list_templates` and pick the template from the request below; ask only if it is unclear. Call
   `show_template` for its inputs.
3. Choose a short kebab-case document name, map the request to the template's inputs, and ask only for missing
   required ones.
4. Call `new_document`, quote the `a first draft costs N model calls` line it answers, and wait for the user's go.
5. Then call `draft`, follow the job with `job_status` and `job_result`, and give the user the `open_document` link.

Request: $ARGUMENTS
