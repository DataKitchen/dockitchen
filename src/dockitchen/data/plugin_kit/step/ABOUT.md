## What it does

A **step** is a program that works on a document: `dockitchen add <doc> plugin --plugin {{name}}` adds it, and
`dockitchen run <doc> <step>` runs it. DocKitchen runs `step.py` as its own process and talks to it over the step
protocol; `dockitchen.step_api` does that part, so `step(text, ctx)` only takes the document's Markdown and returns
the new text. This starter logs the word count and returns the text unchanged. `plugin.yaml` is the step's manifest:
its command, the files that make it rerun when they change, the secrets it may read, its timeout. The same folder
also works without installing anything: name the manifest in a workspace's `plugins:` map
(`plugins: {{{name}}: path/to/plugin.yaml}`).
