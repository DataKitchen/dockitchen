# DocKitchen

**Repeatable content, made by your team with AI.**

[![CI](https://github.com/DataKitchen/dockitchen/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/DataKitchen/dockitchen/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/dockitchen)](https://pypi.org/project/dockitchen/)
[![Python](https://img.shields.io/pypi/pyversions/dockitchen)](https://pypi.org/project/dockitchen/)
[![License](https://img.shields.io/github/license/DataKitchen/dockitchen)](https://github.com/DataKitchen/dockitchen/blob/main/LICENSE)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/DataKitchen/dockitchen/badge)](https://scorecard.dev/viewer/?uri=github.com/DataKitchen/dockitchen)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/19030/badge)](https://www.bestpractices.dev/projects/19030)
[![CodeQL](https://github.com/DataKitchen/dockitchen/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/DataKitchen/dockitchen/actions/workflows/codeql.yml)

Hand five people the same AI and you get five voices. DocKitchen gives your team one.

![An 89 second walkthrough of DocKitchen: rough notes become a draft, three AI reviewers make 21 points, a person switches points on or off and rebuilds, the changes are marked, the full page is read on screen, then published and shown in the documents list. Last, a woman outside talks on her smartphone and Claude Code drafts the next page over MCP, with a hero image](https://raw.githubusercontent.com/DataKitchen/dockitchen/main/docs/images/demo.webp)

The phone scene shows where this is going: the Claude phone app can't connect to DocKitchen yet. Today, use the web app
in a browser, or Claude Code on a computer.

Your hundredth page should sound like your first, even when a different person and a different chat wrote each one.
That's what DocKitchen is for. The AI does the reading. A person makes the call.

- Your house style, a template for each kind of page and a panel of AI reviewers live in one workspace. Every draft
  starts from the same rules, whoever asked for it.
- A meta-reviewer proposes which review points matter. You switch points on or off and press Rebuild.
- Every brief, prompt, draft and review is a commit in Git. Open any page and see how it was made, branch a new
  version from any step, or replay the whole document.
- It runs on your laptop or a team server, publishes to WordPress and Ghost, and works from Claude Code over MCP.
- Plugins add steps, destinations and model backends. Packs share voices, reviewers and templates with other teams.

It's for marketing and content teams, docs writers, and solo bloggers who want AI help without AI slop.

DocKitchen is open source (Apache 2.0) and young. Try it and tell us what breaks: open an
[issue](https://github.com/DataKitchen/dockitchen/issues), start a
[discussion](https://github.com/DataKitchen/dockitchen/discussions), or write to dockitchen@datakitchen.io.

[Why we built it](https://datakitchen.github.io/dockitchen/explanation/why-we-built-it/): one voice, one style and one
set of checks for a whole team writing with AI.

## Try it in five minutes

You need an AI key from Anthropic, OpenAI or Google Gemini, or Claude Code signed in on this computer. DocKitchen
does not write without one. No key yet? [Look at the finished
example](https://datakitchen.github.io/dockitchen/how-to/start-from-the-example/) first: it opens on your computer with
no key.

Open a terminal and paste one line.

On a Mac or Linux:

```sh
curl -LsSf https://github.com/DataKitchen/dockitchen/releases/latest/download/install.sh | sh
```

On Windows, in PowerShell (Windows is a preview for now):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://github.com/DataKitchen/dockitchen/releases/latest/download/install.ps1 | iex"
```

Then start it:

```sh
dockitchen start
```

Your browser opens on DocKitchen. Paste an AI key (Anthropic, OpenAI or Google Gemini), or use Claude Code if it is
signed in on this computer, then type what you want on your first page. You need no Python: the install line brings
it. Already use Python? `uv tool install --python 3.12 dockitchen` works too, or `pip install dockitchen` on Python
3.11 to 3.14 (3.15 is not supported yet).

More in [Install DocKitchen on your laptop](https://datakitchen.github.io/dockitchen/how-to/install-on-your-laptop/).

**Plugins.** WordPress publishing is built in. Other destinations, steps and backends come as plugins you install
into DocKitchen's own environment. For Ghost:

```sh
uv tool install --python 3.12 "dockitchen[anthropic,litellm]" \
  --with dockitchen-ghost
dockitchen plugins
```

A server also needs the plugin in its config's `plugins: allow:`. See
[Install a plugin](https://datakitchen.github.io/dockitchen/how-to/install-a-plugin/), which covers pipx, pip,
upgrades and packs.

## What leaves your computer

Your text, templates and prompts go only to the AI provider you choose. DocKitchen sends no telemetry: no usage data,
no crash reports, no update check. It talks only to the places you set up, such as your AI provider, a Git remote or a
publishing destination. A reviewer you give a `web: true` line is the exception: it searches the web and reads pages
from your computer or server, guided by the document's text. See [SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md).

## Is it safe to install?

You don't have to take our word for it. Three things you can check yourself:

1. Read the code. All of it is in this repository, under the Apache 2.0 license. Every change comes in as a pull
   request that is signed off and checked for leaked secrets and risky dependencies. CodeQL, OSV-Scanner, Snyk
   and ruff's security rules scan the code and its dependencies on every pull request, and fuzz tests hit the input
   parsers. SECURITY.md lists each check and where to see its results.
2. Check that what you install is that code. No person uploads a release. A GitHub workflow builds it from a
   signed tag and publishes it to PyPI with no stored token, and PyPI keeps a signature naming the repository and
   workflow that built each file. Each GitHub release also lists the SHA-256 of every file, the installers included,
   and every package DocKitchen runs with. From 0.7.3, every file on a GitHub release also has a Sigstore
   signature. The installer installs one exact version, never "the newest".
   [Verify a release](https://datakitchen.github.io/dockitchen/how-to/verify-a-release/) shows the commands.
3. See what it does on your computer. The AI writes and reviews text with no tools, shell or file access, and it
   cannot run code, pick what gets applied, or publish live unless you allow it. It sends no telemetry and talks
   only to the places you set up;
   `dockitchen audit` lists them. Code that comes with a workspace, template or pack asks before it runs, and asks
   again when it changes. Shared packs hold text only: reviewers, voices and templates. Each of these promises in
   [SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md) has a test that fails if it stops
   being true.

What you still trust:

- The install line. `curl ... | sh` runs a script from this repository's release, and that script installs
  uv the same way from Astral if you don't have it. Read
  [install.sh](https://github.com/DataKitchen/dockitchen/blob/main/install/install.sh) first, or skip it:
  `uv tool install "dockitchen[anthropic,litellm]"` installs the same package from PyPI.
- Your AI provider. Your text goes to the model you connect, under that provider's terms.
- Us, so far. No outside firm has audited DocKitchen yet. Turning off the code questions (`--trust-all`, or
  `code_approval: off` on a server) is your call, and SECURITY.md says what it opens up.

DocKitchen is built and supported by DataKitchen, the company behind the open source DataOps TestGen and DataOps
Observability. To report a security problem, see [SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md)
or email dockitchen@datakitchen.io; we reply within 14 days.

## What makes it different

- **Templates carry the rules.** A template holds the structure, the house voice, the checks a page must pass and
  where it gets published, so the hundredth page follows the same rules as the first.
- **Reviewer panels and a meta-review.** Several reviewers, each with its own point of view, read every draft. A
  meta-reviewer weighs their points and proposes the few worth applying.
- **A person picks what gets applied.** The AI proposes; you choose which review points go into the next version.
- **Every prompt and draft in Git, replayable.** Each step is a plain file and a commit. Go back to any step, branch a
  new version, or replay a document to see what changes.
- **Publishing goes through gates.** A page goes out only through its destination, only in the version someone asked
  to publish, and the destination refuses a page that breaks its rules, such as a missing required section. On a team
  server, a post can also wait for a person's review before it goes live.

## One program, three ways to use it

- **On your laptop:** `dockitchen start` runs it for you alone, with the web app in your browser.
- **For a team:** the same program runs as a server your team signs in to, with a shared Git repo for the documents.
  See [Running a server](https://datakitchen.github.io/dockitchen/server/).
- **From Claude Code:** install the plugin with `/plugin marketplace add DataKitchen/dockitchen` and
  `/plugin install dockitchen@dockitchen`, and give it your server's address when it asks (or, without the plugin,
  `claude mcp add --transport http dockitchen https://<your-server>/mcp`). Sign in when the browser opens on the first
  call, and ask in chat: "new answer page about our pricing", "have the reviewers look at it". See
  [Use it from Claude Code](https://datakitchen.github.io/dockitchen/how-to/use-it-from-ai-tools/).

## What it fits

Content a team publishes over and over, that AI engines read first and people still read: answer pages,
comparison pages, integration pages, glossaries, docs and how-tos, release notes and case studies.

## Work the way you like

Some people want to work entirely from Claude. DocKitchen's MCP server has a tool for everything the web app's
buttons do, so you can start a document, draft it, edit it, run the reviewers and publish it without leaving the chat.

Others want something closer to Microsoft Word. The web app's draft view is that: click the text to edit it, comment
beside any paragraph, add an image, and press Rebuild for a new version.

And some of you want to see what happened underneath. The canvas draws every step that built a document as a graph:
each model call, its prompt, each review and the version it made. Don't like where it went? Branch from any step and
try another version.

## How a document is made

You start from a template and a few lines of notes. An AI drafts it in your voice. Reviewers read the draft, the
meta-reviewer picks points, you choose which go in, and the next draft is built from exactly that list. Round after
round, the canvas draws every step:

![A document's flow in the DocKitchen web app: a draft, three reviewers, the meta-reviewer's picks, and the revised draft](https://raw.githubusercontent.com/DataKitchen/dockitchen/main/docs/images/flow.png)

## Links

- [Documentation](https://datakitchen.github.io/dockitchen/)
- [Get help](https://datakitchen.github.io/dockitchen/how-to/get-help/): ask in
  [Discussions](https://github.com/DataKitchen/dockitchen/discussions), report bugs in
  [Issues](https://github.com/DataKitchen/dockitchen/issues). See
  [SUPPORT.md](https://github.com/DataKitchen/dockitchen/blob/main/SUPPORT.md).
- [Start from the example workspace](https://datakitchen.github.io/dockitchen/how-to/start-from-the-example/)
- [Contributing](https://github.com/DataKitchen/dockitchen/blob/main/CONTRIBUTING.md) and the
  [Code of Conduct](https://github.com/DataKitchen/dockitchen/blob/main/CODE_OF_CONDUCT.md)
- [Security](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md): what DocKitchen touches, and how to
  report a problem. It sends no telemetry.
- [Changelog](https://github.com/DataKitchen/dockitchen/blob/main/CHANGELOG.md)

## License

Apache License 2.0, by DataKitchen. See [LICENSE](https://github.com/DataKitchen/dockitchen/blob/main/LICENSE).
