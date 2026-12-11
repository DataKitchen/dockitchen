# How organization packs and workspaces combine

A workspace is one team's documents. An organization pack is what several workspaces of one company share. This page
says which one wins, and where a new file goes. For the steps, see
[share settings across your organization](../how-to/share-settings-across-your-organization.md).

## Which setting wins

There are three layers. The first that has a value wins:

1. The workspace file.
2. The pack file.
3. The product's defaults.

Texts, paths and lists are replaced whole. A map is merged one level deep, so a workspace can change one entry of the
pack's `defaults` and keep the rest. A workspace can only add to or replace what the pack says; it never needs to
copy the pack.

## Which file wins

Templates, personas and destinations are files in folders. DocKitchen searches the workspace's folder first, then the
pack's. The first file with the name is used. A workspace file with the pack file's name replaces it for that
workspace only, and `dockitchen org status` lists it as shadowed.

Whole templates belong to the workspace. The pack supplies the parts they share (`templates/_shared/`), and personas
and destinations. A new whole template is saved to the workspace's `templates/` folder when it has one. With a pack
inside the workspace and no workspace `templates` folder or key, it goes to the pack's `templates/`.

## Where a new file goes

When a page saves a new file (a new voice from "save as", a new shared part), it chooses a layer:

- If the workspace has its own folder or key for that kind, the file goes there.
- If the pack is a folder inside the workspace and the workspace has none, the file goes to the pack
  (`org/acme/personas/...`), in the same folder layout. The pack is part of the workspace, so the save is committed
  with it, and the workspace does not grow a stray folder beside the pack.
- A new shared part goes to the pack's `templates/_shared/` whenever the workspace has no `templates/_shared/`
  folder of its own, even if it has a `templates/` folder. With a `_shared/` of its own, the workspace keeps new
  shared parts.
- A pack from a git repo is never written by DocKitchen, unless your user config points at a local clone. Edit the
  pack repo and run `dockitchen org update`.

## Why the pack is pinned

Two machines must make the same output from the same document. So the workspace pins the pack: its own commit pins
a folder pack, and `rev:` pins a repo pack. If the pinned commit can't be read, DocKitchen stops. Running on the
product's defaults would publish different output without telling anyone.
