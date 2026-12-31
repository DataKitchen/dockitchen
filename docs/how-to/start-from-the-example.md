# Start from the example workspace

The example workspace has three finished documents with recorded runs: one that went through review rounds, one in
the middle of a review, and one that has only a brief. Look at a whole document before you make one.

## On your own computer

You need no AI key to look around. You need the `dockitchen` command (run the install line from
[Install DocKitchen on your laptop](install-on-your-laptop.md#1-run-the-install-line); you can skip `dockitchen start`).
These lines are for a Mac or Linux.

1. Get the example. It goes into `~/example-site`:

   ```sh
   dockitchen clone example-site
   ```

2. Write a small settings file for it:

   ```sh
   cat > ~/example-site.yaml <<'END'
   instance: example
   workspace: ~/example-site
   single_user: true
   port: 8800
   END
   ```

3. Start the app on it:

   ```sh
   dockitchen serve --config ~/example-site.yaml --single-user
   ```

   The first time, it asks for an email, a name and a password. They make an account on this computer only.

4. When it prints `ready example 8800`, open `http://127.0.0.1:8800` and sign in with that email and password.

**Documents** lists the three documents. Open them and click any step to read it. Buttons that write or review text
need an AI model; reading does not. Press Ctrl-C in the terminal to stop the app. Your own documents in `~/DocKitchen`
are not touched.

To look at the example with the `dockitchen` command instead, see
[Running without a server](run-without-a-server.md#start-from-the-example).

## On your team's server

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
