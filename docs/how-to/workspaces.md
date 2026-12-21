# Set up and share a workspace

A workspace is a git repo with a `dockitchen.workspace.yaml` at its top. One person makes it, the others clone it,
and everyone names it once so `dockitchen` finds it from any folder.

**Where this is done.** A workspace is the content repo. Making one and naming it are done with the `dockitchen`
command in a clone. On a team server, the server keeps its own clone of the workspace; its admin sets that up (see
[Install a server](../server/install.md)), and people use it through the web app and Claude Code.

The examples use `https://git.example.com/team/docs.git` as the shared repo; use your own. Every `console` block on
this page runs in the package's tests, so the commands and the lines they print are the real ones (`...` stands for a
path or a commit id that differs on your machine).

## Make a workspace

Make it in a new folder and push it to an empty repo on your git host:

```console
$ dockitchen init team-docs --remote https://git.example.com/team/docs.git
created workspace .../team-docs
push ok
added workspace 'team-docs': .../team-docs
```

To have DocKitchen create the repo too, use `--create github` (it runs `gh`) or `--create gitlab` (it runs `glab`)
in place of `--remote`. With neither flag, `init` contacts no host.

## Join a workspace

A teammate clones it and gives it a name of their own:

```console
$ dockitchen clone https://git.example.com/team/docs.git gil-docs --name docs
cloned https://git.example.com/team/docs.git into .../gil-docs
added workspace 'docs': .../gil-docs
$ dockitchen workspace list
* team-docs  .../team-docs
  docs  .../gil-docs
```

The first workspace you name is the current one: `dockitchen` uses it when you run it outside every workspace.
`dockitchen workspace use docs` changes that.

If you are not sure which of these you need, run `dockitchen connect git`. It asks, then checks that you can fetch
from and push to the remote.

## Commit a change

`dockitchen commit` commits exactly the paths you name, with your own git identity. `--requested-by` records who
asked for the change (a teammate in a chat, for example). `--push` pushes it, but only when it is the one commit
waiting; any other local commit is yours to push.

```console
$ cd team-docs
$ echo "Our style rules." > docs/rules.md
$ dockitchen commit -m "Add the style rules" --requested-by Sam --push docs/rules.md
committed ...
pushed ...
```

## Pull and push for every change

By default (`git: {sync: manual}` in the workspace file), a change made from a page or chat is committed and left for
you to push. Set `git: {sync: auto}` and DocKitchen pulls (`git pull --ff-only`, or when the branch has diverged, a
rebase of its local commits onto the remote) before each change and pushes the change's own commit after it. Off a server it never pushes other local commits; a server pushes every local commit the remote lacks after a
rebase, so its clone catches up. It never forces a push. Under `auto` every
command that makes steps commits its document's folder and pushes it too (see
[Git sync](../reference/commands.md#git-sync)); a session that runs `dockitchen commit` afterwards gets `nothing to
commit` and carries on.

## Tell a channel about requests and publishes

Add `notify:` to the workspace file to send a message when someone asks for a review, mentions someone with `@name`
in a comment, or a document is published or fails to publish:

```yaml
notify:
  - on: [request, mention, publish, publish_failed]
    kind: slack           # a Slack incoming webhook: the body is {"text": "..."}
    secret: SLACK_HOOK    # the name of the key that holds the webhook URL
  - on: [publish_failed]
    kind: webhook         # any receiver: the body is the JSON payload
    secret: OPS_HOOK
```

The URL never goes in the workspace file: a Slack webhook URL holds its token. Put it in an environment variable or
the keychain under the name `secret:` gives (`url:` in a rule is refused). Messages name a rule by its secret's name
and never show the URL. The webhook payload is `{event, doc, step, by, text}` plus `comment` (`id`, `kind`, `body`,
`assignees`, `mentions`) or `publish` (`target`, `path`, `error`). `publish.target` is the publisher's name (such as
`file` or `webhook`) for a publish step run by hand, and the destination's name for a queued publish (`publish
--pending`, `publish --to`). For email, point a webhook rule at a service that turns a webhook into mail.

A send that fails (a missing key, an error answer, no answer within 10 seconds) is a warning: the command's exit
code and a publish request's recorded result stay the same. A dry run sends nothing, `publish --pending` sends one
message per request, and `DOCKITCHEN_NOTIFY=off` turns sending off. Nothing about notifications goes into a step's
inputs.
