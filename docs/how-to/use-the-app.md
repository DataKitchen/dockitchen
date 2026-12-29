# Start, review and publish in the web app

Your team's DocKitchen server has a web app. You start documents, read them, comment, pick review points, rebuild and
publish with buttons. Every button records a step with your name on it, and the server keeps the history in git.

The same documents are open to Claude Code through the server's MCP tools; see
[Use it from Claude Code](use-it-from-ai-tools.md). Whoever set up the server has the admin side in
[Running a server](../server/README.md).

## Sign in

Open your server's address, for example `https://dockitchen.example.com`, and sign in:

- **With Google**, if your team uses a Google Workspace: press the Google button. Your account is made the first time.
- **With a password**, if an admin made you an account, or after an admin approved your request to join. To ask, use
  the request form on the sign-in page (name, email, a username, a password and why). You can sign in once an admin
  approves it.

An admin who signs in with a password is asked for a code from an authenticator app; anyone else can turn that on
under **Settings > Authenticator app**. Every page needs you signed in, and the session lasts across server restarts.
Your name is in the top bar, after **Jobs** and the theme button; its menu has **Sign out**, which ends the session on
this browser and opens the sign-in page. A laptop server has no sign-in, so it shows neither.

The first time you sign in, a **Welcome to DocKitchen** screen opens over the page: what DocKitchen is for, how a
document goes from template to publish, and **Start my first document**. It opens again on each page you load until
you tick **Don't show this again** and close it. The setting belongs to your account, so it holds on every browser.
**Show the welcome again** on the **Instructions** page opens it again.

## Documents

**Documents** lists every document: title, template, status, last step, words and when it changed. The status tells
you the next thing to do. Use the search box for a title or a template, and **Open** to see a document.

The newest changes come first, 10 to a page. **Previous** and **Next** under the table move a page at a time, and
**Rows** shows 10, 25 or 50 at once; your browser remembers the choice. The search and the filters look through every
document, not only the page you are on.

A row shows "Can't read this document: <reason>" when its files are broken. The other documents still show.

On a team server, **Waiting for you** at the top of the page lists the posts someone asked you to review before they
go live, with a count: the post, who asked, when, where it will be published and when it is due. **Review…** opens
the post's Publish box with the request. When nothing is waiting, it says so. See
[Ask for a human review](ask-for-a-human-review.md).

The **⋯** menu at the end of each row has **Open**, **Make another like this**, **Save as template…** and
**Delete…**. Delete asks again before it removes anything.

## Start a document

**New document**, at the top right of **Documents** on the heading's line, opens the writing page (`/new`). The left side is a page for your notes; the right side has three
tabs.

1. Write a working title and your notes on the left. The notes box grows as you write.
2. **Template** (required): every document starts from a template. It sets the reviewers, the voice, the shape and
   where it publishes. **Suggest from my notes** asks for two templates that fit your notes, each with a reason (one
   model call, only when you press it). Below are all the templates, with a search box and a chip per category. The
   bar at the top of the page shows the one you picked, with **Change**.
3. **Think** (optional): **Add a source** puts a link, a file or meeting notes into your notes (a link goes to the
   template's links instead, when it has an input for them). Four helpers make one
   model call each: **Find angles** (pick one and it is added to your notes as "Angle: ..."), **Ask me questions**,
   **Read it as the reader** and **Rough outline**.
4. **Examples** (optional): how other documents started, sorted by **Longest**, **Newest** or **Most published**. For
   each you see its brief, the outline it became and what happened to it. **Full view** shows it larger, with
   **Copy prompt**, **Copy outline** and **Start my notes like this**.
5. At the bottom, **Voice** picks the voice the document is written in. Its first choice says whose voice that is:
   your favorite (set in **Settings**, **Your voice**), else the template's. A template that locks its voice (house
   content, where one voice matters) shows only that voice and says so.
6. Below it, **Include reviewers when I draft it** (on by default) runs the review round after the first draft.
   The line beside it says about how many model calls that is. **Draft it** shows the cost and asks before anything
   runs; **Save notes, draft later** keeps the notes and writes nothing yet.

**Templates** lists the templates in the workspace. Open one to see how it works: its steps, reviewers, rules and the
documents made from it. A template that does not load shows why, and cannot start a document. The app does not edit
a template's files: they are changed in the workspace's content repo, in git, and checked there with `dockitchen test`;
see [Test a template](test-a-template.md). Two buttons add to templates: **Make this a rule** on a comment adds a
must/never line to the document's template (see [Comments and claims](#comments-and-claims)), and **Save as
template…** makes a new one. Voices, reviewers and image styles can be edited in **Settings** (below); see
[Write a reviewer](write-a-reviewer.md).

