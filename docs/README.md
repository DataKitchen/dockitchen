# DocKitchen docs

**Repeatable content, made by your team with AI.**

Hand five people the same AI and you get five voices. DocKitchen gives your team one.

![An 89 second walkthrough of DocKitchen: rough notes become a draft, three AI reviewers make 21 points, a person switches points on or off and rebuilds, the changes are marked, the full page is read on screen, then published and shown in the documents list. Last, a woman outside talks on her smartphone and Claude Code drafts the next page over MCP, with a hero image](images/demo.webp)

The phone scene shows where this is going: the Claude phone app can't connect to DocKitchen yet. Today, use the web app
in a browser, or Claude Code on a computer.

Your hundredth page should sound like your first, even when a different person and a different chat wrote each one.
That's what DocKitchen is for. The AI does the reading. A person makes the call. [Why we built it](explanation/why-we-built-it.md).

How it fits together:

![How DocKitchen fits together: your team uses the web app or Claude Code; the DocKitchen server runs jobs that call your AI models, keeps every document as steps in a Git workspace, and publishes to your destinations](images/architecture.svg)

## Try it

- [Install DocKitchen on your laptop](how-to/install-on-your-laptop.md): one line in a terminal, then
  `dockitchen start`
- [Start from the example workspace](how-to/start-from-the-example.md): look at three finished documents, with no AI
  key
- [Install a plugin](how-to/install-a-plugin.md): Ghost and other pip plugins, with uv, pipx or pip, and on a
  server; and packs
- [Get help](how-to/get-help.md): where to look, where to ask, and how to report a bug
- [Verify a release](how-to/verify-a-release.md): check a download's PyPI attestation, SHA256SUMS and SBOM

## Use it

Start here if your team has a DocKitchen server.

- [Start, review and publish in the web app](how-to/use-the-app.md)
- [Use it from Claude Code](how-to/use-it-from-ai-tools.md)
- [Comment on a document and claim it](how-to/comment-and-claim.md)
- [Ask for a human review before publishing](how-to/ask-for-a-human-review.md)
- [Set it up for a team](how-to/set-it-up-for-a-team.md)
- [Connect a GitHub or GitLab repo](how-to/connect-a-repo.md)

## Run a server

For the admin who installs and looks after a team's server.

- [Running a server](server/README.md): [install](server/install.md), [sign-in](server/sign-in.md),
  [people](server/people.md), [upgrade](server/upgrade.md), [backup](server/backup.md), [models](server/models.md),
  [publishing](server/publishing.md), [notifications](server/notifications.md)

## Author templates and plugins

Templates, reviewers, steps, destinations and org packs live in the content repo. Voices, reviewers and image styles
can also be edited in the web app's **Settings**; templates cannot.

- [Test a template](how-to/test-a-template.md)
- [Write a reviewer](how-to/write-a-reviewer.md)
- [Write a step](how-to/write-a-step.md)
- [Write a destination](how-to/write-a-destination.md)
- [Write and share a plugin](how-to/write-and-share-a-plugin.md): `dockitchen plugin new`, the contract checks, recorded-HTTP tests
- [Publish to WordPress](how-to/publish-to-wordpress.md): the built-in WordPress destination, drafts, images, Unpublish
- [Publish to Ghost](how-to/publish-to-ghost.md): the `dockitchen-ghost` plugin, installed with pip
- [Find packs and plugins](how-to/find-packs.md) others shared, and [the pack index](reference/pack-index.md)
- [Share settings across your organization](how-to/share-settings-across-your-organization.md), and
  [why org packs work as they do](explanation/organization-packs.md)
- [Share a voice, reviewer or template as a pack](how-to/share-a-pack.md)
- [Add and update packs](how-to/add-and-update-packs.md): reviewers, voices and templates others share
- [Make many documents, and templates from the good ones](how-to/make-many-documents.md)
- [Set up and share a workspace](how-to/workspaces.md)
- [Connect a model](how-to/connect-a-model.md)
- [Run DocKitchen in CI](how-to/run-dockitchen-in-ci.md)
- [Running without a server (advanced)](how-to/run-without-a-server.md)
- [Run the plugin samples](how-to/run-the-plugin-samples.md): one working sample of each kind of plugin, no accounts

## Reference

- [MCP tools](reference/mcp-tools.md)
- [Commands](reference/commands.md) and [`--json` output](reference/json-output.md)
- [Workspace file](reference/workspace-file.md), [org pack file](reference/org-pack-file.md),
  [pack file](reference/pack-file.md), [pack index](reference/pack-index.md),
  [user config](reference/user-config.md), [document files](reference/document-files.md)
- [Plugin API](reference/plugin-api.md)
