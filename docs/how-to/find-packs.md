# Find packs and plugins

Other people share reviewers, voices and templates as **packs**, and code such as new publish destinations as
**plugins**. Both are listed in the public index, and your team can add its own private index.

## In the web app

Open **Settings** and follow **Browse packs** (or go to `/settings/packs/browse`).

1. Type what you are looking for (`legal reviewer`, `seo`, `plain voice`) and press **Search**. Leave it empty to
   see everything.
2. Each result shows its summary, licence, maintainer, newest release and the index it came from.
3. Open **Samples** to read what each reviewer or voice made of the same short built-in text. The author wrote the
   samples; read them as their text.
4. **Preview** fetches the pack and lists every file it would add, with the start of each reviewer and voice. Nothing
   is added.
5. **Add** takes you to the Packs page, which shows the preview again and asks for your yes.

When nothing is found, the page says so and points at [sharing a pack](share-a-pack.md). The public index is still
small, so a search can easily come up empty: leave the box empty to see everything in it.

A plugin shows its `pip install` command instead: a person installs code on purpose, and a server runs it only if
its config allows it.

**Check for updates** fetches the indexes and each pack's newest release again. Otherwise DocKitchen uses the day's
copy, and offline it uses the last copy and says how old it is.

## From the command line

```
dockitchen search legal
dockitchen search seo editor --kind pack
dockitchen search                       # everything
dockitchen search seo --refresh         # fetch the indexes again now
```

Each line shows the kind, name, newest release tag, index, summary and the command that adds it. `--all` includes
withdrawn entries, and `--json` prints the results as JSON.

## Add your team's private index

A private index is a git repo with the same layout as the public one: a `dockitchen.index.yaml` and an `entries/`
folder (copy the DocKitchen repo's `index/` folder to start). List it in the workspace file, or in the org pack so
every workspace gets it:

```yaml
indexes:
  - https://git.example.com/team/dockitchen-index.git
  - {name: team, url: git@git.example.com:team/dockitchen-index.git}
```

DocKitchen fetches it with your existing git login, as it does the org pack. Search shows its entries next to the
public ones, with the index's name. The same rules apply: a pack still needs a person's yes, and a plugin still needs
the server's allowlist.

To turn the public index off, or to read a mirror of it, on your own computer set `DOCKITCHEN_PUBLIC_INDEX=off`, or
set it to the mirror's git URL. On a server (a server with no internet access, for example), say it in the server
config instead; the server ignores the variable in its shell, and its jobs get the config's value:

```yaml
packs:
  public_index: off        # or https://git.example.com/mirror/dockitchen-index.git
```

A pack repo that is a folder on the server (`file://`) counts as trusted only when a private index (`indexes:`) lists
it, never the public index or its mirror.

See [the pack index](../reference/pack-index.md) for the entry format, and the index repo's README to list your own
pack or plugin.
