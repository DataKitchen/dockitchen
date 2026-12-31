# Install DocKitchen on your laptop

This page gets DocKitchen running on your own computer, for you alone. You type one line in a terminal and one
command, paste an AI key, and you are writing your first page. No server to set up, no account, no files to edit.

## What you need

- A Mac, a Windows PC, or a Linux computer.
- An AI key from Anthropic, OpenAI or Google Gemini, or Claude Code already signed in on this computer.
  DocKitchen asks for the key the first time it opens. It checks the key with one small call before it keeps it.
  No key yet? You can [look at the finished example](start-from-the-example.md) without one.

You do not need Python: the install line brings it. On a Mac and on Windows it brings Git too. On Linux it uses
your system's Git (see below).

Windows is still a preview: the installer and `dockitchen start` pass CI on Windows, but have not yet been checked
on a real Windows machine.

## Is it safe to install?

You can check it before you run anything:

- Everything DocKitchen runs is public, in
  [DataKitchen/dockitchen](https://github.com/DataKitchen/dockitchen), under the Apache 2.0 license.
- A GitHub workflow builds each release from a signed tag; no person uploads it. PyPI
  keeps a signature naming the repository that built each file, and the GitHub release lists the SHA-256 of every
  file, the installers included. From 0.7.3, every file on a GitHub release also has a Sigstore signature.
  [Verify a release](verify-a-release.md) shows the commands.
- CodeQL, OSV-Scanner, Snyk and ruff's security rules scan the code and its dependencies on every pull request.
  SECURITY.md lists each check and where to see its results.
- It sends no telemetry. It talks only to the places you set up. Code from a workspace or pack asks before it
  runs. [SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md) lists
  each promise; a test checks every one.

What you still trust: the install line runs a script from the release (and Astral's uv installer, if you don't have
uv), so read [install.sh](https://github.com/DataKitchen/dockitchen/blob/main/install/install.sh) first if you like,
or install from PyPI with `uv tool install "dockitchen[anthropic,litellm]"`. Your text goes to the AI provider you
connect. And no outside firm has audited DocKitchen yet.

DocKitchen is built and supported by DataKitchen, the company behind the open source DataOps TestGen and DataOps
Observability. To report a security problem, see
[SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md) or email dockitchen@datakitchen.io; we
reply within 14 days.

## 1. Run the install line

Have your AI key ready first, or sign in to Claude Code on this computer. DocKitchen does not write without one.

Open a terminal and paste the line for your computer.

On a Mac or Linux, in Terminal:

```sh
curl -LsSf https://github.com/DataKitchen/dockitchen/releases/latest/download/install.sh | sh
```

On Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://github.com/DataKitchen/dockitchen/releases/latest/download/install.ps1 | iex"
```

The line installs [uv](https://docs.astral.sh/uv/), a small tool that installs DocKitchen and the Python it runs on.
Then it installs DocKitchen. It ends with the next thing to type.

If it says `Open a new terminal, then run: dockitchen start`, close the terminal, open a new one, and go on.

### On a Mac without Apple's developer tools

DocKitchen keeps your history with Git, which comes with Apple's developer tools. If your Mac does not have them
yet, the install line says so and starts installing them. One window asks you to confirm. Click **Install**. This
adds about 5 to 15 minutes. The install line waits, then goes on by itself.

This is the only window your computer shows you during the install.

### On an Intel Mac

DocKitchen needs `cryptography` 51, which ships no ready-built package for Intel Macs (Apple silicon has one). On an
Intel Mac, uv builds it from source, which takes a few extra minutes. If the build crashes (we have seen `rustc` fail
once and work on the next try), run the install line again. If it says Rust or OpenSSL is missing, follow
[cryptography's guide to building on macOS](https://cryptography.io/en/latest/installation/#building-cryptography-on-macos),
then run the line again.

### On Windows

The install line puts its own copy of Git in DocKitchen's folder (`%LOCALAPPDATA%\DocKitchen\MinGit`), unless a
recent Git is installed already. It does not change your PATH or any other program.

### On Linux

The install line uses your system's Git. If Git is missing, it stops before installing anything and tells you how
to install it, for example `sudo apt install git`. Then run the line again.

## 2. Start DocKitchen

```sh
dockitchen start
```

Your browser opens on DocKitchen. The first time, it asks for your AI key, then shows a box where you type what you
want on your first page.

The terminal prints the address and a sign-in link. If no browser opens, copy the link into one. The link works
once. Run `dockitchen start` again for a new one.

## Where your files are

Everything is in a folder called `DocKitchen` in your home folder: `~/DocKitchen` on a Mac or Linux,
`C:\Users\<you>\DocKitchen` on Windows. Your documents are in `DocKitchen/workspace`.

Your AI key is kept outside the documents, in a file only you can read. It is never written into a document.

## What leaves your computer

- Your text, templates and prompts go only to the AI provider you choose: Anthropic, OpenAI or Google Gemini, or
  Anthropic through Claude Code.
- DocKitchen sends no telemetry: no usage data, no crash reports, no update check.
- It talks only to the places you set up: your AI provider, and, if you add them later, a Git remote, a publishing
  destination or a notification URL. `dockitchen audit` lists each one.
- A reviewer you give a `web: true` line (a fact checker) is the exception: through Claude Code it searches the web
  and reads pages from your computer, guided by the document's text. No reviewer has one unless you add it.

[SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md) has the details, each one checked by a
test.

## Stop it

Press Ctrl-C in the terminal where DocKitchen is running. Run `dockitchen start` to start it again. Your documents
are where you left them.

## Add a plugin

A plugin adds a publishing destination, a step or another piece DocKitchen does not have built in. Ghost is one. You
install it into DocKitchen's own environment with uv, the tool the install line used:

```sh
uv tool install --python 3.12 "dockitchen[anthropic,litellm]" \
  --with dockitchen-ghost
dockitchen plugins
```

`dockitchen plugins` lists `destination ghost entry-point:dockitchen-ghost`. Stop DocKitchen and start it again to
use it. [Install a plugin](install-a-plugin.md) covers pipx and pip, removing a plugin, and packs.

## Update it

Run the install line again. It installs the newest version in place and keeps your documents.

The install line reinstalls DocKitchen without your plugins. If you added any, update with `uv tool upgrade
dockitchen` instead, which keeps them. Or run the plugin command above again after the install line.

## Remove it

```sh
uv tool uninstall dockitchen
```

This removes the program. Your documents stay in `~/DocKitchen`; delete that folder too if you want them gone.

## Next

- [Start, review and publish in the web app](use-the-app.md)
- [Set it up for a team](set-it-up-for-a-team.md), when you want others to use it with you
- [Get help](get-help.md), when something does not work