## A document: Notes, Canvas and Read

A document has three views, in tabs under its title (`Documents / <title>`):

![A document's Canvas with a draft open beside it: the Review this draft button, the hero image and the text](../images/draft-panel.jpg)

- **Notes**: the title and notes the document was drafted from, on the same page as **New document**, opened on the
  **Think** tab. A green banner says when it was drafted, by how many reviewers it was reviewed (once it has been)
  and which version it is on now. You can keep editing the notes, and nothing runs. They save when you leave the
  title or the notes, before you leave the page, and after 10 seconds without typing; the top bar says "Saving…" and
  "Saved". When they differ from what the draft was made from, the foot says "Notes changed since the draft · N steps
  out of date" and offers **Redraft from these notes**; otherwise it says "Notes match the draft". **Switch** on the
  template bar moves the document to another template (pick it on the **Template** tab), after it shows which steps
  go out of date and what a redraft costs. If saving the notes fails, Redraft, Switch and Draft it stop and say why,
  so nothing runs from notes you did not save. A document with no template has read-only notes and offers **Attach a
  template** instead of Switch. A document that was never drafted has no banner, and its foot offers
  **Draft it**, with **Include reviewers when I draft it**, as on the New document page. While someone else claims the
  document, its Notes view says so and is read-only.
- **Canvas**: the flow of steps and the latest text (below). The first card is the **Notes** card: the title, the
  start of the notes, the template and the picked angle, with **Edit notes**. When the notes changed after the draft,
  the card says "changed", the Notes tab has an amber dot, the draft's steps show as out of date, and a bar at the
  bottom offers **Review the notes** and **Redraft**.
- **Read**: the document as one page, with its images. Share this link to let someone read it.

**Redraft** first shows the plan (which steps run again and how many model calls) and asks. The old versions stay on
the canvas: nothing is deleted.

## Read, comment, rebuild

![A review round on the canvas: three reviewers, their points, and the meta-reviewer's picks](../images/canvas-review.jpg)

Open a document to see its flow. Click a step to read its text. The bar at the top shows the status and one button
for what comes next:

- **Write the first draft** for a document that has only a brief. It asks first and says how many model calls it takes.
- **Rebuild (N picks)** after a review: apply the review points you picked. **Rebuild (N changes)** applies your
  edits, comments and switched points. It asks "Rebuild with these changes?" first. When the template's
  `review.meta.auto` is `false` (or the document's `auto_meta`), **Review this draft** still runs the meta-reviewer
  after the reviewers, so its picks start switched on; only applying them waits for Rebuild.
- Nothing, while a job runs. The bar shows progress and **Cancel**.

The text panel takes 60% of the window (all of it on a phone). The flow opens with its history collapsed: the
inputs and the latest steps show, and **Show full history** unfolds the rest. In the text panel you can edit a
paragraph, comment on it, switch review points on or off, ask for a review (**Review this draft**), and **Pick this
version** when a document has more than one. Hand edits make no model call. Rebuild puts the paragraphs you edited
into one edit step ("Edited p1, p3 by hand"); an edit you turned into a comment is filed once that step has run.

A document saved with a newer dockitchen opens read only. The bar says "Saved with dockitchen X. Upgrade to edit."

After a review is applied you can still switch its points on or off and press **Rebuild**: the apply step reruns from
the review with exactly your list. Once the draft has changed after that apply, the switches grey and say why; ask
Claude to change the picks then.

A point from a reviewer that read the web (a fact checker with a `web: true` line) is never applied on its own. Your
picks marks it "needs a person" and its box says **Needs a person**. Check it, then switch it on to apply it.

### Changes in this step

A draft made by a step (not the first draft, not a review) has a **Changes in this step** tab: what the step changed
in the draft before it, one paragraph at a time. Unchanged paragraphs fold away (**Show N unchanged paragraphs**, or
**Whole document** to see them all, and **Changed paragraphs** to fold them again); **‹** and **›** step through the
changes, and the bar says **Change N of M**. Removed words are struck through and
added ones marked and underlined; a table, a code block or an image shows whole, the old one labelled **Removed** and
struck through, then the new one labelled **Added**.

The note beside each change says what caused it, when that is known without a model call: the comment on that
paragraph, the review point (when the step applied one change), a hand edit, or a revert. A change with no known cause
has no note; when no change has a note or a button, the text takes the whole width. When the panel is narrow, the
notes go below each change. With matching changes to points off, the tab says so only on a step that applied several
points or comments and left changes without a note.

On the latest draft (the document's current version) each change has **Revert paragraph**, **Remove added
paragraph**, **Put back deleted paragraph** or **Move it back**, and the tab has **Revert whole step**. A revert is a
new step with no model call; the step it reverted stays in the history. **Undo**, on the banner that follows, reverts
the revert, as does **Undo this revert** on the revert step's own tab. A paragraph put back gets a new id. A
review point that changed several paragraphs reverts them all together. Reverting a point's change settles it: it
shows "you removed it" in Your picks and stays out of the next Rebuild and of a replay. Reverting a comment's change
marks the comment declined. The line above the tab says **Revert a change to take it back** on the latest draft. An
older step or another version is read only, and the tab says why. Revert waits while a job runs on the
document, and is off on a paragraph with an edit you have not sent yet.

## Comments and claims

**Comment** on a paragraph writes a comment on it; the comments panel lists the ones on the step you are reading,
with **Reply** and **Resolve**. When the change a resolved comment asked for came out wrong, **Try again…** opens it
again with a hint, and the next Rebuild makes the change again. A comment can ask someone to act. **Rebuild (N changes)** has the writer make the
changes the open comments ask for, then resolves them.

A comment that should hold for every document made from the template can become a rule. Press **Make this a rule** on
the comment, edit the text so it reads as an instruction (what to always or never do), then press **Add rule**. The
rule goes into the document's template, and new documents made from it follow it. A document with no template has
nowhere to put a rule.

**Claim** tells others you are working on the document; **Unclaim** lets it go. A claim lasts 24 hours unless you
give another time. It is a sign, not a lock: someone else can still change the document, and is warned. See
[Comment on a document and claim it](comment-and-claim.md).

## Images

On the latest draft, when it can change (not read only, not made from an earlier brief), an **Image** button sits
beside **Comment** on the paragraph or picture you point at. It opens one dialog; pick what to do in it:

- **Use my own picture**: drop a file, paste one, or give its address (http or https; it must be a public address).
  PNG, JPEG, WebP or GIF, up to 10 MB. Alt text is required; the caption is optional. **Where**: after the paragraph,
  or on a picture after it or in its place (the default). No model call: it is a hand edit step, and the file is saved
  in the document's `images/out/` folder.
- **Make one**: say what the picture should show. The choice says "up to N model calls" for the document's image
  maker, and it never makes more. It runs as a job; the image shows when the job is done. The first time a maker's
  code runs, the app asks you to trust it (**Run it**). The choice is there only when the document has an image maker
  (its template's `image_maker`, or `defaults.image_maker` in the workspace file or org pack). Make one on a picture
  the maker made draws it again from the new description.
- **Remove this image** (on a picture or a placeholder, never on text): press **Remove image**, then **Yes, remove
  it** in the same dialog. A hand edit step takes the picture out of the draft. No model call. The step is in the
  history like any edit, so an earlier version still has the picture. The image's file stays in the document's
  `images/` folder, because other steps may refer to it.

If the draft changed after the page showed it (someone else's step, say), the dialog answers "the draft changed" and
changes nothing; reload and try again.

With an image maker, **Add hero image** sits under the title of the latest draft (**Change hero image** when the draft
already has one). It opens the same dialog on **Make one**, aimed at the hero, with the title as the description; edit
it before you press **Make image**. A draft with no hero gets one under the title, where the templates put it.

Rebuild turns comments into a revise of the words; it cannot draw. A comment that asks for a picture (an image,
picture, figure, illustration, diagram, photo or hero) shows a note saying so, with **Open the Image dialog**: Make
one, aimed at that paragraph, or at the hero for an overall comment. The comment still saves as usual.

A picture the writer could not make shows as a dashed **Missing image** box with its description and one button,
**Add image…**, which opens the same dialog. Your own picture or a made one replaces the box by default; Remove
takes it out.

## Jobs

**Jobs** (top right) lists the drafts, reviews, rebuilds and publishes you started, running first. Each shows its
progress and the time left. **Cancel** stops a running job and removes the steps it added that did not finish, so
nothing half-made is saved. Only one job runs on a document at a time. The button says "Wait: <status>" until the job
is done.

A job can wait in the queue: when the server is busy, when your daily budget of model calls is reached (it says when
it resets), or while an admin upgrades the server ("the server is being upgraded; your job is queued"). It starts on
its own when it can.

## Publish

**Publish…** opens the Publish box. Pick where the current version goes, add **Notes (optional)** and settings such
as the slug, and press **Publish**, then **Yes, publish**. A destination with a preview, such as LinkedIn, shows the
text as it will look. The server publishes it at once, as a job, and the result shows when it is done. A publish
that stops shows in the box's history as "Did not publish <when> to <destination>: <reason>", the reason in plain
words (a missing setting says which one to add in Notes), until a publish to that destination succeeds.

Claude may publish live from chat (`request_publish`) and take a live page down (`unpublish`), and should tell you
when it does. The box's history shows such a publish as "by <you> via agent". To have agents make drafts only, set
`publish: agents_live: false` in the server config or the workspace file; then what Claude publishes is a draft (a
website page with `draft: true`, which the site leaves out), you put it live from **Publish…**, and taking a live page
down is yours (**Unpublish…**). See [Agents can publish live](../server/publishing.md#agents-can-publish-live).

A destination that runs a program (`how: command`), such as a social calendar or a Google Doc, publishes like any other: the server runs the program with the document. A password or token it needs is an environment variable on the server that starts with `PUBLISH_`; if it is not set, the publish says which one is missing. Such a destination must also list `files:`, the code it runs (workspace paths); approving it covers exactly those files, so list everything the command runs, including what its scripts import. See [Publishing and CI](../server/publishing.md).

Each destination shows what it checked. When a destination needs sections the draft lacks, such as a blog's
`## Key points` and `## FAQ`, it lists them and Publish waits. **Revise to add it** makes one model call that adds
them; when it is done the destination says Ready.

On a team server, **Ask for a review…** in the top bar (or at the top of the Publish box) asks one person to read the
post before it goes live. Until they accept it, or you cancel, nobody publishes it live (a draft still goes). The
reviewer can fix a typo in the box before accepting (**Fix a typo…**, a hand edit with their name on it), and after
an Accept the canvas opens on the draft they accepted. A destination whose file
says `requires_acceptance: true` needs a yes for every live publish. See
[Ask for a human review](ask-for-a-human-review.md).

**Copy as Markdown**, one of the choices in the Publish box, puts the text on your clipboard and records nothing.

## Code that asks first

A document can run code: a python step, a plugin, or a command. Before it does, the app shows "This document runs code
from <source>" with the first lines of the code. Read it. **Run it** approves it and starts the job again.

An approval follows the file's content. A copy of the same file does not ask again. A file that has changed asks again.
A Python venv is approved as a whole install. Approving a file never approves a command or a venv.

Your admin can list all the code and every host a workspace uses, without running any of it; see
[Publishing and CI](../server/publishing.md#approval-covers-the-listed-files).

## Settings, Tokens and Instructions

**Settings** shows the **Writer model** and **Judge model** (an admin can change them, then **Save changes**), the
voices, reviewers and image styles from the org pack, and the git state. Press **Edit** on a voice, reviewer or image
style to change its text in place, then **Save**: the file is checked and committed, and templates use the new text
from their next step. If someone saved the same file since you opened it, the save is refused: close it, open it
again and redo your change. **Authenticator app** turns sign-in codes on or replaces your app.

**Your voice**, at the top of **Settings**, is your favorite voice. A document you start (here or from chat) is
written in it when you pick no other voice, unless its template locks its voice. **The template's voice** turns it
off. Each writing step records the voice it used and why (`voice_from`: the voice picked for the document, your
favorite, the template's, a locked template's, or the workspace default).

On a team server, **Slack** in **Settings** holds your Slack member ID. When someone asks you for a review, the
Slack message tags you. In Slack: your profile, the three dots, **Copy member ID**.

**Packs** (linked from **Settings**) lists the reviewers, voices and templates your workspace took from shared packs,
with **Update…** and **Remove…**, and a form to add one by its git URL. A pack an agent asked for waits there for a
person's **Approve**. On a team server only an admin can add, update or remove a pack. **Browse packs** searches the
public index and your team's indexes. On a voice, reviewer or template, **Save as pack…** makes a pack from your own,
and **Share pack…** pushes it to a repo you own (on a laptop or a single-user server). See [Add and update
packs](add-and-update-packs.md), [Find packs](find-packs.md) and [Share a pack](share-a-pack.md).

**Tokens** (`/settings/tokens`) makes a personal access token for a tool that cannot sign in through the browser.

**Instructions** is a short guide to the app, and then the workspace's own instructions, if it has any.

**Admin** shows only to admins: accounts, requests to join and the audit log. See
[People and roles](../server/people.md).

## Live updates

The app watches the workspace. When a teammate's step, a Claude Code call or a pull changes a document, its status
and text update without a reload. To run DocKitchen on your own computer without a team server, see
[Running without a server](run-without-a-server.md).
