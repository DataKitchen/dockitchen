# Share a voice, reviewer or template as a pack

A pack is a folder of Markdown and YAML that other people can add to their DocKitchen. Nothing in it runs. You make
one from your own voices, reviewers and templates, then share it through a git repo you own. People who add it get
your later releases as updates.

This page shares a pack. It never publishes: in DocKitchen, publish means sending a document to a site.

## 1. Make the pack

In the app, open **Settings** and press **Save as pack…** on a voice or reviewer, or open a template on the
**Templates** page and press **Save as pack…** there. Tick everything that goes in, then press **Check**.

From the command line, name the items with `--from`:

```sh
dockitchen pack new my-voice --from voices/house reviewers/editor templates/post
```

Either way DocKitchen:

- copies each item into `packs/my-voice/` in your workspace, laid out as a pack;
- takes out what a pack can't hold and lists each thing, such as a voice's `check.py`, a reviewer's `web:` or
  `model:` line, or a template's image maker;
- gives a template's names for items in the pack the pack's prefix, so `reviewers/editor` becomes
  `my-voice:reviewers/editor`;
- writes `dockitchen.pack.yaml`, a `README.md` and a `LICENSE` (CC-BY-4.0 unless you pick another);
- runs `dockitchen leaks --path`, then `dockitchen pack check`.

A leak hit or a pack problem stops it, and nothing is saved. The leak check looks for your leak words (set
`$DOCKITCHEN_LEAK_WORDS` to the customer and project names that must never leave), email addresses, internal host
names and key shapes. Fix the item in your workspace and make the pack again. To remake a pack you already made, add
`--force`; your edits to its `README.md` and `LICENSE` are kept.

Read the `README.md` before you share it. It is the first thing people see.

## 2. Make a repo for it

Make an empty repo on your git host (GitHub, GitLab or your company's server), for example
`dockitchen-my-voice`. Make it public to share with everyone, or private to share with your team.

DocKitchen pushes with the git login this computer already has. If `git push` works for your other repos, it works
here. For GitHub, `gh auth setup-git` lets git use the login of the `gh` command.

## 3. Share it

In the app, press **Share pack…** after saving, or on the pack under **Settings**, **Packs you made**. Give the repo's
URL the first time and press **Share pack**.

From the command line:

```sh
dockitchen pack share my-voice --repo git@github.com:you/dockitchen-my-voice.git
```

DocKitchen checks the pack again, pushes it and tags the release `v1.0.0`. Next time, leave out `--repo`: it is
remembered. Each share tags the next version (`v1.1.0`, `v1.2.0`), or the tag you give with `--tag`.

A team server's git login is the server's, not yours, so there the app shows the command to run on your own computer
instead of pushing.

## 4. List it in the public index (optional)

The public index, `DataKitchen/dockitchen-index`, is how people find packs with `dockitchen search` and the app's
Browse screen. To list yours, add `--list`:

```sh
dockitchen pack share my-voice --list
```

It prints the pack's index entry and asks whether to open the pull request. Opening it needs the
[`gh` command](https://cli.github.com), signed in: DocKitchen forks the index, adds the entry on a branch of your fork
and opens the pull request for you. `--pr` opens it without asking. A maintainer of the index reviews the entry; once it
is merged, people can find the pack.

You list a pack once. Later releases need no change to the index: people get your newest tag as an update.

## Share with your team only

Use a private repo. A teammate adds the pack by its git URL, or your team lists it in its own private index.

## See also

- [`dockitchen pack new` and `pack share`](../reference/commands.md#dockitchen-pack-new)
- [The pack file](../reference/pack-file.md)
