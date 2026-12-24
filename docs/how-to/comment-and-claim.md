# Comment on a document and claim it

Several people, and their agents, work on the same documents on your team's server. Comments say what needs doing. A
claim says who is doing it now. Both are recorded with the document, in git, with the name of whoever made them.

## In the web app

Open a document and point at a paragraph:

- **Comment** writes a comment on that paragraph. The comments panel lists the comments on the step you are reading,
  each with who wrote it and when, and **Reply** and **Resolve**.
- **Rebuild (N changes)** has the writer make the changes the open comments ask for, as one new version, and then
  resolves those comments. It asks first and says how many model calls it takes.
- If you would rather keep the old text, revert the change on the new version's **Changes in this step** tab. The
  comment is then marked declined (`outcome: declined`). See [Changes in this step](use-the-app.md#changes-in-this-step).
- If the change a comment asked for came out wrong, **Try again…** on the resolved comment opens it again with a hint
  you type, what to do differently this time. The next **Rebuild** makes the change again with the comment and the hint.

**Claim** says you are working on the document; **Unclaim** lets it go. A claim lasts 24 hours unless you give another
time, and one that runs out stops counting, so a forgotten claim never blocks anyone. A claim is a sign, not a lock:
someone else can still change the document, and is warned first.

A request, a comment that names who should act and by when, is made from Claude Code (below).

## From Claude Code (MCP)

Ask in chat, and Claude calls the tools:

| You say | Claude calls |
| --- | --- |
| "comment on p3: which systems does this cover?" | `comment_add` (`target: p3`, or `quote` for a few words) |
| "ask Ana to check the intro by Friday" | `comment_add` with `request: true`, `assign: [ana]`, `due` |
| "what comments are open?" / "what does Ana need to do?" | `comment_list` (`assigned_to`, `requests`; `all` adds resolved ones) |
| "reply: Linux and macOS" / "resolve it" / "I'll keep my wording" | `comment_reply` / `comment_resolve` (`outcome: declined` when you keep the old text) |
| "make the changes the comments ask for" | `rebuild` (all open comments, or the ones you name) |
| "that's not what I meant, try again: keep the first sentence" | `comment_reopen` (`hint`), then `rebuild` |
| "I'm working on the pricing post" / "I'm done with it" | `claim` / `unclaim` |
| "who is working on what?" | `claims` |

Before Claude changes a document it checks `claims`. If someone else has claimed it, Claude tells you and asks before
going on. Taking over someone else's claim needs your OK (`force: true`).

## Tell a channel

The workspace file can send a message to Slack or a webhook when a comment asks someone to act, when someone is
mentioned with `@name`, and when a document is published (or fails to):

```yaml
notify:
  - on: [request, mention, publish_failed]
    kind: slack          # a Slack incoming webhook
    secret: SLACK_HOOK   # the name of the key that holds the webhook URL
```

The URL is in the key named by `secret`, never in the workspace file. See
[`notify`](../reference/workspace-file.md#notify) for every field. A server's own alerts (a failed job, a request to
join) are set in its configuration; see [Notifications](../server/notifications.md).

To comment and claim with the `dockitchen` command instead, see
[Running without a server](run-without-a-server.md#comment-and-claim-from-the-command-line).
