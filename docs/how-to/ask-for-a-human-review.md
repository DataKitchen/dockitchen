# Ask for a human review before publishing

On a team server, a person can read a post and say yes before it goes live. While a review is waiting, nobody
publishes the post live, from the web app or from an AI tool. The reviewer can accept it, accept and publish it, or
ask for changes. Each answer is a step on the canvas, so anyone can see the post is past review.

This needs a team server. A laptop server or a single-user server has one person, so nothing here applies there:
nobody can accept or ask for changes, and a destination with `requires_acceptance: true` publishes without a review
(`doctor` and the publish say so).

## Ask for a review

1. Open the document and choose **Publish…**.
2. At the top of the Publish box, under **Human review**, choose **Ask for a review…**.
3. Pick who reviews it. You can't pick yourself.
4. Pick where it will be published. A due date and a note are optional.
5. Type the publish settings (slug, tags...) in **Notes**, at the bottom of the Publish box, before you send. They go
   with the request, and the yes covers them.
6. Choose **Ask for the review**.

The reviewer sees it in **Waiting for you** on the Documents page, and gets a Slack message that tags them if your
workspace sends requests to Slack and they've set their Slack member ID.

From Claude Code, say "ask Bea to review it for the blog". The agent calls `request_review`. It can also list what's
waiting (`reviews_waiting`) and cancel or move your request (`review_cancel`, `review_move`). It can't accept a
review. Only a person in the web app can do that.

While you wait, the canvas shows a dashed **Waiting for Bea** box before Publish. You can still edit. The reviewer
always reads the current version.

To stop waiting, choose **Cancel the request**. To ask someone else, choose **Ask someone else…**. Only the person who
asked can do either.

## Review a post

1. On the Documents page, find the post under **Waiting for you** and choose **Review…**. The Publish box opens with
   the request.
2. Read the document. To fix a typo, click the paragraph on the canvas, change it and Rebuild. That's a hand edit,
   with no model call. If the post changes while the box is open (your fix, or the author's edit), the box says
   **The post changed since you opened it. Read it again.**: read the new version, choose **I read the new version**,
   then answer. An answer always covers the version you read, never a newer one.
3. Choose one:
   - **Accept.** The post is accepted. Anyone who can publish can now publish it, with the settings in the request
     (they may add settings of their own, such as `draft: false`, but not change the ones the yes covers).
   - **Accept and publish.** The post is accepted and published live at once, with the settings in the request.
   - **Ask for changes…** Write what to change and choose **Send it back**. Your note becomes a comment on the draft,
     so a Rebuild can make the change. The author then asks for a review again.

Anyone signed in can answer, except the person who asked. Only the latest answer counts: if someone asks for
changes after an earlier yes on the same version, that yes no longer covers it.

## What a yes covers

A yes covers the exact version the reviewer read, for one destination: its text, its images, its title and its
publish settings. If any of them changes afterwards (an edit, a new image file, another slug, a replay of the step),
that destination needs a new review. A replay or Rebuild never repeats a yes.

A draft never needs a yes. Publishing with `draft: true` goes ahead while a review waits, on a destination that
holds drafts (a website, Ghost, WordPress, or a workspace publisher that says `DRAFTS = True`). A destination that
holds none (a file, a webhook, a `publishers:` function that doesn't say `DRAFTS = True`) sends it out live, so a
review holds it.

## What it doesn't stop

The hold is enforced by the team server. Someone with push access to the workspace repo can hand-write a
`human-review` step, or turn `requires_acceptance` off in a destination file, and the GitHub Action's publish queue
(`dockitchen publish --pending` off a server) doesn't check reviews at all. Git history shows who made each of those
changes, so review pushes to the workspace repo the way you review code.

## Make a destination always need a yes

Add `requires_acceptance: true` to the destination's file (see
[Document files](../reference/document-files.md)). Every live publish to that destination then
needs a yes for the version being published. Other destinations are unchanged.

## Set your Slack member ID

In Slack, open your profile, choose the three dots, then **Copy member ID**. In DocKitchen, open **Settings**, paste it
under **Slack** and choose **Save**. An admin can set it for you from the admin page (**Set Slack ID**).

The server sends review messages through the workspace's `notify:` rules. A rule that hears `request` also hears
review requests and their answers (see [`notify`](../reference/workspace-file.md#notify)).
