Turn the finished documents below into a template for new documents of the same kind: the shape they share and the rules they all follow.

<documents>
{{DOCUMENTS}}</documents>

Read every document. Then write YAML with exactly two keys:

- `shape`: Markdown that tells a writer how to build a new document of this kind. Name the `##` sections in the order the documents use them, and say in one line what each section does and about how long it is. Name only sections that most of the documents have.
- `rules`: three to eight short lines, each a must or a never that every document above follows (voice, length, what each one names, what none of them does).

Describe only what the documents share. Never copy their facts, numbers, names, stories or sentences.

Return the YAML between <text> and </text>, like this:

<text>
shape: |
  Start with a short introduction that states the one point.
  - `## The problem`: two or three paragraphs on what goes wrong.
  - `## What to do`: the steps, one paragraph each.
rules:
  - Open with the reader's problem, not the product.
  - Never use a number the sources do not give.
</text>

Include no other text inside the tags. Put nothing outside them.
