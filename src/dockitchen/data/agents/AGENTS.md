# DocKitchen workspace

This folder is a DocKitchen workspace: documents are built through recorded steps, and the `dockitchen` command runs
them. Run commands from this folder or any folder below it. When the workspace has a DocKitchen server, change its
documents through the server (its web app or its MCP tools), not here. The skill at
`.agents/skills/dockitchen/SKILL.md` drives those tools; its rules hold for the commands below too.

## Start here

- Run `dockitchen workspace --json` first. It names the workspace, its documents folder, and the rules file
  (`agent_rules`) to follow when one is set.
- Put `--json` on any command to get one JSON object on stdout, `{"error": ..., "code": ...}` on failure.
- `dockitchen docs --json` lists the documents. `dockitchen status <doc> --json` shows one document's steps.

## The usual commands

- Make a document: `dockitchen new <doc> --template <template> --input title="..."`
- Draft it: `dockitchen add <doc> draft --scope document --body "<instruction>"`, then `dockitchen run <doc> <step>`
- Put in an image you have: `dockitchen add-image <doc> --target <id> --alt "..." --file <image>` (`--target` is a
  paragraph or image id such as `p3` or `img:hero`; `--url <https://...>` instead of a file); to have one made, see
  the skill's Images section
- Take an image or a placeholder out: `dockitchen remove-image <doc> --target <id>` (its file stays under `images/`)
- Review it: `dockitchen add <doc> review --scope document --reviewers <a>,<b>`, then `dockitchen run <doc> <step>`
- Apply the review points the user picked: write the text of each picked point, one per line, to a file, then
  `dockitchen add <doc> apply-review --from-review <step> --body-file <file>` and `dockitchen run <doc> <step>`
- Pick a version: `dockitchen checkout <doc> <version>`
- Ask for a publish: `dockitchen publish-queue request <doc> <target>`. You may publish live: it goes up as its
  settings say (`--set draft=true` for a draft), recorded as yours, for the user. Tell the user before you do, and
  before you take a live post down with dockitchen unpublish. If the workspace sets `publish: agents_live: false`, it
  goes up as a draft and publishing live, or unpublishing a live post, needs a person (the Publish box in the web app);
  a request for `draft=false`, a destination that cannot hold a draft, or a change to a post that is live is then
  refused: tell the user, and leave it to them.

Every command that makes a step ends with a line `step <id>: <folder>`. Read the step's files in that folder.

## Comments and claims

- `dockitchen comment add <doc> --target p3 --body "..."` leaves a comment on a paragraph;
  `dockitchen comment list <doc>` shows them.
- `dockitchen claim <doc> --note "..."` says you are working on a document; `dockitchen unclaim <doc>` lets it go.
  Look at `dockitchen claims` before you change a document someone else may be editing.

## MCP

An MCP client (an editor or another agent) can work on documents through the tools of `dockitchen serve`, at
`http://127.0.0.1:8765/mcp` for a single-user server. Steps that take long run as background jobs; the tools return a job id and `job_status` and `job_result` read it. `add_image`,
`make_image` and `remove_image` do what Add image, Make image and Remove image do. For a picture on your machine,
call `image_upload` first and run the curl command it answers, then `add_image` with `upload`.

## Rules

- Never edit anything under a document's `build/` folder. Change the recipe through `dockitchen add`.
- Ask the user before `replay`, `prune`, `publish` and `publish-queue request`. Run `replay` and `prune` without
  `--yes` first and show the plan.
- Feedback from reviewers is applied only when the user picks the points.
- The user installs a plugin (a pip package) into DocKitchen's own environment; `dockitchen plugins` lists them. A
  server also needs it named in its config's `plugins: allow:`: tell the user, and never edit a server config.
- A workspace with `git: {sync: auto}` commits and pushes each step command for you; otherwise commit
  with `dockitchen commit -m "<message>" docs/<doc>`.
