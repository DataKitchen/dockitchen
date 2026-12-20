# Make many documents, and templates from the good ones

`dockitchen batch` makes one document per row of a spreadsheet (or per file in a folder) from one template.
`dockitchen save-template` turns a finished document into a new template, and `dockitchen example` picks the
documents a template shows its writer.

**Where this is done.** In a clone of the content repo, with the `dockitchen` command (see
[Running without a server](run-without-a-server.md)). In the web app, a document's **⋯** menu has **Make another like
this** and **Save as template…**, and the **New document** page's **Examples** tab shows the examples a template has.

Every `console` block on this page runs in the package's tests, so the commands and the lines they print are the real
ones (`...` stands for a path or a commit id that differs on your machine). None of them makes a model call.

## A workspace with a template

The example starts in a new workspace with one small template, `howto`, written by hand. Your workspace has its own
templates (`dockitchen template list`). A workspace needs no `templates/schema.json`: DocKitchen checks templates with
the schema in its package.

```console
$ dockitchen init posts
created workspace .../posts
added workspace 'posts': .../posts
$ cd posts
$ mkdir templates/howto
$ printf 'name: howto\nlabel: How-to\nversion: 1\ninputs:\n  - {key: title, label: Title, required: true}\n  - {key: tool, label: Tool}\nbrief: brief.md\n' > templates/howto/template.yaml
$ printf '# {title}\n\nA how-to for {tool} users.\n' > templates/howto/brief.md
```

## Plan the batch, then run it

Put one row per document in a CSV. The columns are the template's inputs. Add a `doc` column to name the documents
yourself; without it, each name is made from the row's first required input.

```console
$ printf 'title,tool\nInstall the tool,git\nWrite your first test,pytest\nRead a failing report,pytest\n' > posts.csv
$ dockitchen batch howto posts.csv --draft
  install-the-tool
  write-your-first-test
  read-a-failing-report
3 documents; 3 model calls
nothing created; add --yes
```

Without `--yes`, `batch` only shows the plan: the names and the model calls the first drafts would cost (`--draft`).
Run it again with `--yes` when the plan is right. Here it runs without `--draft`, so it makes the documents and no
model calls:

```console
$ dockitchen batch howto posts.csv --yes
install-the-tool: done
write-your-first-test: done
read-a-failing-report: done
3 done, 0 failed
```

If a name repeats or a document of that name exists, nothing is made. If one row fails later (a missing required
input, a draft that stops), the others still run, and `batch` exits 1.

To make one document per file instead, give a folder: each file's text becomes the `sources` input of one document,
named after the file. The template needs a `sources` input.

## Save a document as a template

When a document is good, make it a template. Each `--input KEY=TEXT` turns text in the document's brief into an input
of the new template. Without `--yes`, `save-template` shows the template and writes nothing:

```console
$ dockitchen save-template install-the-tool tool-howto --input title="Install the tool" --input tool=git
name: tool-howto
...
- key: tool
...
examples:
- install-the-tool
# nothing written; add --yes
$ dockitchen save-template install-the-tool tool-howto --input title="Install the tool" --input tool=git --yes
...
# saved template tool-howto v1 in .../templates/tool-howto; committed ...
```

The new template also takes the document's `##` headings as its shape, and its steps, review panel, voice, image
maker (`image_maker:`, what the app's Make image runs) and publish destinations. With several good documents, `dockitchen save-template --from <doc> <doc> ... <template>` asks
the model once for the shape and rules they share.

## Pick the examples

A template's examples are the documents its writer reads before each first draft. Add one made from the template;
each change is a new template version and a commit:

```console
$ dockitchen example add howto write-your-first-test
howto v2: examples write-your-first-test
committed ...
$ dockitchen example suggest howto
howto: examples' best score none
no newer document has a score yet
```

`example suggest` lists the newer documents whose latest `score` step scored at least as well as the examples. It
makes no model calls; `dockitchen example remove howto <doc>` takes one out.
