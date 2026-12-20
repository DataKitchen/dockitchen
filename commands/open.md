---
description: Print a link to a DocKitchen document
argument-hint: "<doc>"
---

Use the dockitchen skill. Print the link to the document below in the DocKitchen web app. This command only prints a
link; it publishes nothing and changes nothing.

1. Call `open_document` with the document's name.
2. Print its `url` as a link. If the document does not exist, say so and show the names `list_documents` gives.

Document: $ARGUMENTS
