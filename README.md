# DocKitchen

Repeatable content, made by your team with AI. You start a document from a template, an AI drafts it in your
voice, reviewers check it, and you publish it. Every step is kept, so you can go back, try another version, or
replay the whole document.

## Try it on your laptop

Open a terminal and paste one line.

On a Mac or Linux:

```sh
curl -LsSf https://github.com/DataKitchen/dockitchen/releases/latest/download/install.sh | sh
```

On Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://github.com/DataKitchen/dockitchen/releases/latest/download/install.ps1 | iex"
```

Then start it:

```sh
dockitchen start
```

Your browser opens on DocKitchen. Paste an AI key (Anthropic, OpenAI or Google Gemini), or use Claude Code if it is
signed in on this computer, then type what you want on your first page. You need no Python: the install line brings
it. It brings Git too on a Mac (Apple's developer tools, about 5 to 15 minutes if they are missing) and on Windows.
On Linux, install Git first if you do not have it.

Windows is a preview in 0.5.3: the installer and `dockitchen start` are new there and not yet fully tested.

More in [Install DocKitchen on your laptop](https://github.com/DataKitchen/dockitchen/blob/main/docs/how-to/install-on-your-laptop.md).

## For a team

The same program runs as a server that your team signs in to, with a shared Git repo for the documents. See
[Set it up for a team](https://github.com/DataKitchen/dockitchen/blob/main/docs/how-to/set-it-up-for-a-team.md).

## Docs

All the docs: [docs/README.md](https://github.com/DataKitchen/dockitchen/blob/main/docs/README.md).
Changes in each release: [CHANGELOG.md](https://github.com/DataKitchen/dockitchen/blob/main/CHANGELOG.md).

## License

Apache License 2.0. See [LICENSE](https://github.com/DataKitchen/dockitchen/blob/main/LICENSE).
