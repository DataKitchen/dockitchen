# Test a template

A template test case is a finished document kept next to its template. `dockitchen test` checks, on every run and
with no model call, that the template still fits the case: the inputs still match, the seed still assembles, the
approved text still has the shape the template asks for, and the voice's own check still passes. Edit a template, run
the tests, and you know what the edit broke before a writer finds out.

**Where this is done.** In a clone of the content repo, with the `dockitchen` command (see
[Running without a server](run-without-a-server.md)), or in CI. The commands below use a fake model, so they make no
model calls. On a team server, the web app's **Templates** page shows each template and the documents made from it, but does not
edit a template's files. Two buttons add to templates: **Make this a rule** on a comment adds a must/never line to the
document's template, and **Save as template…** makes a new one.

Every `console` block on this page runs in the package's tests, so the commands and the lines they print are the real
ones (`...` stands for a path or an id that differs on your machine). None of them makes a model call.

## A workspace, a template and a finished document

The example starts in a new workspace with one small template, `howto`, and one voice, written by hand. Your
workspace has its own.

```console
$ dockitchen init posts
created workspace .../posts
added workspace 'posts': .../posts
$ cd posts
$ mkdir -p templates/howto personas/writers/house
$ printf 'Write short, plain sentences.\n' > personas/writers/house/SKILL.md
$ printf 'name: howto\nlabel: How-to\nversion: 1\nvoice: writers/house\ninputs:\n  - {key: title, label: Title, required: true}\n  - {key: tool, label: Tool}\nshape:\n  required: [section:steps]\nbrief: brief.md\n' > templates/howto/template.yaml
$ printf '# {title}\n\nA how-to for {tool} users.\n' > templates/howto/brief.md
$ git add -A && git commit -qm 'Add the howto template'
```

A test case is made from a document that has a run on its `main` version. To try this without a model, answer the
draft from a file: with `WRITER_BACKEND=fake`, the model's replies come, in order, from the JSON list in
`WRITER_FAKE_RESPONSES`. With a real model, leave both out.

```console
$ printf '["<text>\\n# Install git\\n\\n## Steps\\n\\n<!-- p:p1 -->\\nInstall git from your package manager.\\n</text>"]\n' > answers.json
$ dockitchen new install-git --template howto --input title="Install git" --input tool=git
created ...
...
a first draft costs 1 model calls: ...
$ dockitchen add install-git draft --body "Draft it."
.../recipe/steps/...-draft.md
$ WRITER_BACKEND=fake WRITER_FAKE_RESPONSES=answers.json dockitchen run install-git "$(dockitchen status install-git | head -n 1 | cut -d' ' -f1)"
...
1 model call
```

## Add a case

`dockitchen test <template> --add <doc>` freezes the document as a case in `templates/<template>/tests/<doc>/`:

- `case.yaml`: the document it came from, the template version, and the voice check's result at that time;
- `inputs.yaml`: the document's inputs, copied as they are;
- `approved.md`: the text of the document's `main` version, the one you approved;
- `sources/`: the document's source files, when it has any.

The case is refused when the document has no run on `main`, was made from another template, has no recorded inputs,
holds a symlink in its `sources/` (a case copies real files only), or its approved text already fails the template's
shape. With several documents, the others are still added and the command exits 2. `--add` takes more than one
document; `--from-examples` adds a case from each of the template's examples; `--replace` makes a case that exists
again from its document.

```console
$ dockitchen test howto --add install-git
templates/howto/tests/install-git
```

A case is a plain folder: commit it with the template.

```console
$ git add -A && git commit -qm 'Add a test case to howto'
```

## Run the tests

```console
$ dockitchen test howto
howto/install-git: ok
1 cases, 0 failed
```

The tests check by code, never word for word: the inputs against the template's input list, the seed against the
template's files, the approved text against the shape (required sections and the shape's named checks), and the
approved text against the voice's `check.py`, which gets 120 seconds. A case that fails prints each problem under it.
`dockitchen test --all` runs every template, `--case <name>` one case, `--json` prints the results as data and
`--report FILE` appends a Markdown table to a file (the GitHub Action puts it in the job summary).

Now change the template so it asks for a section the approved text does not have:

```console
$ printf 'name: howto\nlabel: How-to\nversion: 2\nvoice: writers/house\ninputs:\n  - {key: title, label: Title, required: true}\n  - {key: tool, label: Tool}\nshape:\n  required: [section:steps, section:troubleshooting]\nbrief: brief.md\n' > templates/howto/template.yaml
$ dockitchen test howto
howto/install-git: FAIL
...
1 cases, 1 failed
[exit 1]
```

The exit code is 1 when any case fails, so a workflow stops there. Either the template edit is wrong, or the case is
out of date: make the document again, then run `dockitchen test howto --add install-git --replace`.

## Run the template on its frozen inputs

`dockitchen test <template> --live` goes one step further: it makes a fresh draft from each case's inputs with the
template as it is now, in a temporary copy of the workspace (your documents are not touched), runs the review round,
and reports the diff between the new draft and the approved text, whether the new draft has the right shape and
passes the voice check, and the points the reviewers raised. A template file you have not committed yet, even a new
one, is part of the copy. It makes real model calls and costs money, so it first prints the number of calls it
would make (`live test of 1 cases costs 3 model calls; add --yes`), and it makes none until you add `--yes`. Run it on the cases that matter before you publish a template
change; it never runs by itself.

## A template on the New document page

The web app's **New document** page lists templates under a chip per category. Set the group with `category:` in
`template.yaml` (text, optional); a template without one is listed under **Other**.

The page has two fields, a working title and the notes, and fills the template's inputs from them. The title goes into
the template's first input. The notes go into the input keyed `brief`, or, when there is none, the first other input
of type `text`. A template with no such input has no place for the notes and cannot be started there; start it from
the **Templates** page instead. A document's **Notes** view maps the two fields the same way.
