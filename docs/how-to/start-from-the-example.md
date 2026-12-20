# Start from the example workspace

The example workspace has three finished documents with recorded runs: one that went through review rounds, one in
the middle of a review, and one that has only a brief. Look at a whole document before you make one.

## In the web app

If your server serves the example workspace (ask your admin; any team can run a second instance for it, see
[Install a server](../server/install.md#two-instances-on-one-host)), open it and sign in. Then:

1. **Documents** lists the three documents. Open each one.
2. On the **Canvas** view, the flow shows every step: the brief, the draft, the reviews, the meta-review's picks and
   the versions they made. Click a step to read its text.
3. In the document with a mid-review, switch review points on or off and press **Rebuild (N picks)**. It asks first
   and says how many model calls it takes.
4. Open the brief-only document and press **Write the first draft**.
5. **Publish…** sends a version to the example destination.

See [Start, review and publish in the web app](use-the-app.md) for every button.

## From Claude Code (MCP)

With the example server added to Claude Code (see [Use it from Claude Code](use-it-from-ai-tools.md)), ask: "what
documents are there?", "show me the status of each one", "show me the reviews of the mid-review document", "draft the
brief-only one". Claude calls `list_documents`, `status`, `review_points` and `draft`, and asks before anything that
makes model calls.

## On your own computer

To clone the example and look at it with the `dockitchen` command and a single-user app instead, see
[Running without a server](run-without-a-server.md#start-from-the-example).
